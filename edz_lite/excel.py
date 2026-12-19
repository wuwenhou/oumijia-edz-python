"""Workbook import, report export and read-only reconciliation.

``SQ_Lite_EDZ_2026-12-19.xlsx`` is the source of truth on first import only.
After that SQLite is the primary store and the workbook is a report export.
The public tables ``downloads`` / ``uploads`` / ``errors`` map 1:1 to the
three sheets; sheet names, headers, column order and number formats match.
"""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import constants as C
from . import db as dbm
from .names import normalize_name

try:  # openpyxl is a runtime dependency for import/export only
    from openpyxl import Workbook, load_workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
except Exception:  # pragma: no cover - import error surfaced when used
    Workbook = None  # type: ignore[assignment]

SHEETS = (C.SHEET_DOWNLOADS, C.SHEET_UPLOADS, C.SHEET_ERRORS)
HEADERS = {
    C.SHEET_DOWNLOADS: C.DOWNLOAD_HEADERS,
    C.SHEET_UPLOADS: C.UPLOAD_HEADERS,
    C.SHEET_ERRORS: C.ERROR_HEADERS,
}
COLUMNS = {
    C.SHEET_DOWNLOADS: C.DOWNLOAD_COLUMNS,
    C.SHEET_UPLOADS: C.UPLOAD_COLUMNS,
    C.SHEET_ERRORS: C.ERROR_COLUMNS,
}

# Number formats mirror the original control workbook.
NUMBER_FORMATS = {
    C.SHEET_DOWNLOADS: {7: "#,##0", 8: "#,##0.00", 11: "0"},
    C.SHEET_UPLOADS: {3: "#,##0", 4: "#,##0.00", 7: "0"},
    C.SHEET_ERRORS: {4: "0"},
}
COLUMN_WIDTHS = {
    C.SHEET_DOWNLOADS: {
        "A": 7, "B": 27, "C": 39, "D": 15, "E": 55, "F": 38, "G": 7,
        "H": 18, "I": 15, "J": 20, "L": 11, "M": 19, "N": 34,
    },
    C.SHEET_UPLOADS: {
        "A": 7, "B": 55, "C": 15, "D": 18, "E": 15, "F": 20,
        "H": 11, "I": 19, "J": 28, "K": 34,
    },
    C.SHEET_ERRORS: {
        "A": 7, "B": 36, "C": 52, "D": 40, "E": 11, "F": 60,
        "G": 14, "H": 20, "I": 50,
    },
}

# Positions of integer / float columns per sheet (0-based, matching COLUMNS).
INT_COLUMNS = {
    C.SHEET_DOWNLOADS: (0, 7, 11, 12),
    C.SHEET_UPLOADS: (0, 3, 7, 8),
    C.SHEET_ERRORS: (0, 4),
}
FLOAT_COLUMNS = {
    C.SHEET_DOWNLOADS: (8,),
    C.SHEET_UPLOADS: (4,),
    C.SHEET_ERRORS: (),
}

HEADER_FONT = Font(name="Arial", size=10, bold=True, color="FFFFFFFF")
HEADER_FILL = PatternFill("solid", fgColor="FF1F4E78")
HEADER_ALIGN = Alignment(horizontal="center", vertical="center")
DATA_FONT = Font(name="Arial", size=10)
HEADER_HEIGHT = 32.1


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_openpyxl() -> None:
    if Workbook is None:
        raise RuntimeError("openpyxl is required for XLSX import/export")


def _row_has_data(values: Iterable[Any]) -> bool:
    return any(v is not None and v != "" for v in values)


