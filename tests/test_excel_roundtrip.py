from __future__ import annotations

import os

import pytest
from openpyxl import load_workbook

from edz_lite import constants as C
from edz_lite import db as dbm
from edz_lite import excel
from edz_lite_helpers import (
    insert_downloads,
    insert_uploads,
    make_download,
    make_error,
    make_upload,
    make_workbook,
    open_db,
)


def sample_rows():
    downloads = [
        make_download(
            1, C.KIND_7Z_SINGLE, "B&R.7z", size_bytes=183315398, message_id=1753,
            chat_id=-1001188194766, source_group="Eplan Database 💾",
            source_link="https://t.me/eplan_base_edz", note="",
        ),
        make_download(
            2, C.KIND_EDZ, "Café.edz", size_bytes=1000, message_id=1870,
            chat_id=-1001188194766, source_group="Eplan Database 💾",
            source_link="https://t.me/eplan_base_edz", note="Trùng tên trong nhóm: 2 lần",
        ),
    ]
    uploads = [
        make_upload(1, "A.edz", message_id=2, note=None),
        make_upload(2, "A.edz", message_id=3, note="dup"),
        make_upload(3, "B.edz", message_id=4, legacy_status="Inventory – chưa xác nhận", note="x"),
    ]
    errors = [
        make_error(
            1, error_group=C.ERR_GROUP_CORRUPT, file_part="bad.edz", source_file="Pack.7z",
            message_id=9, reason="hỏng", status=C.ERR_STATUS_SOURCE_DELETED,
            occurred_utc="2026-12-19 10:00:00", note="Nguồn: Pack.7z",
        ),
        make_error(
            2, error_group=C.ERR_GROUP_MISSING_VOLUME, file_part="Set.7z.002",
            source_file="Set.7z", message_id=None, reason="Thiếu phần: 002",
            status=C.ERR_STATUS_SOURCE_DELETED, occurred_utc="2026-12-19 10:01:00", note="",
        ),
    ]
    return downloads, uploads, errors


def test_export_float_precision_reconciles(tmp_path):
    """The report workbook keeps 16 significant digits; reconcile must agree.

    SQLite keeps the exact double; openpyxl writes numeric cells with
    ``%.16g`` so the last bit may be lost in the XLSX report only.
    """
    weird = 0.015583112999999999
    xlsx = make_workbook(
        tmp_path / "in.xlsx",
        downloads=[make_download(1, C.KIND_EDZ, "a.edz", size_bytes=15583113, message_id=1)],
    )
    conn = open_db(tmp_path)
    excel.import_workbook(conn, xlsx)
    with dbm.transaction(conn):
        conn.execute("UPDATE downloads SET size_gb=? WHERE stt=1", (weird,))
    stored = conn.execute("SELECT size_gb FROM downloads WHERE stt=1").fetchone()[0]
    assert stored == weird  # exact in SQLite
    out = tmp_path / "out.xlsx"
    excel.export_workbook(conn, out)
    report = excel.reconcile_workbook(conn, out)
    assert report["ok"] is True, report
    wb = load_workbook(out, read_only=True)
    try:
        value = next(wb[C.SHEET_DOWNLOADS].iter_rows(min_row=2, values_only=True))[8]
    finally:
        wb.close()
    assert value == float("%.16g" % weird)
    conn.close()


def test_import_workbook_roundtrip(tmp_path):
    downloads, uploads, errors = sample_rows()
    xlsx = make_workbook(
        tmp_path / "in.xlsx", downloads=downloads, uploads=uploads, errors=errors
    )
    conn = open_db(tmp_path)
    summary = excel.import_workbook(conn, xlsx)
    assert summary["downloads"] == 2
    assert summary["uploads"] == 3
    assert summary["errors"] == 2
    assert summary["upload_keys"] == {"distinct_names": 2, "rows": 3}

    dl = conn.execute("SELECT * FROM downloads ORDER BY stt").fetchall()
    assert dl[0]["source_group"] == "Eplan Database 💾"
    assert dl[0]["set_name"] == "" and dl[0]["note"] == ""
    assert dl[0]["size_bytes"] == 183315398
    assert dl[0]["size_gb"] == pytest.approx(0.183315398)
    assert dl[1]["file_name"] == "Café.edz"
    assert dl[1]["note"] == "Trùng tên trong nhóm: 2 lần"

    up = conn.execute("SELECT * FROM uploads ORDER BY stt").fetchall()
    assert up[0]["note"] is None
    assert up[1]["note"] == "dup"
    assert up[2]["legacy_status"] == "Inventory – chưa xác nhận"

    er = conn.execute("SELECT * FROM errors ORDER BY stt").fetchall()
    assert er[0]["message_id"] == 9
    assert er[1]["message_id"] is None
    assert er[1]["note"] == ""

    assert dbm.is_name_uploaded(conn, "a.EDZ") is True
    assert dbm.is_name_uploaded(conn, "missing.edz") is False
    states = {r["chat_id"]: dict(r) for r in conn.execute("SELECT * FROM scan_state")}
    assert states[-1001188194766]["last_message_id"] == 1870
    assert set(states) == {int(c["chat_id"]) for c in C.SOURCE_CHANNELS}
    meta = dict(conn.execute("SELECT key, value FROM meta"))
    assert meta["downloads_max_stt"] == "2"
    assert meta["uploads_max_stt"] == "3"
    assert meta["errors_max_stt"] == "2"
    assert len(meta["source_sha256"]) == 64
    conn.close()


