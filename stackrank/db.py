"""SQLite persistence (stdlib sqlite3, no ORM)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,           -- student Andrew ID
    title TEXT NOT NULL,
    mentor TEXT NOT NULL DEFAULT '',
    assigned TEXT NOT NULL CHECK (assigned IN ('A', 'B', 'both')),
    ord INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rankings (
    team TEXT PRIMARY KEY CHECK (team IN ('A', 'B')),
    tiers_json TEXT NOT NULL DEFAULT '[]',
    notes_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'submitted')),
    version INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS merge_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    decisions_json TEXT NOT NULL DEFAULT '{}',
    layout_json TEXT,              -- step-3 board: {"tiers", "unplaced", "basis"}
    layout_version INTEGER NOT NULL DEFAULT 0,
    final_tiers_json TEXT,
    final_breaks_json TEXT NOT NULL DEFAULT '[]',  -- [{"id", "label", "after"}]
    final_source_hash TEXT,
    final_version INTEGER NOT NULL DEFAULT 0,
    final_released_at TEXT         -- set while the final list is released to the teams
);
INSERT OR IGNORE INTO rankings (team) VALUES ('A'), ('B');
INSERT OR IGNORE INTO merge_state (id) VALUES (1);
"""


@dataclass
class Project:
    id: str  # student Andrew ID (unique)
    title: str
    mentor: str
    assigned: str  # 'A' | 'B' | 'both'

    @property
    def andrew_id(self) -> str:
        return self.id

    def ranked_by(self, team: str) -> bool:
        return self.assigned in (team, "both")


@dataclass
class Ranking:
    team: str
    tiers: list[list[str]]
    notes: dict[str, str]
    status: str
    version: int
    updated_at: str | None


@dataclass
class MergeState:
    decisions: dict[str, str]
    layout: dict | None  # {"tiers", "unplaced", "basis"} or None (use the default board)
    layout_version: int
    final_tiers: list[list[str]] | None
    final_breaks: list[dict]  # divider lines: {"id", "label", "after": number of ranks above}
    final_source_hash: str | None
    final_version: int
    final_released_at: str | None  # None while the teams can't see the final list

    @property
    def released(self) -> bool:
        return self.final_released_at is not None and self.final_tiers is not None


class VersionConflict(Exception):
    pass