def _as_int(value: Any, ctx: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{ctx}: expected integer, got boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise ValueError(f"{ctx}: expected integer, got {type(value).__name__} {value!r}")


def _as_float(value: Any, ctx: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{ctx}: expected number, got boolean")
    if isinstance(value, (int, float)):
        return float(value)
    raise ValueError(f"{ctx}: expected number, got {type(value).__name__} {value!r}")


def _as_text(value: Any, ctx: str) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    raise ValueError(f"{ctx}: expected text, got {type(value).__name__} {value!r}")


@contextmanager
def _clear_public_and_internal(conn: sqlite3.Connection) -> Iterator[None]:
    with dbm.transaction(conn):
        for table in (
            "error_links", "output_parts", "origin_items", "unit_members",
            "units", "events", "scan_state", "upload_keys",
            "errors", "uploads", "downloads", "meta",
        ):
            conn.execute(f"DELETE FROM {table}")
        yield


def _parse_download_row(row: tuple[Any, ...], row_no: int) -> tuple[Any, ...]:
    sheet = C.SHEET_DOWNLOADS

    def ctx(col: int) -> str:
        return f"{sheet}!{get_column_letter(col + 1)}{row_no} ({HEADERS[sheet][col]})"

    stt = _as_int(row[0], ctx(0))
    size_bytes = _as_int(row[7], ctx(7))
    size_gb = _as_float(row[8], ctx(8))
    message_id = _as_int(row[11], ctx(11))
    chat_id = _as_int(row[12], ctx(12))
    return (
        stt,
        _as_text(row[1], ctx(1)),
        _as_text(row[2], ctx(2)),
        _as_text(row[3], ctx(3)),
        _as_text(row[4], ctx(4)),
        _as_text(row[5], ctx(5)),
        _as_text(row[6], ctx(6)),
        size_bytes,
        size_gb,
        _as_text(row[9], ctx(9)),
        _as_text(row[10], ctx(10)),
        message_id,
        chat_id,
        _as_text(row[13], ctx(13)),
    )


def _parse_upload_row(row: tuple[Any, ...], row_no: int) -> tuple[Any, ...]:
    sheet = C.SHEET_UPLOADS

    def ctx(col: int) -> str:
        return f"{sheet}!{get_column_letter(col + 1)}{row_no} ({HEADERS[sheet][col]})"

    # Ghi chú blank is stored as NULL (Excel empty cell) to preserve the source.
    note = row[10]
    if note is not None and not isinstance(note, str):
        raise ValueError(f"{ctx(10)}: expected text, got {type(note).__name__} {note!r}")
    return (
        _as_int(row[0], ctx(0)),
        _as_text(row[1], ctx(1)),
        _as_text(row[2], ctx(2)),
        _as_int(row[3], ctx(3)),
        _as_float(row[4], ctx(4)),
        _as_text(row[5], ctx(5)),
        _as_text(row[6], ctx(6)),
        _as_int(row[7], ctx(7)),
        _as_int(row[8], ctx(8)),
        _as_text(row[9], ctx(9)),
        note,
    )


def _parse_error_row(row: tuple[Any, ...], row_no: int) -> tuple[Any, ...]:
    sheet = C.SHEET_ERRORS

    def ctx(col: int) -> str:
        return f"{sheet}!{get_column_letter(col + 1)}{row_no} ({HEADERS[sheet][col]})"

    message_id = row[4]
    if message_id is not None and message_id != "":
        message_id = _as_int(message_id, ctx(4))
    else:
        message_id = None
    return (
        _as_int(row[0], ctx(0)),
        _as_text(row[1], ctx(1)),
        _as_text(row[2], ctx(2)),
        _as_text(row[3], ctx(3)),
        message_id,
        _as_text(row[5], ctx(5)),
        _as_text(row[6], ctx(6)),
        _as_text(row[7], ctx(7)),
        _as_text(row[8], ctx(8)),
    )


def import_workbook(conn: sqlite3.Connection, xlsx_path: str | Path) -> dict[str, Any]:
    """Replace all SQLite content with the public rows of ``xlsx_path``.

    The call runs in a single transaction: either the whole workbook is
    imported or the database is left untouched.  Internal processing tables
    are reset because their state belongs to the previous contents.
    """
    _require_openpyxl()
    xlsx_path = Path(xlsx_path)
    if not xlsx_path.is_file():
        raise FileNotFoundError(xlsx_path)
    wb = load_workbook(xlsx_path, read_only=True, data_only=False)
    try:
        for sheet in SHEETS:
            if sheet not in wb.sheetnames:
                raise ValueError(f"Missing sheet: {sheet}")
        ws_map = {sheet: wb[sheet] for sheet in SHEETS}
        # Header validation happens before touching the database.
        for sheet in SHEETS:
            iterator = ws_map[sheet].iter_rows(values_only=True)
            header = next(iterator, None)
            actual = [None if v is None else str(v) for v in (header or ())]
            while actual and (actual[-1] is None or actual[-1] == ""):
                actual.pop()
            expected = list(HEADERS[sheet])
            if actual != expected:
                raise ValueError(
                    f"Header mismatch in sheet {sheet}: expected {expected!r}, got {actual!r}"
                )

        summary: dict[str, int] = {"downloads": 0, "uploads": 0, "errors": 0}
        with _clear_public_and_internal(conn):
            # --- Downloads -------------------------------------------------
            ws = ws_map[C.SHEET_DOWNLOADS]
            prev_stt: int | None = None
            batch: list[tuple[Any, ...]] = []
            seen_stt: set[int] = set()
            for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                vals = tuple(row)[: len(C.DOWNLOAD_HEADERS)]
                if not _row_has_data(vals):
                    continue
                if len(vals) < len(C.DOWNLOAD_HEADERS):
                    vals = vals + (None,) * (len(C.DOWNLOAD_HEADERS) - len(vals))
                parsed = _parse_download_row(vals, row_no)
                stt = parsed[0]
                if stt in seen_stt:
                    raise ValueError(f"Duplicate STT in Downloads at row {row_no}: {stt}")
                if prev_stt is not None and stt < prev_stt:
                    raise ValueError(
                        f"Downloads STT decreases at row {row_no}: {stt} < {prev_stt}"
                    )
                seen_stt.add(stt)
                prev_stt = stt
                batch.append(parsed)
                if len(batch) >= 5000:
                    conn.executemany(
                        "INSERT INTO downloads(stt, source_group, source_link, kind, file_name, "
                        "set_name, part, size_bytes, size_gb, sent_utc, sent_vn, message_id, "
                        "chat_id, note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        batch,
                    )
                    summary["downloads"] += len(batch)
                    batch.clear()
            if batch:
                conn.executemany(
                    "INSERT INTO downloads(stt, source_group, source_link, kind, file_name, "
                    "set_name, part, size_bytes, size_gb, sent_utc, sent_vn, message_id, "
                    "chat_id, note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    batch,
                )
                summary["downloads"] += len(batch)

            # --- Uploads ---------------------------------------------------
            ws = ws_map[C.SHEET_UPLOADS]
            batch = []
            for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                vals = tuple(row)[: len(C.UPLOAD_HEADERS)]
                if not _row_has_data(vals):
                    continue
                if len(vals) < len(C.UPLOAD_HEADERS):
                    vals = vals + (None,) * (len(C.UPLOAD_HEADERS) - len(vals))
                batch.append(_parse_upload_row(vals, row_no))
                if len(batch) >= 5000:
                    conn.executemany(
                        "INSERT INTO uploads(stt, file_name, kind, size_bytes, size_gb, "
                        "sent_utc, sent_vn, message_id, chat_id, legacy_status, note) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        batch,
                    )
                    summary["uploads"] += len(batch)
                    batch.clear()
            if batch:
                conn.executemany(
                    "INSERT INTO uploads(stt, file_name, kind, size_bytes, size_gb, "
                    "sent_utc, sent_vn, message_id, chat_id, legacy_status, note) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    batch,
                )
                summary["uploads"] += len(batch)

            # --- Errors ----------------------------------------------------
            ws = ws_map[C.SHEET_ERRORS]
            batch = []
            for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                vals = tuple(row)[: len(C.ERROR_HEADERS)]
                if not _row_has_data(vals):
                    continue
                if len(vals) < len(C.ERROR_HEADERS):
                    vals = vals + (None,) * (len(C.ERROR_HEADERS) - len(vals))
                batch.append(_parse_error_row(vals, row_no))
            if batch:
                conn.executemany(
                    "INSERT INTO errors(stt, error_group, file_part, source_file, message_id, "
                    "reason, status, occurred_utc, note) VALUES(?,?,?,?,?,?,?,?,?)",
                    batch,
                )
                summary["errors"] += len(batch)

            key_stats = dbm.rebuild_upload_keys(conn)
            dbm.seed_scan_state(conn)
            dbm.meta_set(conn, "source_workbook", xlsx_path.name)
            dbm.meta_set(conn, "source_sha256", file_sha256(xlsx_path))
            dbm.meta_set(conn, "imported_at", dbm.utc_now_str())
            dbm.meta_set(conn, "schema_version", str(C.SCHEMA_VERSION))
            dbm.meta_set(conn, "downloads_max_stt", str(dbm.max_stt(conn, "downloads")))
            dbm.meta_set(conn, "uploads_max_stt", str(dbm.max_stt(conn, "uploads")))
            dbm.meta_set(conn, "errors_max_stt", str(dbm.max_stt(conn, "errors")))
            summary["upload_keys"] = key_stats
        return summary
    finally:
        wb.close()


def _styled_cell(ws, value: Any, *, header: bool = False, number_format: str | None = None):
    cell = WriteOnlyCell(ws, value=value)
    if header:
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = HEADER_ALIGN
    else:
        cell.font = DATA_FONT
        if number_format and value is not None:
            cell.number_format = number_format
    return cell


def _append_sheet_rows(
    ws,
    headers: list[str],
    formats: dict[int, str],
    rows: Iterable[Iterable[Any]],
) -> int:
    header_cells = [_styled_cell(ws, h, header=True) for h in headers]
    ws.append(header_cells)
    count = 0
    for row in rows:
        cells = []
        for idx, value in enumerate(row):
            fmt = formats.get(idx)
            cells.append(_styled_cell(ws, value, number_format=fmt))
        ws.append(cells)
        count += 1
    return count


def export_workbook(conn: sqlite3.Connection, xlsx_path: str | Path) -> dict[str, Any]:
    """Export the three public tables to an XLSX report workbook.

    Rows are written in STT order.  The file is replaced atomically.
    """
    _require_openpyxl()
    xlsx_path = Path(xlsx_path)
    xlsx_path.parent.mkdir(parents=True, exist_ok=True)
    counts = dbm.table_counts(conn)

    wb = Workbook(write_only=True)
    sheet_defs = [
        (C.SHEET_DOWNLOADS, C.DOWNLOAD_HEADERS, C.DOWNLOAD_COLUMNS),
        (C.SHEET_UPLOADS, C.UPLOAD_HEADERS, C.UPLOAD_COLUMNS),
        (C.SHEET_ERRORS, C.ERROR_HEADERS, C.ERROR_COLUMNS),
    ]
    for sheet, headers, columns in sheet_defs:
        ws = wb.create_sheet(title=sheet)
        last_row = max(1, counts[sheet.lower()] + 1)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{last_row}"
        ws.row_dimensions[1].height = HEADER_HEIGHT
        for col_letter, width in COLUMN_WIDTHS[sheet].items():
            ws.column_dimensions[col_letter].width = width
        cursor = conn.execute(
            f"SELECT {', '.join(columns)} FROM {sheet.lower()} ORDER BY stt"
        )
        _append_sheet_rows(ws, headers, NUMBER_FORMATS[sheet], cursor)

    tmp_path = xlsx_path.with_name(xlsx_path.name + ".tmp")
    try:
        wb.save(tmp_path)
        tmp_path.replace(xlsx_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return {"path": str(xlsx_path), "counts": counts}


def _same_xlsx_number(a: float, b: float) -> bool:
    """Compare numbers at the precision an XLSX numeric cell can hold.

    openpyxl serializes numeric cells with ``%.16g`` (16 significant
    digits), so a double may lose its last bit when the report workbook is
    written.  SQLite remains the exact store; the workbook is a report.
    Two values are equal when they serialize to the same 16-digit text.
    """
    return "%.16g" % float(a) == "%.16g" % float(b)


def _compare_cell(sheet: str, idx: int, db_value: Any, xlsx_value: Any) -> bool:
    """Return True when a DB value matches a workbook cell value."""
    if sheet in (C.SHEET_DOWNLOADS, C.SHEET_UPLOADS):
        if idx in INT_COLUMNS[sheet]:
            if xlsx_value is None:
                return False
            try:
                xv = _as_int(xlsx_value, "compare")
            except ValueError:
                return False
            return int(db_value) == xv
        if idx in FLOAT_COLUMNS[sheet]:
            if xlsx_value is None:
                return False
            try:
                xv = _as_float(xlsx_value, "compare")
            except ValueError:
                return False
            return _same_xlsx_number(db_value, xv)
        # Text column. Uploads Ghi chú keeps NULL separate from ''.
        if sheet == C.SHEET_UPLOADS and idx == 10:
            return db_value == xlsx_value
        db_text = "" if db_value is None else str(db_value)
        xlsx_text = "" if xlsx_value is None else str(xlsx_value)
        return db_text == xlsx_text
    # Errors sheet
    if idx == 0:
        if xlsx_value is None and db_value is None:
            return True
        try:
            return db_value is not None and int(db_value) == _as_int(xlsx_value, "compare")
        except ValueError:
            return False
    if idx == 4:
        if xlsx_value is None or xlsx_value == "":
            return db_value is None
        try:
            return db_value is not None and int(db_value) == _as_int(xlsx_value, "compare")
        except ValueError:
            return False
    db_text = "" if db_value is None else str(db_value)
    xlsx_text = "" if xlsx_value is None else str(xlsx_value)
    return db_text == xlsx_text


def reconcile_workbook(conn: sqlite3.Connection, xlsx_path: str | Path, *, sample_limit: int = 10) -> dict[str, Any]:
    """Compare SQLite public tables cell-by-cell against a workbook (read-only)."""
    _require_openpyxl()
    xlsx_path = Path(xlsx_path)
    wb = load_workbook(xlsx_path, read_only=True, data_only=False)
    report: dict[str, Any] = {"ok": True, "path": str(xlsx_path), "sheets": {}}
    try:
        for sheet in SHEETS:
            headers = HEADERS[sheet]
            columns = COLUMNS[sheet]
            entry: dict[str, Any] = {
                "db_rows": 0, "xlsx_rows": 0, "mismatches": 0, "samples": [],
                "header_ok": False, "missing_in_db": 0, "missing_in_xlsx": 0,
            }
            if sheet not in wb.sheetnames:
                entry["error"] = "missing sheet"
                report["ok"] = False
                report["sheets"][sheet] = entry
                continue
            ws = wb[sheet]
            rows_iter = ws.iter_rows(values_only=True)
            header_row = next(rows_iter, None) or ()
            actual = [None if v is None else str(v) for v in header_row[: len(headers)]]
            entry["header_ok"] = actual == headers
            if not entry["header_ok"]:
                report["ok"] = False

            cursor = conn.execute(
                f"SELECT {', '.join(columns)} FROM {sheet.lower()} ORDER BY stt"
            )
            xlsx_iter = (
                tuple(r)[: len(headers)]
                for r in rows_iter
                if _row_has_data(tuple(r)[: len(headers)])
            )
            row_index = 0
            while True:
                db_row = cursor.fetchone()
                xlsx_row = next(xlsx_iter, None)
                if db_row is None and xlsx_row is None:
                    break
                row_index += 1
                if db_row is None:
                    entry["xlsx_rows"] += 1
                    entry["missing_in_db"] += 1
                    entry["mismatches"] += 1
                    if len(entry["samples"]) < sample_limit:
                        entry["samples"].append({
                            "sheet": sheet, "excel_row": row_index + 1,
                            "issue": "row present in XLSX only",
                            "xlsx": list(xlsx_row) if xlsx_row else None,
                        })
                    continue
                entry["db_rows"] += 1
                if xlsx_row is None:
                    entry["missing_in_xlsx"] += 1
                    entry["mismatches"] += 1
                    if len(entry["samples"]) < sample_limit:
                        entry["samples"].append({
                            "sheet": sheet, "excel_row": row_index + 1,
                            "issue": "row present in DB only",
                            "db": list(db_row),
                        })
                    continue
                entry["xlsx_rows"] += 1
                db_vals = tuple(db_row)
                if len(xlsx_row) < len(headers):
                    xlsx_row = xlsx_row + (None,) * (len(headers) - len(xlsx_row))
                for idx in range(len(headers)):
                    if not _compare_cell(sheet, idx, db_vals[idx], xlsx_row[idx]):
                        entry["mismatches"] += 1
                        if len(entry["samples"]) < sample_limit:
                            entry["samples"].append({
                                "sheet": sheet, "excel_row": row_index + 1,
                                "column": headers[idx],
                                "db": db_vals[idx], "xlsx": xlsx_row[idx],
                            })
            if entry["mismatches"]:
                report["ok"] = False
            report["sheets"][sheet] = entry
    finally:
        wb.close()
    return report


def read_public_rows(conn: sqlite3.Connection, sheet: str) -> Iterator[tuple[Any, ...]]:
    """Yield public table rows in STT order (export order)."""
    columns = COLUMNS[sheet]
    cursor = conn.execute(f"SELECT {', '.join(columns)} FROM {sheet.lower()} ORDER BY stt")
    for row in cursor:
        yield tuple(row)