def test_import_rejects_bad_header_without_touching_db(tmp_path):
    downloads, uploads, errors = sample_rows()
    xlsx = make_workbook(
        tmp_path / "in.xlsx", downloads=downloads, uploads=uploads, errors=errors
    )
    wb = load_workbook(xlsx)
    wb[C.SHEET_DOWNLOADS]["A1"] = "STT khác"
    wb.save(xlsx)
    wb.close()
    conn = open_db(tmp_path)
    with pytest.raises(ValueError, match="Header mismatch"):
        excel.import_workbook(conn, xlsx)
    assert dbm.table_counts(conn) == {"downloads": 0, "uploads": 0, "errors": 0}
    conn.close()


def test_import_rejects_descending_and_duplicate_stt(tmp_path):
    conn = open_db(tmp_path)
    bad1 = make_workbook(
        tmp_path / "bad1.xlsx",
        downloads=[
            make_download(5, C.KIND_EDZ, "a.edz"),
            make_download(4, C.KIND_EDZ, "b.edz"),
        ],
    )
    with pytest.raises(ValueError, match="decreases"):
        excel.import_workbook(conn, bad1)
    bad2 = make_workbook(
        tmp_path / "bad2.xlsx",
        downloads=[
            make_download(5, C.KIND_EDZ, "a.edz"),
            make_download(5, C.KIND_EDZ, "b.edz", chat_id=-1001188194766),
        ],
    )
    # Duplicate STT with distinct (chat, message) to reach the STT check.
    wb = load_workbook(bad2)
    ws = wb[C.SHEET_DOWNLOADS]
    ws.append([5, "g", "l", C.KIND_EDZ, "c.edz", "", "", 10, 0.00000001,
               "2026-12-01 10:00:00", "2026-12-01 17:00:00", 777, -1001188194766, ""])
    wb.save(bad2)
    wb.close()
    with pytest.raises(ValueError, match="Duplicate STT"):
        excel.import_workbook(conn, bad2)
    assert dbm.table_counts(conn) == {"downloads": 0, "uploads": 0, "errors": 0}
    conn.close()


