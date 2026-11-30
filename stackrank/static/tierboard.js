// Drag-and-drop tier board (ranked rows of possibly-tied cards) built on SortableJS.
// Dropping a card onto an existing row ties it with that row; dropping it into the
// thin gap between rows creates a new rank. Rows can be reordered by their handle.

/* global Sortable */

export function competitionRanks(tiers) {
  const ranks = [];
  let seen = 0;
  for (const t of tiers) {
    ranks.push(seen + 1);
    seen += t.length;
  }
  return ranks;
}

export class TierBoard {
  constructor({
    root,
    tray = null,
    renderCard,
    onChange,
    readOnly = false,
    isLocked = () => false,
    onDragStart = () => {},
    onDragEnd = () => {},
    breaks = false, // enable divider rows ({id, label, after}) between ranks
  }) {
    this.breaksEnabled = breaks;
    this.breaks = [];
    this.onDragStart = onDragStart;
    this.onDragEnd = onDragEnd;
    // isLocked(pid): locked cards can't be dragged, and rows holding them can't be
    // moved, but other cards can still be dropped onto those rows (tying with them).
    this.isLocked = isLocked;
    this.root = root;
    this.tray = tray;
    this.renderCard = renderCard;
    this.onChange = onChange;
    this.readOnly = readOnly;
    this.tiers = [];
    this.unranked = [];
    this.sortables = [];
    this.dragging = false;
  }

  setState(tiers, unranked = [], breaks = []) {
    this.tiers = tiers.map((t) => [...t]);
    this.unranked = [...unranked];
    this.breaks = breaks.map((b) => ({ ...b, after: Math.max(0, Math.min(b.after, this.tiers.length)) }));
    this.render();
  }

  // Divider rows -----------------------------------------------------------

  addBreak(after, label = "") {
    const id = "b" + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
    // Insert after any existing dividers at the same position.
    let idx = this.breaks.length;
    for (let i = this.breaks.length - 1; i >= 0; i--) if (this.breaks[i].after > after) idx = i;
    this.breaks.splice(idx, 0, { id, label, after });
    this.render();
    this._emit();
    const input = this.root.querySelector(`.break-row[data-bid="${id}"] .break-label`);
    if (input) {
      input.scrollIntoView({ block: "center", behavior: "smooth" });
      input.focus();
    }
  }

  _emit() {
    this.onChange(this.tiers, this.unranked, this.breaks.map((b) => ({ ...b })));
  }

