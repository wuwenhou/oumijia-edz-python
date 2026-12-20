from __future__ import annotations

import threading
import time
from collections import Counter
from pathlib import Path

import pytest

from edz_lite import sender_pool
from edz_lite.sender_pool import SenderPoolTransport, build_transport_from_env
from edz_lite.transport import ScanBatch, SentMessage, TransientTransportError

DEST = -1004349174061


class FakeReader:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.closed = False

    def download_document(self, chat_id: int, message_id: int, dest_path: Path) -> int:
        self.calls.append(("download", chat_id, message_id, Path(dest_path)))
        return 123

    def find_message_by_filename(self, chat_id: int, file_name: str, *, limit: int = 100):
        self.calls.append(("find", chat_id, file_name, limit))
        return 555

    def scan_messages(self, chat_id: int, *, min_message_id: int) -> ScanBatch:
        self.calls.append(("scan", chat_id, min_message_id))
        return ScanBatch(max_message_id=min_message_id + 1)

    def close(self) -> None:
        self.closed = True


class Tracker:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.used: Counter[int] = Counter()

    def enter(self, slot: int) -> None:
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.used[slot] += 1

    def leave(self) -> None:
        with self.lock:
            self.active -= 1


class FakeSender:
    def __init__(
        self,
        slot: int,
        *,
        tracker: Tracker | None = None,
        barrier: threading.Barrier | None = None,
        fail_first: bool = False,
        delay: float = 0.0,
    ) -> None:
        self.slot = slot
        self.tracker = tracker or Tracker()
        self.barrier = barrier
        self.fail_first = fail_first
        self.delay = delay
        self.calls: list[tuple] = []
        self.failed = False
        self.concurrent_violation = False
        self.closed = False
        self._busy = False
        self._lock = threading.Lock()
        self._next_id = 0

    def send_document(self, chat_id: int, path: Path, file_name: str, caption: str = "") -> SentMessage:
        with self._lock:
            if self._busy:
                self.concurrent_violation = True
            self._busy = True
        self.tracker.enter(self.slot)
        try:
            if self.barrier is not None:
                self.barrier.wait(timeout=5)
            if self.delay > 0:
                time.sleep(self.delay)
            with self._lock:
                self.calls.append((chat_id, str(path), file_name, caption))
                self._next_id += 1
                sent_id = self.slot * 1000 + self._next_id
            if self.fail_first and not self.failed:
                self.failed = True
                raise TransientTransportError("boom")
            return SentMessage(message_id=sent_id, sent_utc="2026-12-19 10:00:00")
        finally:
            self.tracker.leave()
            with self._lock:
                self._busy = False

    def close(self) -> None:
        self.closed = True


def test_pool_routes_reader_operations_and_closes_everything():
    reader = FakeReader()
    senders = [FakeSender(1), FakeSender(2)]
    pool = SenderPoolTransport(reader=reader, senders=senders, send_delay=0.0)

    assert pool.download_document(-1001, 7, Path("/tmp/x.edz")) == 123
    assert pool.find_message_by_filename(DEST, "A.edz", limit=20) == 555
    batch = pool.scan_messages(-1001, min_message_id=5)
    assert batch.max_message_id == 6
    assert [c[0] for c in reader.calls] == ["download", "find", "scan"]

    result = pool.send_document(DEST, Path("/tmp/a.edz"), "A.edz", "cap")
    assert result.message_id in (1001, 2001)

    pool.close()
    assert reader.closed is True
    assert all(s.closed for s in senders)
    with pytest.raises(TransientTransportError):
        pool.send_document(DEST, Path("/tmp/b.edz"), "B.edz")


def test_pool_rejects_empty_sender_list():
    with pytest.raises(ValueError):
        SenderPoolTransport(reader=FakeReader(), senders=[])


def test_pool_sends_on_four_lanes_concurrently():
    tracker = Tracker()
    barrier = threading.Barrier(4)
    senders = [FakeSender(i, tracker=tracker, barrier=barrier) for i in range(1, 5)]
    pool = SenderPoolTransport(reader=FakeReader(), senders=senders, send_delay=0.0)
    results: list[SentMessage] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        res = pool.send_document(DEST, Path(f"/tmp/f{i}.edz"), f"f{i}.edz", f"cap-{i}")
        with lock:
            results.append(res)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
        assert not t.is_alive()

    assert len(results) == 4
    assert tracker.max_active == 4
    assert all(not s.concurrent_violation for s in senders)
    assert sorted(tracker.used) == [1, 2, 3, 4]
    assert all(count == 1 for count in tracker.used.values())
    sent_names = sorted(call[2] for s in senders for call in s.calls)
    assert sent_names == ["f0.edz", "f1.edz", "f2.edz", "f3.edz"]
    pool.close()


