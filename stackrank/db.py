"""SQLite persistence (stdlib sqlite3, no ORM)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterator

from .history import describe_tiers_change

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
CREATE TABLE IF NOT EXISTS snapshots (   -- a team's ranking after each change
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    team TEXT NOT NULL CHECK (team IN ('A', 'B')),
    created_at TEXT NOT NULL,
    event TEXT NOT NULL,           -- what changed, e.g. 'Moved "X" to #3'
    status TEXT NOT NULL,
    version INTEGER NOT NULL,
    tiers_json TEXT NOT NULL,
    notes_json TEXT NOT NULL,
    items_json TEXT NOT NULL       -- [{"id", "title", "mentor", "anchor"}]: the team's projects at the time
);
CREATE INDEX IF NOT EXISTS snapshots_team ON snapshots (team, id);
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


@dataclass
class Snapshot:
    id: int
    team: str
    created_at: str
    event: str
    status: str
    version: int
    tiers: list[list[str]]
    notes: dict[str, str]
    items: list[dict]  # the team's projects (id, title, mentor, anchor) at the time

    @property
    def ranked(self) -> int:
        return sum(len(t) for t in self.tiers)


class VersionConflict(Exception):
    pass


class FinalReleased(Exception):
    """The final list is released to the teams, so it can't be changed."""


class BackupError(Exception):
    """A backup file couldn't be restored."""


