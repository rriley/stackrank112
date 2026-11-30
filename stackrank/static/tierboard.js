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
  }) {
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

  setState(tiers, unranked = []) {
    this.tiers = tiers.map((t) => [...t]);
    this.unranked = [...unranked];
    this.render();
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

  _gap() {
    const g = document.createElement("div");
    g.className = "gap";
    g.appendChild(this._list([]));
    return g;
  }

  render() {
    for (const s of this.sortables) s.destroy();
    this.sortables = [];
    this.root.innerHTML = "";
    this.root.classList.toggle("readonly", this.readOnly);
    const ranks = competitionRanks(this.tiers);
    if (!this.readOnly) this.root.appendChild(this._gap());
    this.tiers.forEach((tier, i) => {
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
      if (!this.readOnly) this.root.appendChild(this._gap());
    });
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
          animation: 120,
          forceFallback: true,
          fallbackTolerance: 3,
          emptyInsertThreshold: 12,
          filter: "button, a, .locked",
          preventOnFilter: false,
          onStart: (evt) => this._start(evt.item && evt.item.dataset.pid),
          onEnd: () => this._end(),
        })
      );
    }
    this.sortables.push(
      Sortable.create(this.root, {
        handle: ".tier-head",
        draggable: ".tier:not(.locked-row)",
        animation: 120,
        forceFallback: true,
        fallbackTolerance: 3,
        onStart: () => this._start(),
        onEnd: () => this._end(),
      })
    );
  }

  _start(pid) {
    this.dragging = true;
    if (pid) this.onDragStart(pid);
    this.root.classList.add("dragging");
  }

  _end() {
    this.root.classList.remove("dragging");
    const read = (el) => [...el.querySelectorAll(".card")].map((c) => c.dataset.pid);
    const tiers = [];
    for (const row of this.root.children) {
      const pids = read(row);
      if (pids.length) tiers.push(pids);
    }
    const unranked = this.tray ? read(this.tray) : [];
    const changed =
      JSON.stringify(tiers) !== JSON.stringify(this.tiers) ||
      JSON.stringify(unranked) !== JSON.stringify(this.unranked);
    // Re-render after Sortable finishes its own DOM cleanup.
    setTimeout(() => {
      this.dragging = false;
      this.tiers = tiers;
      this.unranked = unranked;
      this.render();
      this.onDragEnd();
      if (changed) this.onChange(tiers, unranked);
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

export async function api(method, url, body) {
  const res = await fetch(url, {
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
