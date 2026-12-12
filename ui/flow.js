/* FlowGraph: a small, dependency-free workflow graph for the control screen. Plain JS, SVG, no build step.
   Generic: it draws whatever { nodes, edges, groups } it is given and knows nothing about the factory.
   - node:  { id, label, sub, status, group?, slot?: [row, col], optional?, duration_s?, attempts?, note? }
   - edge:  { id, source, target, kind: flow|branch|back|side, label?, active?, status?, dashed? }
            source/target may be "group:<id>" to start or end at a group's panel.
   - group: { id, label, footer?, status, meta? }
   Text always goes in with textContent; nothing is parsed as markup. */
"use strict";

(function () {
  const SVG = "http://www.w3.org/2000/svg";
  const NODE_W = 230, COL = 268, ROW_GAP = 72, PAD = 26, HEAD = 50, FOOT_H = 34;
  const MIN_K = 0.3, MAX_K = 2.5;
  const STATUS_TEXT = { idle: "idle", pending: "pending", running: "running", completed: "completed", failed: "failed" };

  function s(tag, attrs, ...children) {
    const el = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "text") el.textContent = value;
      else if (key === "class") el.setAttribute("class", value);
      else el.setAttribute(key, String(value));
    }
    for (const child of children.flat()) if (child) el.append(child);
    return el;
  }

  function clip(text, n) {
    text = String(text || "");
    return text.length > n ? text.slice(0, n - 1) + "…" : text;
  }

  /* split a sub-label over at most two lines, at a comma or a space */
  function subLines(text) {
    text = String(text || "");
    if (text.length <= 32) return text ? [text] : [];
    let cut = text.lastIndexOf(", ", 32);
    if (cut > 8) return [text.slice(0, cut + 1), clip(text.slice(cut + 2), 34)];
    cut = text.lastIndexOf(" ", 32);
    if (cut < 8) cut = 32;
    return [text.slice(0, cut), clip(text.slice(cut).trim(), 34)];
  }

  function fmtSecs(sec) {
    if (typeof sec !== "number" || !isFinite(sec)) return "";
    sec = Math.max(0, Math.round(sec));
    if (sec < 60) return sec + "s";
    if (sec < 3600) return Math.floor(sec / 60) + "m " + String(sec % 60).padStart(2, "0") + "s";
    return Math.floor(sec / 3600) + "h " + String(Math.floor((sec % 3600) / 60)).padStart(2, "0") + "m";
  }

  function reducedMotion() {
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  class FlowGraph {
    constructor(container, opts) {
      this.opts = opts || {};
      this.container = container;
      this.graph = { nodes: [], edges: [], groups: [] };
      this.collapsed = new Set(this.opts.collapsed || []);
      this.t = { x: 20, y: 20, k: 1 };
      this.selected = null;
      this.layoutKey = null;
      this.els = { nodes: new Map(), edges: new Map(), groups: new Map() };
      this.pointers = new Map();
      this.fitted = false;
      this.userMoved = false;  // once the user zooms or pans, a resize no longer refits

      container.classList.add("flow-canvas");
      if (!container.hasAttribute("tabindex")) container.setAttribute("tabindex", "0");
      container.setAttribute("role", "application");
      container.setAttribute("aria-roledescription", "workflow graph");
      this.svg = s("svg", { class: "flow-svg", width: "100%", height: "100%" });
      const defs = s("defs");
      for (const kind of ["base", "active", "failed", "completed"]) {
        defs.append(s("marker", { id: this.markerId(kind), viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7,
          markerHeight: 7, orient: "auto-start-reverse", class: "flow-arrow " + kind },
        s("path", { d: "M0,0 L10,5 L0,10 z" })));
      }
      this.svg.append(defs);
      this.viewport = s("g", { class: "flow-viewport" });
      this.layers = { groups: s("g"), edges: s("g"), labels: s("g"), nodes: s("g") };
      this.viewport.append(this.layers.groups, this.layers.edges, this.layers.labels, this.layers.nodes);
      this.svg.append(this.viewport);
      container.append(this.svg);
      this.bindInput();
    }

    markerId(kind) {
      if (!this.uid) this.uid = "fg" + Math.random().toString(36).slice(2, 8);
      return this.uid + "-arrow-" + kind;
    }

    /* ---------- public API */
    update(graph) {
      this.graph = { nodes: graph.nodes || [], edges: graph.edges || [], groups: graph.groups || [] };
      const key = this.structureKey();
      if (key !== this.layoutKey) {
        this.layoutKey = key;
        this.layout();
        this.render();
        if (!this.fitted && this.container.clientWidth) { this.fit(); this.fitted = true; }
      } else {
        this.patch();
      }
      if (this.opts.follow && graph.current) this.centerOn(graph.current, true);
    }

    select(id) {
      this.selected = id;
      for (const [nid, el] of this.els.nodes) el.g.classList.toggle("selected", nid === id);
    }

    toggleGroup(id, force) {
      const collapse = force === undefined ? !this.collapsed.has(id) : force;
      if (collapse) this.collapsed.add(id); else this.collapsed.delete(id);
      this.layoutKey = null;
      this.update(this.graph);
      if (this.opts.onToggle) this.opts.onToggle(id, collapse);
    }

    setAllGroups(collapse) {
      for (const g of this.graph.groups) {
        if (collapse) this.collapsed.add(g.id); else this.collapsed.delete(g.id);
      }
      this.layoutKey = null;
      this.update(this.graph);
      this.fit();
    }

    setFollow(on) { this.opts.follow = !!on; }

    zoomBy(factor, cx, cy) {
      this.userMoved = true;
      const rect = this.container.getBoundingClientRect();
      if (cx === undefined) { cx = rect.width / 2; cy = rect.height / 2; }
      const k = Math.min(MAX_K, Math.max(MIN_K, this.t.k * factor));
      const f = k / this.t.k;
      this.t.x = cx - (cx - this.t.x) * f;
      this.t.y = cy - (cy - this.t.y) * f;
      this.t.k = k;
      this.apply();
    }

    panBy(dx, dy) { this.userMoved = true; this.t.x += dx; this.t.y += dy; this.apply(); }

    fit() {
      const b = this.bounds;
      const w = this.container.clientWidth, h = this.container.clientHeight;
      if (!b || !w || !h) return;
      const k = Math.min(MAX_K, Math.max(MIN_K, Math.min(w / (b.w + 40), h / (b.h + 40), 1.15)));
      this.t = { k, x: (w - b.w * k) / 2 - b.x * k, y: (h - b.h * k) / 2 - b.y * k };
      this.userMoved = false;
      this.apply();
    }

    reset() { this.t = { x: 20, y: 20, k: 1 }; this.apply(); }

    centerOn(id, onlyIfHidden) {
      const box = this.boxes.get(id);
      if (!box) return;
      const w = this.container.clientWidth, h = this.container.clientHeight;
      const sx = this.t.x + (box.x + box.w / 2) * this.t.k, sy = this.t.y + (box.y + box.h / 2) * this.t.k;
      if (onlyIfHidden && sx > 40 && sx < w - 40 && sy > 40 && sy < h - 40) return;
      this.t.x += w / 2 - sx;  // following the running stage is not a user move: a resize may still refit
      this.t.y += h / 2 - sy;
      this.apply();
    }

    destroy() {
      this.unbind();
      this.container.replaceChildren();
    }

    /* ---------- layout */
    visibleNodes() {
      const out = [];
      const summarised = new Set();
      for (const n of this.graph.nodes) {
        if (n.group && this.collapsed.has(n.group)) {
          if (!summarised.has(n.group)) {
            summarised.add(n.group);
            const g = this.graph.groups.find((x) => x.id === n.group) || { id: n.group, label: n.group };
            out.push({ id: "group:" + g.id, summaryOf: g.id, label: g.label, sub: this.groupSummary(g),
              status: g.status || "idle", group: null, slot: this.groupFirstSlot(g.id) });
          }
          continue;
        }
        out.push(n);
      }
      return out;
    }

    groupFirstSlot(gid) {
      const slots = this.graph.nodes.filter((n) => n.group === gid && n.slot).map((n) => n.slot);
      if (!slots.length) return null;
      return [Math.min(...slots.map((x) => x[0])), Math.min(...slots.map((x) => x[1]))];
    }

    groupSummary(g) {
      const members = this.graph.nodes.filter((n) => n.group === g.id);
      const done = members.filter((n) => n.status === "completed").length;
      const run = members.find((n) => n.status === "running");
      const parts = [done + " of " + members.length + " done"];
      if (run) parts.push("now: " + run.label);
      return parts.join(" · ");
    }

    structureKey() {
      return JSON.stringify([this.graph.nodes.map((n) => [n.id, n.group, n.slot, n.label, n.sub, n.optional, n.background]),
        this.graph.edges.map((e) => [e.id, e.kind, e.label]), this.graph.groups.map((g) => g.id),
        [...this.collapsed].sort()]);
    }

    nodeHeight(n) { return 46 + 16 * Math.max(1, subLines(n.sub).length); }

    layout() {
      const nodes = this.visibleNodes();
      // slot-less nodes (new agents): a row of their own after their group's last row, or after the first row
      const maxRowOf = (gid) => {
        const rows = nodes.filter((n) => n.slot && (gid ? n.group === gid : !n.group)).map((n) => n.slot[0]);
        return rows.length ? Math.max(...rows) : 0;
      };
      const extraCol = new Map();
      for (const n of nodes) {
        if (n.slot) { n._slot = n.slot; continue; }
        const row = maxRowOf(n.group) + 0.5;
        const col = extraCol.get(row) || 0;
        extraCol.set(row, col + 1);
        n._slot = [row, col];
      }
      const rows = [...new Set(nodes.map((n) => n._slot[0]))].sort((a, b) => a - b);
      const rowGroup = (r) => {
        const inRow = nodes.filter((n) => n._slot[0] === r);
        return inRow.length && inRow.every((n) => n.group && n.group === inRow[0].group) ? inRow[0].group : null;
      };
      const groupFooter = (gid) => !!(this.graph.groups.find((g) => g.id === gid) || {}).footer;

      // a row with more columns than the rest is squeezed to the same overall width, with narrower nodes
      const spanOf = (r) => Math.max(...nodes.filter((n) => n._slot[0] === r).map((n) => n._slot[1]));
      const fullSpan = Math.max(0, ...rows.map((r) => Math.ceil(spanOf(r))).filter((c, _, all) => c < Math.max(...all)));
      const fullWidth = fullSpan * COL + NODE_W;
      const rowFit = (r) => {
        const span = spanOf(r);
        if (!fullSpan || span <= fullSpan || !Number.isInteger(span)) return { pitch: COL, w: NODE_W };
        const pitch = (fullWidth + 28) / (span + 1);
        return { pitch, w: pitch - 28 };
      };

      this.boxes = new Map();
      this.groupBoxes = new Map();
      let y = 0, prevGroup = null;
      for (let i = 0; i < rows.length; i++) {
        const r = rows[i], gid = rowGroup(r);
        if (gid !== prevGroup) {
          if (prevGroup) y += PAD + (groupFooter(prevGroup) ? FOOT_H : 0) - 10;
          if (gid) y += HEAD;
        }
        const inRow = nodes.filter((n) => n._slot[0] === r);
        const h = Math.max(...inRow.map((n) => this.nodeHeight(n)));
        const fit = rowFit(r);
        for (const n of inRow) {
          const box = { x: n._slot[1] * fit.pitch, y, w: fit.w, h: this.nodeHeight(n), node: n };
          if (n.summaryOf) {  // a collapsed group spans the columns its members used
            const cols = this.graph.nodes.filter((m) => m.group === n.summaryOf && m.slot).map((m) => m.slot[1]);
            if (cols.length) {
              box.x = Math.min(...cols) * COL;
              box.w = (Math.max(...cols) - Math.min(...cols)) * COL + NODE_W;
            }
          }
          this.boxes.set(n.id, box);
        }
        y += h + ROW_GAP;
        prevGroup = gid;
      }
      for (const g of this.graph.groups) {
        if (this.collapsed.has(g.id)) continue;
        const members = [...this.boxes.values()].filter((b) => b.node.group === g.id);
        if (!members.length) continue;
        const x0 = Math.min(...members.map((b) => b.x)) - PAD, x1 = Math.max(...members.map((b) => b.x + b.w)) + PAD;
        const y0 = Math.min(...members.map((b) => b.y)) - HEAD, y1 = Math.max(...members.map((b) => b.y + b.h)) + PAD
          + (g.footer ? FOOT_H - 10 : 0);
        this.groupBoxes.set(g.id, { x: x0, y: y0, w: x1 - x0, h: y1 - y0, group: g });
      }
      const all = [...this.boxes.values(), ...this.groupBoxes.values()];
      if (!all.length) { this.bounds = null; this.visible = nodes; return; }
      const minX = Math.min(...all.map((b) => b.x)), minY = Math.min(...all.map((b) => b.y));
      const maxX = Math.max(...all.map((b) => b.x + b.w)), maxY = Math.max(...all.map((b) => b.y + b.h));
      this.bounds = { x: minX - 10, y: minY - 10, w: maxX - minX + 20, h: maxY - minY + 40 };
      this.visible = nodes;
    }

    endpoint(id) {
      if (this.boxes.has(id)) return this.boxes.get(id);
      if (id.startsWith("group:")) return this.groupBoxes.get(id.slice(6)) || this.boxes.get(id);
      const n = this.graph.nodes.find((x) => x.id === id);
      if (n && n.group && this.collapsed.has(n.group)) return this.boxes.get("group:" + n.group);
      return null;
    }

    visibleEdges() {
      const seen = new Set(), out = [];
      for (const e of this.graph.edges) {
        const a = this.endpoint(e.source), b = this.endpoint(e.target);
        if (!a || !b || a === b) continue;
        const key = a.node ? a.node.id : "g:" + e.source;
        const id = key + ">" + (b.node ? b.node.id : e.target);
        if (seen.has(id)) continue;
        seen.add(id);
        out.push({ e, a, b });
      }
      return out;
    }

    /* orthogonal routes like the diagram: same row straight across, down a row via a short elbow */
    route(e, a, b) {
      const acx = a.x + a.w / 2, bcx = b.x + b.w / 2;
      if (e.kind === "back") {
        const sx = a.x + a.w * 0.22, tx = b.x + b.w * 0.75, low = Math.max(a.y + a.h, b.y + b.h) + 26;
        return { pts: [[sx, a.y + a.h], [sx, low], [tx, low], [tx, b.y + b.h]], label: [(sx + tx) / 2, low + 16], anchor: "middle" };
      }
      if (e.kind === "side" || !a.node) {
        const x = Math.min(Math.max(bcx, a.x + 20), a.x + a.w - 20);
        return { pts: [[x, a.y + a.h], [x, b.y]], label: [x + 8, (a.y + a.h + b.y) / 2], anchor: "start" };
      }
      if (Math.abs(a.y - b.y) < 2) {
        const y = a.y + Math.min(a.h, b.h) / 2;
        return b.x > a.x ? { pts: [[a.x + a.w, y], [b.x, y]], label: [(a.x + a.w + b.x) / 2, y - 8], anchor: "middle" }
          : { pts: [[a.x, y], [b.x + b.w, y]], label: [(a.x + b.x + b.w) / 2, y - 8], anchor: "middle" };
      }
      if (b.y > a.y) {
        const sx = a.node && a.node.summaryOf ? Math.min(Math.max(bcx, a.x + 30), a.x + a.w - 30) : acx;
        const tx = b.node && b.node.summaryOf ? Math.min(Math.max(sx, b.x + 30), b.x + b.w - 30) : bcx;
        if (Math.abs(sx - tx) < 2) return { pts: [[sx, a.y + a.h], [tx, b.y]], label: [sx + 10, (a.y + a.h + b.y) / 2 + 4], anchor: "start" };
        const mid = a.y + a.h + Math.min(30, (b.y - a.y - a.h) / 2);
        return { pts: [[sx, a.y + a.h], [sx, mid], [tx, mid], [tx, b.y]], label: [tx + 10, (mid + b.y) / 2 + 4], anchor: "start" };
      }
      const mid = b.y + b.h + 20;
      return { pts: [[acx, a.y], [acx, mid], [bcx, mid], [bcx, b.y + b.h]], label: [bcx + 10, mid - 6], anchor: "start" };
    }

    /* ---------- rendering */
    render() {
      const { groups, edges, labels, nodes } = this.layers;
      groups.replaceChildren(); edges.replaceChildren(); labels.replaceChildren(); nodes.replaceChildren();
      this.els = { nodes: new Map(), edges: new Map(), groups: new Map() };

      for (const [gid, box] of this.groupBoxes) {
        const g = box.group;
        const toggle = s("g", { class: "flow-toggle", tabindex: 0, role: "button", "aria-expanded": "true",
          "aria-label": "Collapse " + g.label, transform: "translate(" + (box.x + box.w - 34) + "," + (box.y + 14) + ")" },
        s("rect", { width: 22, height: 22, rx: 6 }), s("path", { d: "M6,11 H16" }));
        // titles start right of the first column's centre line, where connectors drop into the group
        const title = s("text", { class: "flow-group-title", x: box.x + PAD + NODE_W / 2 + 14, y: box.y + 32 });
        const meta = s("text", { class: "flow-group-meta", x: box.x + box.w - 46, y: box.y + 30, "text-anchor": "end" });
        const panel = s("g", { class: "flow-group status-" + (g.status || "idle") },
          s("rect", { class: "flow-group-box", x: box.x, y: box.y, width: box.w, height: box.h, rx: 14 }),
          title, meta, toggle,
          g.footer ? s("text", { class: "flow-group-foot", x: box.x + box.w / 2, y: box.y + box.h - 14,
            "text-anchor": "middle", text: g.footer }) : null);
        const act = (ev) => { ev.stopPropagation(); this.toggleGroup(gid, true); };
        toggle.addEventListener("click", act);
        toggle.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); act(ev); } });
        toggle.addEventListener("pointerdown", (ev) => ev.stopPropagation());
        groups.append(panel);
        this.els.groups.set(gid, { panel, title, meta });
      }

      for (const { e, a, b } of this.visibleEdges()) {
        const r = this.route(e, a, b);
        const d = "M" + r.pts.map((p) => p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" L");
        const path = s("path", { class: "flow-edge", d });
        const g = s("g", { class: "flow-edge-g kind-" + e.kind }, path);
        edges.append(g);
        let label = null;
        if (e.label) {
          label = s("text", { class: "flow-edge-label", x: r.label[0], y: r.label[1], "text-anchor": r.anchor, text: e.label });
          labels.append(label);
        }
        this.els.edges.set(e.id, { g, path, d, label, dot: null });
      }

      for (const n of this.visible) {
        const box = this.boxes.get(n.id);
        const lines = subLines(n.sub);
        const rect = s("rect", { class: "flow-node-box", width: box.w, height: box.h, rx: 10 });
        const dot = s("circle", { class: "flow-dot", cx: 15, cy: 15, r: 5 });
        const corner = s("text", { class: "flow-corner", x: box.w - 10, y: 18, "text-anchor": "end" });
        const badge = s("text", { class: "flow-badge", x: 26, y: 19 });
        const title = s("text", { class: "flow-label", x: box.w / 2, y: 36, "text-anchor": "middle",
          text: clip(n.label, n.summaryOf ? 60 : Math.floor(box.w / 9)) });
        const sub = s("text", { class: "flow-sub", x: box.w / 2, y: 56, "text-anchor": "middle" },
          lines.map((line, i) => s("tspan", { x: box.w / 2, dy: i ? 16 : 0, text: line })));
        const g = s("g", { class: "flow-node", transform: "translate(" + box.x + "," + box.y + ")", tabindex: 0,
          role: "button", "data-id": n.id }, rect, dot, badge, corner, title, sub);
        const activate = () => {
          if (n.summaryOf) { this.toggleGroup(n.summaryOf, false); return; }
          this.select(n.id);
          if (this.opts.onSelect) this.opts.onSelect(n.id);
        };
        g.addEventListener("click", activate);
        g.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); activate(); } });
        nodes.append(g);
        this.els.nodes.set(n.id, { g, rect, corner, badge, sub, node: n });
      }
      this.patch();
      this.apply();
    }

    /* status-only changes: classes, corner text, badges and edge animation; no element is replaced, so focus stays */
    patch() {
      const byId = new Map(this.graph.nodes.map((n) => [n.id, n]));
      const motion = !reducedMotion();
      for (const [id, el] of this.els.nodes) {
        let n = byId.get(id) || el.node;
        if (el.node.summaryOf) {
          const g = this.graph.groups.find((x) => x.id === el.node.summaryOf) || {};
          n = Object.assign({}, el.node, { status: g.status || "idle", sub: this.groupSummary(g) });
          const t = el.sub.firstChild;
          if (t) t.textContent = clip(n.sub, 70);
        }
        const st = STATUS_TEXT[n.status] ? n.status : "idle";
        el.g.setAttribute("class", "flow-node status-" + st + (n.optional ? " optional" : "") + (n.background ? " background" : "") +
          (n.summaryOf ? " summary" : "") + (id === this.selected ? " selected" : ""));
        el.g.setAttribute("aria-label", n.label + (n.background ? ", background" : "") + ", " + STATUS_TEXT[st] + (n.note ? ", " + n.note : "") +
          (n.summaryOf ? ", collapsed group, press Enter to expand" : ""));
        el.corner.textContent = n.note ? n.note : fmtSecs(n.duration_s);
        el.badge.textContent = n.attempts && n.attempts > 1 ? "×" + n.attempts : "";
      }
      for (const [gid, el] of this.els.groups) {
        const g = this.graph.groups.find((x) => x.id === gid) || {};
        el.panel.setAttribute("class", "flow-group status-" + (g.status || "idle"));
        el.title.textContent = g.label || gid;
        el.meta.textContent = g.metaText || "";
      }
      const edgesById = new Map(this.graph.edges.map((e) => [e.id, e]));
      for (const [id, el] of this.els.edges) {
        const e = edgesById.get(id);
        if (!e) continue;
        const tone = e.active ? (e.status === "failed" ? "failed" : "active") : (e.status === "failed" ? "failed"
          : e.status === "completed" ? "completed" : "base");
        el.g.setAttribute("class", "flow-edge-g kind-" + e.kind + " tone-" + tone + (e.active ? " active" : "") +
          (e.dashed ? " dashed" : ""));
        el.path.setAttribute("marker-end", "url(#" + this.markerId(tone) + ")");
        if (el.label) el.label.setAttribute("class", "flow-edge-label tone-" + tone);
        const wantDot = e.active && motion;
        if (wantDot && !el.dot) {
          el.dot = s("circle", { class: "flow-pulse", r: 4 },
            s("animateMotion", { dur: "1.6s", repeatCount: "indefinite", path: el.d }));
          el.g.append(el.dot);
        } else if (!wantDot && el.dot) {
          el.dot.remove();
          el.dot = null;
        }
      }
    }

    apply() {
      this.viewport.setAttribute("transform", "translate(" + this.t.x.toFixed(1) + "," + this.t.y.toFixed(1) +
        ") scale(" + this.t.k.toFixed(3) + ")");
      if (this.opts.onZoom) this.opts.onZoom(this.t.k);
    }

    /* ---------- input: drag to pan, ctrl/pinch-wheel to zoom, two-finger pinch, keyboard */
    bindInput() {
      const c = this.container;
      const local = (ev) => { const r = c.getBoundingClientRect(); return [ev.clientX - r.left, ev.clientY - r.top]; };
      const onWheel = (ev) => {
        if (!(ev.ctrlKey || ev.metaKey || this.opts.wheelZoom)) return;  // a plain wheel scrolls the page
        ev.preventDefault();
        const [x, y] = local(ev);
        this.zoomBy(Math.exp(-ev.deltaY * (ev.ctrlKey ? 0.01 : 0.002)), x, y);
      };
      const onDown = (ev) => {
        if (ev.target.closest && ev.target.closest(".flow-node, .flow-toggle")) return;
        this.pointers.set(ev.pointerId, local(ev));
        c.setPointerCapture(ev.pointerId);
        c.classList.add("panning");
      };
      const onMove = (ev) => {
        if (!this.pointers.has(ev.pointerId)) return;
        const prev = this.pointers.get(ev.pointerId), cur = local(ev);
        if (this.pointers.size === 2) {
          const other = [...this.pointers.entries()].find(([id]) => id !== ev.pointerId)[1];
          const d0 = Math.hypot(prev[0] - other[0], prev[1] - other[1]), d1 = Math.hypot(cur[0] - other[0], cur[1] - other[1]);
          if (d0 > 0) this.zoomBy(d1 / d0, (cur[0] + other[0]) / 2, (cur[1] + other[1]) / 2);
        } else {
          this.panBy(cur[0] - prev[0], cur[1] - prev[1]);
        }
        this.pointers.set(ev.pointerId, cur);
      };
      const onUp = (ev) => {
        this.pointers.delete(ev.pointerId);
        if (!this.pointers.size) c.classList.remove("panning");
      };
      const onKey = (ev) => {
        const step = 48;
        const keys = { "+": () => this.zoomBy(1.2), "=": () => this.zoomBy(1.2), "-": () => this.zoomBy(1 / 1.2),
          "0": () => this.fit(), ArrowLeft: () => this.panBy(step, 0), ArrowRight: () => this.panBy(-step, 0),
          ArrowUp: () => this.panBy(0, step), ArrowDown: () => this.panBy(0, -step) };
        if (ev.ctrlKey || ev.metaKey || ev.altKey || !keys[ev.key]) return;
        ev.preventDefault();
        keys[ev.key]();
      };
      c.addEventListener("wheel", onWheel, { passive: false });
      c.addEventListener("pointerdown", onDown);
      c.addEventListener("pointermove", onMove);
      c.addEventListener("pointerup", onUp);
      c.addEventListener("pointercancel", onUp);
      c.addEventListener("keydown", onKey);
      // refit when the canvas changes size (window resize, fullscreen, the panel being shown), unless the user moved it
      let lastSize = "";
      const ro = window.ResizeObserver ? new ResizeObserver(() => {
        const size = c.clientWidth + "x" + c.clientHeight;
        if (size === lastSize || !c.clientWidth) return;
        lastSize = size;
        if (!this.userMoved || !this.fitted) { this.fit(); this.fitted = true; }
      }) : null;
      if (ro) ro.observe(c);
      this.unbind = () => {
        if (ro) ro.disconnect();
        c.removeEventListener("wheel", onWheel);
        c.removeEventListener("pointerdown", onDown);
        c.removeEventListener("pointermove", onMove);
        c.removeEventListener("pointerup", onUp);
        c.removeEventListener("pointercancel", onUp);
        c.removeEventListener("keydown", onKey);
      };
    }
  }

  window.FlowGraph = FlowGraph;
})();