BACKUP_FORMAT = "stackrank-backup"
BACKUP_VERSION = 1
BACKUP_TABLES = ("projects", "rankings", "merge_state", "snapshots")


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

    def set_assignment(self, pid: str, assigned: str) -> dict[str, str] | None:
        """Change which team(s) rank a project, keeping existing rankings.

        A team that loses the project has it taken out of its tiers (and notes);
        a team that gains it sees it as unranked, and is moved back to draft if it
        had submitted. Returns {team: what happened} for each affected team, or
        None if the project doesn't exist."""
        with self.tx() as c:
            r = c.execute("SELECT title, assigned FROM projects WHERE id=?", (pid,)).fetchone()
            if r is None:
                return None
            title, old = r["title"], r["assigned"]
            if old == assigned:
                return {}
            c.execute("UPDATE projects SET assigned=? WHERE id=?", (assigned, pid))
            before = {t for t in ("A", "B") if old in (t, "both")}
            after = {t for t in ("A", "B") if assigned in (t, "both")}
            changes: dict[str, str] = {}
            for team in sorted(before | after):
                other = "B" if team == "A" else "A"
                row = c.execute("SELECT tiers_json, notes_json, status FROM rankings WHERE team=?", (team,)).fetchone()
                tiers, notes, status = json.loads(row["tiers_json"]), json.loads(row["notes_json"]), row["status"]
                if team not in after:
                    tiers = [kept for t in tiers if (kept := [p for p in t if p != pid])]
                    notes.pop(pid, None)
                    changes[team] = "removed"
                    event = f"Admin removed “{title}” (now ranked only by Team {other})"
                elif team not in before:
                    if status == "submitted":
                        status = "draft"
                        changes[team] = "added, unlocked"
                    else:
                        changes[team] = "added"
                    event = f"Admin added “{title}” (also ranked by Team {other})"
                else:  # still ranked by this team; only its shared flag changed
                    changes[team] = "shared" if assigned == "both" else "no longer shared"
                    event = (f"Admin shared “{title}” with Team {other}" if assigned == "both"
                             else f"Admin made “{title}” Team {team} only")
                c.execute(
                    "UPDATE rankings SET tiers_json=?, notes_json=?, status=?, version=version+1, updated_at=? "
                    "WHERE team=?",
                    (json.dumps(tiers), json.dumps(notes), status, _now(), team),
                )
                self._snapshot(c, team, event)
            return changes

    def reset_all(self) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM projects")
            self._reset_rankings(c)

    @staticmethod
    def _reset_rankings(c: sqlite3.Connection) -> None:
        c.execute("DELETE FROM snapshots")
        c.execute(
            "UPDATE rankings SET tiers_json='[]', notes_json='{}', status='draft', "
            "version=version+1, updated_at=NULL"
        )
        c.execute(
            "UPDATE merge_state SET decisions_json='{}', layout_json=NULL, layout_version=layout_version+1, "
            "final_tiers_json=NULL, final_source_hash=NULL, final_version=final_version+1, "
            "final_released_at=NULL"
        )

    # -------------------------------------------------------------- backup
    def export_all(self) -> dict:
        """Every table, row for row. Columns ending in _json are stored decoded
        (under the name without the suffix) so the file is readable."""
        out: dict = {"format": BACKUP_FORMAT, "version": BACKUP_VERSION, "exported_at": _now()}
        with self.tx() as c:
            for table in BACKUP_TABLES:
                rows = []
                for r in c.execute(f"SELECT * FROM {table} ORDER BY rowid"):
                    row = {}
                    for k in r.keys():
                        if k.endswith("_json"):
                            row[k[:-5]] = json.loads(r[k]) if r[k] is not None else None
                        else:
                            row[k] = r[k]
                    rows.append(row)
                out[table] = rows
        return out

    def import_all(self, data: object) -> dict[str, int]:
        """Replace everything with the contents of a backup from export_all.
        All or nothing: on any error the database is left unchanged.
        Returns the number of rows restored per table."""
        if not isinstance(data, dict) or data.get("format") != BACKUP_FORMAT:
            raise BackupError("This isn't a Stack Rank backup file.")
        if data.get("version") != BACKUP_VERSION:
            raise BackupError(f"Unsupported backup version {data.get('version')!r}.")
        for table in BACKUP_TABLES:
            if not isinstance(data.get(table), list) or not all(isinstance(r, dict) for r in data[table]):
                raise BackupError(f"“{table}” is missing or malformed.")
        if sorted(r.get("team") for r in data["rankings"]) != ["A", "B"]:
            raise BackupError("The backup must have exactly one ranking for each team.")
        if len(data["merge_state"]) != 1:
            raise BackupError("The backup must have exactly one merge state.")
        counts: dict[str, int] = {}
        try:
            with self.tx() as c:
                # Version counters keep rising past both the old and the restored
                # values, so a page left open from before the restore gets a
                # conflict instead of silently overwriting the restored data.
                old_versions = c.execute(
                    "SELECT (SELECT MAX(version) FROM rankings), layout_version, final_version "
                    "FROM merge_state WHERE id=1"
                ).fetchone()
                for table in BACKUP_TABLES:
                    c.execute(f"DELETE FROM {table}")
                    cols = [r[1] for r in c.execute(f"PRAGMA table_info({table})")]
                    for row in data[table]:
                        names, values = [], []
                        for col in cols:
                            key = col[:-5] if col.endswith("_json") else col
                            if key not in row:
                                continue  # let the column default apply
                            v = row[key]
                            if col.endswith("_json"):
                                v = None if v is None else json.dumps(v)
                            elif isinstance(v, (dict, list)):
                                raise BackupError(f"Unexpected value for {table}.{col}.")
                            names.append(col)
                            values.append(v)
                        c.execute(
                            f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                            values,
                        )
                    counts[table] = len(data[table])
                bump = max(v or 0 for v in old_versions) + 1
                c.execute("UPDATE rankings SET version=version+?", (bump,))
                c.execute(
                    "UPDATE merge_state SET layout_version=layout_version+?, final_version=final_version+?",
                    (bump, bump),
                )
        except sqlite3.Error as e:
            raise BackupError(f"The backup doesn't fit the database: {e}") from e
        return counts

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
            old = json.loads(c.execute("SELECT tiers_json FROM rankings WHERE team=?", (team,)).fetchone()[0])
            cur = c.execute(
                "UPDATE rankings SET tiers_json=?, version=version+1, updated_at=? "
                "WHERE team=? AND version=? AND status='draft'",
                (json.dumps(tiers), _now(), team, version),
            )
            if cur.rowcount == 0:
                raise VersionConflict()
            titles = dict(c.execute("SELECT id, title FROM projects").fetchall())
            self._snapshot(c, team, describe_tiers_change(old, tiers, titles))
            return c.execute("SELECT version FROM rankings WHERE team=?", (team,)).fetchone()[0]

    def set_title(self, team: str, pid: str, title: str) -> None:
        """Rename a project. Allowed only while that team's ranking is a draft."""
        with self.tx() as c:
            r = c.execute("SELECT status FROM rankings WHERE team=?", (team,)).fetchone()
            if r["status"] != "draft":
                raise VersionConflict()
            old = c.execute("SELECT title FROM projects WHERE id=?", (pid,)).fetchone()
            if old is None or old[0] == title:
                return
            c.execute("UPDATE projects SET title=? WHERE id=?", (title, pid))
            self._snapshot(c, team, f"Renamed “{old[0]}” to “{title}”")

    def save_note(self, team: str, pid: str, note: str) -> None:
        with self.tx() as c:
            r = c.execute("SELECT notes_json, status FROM rankings WHERE team=?", (team,)).fetchone()
            if r["status"] != "draft":
                raise VersionConflict()
            notes = json.loads(r["notes_json"])
            if notes.get(pid, "") == (note if note.strip() else ""):
                return
            had = pid in notes
            if note.strip():
                notes[pid] = note
            else:
                notes.pop(pid, None)
            c.execute(
                "UPDATE rankings SET notes_json=?, updated_at=? WHERE team=?", (json.dumps(notes), _now(), team)
            )
            title = c.execute("SELECT title FROM projects WHERE id=?", (pid,)).fetchone()[0]
            verb = "Edited" if had and pid in notes else "Added" if pid in notes else "Removed"
            self._snapshot(c, team, f"{verb} note on “{title}”")

    def set_status(self, team: str, status: str, version: int | None = None) -> None:
        with self.tx() as c:
            if version is None:
                cur = c.execute(
                    "UPDATE rankings SET status=?, version=version+1 WHERE team=? AND status!=?", (status, team, status)
                )
                if cur.rowcount == 0:
                    return
            else:
                cur = c.execute(
                    "UPDATE rankings SET status=?, version=version+1 WHERE team=? AND version=?",
                    (status, team, version),
                )
                if cur.rowcount == 0:
                    raise VersionConflict()
            self._snapshot(c, team, "Submitted" if status == "submitted" else "Unlocked by the admin")

    # ----------------------------------------------------------- snapshots
    @staticmethod
    def _snapshot(c: sqlite3.Connection, team: str, event: str) -> None:
        """Record the team's ranking as it stands now (call inside the changing transaction)."""
        r = c.execute("SELECT tiers_json, notes_json, status, version FROM rankings WHERE team=?", (team,)).fetchone()
        mine = ("both", team)
        items = [
            {"id": p["id"], "title": p["title"], "mentor": p["mentor"], "anchor": p["assigned"] == "both"}
            for p in c.execute(
                "SELECT id, title, mentor, assigned FROM projects WHERE assigned IN (?, ?) ORDER BY ord", mine
            )
        ]
        c.execute(
            "INSERT INTO snapshots (team, created_at, event, status, version, tiers_json, notes_json, items_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (team, _now(), event, r["status"], r["version"], r["tiers_json"], r["notes_json"], json.dumps(items)),
        )

    @staticmethod
    def _snap(r: sqlite3.Row) -> Snapshot:
        return Snapshot(
            id=r["id"], team=r["team"], created_at=r["created_at"], event=r["event"], status=r["status"],
            version=r["version"], tiers=json.loads(r["tiers_json"]), notes=json.loads(r["notes_json"]),
            items=json.loads(r["items_json"]),
        )

    def snapshots(self, team: str) -> list[Snapshot]:
        """All of a team's snapshots, newest first."""
        with self.tx() as c:
            rows = c.execute("SELECT * FROM snapshots WHERE team=? ORDER BY id DESC", (team,)).fetchall()
        return [self._snap(r) for r in rows]

    def snapshot(self, sid: int) -> tuple[Snapshot, int | None, int | None] | None:
        """A snapshot plus the ids of the team's previous and next ones."""
        with self.tx() as c:
            r = c.execute("SELECT * FROM snapshots WHERE id=?", (sid,)).fetchone()
            if r is None:
                return None
            prev = c.execute("SELECT MAX(id) FROM snapshots WHERE team=? AND id<?", (r["team"], sid)).fetchone()[0]
            nxt = c.execute("SELECT MIN(id) FROM snapshots WHERE team=? AND id>?", (r["team"], sid)).fetchone()[0]
        return self._snap(r), prev, nxt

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
