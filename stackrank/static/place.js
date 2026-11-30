import { TierBoard, api, el, toast, url } from "./tierboard.js";

const DATA = JSON.parse(document.getElementById("data").textContent);
const items = DATA.items;
const statusEl = document.getElementById("save-status");
const undoBtn = document.getElementById("undo-btn");
const continueBtn = document.getElementById("continue-btn");
const unplacedCount = document.getElementById("unplaced-count");
const trayWrap = document.getElementById("tray-wrap");
const flagsEl = document.getElementById("flags");
const mixedEl = document.getElementById("mixed");

let state = { tiers: [], unplaced: [], version: 0, flags: [], mixed: [] };
let flagged = new Set();
const history = [];
let inflight = false;
let pending = null;

const T = (pid) => (pid && items[pid] ? items[pid].title : "");
const TEAM_TIERS = DATA.team_tiers;
const isAnchor = (pid) => items[pid].assigned === "both";

// ---- where a single-team project sat in its own team's list

function teamPosition(pid) {
  const team = items[pid].assigned;
  const tiers = TEAM_TIERS[team] || [];
  const i = tiers.findIndex((t) => t.includes(pid));
  return { team, tiers, i };
}

function nearestAnchorTier(tiers, from, step) {
  for (let j = from + step; j >= 0 && j < tiers.length; j += step) if (tiers[j].some(isAnchor)) return j;
  return null;
}

function contextBlock(pid) {
  const { team, tiers, i } = teamPosition(pid);
  if (i < 0) return null;
  const ranks = [];
  let seen = 0;
  for (const t of tiers) {
    ranks.push(seen + 1);
    seen += t.length;
  }
  const lo = nearestAnchorTier(tiers, i, -1) ?? 0;
  const hi = nearestAnchorTier(tiers, i, 1) ?? tiers.length - 1;
  // Show the bounding shared projects and up to two rows either side of the project.
  const rows = [];
  if (i - lo > 3) rows.push(lo, { more: i - 2 - lo - 1 }, i - 2, i - 1);
  else for (let j = lo; j < i; j++) rows.push(j);
  rows.push(i);
  if (hi - i > 3) rows.push(i + 1, i + 2, { more: hi - (i + 2) - 1 }, hi);
  else for (let j = i + 1; j <= hi; j++) rows.push(j);

  const box = el("div", { class: "ctx" },
    el("div", { class: "ctx-title" }, `In Team ${team}'s list`,
      el("button", { class: "link small", type: "button", style: "float:right; text-transform:none",
        onclick: (e) => { e.stopPropagation(); mark(pid, true); } }, "show on board")));
  for (const r of rows) {
    if (typeof r === "object") {
      box.appendChild(el("div", { class: "ctx-row more" }, el("span", { class: "rk" }, ""), `… ${r.more} more`));
      continue;
    }
    const names = tiers[r].map((p) => (isAnchor(p) ? `🔒 ${T(p)}` : T(p))).join(" = ");
    box.appendChild(el("div", { class: "ctx-row" + (r === i ? " me" : "") }, el("span", { class: "rk" }, `#${ranks[r]}`), names));
  }
  return box;
}

// ---- mark an unplaced project's old neighbours on the board

let marked = null;
let sticky = false; // set by "show on board": survives leaving the tray
function mark(pid, scroll = false) {
  clearMarks();
  sticky = scroll;
  const { team, tiers, i } = teamPosition(pid);
  if (i < 0) return;
  const me = T(pid);
  const labels = new Map();
  const add = (pids, text) => pids.forEach((p) => p !== pid && !labels.has(p) && labels.set(p, text));
  add(tiers[i], `Team ${team} tied ${me} with this`);
  if (i > 0) add(tiers[i - 1], `▼ Team ${team} put ${me} just below this`);
  if (i < tiers.length - 1) add(tiers[i + 1], `▲ Team ${team} put ${me} just above this`);
  const up = nearestAnchorTier(tiers, i, -1);
  const down = nearestAnchorTier(tiers, i, 1);
  if (up !== null) add(tiers[up], `▼ Team ${team} put ${me} below this`);
  if (down !== null) add(tiers[down], `▲ Team ${team} put ${me} above this`);
  let first = null;
  for (const [p, text] of labels) {
    const c = document.querySelector(`#board .card[data-pid="${CSS.escape(p)}"]`);
    if (!c) continue;
    c.classList.add("ctx-mark");
    c.dataset.ctx = text;
    first = first || c;
  }
  marked = pid;
  if (scroll && first) first.scrollIntoView({ behavior: "smooth", block: "center" });
}

