// Search, filtering, sorting and URL state. Pure functions with no DOM access,
// so the browser app and the Node tests run exactly the same code.

export const CBS = 'Copenhagen Business School';
export const SORT_KEYS = ['start', '-start', 'deadline', 'ects', '-ects', 'title', 'university', 'relevance'];

/** Filter name -> course field. */
export const FACETS = { university: 'university', area: 'area', school: 'phd_school', language: 'language', format: 'format' };
const FACET_PARAMS = { university: 'uni', area: 'area', school: 'school', language: 'language', format: 'format' };

export const DEFAULT_STATE = Object.freeze({
  q: '', university: [], area: [], school: [], language: [], format: [],
  ectsMin: null, ectsMax: null, from: '', to: '',
  home: '', free: false, running: false, past: false, sort: 'start', view: 'list',
});

// ---------------------------------------------------------------------------
// Dates. Everything is compared as a Copenhagen calendar day ("YYYY-MM-DD"),
// so plain string comparison is correct.
// ---------------------------------------------------------------------------

const copenhagen = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Europe/Copenhagen', year: 'numeric', month: '2-digit', day: '2-digit',
});

function copenhagenDay(date) {
  const parts = Object.fromEntries(copenhagen.formatToParts(date).map(p => [p.type, p.value]));
  return `${parts.year}-${parts.month}-${parts.day}`;
}

export const todayInCopenhagen = (now = new Date()) => copenhagenDay(now);

/** "2026-03-01" stays as it is; a date-time becomes its calendar day in Copenhagen. */
export function cphDay(value) {
  if (!value) return null;
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : copenhagenDay(date);
}

/** Adds derived fields (prefixed "_") used for filtering and sorting. */
export function prepareCourses(courses) {
  return courses.map((course, i) => {
    const start = cphDay(course.start_date);
    return {
      ...course,
      _i: i,
      _start: start,
      _end: cphDay(course.end_date) ?? start,
      _deadline: cphDay(course.registration_deadline),
    };
  });
}

// ---------------------------------------------------------------------------
// Status
// ---------------------------------------------------------------------------

export function timeStatus(course, today) {
  if (!course._start) return 'unknown';
  if (today < course._start) return 'upcoming';
  return today > course._end ? 'past' : 'in_progress';
}

export function registrationStatus(course, today) {
  if (!course._deadline) return null;
  return today <= course._deadline ? 'open' : 'closed';
}

/**
 * Open-market position of a course for a student at `home` ('' when not set):
 * 'own' (your own university), 'yes' (page says open market), 'no' (outside it:
 * CBS, either way round, or the page says so), 'unknown' (nothing stated).
 */
export function openMarketStatus(course, home) {
  if (home && course.university === home) return 'own';
  if (home === CBS || course.university === CBS || course.open_market === false) return 'no';
  return course.open_market === true ? 'yes' : 'unknown';
}

// ---------------------------------------------------------------------------
// Search: token index with prefix, substring and typo matching.
// ---------------------------------------------------------------------------

export function normalize(text) {
  return String(text ?? '')
    .toLowerCase()
    .replace(/æ/g, 'ae')
    .replace(/ø/g, 'o')
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '');
}

export const tokenize = text => normalize(text).match(/[a-z0-9]+/g) ?? [];

const FIELD_WEIGHTS = { title: 5, teachers: 3, phd_school: 2, university: 2, location: 1, description: 1 };

export function buildIndex(courses) {
  const vocab = new Map(); // token -> Map(course index -> best field weight)
  courses.forEach((course, i) => {
    for (const [field, weight] of Object.entries(FIELD_WEIGHTS)) {
      const value = Array.isArray(course[field]) ? course[field].join(' ') : course[field];
      for (const token of tokenize(value)) {
        let postings = vocab.get(token);
        if (!postings) vocab.set(token, (postings = new Map()));
        if ((postings.get(i) ?? 0) < weight) postings.set(i, weight);
      }
    }
  });
  return { vocab, titles: courses.map(course => tokenize(course.title).join(' ')) };
}

