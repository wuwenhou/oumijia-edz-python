from __future__ import annotations

import sqlite3

import pytest

from edz_lite import constants as C
from edz_lite import db as dbm
from edz_lite_helpers import (
    FIXED_NOW_TS,
    insert_downloads,
    insert_uploads,
    make_download,
    make_error,
    make_upload,
)


def open_tmp_db(tmp_path):
    db_path = tmp_path / "test.sqlite3"
    conn = dbm.open_store(db_path)
    return conn, db_path


def test_schema_creates_public_and_internal_tables(tmp_path):
    conn, _ = open_tmp_db(tmp_path)
    tables = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    expected = {
        "downloads", "uploads", "errors",
        "meta", "upload_keys", "duplicate_parts", "units", "unit_members",
        "origin_items", "output_parts", "error_links", "scan_state", "events",
        "notifications",
    }
    assert expected <= tables
    assert conn.execute("PRAGMA user_version").fetchone()[0] == C.SCHEMA_VERSION
    conn.close()


def test_notifications_table_is_internal_outbox_with_unique_event_key(tmp_path):
    conn, _ = open_tmp_db(tmp_path)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(notifications)")}
    assert {
        "event_key", "category", "severity", "unit_key", "subject", "body",
        "state", "attempts", "next_attempt_at", "last_error", "created_at",
        "updated_at", "sent_at", "sent_message_id",
    } <= columns
    with dbm.transaction(conn):
        conn.execute(
            "INSERT INTO notifications(event_key, category, severity, subject, body, "
            "created_at, updated_at) VALUES('k', 'errors', 'warning', 's', 'b', 'now', 'now')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        with dbm.transaction(conn):
            conn.execute(
                "INSERT INTO notifications(event_key, category, severity, subject, body, "
                "created_at, updated_at) VALUES('k', 'errors', 'warning', 's', 'b', 'now', 'now')"
            )
    # The public row counts and max STT helpers ignore the internal table.
    assert dbm.table_counts(conn) == {"downloads": 0, "uploads": 0, "errors": 0}
    conn.close()


def test_downloads_blank_text_stored_as_empty_string(tmp_path):
    conn, _ = open_tmp_db(tmp_path)
    insert_downloads(conn, [make_download(1, C.KIND_EDZ, "a.edz", size_bytes=123)])
    row = conn.execute("SELECT * FROM downloads WHERE stt=1").fetchone()
    assert row["set_name"] == ""
    assert row["part"] == ""
    assert row["note"] == ""
    assert row["size_gb"] == pytest.approx(123 / 1e9)
    conn.close()


def test_uploads_note_nullable_and_duplicates_allowed(tmp_path):
    conn, _ = open_tmp_db(tmp_path)
    insert_uploads(conn, [
        make_upload(1, "Same.edz", note=None),
        make_upload(2, "Same.edz", note="second"),
        make_upload(3, "other.edz", note=""),
    ])
    rows = conn.execute("SELECT stt, file_name, note FROM uploads ORDER BY stt").fetchall()
    assert [r["file_name"] for r in rows] == ["Same.edz", "Same.edz", "other.edz"]
    assert rows[0]["note"] is None
    assert rows[1]["note"] == "second"
    assert rows[2]["note"] == ""
    conn.close()


def test_uploads_chat_message_id_is_unique(tmp_path):
    conn, _ = open_tmp_db(tmp_path)
    insert_uploads(conn, [make_upload(1, "a.edz", message_id=50)])
    with pytest.raises(sqlite3.IntegrityError):
        insert_uploads(conn, [make_upload(2, "b.edz", message_id=50)])
    conn.close()


def test_insert_upload_appends_stt_and_updates_upload_keys(tmp_path):
    conn, _ = open_tmp_db(tmp_path)
    insert_uploads(conn, [
        make_upload(1, "A.edz", message_id=10),
        make_upload(2, "B.edz", message_id=11),
        make_upload(3, "a.EDZ", message_id=12),
    ])
    # 2 distinct normalized names: a.edz (2 rows), b.edz (1 row)
    keys = {
        r["name_norm"]: (r["first_upload_stt"], r["occurrences"])
        for r in conn.execute("SELECT * FROM upload_keys")
    }
    assert keys == {"a.edz": (1, 2), "b.edz": (2, 1)}
    with dbm.transaction(conn):
        stt = dbm.insert_upload(
            conn, file_name="C.edz", kind=C.KIND_EDZ, size_bytes=1234,
            sent_utc="2026-12-19 10:00:00", sent_vn="2026-12-19 17:00:00",
            message_id=900001, chat_id=C.DEST_CHAT_ID, note="Nguồn: X",
        )
    assert stt == 4
    row = conn.execute("SELECT * FROM uploads WHERE stt=4").fetchone()
    assert row["legacy_status"] == C.UPLOAD_STATUS_ACK
    assert row["size_gb"] == pytest.approx(1234 / 1e9)
    assert row["note"] == "Nguồn: X"
    assert dbm.is_name_uploaded(conn, "some/dir/c.EDZ") is True
    assert dbm.is_name_uploaded(conn, "missing.edz") is False
    conn.close()


def test_insert_upload_duplicate_name_increments_occurrences(tmp_path):
    conn, _ = open_tmp_db(tmp_path)
    with dbm.transaction(conn):
        dbm.insert_upload(
            conn, file_name="dup.edz", kind=C.KIND_EDZ, size_bytes=1,
            sent_utc="2026-12-19 10:00:00", sent_vn="2026-12-19 17:00:00",
            message_id=1, chat_id=C.DEST_CHAT_ID,
        )
    with dbm.transaction(conn):
        dbm.insert_upload(
            conn, file_name="DUP.EDZ", kind=C.KIND_EDZ, size_bytes=1,
            sent_utc="2026-12-19 10:00:00", sent_vn="2026-12-19 17:00:00",
            message_id=2, chat_id=C.DEST_CHAT_ID,
        )
    row = conn.execute("SELECT * FROM upload_keys").fetchone()
    assert row["name_norm"] == "dup.edz"
    assert row["first_upload_stt"] == 1
    assert row["occurrences"] == 2
    conn.close()


def test_insert_error_autoincrements_stt(tmp_path):
    conn, _ = open_tmp_db(tmp_path)
    with dbm.transaction(conn):
        first = dbm.insert_error(
            conn, error_group=C.ERR_GROUP_CORRUPT, file_part="bad.edz",
            source_file="src.edz", message_id=5, reason="broken",
            status=C.ERR_STATUS_PART_DELETED, occurred_utc="2026-12-19 10:00:00",
            note="Nguồn: src.edz",
        )
        second = dbm.insert_error(
            conn, error_group=C.ERR_GROUP_NO_EDZ, file_part="empty.7z",
            source_file="empty.7z", message_id=None, reason="no edz",
            status=C.ERR_STATUS_PART_DELETED,
        )
    assert (first, second) == (1, 2)
    rows = conn.execute("SELECT * FROM errors ORDER BY stt").fetchall()
    assert rows[0]["occurred_utc"] == "2026-12-19 10:00:00"
    assert rows[1]["message_id"] is None
    assert dbm.max_stt(conn, "errors") == 2
    conn.close()


def test_transaction_rolls_back_on_error(tmp_path):
    conn, _ = open_tmp_db(tmp_path)
    with pytest.raises(RuntimeError):
        with dbm.transaction(conn):
            dbm.meta_set(conn, "k", "v")
            raise RuntimeError("boom")
    assert dbm.meta_get(conn, "k") is None
    assert conn.in_transaction is False
    with pytest.raises(RuntimeError):
        with dbm.transaction(conn):
            with dbm.transaction(conn):
                pass
    conn.close()


def test_rebuild_upload_keys_replaces_old_index(tmp_path):
    conn, _ = open_tmp_db(tmp_path)
    insert_uploads(conn, [make_upload(1, "one.edz", message_id=1)])
    with dbm.transaction(conn):
        dbm.rebuild_upload_keys(conn)
    keys = [r["name_norm"] for r in conn.execute("SELECT * FROM upload_keys")]
    assert keys == ["one.edz"]
    conn.close()


def test_seed_scan_state_uses_max_message_id_per_chat_and_is_idempotent(tmp_path):
    conn, _ = open_tmp_db(tmp_path)
    rows = [
        make_download(1, C.KIND_EDZ, "a.edz", message_id=10, chat_id=C.SOURCE_CHANNELS[0]["chat_id"]),
        make_download(2, C.KIND_EDZ, "b.edz", message_id=25, chat_id=C.SOURCE_CHANNELS[0]["chat_id"]),
        make_download(3, C.KIND_EDZ, "c.edz", message_id=7, chat_id=C.SOURCE_CHANNELS[1]["chat_id"]),
    ]
    insert_downloads(conn, rows)
    with dbm.transaction(conn):
        dbm.seed_scan_state(conn, next_scan_at=1234.5)
        dbm.seed_scan_state(conn, next_scan_at=9999.0)
    states = {r["chat_id"]: r for r in conn.execute("SELECT * FROM scan_state")}
    assert set(states) == {int(ch["chat_id"]) for ch in C.SOURCE_CHANNELS}
    assert states[C.SOURCE_CHANNELS[0]["chat_id"]]["last_message_id"] == 25
    assert states[C.SOURCE_CHANNELS[1]["chat_id"]]["last_message_id"] == 7
    assert states[C.SOURCE_CHANNELS[2]["chat_id"]]["last_message_id"] == 0
    # second seed must not overwrite existing cursors
    assert states[C.SOURCE_CHANNELS[0]["chat_id"]]["next_scan_at"] == 1234.5
    assert states[C.SOURCE_CHANNELS[0]["chat_id"]]["last_scan_status"] == "seeded"
    conn.close()


def test_connect_readonly_rejects_writes(tmp_path):
    conn, db_path = open_tmp_db(tmp_path)
    insert_downloads(conn, [make_download(1, C.KIND_EDZ, "a.edz")])
    conn.close()
    ro = dbm.open_store(db_path, readonly=True)
    assert ro.execute("SELECT COUNT(*) FROM downloads").fetchone()[0] == 1
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("DELETE FROM downloads")
    ro.close()


def test_open_store_without_create_requires_existing(tmp_path):
    with pytest.raises(FileNotFoundError):
        dbm.open_store(tmp_path / "missing.sqlite3", create=False)


def test_utc_formatting():
    assert dbm.utc_now_str(0) == "1970-01-01 00:00:00"
    assert dbm.utc_now_str(FIXED_NOW_TS) == "2026-12-19 10:00:00"


def test_record_duplicate_normalizes_resolves_upload_and_is_idempotent(tmp_path):
    conn, _ = open_tmp_db(tmp_path)
    insert_uploads(conn, [
        make_upload(1, "Dir/PartA.edz", message_id=77),
        make_upload(2, "other.edz", message_id=78),
    ])
    with dbm.transaction(conn):
        first_id = dbm.record_duplicate(
            conn,
            unit_key="row:5",
            part_name="sub/PARTA.EDZ",
            source_file="Bundle.edz",
            size_bytes=123,
            detected_at="2026-12-19 10:00:00",
        )
        second_id = dbm.record_duplicate(
            conn,
            unit_key="row:5",
            part_name="PartA.edz",
            source_file="Bundle.edz",
            size_bytes=123,
            detected_at="2026-12-19 11:00:00",
        )
    assert first_id == second_id > 0
    rows = conn.execute("SELECT * FROM duplicate_parts").fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert row["unit_key"] == "row:5"
    assert row["part_name"] == "sub/PARTA.EDZ"
    assert row["part_name_norm"] == "parta.edz"
    assert row["source_file"] == "Bundle.edz"
    assert row["size_bytes"] == 123
    assert row["matched_upload_stt"] == 1
    assert row["matched_message_id"] == 77
    assert row["detected_at"] == "2026-12-19 10:00:00"
    # Uploads/Errors are untouched by the audit table.
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    conn.close()


def test_init_schema_backfills_existing_duplicate_parts_idempotently(tmp_path):
    conn, db_path = open_tmp_db(tmp_path)
    insert_uploads(conn, [make_upload(3, "Old.edz", message_id=99)])
    with dbm.transaction(conn):
        conn.execute(
            "INSERT INTO output_parts(unit_key, origin_key, origin_member, part_name, "
            "part_name_norm, source_file, local_path, size_bytes, sha256, status, "
            "updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                "row:7", "o000", "", "OLD.edz", "old.edz", "Pack.7z",
                "/tmp/old.edz", 555, "", C.PART_DUPLICATE, "2026-12-18 09:00:00",
            ),
        )
        conn.execute("DELETE FROM duplicate_parts")
    assert conn.execute("SELECT COUNT(*) FROM duplicate_parts").fetchone()[0] == 0
    conn.close()

    # Re-opening runs the additive migration + idempotent backfill.
    conn2 = dbm.open_store(db_path)
    rows = conn2.execute("SELECT * FROM duplicate_parts").fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert row["unit_key"] == "row:7"
    assert row["part_name"] == "OLD.edz"
    assert row["part_name_norm"] == "old.edz"
    assert row["source_file"] == "Pack.7z"
    assert row["size_bytes"] == 555
    assert row["matched_upload_stt"] == 3
    assert row["matched_message_id"] == 99
    assert row["detected_at"] == "2026-12-18 09:00:00"
    conn2.close()

    conn3 = dbm.open_store(db_path)
    assert conn3.execute("SELECT COUNT(*) FROM duplicate_parts").fetchone()[0] == 1
    conn3.close()