function clearMarks() {
  document.querySelectorAll("#board .card.ctx-mark").forEach((c) => {
    c.classList.remove("ctx-mark");
    delete c.dataset.ctx;
  });
  marked = null;
  sticky = false;
}

function hint(it) {
  if (it.assigned === "both") return null;
  const team = `Team ${it.assigned}`;
  if (it.tied) return `${team}: tied with ${T(it.tied)}`;
  const parts = [];
  if (it.above) parts.push(`below ${T(it.above)}`);
  if (it.below) parts.push(`above ${T(it.below)}`);
  return parts.length ? `${team}: just ${parts.join(", just ")}` : `${team}: no shared projects to compare with`;
}

function card(pid) {
  const it = items[pid];
  const notes = [it.note_a && `Team A: ${it.note_a}`, it.note_b && `Team B: ${it.note_b}`].filter(Boolean).join("\n\n");
  const cls = [
    "card",
    `src-${it.assigned}`,
    it.locked ? "locked" : "",
    flagged.has(pid) ? "flagged" : "",
    it.displaced ? "displaced" : "",
  ].join(" ");
  return el(
    "div",
    { class: cls, dataset: { pid }, title: it.locked ? "Shared project: order fixed in step 2" : notes },
    it.locked ? el("span", { class: "lock" }, "🔒") : null,
    el("div", { class: "t" }, it.title),
    el("div", { class: "m" }, it.mentor ? `${it.id} · ${it.mentor}` : it.id),
    el(
      "div",
      { class: "meta" },
      it.rank_a ? el("span", { class: "pill a" }, `A #${it.rank_a}`) : null,
      it.rank_b ? el("span", { class: "pill b" }, `B #${it.rank_b}`) : null,
      notes && !it.locked ? el("span", { class: "small muted", title: notes }, "📝") : null
    ),
    hint(it) ? el("div", { class: "hint" }, hint(it)) : null,
    it.assigned !== "both" ? contextBlock(pid) : null
  );
}

const board = new TierBoard({
  root: document.getElementById("board"),
  tray: document.getElementById("tray"),
  renderCard: card,
  isLocked: (pid) => items[pid].locked,
  onDragStart: (pid) => {
    if (state.unplaced.includes(pid)) mark(pid);
  },
  onDragEnd: () => clearMarks(),
  onChange: (tiers, unplaced) => {
    history.push({ tiers: state.tiers, unplaced: state.unplaced });
    undoBtn.disabled = false;
    state.tiers = tiers;
    state.unplaced = unplaced;
    refreshChrome();
    save();
  },
});

function highlight(pids) {
  document.querySelectorAll(".card.highlight").forEach((c) => c.classList.remove("highlight"));
  let first = null;
  for (const pid of pids) {
    const c = document.querySelector(`.card[data-pid="${CSS.escape(pid)}"]`);
    if (c) {
      c.classList.add("highlight");
      first = first || c;
    }
  }
  if (first) first.scrollIntoView({ behavior: "smooth", block: "center" });
  setTimeout(() => document.querySelectorAll(".card.highlight").forEach((c) => c.classList.remove("highlight")), 2500);
}

function between(m) {
  if (m.above.length && m.below.length) return `Between ${m.above.map(T).join(" = ")} and ${m.below.map(T).join(" = ")}`;
  if (m.below.length) return `Above ${m.below.map(T).join(" = ")}`;
  return `Below ${m.above.map(T).join(" = ")}`;
}