/** Optimal string alignment distance (Levenshtein plus transpositions); returns max + 1 once it exceeds max. */
export function editDistance(a, b, max) {
  if (Math.abs(a.length - b.length) > max) return max + 1;
  let before = null;
  let previous = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const current = [i];
    let rowMin = i;
    for (let j = 1; j <= b.length; j++) {
      let cost = Math.min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
      if (before && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) cost = Math.min(cost, before[j - 2] + 1);
      current[j] = cost;
      rowMin = Math.min(rowMin, cost);
    }
    if (rowMin > max) return max + 1;
    [before, previous] = [previous, current];
  }
  return previous[b.length];
}

function termScore(term, token) {
  if (token === term) return 1;
  if (term.length < 2) return 0;
  if (token.startsWith(term)) return 0.8; // "bayes" -> "bayesian"
  if (term.length >= 4 && token.includes(term)) return 0.5; // "metric" -> "chemometrics"
  const max = term.length >= 8 ? 2 : term.length >= 4 ? 1 : 0;
  if (!max) return 0;
  const whole = editDistance(term, token, max); // "baysian" -> "bayesian"
  if (whole <= max) return 0.6 - 0.15 * whole;
  if (token.length > term.length) {
    const prefix = editDistance(term, token.slice(0, term.length), max); // "bayse" -> "bayesian"
    if (prefix <= max) return 0.4 - 0.1 * prefix;
  }
  return 0;
}

/** Map(course index -> score) of courses matching every word, or null for an empty query. */
export function search(index, query) {
  const terms = [...new Set(tokenize(query))];
  if (!terms.length) return null;
  let result = null;
  for (const term of terms) {
    const scores = new Map();
    for (const [token, postings] of index.vocab) {
      const score = termScore(term, token);
      if (!score) continue;
      for (const [i, weight] of postings) scores.set(i, Math.max(scores.get(i) ?? 0, score * weight));
    }
    if (result) {
      for (const [i, total] of result) {
        if (scores.has(i)) result.set(i, total + scores.get(i));
        else result.delete(i);
      }
    } else {
      result = scores;
    }
    if (!result.size) break;
  }
  if (terms.length > 1) {
    const phrase = tokenize(query).join(' ');
    for (const i of result.keys()) if (index.titles[i].includes(phrase)) result.set(i, result.get(i) + 5);
  }
  return result;
}

// ---------------------------------------------------------------------------
// Filter and sort
// ---------------------------------------------------------------------------

/** `ignore` skips one facet, to count what each of its options would give. */
export function filterCourses(courses, state, { today, matches = null, ignore = null }) {
  return courses.filter(course => {
    if (matches && !matches.has(course._i)) return false;
    const status = timeStatus(course, today);
    if (!state.past && (course.status === 'removed' || status === 'past')) return false;
    if (!state.running && status === 'in_progress') return false;
    for (const [key, field] of Object.entries(FACETS)) {
      if (key !== ignore && state[key].length && !state[key].includes(course[field])) return false;
    }
    if (state.ectsMin != null || state.ectsMax != null) {
      if (course.ects == null) return false;
      if (state.ectsMin != null && course.ects < state.ectsMin) return false;
      if (state.ectsMax != null && course.ects > state.ectsMax) return false;
    }
    if (state.from || state.to) {
      if (!course._start) return false;
      if (state.from && course._end < state.from) return false;
      if (state.to && course._start > state.to) return false;
    }
    if (state.free && openMarketStatus(course, state.home) === 'no') return false;
    return true;
  });
}

const collator = new Intl.Collator('en', { sensitivity: 'base', numeric: true });
const plain = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const numeric = (a, b) => a - b;
const isMissing = value => value == null || value === '';

/** Comparator on get(course); missing values go last in either direction. */
function by(get, direction = 1, compare = plain) {
  return (a, b) => {
    const x = get(a);
    const y = get(b);
    if (isMissing(x) || isMissing(y)) return isMissing(x) - isMissing(y);
    return direction * compare(x, y);
  };
}

