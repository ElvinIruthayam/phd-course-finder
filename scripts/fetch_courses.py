#!/usr/bin/env python3
"""Scrape phdcourses.dk into data/courses.json.

phdcourses.dk has no export or API, so this reads its public HTML, politely:

* Discovery: the start page's "Upcoming courses", the sitemap (if there is one),
  and the site's own search form, submitted once without filters and once per
  University and Area option. Course pages do not show university or area, so
  those per-option listings are also where those two fields come from.
* Details: each /Course/{id} page, parsed into the fields listed in README.md.

Usage:
    python scripts/fetch_courses.py                     # full run
    python scripts/fetch_courses.py --max-requests 40   # quick local trial
    python scripts/fetch_courses.py --course 140195     # parse one page, print JSON

Exit codes: 0 = data written; 1 = scrape failed, nothing written;
2 = robots.txt blocks the paths we need, or could not be read.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import sys
import time
from datetime import date, datetime
from datetime import time as clock
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup, NavigableString, Tag

BASE_URL = "https://phdcourses.dk"
REQUIRED_PATHS = ["/", "/Course/1"]
TZ = ZoneInfo("Europe/Copenhagen")
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT / "data" / "courses.json"
CACHE_DIR = ROOT / "cache"
DEFAULT_USER_AGENT = "PhDCourseFinder/1.0 (+https://github.com/USERNAME/REPO)"

MIN_DELAY = 1.5             # seconds between requests; --delay can raise it, never lower it
MAX_REQUESTS = 1000         # per run, retries included
MAX_ATTEMPTS = 4
TIMEOUT = (10, 30)          # connect, read (seconds)
MAX_LISTING_PAGES = 100     # per search, in case pagination loops
REMOVED_RETENTION_DAYS = 30
MISMATCH_LIMIT = 0.5        # abort if more than half the course pages look unfamiliar

# Output fields, in order. To add one, see README "Adding a field".
COURSE_FIELDS = [
    "id", "title", "description", "teachers", "university", "phd_school", "area", "ects",
    "language", "start_date", "end_date", "registration_deadline", "location", "format",
    "open_market", "source_url", "status", "last_seen",
]

# ---------------------------------------------------------------------------
# What the HTML looks like. When phdcourses.dk changes its markup, these
# tables and parse_course() are what to update (see README).
# ---------------------------------------------------------------------------

# Labels that may appear inside the course description, as "Label: value" or as
# a line of their own followed by the value. Keys are lower case, no colon.
BODY_LABELS = {
    "language": "language", "teaching language": "language", "language of instruction": "language",
    "sprog": "language", "undervisningssprog": "language",
    "format": "format", "teaching format": "format", "course format": "format",
    "undervisningsform": "format",
    "registration deadline": "registration_deadline", "deadline for registration": "registration_deadline",
    "deadline for enrolment": "registration_deadline", "enrolment deadline": "registration_deadline",
    "application deadline": "registration_deadline", "deadline": "registration_deadline",
    "tilmeldingsfrist": "registration_deadline", "ansøgningsfrist": "registration_deadline",
}

# Headings in the right-hand column of a course page ("Course dates", "ECTS", ...).
SIDEBAR_LABELS = {
    "course dates": "dates", "course date": "dates", "dates": "dates", "date": "dates",
    "kursusdatoer": "dates", "datoer": "dates", "dato": "dates",
    "lecturer": "teachers", "lecturers": "teachers", "teacher": "teachers", "teachers": "teachers",
    "underviser": "teachers", "undervisere": "teachers",
    "place/venue": "venue", "venue": "venue", "place": "venue", "sted": "venue",
    "city": "city", "by": "city",
    "ects": "ects", "ects points": "ects", "ects-point": "ects",
    **BODY_LABELS,
}

# Page furniture that is never a course title.
IGNORED_HEADINGS = {"cookie consent", "phd courses in denmark", "search", "search for phd courses"}

# Fragments of PhD school names -> university, named as in the site's University filter.
# Only used when the per-university listings did not tag a course. Longer fragments
# are matched first, so "IT University of Copenhagen" is not read as "University of Copenhagen".
UNIVERSITY_HINTS = {
    "Copenhagen Business School": "Copenhagen Business School",
    "CBS": "Copenhagen Business School",
    "IT University of Copenhagen": "IT University of Copenhagen",
    "University of Copenhagen": "University of Copenhagen",
    "UCPH": "University of Copenhagen",
    "Copenhagen Graduate School of Social Sciences": "University of Copenhagen",
    "Technical University of Denmark": "Technical University of Denmark",
    "DTU": "Technical University of Denmark",
    "Aarhus School of Architecture": "Aarhus School of Architecture",
    "Aarhus University": "Aarhus University",
    "Aarhus BSS": "Aarhus University",
    "Aalborg University": "Aalborg University",
    "Aalborg Universitet": "Aalborg University",
    "Roskilde University": "Roskilde University",
    "University of Southern Denmark": "University of Southern Denmark",
    "Greenland": "University of Greenland",
    "Royal Danish Academy": "The Royal Danish Academy",
    "Design school Kolding": "Design school Kolding",
}

COURSE_PATH = re.compile(r"^/Course/(\d+)/?$", re.IGNORECASE)
PAGINATION_LINK = re.compile(r"[?&](?:page|p|pageindex|pagenumber|side)=\d+", re.IGNORECASE)
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
BLOCK_TAGS = HEADINGS | {"p", "div", "br", "li", "ul", "ol", "tr", "table", "section", "article",
                         "blockquote", "dd", "dt"}
SKIP_TEXT_IN = {"script", "style", "noscript", "template"}

MONTHS = {
    "january": 1, "januar": 1, "jan": 1, "february": 2, "februar": 2, "feb": 2,
    "march": 3, "marts": 3, "mar": 3, "april": 4, "apr": 4, "may": 5, "maj": 5,
    "june": 6, "juni": 6, "jun": 6, "july": 7, "juli": 7, "jul": 7, "august": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9, "october": 10, "oktober": 10, "oct": 10, "okt": 10,
    "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_MON = r"[A-Za-zæøåÆØÅ]{3,10}"
_TIME = r"(?:\s*(?:,|at|kl\.?)?\s*(?P<H>\d{1,2})[:.](?P<M>\d{2})\b)?"
# Most specific first; each match is blanked out before the next pattern runs.
DATE_PATTERNS = [
    # 30 November - 4 December 2026
    re.compile(rf"\b(?P<d1>\d{{1,2}})\.?\s+(?P<mon1>{_MON})\.?\s*[-–]\s*(?P<d2>\d{{1,2}})\.?\s+(?P<mon2>{_MON})\.?,?\s+(?P<y>\d{{4}})"),
    # 1-3 December 2026, 1.-3. december 2026
    re.compile(rf"\b(?P<d1>\d{{1,2}})\.?\s*[-–]\s*(?P<d2>\d{{1,2}})\.?\s+(?P<mon>{_MON})\.?,?\s+(?P<y>\d{{4}})"),
    # 2026-12-01
    re.compile(r"\b(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})" + _TIME),
    # 01.12.2026, 01/12/2026, 01-12-2026 (day first, as in Denmark)
    re.compile(r"\b(?P<d>\d{1,2})[./-](?P<m>\d{1,2})[./-](?P<y>\d{4})" + _TIME),
    # 1 December 2026, 1. december 2026
    re.compile(rf"\b(?P<d>\d{{1,2}})\.?\s+(?P<mon>{_MON})\.?,?\s+(?P<y>\d{{4}})" + _TIME),
    # December 1, 2026
    re.compile(r"\b(?P<mon>[A-Za-z]{3,10})\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<y>\d{4})" + _TIME),
]

OPEN_MARKET_NO = re.compile(
    r"\bnot\s+(?:part\s+of|included\s+in|covered\s+by|offered\s+(?:on|in|under))\s+the\s+open[\s-]market"
    r"|\bikke\s+(?:en\s+del\s+af|omfattet\s+af)\s+(?:det\s+)?åbne\s+marked", re.IGNORECASE)
OPEN_MARKET_YES = re.compile(
    r"\b(?:part\s+of|included\s+in|covered\s+by|offered\s+(?:on|in|under))\s+the\s+open[\s-]market"
    r"|\bomfattet\s+af\s+(?:det\s+)?åbne\s+marked"
    r"|\bopen[\s-]market\b[^\n]{0,15}?\bDKK\s*0\b(?![.,]\d)", re.IGNORECASE)

log = logging.getLogger("fetch_courses")


# ---------------------------------------------------------------------------
# Polite HTTP
# ---------------------------------------------------------------------------

class FetchError(Exception):
    """A request failed after retries, or returned an unusable response."""


class Disallowed(FetchError):
    """robots.txt does not allow this URL."""


class BudgetExhausted(Exception):
    """The per-run request cap was reached."""


def retry_after(resp: requests.Response) -> float:
    value = resp.headers.get("Retry-After", "").strip()
    return float(value) if value.isdigit() else 0.0


class Fetcher:
    def __init__(self, user_agent: str, max_requests: int, delay: float = MIN_DELAY):
        self.user_agent = user_agent
        self.max_requests = max_requests
        self.delay = max(MIN_DELAY, delay)
        self.count = 0
        self.robots: RobotFileParser | None = None
        self._last = 0.0
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en,da;q=0.8",
        })

    def load_robots(self) -> None:
        """Read robots.txt. 404 means no rules; 401/403 means everything is off limits."""
        url = BASE_URL + "/robots.txt"
        resp = self._send("GET", url)
        parser = RobotFileParser(url)
        if resp.status_code in (401, 403):
            log.error("robots.txt returned HTTP %s, which means crawling is not allowed.", resp.status_code)
            parser.disallow_all = True
        elif 400 <= resp.status_code < 500:
            log.info("No robots.txt (HTTP %s); no crawl rules published.", resp.status_code)
            parser.allow_all = True
        elif resp.status_code == 200:
            parser.parse(resp.text.splitlines())
        else:
            raise FetchError(f"robots.txt returned HTTP {resp.status_code}")
        self.robots = parser
        crawl_delay = parser.crawl_delay(self.user_agent)
        if crawl_delay and float(crawl_delay) > self.delay:
            self.delay = float(crawl_delay)
            log.info("Using robots.txt crawl-delay of %ss.", crawl_delay)

    def allowed(self, url: str) -> bool:
        return self.robots is not None and self.robots.can_fetch(self.user_agent, url)

    def request(self, method: str, url: str, **kwargs) -> requests.Response:
        if not self.allowed(url):
            raise Disallowed(f"robots.txt disallows {url}")
        return self._send(method, url, **kwargs)

    def page(self, method: str, url: str, **kwargs) -> requests.Response:
        resp = self.request(method, url, **kwargs)
        if resp.status_code != 200:
            raise FetchError(f"{method} {resp.url}: HTTP {resp.status_code}")
        return resp

    def _send(self, method: str, url: str, **kwargs) -> requests.Response:
        problem = "no attempt made"
        for attempt in range(MAX_ATTEMPTS):
            if self.count >= self.max_requests:
                raise BudgetExhausted(f"request cap of {self.max_requests} reached")
            wait = self._last + self.delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.count += 1
            pause = 5.0 * 2 ** attempt
            try:
                resp = self.session.request(method, url, timeout=TIMEOUT, **kwargs)
            except requests.RequestException as e:
                problem = type(e).__name__
            else:
                if resp.status_code != 429 and resp.status_code < 500:
                    return resp
                problem = f"HTTP {resp.status_code}"
                pause = max(pause, retry_after(resp))
            finally:
                self._last = time.monotonic()
            if attempt + 1 < MAX_ATTEMPTS:
                pause = min(300.0, pause + random.uniform(0, 1))
                log.warning("%s %s: %s; backing off %.0fs", method, url, problem, pause)
                time.sleep(pause)
        raise FetchError(f"{method} {url}: {problem} after {MAX_ATTEMPTS} attempts")


# ---------------------------------------------------------------------------
# Raw HTML cache
# ---------------------------------------------------------------------------

class HtmlCache:
    """Course pages as cache/courses/{id}_{fetched-date}.html; ETag and Last-Modified in cache/index.json."""

    def __init__(self, root: Path):
        self.dir = root / "courses"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index_path = root / "index.json"
        try:
            self.index = json.loads(self.index_path.read_text("utf-8"))
        except (OSError, ValueError):
            self.index = {}

    def get(self, cid: str) -> dict | None:
        entry = self.index.get(cid)
        return entry if entry and (self.dir / entry["file"]).exists() else None

    def read(self, cid: str) -> str | None:
        entry = self.get(cid)
        return (self.dir / entry["file"]).read_text("utf-8") if entry else None

    def store(self, cid: str, day: date, html: str, etag: str | None, last_modified: str | None) -> None:
        self.drop(cid)
        name = f"{cid}_{day.isoformat()}.html"
        (self.dir / name).write_text(html, "utf-8")
        self.index[cid] = {"file": name, "fetched": day.isoformat(), "etag": etag, "last_modified": last_modified}

    def touch(self, cid: str, day: date) -> None:
        """The server said 304 Not Modified: re-key the cached copy to today."""
        entry = self.index[cid]
        name = f"{cid}_{day.isoformat()}.html"
        (self.dir / entry["file"]).rename(self.dir / name)
        entry.update(file=name, fetched=day.isoformat())

    def drop(self, cid: str) -> None:
        entry = self.index.pop(cid, None)
        if entry:
            (self.dir / entry["file"]).unlink(missing_ok=True)

    def prune(self, keep: set[str]) -> None:
        for cid in set(self.index) - keep:
            self.drop(cid)

    def save(self) -> None:
        self.index_path.write_text(json.dumps(self.index, indent=1, sort_keys=True), "utf-8")


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def label_key(text: str) -> str:
    text = re.sub(r"^[\s•*\-–]+", "", text)
    return re.sub(r"\s+", " ", text).strip().rstrip(":").strip().lower()


def tidy(text: str) -> str:
    lines = (re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.replace("\xa0", " ").split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def is_heading(el) -> bool:
    return isinstance(el, Tag) and el.name in HEADINGS


def text_until(start: Tag, stop) -> str:
    """Text that follows `start` in document order (not inside it), up to the first element where stop(el)."""
    inside = {id(el) for el in start.descendants}
    parts: list[str] = []
    for el in start.next_elements:
        if id(el) in inside:
            continue
        if isinstance(el, Tag):
            if stop(el):
                break
            if el.name in BLOCK_TAGS:
                parts.append("\n")
            if el.name == "li":
                parts.append("• ")
        elif type(el) is NavigableString and el.parent is not None and el.parent.name not in SKIP_TEXT_IN:
            parts.append(str(el))
    return tidy("".join(parts))


def find_dates(text: str | None) -> list[tuple[date, clock | None]]:
    """All dates in `text`, in reading order. Unparseable fragments are skipped, never guessed."""
    if not text:
        return []
    found: list[tuple[int, date, clock | None]] = []
    masked = text
    for pattern in DATE_PATTERNS:
        for m in pattern.finditer(masked):
            dates = _dates_in_match(m.groupdict())
            if dates:  # a failed match (e.g. "and" read as a month) leaves the text for later patterns
                found.extend((m.start(), d, t) for d, t in dates)
                masked = masked[:m.start()] + " " * (m.end() - m.start()) + masked[m.end():]
    return [(d, t) for _, d, t in sorted(found, key=lambda item: item[0])]


def _dates_in_match(g: dict) -> list[tuple[date, clock | None]]:
    def month(name: str | None) -> int | None:
        return MONTHS.get(name.lower().rstrip(".")) if name else None

    try:
        year = int(g["y"])
        if not 2000 <= year <= 2100:
            return []
        if g.get("d1"):  # a range
            m2 = month(g.get("mon2") or g.get("mon"))
            m1 = month(g.get("mon1")) or m2
            if not (m1 and m2):
                return []
            first_year = year - 1 if m1 > m2 else year  # "28 December - 3 January 2027"
            return [(date(first_year, m1, int(g["d1"])), None), (date(year, m2, int(g["d2"])), None)]
        m = int(g["m"]) if g.get("m") else month(g.get("mon"))
        if not m:
            return []
        at = clock(int(g["H"]), int(g["M"])) if g.get("H") else None
        return [(date(year, m, int(g["d"])), at)]
    except ValueError:  # 31 February, 25:00 and the like
        return []


def date_range(text: str | None) -> tuple[str | None, str | None]:
    days = sorted({d for d, _ in find_dates(text)})
    if not days:
        if text:
            log.warning("Could not read dates from %r", text[:80])
        return None, None
    return days[0].isoformat(), (days[-1].isoformat() if len(days) > 1 else None)


def first_date(text: str | None) -> str | None:
    """ISO date, or an ISO date-time in Europe/Copenhagen when a time of day is given."""
    dates = find_dates(text)
    if not dates:
        return None
    day, at = dates[0]
    return datetime.combine(day, at, tzinfo=TZ).isoformat() if at else day.isoformat()


def parse_ects(text: str | None) -> int | float | None:
    m = re.search(r"\d+(?:[.,]\d+)?", text or "")
    if not m:
        return None
    value = float(m.group().replace(",", "."))
    if not 0 < value <= 60:
        log.warning("Ignoring implausible ECTS value %r", text)
        return None
    return int(value) if value.is_integer() else value


def split_people(text: str | None) -> list[str] | None:
    if not text:
        return None
    parts = re.split(r"\s*(?:[,;\n•]|\band\b|\bog\b|&)\s*", text)
    people = [p.strip(" .") for p in parts if p.strip(" .")]
    return people or None


def university_from_school(school: str | None) -> str | None:
    """University named in a PhD school's name; None when absent or ambiguous."""
    if not school:
        return None
    text, found = school, set()
    for hint in sorted(UNIVERSITY_HINTS, key=len, reverse=True):
        pattern = re.compile(rf"\b{re.escape(hint)}\b", re.IGNORECASE)
        if pattern.search(text):
            found.add(UNIVERSITY_HINTS[hint])
            text = pattern.sub(" ", text)
    return found.pop() if len(found) == 1 else None