def test_export_structure_values_and_styles(tmp_path):
    downloads, uploads, errors = sample_rows()
    xlsx = make_workbook(
        tmp_path / "in.xlsx", downloads=downloads, uploads=uploads, errors=errors
    )
    conn = open_db(tmp_path)
    excel.import_workbook(conn, xlsx)
    out = tmp_path / "out.xlsx"
    result = excel.export_workbook(conn, out)
    assert result["counts"] == {"downloads": 2, "uploads": 3, "errors": 2}
    conn.close()

    wb = load_workbook(out)
    assert wb.sheetnames == [C.SHEET_DOWNLOADS, C.SHEET_UPLOADS, C.SHEET_ERRORS]
    ws = wb[C.SHEET_DOWNLOADS]
    assert [c.value for c in ws[1]] == C.DOWNLOAD_HEADERS
    assert [c.value for c in ws[2]][:5] == [
        1, "Eplan Database 💾", "https://t.me/eplan_base_edz", "7z đơn", "B&R.7z",
    ]
    assert ws["H2"].value == 183315398
    assert ws["I2"].value == pytest.approx(0.183315398)
    assert ws["L2"].value == 1753

    # Styling contract from the original workbook.
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref == "A1:N3"
    assert ws.row_dimensions[1].height == pytest.approx(32.1)
    assert ws["A1"].fill.fgColor.rgb.endswith("1F4E78")
    assert ws["A1"].font.name == "Arial" and ws["A1"].font.size == 10
    assert ws["A1"].font.bold is True
    assert ws["A1"].font.color.rgb.endswith("FFFFFF")
    assert ws["A1"].alignment.horizontal == "center"
    assert ws["E2"].font.name == "Arial" and ws["E2"].font.size == 10
    assert ws["H2"].number_format == "#,##0"
    assert ws["I2"].number_format == "#,##0.00"
    assert ws["L2"].number_format == "0"
    assert ws.column_dimensions["A"].width == 7
    assert ws.column_dimensions["E"].width == 55
    assert ws.column_dimensions["N"].width == 34

    ws2 = wb[C.SHEET_UPLOADS]
    assert [c.value for c in ws2[1]] == C.UPLOAD_HEADERS
    assert ws2.max_row == 4
    assert ws2.auto_filter.ref == "A1:K4"
    assert ws2["D2"].number_format == "#,##0"
    assert ws2["E2"].number_format == "#,##0.00"
    assert ws2["H2"].number_format == "0"
    assert ws2["B2"].value == "A.edz"
    assert ws2["K2"].value is None
    assert ws2["K3"].value == "dup"
    assert ws2.column_dimensions["B"].width == 55
    assert ws2.column_dimensions["K"].width == 34

    ws3 = wb[C.SHEET_ERRORS]
    assert [c.value for c in ws3[1]] == C.ERROR_HEADERS
    assert ws3.auto_filter.ref == "A1:I3"
    assert ws3["E2"].number_format == "0"
    assert ws3["B2"].value == C.ERR_GROUP_CORRUPT
    assert ws3["E3"].value is None
    assert ws3.column_dimensions["F"].width == 60
    wb.close()


def test_export_then_reconcile_is_clean_and_detects_changes(tmp_path):
    downloads, uploads, errors = sample_rows()
    xlsx = make_workbook(
        tmp_path / "in.xlsx", downloads=downloads, uploads=uploads, errors=errors
    )
    conn = open_db(tmp_path)
    excel.import_workbook(conn, xlsx)
    out = tmp_path / "out.xlsx"
    excel.export_workbook(conn, out)

    report = excel.reconcile_workbook(conn, out)
    assert report["ok"] is True, report
    assert report["sheets"][C.SHEET_DOWNLOADS]["db_rows"] == 2
    assert report["sheets"][C.SHEET_UPLOADS]["db_rows"] == 3
    assert report["sheets"][C.SHEET_ERRORS]["db_rows"] == 2

    # Mutate DB only -> reconcile flags mismatch.
    with dbm.transaction(conn):
        conn.execute("UPDATE downloads SET size_bytes=999 WHERE stt=1")
    report2 = excel.reconcile_workbook(conn, out)
    assert report2["ok"] is False
    assert report2["sheets"][C.SHEET_DOWNLOADS]["mismatches"] >= 1
    conn.close()


def test_reconcile_reports_missing_sheet(tmp_path):
    downloads, uploads, errors = sample_rows()
    xlsx = make_workbook(
        tmp_path / "in.xlsx", downloads=downloads, uploads=uploads, errors=errors
    )
    conn = open_db(tmp_path)
    excel.import_workbook(conn, xlsx)
    wb = load_workbook(xlsx)
    del wb[C.SHEET_ERRORS]
    wb.save(xlsx)
    wb.close()
    report = excel.reconcile_workbook(conn, xlsx)
    assert report["ok"] is False
    assert report["sheets"][C.SHEET_ERRORS]["error"] == "missing sheet"
    conn.close()


@pytest.mark.skipif(
    not os.environ.get("EDZ_LITE_REAL_XLSX"),
    reason="set EDZ_LITE_REAL_XLSX to run against the real control workbook",
)
def test_real_workbook_import_export_reconcile(tmp_path):
    xlsx = os.environ["EDZ_LITE_REAL_XLSX"]
    conn = open_db(tmp_path)
    summary = excel.import_workbook(conn, xlsx)
    assert summary["downloads"] == 15247
    assert summary["uploads"] == 396710
    assert summary["errors"] == 0

    source_report = excel.reconcile_workbook(conn, xlsx)
    assert source_report["ok"] is True, source_report

    out = tmp_path / "exported.xlsx"
    counts = excel.export_workbook(conn, out)["counts"]
    assert counts == {"downloads": 15247, "uploads": 396710, "errors": 0}
    exported_report = excel.reconcile_workbook(conn, out)
    assert exported_report["ok"] is True, exported_report
    conn.close()
