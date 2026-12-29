"""Shared helpers for edz_lite tests."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from openpyxl import Workbook

from edz_lite import constants as C
from edz_lite import db as dbm
from edz_lite.tools import ArchiveListing, ArchiveMember, EdzInspection

FIXED_NOW = datetime(2026, 12, 19, 10, 0, 0)
FIXED_NOW_TS = FIXED_NOW.replace(tzinfo=__import__("datetime").timezone.utc).timestamp()


def vn_from_utc(utc_text: str) -> str:
    dt = datetime.strptime(utc_text, "%Y-%m-%d %H:%M:%S") + timedelta(hours=7)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def make_download(
    stt: int,
    kind: str,
    file_name: str,
    *,
    set_name: str = "",
    part: str = "",
    size_bytes: int = 1000,
    message_id: int | None = None,
    chat_id: int = -1001188194766,
    source_group: str = "Eplan Database 💾",
    source_link: str = "https://t.me/eplan_base_edz",
    sent_utc: str = "2026-12-01 10:00:00",
    note: str = "",
) -> tuple[Any, ...]:
    return (
        stt, source_group, source_link, kind, file_name, set_name, part,
        int(size_bytes), int(size_bytes) / 1_000_000_000, sent_utc,
        vn_from_utc(sent_utc), int(message_id if message_id is not None else stt),
        int(chat_id), note,
    )


def make_upload(
    stt: int,
    file_name: str,
    *,
    kind: str = "EDZ",
    size_bytes: int = 1000,
    message_id: int | None = None,
    chat_id: int = -1004349174061,
    sent_utc: str = "2026-12-01 10:00:00",
    legacy_status: str = "ACK – đã đăng",
    note: str | None = None,
) -> tuple[Any, ...]:
    return (
        stt, file_name, kind, int(size_bytes), int(size_bytes) / 1_000_000_000,
        sent_utc, vn_from_utc(sent_utc), int(message_id if message_id is not None else stt),
        int(chat_id), legacy_status, note,
    )


def make_error(
    stt: int,
    *,
    error_group: str = "File hỏng / không đọc được",
    file_part: str = "bad.edz",
    source_file: str = "src.edz",
    message_id: int | None = 10,
    reason: str = "test",
    status: str = "Đã xóa file nguồn",
    occurred_utc: str = "2026-12-01 10:00:00",
    note: str = "",
) -> tuple[Any, ...]:
    return (stt, error_group, file_part, source_file, message_id, reason, status, occurred_utc, note)


def make_workbook(
    path: Path,
    *,
    downloads: list[tuple[Any, ...]] | None = None,
    uploads: list[tuple[Any, ...]] | None = None,
    errors: list[tuple[Any, ...]] | None = None,
) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = C.SHEET_DOWNLOADS
    ws.append(C.DOWNLOAD_HEADERS)
    for row in downloads or []:
        ws.append(list(row))
    ws2 = wb.create_sheet(C.SHEET_UPLOADS)
    ws2.append(C.UPLOAD_HEADERS)
    for row in uploads or []:
        ws2.append(list(row))
    ws3 = wb.create_sheet(C.SHEET_ERRORS)
    ws3.append(C.ERROR_HEADERS)
    for row in errors or []:
        ws3.append(list(row))
    wb.save(path)
    wb.close()
    return path


def open_db(tmp_path: Path, name: str = "test.sqlite3") -> sqlite3.Connection:
    return dbm.open_store(Path(tmp_path) / name)


def insert_downloads(conn: sqlite3.Connection, rows: list[tuple[Any, ...]]) -> None:
    with dbm.transaction(conn):
        conn.executemany(
            "INSERT INTO downloads(stt, source_group, source_link, kind, file_name, set_name, "
            "part, size_bytes, size_gb, sent_utc, sent_vn, message_id, chat_id, note) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )


def insert_uploads(conn: sqlite3.Connection, rows: list[tuple[Any, ...]]) -> None:
    with dbm.transaction(conn):
        conn.executemany(
            "INSERT INTO uploads(stt, file_name, kind, size_bytes, size_gb, sent_utc, sent_vn, "
            "message_id, chat_id, legacy_status, note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        dbm.rebuild_upload_keys(conn)


def write_source_files(tmp_path: Path, rows: list[tuple[Any, ...]]) -> dict[tuple[int, int], Path]:
    """Create dummy local files matching download rows for FakeTransport."""
    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    mapping: dict[tuple[int, int], Path] = {}
    for row in rows:
        file_name = row[4]
        size = int(row[7])
        msg_id = int(row[11])
        chat_id = int(row[12])
        path = src_dir / f"{chat_id}_{msg_id}_{file_name}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        mapping[(chat_id, msg_id)] = path
    return mapping


class StubToolbox:
    """Configurable stand-in for 7z + edzsplit in state-machine tests."""

    def __init__(self) -> None:
        self.listings: dict[str, Any] = {}
        self.tests: dict[str, Any] = {}
        self.inspects: dict[str, Any] = {}
        self.verifies: dict[str, Any] = {}
        self.splits: dict[str, Any] = {}
        self.extracts: dict[tuple[str, str], Any] = {}
        self.batch_extracts: dict[str, Any] = {}
        self.calls: list[tuple[Any, ...]] = []

    @staticmethod
    def _value(mapping: dict[str, Any], key: str, default: Any) -> Any:
        value = mapping.get(key, default)
        if isinstance(value, BaseException):
            raise value
        return value

    def list_archive(self, archive: Path) -> ArchiveListing:
        name = Path(archive).name
        self.calls.append(("list", name))
        size = Path(archive).stat().st_size if Path(archive).exists() else 0
        return self._value(
            self.listings, name,
            ArchiveListing(members=[ArchiveMember(name, size)], nested_edz=[], total_size=size),
        )

    def test_archive(self, archive: Path) -> tuple[bool, str]:
        name = Path(archive).name
        self.calls.append(("test", name))
        return self._value(self.tests, name, (True, "ok"))

    def extract_member(self, archive: Path, member_path: str, destination: Path) -> None:
        archive_name = Path(archive).name
        self.calls.append(("extract", archive_name, member_path))
        value = self.extracts.get((archive_name, member_path), b"stub-edz-content")
        if isinstance(value, BaseException):
            raise value
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(value)

    def extract_members(self, archive: Path, member_paths: list[str], out_dir: Path) -> None:
        archive_name = Path(archive).name
        paths = list(member_paths)
        self.calls.append(("extract_batch", archive_name, tuple(paths)))
        override = self.batch_extracts.get(archive_name)
        if isinstance(override, BaseException):
            raise override
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        if callable(override):
            override(out_dir, paths)
            return
        for member_path in paths:
            value = self.extracts.get((archive_name, member_path), b"stub-edz-content")
            if isinstance(value, BaseException):
                raise value
            destination = out_dir / member_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(value)

    def inspect_edz(self, archive: Path) -> EdzInspection:
        name = Path(archive).name
        self.calls.append(("inspect", name))
        return self._value(self.inspects, name, EdzInspection(part_packages=1, entries=1, packages=1, has_manifest=True))

    def verify_edz(self, archive: Path) -> tuple[bool, str]:
        name = Path(archive).name
        self.calls.append(("verify", name))
        return self._value(self.verifies, name, (True, "ok"))

    def split_edz(self, archive: Path, out_dir: Path, log_path: Path | None = None) -> tuple[int, str]:
        name = Path(archive).name
        self.calls.append(("split", name))
        spec = self._value(self.splits, name, {"rc": 0, "outputs": {}, "detail": ""})
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        for out_name, data in (spec.get("outputs") or {}).items():
            (out_dir / out_name).write_bytes(data)
        return int(spec.get("rc", 0)), str(spec.get("detail", ""))
