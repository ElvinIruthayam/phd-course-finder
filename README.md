# PhD Course Finder

A fast, static finder for PhD courses at Danish universities, built on the public data at
[phdcourses.dk](https://phdcourses.dk/). It adds forgiving search (typos and partial words), filters that
combine, sorting by date, course status, a timeline view, shareable URLs, saved searches, and an English and
Danish interface.

**This is an unofficial interface.** The authoritative information is on phdcourses.dk and at each
university. Every course links to its official page.

## How it works

```
GitHub Actions, daily                                   GitHub Pages
┌──────────────────────────────────────────────┐        ┌──────────────────────────────┐
│ fetch_courses.py → validate_data.py → commit │ ─────▶ │ index.html loads             │
│ (polite scrape)    (schema, 50% guard)       │ deploy │ data/courses.json once, then │
└──────────────────────────────────────────────┘        │ searches and sorts in-browser│
                                                        └──────────────────────────────┘
```

phdcourses.dk has no export or API, so a scheduled workflow scrapes it, validates the result and commits
`data/courses.json`. The site is plain HTML, CSS and JavaScript modules: no framework, no build step, no
runtime dependencies, about 45 KB of JavaScript before compression.

## Repository layout

```
.github/workflows/
  update-data.yml     daily scrape → validate → commit → deploy
  deploy.yml          tests, then deploy to GitHub Pages (also runs on every push to main)
css/styles.css
data/courses.json     the scraped data (a placeholder until the first run)
index.html
js/
  app.js              page: loading, rendering, events, saved searches
  i18n.js             interface text in English and Danish
  logic.js            search, filters, sorting, URL state (pure functions, tested)
scripts/
  fetch_courses.py    the scraper
  validate_data.py    checks run before committing
tests/
  i18n.test.js, logic.test.js      node --test
  test_fetch_courses.py            python -m unittest
package.json          only marks js/ as ES modules for the tests; nothing to install
requirements.txt      pinned scraper dependencies
```

## Local setup

You need Python 3.10 or newer, and Node.js 20 or newer for the frontend tests.

```sh
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Preview the site with any static server from the repository root:

```sh
python -m http.server 8000
# open http://localhost:8000/
```

Until the first scrape, `data/courses.json` is an empty placeholder and the page says so.

Run the tests:

```sh
node --test                              # frontend logic and translations
python -m unittest discover -s tests     # scraper parsing
```

## Running the scraper

```sh
python scripts/fetch_courses.py --course 140195       # parse one course page, print the result, write nothing
python scripts/fetch_courses.py --max-requests 40     # a short trial run
python scripts/fetch_courses.py                       # a full run (about 300 courses: roughly 10–15 minutes)
```

Set your contact details in the User-Agent so the site's operators can reach you. Locally:

```sh
export SCRAPER_USER_AGENT="PhDCourseFinder/1.0 (+https://github.com/you/your-repo; you@example.com)"
```

In the workflow it is set automatically to your repository's URL.

Don't commit data from a short local trial run: restore it with `git checkout data/courses.json`.

What a run does:

1. **Reads robots.txt** and stops (exit code 2) if it forbids the start page or course pages, or if it cannot
   be read at all. A 404 means no rules are published. A `Crawl-delay` longer than 1.5 seconds is honoured.
2. **Discovers courses** from the start page's "Upcoming courses", the sitemap if there is one, and the site's
   own search form: once without filters, then once per University option and once per Area option. Course
   pages don't show university or region, so those per-option results are where those fields come from.
3. **Fetches each course page**, with at least 1.5 s between requests and at most 1,000 requests per run
   (retries included). Failed requests are retried with exponential backoff; 429 and 5xx responses back off
   longer and respect `Retry-After`.
4. **Caches** raw HTML in `cache/courses/{id}_{date}.html`. A page fetched today is never fetched again
   today; past courses are never re-fetched; others are re-fetched with `If-None-Match`/`If-Modified-Since`.
   The workflow keeps `cache/` between runs with `actions/cache`.
5. **Parses defensively.** Missing values become `null`; nothing is guessed. Pages that don't look as
   expected are logged; if more than half do, the run stops without writing anything.
6. **Keeps disappeared courses** for 30 days with `"status": "removed"`, then drops them. If discovery was
   incomplete (a listing failed, or the request cap was hit), no course is marked as removed that day.

## The daily schedule

`.github/workflows/update-data.yml` runs every day at 04:17 UTC (05:17 or 06:17 in Copenhagen). It
installs the requirements, restores the page cache, runs the scraper and the validator, and commits
`data/courses.json` if something changed. After a commit it calls `deploy.yml` to publish the site.
Only one update can run at a time.

The validator refuses to commit when:

- the file does not match the schema, or a course lacks a valid `id` and `source_url`;
- the number of active courses fell below half of the previous run. A site redesign or outage then leaves
  the last good data online instead of wiping it.

The data file changes a little every day (`last_seen`), so the validator ignores that field when deciding
whether to commit. It still commits at least every 48 hours, so the site's "data may be stale" warning
(after 3 days) only appears when updates have actually stopped.

GitHub pauses scheduled workflows in public repositories after 60 days without activity. The regular data
commits normally count as activity; if the schedule is ever paused, re-enable it on the Actions tab.

### Run it by hand

On GitHub: **Actions** → **Update course data** → **Run workflow**. Or with the GitHub CLI:

```sh
gh workflow run update-data.yml
```

If the validator blocked a commit because active courses fell by half, and you have checked on
phdcourses.dk that the drop is real, run it by hand with **allow_drop** ticked.

### Logs and notifications

Open **Actions** → **Update course data** → the run → **scrape** → **Run scraper**. Errors also appear as
annotations at the top of the run page, and the **Validate** step writes a one-line summary.

A failed run shows a red ✗ and GitHub emails you. For scheduled workflows the email goes to whoever last
changed the `cron` line. Check **Settings → Notifications → Actions** if nothing arrives. The site keeps
serving the last good data until a run succeeds.

## Enabling GitHub Pages

1. Push the repository to GitHub, with `main` as the default branch.
2. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
3. Push any commit to `main`, or run **Deploy site** from the Actions tab. The site appears at
   `https://USERNAME.github.io/REPO/`.

All paths in the site are relative, so it works at that project URL, at a user site, or on a custom
domain without configuration.

If `main` is protected so that changes need a pull request, the workflow's data commit will be rejected.
Allow GitHub Actions to push to `main`, or remove that rule.

## Data format

`data/courses.json`:

```json
{
  "generated_at": "2026-11-27T05:17:41+01:00",
  "source": "https://phdcourses.dk",
  "course_count": 312,
  "courses": [
    {
      "id": "140195",
      "title": "Multivariate Data Analysis",
      "description": "Aim and Content\n…",
      "teachers": ["Associate Professor Åsmund Rinnan"],
      "university": "University of Copenhagen",
      "phd_school": "PhD School at the Faculty of SCIENCE at University of Copenhagen",
      "area": "Copenhagen",
      "ects": 2.5,
      "language": null,
      "start_date": "2026-11-30",
      "end_date": "2026-12-04",
      "registration_deadline": null,
      "location": "Department of Food Science",
      "format": null,
      "open_market": true,
      "source_url": "https://phdcourses.dk/Course/140195",
      "status": "active",
      "last_seen": "2026-11-27"
    }
  ]
}
```

Dates are ISO 8601. Date-only values are calendar days in Europe/Copenhagen; values with a time of day carry
the Copenhagen offset. `end_date` is `null` for single-day courses. `open_market` is `true` or `false` only
when the page says so explicitly. Language, format and registration deadline are filled only when the
page labels them.

## Adding a university

Usually nothing is needed: the scraper submits the search form once per option in the site's University
filter, so a new university is picked up automatically. Two lists may want updating:

- `UNIVERSITY_HINTS` in `scripts/fetch_courses.py`: name fragments used when a course was not tagged by
  the per-university search, for example `"Greenland": "University of Greenland"`.
- `UNIVERSITIES` in `js/app.js`: the choices for "My university", so students can pick theirs even when
  it currently lists no courses.

## Adding a field

Example: keep each course's registration link, shown under the "Link" heading on course pages.

1. In `scripts/fetch_courses.py`, add `"link": "registration_url"` to `SIDEBAR_LABELS` and
   `"registration_url"` to `COURSE_FIELDS`. A text field whose name matches a label is copied as is.
   Numbers, dates and lists need parsing in `parse_course()` (see `ects` and `teachers`) and a type check in
   `check_course()` in `scripts/validate_data.py`.
2. Show it: add a row to `facts()` in `js/app.js`, plus `'fact.registration_url'` in both languages in
   `js/i18n.js`.
3. To filter on it, add it to `FACETS` in `js/logic.js` and add a matching
   `<fieldset data-facet="…">` in `index.html`.
4. Add a test, and check a page with `--course`.

Records from earlier runs get the new field as `null` until their pages are fetched again.

## When a run fails

Most failures mean phdcourses.dk changed its HTML. Start by reproducing it locally with a real course ID:

```sh
python scripts/fetch_courses.py --course 140195 -v
```

Then match the error to the code to update:

| Log message | What to update in `scripts/fetch_courses.py` |
|---|---|
| `robots.txt … disallows` | Nothing. Stop scraping and ask the site's operators. Don't work around it. |
| `No search form with filters` | `find_search_form()`, `read_form()`, `classify_select()` |
| `Listing …: 0 course(s)` or `The search returned no course links` | `crawl_listing()`, `COURSE_PATH`, `PAGINATION_LINK`; the search may now need a keyword, use POST, or load results with JavaScript |
| `does not look as expected: no course title` | the title lookup at the top of `parse_course()` (first `h2`, then `<title>`) |
| `does not look as expected: no labelled fields` | `SIDEBAR_LABELS` (heading texts such as "Course dates") and the heading tags searched in `parse_course()` |
| `Could not read dates from '…'` | `DATE_PATTERNS` and `MONTHS` |
| `did not have the expected structure … Nothing was written` | all of `parse_course()`; compare a fresh page with `cache/courses/*.html` from an earlier run |
| Validator: `Active courses fell from X to Y` | check phdcourses.dk; if the drop is real, run the workflow by hand with **allow_drop** |
| Validator: schema problems | the field named in the message, in `parse_course()` |

After a fix, run the unit tests, update the fixture in `tests/test_fetch_courses.py` if the markup changed,
and run the workflow by hand.

## Being a good guest

The scraper identifies itself, follows robots.txt, waits between requests, backs off when asked and
re-fetches as little as possible. Before the first scheduled run, read
[phdcourses.dk/robots.txt](https://phdcourses.dk/robots.txt) and the site's terms of use. If the operators
object, disable the workflow (**Actions → Update course data → ⋯ → Disable workflow**).
