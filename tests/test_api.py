import csv
import io
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from stackrank.main import create_app
from stackrank.merge import pair_key

CODES = {"A": "alpha-code", "B": "bravo-code", "admin": "admin-code"}
# The sample CSV, with Andrew IDs replaced by p01..p20 so tests can refer to them.
_rows = list(csv.reader(io.StringIO((Path(__file__).parent.parent / "samples" / "projects.csv").read_text())))
assert _rows[0] == ["title", "student_andrew_id", "mentor_name", "assigned"]
SAMPLE = "\n".join([",".join(_rows[0])] + [f"{t},p{i:02d},{m},{a}" for i, (t, _, m, a) in enumerate(_rows[1:], 1)])


@pytest.fixture
def app(tmp_path):
    return create_app(db_path=str(tmp_path / "t.db"), passcodes=CODES, secret_key="x" * 32)


def login(app, role):
    c = TestClient(app)
    r = c.post("/login", data={"passcode": CODES[role]}, follow_redirects=False)
    assert r.status_code == 303
    return c


def upload(admin, text=SAMPLE, confirm=""):
    return admin.post("/admin/projects", files={"file": ("p.csv", text, "text/csv")}, data={"confirm": confirm})


def save(client, tiers):
    v = client.get("/api/ranking").json()["version"]
    r = client.put("/api/ranking", json={"tiers": tiers, "version": v})
    assert r.status_code == 200, r.text
    return r.json()["version"]


def test_login_and_role_gates(app):
    anon = TestClient(app)
    assert anon.get("/admin", follow_redirects=False).headers["location"] == "/login"
    assert anon.get("/api/ranking").status_code == 401
    bad = anon.post("/login", data={"passcode": "nope"}, follow_redirects=False)
    assert bad.headers["location"] == "/login"
    a = login(app, "A")
    assert a.get("/api/final").status_code == 403
    assert a.get("/admin", follow_redirects=False).headers["location"] == "/login"
    assert a.post("/admin/reset", data={"confirm": "RESET"}).status_code == 403


def test_csv_validation(app):
    admin = login(app, "admin")
    r = upload(admin, "title,mentor_name\nx,m\n")
    assert "Missing column(s): student_andrew_id, assigned" in r.text
    r = upload(admin, "title,student_andrew_id,mentor_name,assigned\nX,jdoe,M,A\nY,JDoe,M,B\n")
    assert "appears more than once" in r.text  # Andrew IDs are case-insensitive
    r = upload(admin, "title,student_andrew_id,mentor_name,assigned\nX,j doe,M,A\n")
    assert "doesn&#39;t look like an Andrew ID" in r.text
    # Header spelling is flexible; mentor is optional.
    r = upload(admin, "Title,Student Andrew ID,Assigned\nX,jdoe,both\n")
    assert "Imported 1 projects" in r.text


