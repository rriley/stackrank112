import { TierBoard, api, el, toast } from "./tierboard.js";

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
    hint(it) ? el("div", { class: "hint" }, hint(it)) : null
  );
}

const board = new TierBoard({
  root: document.getElementById("board"),
  tray: document.getElementById("tray"),
  renderCard: card,
  isLocked: (pid) => items[pid].locked,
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
  const step = document.querySelector('.steps a[href="/merge/place"]');
  if (step) {
    step.classList.toggle("done", n === 0);
    step.querySelector(".st").textContent = n === 0 ? "✓ all placed" : "projects to place";
  }
  const fin = document.querySelector('.steps a[href="/merge/final"]');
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
    location.href = "/login";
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

apply(DATA);
statusEl.textContent = "All changes saved";