def test_pool_never_shares_one_sender_between_threads():
    tracker = Tracker()
    senders = [FakeSender(1, tracker=tracker, delay=0.01), FakeSender(2, tracker=tracker, delay=0.01)]
    pool = SenderPoolTransport(reader=FakeReader(), senders=senders, send_delay=0.0)
    results: list[SentMessage] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        res = pool.send_document(DEST, Path(f"/tmp/f{i}.edz"), f"f{i}.edz")
        with lock:
            results.append(res)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
        assert not t.is_alive()

    assert len(results) == 6
    assert tracker.max_active <= 2
    assert all(not s.concurrent_violation for s in senders)
    assert sum(tracker.used.values()) == 6
    pool.close()


def test_pool_releases_sender_after_error():
    sender = FakeSender(1, fail_first=True)
    pool = SenderPoolTransport(reader=FakeReader(), senders=[sender], send_delay=0.0)
    with pytest.raises(TransientTransportError):
        pool.send_document(DEST, Path("/tmp/a.edz"), "A.edz")
    result = pool.send_document(DEST, Path("/tmp/b.edz"), "B.edz")
    assert result.message_id == 1002
    assert [c[2] for c in sender.calls] == ["A.edz", "B.edz"]
    pool.close()


def test_pool_applies_send_delay_per_lane_and_processor_does_not_double_sleep():
    assert SenderPoolTransport.paces_sends is True
    sender = FakeSender(1)
    pool = SenderPoolTransport(reader=FakeReader(), senders=[sender], send_delay=0.03)
    started = time.monotonic()
    pool.send_document(DEST, Path("/tmp/a.edz"), "A.edz")
    pool.send_document(DEST, Path("/tmp/b.edz"), "B.edz")
    elapsed = time.monotonic() - started
    assert elapsed >= 0.06
    pool.close()


# ----------------------------------------------------------------------
# Environment wiring
# ----------------------------------------------------------------------
class StubTelethon:
    created: list["StubTelethon"] = []

    def __init__(self, *, api_id=None, api_hash=None, session_path=None, bot_token=None, label="sender"):
        self.label = label
        self.api_id = api_id
        self.api_hash = api_hash
        self.session_path = str(session_path)
        self.bot_token = bot_token
        self.closed = False
        StubTelethon.created.append(self)

    @classmethod
    def from_env(cls, *, session_path=None):
        return cls(session_path=session_path or "reader.session", label="reader")

    def close(self):
        self.closed = True


def _clear_tg_env(monkeypatch):
    for key in list(sender_pool.os.environ):
        if key.startswith("TG_"):
            monkeypatch.delenv(key, raising=False)


def test_build_transport_without_sender_count_returns_single_reader(monkeypatch):
    _clear_tg_env(monkeypatch)
    StubTelethon.created = []
    monkeypatch.setattr("edz_lite.telethon_transport.TelethonTransport", StubTelethon)
    transport = build_transport_from_env(include_senders=True)
    assert isinstance(transport, StubTelethon)
    assert transport.label == "reader"
    assert len(StubTelethon.created) == 1
    # Scans/lookups explicitly exclude senders.
    scan_transport = build_transport_from_env(include_senders=False)
    assert isinstance(scan_transport, StubTelethon)
    assert StubTelethon.created[-1].label == "reader"


def test_build_transport_with_senders_returns_pool(monkeypatch, tmp_path):
    _clear_tg_env(monkeypatch)
    StubTelethon.created = []
    monkeypatch.setattr("edz_lite.telethon_transport.TelethonTransport", StubTelethon)
    monkeypatch.setenv("TG_API_ID", "12345")
    monkeypatch.setenv("TG_API_HASH", "hash-abc")
    monkeypatch.setenv("TG_SENDER_COUNT", "2")
    sessions = []
    for slot in (1, 2):
        s = tmp_path / f"publisher-v2-{slot}.session"
        s.write_bytes(b"session")
        sessions.append(s)
        monkeypatch.setenv(f"TG_SENDER_{slot}_SESSION", str(s))
        monkeypatch.setenv(f"TG_SENDER_{slot}_TOKEN", f"{slot}00:secret-token-{slot}")

    transport = build_transport_from_env(send_delay=0.25, include_senders=True)
    assert isinstance(transport, SenderPoolTransport)
    assert transport.send_delay == 0.25
    assert transport.reader.label == "reader"
    assert [s.session_path for s in transport.senders] == [str(s) for s in sessions]
    assert [s.bot_token for s in transport.senders] == ["100:secret-token-1", "200:secret-token-2"]
    assert all(s.api_id == 12345 and s.api_hash == "hash-abc" for s in transport.senders)
    transport.close()
    assert transport.reader.closed is True
    assert all(s.closed for s in transport.senders)