def test_full_flow(app):
    admin = login(app, "admin")
    r = upload(admin)
    assert "Imported 20 projects" in r.text

    a, b = login(app, "A"), login(app, "B")
    da, db_ = a.get("/api/ranking").json(), b.get("/api/ranking").json()
    assert len(da["unranked"]) == 13 and len(db_["unranked"]) == 13
    # Isolation: team A cannot place team B's projects.
    v = da["version"]
    assert a.put("/api/ranking", json={"tiers": [["p14"]], "version": v}).status_code == 400

    # Team A: anchors p01>p02>p03>p04>p05>p06 with A-only projects interleaved; ties allowed.
    tiers_a = [["p07"], ["p01"], ["p08", "p09"], ["p02"], ["p03"], ["p10"], ["p04"], ["p11"],
               ["p05"], ["p12"], ["p06"], ["p13"]]
    # Team B swaps p02/p03 and p05/p06.
    tiers_b = [["p01"], ["p14"], ["p03"], ["p15"], ["p02"], ["p16"], ["p04"], ["p17", "p18"],
               ["p06"], ["p05"], ["p19"], ["p20"]]

    # Optimistic concurrency: a stale version gets 409 with the current state.
    va = save(a, tiers_a[:3])
    stale = a.put("/api/ranking", json={"tiers": tiers_a, "version": va - 1})
    assert stale.status_code == 409 and stale.json()["conflict"]

    # Submit is blocked until everything is ranked.
    assert a.post("/api/ranking/submit", json={"version": va}).status_code == 400
    va = save(a, tiers_a)
    assert a.put("/api/ranking/note", json={"pid": "p02", "note": "great demo"}).status_code == 200
    assert a.post("/api/ranking/submit", json={"version": va}).json()["status"] == "submitted"
    # Locked after submit.
    assert a.put("/api/ranking", json={"tiers": tiers_a, "version": va + 1}).status_code == 409

    # Merge not available until both submit.
    r = admin.get("/merge/compare", follow_redirects=False)
    assert r.headers["location"] == "/admin"

    vb = save(b, tiers_b)
    b.post("/api/ranking/submit", json={"version": vb})
    assert "Team B" not in a.get("/api/ranking").text  # payload is team A's only
    assert a.get("/api/ranking").json()["team"] == "A"

    assert admin.get("/merge/compare").status_code == 200

    # Resolve conflicts: take Team A's side on p02/p03, Team B's side on p05/p06.
    page = admin.get("/merge/resolve").text
    assert "Conflict 1 of up to 2" in page
    admin.post("/merge/decision", data={"x": "p02", "y": "p03", "rel": ">"})
    admin.post("/merge/decision", data={"x": "p05", "y": "p06", "rel": "<"})
    assert "All conflicts between shared projects are resolved" in admin.get("/merge/resolve").text

    # p12 (A: between p05 and p06) is displaced because p06 now ranks above p05, and
    # p15 (B: between p03 and p02) because p02 now ranks above p03.
    assert "Unplaced" in admin.get("/merge/place").text
    lay = admin.get("/api/placement").json()
    assert sorted(lay["unplaced"]) == ["p12", "p15"]
    anchors_in_order = [p for t in lay["tiers"] for p in t if p in {f"p{i:02d}" for i in range(1, 7)}]
    assert anchors_in_order == ["p01", "p02", "p03", "p04", "p06", "p05"]
    # Generating the final list is refused while projects are unplaced.
    admin.post("/merge/final/generate")
    assert admin.get("/merge/final").text.count("Generate final list") == 0

    # The board can't reorder shared projects.
    bad = [t[:] for t in lay["tiers"]]
    i1 = next(i for i, t in enumerate(bad) if "p01" in t)
    i2 = next(i for i, t in enumerate(bad) if "p02" in t)
    bad[i1], bad[i2] = bad[i2], bad[i1]
    r = admin.put("/api/placement", json={"tiers": bad, "unplaced": lay["unplaced"], "version": lay["version"]})
    assert r.status_code == 400 and "order from step 2" in r.json()["detail"]

    # Place p12 tied with p06 (inside its allowed range) and p15 at the very bottom (outside).
    tiers = [t[:] for t in lay["tiers"]]
    next(t for t in tiers if "p06" in t).append("p12")
    tiers.append(["p15"])
    r = admin.put("/api/placement", json={"tiers": tiers, "unplaced": [], "version": lay["version"]})
    assert r.status_code == 200, r.text
    placed = r.json()
    assert placed["unplaced"] == []
    assert [(f["kind"], f["x"]) for f in placed["flags"] if f["kind"] == "range"] == [("range", "p15")]
    # Stale version -> 409 with the current board.
    stale = admin.put("/api/placement", json={"tiers": tiers, "unplaced": [], "version": lay["version"]})
    assert stale.status_code == 409 and stale.json()["version"] == placed["version"]
    # The saved board is what the merge uses.
    assert admin.get("/api/placement").json()["tiers"] == placed["tiers"]
    admin.post("/merge/final/generate")
    final = admin.get("/api/final").json()
    flat = [p for t in final["tiers"] for p in t]
    assert sorted(flat) == [f"p{i:02d}" for i in range(1, 21)]
    assert final["violations"] == [] or all(v["severity"] != "hard" for v in final["violations"])

    # Manual edit that breaks an agreed order (p01 above p04 in both) is saved with a hard warning.
    tiers = [t[:] for t in final["tiers"]]
    pos1 = next(i for i, t in enumerate(tiers) if "p01" in t)
    pos4 = next(i for i, t in enumerate(tiers) if "p04" in t)
    tiers[pos1].remove("p01")
    tiers[pos4].remove("p04")
    tiers[pos1].append("p04")
    tiers[pos4].append("p01")
    tiers = [t for t in tiers if t]
    r = admin.put("/api/final", json={"tiers": tiers, "version": final["version"]})
    assert r.status_code == 200
    assert any(v["severity"] == "hard" and (v["x"], v["y"]) == ("p01", "p04") for v in r.json()["violations"])
    # Missing projects are rejected.
    assert admin.put("/api/final", json={"tiers": tiers[1:], "version": r.json()["version"]}).status_code == 400

    out = admin.get("/export/final.csv")
    rows = list(csv.DictReader(io.StringIO(out.text)))
    assert len(rows) == 20
    assert list(rows[0])[:5] == ["final_rank", "section", "title", "student_andrew_id", "mentor_name"]
    p02 = next(r for r in rows if r["student_andrew_id"] == "p02")
    assert p02["title"] == "Recipe Recommender" and p02["mentor_name"]
    assert p02["notes_a"] == "great demo" and p02["source"] == "Both (anchor)"
    assert p02["team_a_rank"] and p02["team_b_rank"]

    # Unlock marks the final list stale.
    admin.post("/admin/unlock/A")
    vb2 = a.get("/api/ranking").json()["version"]
    swapped = [t[:] for t in tiers_a]
    swapped[0], swapped[1] = swapped[1], swapped[0]
    a.put("/api/ranking", json={"tiers": swapped, "version": vb2})
    a.post("/api/ranking/submit", json={"version": vb2 + 1})
    assert "have changed since this final list was generated" in admin.get("/merge/final").text


