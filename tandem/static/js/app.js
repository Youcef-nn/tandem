// Editor client: binds CodeMirror to the CRDT and the server protocol.
import { RGA, coalesce } from "./crdt.js";
import { openHistory } from "./history.js";
import { randomSite, pickColor, initials, toast } from "./util.js";

const roomId = decodeURIComponent(location.pathname.split("/").pop());
const site = randomSite();
const me = {
  name: localStorage.getItem("tandem-name") || "",
  color: localStorage.getItem("tandem-color") || pickColor(),
};
localStorage.setItem("tandem-color", me.color);

const MODES = {
  python: "python", javascript: "javascript", markdown: "markdown", htmlmixed: "htmlmixed",
  css: "css", clike: "text/x-c++src", go: "go", rust: "rust", text: "null",
};

// ------------------------------------------------------------------ state
let doc = new RGA(site);
let ws = null;
let lastSeq = 0;
let inflight = [];     // batches sent and awaiting ack, in order
let outbox = [];       // ops produced while disconnected
let helloBatch = [];   // ops re-sent inside the current hello, until init arrives
let retry = 0;
let users = new Map(); // site -> {name, color, cursor}
let applyingRemote = false;

// ------------------------------------------------------------------ editor
const cm = CodeMirror(document.getElementById("editor"), {
  value: "",
  mode: "python",
  theme: "tandem",
  lineNumbers: true,
  indentUnit: 4,
  tabSize: 4,
  matchBrackets: true,
  autoCloseBrackets: true,
  styleActiveLine: true,
  lineWrapping: false,
  readOnly: "nocursor",          // until the first sync arrives
  extraKeys: { Tab: (c) => c.execCommand(c.somethingSelected() ? "indentMore" : "insertSoftTab") },
});

cm.on("change", (_cm, change) => {
  if (applyingRemote || change.origin === "setValue") return;
  const index = cm.indexFromPos(change.from);
  const removed = change.removed.join("\n").length;
  const inserted = change.text.join("\n");
  const ops = [];
  if (removed) ops.push(...doc.localDelete(index, removed));
  if (inserted) ops.push(...doc.localInsert(index, inserted));
  if (ops.length) queueOps(ops);
});

cm.on("cursorActivity", () => scheduleCursorSend());

function applyEffects(effects) {
  if (!effects.length) return;
  applyingRemote = true;
  cm.operation(() => {
    for (const e of coalesce(effects)) {
      const from = cm.posFromIndex(e.index);
      if (e.type === "ins") cm.replaceRange(e.text, from, from, "remote");
      else cm.replaceRange("", from, cm.posFromIndex(e.index + e.length), "remote");
    }
  });
  applyingRemote = false;
  scheduleCursorRender();
}

function loadSnapshot(snapshot) {
  const sel = cm.listSelections()[0];
  const head = sel ? cm.indexFromPos(sel.head) : 0;
  doc = RGA.fromSnapshot(site, snapshot);
  // keep local edits the server hasn't seen yet (typed during the handshake)
  for (const op of outbox) doc.apply(op);
  applyingRemote = true;
  cm.setValue(doc.text());
  applyingRemote = false;
  cm.setCursor(cm.posFromIndex(Math.min(head, doc.length)));
}

// ------------------------------------------------------------------ network
let flushScheduled = false;
let pendingBatch = [];

function queueOps(ops) {
  pendingBatch.push(...ops);
  if (!flushScheduled) {
    flushScheduled = true;
    queueMicrotask(flush);   // one message per editor operation, not per char
  }
}

function flush() {
  flushScheduled = false;
  const ops = pendingBatch;
  pendingBatch = [];
  if (!ops.length) return;
  if (ws && ws.readyState === WebSocket.OPEN && ws.synced) {
    inflight.push(ops);
    ws.send(JSON.stringify({ t: "ops", ops }));
  } else {
    outbox.push(...ops);
  }
  updateStatus();
}

