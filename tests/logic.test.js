import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  CBS, DEFAULT_STATE, buildIndex, cphDay, editDistance, effectiveSort, excerptAround, excerptFor, filterCourses,
  groupByMonth, hiddenMatches, highlightParts, openMarketStatus, prepareCourses, queryFromState, registrationStatus,
  runSearch, search, sortCourses, stateFromQuery, timeStatus, tokenize,
} from '../js/logic.js';

const TODAY = '2026-06-15';

const course = fields => ({
  description: null, teachers: null, phd_school: null, area: null, ects: null, language: null,
  start_date: null, end_date: null, registration_deadline: null, location: null, format: null,
  open_market: null, status: 'active', last_seen: TODAY,
  source_url: `https://phdcourses.dk/Course/${fields.id}`,
  ...fields,
});

const COURSES = prepareCourses([
  course({ id: '1', title: 'Bayesian Statistics for Ecologists', description: 'Hierarchical models.',
    teachers: ['Anna Jensen'], university: 'Aarhus University', area: 'Jutland', ects: 5,
    start_date: '2026-09-01', end_date: '2026-09-05', registration_deadline: '2026-08-01', open_market: true }),
  course({ id: '2', title: 'Qualitative Interviewing', description: 'Learning by doing.',
    university: 'University of Copenhagen', area: 'Copenhagen', ects: 2.5,
    start_date: '2026-07-01', end_date: '2026-07-02', registration_deadline: '2026-06-01' }),
  course({ id: '3', title: 'Corporate Finance Theory', university: CBS, area: 'Copenhagen', ects: 7.5,
    start_date: '2026-06-10', end_date: '2026-06-20' }),
  course({ id: '4', title: 'Academic Writing', university: 'University of Southern Denmark',
    area: 'Funen and the Islands', ects: 3, start_date: '2026-03-01', end_date: '2026-03-03', open_market: false }),
  course({ id: '5', title: 'Machine Learning in Healthcare', teachers: ['Søren Ørsted'],
    university: 'Technical University of Denmark', area: 'North Zealand', location: 'Lyngby' }),
  course({ id: '6', title: 'Old Removed Course', university: 'Aalborg University', area: 'Jutland', ects: 5,
    start_date: '2026-10-01', status: 'removed' }),
]);
const INDEX = buildIndex(COURSES);

const ids = list => list.map(c => c.id);
const state = overrides => ({ ...DEFAULT_STATE, ...overrides });
const filtered = overrides => ids(filterCourses(COURSES, state(overrides), { today: TODAY }));
const found = query => [...(search(INDEX, query)?.keys() ?? [])].map(i => COURSES[i].id).sort();

test('dates are compared as Copenhagen calendar days', () => {
  assert.equal(cphDay('2026-03-01'), '2026-03-01');
  assert.equal(cphDay('2026-03-01T23:30:00Z'), '2026-03-02'); // CET, UTC+1
  assert.equal(cphDay('2026-07-01T22:30:00Z'), '2026-07-02'); // CEST, UTC+2
  assert.equal(cphDay(null), null);
  assert.equal(cphDay('not a date'), null);
});

test('tokenize folds Danish letters and accents', () => {
  assert.deepEqual(tokenize('Æblegrød på Ørsted, café'), ['aeblegrod', 'pa', 'orsted', 'cafe']);
});

test('edit distance counts a transposition as one edit', () => {
  assert.equal(editDistance('bayse', 'bayes', 1), 1);
  assert.equal(editDistance('kitten', 'sitting', 3), 3);
  assert.equal(editDistance('abc', 'abcdef', 1), 2); // gives up beyond max
});

test('search matches prefixes, typos, teachers and Danish spellings', () => {
  assert.equal(search(INDEX, '   '), null);
  assert.deepEqual(found('bayes'), ['1']);
  assert.deepEqual(found('baysian'), ['1']);
  assert.deepEqual(found('bayse'), ['1']);
  assert.deepEqual(found('qualitativ interview'), ['2']);
  assert.deepEqual(found('jensen'), ['1']);
  assert.deepEqual(found('ørsted'), ['5']);
  assert.deepEqual(found('orsted'), ['5']);
  assert.deepEqual(found('lyngby'), ['5']);
  assert.deepEqual(found('bayes interview'), []);
  assert.deepEqual(found('xyzzy'), []);
});