def detect_open_market(text: str | None) -> bool | None:
    """True/False only when the page says so explicitly; otherwise None."""
    verdict = None
    for line in (text or "").splitlines():
        if OPEN_MARKET_NO.search(line):
            return False
        if re.search(r"\bnot\s+open[\s-]market", line, re.IGNORECASE):
            continue  # fee lines for students from schools outside the agreement
        if OPEN_MARKET_YES.search(line):
            verdict = True
    return verdict


def body_fields(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    lines = [line.strip() for line in text.splitlines()]
    for i, line in enumerate(lines):
        key, _, rest = line.partition(":")
        field = BODY_LABELS.get(label_key(key))
        if field and rest.strip():
            found.setdefault(field, rest.strip())
            continue
        field = BODY_LABELS.get(label_key(line))
        if field:
            value = next((later for later in lines[i + 1:] if later), None)
            if value and label_key(value) not in BODY_LABELS:
                found.setdefault(field, value)
    return found


def course_url(cid: str) -> str:
    return f"{BASE_URL}/Course/{cid}"


def parse_course(html: str, cid: str) -> tuple[dict, list[str]]:
    """Parse one course page. Returns (record, structural problems). Missing values are None."""
    soup = BeautifulSoup(html, "html.parser")
    problems: list[str] = []

    title_el = next((h for h in soup.find_all("h2") if label_key(h.get_text()) not in IGNORED_HEADINGS), None)
    title = tidy(title_el.get_text(" ")) if title_el else None
    if not title and soup.title:
        title = re.sub(r"\s*-\s*PhD courses in Denmark\s*$", "", soup.title.get_text(), flags=re.I).strip() or None
    if not title:
        problems.append("no course title")

    # The PhD school is the first h3 after the title, unless that h3 is a sidebar label.
    school_el = title_el.find_next("h3") if title_el else None
    if school_el is not None and label_key(school_el.get_text()) in SIDEBAR_LABELS:
        school_el = None
    phd_school = tidy(school_el.get_text(" ")) or None if school_el else None

    def end_of_description(el: Tag) -> bool:
        key = label_key(el.get_text()) if el.name in HEADINGS or el.name == "a" else ""
        return ((el.name in HEADINGS and (key in SIDEBAR_LABELS or key in IGNORED_HEADINGS))
                or (el.name == "a" and key in {"back", "tilbage"})
                or el.name == "footer")

    start = school_el or title_el
    description = (text_until(start, end_of_description) or None) if start else None

    fields: dict[str, str | None] = {}
    for heading in soup.find_all(list(HEADINGS)):
        field = SIDEBAR_LABELS.get(label_key(heading.get_text()))
        if field and not fields.get(field):
            fields[field] = text_until(heading, is_heading) or None
    if not fields:
        problems.append("no labelled fields such as 'Course dates' or 'ECTS'")
    for field, value in body_fields(description or "").items():
        if not fields.get(field):
            fields[field] = value

    start_date, end_date = date_range(fields.get("dates"))
    location = ", ".join(v for v in (fields.get("venue"), fields.get("city")) if v) or None

    # Text fields whose output name matches a label come straight through; parsed ones are overwritten below.
    record = {name: fields.get(name) for name in COURSE_FIELDS}
    record.update(
        id=cid,
        title=title,
        description=description,
        teachers=split_people(fields.get("teachers")),
        university=None,
        phd_school=phd_school,
        area=None,
        ects=parse_ects(fields.get("ects")),
        start_date=start_date,
        end_date=end_date,
        registration_deadline=first_date(fields.get("registration_deadline")),
        location=location,
        open_market=detect_open_market(description),
        source_url=course_url(cid),
        status="active",
        last_seen=None,
    )
    return record, problems


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

def on_site(url: str) -> bool:
    return urlparse(url).netloc.removeprefix("www.") == urlparse(BASE_URL).netloc


def course_ids(soup: BeautifulSoup, page_url: str) -> list[str]:
    ids = []
    for a in soup.find_all("a", href=True):
        url = urljoin(page_url, a["href"])
        m = COURSE_PATH.match(urlparse(url).path)
        if m and on_site(url):
            ids.append(m.group(1))
    return ids


def classify_select(select: Tag) -> str | None:
    key = f"{select.get('name', '')} {select.get('id', '')}".lower()
    options = [o.get_text(" ", strip=True) for o in select.find_all("option")]
    first = options[0].lower() if options else ""
    if "univ" in key or "universit" in first:
        return "university"
    if "school" in key or "school" in first:
        return "school"
    if "area" in key or "region" in key or "Jutland" in options:
        return "area"
    return None


def find_search_form(soup: BeautifulSoup) -> Tag | None:
    forms = [f for f in soup.find_all("form") if f.find("select")]
    return max(forms, key=lambda f: len(f.find_all("select")), default=None)


def read_form(form: Tag, page_url: str) -> tuple[str, str, dict[str, str], dict[str, tuple[str, list]]]:
    """The form's action, method, default field values, and the University/Area selects' options."""
    action = urljoin(page_url, form.get("action") or page_url)
    method = (form.get("method") or "get").lower()
    fields: dict[str, str] = {}
    filters: dict[str, tuple[str, list[tuple[str, str]]]] = {}
    for inp in form.find_all("input"):
        name, kind = inp.get("name"), (inp.get("type") or "text").lower()
        if not name or kind in {"submit", "button", "image", "reset", "file"}:
            continue
        if kind in {"checkbox", "radio"} and not inp.has_attr("checked"):
            continue
        fields[name] = inp.get("value", "")
    for select in form.find_all("select"):
        name = select.get("name")
        if not name:
            continue
        options = [(o.get("value", o.get_text(strip=True)), o.get_text(" ", strip=True), o.has_attr("selected"))
                   for o in select.find_all("option")]
        fields[name] = next((v for v, _, selected in options if selected), options[0][0] if options else "")
        kind = classify_select(select)
        if kind:
            real = [(v, label) for v, label, _ in options
                    if v.strip() not in {"", "0", "-1"} and not label.startswith("--")]
            filters[kind] = (name, real)
    submit = form.find(lambda t: t.name in {"button", "input"} and t.get("name")
                       and (t.get("type") or "submit").lower() == "submit")
    if submit:
        fields[submit["name"]] = submit.get("value", "")
    return action, method, fields, filters


def crawl_listing(fetcher: Fetcher, action: str, method: str, params: dict, label: str) -> list[str]:
    """Submit the search form once and follow its pagination links."""
    if method == "post":
        resp = fetcher.page("POST", action, data=params)
    else:
        resp = fetcher.page("GET", action, params=params)
    ids: list[str] = []
    seen, pending, pages = {resp.url}, [], 0
    while True:
        pages += 1
        soup = BeautifulSoup(resp.text, "html.parser")
        ids.extend(course_ids(soup, resp.url))
        for a in soup.find_all("a", href=True):
            url = urljoin(resp.url, a["href"])
            if PAGINATION_LINK.search(url) and on_site(url) and url not in seen and url not in pending:
                pending.append(url)
        if not pending or pages >= MAX_LISTING_PAGES:
            break
        url = pending.pop(0)
        seen.add(url)
        resp = fetcher.page("GET", url)
        seen.add(resp.url)
    log.info("Listing %s: %d page(s), %d course(s)", label, pages, len(set(ids)))
    return ids


def sitemap_ids(fetcher: Fetcher) -> list[str]:
    urls = (fetcher.robots.site_maps() if fetcher.robots else None) or [BASE_URL + "/sitemap.xml"]
    ids: list[str] = []
    for url in urls:
        try:
            resp = fetcher.request("GET", url)
        except FetchError:
            continue
        if resp.status_code == 200:
            ids += re.findall(r"/Course/(\d+)\s*</loc>", resp.text, re.IGNORECASE)
    if ids:
        log.info("Sitemap: %d course(s)", len(set(ids)))
    return ids


def discover(fetcher: Fetcher) -> tuple[dict[str, dict], bool]:
    """Return ({course_id: {"university": ..., "area": ...}}, whether every listing loaded)."""
    found: dict[str, dict] = {}
    complete = True

    def add(ids, **tags):
        for cid in ids:
            entry = found.setdefault(cid, {})
            for key, value in tags.items():
                entry.setdefault(key, value)

    home = fetcher.page("GET", BASE_URL + "/")
    soup = BeautifulSoup(home.text, "html.parser")
    add(course_ids(soup, home.url))
    add(sitemap_ids(fetcher))

    form = find_search_form(soup)
    if form is None:
        log.error("No search form with filters on %s. Update find_search_form() in fetch_courses.py.", BASE_URL)
        return found, False
    action, method, fields, filters = read_form(form, home.url)
    for kind in ("university", "area"):
        if kind not in filters:
            log.warning("No %s filter found in the search form; that field will come from fallbacks only.", kind)

    jobs = [("without filters", None, None, None, None)]
    for kind in ("university", "area"):
        name, options = filters.get(kind, (None, []))
        jobs += [(f"{kind}={label}", kind, name, value, label) for value, label in options]

    listed = 0
    for description, tag, name, value, label in jobs:
        params = dict(fields)
        if name:
            params[name] = value
        try:
            ids = crawl_listing(fetcher, action, method, params, description)
        except BudgetExhausted:
            log.error("Request cap reached during discovery; keeping known courses as they are.")
            return found, False
        except FetchError as e:
            log.error("Listing %s failed: %s", description, e)
            complete = False
            continue
        listed += len(ids)
        add(ids, **({tag: label} if tag else {}))
    if not listed:
        log.error("The search returned no course links at all; discovery is probably broken (see README).")
        complete = False
    return found, complete


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

def is_past(course: dict | None, today: date) -> bool:
    last_day = course and (course.get("end_date") or course.get("start_date"))
    return bool(last_day) and last_day[:10] < today.isoformat()


def course_html(fetcher: Fetcher, cache: HtmlCache, cid: str, prev: dict | None, today: date) -> str | None:
    """HTML for a course, from cache when it cannot have changed. None means the page is gone."""
    entry = cache.get(cid)
    if entry and (entry["fetched"] == today.isoformat() or is_past(prev, today)):
        return cache.read(cid)
    headers = {}
    if entry and entry.get("etag"):
        headers["If-None-Match"] = entry["etag"]
    if entry and entry.get("last_modified"):
        headers["If-Modified-Since"] = entry["last_modified"]
    resp = fetcher.request("GET", course_url(cid), headers=headers)
    if resp.status_code == 304 and entry:
        cache.touch(cid, today)
        return cache.read(cid)
    if resp.status_code in (404, 410) or not COURSE_PATH.match(urlparse(resp.url).path):
        return None
    if resp.status_code != 200:
        raise FetchError(f"{course_url(cid)}: HTTP {resp.status_code}")
    cache.store(cid, today, resp.text, resp.headers.get("ETag"), resp.headers.get("Last-Modified"))
    return resp.text


def load_previous(path: Path) -> dict[str, dict]:
    try:
        courses = json.loads(path.read_text("utf-8")).get("courses") or []
    except (OSError, ValueError, AttributeError):
        return {}
    return {str(c["id"]): {name: c.get(name) for name in COURSE_FIELDS} for c in courses if c.get("id")}


def run(args: argparse.Namespace) -> int:
    today = datetime.now(TZ).date()
    fetcher = Fetcher(args.user_agent, args.max_requests, args.delay)
    try:
        fetcher.load_robots()
    except (FetchError, BudgetExhausted) as e:
        log.error("Could not read robots.txt (%s). Stopping rather than crawling without knowing the rules.", e)
        return 2
    blocked = [p for p in REQUIRED_PATHS if not fetcher.allowed(BASE_URL + p)]
    if blocked:
        log.error("robots.txt at %s/robots.txt disallows %s for user agent %r. Stopping.",
                  BASE_URL, ", ".join(blocked), args.user_agent)
        return 2

    if args.course:
        record, problems = parse_course(fetcher.page("GET", course_url(args.course)).text, args.course)
        record["university"] = university_from_school(record["phd_school"])
        print(json.dumps({"record": record, "problems": problems}, ensure_ascii=False, indent=2))
        return 1 if problems else 0

    previous = load_previous(args.output)
    try:
        found, complete = discover(fetcher)
    except (FetchError, BudgetExhausted) as e:
        log.error("Could not load %s: %s", BASE_URL, e)
        return 1
    to_fetch = dict(found)
    if not complete:
        log.warning("Discovery was incomplete, so no course is marked as removed in this run.")
        for cid, prev in previous.items():
            if prev.get("status") != "removed":
                to_fetch.setdefault(cid, {})
    if not to_fetch:
        log.error("No courses found and no previous data to fall back on.")
        return 1

    cache = HtmlCache(CACHE_DIR)
    courses: dict[str, dict] = {}
    gone: set[str] = set()
    parsed = mismatched = 0
    for cid in sorted(to_fetch, key=int):
        prev = previous.get(cid)
        try:
            html = course_html(fetcher, cache, cid, prev, today)
        except (FetchError, BudgetExhausted) as e:
            html = cache.read(cid)
            if html is None:
                if prev:
                    log.warning("Course %s: %s; keeping the previous record.", cid, e)
                    courses[cid] = {**prev, "status": "active", "last_seen": today.isoformat()}
                else:
                    log.warning("Course %s: %s; skipped.", cid, e)
                continue
            log.warning("Course %s: %s; using the cached copy.", cid, e)
        if html is None:
            log.info("Course %s no longer exists on phdcourses.dk.", cid)
            gone.add(cid)
            continue
        record, problems = parse_course(html, cid)
        parsed += 1
        if problems:
            mismatched += 1
            log.warning("Course %s (%s) does not look as expected: %s", cid, course_url(cid), "; ".join(problems))
        tags, earlier = to_fetch[cid], prev or {}
        record["university"] = (tags.get("university") or university_from_school(record["phd_school"])
                                or earlier.get("university"))
        record["area"] = tags.get("area") or earlier.get("area")
        record["last_seen"] = today.isoformat()
        courses[cid] = record

    if parsed >= 10 and mismatched / parsed > MISMATCH_LIMIT:
        cache.save()
        log.error("%d of %d course pages did not have the expected structure. phdcourses.dk has probably "
                  "changed its HTML; see README 'When a run fails'. Nothing was written.", mismatched, parsed)
        return 1

    for cid, prev in previous.items():
        if cid in courses:
            continue
        if not complete and cid not in gone:
            courses[cid] = prev
            continue
        last_seen = date.fromisoformat(prev["last_seen"]) if prev.get("last_seen") else today
        if (today - last_seen).days > REMOVED_RETENTION_DAYS:
            log.info("Dropping course %s, unlisted since %s.", cid, last_seen)
            continue
        if prev.get("status") != "removed":
            log.info("Course %s is no longer listed; keeping it as removed for %d days.", cid, REMOVED_RETENTION_DAYS)
        courses[cid] = {**prev, "status": "removed"}

    cache.prune(set(courses))
    cache.save()
    ordered = sorted(courses.values(), key=lambda c: (c["start_date"] or "9999", int(c["id"])))
    payload = {
        "generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "source": BASE_URL,
        "course_count": len(ordered),
        "courses": ordered,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.output.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", "utf-8")
    os.replace(tmp, args.output)
    active = sum(c["status"] == "active" for c in ordered)
    log.info("Wrote %d courses (%d active) to %s using %d requests.", len(ordered), active, args.output, fetcher.count)
    return 0


class GitHubErrorAnnotations(logging.Handler):
    """Show errors on the workflow run page, not only inside the step log."""

    def emit(self, record: logging.LogRecord) -> None:
        print(f"::error::{self.format(record)}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="where to write the JSON")
    parser.add_argument("--max-requests", type=int, default=MAX_REQUESTS, help="request cap for this run")
    parser.add_argument("--delay", type=float, default=MIN_DELAY, help=f"seconds between requests (min {MIN_DELAY})")
    parser.add_argument("--user-agent", default=os.environ.get("SCRAPER_USER_AGENT") or DEFAULT_USER_AGENT)
    parser.add_argument("--course", help="fetch and parse a single course ID, print it, write nothing")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        handler = GitHubErrorAnnotations(logging.ERROR)
        handler.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(handler)
    if "USERNAME/REPO" in args.user_agent:
        log.warning("User-Agent still has the USERNAME/REPO placeholder; set SCRAPER_USER_AGENT or --user-agent.")
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
