<div align="center">

# Tandem

**A real-time collaborative code editor, built on a CRDT written from scratch.**

Open a room, share the link, and edit the same file with anyone at the same time:
live cursors, offline editing, and a time-travel view of every keystroke.
No locks, no "someone else is editing", no merge conflicts.

![CI](https://github.com/Youcef-nn/tandem/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)

**[Try the live demo â†’](https://tandem-3p26.onrender.com)**  Â·  open it in two windows and type in both (free server: the first load may take ~50 s to wake up)

<!-- Record a short GIF of two browser windows editing together and save it as docs/demo.gif -->
<!-- ![Demo](docs/demo.gif) -->

</div>

---

## Features

- **Conflict-free real-time editing.** Any number of people type at once and every screen converges to the same text.
- **Offline-first.** Keep typing when the connection drops; edits queue up and merge cleanly on reconnect.
- **Live cursors and selections**, anchored to characters (not offsets), so they don't jump when others type.
- **Time travel.** Scrub through the full edit history, with every character colored by its author.
- **Persistent rooms.** An append-only op log in SQLite; rooms survive server restarts.
- **Syntax highlighting** for Python, JS, C/C++, Go, Rust, HTML, CSS and Markdown, shared per room.
- **An interactive landing-page demo** with two in-browser replicas, adjustable latency and a "cut the network" button.

## Quick start

```bash
git clone https://github.com/Youcef-nn/tandem.git
cd tandem
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
tandem                       # â†’ http://127.0.0.1:8000
```

Open the same room in two browser windows (or send the link to a friend) and start typing.

Or with Docker:

```bash
docker build -t tandem .
docker run -p 8000:8000 -v tandem-data:/data tandem
```

## Deploy

The repo includes a [Render](https://render.com) Blueprint ([`render.yaml`](render.yaml)):

1. Fork this repository.
2. In Render: **New + â†’ Blueprint**, then pick your fork. Render builds it and gives you a URL.
3. Every push to `main` redeploys automatically.

On the free plan the service sleeps when idle (the first visit takes about 30 s to wake it up)
and has no persistent disk, so rooms reset on restart. Attach a disk and point `TANDEM_DB`
at it to keep them. Any host that runs a Python process with WebSockets works the same way
(Fly.io, Railway, a VPS with the Dockerfile).

Public instances are protected by per-room limits (`MAX_ROOM_OPS`, `MAX_PEERS` in
[`room.py`](tandem/room.py)) so one room can't exhaust a small server.

## Architecture

```mermaid
flowchart LR
    subgraph Browser A
        EA[CodeMirror] <--> CA[RGA replica<br/>crdt.js]
    end
    subgraph Browser B
        EB[CodeMirror] <--> CB[RGA replica<br/>crdt.js]
    end
    subgraph Server [FastAPI server]
        WS[WebSocket hub<br/>per-peer send queues] <--> R[Room<br/>RGA replica Â· crdt.py]
        R --> DB[(SQLite<br/>append-only op log)]
    end
    CA <-- ops / cursors --> WS
    CB <-- ops / cursors --> WS
```

- **Every client holds a full replica** of the document. Local edits apply instantly (zero-latency typing) and are sent as operations.
- **The server is a relay with a memory.** It validates each op (including that clients can only create characters under their own site id), applies it to its own replica, appends it to the log, and fans it out.
- **Each peer gets its own outbound queue and writer task**, so one slow connection can't stall a room. A peer that falls too far behind is disconnected and catches up on reconnect.
- **Reconnect is incremental.** The client remembers the last sequence number it has seen and re-sends its unacknowledged ops; the server applies them and replies with exactly the ops the client missed. Applying an op twice does nothing, so re-sending is always safe.

## How the CRDT works

Tandem uses **RGA (Replicated Growable Array)**, implemented in
[`tandem/crdt.py`](tandem/crdt.py) and mirrored in
[`tandem/static/js/crdt.js`](tandem/static/js/crdt.js).

1. **Every character gets a globally unique id** `(lamport_clock, site_id)` and records the id of the character it was typed after.
2. **Insert** = "put `ch` right after node `X`". When two people insert after the same `X` concurrently, the new node skips past every successor with a *greater* id. A node's descendants always have larger Lamport clocks than the node itself, so this one rule orders whole runs of typing consistently on every replica.
3. **Delete** marks the node as a tombstone instead of removing it, so later ops that reference it still have an anchor.
4. **Ops that arrive before their dependencies** (e.g. a delete before the insert it targets) are buffered and applied as soon as the dependency shows up.

Example: Alice and Bob both type at the end of `"xy"` â†’ `"x|y"` at the same moment:

```
Alice: insert "AAA" after 'x'      ids (3,alice) (4,alice) (5,alice)
Bob:   insert "BBB" after 'x'      ids (3,bob)   (4,bob)   (5,bob)

Every replica, in any delivery order â†’  "xBBBAAAy"
```

Each user's run stays contiguous. You never get `"xABABABy"`.

## Testing

```bash
pytest          # 60+ tests
ruff check .
```

| Layer | What's tested |
|---|---|
| **CRDT properties** | Hypothesis generates hundreds of random 3-user sessions with partial syncs, then delivers every op in a random order to every replica plus a fresh one. All must converge with nothing left buffered. |
| **Cross-language parity** | The same op streams are replayed through the Python and JavaScript implementations (via Node), and the snapshots must match exactly, tombstones included. Sessions generated in JS are replayed in Python too. |
| **Server / protocol** | Real WebSocket clients: propagation, late joiners, reconnect catch-up, offline merge, duplicate re-sends, spoofing rejection, cursor/lang broadcast, history API, persistence across restarts. |

## Project layout

```
tandem/
â”œâ”€â”€ crdt.py          # RGA sequence CRDT (the core algorithm)
â”œâ”€â”€ room.py          # rooms, peers, protocol validation, fan-out
â”œâ”€â”€ storage.py       # SQLite op log
â”œâ”€â”€ server.py        # FastAPI app: pages, REST, WebSocket
â””â”€â”€ static/
    â”œâ”€â”€ js/crdt.js   # browser twin of crdt.py
    â”œâ”€â”€ js/app.js    # editor â†” CRDT â†” network binding
    â”œâ”€â”€ js/history.js# time-travel viewer
    â””â”€â”€ js/landing.js# in-browser two-replica demo
tests/
â”œâ”€â”€ test_crdt.py     # unit + property-based convergence tests
â”œâ”€â”€ test_parity.py   # Python â‡„ JavaScript equivalence
â””â”€â”€ test_server.py   # WebSocket protocol tests
```

## Design decisions & trade-offs

- **Why a CRDT and not Operational Transformation?** OT needs a central server to transform concurrent ops and gets subtle fast. A CRDT converges by construction: any replica can apply ops in any (causal) order. That is also what makes offline editing straightforward.
- **Why write it from scratch instead of using Yjs/Automerge?** To understand and own the core. Production systems should usually reach for those libraries, which use the same family of ideas plus heavy optimisation.
- **Known limits.** These are deliberate for v1 and listed in the roadmap:
  - Index â†” node lookups are `O(n)`. Fine for source files; large documents would want a counted B-tree or skip list.
  - Tombstones are never garbage-collected. Safe compaction needs causal-stability tracking.
  - Each character is its own op on the wire. Yjs-style run-length encoding would shrink this a lot.
  - A single server process holds each room. Horizontal scaling would shard rooms or relay via Redis pub/sub.

## Roadmap

- [ ] Redis pub/sub so rooms can span several server instances
- [ ] Run-lengthâ€“encoded ops and a compact binary protocol
- [ ] Tombstone garbage collection
- [ ] `O(log n)` position lookups
- [ ] Persist unsent edits in IndexedDB so they survive a page reload
- [ ] Comments / chat sidebar

## License

MIT, see [LICENSE](LICENSE).