class FinalReleased(Exception):
    """The final list is released to the teams, so it can't be changed."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str):
        self.path = path
        conn = sqlite3.connect(self.path, timeout=10)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(projects)")}
            if "mentor" not in cols:  # database created by an older version
                conn.execute("ALTER TABLE projects ADD COLUMN mentor TEXT NOT NULL DEFAULT ''")
            mcols = {r[1] for r in conn.execute("PRAGMA table_info(merge_state)")}
            if "final_breaks_json" not in mcols:
                conn.execute("ALTER TABLE merge_state ADD COLUMN final_breaks_json TEXT NOT NULL DEFAULT '[]'")
            if "layout_json" not in mcols:
                conn.execute("ALTER TABLE merge_state ADD COLUMN layout_json TEXT")
                conn.execute("ALTER TABLE merge_state ADD COLUMN layout_version INTEGER NOT NULL DEFAULT 0")
            if "final_released_at" not in mcols:
                conn.execute("ALTER TABLE merge_state ADD COLUMN final_released_at TEXT")
            conn.commit()
        finally:
            conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------ projects
    def projects(self) -> list[Project]:
        with self.tx() as c:
            rows = c.execute("SELECT id, title, mentor, assigned FROM projects ORDER BY ord").fetchall()
        return [Project(**dict(r)) for r in rows]

    def replace_projects(self, projects: list[Project]) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM projects")
            c.executemany(
                "INSERT INTO projects (id, title, mentor, assigned, ord) VALUES (?, ?, ?, ?, ?)",
                [(p.id, p.title, p.mentor, p.assigned, i) for i, p in enumerate(projects)],
            )
            self._reset_rankings(c)

    def reset_all(self) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM projects")
            self._reset_rankings(c)

    @staticmethod
    def _reset_rankings(c: sqlite3.Connection) -> None:
        c.execute(
            "UPDATE rankings SET tiers_json='[]', notes_json='{}', status='draft', "
            "version=version+1, updated_at=NULL"
        )
        c.execute(
            "UPDATE merge_state SET decisions_json='{}', layout_json=NULL, layout_version=layout_version+1, "
            "final_tiers_json=NULL, final_source_hash=NULL, final_version=final_version+1, "
            "final_released_at=NULL"
        )

    # ------------------------------------------------------------ rankings
    def ranking(self, team: str) -> Ranking:
        with self.tx() as c:
            r = c.execute("SELECT * FROM rankings WHERE team=?", (team,)).fetchone()
        return Ranking(
            team=r["team"],
            tiers=json.loads(r["tiers_json"]),
            notes=json.loads(r["notes_json"]),
            status=r["status"],
            version=r["version"],
            updated_at=r["updated_at"],
        )

    def any_ranking_started(self) -> bool:
        with self.tx() as c:
            r = c.execute(
                "SELECT COUNT(*) FROM rankings WHERE tiers_json != '[]' OR status='submitted' OR notes_json != '{}'"
            ).fetchone()
        return r[0] > 0

    def save_tiers(self, team: str, tiers: list[list[str]], version: int) -> int:
        with self.tx() as c:
            cur = c.execute(
                "UPDATE rankings SET tiers_json=?, version=version+1, updated_at=? "
                "WHERE team=? AND version=? AND status='draft'",
                (json.dumps(tiers), _now(), team, version),
            )
            if cur.rowcount == 0:
                raise VersionConflict()
            return c.execute("SELECT version FROM rankings WHERE team=?", (team,)).fetchone()[0]

    def set_title(self, team: str, pid: str, title: str) -> None:
        """Rename a project. Allowed only while that team's ranking is a draft."""
        with self.tx() as c:
            r = c.execute("SELECT status FROM rankings WHERE team=?", (team,)).fetchone()
            if r["status"] != "draft":
                raise VersionConflict()
            c.execute("UPDATE projects SET title=? WHERE id=?", (title, pid))

    def save_note(self, team: str, pid: str, note: str) -> None:
        with self.tx() as c:
            r = c.execute("SELECT notes_json, status FROM rankings WHERE team=?", (team,)).fetchone()
            if r["status"] != "draft":
                raise VersionConflict()
            notes = json.loads(r["notes_json"])
            if note.strip():
                notes[pid] = note
            else:
                notes.pop(pid, None)
            c.execute(
                "UPDATE rankings SET notes_json=?, updated_at=? WHERE team=?", (json.dumps(notes), _now(), team)
            )

    def set_status(self, team: str, status: str, version: int | None = None) -> None:
        with self.tx() as c:
            if version is None:
                c.execute("UPDATE rankings SET status=?, version=version+1 WHERE team=?", (status, team))
            else:
                cur = c.execute(
                    "UPDATE rankings SET status=?, version=version+1 WHERE team=? AND version=?",
                    (status, team, version),
                )
                if cur.rowcount == 0:
                    raise VersionConflict()

    # --------------------------------------------------------------- merge
    def merge_state(self) -> MergeState:
        with self.tx() as c:
            r = c.execute("SELECT * FROM merge_state WHERE id=1").fetchone()
        return MergeState(
            decisions=json.loads(r["decisions_json"]),
            layout=json.loads(r["layout_json"]) if r["layout_json"] else None,
            layout_version=r["layout_version"],
            final_tiers=json.loads(r["final_tiers_json"]) if r["final_tiers_json"] else None,
            final_breaks=json.loads(r["final_breaks_json"] or "[]"),
            final_source_hash=r["final_source_hash"],
            final_version=r["final_version"],
            final_released_at=r["final_released_at"],
        )

    def _update_dict(self, column: str, key: str, value: object | None) -> None:
        assert column == "decisions_json"
        with self.tx() as c:
            d = json.loads(c.execute(f"SELECT {column} FROM merge_state WHERE id=1").fetchone()[0])
            if value is None:
                d.pop(key, None)
            else:
                d[key] = value
            c.execute(f"UPDATE merge_state SET {column}=? WHERE id=1", (json.dumps(d),))

    def set_decision(self, key: str, rel: str | None) -> None:
        self._update_dict("decisions_json", key, rel)

    def save_layout(self, layout: dict, version: int) -> int:
        with self.tx() as c:
            cur = c.execute(
                "UPDATE merge_state SET layout_json=?, layout_version=layout_version+1 "
                "WHERE id=1 AND layout_version=?",
                (json.dumps(layout), version),
            )
            if cur.rowcount == 0:
                raise VersionConflict()
            return c.execute("SELECT layout_version FROM merge_state WHERE id=1").fetchone()[0]

    def clear_layout(self) -> None:
        with self.tx() as c:
            c.execute("UPDATE merge_state SET layout_json=NULL, layout_version=layout_version+1 WHERE id=1")

    def save_final(
        self,
        tiers: list[list[str]],
        source_hash: str | None,
        version: int | None,
        breaks: list[dict] | None = None,
    ) -> int:
        """Store the final list. version=None forces (used by 'generate').
        breaks=None keeps the existing divider lines (clamped to the new length)."""
        with self.tx() as c:
            if c.execute("SELECT final_released_at FROM merge_state WHERE id=1").fetchone()[0] is not None:
                raise FinalReleased()
            if breaks is None:
                old = json.loads(c.execute("SELECT final_breaks_json FROM merge_state WHERE id=1").fetchone()[0])
                breaks = [{**b, "after": min(int(b["after"]), len(tiers))} for b in old]
            sets = ["final_tiers_json=?", "final_breaks_json=?", "final_version=final_version+1"]
            params: list = [json.dumps(tiers), json.dumps(breaks)]
            if source_hash is not None:
                sets.append("final_source_hash=?")
                params.append(source_hash)
            sql = f"UPDATE merge_state SET {', '.join(sets)} WHERE id=1"
            if version is not None:
                sql += " AND final_version=?"
                params.append(version)
            cur = c.execute(sql, params)
            if cur.rowcount == 0:
                raise VersionConflict()
            return c.execute("SELECT final_version FROM merge_state WHERE id=1").fetchone()[0]

    def clear_final(self) -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE merge_state SET final_tiers_json=NULL, final_source_hash=NULL, "
                "final_version=final_version+1, final_released_at=NULL WHERE id=1"
            )

    def set_released(self, released: bool) -> bool:
        """Release the final list to the teams, or take it back. Returns False if
        there's no final list to release."""
        with self.tx() as c:
            if released:
                cur = c.execute(
                    "UPDATE merge_state SET final_released_at=COALESCE(final_released_at, ?) "
                    "WHERE id=1 AND final_tiers_json IS NOT NULL",
                    (_now(),),
                )
                return cur.rowcount == 1
            c.execute("UPDATE merge_state SET final_released_at=NULL WHERE id=1")
            return True