def test_reupload_requires_reset_confirmation(app):
    admin = login(app, "admin")
    upload(admin)
    a = login(app, "A")
    save(a, [["p01"]])
    r = upload(admin)
    assert "Type RESET" in r.text
    r = upload(admin, confirm="RESET")
    assert "Imported 20 projects" in r.text
    assert a.get("/api/ranking").json()["tiers"] == []


def test_decision_cycle_rejected(app):
    admin = login(app, "admin")
    upload(admin, "title,student_andrew_id,mentor_name,assigned\nX,x,M,both\nY,y,M,both\nZ,z,M,both\n")
    a, b = login(app, "A"), login(app, "B")
    va = save(a, [["x"], ["y"], ["z"]])
    a.post("/api/ranking/submit", json={"version": va})
    vb = save(b, [["z"], ["y"], ["x"]])
    b.post("/api/ranking/submit", json={"version": vb})
    admin.post("/merge/decision", data={"x": "x", "y": "y", "rel": ">"})
    admin.post("/merge/decision", data={"x": "y", "y": "z", "rel": ">"})
    # x>y>z already implies x>z; deciding z>x is a contradiction... but x|z is no longer
    # unresolved. Pose it directly to verify the server-side check.
    r = admin.post("/merge/decision", data={"x": "z", "y": "x", "rel": ">"})
    assert "contradicts earlier decisions" in r.text
    assert admin.get("/merge/resolve").text.count("follows from your other decisions") == 1
    assert pair_key("x", "z") == "x|z"


