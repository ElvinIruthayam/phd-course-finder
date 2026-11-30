// The page: loads data/courses.json once, then filters, sorts and renders on the client.
import {
  CBS, DEFAULT_STATE, FACETS, NO_FILTERS, activeFilterCount, buildIndex, effectiveSort, excerptFor, filterCourses,
  groupByMonth, hiddenMatches, highlightParts, normalize, openMarketStatus, prepareCourses, queryFromState,
  registrationStatus, runSearch, sortCourses, stateFromQuery, timeStatus, todayInCopenhagen,
} from './logic.js';
import { getLang, locale, setLang, t } from './i18n.js';

const PAGE_SIZE = 40;
const STALE_AFTER_MS = 3 * 24 * 60 * 60 * 1000;
const SAVED_KEY = 'pcf:saved-searches';
const OFFICIAL = 'https://phdcourses.dk/';
// As named in phdcourses.dk's University filter, so students can pick theirs even when it lists no courses.
const UNIVERSITIES = [
  'Aalborg University', 'Aarhus School of Architecture', 'Aarhus University', CBS, 'Design school Kolding',
  'IT University of Copenhagen', 'Roskilde University', 'Technical University of Denmark',
  'The Royal Danish Academy', 'University of Copenhagen', 'University of Greenland', 'University of Southern Denmark',
];
const MARKET_TAGS = new Set(['yes', 'own', 'no']);

const $ = id => document.getElementById(id);
const els = {
  form: $('finder'), q: $('q'), sort: $('sort'), sortControl: $('sort-control'), list: $('list'),
  count: $('count'), more: $('more'), toast: $('toast'), updated: $('updated'), stale: $('stale'),
  filtersToggle: $('filters-toggle'), langToggle: $('lang-toggle'), home: $('home'), clear: $('clear'),
  schoolSearch: $('school-search'), schoolEmpty: $('school-empty'), share: $('share'),
  openSaved: $('open-saved'), dialog: $('saved-dialog'), saveForm: $('save-form'), saveName: $('save-name'),
  dialogStatus: $('dialog-status'), savedHeading: $('saved-heading'), savedList: $('saved-list'),
  alertSummary: $('alert-summary'), copyKeywords: $('copy-keywords'),
  hidden: $('hidden-matches'), results: $('results'),
};

let data = null;
let courses = [];
let index = null;
let state = stateFromQuery(location.search);
let shown = PAGE_SIZE;
let highlight = null; // { terms, tokens } while a search is active

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

/** Builds an element. Children are appended as text nodes, so course data is never parsed as HTML. */
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (name.startsWith('on')) el.addEventListener(name.slice(2), value);
    else el.setAttribute(name, value === true ? '' : value);
  }
  el.append(...children.flat(Infinity).filter(child => child != null && child !== false && child !== ''));
  return el;
}

const collator = new Intl.Collator('en', { sensitivity: 'base', numeric: true });
const formatNumber = n => new Intl.NumberFormat(locale()).format(n);
const officialUrl = url => (typeof url === 'string' && url.startsWith(OFFICIAL) ? url : OFFICIAL);

function formatDay(ymd, options = { day: 'numeric', month: 'short', year: 'numeric' }) {
  return new Intl.DateTimeFormat(locale(), { ...options, timeZone: 'UTC' }).format(new Date(`${ymd}T00:00:00Z`));
}

