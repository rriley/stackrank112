"""CSV import of projects and export of the final ranking."""

from __future__ import annotations

import csv
import io
import re

from .db import Project
from .merge import competition_ranks

HEADER = "title,student_andrew_id,mentor_name,assigned"
# Accepted spellings of each column, after lower-casing and dropping non-alphanumerics.
ALIASES = {
    "title": {"title", "projecttitle", "project"},
    "andrew_id": {"studentandrewid", "andrewid", "andrew", "student", "studentid"},
    "mentor": {"mentorname", "mentor"},
    "assigned": {"assigned", "team", "assignedto"},
}
REQUIRED = ("title", "andrew_id", "assigned")
ASSIGNED = {"a": "A", "b": "B", "both": "both"}
ANDREW_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class CsvError(ValueError):
    pass


def _norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.lower())


def parse_projects(text: str) -> list[Project]:
    text = text.lstrip("﻿")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise CsvError("CSV is empty")
    fields: dict[str, str] = {}
    for raw in reader.fieldnames:
        if not raw:
            continue
        for name, aliases in ALIASES.items():
            if _norm(raw) in aliases and name not in fields:
                fields[name] = raw
    missing = [n for n in REQUIRED if n not in fields]
    if missing:
        nice = {"title": "title", "andrew_id": "student_andrew_id", "assigned": "assigned"}
        raise CsvError(f"Missing column(s): {', '.join(nice[m] for m in missing)}. Expected {HEADER}")

    def get(row: dict, name: str) -> str:
        key = fields.get(name)
        return (row.get(key) or "").strip() if key else ""

    projects: list[Project] = []
    seen: set[str] = set()
    for lineno, row in enumerate(reader, start=2):
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue  # blank line
        andrew = get(row, "andrew_id").lower()
        if not andrew:
            raise CsvError(f"Line {lineno}: empty student Andrew ID")
        if not ANDREW_ID.match(andrew):
            raise CsvError(f"Line {lineno}: {andrew!r} doesn't look like an Andrew ID")
        if andrew in seen:
            raise CsvError(f"Line {lineno}: Andrew ID {andrew!r} appears more than once")
        assigned = ASSIGNED.get(get(row, "assigned").lower())
        if assigned is None:
            raise CsvError(f"Line {lineno}: assigned must be A, B or both")
        title = get(row, "title")
        if not title:
            raise CsvError(f"Line {lineno}: empty title")
        seen.add(andrew)
        projects.append(Project(andrew, title, get(row, "mentor"), assigned))
    if not projects:
        raise CsvError("No projects found")
    return projects


def _cell(v: object) -> object:
    """Neutralise spreadsheet formula injection in text cells."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def export_final(
    final: list[list[str]],
    projects: dict[str, Project],
    a: list[list[str]],
    b: list[list[str]],
    notes_a: dict[str, str],
    notes_b: dict[str, str],
    breaks: list[dict] | None = None,
) -> str:
    """One row per project. 'section' is the comment of the nearest divider line
    above the project (empty if none)."""
    rf, ra, rb = competition_ranks(final), competition_ranks(a), competition_ranks(b)
    section_at: list[str] = []
    ordered = sorted(enumerate(breaks or []), key=lambda ib: (ib[1]["after"], ib[0]))
    current, k = "", 0
    for i in range(len(final)):
        while k < len(ordered) and ordered[k][1]["after"] <= i:
            current = ordered[k][1]["label"]
            k += 1
        section_at.append(current)
    source = {"A": "Team A only", "B": "Team B only", "both": "Both (anchor)"}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["final_rank", "section", "title", "student_andrew_id", "mentor_name", "team_a_rank", "team_b_rank",
                "source", "notes_a", "notes_b"])
    for i, tier in enumerate(final):
        for pid in tier:
            p = projects[pid]
            w.writerow([_cell(v) for v in
                [rf[pid], section_at[i], p.title, p.andrew_id, p.mentor, ra.get(pid, ""), rb.get(pid, ""),
                 source[p.assigned], notes_a.get(pid, ""), notes_b.get(pid, "")]
            ])
    return buf.getvalue()