def test_teams_can_edit_titles(app):
    admin = login(app, "admin")
    upload(admin)
    a, b = login(app, "A"), login(app, "B")

    def put(client, pid, title):
        return client.put("/api/project/title", json={"pid": pid, "title": title})

    # Team A renames a shared project; whitespace is tidied. Team B sees it.
    r = put(a, "p01", "  Campus   Bike Share v2 ")
    assert r.status_code == 200 and r.json()["title"] == "Campus Bike Share v2"
    assert b.get("/api/ranking").json()["titles"]["p01"] == "Campus Bike Share v2"
    # Teams can only rename projects they rank; titles can't be empty or too long.
    assert put(a, "p14", "Nope").status_code == 400
    assert put(b, "p14", "Accessible Campus Map").status_code == 200
    assert put(a, "p01", "   ").status_code == 400
    assert put(a, "p01", "x" * 201).status_code == 400
    assert a.put("/api/project/title", json={"pid": "p01", "title": "x"}).status_code == 200
    assert TestClient(app).put("/api/project/title", json={"pid": "p01", "title": "x"}).status_code == 401
    assert admin.put("/api/project/title", json={"pid": "p01", "title": "x"}).status_code == 403
    put(a, "p01", "Campus Bike Share v2")
    # The other team's payload never includes titles of projects it doesn't rank.
    assert "p07" not in b.get("/api/ranking").json()["titles"]

    # Locked once the team submits.
    tiers = [[p] for p in a.get("/api/ranking").json()["unranked"]]
    v = save(a, tiers)
    a.post("/api/ranking/submit", json={"version": v})
    assert put(a, "p02", "Too late").status_code == 409

    # The admin pages show the new titles.
    assert "Campus Bike Share v2" in admin.get("/admin").text
    assert "Accessible Campus Map" in admin.get("/admin").text


def test_final_list_divider_lines(app):
    admin = login(app, "admin")
    upload(admin, "title,student_andrew_id,mentor_name,assigned\n"
                  "X,x,M,both\nY,y,M,both\nZ,z,M,both\nW,w,M,A\n")
    a, b = login(app, "A"), login(app, "B")
    va = save(a, [["x"], ["y"], ["w"], ["z"]])
    a.post("/api/ranking/submit", json={"version": va})
    vb = save(b, [["x"], ["y"], ["z"]])
    b.post("/api/ranking/submit", json={"version": vb})
    admin.post("/merge/final/generate")
    final = admin.get("/api/final").json()
    assert final["tiers"] == [["x"], ["y"], ["w"], ["z"]] and final["breaks"] == []

    def put(breaks, version, tiers=final["tiers"]):
        return admin.put("/api/final", json={"tiers": tiers, "version": version, "breaks": breaks})

    lines = [{"id": "b1", "label": " A / B cutoff ", "after": 1}, {"id": "b2", "label": "B / C", "after": 3},
             {"id": "b3", "label": "", "after": 99}]
    r = put(lines, final["version"])
    assert r.status_code == 200, r.text
    saved = r.json()["breaks"]
    assert saved == [{"id": "b1", "label": "A / B cutoff", "after": 1}, {"id": "b2", "label": "B / C", "after": 3},
                     {"id": "b3", "label": "", "after": 4}]  # trimmed, clamped
    v = r.json()["version"]
    assert admin.get("/api/final").json()["breaks"] == saved

    # Validation: bad ids, duplicate ids, negative positions, long labels.
    assert put([{"id": "bad id!", "label": "", "after": 0}], v).status_code == 422
    assert put([{"id": "d", "label": "", "after": 0}] * 2, v).status_code == 400
    assert put([{"id": "d", "label": "", "after": -1}], v).status_code == 422
    assert put([{"id": "d", "label": "x" * 501, "after": 0}], v).status_code == 422
    # Stale version -> 409 with the current lines.
    stale = put([], v - 1)
    assert stale.status_code == 409 and stale.json()["breaks"] == saved

    # CSV: 'section' is the comment of the nearest line above each project.
    rows = list(csv.DictReader(io.StringIO(admin.get("/export/final.csv").text)))
    assert [(r["student_andrew_id"], r["section"]) for r in rows] == [
        ("x", ""), ("y", "A / B cutoff"), ("w", "A / B cutoff"), ("z", "B / C")]

    # Regenerating from the merge keeps the lines.
    admin.post("/merge/final/generate")
    assert admin.get("/api/final").json()["breaks"] == saved