function renderSide() {
  // Outline only projects outside their team's range; order flags implicate two
  // projects and it's not clear which one moved.
  flagged = new Set(state.flags.filter((f) => f.kind === "range").map((f) => f.x));
  mixedEl.innerHTML = "";
  if (state.mixed.length) {
    const ul = el("ul", { class: "side-list" });
    for (const m of state.mixed) {
      const nA = m.pids.filter((p) => items[p].assigned === "A").length;
      const nB = m.pids.length - nA;
      ul.appendChild(
        el(
          "li",
          { onclick: () => highlight(m.pids), title: "Click to highlight" },
          el("b", {}, between(m)),
          el("div", { class: "muted" }, `${nA} Team A + ${nB} Team B project${nB === 1 ? "" : "s"}. The order between the teams is a first guess.`)
        )
      );
    }
    mixedEl.appendChild(ul);
  } else {
    mixedEl.appendChild(el("p", { class: "small muted" }, "No gap mixes both teams' projects."));
  }

  flagsEl.innerHTML = "";
  if (!state.flags.length) {
    flagsEl.appendChild(el("p", { class: "small", style: "color:var(--ok)" }, "✓ Every placed project fits where its team put it."));
    return;
  }
  const ul = el("ul", { class: "side-list" });
  const add = (pids, ...text) =>
    ul.appendChild(el("li", { onclick: () => highlight(pids), title: "Click to highlight" }, ...text));
  for (const f of state.flags.filter((f) => f.kind === "range")) {
    const where = f.tied
      ? `tied with ${T(f.tied)}`
      : [f.above && `just below ${T(f.above)}`, f.below && `just above ${T(f.below)}`].filter(Boolean).join(" and ");
    add([f.x], el("b", {}, T(f.x)), ` is outside where Team ${f.team} put it (${where || "anywhere"}).`);
  }
  // Group order flags by the project that is now too high: "Team A ranked X, Y and Z above W."
  const groups = new Map();
  for (const f of state.flags.filter((f) => f.kind === "order")) {
    const k = `${f.team}|${f.y}`;
    if (!groups.has(k)) groups.set(k, { team: f.team, y: f.y, xs: [] });
    groups.get(k).xs.push(f.x);
  }
  for (const g of groups.values()) {
    const names = g.xs.map(T);
    const list = names.length > 3 ? `${names.slice(0, 3).join(", ")} and ${names.length - 3} more` : names.join(", ");
    add([g.y, ...g.xs], `Team ${g.team} ranked ${list} above `, el("b", {}, T(g.y)), ".");
  }
  flagsEl.appendChild(ul);
}

function refreshChrome() {
  const n = state.unplaced.length;
  unplacedCount.textContent = n;
  trayWrap.classList.toggle("done", n === 0);
  continueBtn.classList.toggle("disabled", n > 0);
  continueBtn.setAttribute("aria-disabled", n > 0 ? "true" : "false");
  continueBtn.title = n > 0 ? "Place every project first" : "";
  const step = document.querySelector(`.steps a[href="${url("/merge/place")}"]`);
  if (step) {
    step.classList.toggle("done", n === 0);
    step.querySelector(".st").textContent = n === 0 ? "✓ all placed" : "projects to place";
  }
  const fin = document.querySelector(`.steps a[href="${url("/merge/final")}"]`);
  if (fin && !fin.classList.contains("done")) {
    fin.classList.toggle("blocked", n > 0);
    fin.querySelector(".st").textContent = n === 0 ? "ready to generate" : "after step 3";
  }
}

function apply(d) {
  state = { tiers: d.tiers, unplaced: d.unplaced, version: d.version, flags: d.flags, mixed: d.mixed };
  renderSide();
  board.setState(state.tiers, state.unplaced);
  refreshChrome();
}

function save() {
  pending = { tiers: state.tiers, unplaced: state.unplaced };
  if (!inflight) flush();
}

async function flush() {
  if (!pending) return;
  const body = { ...pending, version: state.version };
  pending = null;
  inflight = true;
  statusEl.textContent = "Saving…";
  const res = await api("PUT", "/api/placement", body);
  inflight = false;
  if (res.ok) {
    state.version = res.data.version;
    state.flags = res.data.flags;
    state.mixed = res.data.mixed;
    if (pending) return flush();
    renderSide();
    board.render();
    statusEl.textContent = "All changes saved";
  } else if (res.status === 409) {
    pending = null;
    apply(res.data);
    toast("The board was changed elsewhere (another tab?). Showing the latest version.", 6000);
  } else if (res.status === 401) {
    location.href = url("/login");
  } else {
    statusEl.textContent = "Save failed";
    toast((res.data && res.data.detail) || "Save failed");
    const r = await api("GET", "/api/placement");
    if (r.ok) apply(r.data);
  }
}

undoBtn.addEventListener("click", () => {
  if (!history.length) return;
  const prev = history.pop();
  undoBtn.disabled = history.length === 0;
  state.tiers = prev.tiers;
  state.unplaced = prev.unplaced;
  board.setState(state.tiers, state.unplaced);
  refreshChrome();
  save();
});

continueBtn.addEventListener("click", (e) => {
  if (state.unplaced.length) {
    e.preventDefault();
    toast("Drag every project out of the Unplaced tray first.");
  }
});

const trayEl = document.getElementById("tray");
trayEl.addEventListener("mouseover", (e) => {
  const c = e.target.closest(".card");
  if (c && !board.dragging && marked !== c.dataset.pid) mark(c.dataset.pid);
});
trayEl.addEventListener("mouseleave", () => {
  if (!board.dragging && !sticky) clearMarks();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") clearMarks();
});

apply(DATA);
statusEl.textContent = "All changes saved";
