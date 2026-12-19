from __future__ import annotations

from datetime import datetime, timezone

from edz_lite import constants as C
from edz_lite import db as dbm
from edz_lite import planner, scanner
from edz_lite.transport import FakeTransport, ScanBatch, ScanMessage, TransientTransportError
from edz_lite_helpers import (
    FIXED_NOW_TS,
    insert_downloads,
    make_download,
    open_db,
)


def test_classify_kind():
    assert scanner.classify_kind("Foo.7z.001") == {
        "file_name": "Foo.7z.001", "kind": C.KIND_7Z_MULTI, "set_name": "Foo.7z", "part": "001",
    }
    assert scanner.classify_kind("dir/Foo.7Z.0123")["part"] == "0123"
    assert scanner.classify_kind("Foo.7z.0123")["set_name"] == "Foo.7z"
    assert scanner.classify_kind("Foo.7Z.0123")["set_name"] == "Foo.7Z"
    assert scanner.classify_kind("Bar.7z") == {
        "file_name": "Bar.7z", "kind": C.KIND_7Z_SINGLE, "set_name": "", "part": "",
    }
    assert scanner.classify_kind("baz.EDZ")["kind"] == C.KIND_EDZ
    assert scanner.classify_kind("readme.txt")["kind"] == C.KIND_OTHER
    assert scanner.classify_kind("Foo.7z.01")["kind"] == C.KIND_OTHER
    assert scanner.classify_kind("a/b/c.edz")["file_name"] == "c.edz"


def test_next_month_start_ts():
    dec = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc).timestamp()
    assert scanner.next_month_start_ts(dec) == datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp()
    jan = datetime(2026, 1, 31, 23, 59, 0, tzinfo=timezone.utc).timestamp()
    assert scanner.next_month_start_ts(jan) == datetime(2026, 2, 1, tzinfo=timezone.utc).timestamp()


def test_append_scan_messages_continues_stt_and_skips_duplicates(tmp_path):
    conn = open_db(tmp_path)
    chat = -1001188194766
    chat2 = -1004306762566
    insert_downloads(conn, [
        make_download(5, C.KIND_EDZ, "old.edz", message_id=12, chat_id=chat,
                      source_group="Eplan Database 💾", source_link="https://t.me/eplan_base_edz"),
    ])
    with dbm.transaction(conn):
        dbm.seed_scan_state(conn)
    batch = ScanBatch(
        messages=[
            ScanMessage(14, "Doc.EDZ", 500, "2026-12-19 11:00:00"),
            ScanMessage(11, "New.7z.001", 2_000_000_000, "2026-12-19 10:00:00"),
            ScanMessage(12, "old.edz", 100, "2026-12-01 10:00:00"),
            ScanMessage(13, None, 0, "2026-12-19 10:30:00"),
        ],
        max_message_id=15,
    )
    outcome = scanner.append_scan_messages(
        conn, chat_id=chat, source_group="Eplan Database 💾",
        source_link="https://t.me/eplan_base_edz", batch=batch, now_ts=FIXED_NOW_TS,
    )
    assert outcome["inserted_count"] == 2
    assert outcome["skipped_existing"] == 1
    assert outcome["skipped_no_file"] == 1
    assert outcome["cursor"] == 15
    rows = conn.execute("SELECT * FROM downloads ORDER BY stt").fetchall()
    assert [r["stt"] for r in rows] == [5, 6, 7]
    new_multi = rows[1]
    assert new_multi["file_name"] == "New.7z.001"
    assert new_multi["kind"] == C.KIND_7Z_MULTI
    assert new_multi["set_name"] == "New.7z"
    assert new_multi["part"] == "001"
    assert new_multi["size_gb"] == 2.0
    assert new_multi["sent_utc"] == "2026-12-19 10:00:00"
    assert new_multi["sent_vn"] == "2026-12-19 17:00:00"
    assert new_multi["chat_id"] == chat and new_multi["message_id"] == 11
    assert new_multi["note"] == ""
    doc = rows[2]
    assert doc["kind"] == C.KIND_EDZ and doc["set_name"] == "" and doc["part"] == ""
    assert doc["sent_vn"] == "2026-12-19 18:00:00"
    state = conn.execute("SELECT * FROM scan_state WHERE chat_id=?", (chat,)).fetchone()
    assert state["last_message_id"] == 15
    assert state["last_scan_status"] == "ok"
    assert state["next_scan_at"] == scanner.next_month_start_ts(FIXED_NOW_TS)
    # Re-scanning the same batch is a no-op for rows.
    again = scanner.append_scan_messages(
        conn, chat_id=chat, source_group="Eplan Database 💾",
        source_link="https://t.me/eplan_base_edz", batch=batch, now_ts=FIXED_NOW_TS + 60,
    )
    assert again["inserted_count"] == 0
    assert again["skipped_existing"] == 3
    assert conn.execute("SELECT COUNT(*) FROM downloads").fetchone()[0] == 3
    # Other chat still has its seeded empty cursor.
    state2 = conn.execute("SELECT * FROM scan_state WHERE chat_id=?", (chat2,)).fetchone()
    assert state2["last_message_id"] == 0
    conn.close()


