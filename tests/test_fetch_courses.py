"""Tests for the parsing parts of scripts/fetch_courses.py. No network access.

Run: python -m unittest discover -s tests
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from fetch_courses import (  # noqa: E402
    COURSE_FIELDS, date_range, detect_open_market, find_search_form, first_date, parse_course, parse_ects,
    read_form, split_people, university_from_school,
)
from bs4 import BeautifulSoup  # noqa: E402

# Modelled on https://phdcourses.dk/Course/140195 as rendered in November 2026.
COURSE_PAGE = """<!doctype html><html><head><title>Multivariate Data Analysis -  PhD courses in Denmark</title></head>
<body>
<header><h1><a href="/">PhD Courses in Denmark</a></h1><ul><li><a href="/">Search</a></li></ul></header>
<div class="container"><div class="row">
 <div class="col-md-8">
  <h2>Multivariate Data Analysis</h2>
  <h3>PhD School at the Faculty of SCIENCE at University of Copenhagen</h3>
  <p><strong>Enrolment guidelines</strong><br>This is a toolbox course where 80% of the seats are reserved.</p>
  <p><strong>Language</strong><br>English</p>
  <p><strong>Course fee</strong><br>&bull; PhD student from Danish PhD school Open market: DKK 0<br>
  &bull; PhD student from Danish PhD school not Open market: DKK 3.000</p>
  <ul><li>Principal Component Analysis</li><li>Validation</li></ul>
  <a href="javascript:history.back()">Back</a>
 </div>
 <div class="col-md-4">
  <h3>Course dates</h3><p>30 November 2026 - 04 December 2026</p>
  <h3>Lecturer</h3><p>Associate Professor &Aring;smund Rinnan, Rasmus Bro and Jane Doe</p>
  <h3>Place/Venue</h3><p>Department of Food Science</p>
  <h3>City</h3><p></p>
  <h3>ECTS</h3><p>2,5 points</p>
  <h3>Link</h3><p><a href="https://phdcourses.ku.dk/x">https://phdcourses.ku.dk/x</a></p>
 </div>