test('title matches outrank description matches', () => {
  const matches = search(INDEX, 'learning');
  assert.deepEqual(ids(sortCourses(filterCourses(COURSES, state({}), { today: TODAY, matches }), 'relevance',
    { today: TODAY, matches })), ['5', '2']);
});

test('running, past and removed courses are hidden by default; undated ones are kept', () => {
  assert.deepEqual(filtered({}), ['1', '2', '5']);
  assert.deepEqual(filtered({ running: true }), ['1', '2', '3', '5']);
  assert.deepEqual(filtered({ past: true }), ['1', '2', '4', '5', '6']);
  assert.deepEqual(filtered({ running: true, past: true }), ['1', '2', '3', '4', '5', '6']);
});

test('facet filters combine', () => {
  assert.deepEqual(filtered({ university: ['Aarhus University'] }), ['1']);
  assert.deepEqual(filtered({ area: ['Copenhagen', 'Jutland'], running: true }), ['1', '2', '3']);
  assert.deepEqual(filtered({ area: ['Copenhagen'], university: [CBS], running: true }), ['3']);
});

test('ECTS range excludes courses without ECTS', () => {
  assert.deepEqual(filtered({ ectsMin: 3, ectsMax: 5, past: true }), ['1', '4', '6']);
  assert.deepEqual(filtered({ ectsMax: 5 }), ['1', '2']);
});

test('date range keeps courses that overlap it', () => {
  assert.deepEqual(filtered({ from: '2026-06-18', to: '2026-07-01', running: true }), ['2', '3']);
  assert.deepEqual(filtered({ from: '2026-09-03' }), ['1']);
});

test('free for me follows the open-market rule, including CBS', () => {
  assert.deepEqual(filtered({ free: true }), ['1', '2', '5']);
  assert.deepEqual(filtered({ free: true, home: CBS, running: true }), ['3']);
  assert.deepEqual(filtered({ free: true, home: 'University of Copenhagen' }), ['1', '2', '5']);
  assert.equal(openMarketStatus(COURSES[1], 'University of Copenhagen'), 'own');
  assert.equal(openMarketStatus(COURSES[0], ''), 'yes');
  assert.equal(openMarketStatus(COURSES[2], ''), 'no');
  assert.equal(openMarketStatus(COURSES[3], ''), 'no');
  assert.equal(openMarketStatus(COURSES[4], CBS), 'no');
  assert.equal(openMarketStatus(COURSES[4], ''), 'unknown');
});

test('start date sort: soonest upcoming first, then past, then undated', () => {
  const all = filterCourses(COURSES, state({ past: true, running: true }), { today: TODAY });
  assert.deepEqual(ids(sortCourses(all, 'start', { today: TODAY })), ['3', '2', '1', '6', '4', '5']);
  assert.deepEqual(ids(sortCourses(all, '-start', { today: TODAY })), ['6', '1', '2', '3', '4', '5']);
});

test('other sorts put missing values last', () => {
  const all = filterCourses(COURSES, state({ past: true, running: true }), { today: TODAY });
  assert.deepEqual(ids(sortCourses(all, '-ects', { today: TODAY })), ['3', '1', '6', '4', '2', '5']);
  assert.deepEqual(ids(sortCourses(all, 'ects', { today: TODAY })), ['2', '4', '1', '6', '3', '5']);
  assert.deepEqual(ids(sortCourses(all, 'deadline', { today: TODAY })), ['1', '2', '3', '6', '4', '5']);
  assert.deepEqual(ids(sortCourses(all, 'title', { today: TODAY })), ['4', '1', '3', '5', '6', '2']);
  assert.deepEqual(ids(sortCourses(all, 'university', { today: TODAY })), ['6', '1', '3', '5', '2', '4']);
});

test('course and registration status', () => {
  const [bayes, interview, finance, writing, ml] = COURSES;
  assert.equal(timeStatus(bayes, TODAY), 'upcoming');
  assert.equal(timeStatus(finance, TODAY), 'in_progress');
  assert.equal(timeStatus(writing, TODAY), 'past');
  assert.equal(timeStatus(ml, TODAY), 'unknown');
  assert.equal(registrationStatus(bayes, TODAY), 'open');
  assert.equal(registrationStatus(interview, TODAY), 'closed');
  assert.equal(registrationStatus(ml, TODAY), null);
});

test('a course without an end date ends on its start date', () => {
  const [oneDay] = prepareCourses([course({ id: '9', title: 'One day', start_date: TODAY })]);
  assert.equal(timeStatus(oneDay, TODAY), 'in_progress');
  assert.equal(timeStatus(oneDay, '2026-06-16'), 'past');
});

