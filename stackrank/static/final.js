import { TierBoard, api, el, toast, url } from "./tierboard.js";

const DATA = JSON.parse(document.getElementById("data").textContent);
const items = DATA.items;
const statusEl = document.getElementById("save-status");
const violEl = document.getElementById("violations");
const undoBtn = document.getElementById("undo-btn");

let version = 0;
let tiers = [];
let breaks = [];
let violating = new Set();
const history = [];
let inflight = false;
let pending = null;

function card(pid) {
  const it = items[pid];
  const notes = [it.note_a && `Team A: ${it.note_a}`, it.note_b && `Team B: ${it.note_b}`].filter(Boolean).join("\n\n");
  return el(
    "div",
    {
      class: `card src-${it.assigned}` + (violating.has(pid) ? " violating" : ""),
      dataset: { pid },
      title: notes || "",
    },
    el("div", { class: "t" }, it.title),
    el("div", { class: "m" }, it.mentor ? `${it.id} · ${it.mentor}` : it.id),
    el(
      "div",
      { class: "meta" },
      it.rank_a ? el("span", { class: "pill a" }, `A #${it.rank_a}`) : null,
      it.rank_b ? el("span", { class: "pill b" }, `B #${it.rank_b}`) : null,
      notes ? el("span", { class: "small muted", title: notes }, "📝") : null
    )
  );
}

const board = new TierBoard({
  root: document.getElementById("board"),
  renderCard: card,
  breaks: true,
  readOnly: !!DATA.released,
  onChange: (nextTiers, _unranked, nextBreaks) => {
    history.push({ tiers, breaks });
    if (undoBtn) undoBtn.disabled = false;
    tiers = nextTiers;
    breaks = nextBreaks;
    save();
  },
});

function renderViolations(vs) {
  violating = new Set(vs.filter((v) => v.severity === "hard").flatMap((v) => [v.x, v.y]));
  violEl.innerHTML = "";
  if (!vs.length) {
    violEl.appendChild(el("p", { class: "small", style: "color:var(--ok)" }, "✓ No team orders are broken."));
    return;
  }
  const label = { both: "both teams", A: "Team A", B: "Team B" };
  const ul = el("ul", { class: "viol-list small" });
  for (const v of vs) {
    const now = v.actual === "=" ? "tied" : "below";
    ul.appendChild(
      el(
        "li",
        {
          onclick: () => highlight([v.x, v.y]),
          title: "Click to highlight",
        },
        el("span", { class: `pill ${v.severity}` }, v.severity === "hard" ? "both agree" : label[v.source]),
        " ",
        el("b", {}, items[v.x].title),
        " should be above ",
        el("b", {}, items[v.y].title),
        ` (now ${now})`
      )
    );
  }
  const hard = vs.filter((v) => v.severity === "hard").length;
  violEl.appendChild(
    el(
      "p",
      { class: "small" },
      `${hard} order${hard === 1 ? "" : "s"} both teams agreed on, ${vs.length - hard} other${vs.length - hard === 1 ? "" : "s"}.`
    )
  );
  violEl.appendChild(ul);
}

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

function save() {
  pending = { tiers, breaks };
  if (!inflight) flush();
}

async function flush() {
  if (!pending) return;
  const body = { ...pending, version };
  pending = null;
  inflight = true;
  statusEl.textContent = "Saving…";
  const res = await api("PUT", "/api/final", body);
  inflight = false;
  if (res.ok) {
    version = res.data.version;
    renderViolations(res.data.violations);
    // Update outlines in place: a full re-render would replace a line's comment
    // box while it's being typed into.
    document.querySelectorAll("#board .card").forEach((c) => c.classList.toggle("violating", violating.has(c.dataset.pid)));
    if (pending) return flush();
    statusEl.textContent = "All changes saved";
  } else if (res.status === 409 && !res.data?.tiers) {
    location.reload(); // finalized in another tab: show the locked page
  } else if (res.status === 409) {
    pending = null;
    load(res.data);
    toast("The final list was changed elsewhere (another tab?). Showing the latest version.", 6000);
  } else if (res.status === 401) {
    location.href = url("/login");
  } else {
    statusEl.textContent = "Save failed";
    toast((res.data && res.data.detail) || "Save failed");
  }
}

function load(d) {
  version = d.version;
  tiers = d.tiers;
  breaks = d.breaks || [];
  renderViolations(d.violations);
  board.setState(tiers, [], breaks);
  statusEl.textContent = "All changes saved";
}

undoBtn?.addEventListener("click", () => {
  if (!history.length) return;
  ({ tiers, breaks } = history.pop());
  if (undoBtn) undoBtn.disabled = history.length === 0;
  board.setState(tiers, [], breaks);
  save();
});

const first = await api("GET", "/api/final");
if (first.ok) load(first.data);
