# Stack Rank Merge

Two grading teams each stack-rank the term projects they graded (drag and drop, ties allowed). The admin then merges the two rankings step by step.

## Run

```bash
uv sync
cp .env.sample .env     # then edit .env and fill in the passcodes and secret key
uv run uvicorn stackrank.main:app_factory --factory --host 0.0.0.0 --port 8000
```

The app reads `.env` from the directory it's started in. Real environment variables override values in `.env`. `.env` is git-ignored.

| Variable | Purpose |
|---|---|
| `STACKRANK_PASSCODE_A/B/ADMIN` | One shared passcode per role. Each one that's missing is generated at startup and printed to the console. |
| `STACKRANK_SECRET_KEY` | Signs the session cookies. If it isn't set, everyone is logged out whenever the server restarts. |
| `STACKRANK_DB` | Path to the SQLite file (default `./stackrank.db`). |
| `STACKRANK_HTTPS_ONLY=1` | Sends the cookie over HTTPS only. Set it when running behind a TLS proxy. |
| `STACKRANK_ROOT_PATH` | URL prefix when the app is served from a subdirectory, such as `/stackrank`. Leave it empty when it's served at the root. |

### Docker Compose

```bash
cp compose.sample.yaml compose.yaml   # then adjust ports etc. if needed
cp .env.sample .env                   # then fill in the passcodes and secret key
docker compose up -d --build
```

The database is stored on the host in `./docker-data/stackrank.db` (mounted at `/data` in the container); `STACKRANK_DB` in `.env` is ignored here. The app runs as `PUID`/`PGID` (default 1000:1000) and owns `./docker-data`; set them in `compose.yaml` to your own `id -u`/`id -g` if they differ. The sample publishes port 8000 on `127.0.0.1` only, so put a reverse proxy in front or change the port mapping. Generated passcodes show up in `docker compose logs`. `compose.yaml` and `docker-data/` are git-ignored.

Run it behind HTTPS (for example Caddy or nginx) if it's reachable outside a trusted network.

### Serving from a subdirectory

To serve the app at a path such as `https://example.com/stackrank/`, set `STACKRANK_ROOT_PATH=/stackrank` in `.env`. Its links, redirects and the session cookie then use that prefix. The proxy may strip the prefix or pass it through; the app accepts both. For example:

```nginx
location = /stackrank { return 301 /stackrank/; }
location /stackrank/ {
    proxy_pass http://127.0.0.1:8000/;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

```caddy
example.com {
    redir /stackrank /stackrank/
    handle_path /stackrank/* {
        reverse_proxy 127.0.0.1:8000
    }
}
```

## Workflow

1. **Admin → Setup**: upload a CSV with the columns `title,student_andrew_id,mentor_name,assigned`, where `assigned` is `A`, `B` or `both`. Each student's Andrew ID identifies their project, so Andrew IDs must be unique. Projects marked `both` are the *anchors* that tie the two rankings together. `samples/projects.csv` is a 20-project example.

   You can change who ranks a project at any time from the project list on *Setup*, without losing the rankings. A team that gains a project gets it as unranked, and is unlocked if it had submitted. A team that loses a project has it removed from its ranking, along with its note. Both changes are recorded in the team's history. One way to use this: assign every project to `A` or `B`, let both teams rank, ask each team to pick a few anchor projects, switch those to `both`, and have the other team rank them.
2. **Teams → Our ranking**: each team drags projects into ranks. Dropping a project onto a row ties it with that row; dropping it in the gap between rows gives it a new rank. Changes save automatically, and teammates see them within 10 seconds. Teams can add notes, which only the admin sees, and can edit project titles (✎ on a card). Titles are shared, so a renamed project shows the new title to the other team, in the merge and in the export. A team can submit once every project is ranked, and submitting locks its ranking. The admin can unlock it.

   **History**: every change (a move, a note, a rename, submitting, the admin unlocking) is saved as a timestamped snapshot with a short description, such as *Moved “Bus Tracker” to #3 (tied)*. Open *History* on the ranking page and click a snapshot to open a read-only copy in a new window, with *Older*/*Newer* buttons to step through. A snapshot keeps the titles and notes as they were at that time. Teams see only their own history. The admin sees both teams' history from *Setup → History*. Uploading a new project list or resetting erases the history.
3. **Admin → Merge**, available once both teams have submitted:
   1. **Compare**: the two lists side by side, with a line linking each anchor's position in A to its position in B.
   2. **Resolve conflicts**: for each pair of anchors the teams order in opposite ways, you pick the winner or call a tie, largest disagreement first. Pairs your earlier decisions already settle are skipped. A choice that would contradict earlier decisions is rejected. When one team tied a pair and the other didn't, the strict order is used, and you can override it.
   3. **Place projects**: a drag-and-drop board. Shared projects are locked (🔒) in the order from step 2. Each single-team project starts in the gap its team put it in. Projects your step-2 decisions displaced wait in an *Unplaced* tray. When both teams have projects in the same gap, the starting order is a guess from each project's relative position in its own team's list. Those gaps are listed under *Check these spots*. The tray sits beside the board, and each unplaced card shows its slice of the team list. Hovering over a card marks its old neighbours on the board. Drag to adjust. A project dropped outside the range its team implied is flagged, as is any reversal of a team's own order. These are warnings only. Every project must leave the tray before you continue.
   4. **Final list**: generate it, then fine-tune it by dragging. Moves that break an order both teams agreed on are flagged in red; orders that came from only one team are flagged in amber. These are warnings only, and your moves are always kept. You can add horizontal lines with comments between ranks, such as grade cutoffs. Click the small *+* between two ranks to add one, drag a line by its handle, and click its text to edit. Export as CSV or as a full JSON snapshot. In the CSV, `section` holds the comment of the nearest line above each project.
   5. **Finalize**: tick *Finalize* on the final-list page to release the list to both teams. They see it under *Final list*: rank, title, Andrew ID, mentor and your comment lines, but no notes or original ranks. The list is locked while it's released. Untick *Finalize* to hide it from the teams and edit it again. Uploading a new project list or resetting withdraws the release.

**Backups**: *Setup → Backup → Download backup* saves everything (projects, both teams' rankings, notes and history, and all merge work) as a JSON file named with the time it was made, such as `stackrank-backup-2026-12-02_153000Z.json` (UTC). *Restore* replaces all current data with a backup's; if anything exists you must type **RESTORE** to confirm. A file that isn't a valid backup is rejected and nothing changes. Teams' open pages reload to the restored state.

Every decision and answer can be undone. If a team is unlocked and changes its ranking after the final list was generated, the final page shows that it's out of date and offers to regenerate it.

## Development

```bash
uv run pytest
```

- `stackrank/merge.py`: all of the merge logic, as pure functions. Tested in `tests/test_merge.py`.
- `stackrank/history.py`: describes the change behind each snapshot. Tested in `tests/test_history.py`.
- `stackrank/main.py`: the FastAPI routes. `tests/test_api.py` runs the whole flow end to end.
- `stackrank/static/tierboard.js`: the shared drag-and-drop tier board. It uses SortableJS 1.15.2, kept in `static/vendor/`, so no CDN is needed.