  _breakRow(b) {
    const row = document.createElement("div");
    row.className = "break-row";
    row.dataset.bid = b.id;
    const input = document.createElement("input");
    input.type = "text";
    input.className = "break-label";
    input.value = b.label;
    input.maxLength = 500;
    input.placeholder = "Comment for this line (e.g. A / B cutoff)";
    input.readOnly = this.readOnly;
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") input.blur();
    });
    input.addEventListener("change", () => {
      b.label = input.value;
      this._emit();
    });
    row.innerHTML = this.readOnly ? "" : '<span class="break-handle" title="Drag to move this line">⋮⋮</span>';
    row.appendChild(document.createElement("span")).className = "break-line";
    row.appendChild(input);
    row.appendChild(document.createElement("span")).className = "break-line";
    if (!this.readOnly) {
      const del = document.createElement("button");
      del.type = "button";
      del.className = "break-del";
      del.title = "Remove this line";
      del.textContent = "×";
      del.addEventListener("click", () => {
        this.breaks = this.breaks.filter((x) => x.id !== b.id);
        this.render();
        this._emit();
      });
      row.appendChild(del);
    }
    return row;
  }

  setReadOnly(ro) {
    this.readOnly = ro;
    this.render();
  }

  _list(pids, cls) {
    const el = document.createElement("div");
    el.className = "tier-items" + (cls ? " " + cls : "");
    for (const pid of pids) el.appendChild(this.renderCard(pid));
    return el;
  }

  _gap(pos = null) {
    const g = document.createElement("div");
    g.className = "gap";
    g.appendChild(this._list([]));
    // Tiny "+" to add a divider line here, unless one already sits at this position.
    if (this.breaksEnabled && !this.readOnly && pos !== null && !this.breaks.some((b) => b.after === pos)) {
      const add = document.createElement("button");
      add.type = "button";
      add.className = "gap-add";
      add.title = "Add a line with a comment here";
      add.setAttribute("aria-label", "Add a line here");
      add.textContent = "+";
      add.addEventListener("click", () => this.addBreak(pos));
      g.appendChild(add);
    }
    return g;
  }

  render() {
    for (const s of this.sortables) s.destroy();
    this.sortables = [];
    this.root.innerHTML = "";
    this.root.classList.toggle("readonly", this.readOnly);
    const ranks = competitionRanks(this.tiers);
    if (!this.readOnly) this.root.appendChild(this._gap(0));
    const breaksAt = (k) => (this.breaksEnabled ? this.breaks.filter((b) => b.after === k) : []);
    const emitBreaks = (k) => {
      for (const b of breaksAt(k)) {
        this.root.appendChild(this._breakRow(b));
        if (!this.readOnly) this.root.appendChild(this._gap(k));
      }
    };
    this.tiers.forEach((tier, i) => {
      emitBreaks(i);
      const row = document.createElement("div");
      row.className = "tier" + (tier.some((p) => this.isLocked(p)) ? " locked-row" : "");
      const head = document.createElement("div");
      head.className = "tier-head";
      const lockedRow = tier.some((p) => this.isLocked(p));
      head.title = this.readOnly || lockedRow ? "" : "Drag to move this whole rank";
      head.innerHTML = `<span>${ranks[i]}</span>${this.readOnly || lockedRow ? "" : '<span class="grip">⋮⋮</span>'}`;
      row.appendChild(head);
      row.appendChild(this._list(tier));
      this.root.appendChild(row);
      if (!this.readOnly) this.root.appendChild(this._gap(i + 1));
    });
    emitBreaks(this.tiers.length);
    if (this.tiers.length === 0 && this.readOnly) {
      this.root.innerHTML = '<p class="muted">Nothing ranked.</p>';
    }
    if (this.tray) {
      this.tray.innerHTML = "";
      this.tray.appendChild(this._list(this.unranked));
    }
    if (this.readOnly || typeof Sortable === "undefined") return;

    const lists = [...this.root.querySelectorAll(".tier-items")];
    if (this.tray) lists.push(this.tray.querySelector(".tier-items"));
    for (const el of lists) {
      this.sortables.push(
        Sortable.create(el, {
          group: "cards",
          draggable: ".card:not(.drag-origin)",
          animation: 120,
          forceFallback: true,
          fallbackTolerance: 3,
          emptyInsertThreshold: 12,
          filter: "button, a, .locked",
          preventOnFilter: false,
          onStart: (evt) => this._start(evt.item, "card"),
          onChange: () => this._moved(),
          onEnd: () => this._end(),
        })
      );
    }
    this.sortables.push(
      Sortable.create(this.root, {
        handle: ".tier-head, .break-handle",
        draggable: ".tier:not(.locked-row):not(.drag-origin), .break-row:not(.drag-origin)",
        filter: "button, input",
        preventOnFilter: false,
        animation: 120,
        forceFallback: true,
        fallbackTolerance: 3,
        onStart: (evt) => this._start(evt.item, "row"),
        onChange: () => this._moved(),
        onEnd: () => this._end(),
      })
    );
  }

  _start(item, kind) {
    this.dragging = true;
    // Leave a greyed-out copy where the dragged item started, so its old place stays
    // visible while Sortable's ghost moves around to preview the new one.
    if (item) {
      const origin = item.cloneNode(true);
      origin.classList.remove("sortable-ghost", "sortable-chosen", "sortable-drag");
      origin.classList.add("drag-origin");
      origin.setAttribute("aria-hidden", "true");
      origin.classList.add("unmoved");
      item.before(origin);
      this.origin = origin;
    }
    if (kind === "card" && item) this.onDragStart(item.dataset.pid);
    // Only card drags open up the gaps as "new rank" drop targets; when a whole
    // row (a rank or a divider line) is moved, the gaps have no role.
    this.root.classList.add(kind === "card" ? "dragging" : "dragging-row");
  }

  // Read the board's ranking back from the DOM, ignoring the start-position copy and
  // Sortable's floating drag clone (which it appends inside the source list).
  _read() {
    const skip = ".drag-origin, .sortable-fallback";
    const read = (el) =>
      [...el.querySelectorAll(".card")].filter((c) => !c.closest(skip)).map((c) => c.dataset.pid);
    const tiers = [];
    const byId = new Map(this.breaks.map((b) => [b.id, b]));
    const breaks = [];
    for (const row of this.root.children) {
      if (row.matches(skip)) continue;
      if (row.classList.contains("break-row")) {
        const b = byId.get(row.dataset.bid);
        if (b) breaks.push({ ...b, after: tiers.length });
        continue;
      }
      const pids = read(row);
      if (pids.length) tiers.push(pids);
    }
    const unranked = this.tray ? read(this.tray) : [];
    const changed =
      JSON.stringify(tiers) !== JSON.stringify(this.tiers) ||
      JSON.stringify(unranked) !== JSON.stringify(this.unranked) ||
      JSON.stringify(breaks) !== JSON.stringify(this.breaks);
    return { tiers, unranked, breaks, changed };
  }

  // The ghost moved: hide the start-position copy whenever dropping here would leave the
  // ranking as it was, so only one copy shows. Order within a row (a tie) and within the
  // tray doesn't count: a card dropped anywhere back in its own row is "unmoved".
  _moved() {
    if (!this.origin) return;
    const now = this._read();
    const key = (tiers, unranked, breaks) =>
      JSON.stringify([tiers.map((t) => [...t].sort()), [...unranked].sort(), breaks]);
    const same = key(now.tiers, now.unranked, now.breaks) === key(this.tiers, this.unranked, this.breaks);
    this.origin.classList.toggle("unmoved", same);
  }

  _end() {
    if (this.origin) this.origin.remove();
    this.origin = null;
    this.root.classList.remove("dragging", "dragging-row");
    const { tiers, unranked, breaks, changed } = this._read();
    // Re-render after Sortable finishes its own DOM cleanup.
    setTimeout(() => {
      this.dragging = false;
      this.tiers = tiers;
      this.unranked = unranked;
      this.breaks = breaks;
      this.render();
      this.onDragEnd();
      if (changed) this.onChange(tiers, unranked, breaks.map((b) => ({ ...b })));
    }, 0);
  }
}

export function toast(msg, ms = 3500) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toast._h);
  toast._h = setTimeout(() => t.classList.remove("show"), ms);
}

// URL prefix when the app is served from a subdirectory (set on <body> by base.html).
const BASE = document.body.dataset.base || "";

/** Turn an app path such as "/login" into a URL that includes the root path. */
export function url(path) {
  return BASE + path;
}

export async function api(method, path, body) {
  const res = await fetch(url(path), {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
    credentials: "same-origin",
  });
  let data = null;
  try {
    data = await res.json();
  } catch {
    /* non-JSON */
  }
  return { ok: res.ok, status: res.status, data };
}

export function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(e.dataset, v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c == null || c === false) continue;
    e.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
  }
  return e;
}