def test_finalize_releases_final_list_to_teams(app):
    admin = login(app, "admin")
    upload(admin, "title,student_andrew_id,mentor_name,assigned\n"
                  "X,x,M,both\nY,y,M,both\nZ,z,M,both\nW,w,Dr W,A\n")
    a, b = login(app, "A"), login(app, "B")
    va = save(a, [["x"], ["y"], ["w"], ["z"]])
    a.post("/api/ranking/submit", json={"version": va})
    vb = save(b, [["x"], ["y"], ["z"]])
    b.post("/api/ranking/submit", json={"version": vb})

    # Nothing to release before the final list exists.
    assert "Generate the final list first" in admin.post("/merge/final/release", data={"released": "1"}).text
    assert "released the final list yet" in a.get("/final").text
    assert 'href="/final"' not in a.get("/rank").text

    admin.post("/merge/final/generate")
    final = admin.get("/api/final").json()
    r = admin.put("/api/final", json={"tiers": final["tiers"], "version": final["version"],
                                      "breaks": [{"id": "c1", "label": "Honors cutoff", "after": 2}]})
    v = r.json()["version"]
    assert "released the final list yet" in b.get("/final").text

    # Finalize: both teams see the list and the comment line; notes stay hidden.
    admin.post("/merge/final/release", data={"released": "1"})
    assert admin.get("/api/final").json()["released"] is True
    for team in (a, b):
        page = team.get("/final").text
        assert 'href="/final"' in team.get("/rank").text
        assert page.index(">X<") < page.index(">Y<") < page.index("Honors cutoff") < page.index(">W<") < page.index(">Z<")
        assert "Dr W" in page
    assert admin.get("/final", follow_redirects=False).headers["location"] == "/login"

    # While finalized, the list is locked: no edits, no regenerating.
    r = admin.put("/api/final", json={"tiers": final["tiers"][::-1], "version": v, "breaks": []})
    assert r.status_code == 409 and "finalized" in r.json()["detail"]
    assert "Uncheck" in admin.post("/merge/final/generate").text
    assert admin.get("/api/final").json()["tiers"] == final["tiers"]

    # Unchecking hides it from the teams and unlocks editing.
    admin.post("/merge/final/release", data={})
    assert "released the final list yet" in a.get("/final").text
    r = admin.put("/api/final", json={"tiers": final["tiers"][::-1], "version": v, "breaks": []})
    assert r.status_code == 200

    # Re-uploading the projects withdraws the release.
    admin.post("/merge/final/release", data={"released": "1"})
    upload(admin, "title,student_andrew_id,mentor_name,assigned\nQ,q,M,both\n", confirm="RESET")
    assert "released the final list yet" in a.get("/final").text


