// RGA sequence CRDT: the browser twin of tandem/crdt.py.
// Both implementations must make identical ordering decisions; this is
// enforced by tests/test_parity.py, which replays the same ops through both.
//
// Ids are [counter, site]. Text units are UTF-16 code units (JS strings).

const key = (id) => `${id[0]}@${id[1]}`;

/** Total order on ids: Lamport counter first, then site (string order). */
export function compareIds(a, b) {
  if (a[0] !== b[0]) return a[0] - b[0];
  return a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0;
}

export class RGA {
  constructor(site) {
    this.site = site;
    this.clock = 0;
    this.nodes = [];          // document order, tombstones included
    this.byId = new Map();    // key -> node
    this.pending = [];        // ops waiting for a dependency
    this._hint = null;        // {node, index, visible}: speeds up runs of typing
  }

  static fromSnapshot(site, snap) {
    const doc = new RGA(site);
    for (const [counter, s, ch, deleted] of snap) {
      const node = { id: [counter, s], ch, deleted: !!deleted };
      doc.nodes.push(node);
      doc.byId.set(key(node.id), node);
      if (counter > doc.clock) doc.clock = counter;
    }
    return doc;
  }

  // ---------------------------------------------------------------- queries
  text() {
    let out = "";
    for (const n of this.nodes) if (!n.deleted) out += n.ch;
    return out;
  }

  get length() {
    let n = 0;
    for (const node of this.nodes) if (!node.deleted) n++;
    return n;
  }

  visibleNodes() {
    return this.nodes.filter((n) => !n.deleted);
  }

  /** Id of the visible char at pos-1, or null at the start. */
  idBefore(pos) {
    if (pos <= 0) return null;
    let seen = 0;
    for (const n of this.nodes) {
      if (!n.deleted && ++seen === pos) return n.id;
    }
    throw new RangeError(`position ${pos} out of range`);
  }

  /** Visible index right after the node `id` (collapses if it was deleted). */
  positionAfter(id) {
    if (!id) return 0;
    const target = this.byId.get(key(id));
    if (!target) return 0;
    let pos = 0;
    for (const n of this.nodes) {
      if (!n.deleted) pos++;
      if (n === target) return pos;
    }
    return pos;
  }

  // ------------------------------------------------------------ local edits
  localInsert(pos, text) {
    const ref = this.idBefore(pos);
    // array index of the slot right after ref
    let i = 0;
    if (ref) i = this.nodes.indexOf(this.byId.get(key(ref))) + 1;
    // Our new counter exceeds every counter we have seen, so the RGA skip
    // rule never moves us: the whole run can be spliced in at once.
    const ops = [];
    const fresh = [];
    let after = ref;
    for (const ch of text.split("")) {
      const id = [++this.clock, this.site];
      const node = { id, ch, deleted: false };
      fresh.push(node);
      this.byId.set(key(id), node);
      ops.push({ type: "ins", id, after, ch });
      after = id;
    }
    this.nodes.splice(i, 0, ...fresh);
    this._hint = null;
    return ops;
  }

  localDelete(pos, length = 1) {
    const ops = [];
    let seen = 0;
    for (const n of this.nodes) {
      if (n.deleted) continue;
      if (seen >= pos && seen < pos + length) {
        n.deleted = true;
        ops.push({ type: "del", id: n.id });
        // `seen` stays the same: the next visible char slides into `pos`
        if (ops.length === length) break;
        continue;
      }
      seen++;
    }
    if (ops.length !== length) throw new RangeError(`cannot delete ${length} at ${pos}`);
    this._hint = null;
    return ops;
  }

  // ----------------------------------------------------------- remote edits
  /**
   * Apply a remote op. Returns the list of visible effects for the editor:
   * {type: "ins", index, ch} | {type: "del", index}, in application order
   * (an op can unblock buffered ones, or do nothing at all).
   */
  apply(op) {
    const effects = [];
    const status = this._integrate(op, effects);
    if (status === "missing") {
      this.pending.push(op);
      return effects;
    }
    if (status === "applied") this._drain(effects);
    return effects;
  }

  _drain(effects) {
    let progress = true;
    while (progress && this.pending.length) {
      progress = false;
      const waiting = [];
      for (const op of this.pending) {
        const status = this._integrate(op, effects);
        if (status === "applied") progress = true;
        else if (status === "missing") waiting.push(op);
      }
      this.pending = waiting;
    }
  }

  _integrate(op, effects) {
    if (op.type === "ins") return this._integrateInsert(op, effects);
    if (op.type === "del") {
      const node = this.byId.get(key(op.id));
      if (!node) return "missing";
      if (node.deleted) return "duplicate";
      const index = this._visibleIndexOf(node);
      node.deleted = true;
      this._hint = null;
      effects.push({ type: "del", index });
      return "applied";
    }
    throw new Error(`unknown op type ${op.type}`);
  }

  _integrateInsert(op, effects) {
    const k = key(op.id);
    if (this.byId.has(k)) return "duplicate";
    let i = 0;
    let visible = 0; // visible chars before slot i
    if (op.after) {
      const ref = this.byId.get(key(op.after));
      if (!ref) return "missing";
      const h = this._hint;
      if (h && h.node === ref && this.nodes[h.index] === ref) {
        i = h.index + 1;
        visible = h.visible + (ref.deleted ? 0 : 1);
      } else {
        i = this.nodes.indexOf(ref) + 1;
        visible = this._visibleIndexOf(ref) + (ref.deleted ? 0 : 1);
      }
    }
    // RGA rule: skip successors with a greater id
    while (i < this.nodes.length && compareIds(this.nodes[i].id, op.id) > 0) {
      if (!this.nodes[i].deleted) visible++;
      i++;
    }
    const node = { id: [op.id[0], op.id[1]], ch: op.ch, deleted: false };
    this.nodes.splice(i, 0, node);
    this.byId.set(k, node);
    if (node.id[0] > this.clock) this.clock = node.id[0];
    this._hint = { node, index: i, visible };
    effects.push({ type: "ins", index: visible, ch: node.ch });
    return "applied";
  }

  _visibleIndexOf(target) {
    let v = 0;
    for (const n of this.nodes) {
      if (n === target) return v;
      if (!n.deleted) v++;
    }
    return v;
  }

  snapshot() {
    return this.nodes.map((n) => [n.id[0], n.id[1], n.ch, n.deleted ? 1 : 0]);
  }
}

/** Merge per-op effects into as few editor edits as possible. */
export function coalesce(effects) {
  const out = [];
  for (const e of effects) {
    const last = out[out.length - 1];
    if (e.type === "ins" && last?.type === "ins" && e.index === last.index + last.text.length) {
      last.text += e.ch;
    } else if (e.type === "del" && last?.type === "del" && e.index === last.index) {
      last.length++;
    } else if (e.type === "ins") {
      out.push({ type: "ins", index: e.index, text: e.ch });
    } else {
      out.push({ type: "del", index: e.index, length: 1 });
    }
  }
  return out;
}
