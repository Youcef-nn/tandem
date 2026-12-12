// Landing page: room creation + an in-browser two-replica CRDT demo.
import { RGA } from "./crdt.js";
import { slugWords } from "./util.js";

document.getElementById("new-room").addEventListener("click", () => {
  location.href = `/r/${slugWords()}`;
});
document.getElementById("join").addEventListener("submit", (e) => {
  e.preventDefault();
  const id = document.getElementById("join-id").value.trim();
  if (id) location.href = `/r/${encodeURIComponent(id)}`;
});

// ------------------------------------------------------------------ demo
const COLORS = { alicedemo: "#ff6b6b", bobdemo00: "#4dabf7" };
// Concurrent runs at the same spot are ordered by id, and "bobdemo00" sorts
// after "alicedemo", so Bob's run lands first: give him the definition.
const SCRIPTS = {
  alicedemo: "\n# pair-programmed live\nprint(greet('world'))\n",
  bobdemo00: 'def greet(name):\n    return f"hello, {name}!"\n',
};

const latencyInput = document.getElementById("latency");
const latencyOut = document.getElementById("latency-out");
const partitionBtn = document.getElementById("partition");
const badge = document.getElementById("converged");
const packetsEl = document.querySelector(".packets");
const wireLabel = document.querySelector(".wire-label");

let bots, network, partitioned, tick;

function makeBot(site, paneSel) {
  return {
    site,
    doc: new RGA(site),
    caret: null,             // id of the char the caret sits after
    script: SCRIPTS[site],
    i: 0,
    typo: null,
    pane: document.querySelector(`${paneSel} .pane-body`),
    nextAt: performance.now() + 300 + Math.random() * 300,
  };
}

function restart() {
  bots = [makeBot("alicedemo", '[data-who="alice"]'), makeBot("bobdemo00", '[data-who="bob"]')];
  network = [];
  render();
}

function send(from, ops) {
  const to = bots.find((b) => b !== from);
  const delay = +latencyInput.value;
  for (const op of ops) {
    network.push({ to, op, at: performance.now() + delay * (0.7 + Math.random() * 0.6),
                   dir: from.site === "alicedemo" ? "ltr" : "rtl" });
  }
}

function step(bot, now) {
  if (now < bot.nextAt) return;
  bot.nextAt = now + 70 + Math.random() * 110;
  const doc = bot.doc;
  const pos = doc.positionAfter(bot.caret);

  if (bot.typo) {                      // fix the typo we just made
    const ops = doc.localDelete(pos - 1);
    bot.caret = doc.idBefore(pos - 1);
    bot.typo = null;
    bot.nextAt += 150;
    return send(bot, ops);
  }
  if (bot.i >= bot.script.length) return;

  let ch = bot.script[bot.i];
  if (/[a-z]/.test(ch) && Math.random() < 0.05) {
    ch = "qxzj"[Math.floor(Math.random() * 4)];
    bot.typo = true;
  } else {
    bot.i++;
  }
  const ops = doc.localInsert(pos, ch);
  bot.caret = ops[0].id;
  send(bot, ops);
}

function deliver(now) {
  if (partitioned) return;
  const due = network.filter((p) => p.at <= now);
  network = network.filter((p) => p.at > now);
  for (const p of due) p.to.doc.apply(p.op);
}

function render() {
  for (const bot of bots) {
    const frag = document.createDocumentFragment();
    const caretPos = bot.doc.positionAfter(bot.caret);
    let i = 0;
    const caret = () => {
      const c = document.createElement("span");
      c.className = "demo-caret";
      c.style.setProperty("--c", COLORS[bot.site]);
      frag.appendChild(c);
    };
    if (caretPos === 0) caret();
    for (const n of bot.doc.visibleNodes()) {
      const span = document.createElement("span");
      span.textContent = n.ch;
      span.style.color = COLORS[n.id[1]];
      frag.appendChild(span);
      if (++i === caretPos) caret();
    }
    bot.pane.replaceChildren(frag);
  }

  // packets on the wire
  const now = performance.now();
  const delay = Math.max(1, +latencyInput.value);
  packetsEl.replaceChildren(...network.slice(-60).map((p) => {
    const dot = document.createElement("i");
    const progress = partitioned ? 0.5 : 1 - Math.max(0, p.at - now) / delay;
    const x = Math.min(1, Math.max(0, progress));
    dot.style.left = `${(p.dir === "ltr" ? x : 1 - x) * 100}%`;
    dot.style.background = p.dir === "ltr" ? COLORS.alicedemo : COLORS.bobdemo00;
    return dot;
  }));
  wireLabel.textContent = partitioned
    ? `network down · ${network.length} ops queued`
    : network.length ? `${network.length} ops in flight` : "in sync";

  const [a, b] = bots;
  const same = a.doc.text() === b.doc.text();
  const done = !network.length && a.i >= a.script.length && b.i >= b.script.length && !a.typo && !b.typo;
  badge.textContent = same && done ? "✓ Converged: both replicas identical" :
                      same ? "" : "Replicas differ (ops in flight)";
  badge.dataset.ok = same && done ? "1" : "0";
  return same && done;
}

function loop(now) {
  for (const bot of bots) step(bot, now);
  deliver(now);
  const converged = render();
  if (converged && !tick) tick = setTimeout(() => { tick = null; restart(); }, 4000);
  requestAnimationFrame(loop);
}

latencyInput.addEventListener("input", () => { latencyOut.textContent = `${latencyInput.value} ms`; });
partitionBtn.addEventListener("click", () => {
  partitioned = !partitioned;
  partitionBtn.textContent = partitioned ? "⚡ Reconnect" : "✂ Cut the network";
  partitionBtn.classList.toggle("btn-accent", partitioned);
  if (!partitioned) {          // heal: everything queued arrives now-ish
    const now = performance.now();
    for (const p of network) p.at = Math.min(p.at, now + Math.random() * 400);
  }
});
document.getElementById("restart").addEventListener("click", () => {
  clearTimeout(tick); tick = null; restart();
});

restart();
requestAnimationFrame(loop);