export function sortCourses(list, sort, { today, matches = null } = {}) {
  const startAsc = by(c => c._start);
  const startDesc = by(c => c._start, -1);
  const title = by(c => c.title, 1, collator.compare);
  // Upcoming and running courses first, soonest first; then past ones, most recent first; undated last.
  const startRank = c => (!c._start ? 2 : timeStatus(c, today) === 'past' ? 1 : 0);
  // Open deadlines first, soonest first; then passed ones; then courses without a deadline.
  const deadlineRank = c => (!c._deadline ? 2 : c._deadline < today ? 1 : 0);
  const comparators = {
    start: (a, b) => startRank(a) - startRank(b) || (startRank(a) === 1 ? startDesc(a, b) : startAsc(a, b)),
    '-start': startDesc,
    deadline: (a, b) => deadlineRank(a) - deadlineRank(b) || by(c => c._deadline)(a, b),
    ects: by(c => c.ects, 1, numeric),
    '-ects': by(c => c.ects, -1, numeric),
    title,
    university: by(c => c.university, 1, collator.compare),
    relevance: by(c => matches?.get(c._i), -1, numeric),
  };
  const primary = comparators[sort] ?? comparators.start;
  return [...list].sort((a, b) => primary(a, b) || comparators.start(a, b) || title(a, b));
}

/** Consecutive runs of courses that start in the same month: [{ key: '2026-12', items }]. */
export function groupByMonth(courses) {
  const groups = [];
  for (const course of courses) {
    const key = course._start ? course._start.slice(0, 7) : '';
    if (groups.at(-1)?.key !== key) groups.push({ key, items: [] });
    groups.at(-1).items.push(course);
  }
  return groups;
}

// ---------------------------------------------------------------------------
// URL state, so a filtered view can be bookmarked and shared
// ---------------------------------------------------------------------------

export function stateFromQuery(queryString) {
  const params = new URLSearchParams(queryString);
  const number = name => {
    const value = Number.parseFloat(params.get(name));
    return Number.isFinite(value) ? value : null;
  };
  const day = name => (/^\d{4}-\d{2}-\d{2}$/.test(params.get(name) ?? '') ? params.get(name) : '');
  const state = {
    ...DEFAULT_STATE,
    q: params.get('q') ?? '',
    ectsMin: number('ects_min'),
    ectsMax: number('ects_max'),
    from: day('from'),
    to: day('to'),
    home: params.get('home') ?? '',
    free: params.get('free') === '1',
    running: params.get('running') === '1',
    past: params.get('past') === '1',
    sort: SORT_KEYS.includes(params.get('sort')) ? params.get('sort') : 'start',
    view: params.get('view') === 'timeline' ? 'timeline' : 'list',
  };
  for (const [key, param] of Object.entries(FACET_PARAMS)) state[key] = params.getAll(param).filter(Boolean);
  return state;
}

export function queryFromState(state) {
  const params = new URLSearchParams();
  if (state.q.trim()) params.set('q', state.q.trim());
  for (const [key, param] of Object.entries(FACET_PARAMS)) {
    for (const value of state[key]) params.append(param, value);
  }
  if (state.ectsMin != null) params.set('ects_min', String(state.ectsMin));
  if (state.ectsMax != null) params.set('ects_max', String(state.ectsMax));
  if (state.from) params.set('from', state.from);
  if (state.to) params.set('to', state.to);
  if (state.home) params.set('home', state.home);
  if (state.free) params.set('free', '1');
  if (state.running) params.set('running', '1');
  if (state.past) params.set('past', '1');
  if (state.sort !== 'start') params.set('sort', state.sort);
  if (state.view !== 'list') params.set('view', state.view);
  const query = params.toString();
  return query ? `?${query}` : '';
}

export function activeFilterCount(state) {
  const selected = Object.keys(FACETS).reduce((n, key) => n + state[key].length, 0);
  return selected + [state.ectsMin != null, state.ectsMax != null, state.from, state.to, state.free, state.running, state.past]
    .filter(Boolean).length;
}