def test_snapshots_after_every_change(app):
    admin = login(app, "admin")
    upload(admin)
    a, b = login(app, "A"), login(app, "B")
    pids = a.get("/api/ranking").json()["unranked"]
    assert a.get("/api/snapshots").json()["snapshots"] == []

    save(a, [[pids[0]], [pids[1]], [pids[2]]])
    save(a, [[pids[2]], [pids[0]], [pids[1]]])
    a.put("/api/ranking/note", json={"pid": pids[0], "note": "great demo"})
    a.put("/api/ranking/note", json={"pid": pids[0], "note": "great demo"})  # unchanged: no snapshot
    a.put("/api/project/title", json={"pid": pids[1], "title": "Renamed Thing"})
    save(a, [[pids[2]], [pids[0]], [pids[1]]] + [[p] for p in pids[3:]])
    v = a.get("/api/ranking").json()["version"]
    assert a.post("/api/ranking/submit", json={"version": v}).status_code == 200
    admin.post(f"/admin/unlock/A")

    snaps = a.get("/api/snapshots").json()["snapshots"]
    events = [s["event"] for s in reversed(snaps)]
    assert len(events) == 7
    assert events[0].startswith("Ranked ") and events[1].startswith("Moved ")
    assert events[2].startswith("Added note on") and events[3].startswith("Renamed ")
    assert events[4:] == [f"Ranked {len(pids) - 3} projects", "Submitted", "Unlocked by the admin"]
    assert all(s["created_at"] for s in snaps)
    assert snaps[0]["ranked"] == snaps[0]["total"] == len(pids)

    # Each snapshot keeps the ranking, notes and titles as they were at the time.
    second = snaps[-2]["id"]
    page = a.get(f"/snapshot/{second}")
    assert page.status_code == 200
    assert "read-only snapshot" in page.text and "great demo" not in page.text
    assert f'href="/snapshot/{snaps[-1]["id"]}"' in page.text  # step to the older one
    assert "Renamed Thing" not in page.text
    later = a.get(f"/snapshot/{snaps[-4]['id']}").text
    assert "great demo" in later and "Renamed Thing" in later

    # Teams only see their own history; the admin sees both.
    assert b.get("/api/snapshots").json()["snapshots"] == []
    assert b.get(f"/snapshot/{second}").status_code == 404
    assert b.get("/api/snapshots?team=A").status_code == 403
    assert admin.get("/api/snapshots?team=A").json()["snapshots"] == snaps
    assert admin.get(f"/snapshot/{second}").status_code == 200
    assert "Renamed Thing" in admin.get("/history/A").text
    assert a.get("/history/A").status_code == 200

    # Resetting erases the history along with the rankings.
    admin.post("/admin/reset", data={"confirm": "RESET"})
    assert admin.get("/api/snapshots?team=A").json()["snapshots"] == []


@pytest.mark.parametrize("raw", ["/stackrank", "stackrank/", "/stackrank/"])
def test_root_path_prefixes_links_redirects_and_cookie(tmp_path, raw):
    app = create_app(db_path=str(tmp_path / "t.db"), passcodes=CODES, secret_key="x" * 32, root_path=raw)
    c = TestClient(app)
    # The proxy strips the prefix, so the app sees bare paths but builds prefixed URLs.
    assert c.get("/admin", follow_redirects=False).headers["location"] == "/stackrank/login"
    page = c.get("/login").text
    assert 'href="/stackrank/static/style.css"' in page
    assert 'action="/stackrank/login"' in page
    assert 'data-base="/stackrank"' in page
    assert c.get("/static/style.css").status_code == 200
    r = c.post("/login", data={"passcode": CODES["admin"]}, follow_redirects=False)
    assert r.headers["location"] == "/stackrank/"
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("stackrank_session=") and "path=/stackrank;" in cookie
    # A proxy that forwards the prefix unchanged also works.
    assert c.get("/stackrank/static/style.css").status_code == 200


def test_no_root_path_by_default(app):
    page = TestClient(app).get("/login").text
    assert 'href="/static/style.css"' in page and 'data-base=""' in page