</div></div>
<h2>Cookie consent</h2><p>By clicking "Accept Cookies" ...</p>
</body></html>"""


class ParseCourseTest(unittest.TestCase):
    def test_reads_every_field_present(self):
        record, problems = parse_course(COURSE_PAGE, "140195")
        self.assertEqual(problems, [])
        self.assertEqual(list(record), COURSE_FIELDS)
        self.assertEqual(record["title"], "Multivariate Data Analysis")
        self.assertEqual(record["phd_school"], "PhD School at the Faculty of SCIENCE at University of Copenhagen")
        self.assertEqual(record["start_date"], "2026-11-30")
        self.assertEqual(record["end_date"], "2026-12-04")
        self.assertEqual(record["teachers"], ["Associate Professor Åsmund Rinnan", "Rasmus Bro", "Jane Doe"])
        self.assertEqual(record["ects"], 2.5)
        self.assertEqual(record["location"], "Department of Food Science")
        self.assertEqual(record["language"], "English")
        self.assertIs(record["open_market"], True)
        self.assertEqual(record["source_url"], "https://phdcourses.dk/Course/140195")
        self.assertIn("toolbox course", record["description"])
        self.assertIn("• Principal Component Analysis", record["description"])
        self.assertNotIn("Course dates", record["description"])
        self.assertNotIn("Cookie", record["description"])

    def test_missing_fields_are_null_not_guessed(self):
        record, _ = parse_course(COURSE_PAGE, "140195")
        for field in ("registration_deadline", "format", "university", "area"):
            self.assertIsNone(record[field], field)

    def test_unfamiliar_page_is_reported(self):
        record, problems = parse_course("<html><body><p>Down for maintenance</p></body></html>", "1")
        self.assertTrue(problems)
        self.assertIsNone(record["title"])
        self.assertIsNone(record["start_date"])


class ValueParsingTest(unittest.TestCase):
    def test_date_formats(self):
        self.assertEqual(date_range("30 November 2026 - 04 December 2026"), ("2026-11-30", "2026-12-04"))
        self.assertEqual(date_range("1-3 December 2026"), ("2026-12-01", "2026-12-03"))
        self.assertEqual(date_range("28 December - 3 January 2027"), ("2026-12-28", "2027-01-03"))
        self.assertEqual(date_range("5. marts 2026"), ("2026-03-05", None))
        self.assertEqual(date_range("2026-03-05 and 2026-03-12"), ("2026-03-05", "2026-03-12"))
        self.assertEqual(date_range("To be announced"), (None, None))
        self.assertEqual(date_range("31 February 2026"), (None, None))

    def test_deadline_with_time_gets_copenhagen_offset(self):
        self.assertEqual(first_date("12.01.2026 kl. 12:00"), "2026-01-12T12:00:00+01:00")
        self.assertEqual(first_date("1 July 2026 at 23:59"), "2026-07-01T23:59:00+02:00")
        self.assertEqual(first_date("January 9, 2026"), "2026-01-09")
        self.assertIsNone(first_date(None))

    def test_ects(self):
        self.assertEqual(parse_ects("2,5 points"), 2.5)
        self.assertEqual(parse_ects("5 points"), 5)
        self.assertIsNone(parse_ects("TBA"))
        self.assertIsNone(parse_ects("300 points"))

    def test_people(self):
        self.assertEqual(split_people("A. Hansen; B. Berg og C. Lund"), ["A. Hansen", "B. Berg", "C. Lund"])
        self.assertIsNone(split_people(""))

    def test_university_from_school(self):
        self.assertEqual(university_from_school("PhD School at IT University of Copenhagen"), "IT University of Copenhagen")
        self.assertEqual(university_from_school("Faculty of Theology at University of Copenhagen"), "University of Copenhagen")
        self.assertEqual(university_from_school("DTU Department of Physics"), "Technical University of Denmark")
        self.assertEqual(university_from_school("CBS PhD School"), "Copenhagen Business School")
        self.assertEqual(university_from_school("The Doctoral School of Social Sciences and Humanities at Aalborg Universitet"),
                         "Aalborg University")
        self.assertIsNone(university_from_school(
            "Doctoral School at Aarhus School of Architecture and Design school Kolding"))  # two institutions
        self.assertIsNone(university_from_school("Centre for Educational Development"))

    def test_open_market_needs_an_explicit_statement(self):
        self.assertIs(detect_open_market("PhD student from Danish PhD school Open market: DKK 0"), True)
        self.assertIs(detect_open_market("This course is not part of the open market."), False)
        self.assertIsNone(detect_open_market("PhD student from Danish PhD school not Open market: DKK 3.000"))
        self.assertIsNone(detect_open_market("Open market: DKK 0.500"))
        self.assertIsNone(detect_open_market(None))


class FormDiscoveryTest(unittest.TestCase):
    def test_reads_filters_from_the_search_form(self):
        html = """<form action="/Search" method="get"><input name="SearchText" value="">
          <input type="hidden" name="token" value="abc"><input type="checkbox" name="extra">
          <select name="UniversityId"><option value="">-- All Universities --</option>
            <option value="7">Aarhus University</option><option value="3">Copenhagen Business School</option></select>
          <select name="AreaId"><option value="">-- All --</option><option value="2">Jutland</option></select>
          <select name="PhdSchoolId"><option value="">-- All PhD Schools --</option><option value="9">CBS PhD School</option></select>
          <button type="submit">Search</button></form>"""
        soup = BeautifulSoup(html, "html.parser")
        action, method, fields, filters = read_form(find_search_form(soup), "https://phdcourses.dk/")
        self.assertEqual(action, "https://phdcourses.dk/Search")
        self.assertEqual(method, "get")
        self.assertEqual(fields, {"SearchText": "", "token": "abc", "UniversityId": "", "AreaId": "", "PhdSchoolId": ""})
        self.assertEqual(filters["university"], ("UniversityId", [("7", "Aarhus University"), ("3", "Copenhagen Business School")]))
        self.assertEqual(filters["area"], ("AreaId", [("2", "Jutland")]))
        self.assertEqual(filters["school"][0], "PhdSchoolId")


if __name__ == "__main__":
    unittest.main()