def test_run_scan_fetches_all_three_chats_and_builds_units(tmp_path):
    conn = open_db(tmp_path)
    chat_a = C.SOURCE_CHANNELS[0]["chat_id"]
    chat_b = C.SOURCE_CHANNELS[1]["chat_id"]
    chat_c = C.SOURCE_CHANNELS[2]["chat_id"]
    insert_downloads(conn, [
        make_download(1, C.KIND_EDZ, "a1.edz", message_id=9, chat_id=chat_a,
                      source_group=C.SOURCE_CHANNELS[0]["source_group"],
                      source_link=C.SOURCE_CHANNELS[0]["source_link"]),
        make_download(2, C.KIND_EDZ, "a2.edz", message_id=10, chat_id=chat_a,
                      source_group=C.SOURCE_CHANNELS[0]["source_group"],
                      source_link=C.SOURCE_CHANNELS[0]["source_link"]),
        make_download(3, C.KIND_EDZ, "b1.edz", message_id=20, chat_id=chat_b,
                      source_group=C.SOURCE_CHANNELS[1]["source_group"],
                      source_link=C.SOURCE_CHANNELS[1]["source_link"]),
    ])
    transport = FakeTransport(scan_data={
        chat_a: [
            ScanMessage(11, "A-new.edz", 100, "2026-12-19 10:00:00"),
            ScanMessage(12, "A-new.7z", 200, "2026-12-19 10:05:00"),
        ],
        chat_b: [
            ScanMessage(21, "B-set.7z.001", 300, "2026-12-19 10:10:00"),
            ScanMessage(22, "B-set.7z.002", 400, "2026-12-19 10:11:00"),
        ],
        chat_c: [
            ScanMessage(1, "C-first.EDZ", 500, "2026-12-19 10:12:00"),
            ScanMessage(2, "ignore.txt", 10, "2026-12-19 10:13:00"),
            ScanMessage(3, None, 0, "2026-12-19 10:14:00"),
        ],
        # message at or below cursor must be ignored by the transport
    })
    # Inject an old message into scan_data to prove cursor filtering.
    transport.scan_data[chat_a].insert(0, ScanMessage(5, "ancient.edz", 1, "2026-01-01 00:00:00"))
    report = scanner.run_scan(conn, transport, now_fn=lambda: FIXED_NOW_TS)
    assert report["appended"] == 6
    assert report["chats"][str(chat_a)]["inserted"] == 2
    assert report["chats"][str(chat_b)]["inserted"] == 2
    assert report["chats"][str(chat_c)]["inserted"] == 2
    assert report["chats"][str(chat_c)]["skipped_no_file"] == 1
    assert transport.scan_calls == [(chat_a, 10), (chat_b, 20), (chat_c, 0)]

    rows = conn.execute("SELECT * FROM downloads ORDER BY stt").fetchall()
    assert [r["stt"] for r in rows] == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    assert [r["file_name"] for r in rows[3:]] == [
        "A-new.edz", "A-new.7z", "B-set.7z.001", "B-set.7z.002", "C-first.EDZ", "ignore.txt",
    ]
    assert all(r["note"] == "" for r in rows[3:])
    assert rows[7]["chat_id"] == chat_c and rows[7]["source_group"] == C.SOURCE_CHANNELS[2]["source_group"]

    units = {r["unit_key"]: r for r in conn.execute("SELECT * FROM units")}
    assert "set:b-set.7z" in units
    assert units["set:b-set.7z"]["unit_order"] == 6
    assert units["row:9"]["status"] == C.UNIT_SKIPPED
    assert units["row:9"]["skip_reason"] == C.SKIP_UNSUPPORTED
    assert conn.execute("SELECT last_message_id FROM scan_state WHERE chat_id=?", (chat_a,)).fetchone()[0] == 12
    assert conn.execute("SELECT last_message_id FROM scan_state WHERE chat_id=?", (chat_c,)).fetchone()[0] == 3
    conn.close()


