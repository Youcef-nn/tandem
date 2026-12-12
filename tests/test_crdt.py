import random

from hypothesis import given, settings
from hypothesis import strategies as st

from tandem.crdt import RGA


def sync(src: RGA, dst: RGA, ops):
    for op in ops:
        dst.apply(op)


def test_local_insert_and_delete():
    doc = RGA("a")
    doc.local_insert(0, "hello")
    doc.local_insert(5, " world")
    assert doc.text() == "hello world"
    doc.local_delete(0, 6)
    assert doc.text() == "world"
    assert len(doc) == 5


def test_remote_ops_replicate():
    a, b = RGA("a"), RGA("b")
    ops = a.local_insert(0, "abc") + a.local_delete(1)
    sync(a, b, ops)
    assert b.text() == a.text() == "ac"


def test_concurrent_inserts_at_same_position_converge():
    a, b = RGA("a"), RGA("b")
    base = a.local_insert(0, "xy")
    sync(a, b, base)

    ops_a = a.local_insert(1, "AAA")
    ops_b = b.local_insert(1, "BBB")
    sync(a, b, ops_a)
    sync(b, a, ops_b)

    assert a.text() == b.text()
    # each user's run stays contiguous: no interleaving like "xABABABy"
    assert a.text() in ("xAAABBBy", "xBBBAAAy")


def test_concurrent_delete_and_insert():
    a, b = RGA("a"), RGA("b")
    sync(a, b, a.local_insert(0, "abc"))
    ops_a = a.local_delete(1)  # delete "b"
    ops_b = b.local_insert(2, "Z")  # insert after "b"
    sync(a, b, ops_a)
    sync(b, a, ops_b)
    assert a.text() == b.text() == "aZc"


def test_apply_is_idempotent():
    a, b = RGA("a"), RGA("b")
    ops = a.local_insert(0, "hi") + a.local_delete(0)
    for _ in range(3):
        sync(a, b, ops)
    assert b.text() == "i"


def test_out_of_order_ops_are_buffered():
    a, b = RGA("a"), RGA("b")
    ops = a.local_insert(0, "abc") + a.local_delete(2)
    for op in reversed(ops):
        b.apply(op)
    assert b.text() == "ab"
    assert b.pending_count == 0


def test_apply_reports_unblocked_ops_in_causal_order():
    a, b = RGA("a"), RGA("b")
    first, second = a.local_insert(0, "xy")
    assert b.apply(second) == []
    assert b.apply(first) == [first, second]


def test_snapshot_roundtrip_keeps_tombstones():
    a = RGA("a")
    a.local_insert(0, "hello")
    a.local_delete(1, 3)
    b = RGA.from_snapshot("b", a.snapshot())
    assert b.text() == "ho"
    # b can still integrate an op that references a deleted char
    op = a.local_insert(2, "!")  # after "o" ... references a live node
    b.apply(op[0])
    assert b.text() == a.text()
    assert b.clock >= a.clock - 1


def test_cursor_position_after_deleted_char():
    a = RGA("a")
    a.local_insert(0, "abcd")
    c_id = a.id_before(3)  # the "c"
    a.local_delete(2)  # delete "c"
    assert a.position_after(c_id) == 2  # collapses to just after "b"
    assert a.position_after(None) == 0


@settings(max_examples=300, deadline=None)
@given(rng=st.randoms(use_true_random=False), steps=st.integers(5, 80))
def test_random_concurrent_sessions_converge(rng: random.Random, steps: int):
    """N replicas edit concurrently with random partial syncs; at the end,
    whatever order ops are delivered in, all replicas hold the same text."""
    replicas = [RGA(site) for site in ("alice", "bob", "carol")]
    log: list[dict] = []
    alphabet = "abcdefgh \n"

    for _ in range(steps):
        doc = rng.choice(replicas)
        action = rng.random()
        if action < 0.55 or len(doc) == 0:
            pos = rng.randint(0, len(doc))
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 3)))
            log.extend(doc.local_insert(pos, text))
        elif action < 0.8:
            pos = rng.randrange(len(doc))
            n = rng.randint(1, min(3, len(doc) - pos))
            log.extend(doc.local_delete(pos, n))
        else:  # partial, shuffled sync from the shared log
            sample = rng.sample(log, k=rng.randint(0, len(log)))
            for op in sample:
                doc.apply(op)

    # deliver everything to everyone, each in its own random order
    for doc in replicas:
        shuffled = log[:]
        rng.shuffle(shuffled)
        for op in shuffled:
            doc.apply(op)

    fresh = RGA("dave")
    shuffled = log[:]
    rng.shuffle(shuffled)
    for op in shuffled:
        fresh.apply(op)

    texts = {doc.text() for doc in replicas} | {fresh.text()}
    assert len(texts) == 1, texts
    assert all(doc.pending_count == 0 for doc in [*replicas, fresh])
