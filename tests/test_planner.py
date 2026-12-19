from __future__ import annotations

import pytest

from edz_lite import constants as C
from edz_lite import db as dbm
from edz_lite import planner
from edz_lite_helpers import (
    insert_downloads,
    make_download,
    open_db,
)


def test_derive_set_name_from_column_or_filename():
    assert planner.derive_set_name("Foo.7z.001", "Foo.7z") == "Foo.7z"
    assert planner.derive_set_name("Foo.7z.001", "") == "Foo.7z"
    assert planner.derive_set_name("Foo.7Z.010", None) == "Foo.7Z"
    assert planner.derive_set_name("Other.7z", "") == "Other.7z"


def test_parse_part_number_from_column_or_suffix():
    assert planner.parse_part_number("001", "x.7z.001") == 1
    assert planner.parse_part_number(" 12 ", "x.7z.012") == 12
    assert planner.parse_part_number("", "Foo.7z.003") == 3
    assert planner.parse_part_number("abc", "Foo.7z.005") == 5
    assert planner.parse_part_number("", "Foo.7z") is None


def test_analyze_set_parts_complete_missing_duplicate_unparsable():
    complete = planner.analyze_set_parts([(1, 10), (2, 11), (3, 12)])
    assert complete == {
        "complete": True, "missing": [], "duplicates": [], "unparsable": [], "expected": 3,
    }
    missing = planner.analyze_set_parts([(1, 10), (3, 12)])
    assert missing["complete"] is False
    assert missing["missing"] == [2]
    duplicate = planner.analyze_set_parts([(1, 10), (1, 11), (2, 12)])
    assert duplicate["complete"] is False
    assert duplicate["duplicates"] == [1]
    unparsable = planner.analyze_set_parts([(None, 10), (1, 11)])
    assert unparsable["complete"] is False
    assert unparsable["unparsable"] == [10]
    assert planner.analyze_set_parts([])["complete"] is True


def test_build_units_groups_multipart_and_skips_other_and_oversized(tmp_path):
    conn = open_db(tmp_path)
    rows = [
        make_download(1, C.KIND_7Z_SINGLE, "B&R.7z", message_id=1753),
        make_download(2, C.KIND_EDZ, "Single.edz", message_id=2),
        make_download(3, C.KIND_EDZ, "Notes.txt", message_id=3),  # wrong kind on purpose
        make_download(4, C.KIND_OTHER, "random.txt", message_id=4),
        make_download(5, C.KIND_7Z_MULTI, "Set.7z.002", set_name="Set.7z", part="002", message_id=6),
        make_download(6, C.KIND_7Z_MULTI, "Set.7z.001", set_name="Set.7z", part="001", message_id=5),
        make_download(7, C.KIND_7Z_MULTI, "LS Electric.7z.001", set_name="LS Electric.7z", part="001", message_id=7),
        make_download(8, C.KIND_7Z_MULTI, "LS Electric.7z.002", set_name="ls electric.7Z", part="002", message_id=8),
    ]
    insert_downloads(conn, rows)
    summary = planner.build_units(conn)
    assert summary["inserted_units"] == 6  # rows 5-6 and 7-8 merge into two sets
    units = {
        r["unit_key"]: r for r in conn.execute("SELECT * FROM units ORDER BY unit_order")
    }
    assert list(units) == [
        "row:1", "row:2", "row:3", "row:4", "set:set.7z", "set:ls electric.7z",
    ]
    assert units["row:1"]["kind"] == C.KIND_7Z_SINGLE
    assert units["row:1"]["status"] == C.UNIT_PENDING
    assert units["row:3"]["kind"] == C.KIND_EDZ
    assert units["row:3"]["status"] == C.UNIT_PENDING
    assert units["row:4"]["status"] == C.UNIT_SKIPPED
    assert units["row:4"]["skip_reason"] == C.SKIP_UNSUPPORTED
    assert units["set:set.7z"]["unit_order"] == 5
    assert units["set:set.7z"]["source_name"] == "Set.7z"
    assert units["set:ls electric.7z"]["status"] == C.UNIT_SKIPPED
    assert units["set:ls electric.7z"]["skip_reason"] == C.SKIP_OVERSIZED
    # Members of the multipart set ordered by part number, not row order.
    members = planner.unit_members(conn, "set:set.7z")
    assert [m["stt"] for m in members] == [6, 5]
    assert [m["part"] for m in members] == ["001", "002"]
    analysis = planner.unit_set_analysis(conn, "set:set.7z")
    assert analysis["complete"] is True
    conn.close()


def test_build_units_is_idempotent_and_preserves_progress(tmp_path):
    conn = open_db(tmp_path)
    insert_downloads(conn, [
        make_download(1, C.KIND_EDZ, "a.edz"),
        make_download(2, C.KIND_EDZ, "b.edz"),
    ])
    first = planner.build_units(conn)
    assert first["inserted_units"] == 2
    with dbm.transaction(conn):
        conn.execute(
            "UPDATE units SET status=?, attempts=3, last_error='x' WHERE unit_key='row:1'",
            (C.UNIT_DONE,),
        )
    second = planner.build_units(conn)
    assert second["inserted_units"] == 0
    assert second["existing_units"] == 2
    assert second["members_added"] == 0
    row = conn.execute("SELECT * FROM units WHERE unit_key='row:1'").fetchone()
    assert row["status"] == C.UNIT_DONE
    assert row["attempts"] == 3
    conn.close()