def test_admin_changes_project_assignment(app):
    admin = login(app, "admin")
    upload(admin)
    a, b = login(app, "A"), login(app, "B")

    def submit_all(client):
        d = client.get("/api/ranking").json()
        save(client, d["tiers"] + [[p] for p in d["unranked"]])
        v = client.get("/api/ranking").json()["version"]
        assert client.post("/api/ranking/submit", json={"version": v}).status_code == 200

    submit_all(a)
    submit_all(b)
    da = a.get("/api/ranking").json()
    a_only = next(p for t in da["tiers"] for p in t if p not in da["anchors"])
    stale_version = da["version"]

    # A-only -> both: A keeps its ranking (now marked shared); B must rank it and is unlocked.
    r = admin.post(f"/admin/assign/{a_only}", data={"assigned": "both"})
    assert "Team B was unlocked" in r.text
    da2, db2 = a.get("/api/ranking").json(), b.get("/api/ranking").json()
    assert da2["status"] == "submitted" and da2["tiers"] == da["tiers"] and a_only in da2["anchors"]
    assert da2["version"] > stale_version
    assert db2["status"] == "draft" and db2["unranked"] == [a_only]
    assert b.get("/api/snapshots").json()["snapshots"][0]["event"].startswith("Admin added")
    submit_all(b)

    # both -> B: it leaves A's ranking (and A's note) and A stays submitted.
    admin.post(f"/admin/unlock/A")
    a.put("/api/ranking/note", json={"pid": a_only, "note": "hi"})
    admin.post(f"/admin/assign/{a_only}", data={"assigned": "B"})
    da3 = a.get("/api/ranking").json()
    assert a_only not in {p for t in da3["tiers"] for p in t} and a_only not in da3["notes"]
    assert all(da3["tiers"])  # no empty tier left behind
    assert a_only not in da3["titles"]

    # A stale client save gets a 409 with fresh data, not a 400.
    r = a.put("/api/ranking", json={"tiers": da["tiers"], "version": stale_version})
    assert r.status_code == 409 and a_only not in r.json()["titles"]

    assert admin.post(f"/admin/assign/{a_only}", data={"assigned": "C"}).status_code == 400
    assert admin.post("/admin/assign/nope", data={"assigned": "A"}).status_code == 404
    assert a.post(f"/admin/assign/{a_only}", data={"assigned": "A"}).status_code == 403


def test_backup_and_restore(app):
    admin = login(app, "admin")
    upload(admin)
    a = login(app, "A")
    va = save(a, [["p01", "p07"], ["p02"]])
    a.put("/api/ranking/note", json={"pid": "p02", "note": "great demo"})
    admin.post("/admin/assign/p07", data={"assigned": "both"})

    r = admin.get("/admin/backup.json")
    assert r.status_code == 200
    assert re.fullmatch(r'attachment; filename="stackrank-backup-\d{4}-\d\d-\d\d_\d{6}Z\.json"',
                        r.headers["content-disposition"])
    backup = r.content
    before = app.state.store.export_all()
    assert login(app, "B").get("/admin/backup.json").status_code == 403

    # Change things after the backup, then restore it.
    upload(admin, confirm="RESET")
    assert a.get("/api/ranking").json()["tiers"] == []

    def restore(content, confirm="RESTORE"):
        return admin.post("/admin/restore", files={"file": ("b.json", content, "application/json")},
                          data={"confirm": confirm})

    assert "Type RESTORE" in restore(backup, confirm="").text
    assert "Restored the backup" in restore(backup).text
    after = app.state.store.export_all()
    ranking = a.get("/api/ranking").json()
    assert ranking["tiers"] == [["p01", "p07"], ["p02"]]
    assert ranking["version"] > va  # pages left open see a newer version and reload
    strip = lambda d: {k: [{c: v for c, v in row.items() if "version" not in c} for row in d[k]]
                       for k in ("projects", "rankings", "merge_state", "snapshots")}
    assert strip(after) == strip(before)
    # A stale client can't overwrite the restored ranking.
    assert a.put("/api/ranking", json={"tiers": [], "version": va}).status_code == 409

    # Bad files are rejected and change nothing.
    assert "isn&#39;t valid JSON" in restore(b"nope").text
    assert "isn&#39;t a Stack Rank backup" in restore(b'{"a": 1}').text
    broken = json.loads(backup)
    broken["projects"].append({"id": "zz", "title": "X", "assigned": "C", "ord": 99})
    assert "Restore failed, nothing was changed" in restore(json.dumps(broken)).text
    assert app.state.store.export_all()["projects"] == after["projects"]
