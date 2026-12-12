"""A sequence CRDT (RGA - Replicated Growable Array) for collaborative text.

Every character ever inserted becomes a node with a globally unique id
``(counter, site)``.  ``counter`` is a Lamport clock and ``site`` identifies
the replica that created it.  Deleted characters stay in the sequence as
tombstones so that later operations can still refer to them.

Operations
----------
``{"type": "ins", "id": [c, site], "after": [c, site] | None, "ch": str}``
    Insert ``ch`` directly after the node ``after`` (``None`` = document start).
``{"type": "del", "id": [c, site]}``
    Mark the node ``id`` as deleted.

Convergence
-----------
When two replicas insert after the same node concurrently, the new node is
placed by skipping over every successor whose id is *greater* than its own.
Because a node's descendants always have larger Lamport counters than the
node itself, this rule orders whole subtrees consistently, so every replica
that has applied the same set of operations holds the same sequence,
whatever order they arrived in. Operations that arrive before their
dependencies are buffered until the dependencies show up.

Text units are UTF-16 code units so that this module and the browser
implementation (``static/js/crdt.js``) agree index-for-index.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

Id = tuple[int, str]
Op = dict[str, Any]


def _to_id(raw: Iterable[Any] | None) -> Id | None:
    if raw is None:
        return None
    counter, site = raw
    return (int(counter), str(site))


@dataclass(eq=False, slots=True)
class Node:
    id: Id
    ch: str
    deleted: bool = False


class RGA:
    """A single replica of a collaboratively edited text."""

    def __init__(self, site: str) -> None:
        self.site = site
        self.clock = 0
        self._nodes: list[Node] = []
        self._by_id: dict[Id, Node] = {}
        self._pending: list[Op] = []

    # ------------------------------------------------------------------ queries
    def text(self) -> str:
        return "".join(n.ch for n in self._nodes if not n.deleted)

    def __len__(self) -> int:
        return sum(1 for n in self._nodes if not n.deleted)

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def position_after(self, node_id: Iterable[Any] | None) -> int:
        """Visible index just after ``node_id`` (used to place remote cursors).

        If the node was deleted, the position collapses onto the closest
        visible character before it, which is where a cursor should end up.
        """
        nid = _to_id(node_id)
        if nid is None or nid not in self._by_id:
            return 0
        target = self._by_id[nid]
        pos = 0
        for node in self._nodes:
            if not node.deleted:
                pos += 1
            if node is target:
                return pos
        return pos

    def id_before(self, pos: int) -> Id | None:
        """Id of the visible character at index ``pos - 1`` (None at start)."""
        if pos <= 0:
            return None
        seen = 0
        for node in self._nodes:
            if not node.deleted:
                seen += 1
                if seen == pos:
                    return node.id
        raise IndexError(f"position {pos} out of range (len={seen})")

    # ------------------------------------------------------------ local edits
    def local_insert(self, pos: int, text: str) -> list[Op]:
        """Insert ``text`` at visible index ``pos``; return ops to broadcast."""
        ref = self.id_before(pos)
        ops: list[Op] = []
        for ch in text:
            self.clock += 1
            op: Op = {
                "type": "ins",
                "id": [self.clock, self.site],
                "after": list(ref) if ref else None,
                "ch": ch,
            }
            self._integrate(op)
            ops.append(op)
            ref = (self.clock, self.site)
        return ops

    def local_delete(self, pos: int, length: int = 1) -> list[Op]:
        """Delete ``length`` visible characters starting at ``pos``."""
        targets: list[Node] = []
        seen = 0
        for node in self._nodes:
            if node.deleted:
                continue
            if pos <= seen < pos + length:
                targets.append(node)
            seen += 1
            if seen >= pos + length:
                break
        if len(targets) != length:
            raise IndexError(f"cannot delete {length} chars at {pos}")
        ops: list[Op] = []
        for node in targets:
            node.deleted = True
            ops.append({"type": "del", "id": list(node.id)})
        return ops

    # ----------------------------------------------------------- remote edits
    def apply(self, op: Op) -> list[Op]:
        """Apply a remote op.

        Returns every op that actually took effect, in the order it was
        applied: possibly none (duplicate, or buffered until its dependency
        arrives) and possibly several (this op unblocked buffered ones).
        Applying the same op twice has no effect.
        """
        status = self._integrate(op)
        if status == "missing":
            self._pending.append(op)
            return []
        if status == "duplicate":
            return []
        applied = [op]
        applied.extend(self._drain_pending())
        return applied

    def _drain_pending(self) -> list[Op]:
        applied: list[Op] = []
        progress = True
        while progress and self._pending:
            progress = False
            still_waiting: list[Op] = []
            for op in self._pending:
                status = self._integrate(op)
                if status == "applied":
                    applied.append(op)
                    progress = True
                elif status == "missing":
                    still_waiting.append(op)
            self._pending = still_waiting
        return applied

    def _integrate(self, op: Op) -> str:
        """Returns 'applied', 'duplicate' or 'missing'."""
        kind = op.get("type")
        if kind == "ins":
            return self._integrate_insert(op)
        if kind == "del":
            node = self._by_id.get(_to_id(op["id"]))  # type: ignore[arg-type]
            if node is None:
                return "missing"
            if node.deleted:
                return "duplicate"
            node.deleted = True
            return "applied"
        raise ValueError(f"unknown op type: {kind!r}")

    def _integrate_insert(self, op: Op) -> str:
        nid = _to_id(op["id"])
        assert nid is not None
        if nid in self._by_id:
            return "duplicate"
        after = _to_id(op.get("after"))
        if after is None:
            i = 0
        else:
            ref = self._by_id.get(after)
            if ref is None:
                return "missing"
            i = self._nodes.index(ref) + 1  # identity lookup (eq=False)
        # RGA rule: skip successors with a greater id
        while i < len(self._nodes) and self._nodes[i].id > nid:
            i += 1
        node = Node(nid, str(op["ch"]))
        self._nodes.insert(i, node)
        self._by_id[nid] = node
        self.clock = max(self.clock, nid[0])
        return "applied"

    # ---------------------------------------------------------- serialisation
    def snapshot(self) -> list[list[Any]]:
        """Compact full state: ``[[counter, site, ch, deleted(0|1)], ...]``."""
        return [[n.id[0], n.id[1], n.ch, int(n.deleted)] for n in self._nodes]

    @classmethod
    def from_snapshot(cls, site: str, snap: Iterable[list[Any]]) -> RGA:
        doc = cls(site)
        for counter, node_site, ch, deleted in snap:
            node = Node((int(counter), str(node_site)), ch, bool(deleted))
            doc._nodes.append(node)
            doc._by_id[node.id] = node
            doc.clock = max(doc.clock, node.id[0])
        return doc
