"""FastAPI application: team ranking, admin setup and the merge wizard."""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from . import merge as M
from .auth import ROLE_LABELS, LoginRequired, api_role, current_role, load_passcodes, match_passcode, page_role
from .csvio import CsvError, export_final, parse_projects
from .db import BackupError, FinalReleased, Project, Store, VersionConflict

HERE = Path(__file__).parent
TEAMS = ("A", "B")
RELS = (">", "<", "=")
SAMPLE_CSV = """title,student_andrew_id,mentor_name,assigned
Example Project One,astudent,Dr. Mentor,both
Example Project Two,bstudent,Dr. Mentor,A
Example Project Three,cstudent,Prof. Advisor,B
"""


class TiersIn(BaseModel):
    tiers: list[list[str]]
    version: int


class NoteIn(BaseModel):
    pid: str
    note: str


class TitleIn(BaseModel):
    pid: str
    title: str


MAX_TITLE = 200


class VersionIn(BaseModel):
    version: int


class BreakIn(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    label: str = Field(max_length=500)
    after: int = Field(ge=0)


class FinalIn(BaseModel):
    tiers: list[list[str]]
    version: int
    breaks: list[BreakIn] = Field(default_factory=list, max_length=200)


class LayoutIn(BaseModel):
    tiers: list[list[str]]
    unplaced: list[str]
    version: int


def normalize_root_path(value: str) -> str:
    """'stackrank/' or '/stackrank' -> '/stackrank'; '' or '/' -> ''."""
    value = value.strip().strip("/")
    return f"/{value}" if value else ""


class StripRootPath:
    """Accept requests whether or not the reverse proxy stripped the root path."""

    def __init__(self, app: Any, prefix: str) -> None:
        self.app, self.prefix = app, prefix

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            path = scope["path"]
            if path == self.prefix or path.startswith(self.prefix + "/"):
                scope = {**scope, "path": path[len(self.prefix):] or "/"}
        await self.app(scope, receive, send)


def create_app(
    db_path: str | None = None,
    passcodes: dict[str, str] | None = None,
    secret_key: str | None = None,
    root_path: str | None = None,
) -> FastAPI:
    # URL prefix when served from a subdirectory behind a reverse proxy (e.g. "/stackrank").
    base = normalize_root_path(root_path if root_path is not None else os.environ.get("STACKRANK_ROOT_PATH", ""))
    app = FastAPI(title="Stack Rank Merge", docs_url=None, redoc_url=None, openapi_url=None)
    store = Store(db_path or os.environ.get("STACKRANK_DB", "stackrank.db"))
    codes = passcodes or load_passcodes()
    secret = secret_key or os.environ.get("STACKRANK_SECRET_KEY") or secrets.token_hex(32)
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        session_cookie="stackrank_session",
        path=base or "/",
        same_site="strict",
        https_only=os.environ.get("STACKRANK_HTTPS_ONLY", "") == "1",
        max_age=60 * 60 * 24 * 14,
    )
    if base:
        app.add_middleware(StripRootPath, prefix=base)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals["base"] = base
    templates.env.filters["extract"] = lambda key, mapping: mapping.get(key, key)
    app.state.store = store

    # ------------------------------------------------------------ helpers

    def flash(request: Request, msg: str, kind: str = "info") -> None:
        request.session.setdefault("flash", []).append([kind, msg])

    def render(request: Request, name: str, **ctx: Any) -> Response:
        role = current_role(request)
        flashes = request.session.pop("flash", [])
        return templates.TemplateResponse(
            request,
            name,
            {"role": role, "role_label": ROLE_LABELS.get(role or "", ""), "flashes": flashes,
             "final_released": store.merge_state().released, **ctx},
        )

    def redirect(path: str) -> RedirectResponse:
        """Redirect to an app path such as "/admin" (the root path is added here)."""
        return RedirectResponse(base + path, status_code=303)

    def project_map() -> dict[str, Project]:
        return {p.id: p for p in store.projects()}

    def team_pids(projects: dict[str, Project], team: str) -> set[str]:
        return {pid for pid, p in projects.items() if p.ranked_by(team)}

    def ranking_payload(team: str, projects: dict[str, Project]) -> dict:
        r = store.ranking(team)
        mine = team_pids(projects, team)
        ranked = {p for t in r.tiers for p in t}
        return {
            "team": team,
            "version": r.version,
            "status": r.status,
            "tiers": r.tiers,
            "unranked": [pid for pid in projects if pid in mine and pid not in ranked],
            "notes": r.notes,
            "titles": {pid: projects[pid].title for pid in mine},
            "anchors": [pid for pid in projects if pid in mine and projects[pid].assigned == "both"],
            "updated_at": r.updated_at,
        }

    def merge_ctx() -> dict:
        projects = project_map()
        ra, rb = store.ranking("A"), store.ranking("B")
        ms = store.merge_state()
        assigned = {pid: p.assigned for pid, p in projects.items()}
        result = M.compute_merge(assigned, ra.tiers, rb.tiers, ms.decisions, ms.layout)
        source_hash = M.state_hash(assigned, ra.tiers, rb.tiers, ms.decisions, result.board, result.unplaced)
        return {
            "projects": projects,
            "titles": {pid: p.title for pid, p in projects.items()},
            "ra": ra,
            "rb": rb,
            "ms": ms,
            "result": result,
            "source_hash": source_hash,
            "ranks_a": M.competition_ranks(ra.tiers),
            "ranks_b": M.competition_ranks(rb.tiers),
        }

    def merge_ready() -> bool:
        return all(store.ranking(t).status == "submitted" for t in TEAMS) and bool(store.projects())

    def require_merge_ready(request: Request) -> RedirectResponse | None:
        if not merge_ready():
            flash(request, "Both teams must submit their rankings before merging.", "warn")
            return redirect("/admin")
        return None

    def step_status(ctx: dict) -> dict:
        res: M.MergeResult = ctx["result"]
        return {
            "resolve": "done" if res.consensus.complete else "todo",
            "place": "done" if res.proposal is not None else ("todo" if res.consensus.complete else "blocked"),
            "final": ("released" if ctx["ms"].released else "done") if ctx["ms"].final_tiers
                     else ("todo" if res.proposal is not None else "blocked"),
        }

    def violations_json(final: list[list[str]], ctx: dict) -> list[dict]:
        return [asdict(v) for v in M.constraint_violations(final, ctx["ra"].tiers, ctx["rb"].tiers)]

    def rel_for_storage(x: str, y: str, r: str) -> tuple[str, str]:
        """Return (pair_key, relation of key's first element vs second)."""
        return M.pair_key(x, y), (r if x < y else M.FLIP[r])

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, exc: LoginRequired) -> Response:
        return redirect("/login")

    # ------------------------------------------------------------- auth

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/")
    def index(request: Request) -> Response:
        role = current_role(request)
        if role == "admin":
            return redirect("/admin")
        if role in TEAMS:
            return redirect("/rank")
        return redirect("/login")

    @app.get("/login")
    def login_page(request: Request) -> Response:
        return render(request, "login.html")

    @app.post("/login")
    def login(request: Request, passcode: str = Form(...)) -> Response:
        role = match_passcode(codes, passcode.strip())
        if role is None:
            flash(request, "Unknown passcode.", "error")
            return redirect("/login")
        request.session.clear()
        request.session["role"] = role
        return redirect("/")

    @app.post("/logout")
    def logout(request: Request) -> Response:
        request.session.clear()
        return redirect("/login")

    # ------------------------------------------------------------ admin

    @app.get("/admin")
    def admin_page(request: Request, _: str = Depends(page_role("admin"))) -> Response:
        projects = store.projects()
        counts = {k: sum(1 for p in projects if p.assigned == k) for k in ("A", "B", "both")}
        teams = []
        pm = {p.id: p for p in projects}
        for t in TEAMS:
            r = store.ranking(t)
            total = len(team_pids(pm, t))
            ranked = sum(len(x) for x in r.tiers)
            teams.append({"team": t, "label": ROLE_LABELS[t], "status": r.status, "ranked": ranked,
                          "total": total, "updated_at": r.updated_at})
        return render(request, "admin.html", projects=projects, counts=counts, teams=teams,
                      started=store.any_ranking_started(), ready=merge_ready())

    @app.get("/admin/sample.csv")
    def sample_csv(_: str = Depends(api_role("admin"))) -> Response:
        return PlainTextResponse(SAMPLE_CSV, media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="projects-template.csv"'})

    @app.post("/admin/projects")
    async def upload_projects(
        request: Request, file: UploadFile, confirm: str = Form(""), _: str = Depends(api_role("admin"))
    ) -> Response:
        if store.any_ranking_started() and confirm != "RESET":
            flash(request, "Rankings already exist. Type RESET to replace the project list and erase all rankings.",
                  "error")
            return redirect("/admin")
        raw = await file.read()
        try:
            projects = parse_projects(raw.decode("utf-8-sig"))
        except UnicodeDecodeError:
            flash(request, "CSV must be UTF-8 encoded.", "error")
            return redirect("/admin")
        except CsvError as e:
            flash(request, f"CSV error: {e}", "error")
            return redirect("/admin")
        store.replace_projects(projects)
        flash(request, f"Imported {len(projects)} projects. Rankings and merge state were reset.", "ok")
        return redirect("/admin")

    @app.post("/admin/reset")
    def reset(request: Request, confirm: str = Form(""), _: str = Depends(api_role("admin"))) -> Response:
        if confirm != "RESET":
            flash(request, "Type RESET to confirm.", "error")
        else:
            store.reset_all()
            flash(request, "Everything was reset.", "ok")
        return redirect("/admin")

    @app.get("/admin/backup.json")
    def backup(_: str = Depends(api_role("admin"))) -> Response:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M%SZ")
        return Response(json.dumps(store.export_all(), indent=2, ensure_ascii=False), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="stackrank-backup-{stamp}.json"'})

    @app.post("/admin/restore")
    async def restore(
        request: Request, file: UploadFile, confirm: str = Form(""), _: str = Depends(api_role("admin"))
    ) -> Response:
        if (store.projects() or store.any_ranking_started()) and confirm != "RESTORE":
            flash(request, "Type RESTORE to replace everything with the backup.", "error")
            return redirect("/admin")
        raw = await file.read()
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            flash(request, "That file isn't valid JSON.", "error")
            return redirect("/admin")
        try:
            counts = store.import_all(data)
        except BackupError as e:
            flash(request, f"Restore failed, nothing was changed. {e}", "error")
            return redirect("/admin")
        when = data.get("exported_at") or "an unknown time"
        flash(request, f"Restored the backup from {when}: {counts['projects']} projects and "
                       f"{counts['snapshots']} history snapshots.", "ok")
        return redirect("/admin")

    @app.post("/admin/assign/{pid}")
    def assign(request: Request, pid: str, assigned: str = Form(...), _: str = Depends(api_role("admin"))) -> Response:
        if assigned not in ("A", "B", "both"):
            raise HTTPException(400, "assigned must be A, B or both")
        changes = store.set_assignment(pid, assigned)
        if changes is None:
            raise HTTPException(404, "No such project")
        if changes:
            who = {"A": "Team A only", "B": "Team B only", "both": "both teams"}[assigned]
            notes = []
            for t, what in changes.items():
                if what == "added, unlocked":
                    notes.append(f"{ROLE_LABELS[t]} was unlocked so they can rank it.")
                elif what == "removed":
                    notes.append(f"It was taken out of {ROLE_LABELS[t]}'s ranking.")
            flash(request, " ".join([f"“{project_map()[pid].title}” is now ranked by {who}.", *notes]), "ok")
        return redirect("/admin")

    @app.post("/admin/unlock/{team}")
    def unlock(request: Request, team: str, _: str = Depends(api_role("admin"))) -> Response:
        if team not in TEAMS:
            raise HTTPException(404)
        store.set_status(team, "draft")
        flash(request, f"{ROLE_LABELS[team]} can edit again. The merge will need to be re-checked after they "
                       "resubmit.", "warn")
        return redirect("/admin")

    # ------------------------------------------------------------- team

    @app.get("/rank")
    def rank_page(request: Request, role: str = Depends(page_role(*TEAMS))) -> Response:
        projects = project_map()
        mine = [p for p in projects.values() if p.ranked_by(role)]
        items = {p.id: {"id": p.id, "title": p.title, "mentor": p.mentor,
                        "anchor": p.assigned == "both"} for p in mine}
        return render(request, "rank.html", team=role, data={"items": items, "team": role})

    @app.get("/final")
    def team_final(request: Request, _: str = Depends(page_role(*TEAMS))) -> Response:
        ms = store.merge_state()
        if not ms.released:
            return render(request, "team_final.html", rows=None)
        projects = project_map()
        ranks = M.competition_ranks(ms.final_tiers)
        # Interleave divider lines (by position, then stored order) with the ranks.
        rows: list[dict] = []
        breaks = sorted(enumerate(ms.final_breaks), key=lambda ib: (ib[1]["after"], ib[0]))
        k = 0
        for i, tier in enumerate(ms.final_tiers + [[]]):
            while k < len(breaks) and breaks[k][1]["after"] <= i:
                rows.append({"kind": "break", "label": breaks[k][1]["label"]})
                k += 1
            if tier:
                rows.append({"kind": "tier", "rank": ranks[tier[0]], "projects": [projects[p] for p in tier]})
        return render(request, "team_final.html", rows=rows, released_at=ms.final_released_at)

    @app.get("/api/ranking")
    def get_ranking(role: str = Depends(api_role(*TEAMS))) -> dict:
        return ranking_payload(role, project_map())

    @app.put("/api/ranking")
    def put_ranking(body: TiersIn, role: str = Depends(api_role(*TEAMS))) -> Response:
        projects = project_map()
        if body.version != store.ranking(role).version:  # stale client, e.g. the admin changed its projects
            return JSONResponse({"conflict": True, **ranking_payload(role, projects)}, status_code=409)
        try:
            tiers = M.validate_tiers(body.tiers, team_pids(projects, role))
        except ValueError as e:
            raise HTTPException(400, str(e))
        try:
            version = store.save_tiers(role, tiers, body.version)
        except VersionConflict:
            return JSONResponse({"conflict": True, **ranking_payload(role, projects)}, status_code=409)
        return JSONResponse({"version": version})

    @app.put("/api/ranking/note")
    def put_note(body: NoteIn, role: str = Depends(api_role(*TEAMS))) -> dict:
        if body.pid not in team_pids(project_map(), role):
            raise HTTPException(400, "Unknown project")
        if len(body.note) > 5000:
            raise HTTPException(400, "Note too long")
        try:
            store.save_note(role, body.pid, body.note)
        except VersionConflict:
            raise HTTPException(409, "Ranking is submitted")
        return {"ok": True}

    @app.put("/api/project/title")
    def put_title(body: TitleIn, role: str = Depends(api_role(*TEAMS))) -> dict:
        """Either team that ranks a project may rename it (one shared title)."""
        if body.pid not in team_pids(project_map(), role):
            raise HTTPException(400, "Unknown project")
        title = " ".join(body.title.split())
        if not title:
            raise HTTPException(400, "Title can't be empty")
        if len(title) > MAX_TITLE:
            raise HTTPException(400, f"Title must be at most {MAX_TITLE} characters")
        try:
            store.set_title(role, body.pid, title)
        except VersionConflict:
            raise HTTPException(409, "Ranking is submitted")
        return {"ok": True, "title": title}

    @app.post("/api/ranking/submit")
    def submit(body: VersionIn, role: str = Depends(api_role(*TEAMS))) -> Response:
        projects = project_map()
        r = store.ranking(role)
        missing = team_pids(projects, role) - {p for t in r.tiers for p in t}
        if missing:
            raise HTTPException(400, f"{len(missing)} project(s) are still unranked")
        try:
            store.set_status(role, "submitted", body.version)
        except VersionConflict:
            return JSONResponse({"conflict": True, **ranking_payload(role, projects)}, status_code=409)
        return JSONResponse(ranking_payload(role, projects))

    # ------------------------------------------------------------ history

    def snapshot_team(role: str, team: str | None) -> str:
        """Teams see their own history; the admin picks a team."""
        if role in TEAMS:
            if team not in (None, role):
                raise HTTPException(403, "Not permitted for this role")
            return role
        if team not in TEAMS:
            raise HTTPException(404)
        return team

    def snapshot_rows(team: str) -> list[dict]:
        return [{"id": s.id, "created_at": s.created_at, "event": s.event, "status": s.status,
                 "ranked": s.ranked, "total": len(s.items)} for s in store.snapshots(team)]

    @app.get("/api/snapshots")
    def get_snapshots(team: str | None = None, role: str = Depends(api_role(*TEAMS, "admin"))) -> dict:
        return {"snapshots": snapshot_rows(snapshot_team(role, team))}

    @app.get("/history/{team}")
    def history_page(request: Request, team: str, role: str = Depends(page_role(*TEAMS, "admin"))) -> Response:
        if role in TEAMS and team != role:
            raise LoginRequired()
        team = snapshot_team(role, team)
        return render(request, "history.html", team=team, team_label=ROLE_LABELS[team], rows=snapshot_rows(team))

    @app.get("/snapshot/{sid}")
    def snapshot_page(request: Request, sid: int, role: str = Depends(page_role(*TEAMS, "admin"))) -> Response:
        found = store.snapshot(sid)
        if found is None or (role in TEAMS and found[0].team != role):
            raise HTTPException(404, "No such snapshot")
        snap, prev, nxt = found
        items = {it["id"]: it for it in snap.items}
        ranks = M.competition_ranks(snap.tiers)
        ranked = {p for t in snap.tiers for p in t}
        tiers = [{"rank": ranks[t[0]], "projects": [items.get(p, {"id": p, "title": p}) for p in t]}
                 for t in snap.tiers if t]
        unranked = [it for it in snap.items if it["id"] not in ranked]
        return render(request, "snapshot.html", snap=snap, team_label=ROLE_LABELS[snap.team], tiers=tiers,
                      unranked=unranked, prev=prev, next=nxt)

    # ------------------------------------------------------------ merge

    @app.get("/merge")
    def merge_root(_: str = Depends(page_role("admin"))) -> Response:
        return redirect("/merge/compare")

    @app.get("/merge/compare")
    def merge_compare(request: Request, _: str = Depends(page_role("admin"))) -> Response:
        if r := require_merge_ready(request):
            return r
        ctx = merge_ctx()
        res: M.MergeResult = ctx["result"]
        disp = M.displacements(ctx["ra"].tiers, ctx["rb"].tiers, res.anchors)
        n_conf = sum(1 for c in res.consensus.conflicts if c.kind == "conflict")
        n_tie = sum(1 for c in res.consensus.conflicts if c.kind == "tie_vs_strict")
        return render(request, "merge_compare.html", step="compare", steps=step_status(ctx), disp=disp,
                      n_conf=n_conf, n_tie=n_tie, **ctx)

    @app.get("/merge/resolve")
    def merge_resolve(request: Request, _: str = Depends(page_role("admin"))) -> Response:
        if r := require_merge_ready(request):
            return r
        ctx = merge_ctx()
        return render(request, "merge_resolve.html", step="resolve", steps=step_status(ctx), **ctx)

    @app.post("/merge/decision")
    def merge_decision(
        request: Request, x: str = Form(...), y: str = Form(...), rel: str = Form(...),
        _: str = Depends(api_role("admin")),
    ) -> Response:
        if r := require_merge_ready(request):
            return r
        ctx = merge_ctx()
        res: M.MergeResult = ctx["result"]
        key = M.pair_key(x, y)
        if key not in {c.key for c in res.consensus.conflicts}:
            raise HTTPException(400, "Not a disputed pair")
        if rel == "clear":
            store.set_decision(key, None)
            return redirect("/merge/resolve")
        if rel not in RELS:
            raise HTTPException(400, "Bad relation")
        anchors = res.anchors
        cycle = M.check_decision(ctx["ra"].tiers, ctx["rb"].tiers, anchors, ctx["ms"].decisions, x, y, rel)
        if cycle:
            names = " → ".join(ctx["titles"].get(p, p) for p in cycle)
            flash(request, f"That choice contradicts earlier decisions (it would create the loop {names}). "
                           "Undo one of the earlier decisions first if you want this order.", "error")
            return redirect("/merge/resolve")
        _key, stored = rel_for_storage(x, y, rel)
        store.set_decision(key, stored)
        return redirect("/merge/resolve")

    def layout_payload(ctx: dict) -> dict:
        res: M.MergeResult = ctx["result"]
        return {
            "tiers": res.board,
            "unplaced": res.unplaced,
            "version": ctx["ms"].layout_version,
            "reset": res.layout_reset,
            "flags": [asdict(f) for f in res.flags],
            "mixed": [asdict(m) for m in res.mixed],
        }

    @app.get("/merge/place")
    def merge_place(request: Request, _: str = Depends(page_role("admin"))) -> Response:
        if r := require_merge_ready(request):
            return r
        ctx = merge_ctx()
        res: M.MergeResult = ctx["result"]
        if not res.consensus.complete:
            return render(request, "merge_place.html", step="place", steps=step_status(ctx), data=None, **ctx)
        windows = {w.pid: w for w in res.windows}
        items = {}
        for pid, p in ctx["projects"].items():
            w = windows.get(pid)
            items[pid] = {
                "id": pid, "title": p.title, "mentor": p.mentor, "assigned": p.assigned,
                "rank_a": ctx["ranks_a"].get(pid), "rank_b": ctx["ranks_b"].get(pid),
                "note_a": ctx["ra"].notes.get(pid, ""), "note_b": ctx["rb"].notes.get(pid, ""),
                "locked": p.assigned == "both",
                "above": w.above[-1] if w and w.above else None,
                "below": w.below[0] if w and w.below else None,
                "tied": w.tied[0] if w and w.tied else None,
                "displaced": bool(w and w.auto_key is None),
            }
        data = {"items": items, "team_tiers": {"A": ctx["ra"].tiers, "B": ctx["rb"].tiers},
                **layout_payload(ctx)}
        return render(request, "merge_place.html", step="place", steps=step_status(ctx), data=data, **ctx)

    @app.get("/api/placement")
    def get_placement(_: str = Depends(api_role("admin"))) -> dict:
        ctx = merge_ctx()
        if not ctx["result"].consensus.complete:
            raise HTTPException(400, "Resolve conflicts first")
        return layout_payload(ctx)

    @app.put("/api/placement")
    def put_placement(body: LayoutIn, _: str = Depends(api_role("admin"))) -> Response:
        if not merge_ready():
            raise HTTPException(400, "Both teams must submit first")
        ctx = merge_ctx()
        res: M.MergeResult = ctx["result"]
        if not res.consensus.complete:
            raise HTTPException(400, "Resolve conflicts first")
        try:
            tiers, unplaced = M.validate_layout(body.tiers, body.unplaced, res.consensus.order or [],
                                                set(ctx["projects"]))
        except ValueError as e:
            raise HTTPException(400, str(e))
        try:
            store.save_layout({"tiers": tiers, "unplaced": unplaced, "basis": res.basis}, body.version)
        except VersionConflict:
            return JSONResponse({"conflict": True, **layout_payload(merge_ctx())}, status_code=409)
        return JSONResponse(layout_payload(merge_ctx()))

    @app.post("/merge/placement/reset")
    def merge_placement_reset(request: Request, _: str = Depends(api_role("admin"))) -> Response:
        store.clear_layout()
        flash(request, "The board was reset to the automatic starting layout.", "ok")
        return redirect("/merge/place")

    @app.get("/merge/final")
    def merge_final(request: Request, _: str = Depends(page_role("admin"))) -> Response:
        if r := require_merge_ready(request):
            return r
        ctx = merge_ctx()
        res: M.MergeResult = ctx["result"]
        ms = ctx["ms"]
        stale = ms.final_tiers is not None and ms.final_source_hash != ctx["source_hash"]
        projects = ctx["projects"]
        items = {
            pid: {"id": pid, "title": p.title, "mentor": p.mentor, "assigned": p.assigned,
                  "rank_a": ctx["ranks_a"].get(pid), "rank_b": ctx["ranks_b"].get(pid),
                  "note_a": ctx["ra"].notes.get(pid, ""), "note_b": ctx["rb"].notes.get(pid, "")}
            for pid, p in projects.items()
        }
        return render(request, "merge_final.html", step="final", steps=step_status(ctx), stale=stale,
                      data={"items": items, "released": ms.released}, **ctx)

    @app.post("/merge/final/generate")
    def merge_final_generate(request: Request, _: str = Depends(api_role("admin"))) -> Response:
        if r := require_merge_ready(request):
            return r
        ctx = merge_ctx()
        res: M.MergeResult = ctx["result"]
        if res.proposal is None:
            flash(request, "Finish resolving conflicts and place every project first.", "error")
            return redirect(f"/merge/{res.stage}")
        try:
            store.save_final(res.proposal, ctx["source_hash"], None)
        except FinalReleased:
            flash(request, "The final list is finalized. Uncheck “Finalize” before regenerating it.", "error")
            return redirect("/merge/final")
        flash(request, "Final list generated from the merge. You can now fine-tune it by dragging.", "ok")
        return redirect("/merge/final")

    @app.get("/api/final")
    def get_final(_: str = Depends(api_role("admin"))) -> dict:
        ctx = merge_ctx()
        ms = ctx["ms"]
        final = ms.final_tiers or []
        return {"tiers": final, "breaks": ms.final_breaks, "version": ms.final_version,
                "released": ms.released, "violations": violations_json(final, ctx)}

    @app.put("/api/final")
    def put_final(body: FinalIn, _: str = Depends(api_role("admin"))) -> Response:
        ctx = merge_ctx()
        if ctx["ms"].final_tiers is None:
            raise HTTPException(400, "Generate the final list first")
        all_pids = set(ctx["projects"])
        try:
            tiers = M.validate_tiers(body.tiers, all_pids)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if {p for t in tiers for p in t} != all_pids:
            raise HTTPException(400, "Final list must contain every project exactly once")
        ids = [b.id for b in body.breaks]
        if len(set(ids)) != len(ids):
            raise HTTPException(400, "Duplicate line id")
        breaks = [{"id": b.id, "label": b.label.strip(), "after": min(b.after, len(tiers))} for b in body.breaks]
        try:
            version = store.save_final(tiers, None, body.version, breaks)
        except VersionConflict:
            ms = store.merge_state()
            final = ms.final_tiers or []
            return JSONResponse({"conflict": True, "tiers": final, "breaks": ms.final_breaks,
                                 "version": ms.final_version, "released": ms.released,
                                 "violations": violations_json(final, ctx)},
                                status_code=409)
        except FinalReleased:
            raise HTTPException(409, "The final list is finalized. Uncheck “Finalize” to edit it.")
        return JSONResponse({"version": version, "breaks": breaks, "violations": violations_json(tiers, ctx)})

    @app.post("/merge/final/release")
    def merge_final_release(
        request: Request, released: str = Form(""), _: str = Depends(api_role("admin"))
    ) -> Response:
        if released:
            if not store.set_released(True):
                flash(request, "Generate the final list first.", "error")
            else:
                flash(request, "The final list is finalized and Team A and Team B can now see it.", "ok")
        else:
            store.set_released(False)
            flash(request, "The final list is no longer visible to the teams, and you can edit it again.", "ok")
        return redirect("/merge/final")

    # ----------------------------------------------------------- export

    @app.get("/export/final.csv")
    def export_csv(_: str = Depends(api_role("admin"))) -> Response:
        ctx = merge_ctx()
        final = ctx["ms"].final_tiers
        if not final:
            raise HTTPException(400, "No final list yet")
        text = export_final(final, ctx["projects"], ctx["ra"].tiers, ctx["rb"].tiers,
                            ctx["ra"].notes, ctx["rb"].notes, ctx["ms"].final_breaks)
        return Response(text, media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="final-ranking.csv"'})

    @app.get("/export/snapshot.json")
    def export_snapshot(_: str = Depends(api_role("admin"))) -> Response:
        ctx = merge_ctx()
        snap = {
            "projects": [asdict(p) for p in ctx["projects"].values()],
            "team_a": asdict(ctx["ra"]),
            "team_b": asdict(ctx["rb"]),
            "merge": asdict(ctx["ms"]),
        }
        return Response(json.dumps(snap, indent=2), media_type="application/json",
                        headers={"Content-Disposition": 'attachment; filename="stackrank-snapshot.json"'})

    return app


def app_factory() -> FastAPI:
    # Load .env from the working directory; real environment variables win.
    load_dotenv(Path.cwd() / ".env", override=False)
    return create_app()
