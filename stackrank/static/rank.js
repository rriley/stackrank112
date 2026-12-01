import { TierBoard, api, el, toast, url } from "./tierboard.js";

const DATA = JSON.parse(document.getElementById("data").textContent);
const items = DATA.items;
const statusEl = document.getElementById("save-status");
const submitBtn = document.getElementById("submit-btn");
const unrankedCount = document.getElementById("unranked-count");
const lockedBanner = document.getElementById("locked-banner");
const dlg = document.getElementById("note-dlg");

let state = { version: 0, tiers: [], unranked: [], notes: {}, status: "draft" };
let inflight = false;
let pending = null;

function card(pid) {
  const it = items[pid];
  const note = state.notes[pid];
  return el(
    "div",
    { class: "card" + (it.anchor ? " anchor" : ""), dataset: { pid }, title: note ? `Note: ${note}` : "" },
    el("div", { class: "t" }, it.title),
    el("div", { class: "m" }, it.mentor ? `${it.id} · ${it.mentor}` : it.id),
    el(
      "div",
      { class: "meta" },
      it.anchor ? el("span", { class: "pill anchor", title: "Also ranked by the other team" }, "shared") : null
    ),
    el(
      "button",
      {
        class: "note-btn" + (note ? " has" : ""),
        title: note ? "Edit title or note" : "Edit title or add note",
        type: "button",
        onclick: (e) => {
          e.stopPropagation();
          openNote(pid);
        },
      },
      note ? "📝" : "✎"
    )
  );
}

const board = new TierBoard({
  root: document.getElementById("board"),
  tray: document.getElementById("tray"),
  renderCard: card,
  onChange: (tiers, unranked) => {
    state.tiers = tiers;
    state.unranked = unranked;
    refreshChrome();
    queueSave();
  },
});

function refreshChrome() {
  const locked = state.status === "submitted";
  lockedBanner.hidden = !locked;
  submitBtn.hidden = locked;
  submitBtn.disabled = state.unranked.length > 0;
  submitBtn.title = state.unranked.length ? "Rank every project before submitting" : "";
  unrankedCount.textContent = state.unranked.length;
  document.getElementById("tray-wrap").hidden = locked && state.unranked.length === 0;
  if (!inflight && !pending) statusEl.textContent = locked ? "Submitted — locked" : "All changes saved";
}

function apply(data) {
  // The admin added or removed one of our projects: the page's item list is stale.
  const pids = Object.keys(data.titles || {});
  if (pids.length !== Object.keys(items).length || pids.some((pid) => !items[pid])) {
    location.reload();
    return;
  }
  for (const [pid, title] of Object.entries(data.titles || {})) items[pid].title = title;
  const anchors = new Set(data.anchors || []);
  for (const pid of pids) items[pid].anchor = anchors.has(pid);
  state = {
    version: data.version,
    tiers: data.tiers,
    unranked: data.unranked,
    notes: data.notes,
    status: data.status,
  };
  board.readOnly = state.status === "submitted";
  board.setState(state.tiers, state.unranked);
  refreshChrome();
  refreshHistory();
}

function queueSave() {
  pending = state.tiers;
  if (!inflight) flush();
}

async function flush() {
  if (!pending) return;
  const tiers = pending;
  pending = null;
  inflight = true;
  statusEl.textContent = "Saving…";
  const res = await api("PUT", "/api/ranking", { tiers, version: state.version });
  inflight = false;
  if (res.ok) {
    state.version = res.data.version;
    refreshHistory();
    if (pending) return flush();
    refreshChrome();
  } else if (res.status === 409) {
    pending = null;
    apply(res.data);
    toast("A teammate changed the ranking at the same time — showing their latest version. Please redo your last move.", 6000);
  } else if (res.status === 401) {
    location.href = url("/login");
  } else {
    statusEl.textContent = "Save failed";
    toast((res.data && res.data.detail) || "Save failed");
  }
}

