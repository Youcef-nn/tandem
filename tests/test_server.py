import pytest
from fastapi.testclient import TestClient

from tandem.crdt import RGA
from tandem.server import create_app
from tandem.storage import Storage


@pytest.fixture
def client():
    with TestClient(create_app(Storage(":memory:"))) as c:
        yield c


def hello(ws, site, last_seq=0, pending=None, name="tester"):
    ws.send_json(
        {
            "t": "hello",
            "site": site,
            "name": name,
            "color": "#ff8800",
            "lastSeq": last_seq,
            "pending": pending or [],
        }
    )
    return recv(ws, "init")


def recv(ws, kind):
    """Read messages until one of type ``kind`` arrives (skips presence etc.)."""
    for _ in range(50):
        msg = ws.receive_json()
        if msg["t"] == kind:
            return msg
        if msg["t"] == "error":
            raise AssertionError(msg)
    raise AssertionError(f"no {kind!r} message")


def test_health(client):
    assert client.get("/healthz").json()["status"] == "ok"


def test_pages_served(client):
    assert client.get("/").status_code == 200
    assert client.get("/r/my-room").status_code == 200
    assert client.get("/r/bad%20room").status_code == 404


def test_edits_propagate_between_clients(client):
    alice = RGA("alice1")
    with client.websocket_connect("/ws/room1") as a, client.websocket_connect("/ws/room1") as b:
        assert hello(a, "alice1")["snapshot"] == []
        hello(b, "bob001")

        a.send_json({"t": "ops", "ops": alice.local_insert(0, "hi!")})
        assert recv(a, "ack")["seq"] == 3

        got = recv(b, "ops")
        assert got["site"] == "alice1" and got["seq"] == 3
        bob = RGA("bob001")
        for op in got["ops"]:
            bob.apply(op)
        assert bob.text() == "hi!"

    assert client.get("/api/rooms/room1/text").text == "hi!"


def test_late_joiner_gets_snapshot_and_reconnect_gets_only_missed_ops(client):
    alice = RGA("alice1")
    with client.websocket_connect("/ws/r2") as a:
        hello(a, "alice1")
        a.send_json({"t": "ops", "ops": alice.local_insert(0, "abc")})
        recv(a, "ack")
        a.send_json({"t": "ops", "ops": alice.local_delete(0)})
        recv(a, "ack")

    with client.websocket_connect("/ws/r2") as b:
        init = hello(b, "bob001")
        doc = RGA.from_snapshot("bob001", init["snapshot"])
        assert doc.text() == "bc" and init["seq"] == 4

    with client.websocket_connect("/ws/r2") as c:
        init = hello(c, "carol1", last_seq=3)
        assert init["ops"] == [{"type": "del", "id": [1, "alice1"]}]


def test_offline_edits_in_hello_are_merged(client):
    alice, bob = RGA("alice1"), RGA("bob001")
    with client.websocket_connect("/ws/r3") as b:
        hello(b, "bob001")
        b.send_json({"t": "ops", "ops": bob.local_insert(0, "online ")})
        recv(b, "ack")

        # alice typed while offline, never having seen bob's text
        offline = alice.local_insert(0, "offline")
        with client.websocket_connect("/ws/r3") as a:
            init = hello(a, "alice1", pending=offline)
            merged = RGA.from_snapshot("x", init["snapshot"])
            assert sorted(merged.text().split()) == ["offline", "online"]
            # bob hears about alice's offline edits too
            for op in recv(b, "ops")["ops"]:
                bob.apply(op)
            assert bob.text() == merged.text()


def test_resending_unacked_ops_is_harmless(client):
    alice = RGA("alice1")
    ops = alice.local_insert(0, "dup")
    with client.websocket_connect("/ws/r4") as a:
        hello(a, "alice1")
        a.send_json({"t": "ops", "ops": ops})
        assert recv(a, "ack")["seq"] == 3
        a.send_json({"t": "ops", "ops": ops})
        assert recv(a, "ack")["seq"] == 3
    assert client.get("/api/rooms/r4/text").text == "dup"


def test_spoofed_insert_is_rejected(client):
    with client.websocket_connect("/ws/r5") as a:
        hello(a, "alice1")
        evil = RGA("bob001").local_insert(0, "x")
        a.send_json({"t": "ops", "ops": evil})
        msg = a.receive_json()
        while msg["t"] != "error":
            msg = a.receive_json()
        assert "another site" in msg["message"]
    assert client.get("/api/rooms/r5/text").text == ""


def test_cursor_and_lang_are_broadcast(client):
    alice = RGA("alice1")
    with client.websocket_connect("/ws/r6") as a, client.websocket_connect("/ws/r6") as b:
        hello(a, "alice1")
        hello(b, "bob001")
        a.send_json({"t": "ops", "ops": alice.local_insert(0, "x")})
        recv(a, "ack")
        a.send_json({"t": "cursor", "anchor": [1, "alice1"], "head": [1, "alice1"]})
        cur = recv(b, "cursor")
        assert cur["site"] == "alice1" and cur["head"] == [1, "alice1"]
        a.send_json({"t": "lang", "lang": "rust"})
        assert recv(b, "lang")["lang"] == "rust"


def test_history_endpoint(client):
    alice = RGA("alice1")
    with client.websocket_connect("/ws/r7") as a:
        hello(a, "alice1")
        a.send_json({"t": "ops", "ops": alice.local_insert(0, "ab")})
        recv(a, "ack")
    hist = client.get("/api/rooms/r7/history").json()
    assert hist["seq"] == 2
    assert [e["seq"] for e in hist["entries"]] == [1, 2]
    assert all(e["site"] == "alice1" for e in hist["entries"])


def test_rooms_survive_restart(tmp_path):
    db = str(tmp_path / "t.db")
    alice = RGA("alice1")
    with TestClient(create_app(Storage(db))) as c, c.websocket_connect("/ws/keep") as a:
        hello(a, "alice1")
        a.send_json({"t": "ops", "ops": alice.local_insert(0, "durable")})
        recv(a, "ack")
        a.send_json({"t": "lang", "lang": "go"})
        a.send_json({"t": "ops", "ops": []})  # round-trip so the lang change is stored
        recv(a, "ack")

    with TestClient(create_app(Storage(db))) as c:
        assert c.get("/api/rooms/keep/text").text == "durable"
        with c.websocket_connect("/ws/keep") as b:
            assert hello(b, "bob001")["lang"] == "go"


def test_room_size_limit(client, monkeypatch):
    from tandem import room as room_mod

    monkeypatch.setattr(room_mod, "MAX_ROOM_OPS", 5)
    alice = RGA("alice1")
    with client.websocket_connect("/ws/small") as a:
        hello(a, "alice1")
        a.send_json({"t": "ops", "ops": alice.local_insert(0, "abc")})
        recv(a, "ack")
        a.send_json({"t": "ops", "ops": alice.local_insert(3, "def")})
        msg = a.receive_json()
        assert msg == {"t": "error", "message": "room has reached its size limit"}
    assert client.get("/api/rooms/small/text").text == "abc"


def test_room_peer_limit(client, monkeypatch):
    from tandem import room as room_mod

    monkeypatch.setattr(room_mod, "MAX_PEERS", 1)
    with client.websocket_connect("/ws/tiny") as a:
        hello(a, "alice1")
        with client.websocket_connect("/ws/tiny") as b:
            b.send_json({"t": "hello", "site": "bob001", "lastSeq": 0})
            assert b.receive_json() == {"t": "error", "message": "room is full"}