test('groupByMonth groups consecutive courses by start month', () => {
  const sorted = sortCourses(COURSES, 'start', { today: TODAY });
  assert.deepEqual(groupByMonth(sorted).map(g => [g.key, g.items.length]),
    [['2026-06', 1], ['2026-07', 1], ['2026-09', 1], ['2026-10', 1], ['2026-03', 1], ['', 1]]);
});

test('URL state round-trips, including names with commas', () => {
  const original = state({
    q: 'bayes models', university: ['Aarhus University', CBS], school: ['Graduate School, Arts at Aarhus University'],
    ectsMin: 2.5, ectsMax: 10, from: '2026-09-01', to: '2026-12-31', home: 'University of Copenhagen',
    free: true, running: true, past: true, sort: '-ects', view: 'timeline',
  });
  assert.deepEqual(stateFromQuery(queryFromState(original)), original);
  assert.equal(queryFromState(state({})), '');
});

test('URL state ignores malformed values', () => {
  const parsed = stateFromQuery('?sort=evil&from=yesterday&ects_min=abc&view=grid&uni=');
  assert.equal(parsed.sort, '');
  assert.equal(parsed.from, '');
  assert.equal(parsed.ectsMin, null);
  assert.equal(parsed.view, 'list');
  assert.deepEqual(parsed.university, []);
});

test('sorting is automatic until chosen: best match while searching, soonest first otherwise', () => {
  assert.equal(effectiveSort(state({})), 'start');
  assert.equal(effectiveSort(state({ q: 'bayes' })), 'relevance');
  assert.equal(effectiveSort(state({ q: '  ' })), 'start');
  assert.equal(effectiveSort(state({ q: 'bayes', sort: 'title' })), 'title');
  assert.equal(effectiveSort(state({ sort: 'start', q: 'bayes' })), 'start');
});

test('runSearch reports which words in the data each query word matched', () => {
  const { terms } = runSearch(INDEX, 'baysian jensen');
  assert.ok(terms.get('baysian').has('bayesian'));
  assert.ok(terms.get('jensen').has('jensen'));
  assert.equal(runSearch(INDEX, ''), null);
});

test('highlightParts marks whole matched words and keeps the original text', () => {
  const parts = highlightParts('Bayesian Statistics, for Ecologists', new Set(['bayesian', 'ecologists']));
  assert.deepEqual(parts, [
    { text: 'Bayesian', match: true },
    { text: ' Statistics, for ', match: false },
    { text: 'Ecologists', match: true },
  ]);
  assert.deepEqual(highlightParts('Søren Ørsted', new Set(['orsted'])),
    [{ text: 'Søren ', match: false }, { text: 'Ørsted', match: true }]);
  assert.deepEqual(highlightParts('No match here', new Set(['xyz'])), [{ text: 'No match here', match: false }]);
});

test('a description excerpt appears only for words not visible on the card', () => {
  const learning = runSearch(INDEX, 'learning').terms;
  assert.equal(excerptFor(COURSES[4], learning), null); // "Learning" is in the title
  assert.equal(excerptFor(COURSES[1], learning), 'Learning by doing.'); // only in the description
  const long = `${'word '.repeat(60)}Bayesian models ${'word '.repeat(60)}`;
  const excerpt = excerptAround(long, new Set(['bayesian']));
  assert.ok(excerpt.startsWith('…') && excerpt.endsWith('…') && excerpt.includes('Bayesian models'));
  assert.ok(excerpt.length < 200);
  assert.equal(excerptAround('Nothing relevant', new Set(['bayesian'])), null);
});

test('hiddenMatches counts what each relaxed setting would reveal', () => {
  const finance = state({ q: 'finance' }); // course 3 is underway on TODAY
  const matches = search(INDEX, finance.q);
  const shown = filterCourses(COURSES, finance, { today: TODAY, matches }).length;
  assert.equal(shown, 0);
  assert.deepEqual(hiddenMatches(COURSES, finance, { today: TODAY, matches, shown }), { running: 1, past: 0, filtered: 0 });

  const aarhus = state({ university: ['Aarhus University'] });
  const aarhusShown = filterCourses(COURSES, aarhus, { today: TODAY }).length;
  assert.deepEqual(hiddenMatches(COURSES, aarhus, { today: TODAY, shown: aarhusShown }), { running: 0, past: 0, filtered: 2 });
});