async function poll() {
  if (board.dragging || inflight || pending || dlg.open) return;
  const res = await api("GET", "/api/ranking");
  if (!res.ok) return;
  const d = res.data;
  if (
    d.version !== state.version ||
    d.status !== state.status ||
    JSON.stringify(d.notes) !== JSON.stringify(state.notes) ||
    Object.entries(d.titles || {}).some(([pid, t]) => items[pid] && items[pid].title !== t)
  ) {
    apply(d);
  }
}

// Snapshot history ---------------------------------------------------------
const historyWrap = document.getElementById("history-wrap");
const historyList = document.getElementById("history-list");
let historyStale = true;

async function refreshHistory() {
  historyStale = true;
  if (!historyWrap.open) return;
  const res = await api("GET", "/api/snapshots");
  if (!res.ok) return;
  historyStale = false;
  const rows = res.data.snapshots;
  historyList.replaceChildren(
    ...(rows.length
      ? rows.map((s) =>
          el(
            "li",
            {},
            el(
              "a",
              { href: url(`/snapshot/${s.id}`), target: "_blank", rel: "noopener" },
              el("time", { datetime: s.created_at, title: s.created_at }, new Date(s.created_at).toLocaleString()),
              el("span", { class: "ev" }, s.event),
              el("span", { class: "small muted" }, `${s.ranked}/${s.total} ranked`),
              s.status === "submitted" ? el("span", { class: "pill submitted" }, "submitted") : null
            )
          )
        )
      : [el("li", { class: "empty" }, "No snapshots yet. One is saved after each change.")])
  );
}
historyWrap.addEventListener("toggle", () => {
  if (historyWrap.open && historyStale) refreshHistory();
});

let notePid = null;
function openNote(pid) {
  notePid = pid;
  const locked = state.status === "submitted";
  const it = items[pid];
  dlg.querySelector(".sub").textContent = it.mentor ? `${it.id} · ${it.mentor}` : it.id;
  const ti = dlg.querySelector(".title-input");
  ti.value = it.title;
  ti.readOnly = locked;
  const ta = dlg.querySelector("textarea");
  ta.value = state.notes[pid] || "";
  ta.readOnly = locked;
  dlg.querySelector(".save").hidden = locked;
  dlg.showModal();
  ti.focus();
}
dlg.querySelector(".cancel").addEventListener("click", () => dlg.close());
dlg.querySelector(".save").addEventListener("click", async () => {
  const title = dlg.querySelector(".title-input").value.trim();
  if (!title) return toast("The title can't be empty");
  if (title !== items[notePid].title) {
    const res = await api("PUT", "/api/project/title", { pid: notePid, title });
    if (!res.ok) return toast((res.data && res.data.detail) || "Could not save title");
    items[notePid].title = res.data.title;
  }
  const note = dlg.querySelector("textarea").value;
  if (note !== (state.notes[notePid] || "")) {
    const res = await api("PUT", "/api/ranking/note", { pid: notePid, note });
    if (!res.ok) return toast((res.data && res.data.detail) || "Could not save note");
    if (note.trim()) state.notes[notePid] = note;
    else delete state.notes[notePid];
  }
  dlg.close();
  board.render();
  refreshHistory();
});
dlg.querySelector(".title-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") dlg.querySelector(".save").click();
});

submitBtn.addEventListener("click", async () => {
  if (!confirm("Submit your team's final ranking? It will be locked; the admin can unlock it if needed.")) return;
  const res = await api("POST", "/api/ranking/submit", { version: state.version });
  if (res.ok) {
    apply(res.data);
    toast("Submitted. Thank you!");
  } else if (res.status === 409) {
    apply(res.data);
    toast("The ranking changed just before submitting — please review and submit again.", 6000);
  } else {
    toast((res.data && res.data.detail) || "Submit failed");
  }
});

document.getElementById("sort-unranked").addEventListener("click", () => {
  // Convenience: put every unranked project at the bottom as its own rank.
  if (!state.unranked.length || state.status === "submitted") return;
  const tiers = [...state.tiers, ...state.unranked.map((p) => [p])];
  board.setState(tiers, []);
  board.onChange(tiers, []);
});

const first = await api("GET", "/api/ranking");
if (first.ok) apply(first.data);
setInterval(poll, 10000);