def test_build_units_appends_new_rows_without_touching_old_units(tmp_path):
    conn = open_db(tmp_path)
    insert_downloads(conn, [make_download(1, C.KIND_EDZ, "a.edz")])
    planner.build_units(conn)
    with dbm.transaction(conn):
        conn.execute("UPDATE units SET status='done' WHERE unit_key='row:1'")
    insert_downloads(conn, [make_download(5, C.KIND_EDZ, "b.edz"), make_download(6, C.KIND_EDZ, "c.edz")])
    summary = planner.build_units(conn)
    assert summary["inserted_units"] == 2
    keys = [r["unit_key"] for r in conn.execute("SELECT unit_key FROM units ORDER BY unit_order")]
    assert keys == ["row:1", "row:5", "row:6"]
    conn.close()


def test_first_open_unit_respects_strict_order_and_skips_terminals(tmp_path):
    conn = open_db(tmp_path)
    insert_downloads(conn, [
        make_download(1, C.KIND_OTHER, "x.txt"),
        make_download(2, C.KIND_EDZ, "a.edz"),
        make_download(3, C.KIND_EDZ, "b.edz"),
    ])
    planner.build_units(conn)
    unit = planner.first_open_unit(conn)
    assert unit["unit_key"] == "row:2"
    with dbm.transaction(conn):
        conn.execute("UPDATE units SET status=? WHERE unit_key='row:2'", (C.UNIT_PAUSED,))
    assert planner.first_open_unit(conn)["unit_key"] == "row:2"
    with dbm.transaction(conn):
        conn.execute("UPDATE units SET status=? WHERE unit_key='row:2'", (C.UNIT_DONE,))
    assert planner.first_open_unit(conn)["unit_key"] == "row:3"
    with dbm.transaction(conn):
        conn.execute("UPDATE units SET status=? WHERE unit_key='row:3'", (C.UNIT_DONE,))
    assert planner.first_open_unit(conn) is None
    conn.close()


def test_preview_queue_reports_set_check(tmp_path):
    conn = open_db(tmp_path)
    insert_downloads(conn, [
        make_download(1, C.KIND_7Z_MULTI, "Set.7z.001", set_name="Set.7z", part="001"),
        make_download(2, C.KIND_7Z_MULTI, "Set.7z.003", set_name="Set.7z", part="003"),
        make_download(3, C.KIND_EDZ, "a.edz"),
    ])
    planner.build_units(conn)
    items = planner.preview_queue(conn, limit=5)
    assert [i["unit_key"] for i in items] == ["set:set.7z", "row:3"]
    assert items[0]["set_check"]["missing"] == [2]
    assert items[0]["member_count"] == 2
    assert items[0]["total_bytes"] == 2000
    assert items[1]["member_count"] == 1
    conn.close()


def test_reset_paused_units(tmp_path):
    conn = open_db(tmp_path)
    insert_downloads(conn, [
        make_download(1, C.KIND_EDZ, "a.edz"),
        make_download(2, C.KIND_EDZ, "b.edz"),
        make_download(3, C.KIND_EDZ, "c.edz"),
    ])
    planner.build_units(conn)
    with dbm.transaction(conn):
        conn.execute(
            "UPDATE units SET status='paused', attempts=5, last_error='net', next_attempt_at=123 "
            "WHERE unit_key IN ('row:1','row:2')"
        )
        conn.execute("UPDATE units SET status='done' WHERE unit_key='row:3'")
    count = planner.reset_paused_units(conn)
    assert count == 2
    rows = {r["unit_key"]: r for r in conn.execute("SELECT * FROM units")}
    assert rows["row:1"]["status"] == C.UNIT_PENDING
    assert rows["row:1"]["attempts"] == 0
    assert rows["row:1"]["last_error"] is None
    assert rows["row:1"]["next_attempt_at"] is None
    assert rows["row:3"]["status"] == C.UNIT_DONE
    conn.close()


def test_queue_summary_counts(tmp_path):
    conn = open_db(tmp_path)
    insert_downloads(conn, [
        make_download(1, C.KIND_EDZ, "a.edz"),
        make_download(2, C.KIND_OTHER, "b.txt"),
        make_download(3, C.KIND_7Z_MULTI, "Mitsubishi.7z.001", set_name="Mitsubishi.7z", part="001"),
    ])
    planner.build_units(conn)
    summary = planner.queue_summary(conn)
    assert summary["total_units"] == 3
    assert summary["by_status"] == {"pending": 1, "skipped": 2}
    assert summary["skipped_by_reason"] == {
        C.SKIP_UNSUPPORTED: 1,
        C.SKIP_OVERSIZED: 1,
    }