function monthLabel(key) {
  const text = formatDay(`${key}-01`, { month: 'long', year: 'numeric' });
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Text with the current search words wrapped in <mark>. */
function marked(text) {
  if (!highlight || !text) return text;
  return highlightParts(text, highlight.tokens).map(part => (part.match ? h('mark', {}, part.text) : part.text));
}

function rangeText(course) {
  if (!course._start) return t('status.unknown');
  if (course._end === course._start) return formatDay(course._start);
  const sameYear = course._start.slice(0, 4) === course._end.slice(0, 4);
  return `${formatDay(course._start, sameYear ? { day: 'numeric', month: 'short' } : undefined)}–${formatDay(course._end)}`;
}

const timers = new Map();
function say(target, message) {
  target.textContent = message;
  clearTimeout(timers.get(target));
  timers.set(target, setTimeout(() => { target.textContent = ''; }, 6000));
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

// ---------------------------------------------------------------------------
// Controls <-> state
// ---------------------------------------------------------------------------

function applyStaticText() {
  document.documentElement.lang = getLang();
  for (const el of document.querySelectorAll('[data-i18n]')) el.textContent = t(el.dataset.i18n);
  for (const el of document.querySelectorAll('[data-i18n-placeholder]')) el.placeholder = t(el.dataset.i18nPlaceholder);
  const other = getLang() === 'en' ? 'da' : 'en';
  els.langToggle.replaceChildren(
    h('span', { class: 'vh' }, `${t('switchLanguage')} `),
    h('span', { lang: other }, other === 'da' ? 'Dansk' : 'English'),
  );
  els.filtersToggle.textContent = t('filters');
}

function buildFilterOptions() {
  for (const [key, field] of Object.entries(FACETS)) {
    const values = [...new Set(courses.map(course => course[field]).filter(Boolean))].sort(collator.compare);
    const fieldset = document.querySelector(`[data-facet="${key}"]`);
    fieldset.hidden = values.length === 0;
    fieldset.querySelector('.options').replaceChildren(...values.map(value => h('label', { class: 'option' },
      h('input', { type: 'checkbox', name: key, value }),
      h('span', { class: 'option-label' }, value),
      h('span', { class: 'option-count' }))));
  }
  const universities = new Set([...UNIVERSITIES, ...courses.map(course => course.university).filter(Boolean)]);
  els.home.append(...[...universities].sort(collator.compare).map(name => h('option', { value: name }, name)));
}

function syncControls() {
  const fields = els.form.elements;
  els.q.value = state.q;
  for (const key of Object.keys(FACETS)) {
    for (const box of els.form.querySelectorAll(`input[name="${key}"]`)) box.checked = state[key].includes(box.value);
  }
  fields.ects_min.value = state.ectsMin ?? '';
  fields.ects_max.value = state.ectsMax ?? '';
  fields.from.value = state.from;
  fields.to.value = state.to;
  fields.home.value = state.home;
  fields.free.checked = state.free;
  fields.running.checked = state.running;
  fields.past.checked = state.past;
  els.sort.value = effectiveSort(state);
  syncView();
}

function syncView() {
  for (const button of document.querySelectorAll('[data-view]')) {
    button.setAttribute('aria-pressed', String(button.dataset.view === state.view));
  }
  els.sortControl.hidden = state.view === 'timeline'; // the timeline is always chronological
}

function readControls() {
  const form = new FormData(els.form);
  const number = name => {
    const value = Number.parseFloat(form.get(name));
    return Number.isFinite(value) ? value : null;
  };
  state = {
    ...state,
    q: form.get('q') ?? '',
    ...Object.fromEntries(Object.keys(FACETS).map(key => [key, form.getAll(key)])),
    ectsMin: number('ects_min'),
    ectsMax: number('ects_max'),
    from: form.get('from') ?? '',
    to: form.get('to') ?? '',
    home: form.get('home') ?? '',
    free: form.has('free'),
    running: form.has('running'),
    past: form.has('past'),
  };
}

function filterSchools() {
  const query = normalize(els.schoolSearch.value.trim());
  let visible = 0;
  for (const option of document.querySelectorAll('[data-facet="school"] .option')) {
    const match = !query || normalize(option.querySelector('.option-label').textContent).includes(query);
    option.hidden = !match;
    if (match) visible += 1;
  }
  els.schoolEmpty.hidden = visible > 0;
}

// ---------------------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------------------

function renderFreshness() {
  const generated = data?.generated_at ? new Date(data.generated_at) : null;
  if (!generated || Number.isNaN(generated.getTime())) {
    els.updated.textContent = t('noData');
    els.stale.hidden = true;
    return;
  }
  const when = new Intl.DateTimeFormat(locale(), {
    dateStyle: 'medium', timeStyle: 'short', timeZone: 'Europe/Copenhagen',
  }).format(generated);
  els.updated.replaceChildren(`${t('updated')} `, h('time', { datetime: data.generated_at }, when));
  els.stale.hidden = Date.now() - generated.getTime() <= STALE_AFTER_MS;
}

function update() {
  const today = todayInCopenhagen();
  const found = runSearch(index, state.q);
  const matches = found?.scores ?? null;
  highlight = found && {
    terms: found.terms,
    tokens: new Set([...found.terms.values()].flatMap(tokens => [...tokens.keys()])),
  };
  const sort = effectiveSort(state);
  els.sort.value = sort;
  const timeline = state.view === 'timeline';
  const results = sortCourses(filterCourses(courses, state, { today, matches }), timeline ? 'start' : sort,
    { today, matches });
  updateCounts(today, matches);
  els.count.textContent = results.length === 1 ? t('countOne') : t('countMany', { n: formatNumber(results.length) });
  renderHidden(found !== null || results.length === 0, today, matches, results.length);
  const total = timeline ? renderTimeline(results, today) : renderList(results, today, sort);
  const remaining = total - shown;
  els.more.hidden = remaining <= 0;
  els.more.textContent = t('showMore', { n: Math.min(remaining, PAGE_SIZE) });
  const active = activeFilterCount(state);
  els.filtersToggle.textContent = active ? t('filtersCount', { n: active }) : t('filters');
  history.replaceState(null, '', `${location.pathname}${queryFromState(state)}${location.hash}`);
}

/** While searching, or when nothing matches, say how many matches the toggles and filters are hiding. */
function renderHidden(show, today, matches, shownCount) {
  const hidden = show ? hiddenMatches(courses, state, { today, matches, shown: shownCount }) : {};
  const reveal = (label, change) => h('button', {
    type: 'button',
    class: 'quiet',
    onclick: () => {
      state = { ...state, ...change };
      shown = PAGE_SIZE;
      syncControls();
      update();
      els.results.focus();
    },
  }, label);
  const parts = [
    hidden.running > 0 && [t('hiddenRunning', { n: hidden.running }), reveal(t('showRunning'), { running: true })],
    hidden.past > 0 && [t('hiddenPast', { n: hidden.past }), reveal(t('showPast'), { past: true })],
    hidden.filtered > 0 && [t('hiddenFiltered', { n: hidden.filtered }), reveal(t('clearFilters'), NO_FILTERS)],
  ].filter(Boolean);
  els.hidden.hidden = !parts.length;
  els.hidden.replaceChildren(...(parts.length
    ? [h('span', {}, `${t('hiddenIntro')} ${parts.map(([text]) => text).join(', ')}.`), ...parts.map(([, button]) => button)]
    : []));
}

/** How many results each option would give, keeping every other filter as it is. */
function updateCounts(today, matches) {
  for (const [key, field] of Object.entries(FACETS)) {
    const counts = new Map();
    for (const course of filterCourses(courses, state, { today, matches, ignore: key })) {
      counts.set(course[field], (counts.get(course[field]) ?? 0) + 1);
    }
    for (const box of els.form.querySelectorAll(`input[name="${key}"]`)) {
      const count = counts.get(box.value) ?? 0;
      const option = box.closest('.option');
      option.querySelector('.option-count').textContent = String(count);
      option.classList.toggle('is-empty', count === 0 && !box.checked);
    }
  }
}

function emptyMessage() {
  return h('p', { class: 'message' }, courses.length ? t('empty') : t('noData'));
}

function renderList(results, today, sort) {
  if (!results.length) {
    els.list.replaceChildren(emptyMessage());
    return 0;
  }
  const visible = results.slice(0, shown);
  let n = 0;
  if (sort === 'start' || sort === '-start') {
    els.list.replaceChildren(...groupByMonth(visible).map(({ key, items }, g) =>
      h('section', { class: 'board', 'aria-labelledby': `group-${g}` },
        h('h3', { id: `group-${g}`, class: 'board-heading' }, key ? monthLabel(key) : t('status.unknown')),
        h('ol', { class: 'courses' }, items.map(course => courseItem(course, today, 4, n++))))));
  } else {
    els.list.replaceChildren(h('div', { class: 'board' },
      h('ol', { class: 'courses' }, visible.map(course => courseItem(course, today, 3, n++)))));
  }
  return results.length;
}

function courseItem(course, today, level, n) {
  const status = course.status === 'removed' ? 'removed' : timeStatus(course, today);
  const registration = registrationStatus(course, today);
  const market = openMarketStatus(course, state.home);
  const school = course.phd_school;
  const org = school && course.university && !normalize(school).includes(normalize(course.university))
    ? `${school}, ${course.university}`
    : school ?? course.university;
  const tags = [
    status !== 'unknown' && h('li', { class: `tag tag-${status}` }, t(`status.${status}`)),
    registration && h('li', { class: `tag tag-reg-${registration}` },
      registration === 'open' ? t('regOpen', { date: formatDay(course._deadline) }) : t('regClosed')),
    MARKET_TAGS.has(market) && h('li', { class: `tag tag-market-${market}` }, t(`market.${market}`)),
  ].filter(Boolean);
  const titleId = `course-${course.id}`;
  const excerpt = highlight && excerptFor(course, highlight.terms);
  return h('li', { class: `course is-${status}`, 'data-n': n },
    h('article', { 'aria-labelledby': titleId },
      dateBlock(course),
      h('div', { class: 'course-main' },
        h(`h${level}`, { id: titleId, class: 'course-title', tabindex: '-1' }, marked(course.title) ?? t('untitled')),
        org && h('p', { class: 'course-org' }, marked(org)),
        excerpt && h('p', { class: 'course-excerpt' }, marked(excerpt)),
        tags.length > 0 && h('ul', { class: 'tags', 'aria-label': t('statusLabel') }, tags),
        facts(course),
        course.description && h('details', { class: 'description' },
          h('summary', {}, t('description')),
          h('p', {}, course.description)),
        h('a', { class: 'official', href: officialUrl(course.source_url) },
          t('official'), h('span', { class: 'vh' }, `: ${course.title ?? ''}`)))));
}

function dateBlock(course) {
  if (!course._start) return h('div', { class: 'when when-unknown' }, t('status.unknown'));
  const [year, , day] = course._start.split('-');
  const sameYear = course._end.startsWith(year);
  return h('div', { class: 'when' },
    h('time', { datetime: course._start },
      h('span', { class: 'when-day' }, String(Number(day))),
      h('span', { class: 'when-month' }, formatDay(course._start, { month: 'short' })),
      h('span', { class: 'when-year' }, year)),
    course._end !== course._start && h('span', { class: 'when-end' }, t('until', {
      date: formatDay(course._end, sameYear ? { day: 'numeric', month: 'short' } : undefined),
    })));
}

function facts(course) {
  const rows = [
    ['ects', course.ects != null && t('ectsValue', { n: formatNumber(course.ects) })],
    ['location', course.location && marked(course.location)],
    ['teachers', course.teachers?.length && marked(course.teachers.join(', '))],
    ['language', course.language],
    ['format', course.format],
  ].filter(([, value]) => value);
  return rows.length
    ? h('dl', { class: 'facts' }, rows.map(([key, value]) => h('div', {}, h('dt', {}, t(`fact.${key}`)), h('dd', {}, value))))
    : null;
}

function renderTimeline(results, today) {
  const dated = results.filter(course => course._start);
  let n = 0;
  const nodes = groupByMonth(dated.slice(0, shown)).map(({ key, items }, g) => {
    const [year, month] = key.split('-').map(Number);
    const days = new Date(Date.UTC(year, month, 0)).getUTCDate();
    const monthEnd = `${key}-${String(days).padStart(2, '0')}`;
    const at = day => `${((day - 1) / days) * 100}%`;
    const thisMonth = today.startsWith(key);
    const todayDay = Number(today.slice(8));
    const ticks = [1, 8, 15, 22, 29].filter(d => d <= days && !(thisMonth && Math.abs(d - todayDay) < 4));
    return h('section', {
      class: 'board', 'aria-labelledby': `month-${g}`,
      style: thisMonth ? `--today:${at(todayDay + 0.5)}` : null,
    },
    h('h3', { id: `month-${g}`, class: 'board-heading' }, monthLabel(key)),
    h('div', { class: 'tl-scale', 'aria-hidden': 'true' },
      h('span'),
      h('div', { class: 'tl-ticks' },
        ticks.map(d => h('span', { style: `--x:${at(d)}` }, String(d))),
        thisMonth && h('span', { class: 'tl-today' }, t('today')))),
    h('ol', { class: `tl-rows${thisMonth ? ' has-today' : ''}` }, items.map(course => {
      const first = Number(course._start.slice(8));
      const continues = course._end > monthEnd;
      const last = continues ? days : Math.max(first, Number(course._end.slice(8)));
      return h('li', { class: `tl-row is-${timeStatus(course, today)}`, 'data-n': n++ },
        h('div', { class: 'tl-label' },
          h('a', { class: 'tl-title', href: officialUrl(course.source_url) }, marked(course.title) ?? t('untitled')),
          h('span', { class: 'tl-meta' }, [rangeText(course), course.university].filter(Boolean).join(', '))),
        h('div', { class: 'tl-track', 'aria-hidden': 'true' },
          h('span', {
            class: `tl-bar${continues ? ' continues' : ''}`,
            style: `--from:${at(first)};--span:${((last - first + 1) / days) * 100}%`,
          })));
    })));
  });
  const undated = results.length - dated.length;
  if (undated) nodes.push(h('p', { class: 'muted note' }, t('timelineUndated', { n: undated })));
  els.list.replaceChildren(...(dated.length ? nodes : [emptyMessage(), ...nodes]));
  return dated.length;
}

// ---------------------------------------------------------------------------
// Saved searches (localStorage) and email alerts (the official feature)
// ---------------------------------------------------------------------------

function loadSaved() {
  try {
    const saved = JSON.parse(localStorage.getItem(SAVED_KEY) ?? '[]');
    return Array.isArray(saved)
      ? saved.filter(item => typeof item?.name === 'string' && typeof item.query === 'string'
        && (item.query === '' || item.query.startsWith('?')))
      : [];
  } catch {
    return [];
  }
}

function storeSaved(saved) {
  try {
    localStorage.setItem(SAVED_KEY, JSON.stringify(saved));
    return true;
  } catch {
    return false;
  }
}

function suggestName() {
  return state.q.trim() || [...state.university, ...state.area, ...state.school][0] || t('untitledSearch');
}

function renderSaved() {
  const saved = loadSaved();
  els.savedList.replaceChildren(...(saved.length
    ? saved.map(item => h('li', {},
      h('a', { href: `${location.pathname}${item.query}` }, item.name),
      h('button', {
        type: 'button', class: 'quiet',
        onclick: () => {
          storeSaved(loadSaved().filter(other => other.name !== item.name));
          renderSaved();
          els.savedHeading.focus();
        },
      }, t('delete'), h('span', { class: 'vh' }, ` ${item.name}`))))
    : [h('li', { class: 'muted' }, t('savedEmpty'))]));

  const ects = state.ectsMin != null || state.ectsMax != null ? [`ECTS ${state.ectsMin ?? ''}–${state.ectsMax ?? ''}`] : [];
  const filters = [...state.university, ...state.area, ...state.school, ...ects];
  els.alertSummary.textContent = filters.length ? t('alertsFilters', { filters: filters.join('; ') }) : '';
  els.alertSummary.hidden = !filters.length;
}

// ---------------------------------------------------------------------------
// Events and start-up
// ---------------------------------------------------------------------------

function bindEvents() {
  let typing;
  // Listen on the document: the search box and sort menu belong to the form through form="finder",
  // but sit outside it in the page, so their events do not bubble through it.
  document.addEventListener('input', event => {
    const { target } = event;
    if (target === els.schoolSearch) return filterSchools();
    if (target.form !== els.form || !data) return;
    if (target === els.sort) { // a sort chosen by hand overrides the automatic one
      state = { ...state, sort: els.sort.value };
      shown = PAGE_SIZE;
      return update();
    }
    clearTimeout(typing);
    typing = setTimeout(() => {
      readControls();
      shown = PAGE_SIZE;
      update();
    }, target === els.q ? 150 : 0);
  });
  els.form.addEventListener('submit', event => event.preventDefault());

  for (const button of document.querySelectorAll('[data-view]')) {
    button.addEventListener('click', () => {
      state = { ...state, view: button.dataset.view };
      shown = PAGE_SIZE;
      syncView();
      if (data) update();
    });
  }

  els.clear.addEventListener('click', () => {
    state = { ...DEFAULT_STATE, q: state.q, home: state.home, sort: state.sort, view: state.view };
    els.schoolSearch.value = '';
    filterSchools();
    shown = PAGE_SIZE;
    syncControls();
    if (data) update();
    say(els.toast, t('filtersCleared'));
  });

  els.filtersToggle.addEventListener('click', () => {
    const open = els.filtersToggle.getAttribute('aria-expanded') !== 'true';
    els.filtersToggle.setAttribute('aria-expanded', String(open));
    els.form.classList.toggle('is-open', open);
  });

  els.more.addEventListener('click', () => {
    const first = shown;
    shown += PAGE_SIZE;
    update();
    els.list.querySelector(`[data-n="${first}"] .course-title, [data-n="${first}"] .tl-title`)?.focus();
  });

  els.langToggle.addEventListener('click', () => {
    setLang(getLang() === 'en' ? 'da' : 'en');
    applyStaticText();
    if (data) {
      renderFreshness();
      update();
    }
  });

  els.share.addEventListener('click', async () => {
    say(els.toast, (await copyText(location.href)) ? t('linkCopied') : t('copyFailed'));
  });

  els.openSaved.addEventListener('click', () => {
    renderSaved();
    els.saveName.value = suggestName();
    els.dialogStatus.textContent = '';
    els.dialog.showModal();
  });

  els.saveForm.addEventListener('submit', event => {
    event.preventDefault();
    const name = els.saveName.value.trim() || suggestName();
    const saved = [
      { name, query: queryFromState(state), saved: new Date().toISOString() },
      ...loadSaved().filter(item => item.name !== name),
    ];
    say(els.dialogStatus, storeSaved(saved) ? t('searchSaved', { name }) : t('storageFailed'));
    renderSaved();
  });

  els.copyKeywords.addEventListener('click', async () => {
    const keywords = state.q.trim();
    if (!keywords) return say(els.dialogStatus, t('alertsNoQuery'));
    say(els.dialogStatus, (await copyText(keywords)) ? t('keywordsCopied') : t('copyFailed'));
  });
}

async function load() {
  try {
    const response = await fetch('data/courses.json');
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    data = await response.json();
  } catch (error) {
    console.error('Could not load data/courses.json:', error);
    els.count.textContent = '';
    els.list.replaceChildren(h('div', { class: 'message' },
      h('p', {}, t('loadError')),
      h('p', {}, h('a', { href: OFFICIAL }, t('openOfficial')))));
    return;
  }
  courses = prepareCourses(Array.isArray(data.courses) ? data.courses : []);
  index = buildIndex(courses);
  buildFilterOptions();
  state = { ...state, q: els.q.value }; // keep anything typed while the data was loading
  syncControls();
  renderFreshness();
  update();
}

applyStaticText();
syncControls();
bindEvents();
load();