function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws/${encodeURIComponent(roomId)}`);
  ws.synced = false;
  setStatus("connecting");

  ws.onopen = () => {
    // anything unacknowledged is re-sent: the CRDT makes duplicates harmless
    helloBatch = [...inflight.flat(), ...outbox];
    inflight = [];
    outbox = [];
    ws.send(JSON.stringify({ t: "hello", site, name: displayName(), color: me.color,
                             lastSeq, pending: helloBatch }));
  };

  ws.onmessage = (ev) => handle(JSON.parse(ev.data));

  ws.onclose = () => {
    if (!ws.synced) outbox = [...helloBatch, ...outbox];  // hello never answered
    else outbox = [...inflight.flat(), ...outbox];
    helloBatch = [];
    inflight = [];
    ws.synced = false;
    const delay = Math.min(8000, 300 * 2 ** retry++) + Math.random() * 300;
    setStatus("offline", `Reconnecting in ${Math.round(delay / 1000)}s…`);
    users.clear();
    renderUsers();
    scheduleCursorRender();
    setTimeout(connect, delay);
  };
}

function handle(msg) {
  switch (msg.t) {
    case "init": {
      retry = 0;
      helloBatch = [];  // init's seq covers everything sent in hello
      if (msg.snapshot) loadSnapshot(msg.snapshot);
      else applyEffects(msg.ops.flatMap((op) => doc.apply(op)));
      lastSeq = msg.seq;
      ws.synced = true;
      // edits typed while the handshake was in flight go out now
      if (outbox.length) {
        const ops = outbox;
        outbox = [];
        queueOps(ops);
      }
      cm.setOption("readOnly", false);
      setLang(msg.lang, false);
      setUsers(msg.users);
      setStatus("live");
      sendCursor();
      if (!cm.hasFocus()) cm.focus();
      break;
    }
    case "ops":
      applyEffects(msg.ops.flatMap((op) => doc.apply(op)));
      lastSeq = msg.seq;
      break;
    case "ack":
      inflight.shift();
      lastSeq = msg.seq;
      updateStatus();
      break;
    case "presence":
      setUsers(msg.users);
      break;
    case "cursor": {
      const u = users.get(msg.site);
      if (u) {
        u.cursor = { anchor: msg.anchor, head: msg.head };
        scheduleCursorRender();
      }
      break;
    }
    case "lang":
      setLang(msg.lang, false);
      break;
    case "error":
      console.error("server:", msg.message);
      toast(`Server rejected a message: ${msg.message}`);
      break;
  }
}

// ------------------------------------------------------------------ cursors
let cursorTimer = null;
function scheduleCursorSend() {
  if (applyingRemote || cursorTimer) return;
  cursorTimer = setTimeout(() => { cursorTimer = null; sendCursor(); }, 40);
}

function sendCursor() {
  if (!ws || ws.readyState !== WebSocket.OPEN || !ws.synced) return;
  const sel = cm.listSelections()[0];
  // anchor cursors to CRDT ids, not indexes, so they survive concurrent edits
  const anchor = doc.idBefore(cm.indexFromPos(sel.anchor));
  const head = doc.idBefore(cm.indexFromPos(sel.head));
  ws.send(JSON.stringify({ t: "cursor", anchor, head }));
}

let marks = [];
let renderQueued = false;
function scheduleCursorRender() {
  if (renderQueued) return;
  renderQueued = true;
  requestAnimationFrame(() => { renderQueued = false; renderCursors(); });
}

function renderCursors() {
  for (const m of marks) m.clear();
  marks = [];
  for (const [s, u] of users) {
    if (s === site || !u.cursor) continue;
    const head = cm.posFromIndex(doc.positionAfter(u.cursor.head));
    const anchor = cm.posFromIndex(doc.positionAfter(u.cursor.anchor));
    const caret = document.createElement("span");
    caret.className = "remote-caret";
    caret.style.setProperty("--c", u.color);
    const label = document.createElement("span");
    label.className = "remote-label";
    label.textContent = u.name;
    caret.appendChild(label);
    marks.push(cm.setBookmark(head, { widget: caret, insertLeft: true }));
    const [from, to] = CodeMirror.cmpPos(anchor, head) < 0 ? [anchor, head] : [head, anchor];
    if (CodeMirror.cmpPos(from, to) !== 0) {
      marks.push(cm.markText(from, to, { css: `background:${u.color}33` }));
    }
  }
}

// ------------------------------------------------------------------ presence UI
function setUsers(list) {
  const next = new Map();
  for (const u of list) next.set(u.site, { ...u, cursor: u.cursor ?? users.get(u.site)?.cursor });
  users = next;
  renderUsers();
  scheduleCursorRender();
}

function renderUsers() {
  const box = document.getElementById("users");
  box.replaceChildren();
  for (const [s, u] of users) {
    const el = document.createElement("div");
    el.className = "avatar" + (s === site ? " me" : "");
    el.style.setProperty("--c", u.color);
    el.textContent = initials(u.name);
    el.title = s === site ? `${u.name} (you)` : u.name;
    box.appendChild(el);
  }
  document.getElementById("user-count").textContent =
    users.size ? `${users.size} online` : "";
}

function displayName() {
  return me.name || "Guest " + site.slice(0, 3).toUpperCase();
}

// ------------------------------------------------------------------ status
function setStatus(state, detail) {
  const el = document.getElementById("status");
  el.dataset.state = state;
  el.querySelector(".label").textContent =
    { live: "Live", connecting: "Connecting…", offline: "Offline" }[state];
  el.title = detail || "";
  updateStatus();
}

function updateStatus() {
  const unsynced = outbox.length + inflight.reduce((n, b) => n + b.length, 0);
  const el = document.getElementById("unsynced");
  el.textContent = unsynced ? `${unsynced} unsynced` : "";
}

// ------------------------------------------------------------------ toolbar
const langSelect = document.getElementById("lang");
function setLang(lang, broadcast) {
  langSelect.value = lang;
  cm.setOption("mode", MODES[lang] ?? "null");
  if (broadcast && ws?.synced) ws.send(JSON.stringify({ t: "lang", lang }));
}
langSelect.addEventListener("change", () => setLang(langSelect.value, true));

document.getElementById("room-name").textContent = roomId;
document.title = `${roomId} · Tandem`;

document.getElementById("share").addEventListener("click", async () => {
  await navigator.clipboard.writeText(location.href);
  toast("Link copied: send it to a friend");
});

document.getElementById("download").href = `/api/rooms/${encodeURIComponent(roomId)}/text`;

const nameInput = document.getElementById("name");
nameInput.value = me.name;
nameInput.placeholder = displayName();
const colorInput = document.getElementById("color");
colorInput.value = me.color;
function saveIdentity() {
  me.name = nameInput.value.trim().slice(0, 32);
  me.color = colorInput.value;
  localStorage.setItem("tandem-name", me.name);
  localStorage.setItem("tandem-color", me.color);
  if (ws?.synced) ws.send(JSON.stringify({ t: "rename", name: displayName(), color: me.color }));
}
nameInput.addEventListener("change", saveIdentity);
colorInput.addEventListener("change", saveIdentity);

document.getElementById("history").addEventListener("click", () => openHistory(roomId, users));

// expose a tiny debug handle for the curious (and for demos in devtools)
window.tandem = { get doc() { return doc; }, get lastSeq() { return lastSeq; }, cm };

connect();
