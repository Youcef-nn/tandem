// Helper for test_parity.py: drives the browser CRDT from Node.
//   apply:    {mode: "apply", cases: [[op, ...], ...]}  -> [{text, snapshot}, ...]
//   generate: {mode: "generate", seed, steps}          -> {log: [op, ...], text}
import { RGA, coalesce } from "../tandem/static/js/crdt.js";

const input = JSON.parse(await new Promise((resolve) => {
  let data = "";
  process.stdin.on("data", (c) => (data += c));
  process.stdin.on("end", () => resolve(data));
}));

function mulberry32(seed) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

if (input.mode === "apply") {
  const out = input.cases.map((ops) => {
    const doc = new RGA("nodejs");
    // mirror the editor: keep a plain string in sync using only the effects
    let mirror = "";
    for (const op of ops) {
      for (const e of coalesce(doc.apply(op))) {
        mirror = e.type === "ins"
          ? mirror.slice(0, e.index) + e.text + mirror.slice(e.index)
          : mirror.slice(0, e.index) + mirror.slice(e.index + e.length);
      }
    }
    if (mirror !== doc.text()) throw new Error("effects diverged from document");
    return { text: doc.text(), snapshot: doc.snapshot() };
  });
  console.log(JSON.stringify(out));
} else if (input.mode === "generate") {
  const rand = mulberry32(input.seed);
  const pick = (n) => Math.floor(rand() * n);
  const replicas = ["jsalice", "jsbob01", "jscarol"].map((s) => new RGA(s));
  const log = [];
  for (let i = 0; i < input.steps; i++) {
    const doc = replicas[pick(replicas.length)];
    const r = rand();
    if (r < 0.55 || doc.length === 0) {
      const text = "xyz\n é"[pick(6)].repeat(1 + pick(3));
      log.push(...doc.localInsert(pick(doc.length + 1), text));
    } else if (r < 0.8) {
      const pos = pick(doc.length);
      log.push(...doc.localDelete(pos, 1 + pick(Math.min(3, doc.length - pos))));
    } else {
      for (const op of log) if (rand() < 0.5) doc.apply(op);
    }
  }
  for (const doc of replicas) for (const op of log) doc.apply(op);
  const texts = new Set(replicas.map((d) => d.text()));
  if (texts.size !== 1) throw new Error("JS replicas diverged");
  console.log(JSON.stringify({ log, text: replicas[0].text() }));
}
