// Time travel: replay the room's op log and color every char by its author.
import { RGA } from "./crdt.js";
import { colorForSite } from "./util.js";

export async function openHistory(roomId, users) {
  const res = await fetch(`/api/rooms/${encodeURIComponent(roomId)}/history`);
  const { entries } = await res.json();

  const colorOf = (s) => users.get(s)?.color ?? colorForSite(s);
  const nameOf = (s) => users.get(s)?.name ?? `site ${s.slice(0, 4)}`;

  const overlay = document.createElement("div");
  overlay.className = "history-overlay";
  overlay.innerHTML = `
    <div class="history-panel" role="dialog" aria-label="Document history">
      <header>
        <div>
          <h2>Time travel</h2>
          <p class="muted">Every keystroke, replayed through the CRDT. Colors show who wrote what.</p>
        </div>
        <button class="icon-btn" data-close aria-label="Close history">✕</button>
      </header>
      <pre class="history-text"></pre>
      <footer>
        <button class="btn" data-play>▶ Play</button>
        <input type="range" min="0" max="${entries.length}" value="${entries.length}" />
        <span class="history-meta"></span>
      </footer>
      <div class="history-legend"></div>
    </div>`;
  document.body.appendChild(overlay);

  const pre = overlay.querySelector(".history-text");
  const slider = overlay.querySelector("input");
  const meta = overlay.querySelector(".history-meta");
  const playBtn = overlay.querySelector("[data-play]");

  const legend = overlay.querySelector(".history-legend");
  for (const s of new Set(entries.map((e) => e.site))) {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.style.setProperty("--c", colorOf(s));
    chip.textContent = nameOf(s);
    legend.appendChild(chip);
  }

  let replica = new RGA("history");
  let applied = 0;

  function seek(k) {
    if (k < applied) {   // going backwards: rebuild from the start
      replica = new RGA("history");
      applied = 0;
    }
    for (; applied < k; applied++) replica.apply(entries[applied].op);
    render(k);
  }

  function render(k) {
    // group consecutive chars by author into spans
    const frag = document.createDocumentFragment();
    let run = "";
    let runSite = null;
    const push = () => {
      if (!run) return;
      const span = document.createElement("span");
      span.style.color = colorOf(runSite);
      span.textContent = run;
      frag.appendChild(span);
    };
    for (const n of replica.visibleNodes()) {
      if (n.id[1] !== runSite) { push(); run = ""; runSite = n.id[1]; }
      run += n.ch;
    }
    push();
    pre.replaceChildren(frag);
    if (k === 0) meta.textContent = "Empty document";
    else {
      const e = entries[k - 1];
      const when = new Date(e.ts * 1000).toLocaleString();
      meta.textContent = `Op ${k} / ${entries.length} · ${nameOf(e.site)} · ${when}`;
    }
  }

  let timer = null;
  function stop() {
    clearInterval(timer);
    timer = null;
    playBtn.textContent = "▶ Play";
  }
  playBtn.addEventListener("click", () => {
    if (timer) return stop();
    if (+slider.value >= entries.length) slider.value = 0;
    playBtn.textContent = "❚❚ Pause";
    const step = Math.max(1, Math.ceil(entries.length / 400)); // ~8s regardless of size
    timer = setInterval(() => {
      const next = Math.min(entries.length, +slider.value + step);
      slider.value = next;
      seek(next);
      if (next >= entries.length) stop();
    }, 20);
  });

  slider.addEventListener("input", () => { stop(); seek(+slider.value); });

  const close = () => { stop(); overlay.remove(); document.removeEventListener("keydown", onKey); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay || e.target.closest("[data-close]")) close();
  });
  document.addEventListener("keydown", onKey);

  seek(entries.length);
}