def test_build_transport_closes_reader_when_sender_config_invalid(monkeypatch, tmp_path):
    _clear_tg_env(monkeypatch)
    StubTelethon.created = []
    monkeypatch.setattr("edz_lite.telethon_transport.TelethonTransport", StubTelethon)
    monkeypatch.setenv("TG_API_ID", "12345")
    monkeypatch.setenv("TG_API_HASH", "hash-abc")
    monkeypatch.setenv("TG_SENDER_COUNT", "1")
    s = tmp_path / "s.session"
    s.write_bytes(b"x")
    monkeypatch.setenv("TG_SENDER_1_SESSION", str(s))
    # Missing token must fail without leaking the reader client/thread.
    with pytest.raises(RuntimeError, match="TG_SENDER_1_TOKEN"):
        build_transport_from_env()
    assert len(StubTelethon.created) == 1
    assert StubTelethon.created[0].label == "reader"
    assert StubTelethon.created[0].closed is True

    # Missing session file must close both reader and any sender already built.
    StubTelethon.created = []
    monkeypatch.setenv("TG_SENDER_COUNT", "2")
    monkeypatch.setenv("TG_SENDER_1_SESSION", str(s))
    monkeypatch.setenv("TG_SENDER_1_TOKEN", "100:tok")
    monkeypatch.setenv("TG_SENDER_2_SESSION", str(tmp_path / "missing.session"))
    monkeypatch.setenv("TG_SENDER_2_TOKEN", "200:tok")
    with pytest.raises(RuntimeError, match="slot 2"):
        build_transport_from_env()
    assert [x.label for x in StubTelethon.created] == ["reader", "sender"]
    assert all(x.closed for x in StubTelethon.created)


def test_build_transport_sender_api_credentials_override_reader(monkeypatch, tmp_path):
    _clear_tg_env(monkeypatch)
    StubTelethon.created = []
    monkeypatch.setattr("edz_lite.telethon_transport.TelethonTransport", StubTelethon)
    monkeypatch.setenv("TG_API_ID", "111")
    monkeypatch.setenv("TG_API_HASH", "reader-hash")
    monkeypatch.setenv("TG_SENDER_API_ID", "222")
    monkeypatch.setenv("TG_SENDER_API_HASH", "sender-hash")
    monkeypatch.setenv("TG_SENDER_COUNT", "1")
    s = tmp_path / "bot.session"
    s.write_bytes(b"x")
    monkeypatch.setenv("TG_SENDER_1_SESSION", str(s))
    monkeypatch.setenv("TG_SENDER_1_TOKEN", "100:token")

    transport = build_transport_from_env()
    assert isinstance(transport, SenderPoolTransport)
    sender = transport.senders[0]
    assert sender.api_id == 222 and sender.api_hash == "sender-hash"
    transport.close()


def test_sender_specs_env_parsing_errors(monkeypatch, tmp_path):
    _clear_tg_env(monkeypatch)
    monkeypatch.setenv("TG_SENDER_COUNT", "abc")
    with pytest.raises(RuntimeError, match="số nguyên"):
        sender_pool._sender_specs_from_env()
    monkeypatch.setenv("TG_SENDER_COUNT", "1")
    with pytest.raises(RuntimeError, match="TG_SENDER_1_SESSION"):
        sender_pool._sender_specs_from_env()
    monkeypatch.setenv("TG_SENDER_1_SESSION", str(tmp_path / "x.session"))
    with pytest.raises(RuntimeError, match="TG_SENDER_1_TOKEN"):
        sender_pool._sender_specs_from_env()
    monkeypatch.setenv("TG_SENDER_1_TOKEN", "100:tok")
    assert sender_pool._sender_specs_from_env() == [
        (str(tmp_path / "x.session"), "100:tok")
    ]
    monkeypatch.setenv("TG_SENDER_COUNT", "0")
    assert sender_pool._sender_specs_from_env() == []