def test_run_scan_transient_failure_keeps_cursor_and_continues_other_chats(tmp_path):
    conn = open_db(tmp_path)
    chat_a = C.SOURCE_CHANNELS[0]["chat_id"]
    chat_b = C.SOURCE_CHANNELS[1]["chat_id"]
    chat_c = C.SOURCE_CHANNELS[2]["chat_id"]
    with dbm.transaction(conn):
        dbm.seed_scan_state(conn)
    transport = FakeTransport(scan_data={
        chat_a: [ScanMessage(1, "a.edz", 1, "2026-12-19 10:00:00")],
        chat_b: [ScanMessage(2, "b.edz", 1, "2026-12-19 10:00:00")],
        chat_c: [ScanMessage(3, "c.edz", 1, "2026-12-19 10:00:00")],
    })
    transport.scan_failures[chat_b] = TransientTransportError("FloodWait", retry_after=10)
    report = scanner.run_scan(conn, transport, now_fn=lambda: FIXED_NOW_TS)
    assert report["chats"][str(chat_a)]["status"] == "ok"
    assert report["chats"][str(chat_b)]["status"] == "transient_error"
    assert report["chats"][str(chat_c)]["status"] == "ok"
    assert report["appended"] == 2
    states = {r["chat_id"]: r for r in conn.execute("SELECT * FROM scan_state")}
    assert states[chat_b]["last_message_id"] == 0
    assert states[chat_b]["last_scan_status"].startswith("transient:")
    assert states[chat_a]["last_message_id"] == 1
    # chat_b has no rows -> no unit; build_units still called
    units = {r["unit_key"] for r in conn.execute("SELECT unit_key FROM units")}
    assert units == {"row:1", "row:2"}
    conn.close()


def test_scan_due_chats_flags(tmp_path):
    conn = open_db(tmp_path)
    with dbm.transaction(conn):
        dbm.seed_scan_state(conn, next_scan_at=FIXED_NOW_TS + 100)
    due = scanner.scan_due_chats(conn, FIXED_NOW_TS)
    assert all(item["due"] is False for item in due)
    assert len(due) == 3
    with dbm.transaction(conn):
        conn.execute("UPDATE scan_state SET next_scan_at=? WHERE chat_id=?",
                     (FIXED_NOW_TS - 1, C.SOURCE_CHANNELS[0]["chat_id"]))
        conn.execute("UPDATE scan_state SET next_scan_at=NULL WHERE chat_id=?",
                     (C.SOURCE_CHANNELS[1]["chat_id"],))
    due = {item["chat_id"]: item["due"] for item in scanner.scan_due_chats(conn, FIXED_NOW_TS)}
    assert due[C.SOURCE_CHANNELS[0]["chat_id"]] is True
    assert due[C.SOURCE_CHANNELS[1]["chat_id"]] is True
    assert due[C.SOURCE_CHANNELS[2]["chat_id"]] is False
    conn.close()
