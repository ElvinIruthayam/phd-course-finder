#!/usr/bin/env python3
"""Check data/courses.json before the workflow commits it.

    python scripts/validate_data.py data/courses.json --previous previous.json

Exits 1 (and the workflow commits nothing) when the file is malformed, or when
the number of active courses fell below half of the previous run, which usually
means a site redesign or an outage rather than real change.

Writes changed=true|false to $GITHUB_OUTPUT. "true" when course content differs
from the previous file, or when the previous file is old enough that the site's
"last updated" notice needs a refresh before its 3-day stale warning kicks in.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_courses import BASE_URL, COURSE_FIELDS  # noqa: E402  one source of truth for the schema

MIN_SHARE_OF_PREVIOUS = 0.5
HEARTBEAT = timedelta(hours=48)
DATE_FIELDS = ("start_date", "end_date", "registration_deadline")
VOLATILE_FIELDS = {"last_seen"}  # changes every day without the course changing


def is_iso(value) -> bool:
    try:
        datetime.fromisoformat(value)
        return True
    except (TypeError, ValueError):
        return False


def check_course(c: dict) -> list[str]:
    errors = []
    missing, extra = set(COURSE_FIELDS) - set(c), set(c) - set(COURSE_FIELDS)
    if missing or extra:
        errors.append(f"fields differ from the schema (missing {sorted(missing)}, extra {sorted(extra)})")
    cid = c.get("id")
    if not (isinstance(cid, str) and cid.isdigit()):
        errors.append("id must be a string of digits")
    elif c.get("source_url") != f"{BASE_URL}/Course/{cid}":
        errors.append("source_url does not match the id")
    for field in DATE_FIELDS:
        if c.get(field) is not None and not is_iso(c[field]):
            errors.append(f"{field} is not ISO 8601: {c[field]!r}")
    if not is_iso(c.get("last_seen")):
        errors.append("last_seen must be an ISO date")
    if c.get("status") not in ("active", "removed"):
        errors.append("status must be 'active' or 'removed'")
    teachers = c.get("teachers")
    if teachers is not None and not (isinstance(teachers, list) and all(isinstance(t, str) for t in teachers)):
        errors.append("teachers must be a list of text or null")
    ects = c.get("ects")
    if ects is not None and (isinstance(ects, bool) or not isinstance(ects, (int, float))):
        errors.append("ects must be a number or null")
    if c.get("open_market") is not None and not isinstance(c["open_market"], bool):
        errors.append("open_market must be true, false or null")
    special = {"id", "source_url", "status", "last_seen", "teachers", "ects", "open_market", *DATE_FIELDS}
    for field in set(COURSE_FIELDS) - special:
        if c.get(field) is not None and not isinstance(c[field], str):
            errors.append(f"{field} must be text or null")
    return errors


def check(data) -> list[str]:
    if not isinstance(data, dict):
        return ["the top level is not a JSON object"]
    errors = [f"'{key}' is missing or not {kind.__name__}"
              for key, kind in (("generated_at", str), ("source", str), ("course_count", int), ("courses", list))
              if not isinstance(data.get(key), kind)]
    if errors:
        return errors
    if not is_iso(data["generated_at"]):
        errors.append("generated_at is not ISO 8601")
    if data["course_count"] != len(data["courses"]):
        errors.append(f"course_count is {data['course_count']} but there are {len(data['courses'])} courses")
    seen = set()
    for i, course in enumerate(data["courses"]):
        if not isinstance(course, dict):
            errors.append(f"courses[{i}] is not an object")
            continue
        errors += [f"courses[{i}] (id {course.get('id')!r}): {e}" for e in check_course(course)]
        if course.get("id") in seen:
            errors.append(f"duplicate id {course.get('id')!r}")
        seen.add(course.get("id"))
    return errors


def active_count(data: dict) -> int:
    return sum(c.get("status") == "active" for c in data.get("courses") or [])


def content(data: dict) -> list[dict]:
    return [{k: v for k, v in c.items() if k not in VOLATILE_FIELDS} for c in data.get("courses") or []]


def needs_heartbeat(previous: dict) -> bool:
    try:
        generated = datetime.fromisoformat(previous["generated_at"])
    except (KeyError, TypeError, ValueError):
        return True
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - generated >= HEARTBEAT


def fail(message: str) -> None:
    print(f"::error::{message}")
    sys.exit(1)


def write_github(name: str, text: str) -> None:
    path = os.environ.get(name)
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate the scraped course data.")
    parser.add_argument("path", type=Path)
    parser.add_argument("--previous", type=Path, help="the last committed courses.json, if any")
    parser.add_argument("--allow-drop", action="store_true",
                        help="skip the 50%% drop check, after confirming on phdcourses.dk that the drop is real")
    args = parser.parse_args()

    try:
        data = json.loads(args.path.read_text("utf-8"))
    except (OSError, ValueError) as e:
        fail(f"Cannot read {args.path}: {e}")
    errors = check(data)
    for error in errors[:50]:
        print(f"::error::{error}")
    if errors:
        fail(f"{len(errors)} schema problem(s) in {args.path}; not committing.")

    previous = None
    if args.previous and args.previous.exists():
        try:
            previous = json.loads(args.previous.read_text("utf-8"))
        except ValueError:
            print(f"::warning::{args.previous} is not valid JSON; treating this as the first run.")

    active = active_count(data)
    if previous and not args.allow_drop:
        before = active_count(previous)
        if before and active < MIN_SHARE_OF_PREVIOUS * before:
            fail(f"Active courses fell from {before} to {active}, below {MIN_SHARE_OF_PREVIOUS:.0%} of the "
                 "previous run. This usually means phdcourses.dk changed or was down. Not committing; "
                 "the site keeps serving the last good data.")

    changed = previous is None or content(data) != content(previous) or needs_heartbeat(previous)
    summary = f"{len(data['courses'])} courses ({active} active). Commit needed: {'yes' if changed else 'no'}."
    print(summary)
    write_github("GITHUB_OUTPUT", f"changed={str(changed).lower()}")
    write_github("GITHUB_STEP_SUMMARY", f"### Course data\n\n{summary}")


if __name__ == "__main__":
    main()
