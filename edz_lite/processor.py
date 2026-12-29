"""Ordered unit processor: download -> extract/split/verify -> dedupe -> post.

Strict ordering and safety rules implemented here:

* Units are processed strictly in ``unit_order``.  A paused unit or a unit
  waiting for a transient retry blocks every later unit.
* Severe problems (corrupt archive, missing volume, 7z without EDZ,
  edzsplit/verify failure, invalid output, unsupported kind, permanent
  Telegram rejection) produce an ``Errors`` row, delete the failed part and
  let the remaining parts of the same source continue.  The parent source is
  deleted only after every part of the source has been processed.
* Transient errors (network, FloodWait, timeout, expired file reference) are
  retried with exponential backoff and never produce an ``Errors`` row.  After
  ``max_attempts`` the unit is paused in place to preserve order.
* Posting is duplicate-safe: every output name is checked against the
  canonical Uploads name index immediately before sending.  A part marked
  ``posting`` (ambiguous send or crash) is reconciled against the destination
  channel by filename before anything else; it is never resent blindly.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from . import constants as C
from . import db as dbm
from . import planner
from .names import normalize_name, safe_basename, safe_member
from .tools import (
    ArchiveLimits,
    CorruptArchiveError,
    EdzInspection,
    RealToolbox,
    SplitError,
    ToolError,
    UnsafeArchiveError,
    VerifyError,
    sha256_file,
)
from .transport import (
    AmbiguousSendError,
    PermanentTransportError,
    SentMessage,
    TransientTransportError,
    Transport,
)


class ManualReviewError(Exception):
    """A part's posting outcome is ambiguous and destination lookup found nothing."""


@dataclass
class PipelineConfig:
    data_dir: Path
    dest_chat_id: int = C.DEST_CHAT_ID
    max_attempts: int = 5
    backoff_base: float = 30.0
    backoff_max: float = 1800.0
    send_delay: float = 3.0
    caption_template: str = "{file_name}"
    now_fn: Callable[[], float] = time.time
    sleep_fn: Callable[[float], None] = time.sleep
    max_files: int = 200_000
    max_unpack_bytes: int = 500 * 1024 * 1024 * 1024
    max_parallel_posts: int = 1
    # Solid 7z batch extraction (D22): one ``7z x`` pass per bounded batch of
    # remaining nested EDZ members instead of one decoding pass per member.
    # A batch is capped by unpacked bytes, member count, argv size and free
    # disk space (leaving solid_batch_min_free_bytes untouched).
    solid_batch_max_bytes: int = 4 * 1024 * 1024 * 1024
    solid_batch_min_free_bytes: int = 5 * 1024 * 1024 * 1024
    solid_batch_max_members: int = 20_000
    solid_batch_max_arg_bytes: int = 1024 * 1024
    # Optional cooperative yield hook checked at unit boundaries (before a
    # new unit starts).  Returns a stop reason string (e.g. "operator_pause",
    # "scan_due") to stop cleanly, or a falsy value to keep processing.  The
    # current unit always finishes before the hook is honoured again.
    pause_check: Callable[[], Any] | None = None

    def now_ts(self) -> float:
        return float(self.now_fn())


@dataclass
class RunReport:
    started_at: str
    processed: list[dict[str, Any]] = field(default_factory=list)
    stop_reason: str | None = None
    stop_unit: str | None = None
    stop_detail: str | None = None
    finished_at: str | None = None
    queue: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "processed": self.processed,
            "stop_reason": self.stop_reason,
            "stop_unit": self.stop_unit,
            "stop_detail": self.stop_detail,
            "queue": self.queue,
        }


@dataclass
class OriginSpec:
    origin_key: str
    member_path: str | None
    display_name: str
    local_path: Path | None = None
    size_bytes: int = 0


def _safe_dirname(unit_key: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", unit_key).strip("._-")[:60] or "unit"
    digest = hashlib.sha1(unit_key.encode("utf-8")).hexdigest()[:8]
    return f"{stem}-{digest}"


def natural_key(text: str) -> list[tuple[int, Any]]:
    """Sort key that orders ``SYN.002.edz`` before ``SYN.010.edz``."""
    parts = re.split(r"(\d+)", str(text))
    key: list[tuple[int, Any]] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            key.append((0, int(part)))
        elif part:
            key.append((1, part.casefold()))
    return key


class UnitWorkDirs:
    def __init__(self, data_dir: Path, unit_key: str) -> None:
        self.root = Path(data_dir) / "work" / "units" / _safe_dirname(unit_key)
        self.sources = self.root / "sources"
        self.origins = self.root / "origins"
        self.parts = self.root / "parts"
        self.solid_dir = self.root / "solid"

    def origin_dir(self, origin_key: str) -> Path:
        return self.origins / origin_key

    def parts_dir(self, origin_key: str) -> Path:
        return self.parts / origin_key


def vn_time_from_utc(utc_text: str) -> str:
    """Convert ``YYYY-MM-DD HH:MM:SS`` UTC to UTC+7 formatted text."""
    dt = datetime.strptime(utc_text, "%Y-%m-%d %H:%M:%S")
    return (dt + timedelta(hours=7)).strftime("%Y-%m-%d %H:%M:%S")


def _is_infra_tool_error(exc: BaseException) -> bool:
    text = str(exc)
    return text.startswith("Tool not found:") or "timed out" in text


def _disk_free_bytes(path: Path) -> int:
    """Free bytes on the filesystem holding ``path`` (nearest existing parent)."""
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return int(shutil.disk_usage(probe).free)
    except OSError:
        return 0


def _extracted_matches(path: Path, expected_size: int) -> bool:
    try:
        return path.is_file() and path.stat().st_size == expected_size
    except OSError:
        return False


def _archive_test_marker(archive: Path) -> Path:
    return archive.with_name(archive.name + ".tested")


def _archive_test_stamp(archive: Path) -> str | None:
    try:
        stat = archive.stat()
    except OSError:
        return None
    return f"{stat.st_size}:{stat.st_mtime_ns}"


def _archive_test_cached(archive: Path) -> bool:
    """True when this exact source file already passed ``7z t`` (D22).

    Unit retries (for example after a FloodWait during posting) resume with
    the same downloaded source; re-running ``7z t`` on a solid archive
    decompresses its whole block again for no new information.  The marker
    records size + mtime, so a re-downloaded or modified file is re-tested.
    """
    stamp = _archive_test_stamp(archive)
    if stamp is None:
        return False
    try:
        return _archive_test_marker(archive).read_text(encoding="utf-8").strip() == stamp
    except OSError:
        return False


def _mark_archive_tested(archive: Path) -> None:
    stamp = _archive_test_stamp(archive)
    if stamp is None:
        return
    try:
        _archive_test_marker(archive).write_text(stamp, encoding="utf-8")
    except OSError:
        pass


class Pipeline:
    def __init__(
        self,
        conn: sqlite3.Connection,
        transport: Transport,
        toolbox: Any = None,
        *,
        config: PipelineConfig | None = None,
    ) -> None:
        self.conn = conn
        self.transport = transport
        if toolbox is None:
            toolbox = RealToolbox()
        self.toolbox = toolbox
        if config is None:
            raise ValueError("PipelineConfig is required")
        self.cfg = config

    # ------------------------------------------------------------------
    # Public runner
    # ------------------------------------------------------------------
    def _pause_reason(self) -> str | None:
        """Evaluate the optional operator yield hook without ever raising."""
        checker = self.cfg.pause_check
        if checker is None:
            return None
        try:
            value = checker()
        except Exception:
            return None
        if not value:
            return None
        return value if isinstance(value, str) else "operator_pause"

    def run(self, *, limit: int | None = None, retry_paused: bool = False) -> RunReport:
        report = RunReport(started_at=dbm.utc_now_str(self.cfg.now_ts()))
        reason = self._pause_reason()
        if reason:
            report.stop_reason = reason
            report.finished_at = dbm.utc_now_str(self.cfg.now_ts())
            report.queue = planner.queue_summary(self.conn)
            return report
        if retry_paused:
            planner.reset_paused_units(self.conn)
        processed = 0
        while limit is None or processed < limit:
            reason = self._pause_reason()
            if reason:
                report.stop_reason = reason
                break
            unit = planner.first_open_unit(self.conn)
            if unit is None:
                report.stop_reason = "queue_empty"
                break
            unit_key = unit["unit_key"]
            now = self.cfg.now_ts()
            if unit["status"] == C.UNIT_PAUSED:
                report.stop_reason = "unit_paused"
                report.stop_unit = unit_key
                report.stop_detail = unit["last_error"]
                break
            if unit["status"] == C.UNIT_RETRY_WAIT:
                due = unit["next_attempt_at"]
                if due is not None and float(due) > now:
                    report.stop_reason = "retry_wait"
                    report.stop_unit = unit_key
                    report.stop_detail = f"next_attempt_at={dbm.utc_now_str(float(due))}"
                    break
            result = self._attempt_unit(unit)
            report.processed.append(result)
            if result["outcome"] != "done":
                report.stop_reason = result["outcome"]
                report.stop_unit = unit_key
                report.stop_detail = result.get("detail")
                break
            processed += 1
            if limit is not None and processed >= limit:
                report.stop_reason = "limit_reached"
                break
        report.finished_at = dbm.utc_now_str(self.cfg.now_ts())
        report.queue = planner.queue_summary(self.conn)
        return report

    def _attempt_unit(self, unit: sqlite3.Row) -> dict[str, Any]:
        unit_key = unit["unit_key"]
        now = self.cfg.now_ts()
        now_text = dbm.utc_now_str(now)
        with dbm.transaction(self.conn):
            fresh = self.conn.execute(
                "SELECT attempts FROM units WHERE unit_key=?", (unit_key,)
            ).fetchone()
            attempts = int(fresh["attempts"]) + 1
            self.conn.execute(
                "UPDATE units SET status=?, attempts=?, started_at=COALESCE(started_at, ?), "
                "next_attempt_at=NULL, last_error=NULL, updated_at=? WHERE unit_key=?",
                (C.UNIT_IN_PROGRESS, attempts, now_text, now_text, unit_key),
            )
            dbm.log_event(
                self.conn, "unit.start", unit_key=unit_key,
                detail={"attempt": attempts, "kind": unit["kind"], "source": unit["source_name"]},
                now_ts=now,
            )
        try:
            stats = self._process_unit_inner(unit_key, now)
            return {"unit_key": unit_key, "outcome": "done", **stats}
        except ManualReviewError as exc:
            detail = str(exc)[:1500]
            with dbm.transaction(self.conn):
                self.conn.execute(
                    "UPDATE units SET status=?, last_error=?, next_attempt_at=NULL, updated_at=? "
                    "WHERE unit_key=?",
                    (C.UNIT_PAUSED, detail, dbm.utc_now_str(self.cfg.now_ts()), unit_key),
                )
                dbm.log_event(
                    self.conn, "unit.manual_review", unit_key=unit_key,
                    detail={"error": detail}, now_ts=self.cfg.now_ts(),
                )
            return {
                "unit_key": unit_key, "outcome": "paused", "pause_kind": "manual_review",
                "detail": detail, "attempts": attempts,
            }
        except TransientTransportError as exc:
            detail = str(exc)[:1500]
            retry_after = getattr(exc, "retry_after", None)
            # FloodWait and expired file references are self-healing Telegram
            # rate limits: they never exhaust a unit's attempts (a unit with
            # thousands of parts hits them many times by design).  Every other
            # transient error keeps the configured max_attempts policy.
            self_healing = retry_after is not None
            if attempts >= self.cfg.max_attempts and not self_healing:
                with dbm.transaction(self.conn):
                    self.conn.execute(
                        "UPDATE units SET status=?, last_error=?, next_attempt_at=NULL, updated_at=? "
                        "WHERE unit_key=?",
                        (C.UNIT_PAUSED, detail, dbm.utc_now_str(self.cfg.now_ts()), unit_key),
                    )
                    dbm.log_event(
                        self.conn, "unit.paused_exhausted", unit_key=unit_key,
                        detail={"error": detail, "attempts": attempts}, now_ts=self.cfg.now_ts(),
                    )
                return {
                    "unit_key": unit_key, "outcome": "paused", "pause_kind": "exhausted",
                    "detail": detail, "attempts": attempts,
                }
            if self_healing:
                delay = min(max(float(retry_after), 15.0), self.cfg.backoff_max)
            else:
                delay = min(self.cfg.backoff_base * (2 ** (attempts - 1)), self.cfg.backoff_max)
                if retry_after is not None:
                    delay = max(delay, float(retry_after))
            delay = max(0.0, delay)
            next_at = self.cfg.now_ts() + delay
            with dbm.transaction(self.conn):
                self.conn.execute(
                    "UPDATE units SET status=?, last_error=?, next_attempt_at=?, updated_at=? "
                    "WHERE unit_key=?",
                    (C.UNIT_RETRY_WAIT, detail, next_at, dbm.utc_now_str(self.cfg.now_ts()), unit_key),
                )
                dbm.log_event(
                    self.conn, "unit.retry_wait", unit_key=unit_key,
                    detail={
                        "error": detail, "attempts": attempts,
                        "retry_after": delay, "next_attempt_at": next_at,
                    },
                    now_ts=self.cfg.now_ts(),
                )
            return {
                "unit_key": unit_key, "outcome": "retry_wait", "detail": detail,
                "attempts": attempts, "next_attempt_at": next_at,
            }
        except Exception as exc:  # unexpected/local failure: pause, never skip
            detail = repr(exc)[:1500]
            with dbm.transaction(self.conn):
                self.conn.execute(
                    "UPDATE units SET status=?, last_error=?, next_attempt_at=NULL, updated_at=? "
                    "WHERE unit_key=?",
                    (C.UNIT_PAUSED, detail, dbm.utc_now_str(self.cfg.now_ts()), unit_key),
                )
                dbm.log_event(
                    self.conn, "unit.unexpected_error", unit_key=unit_key,
                    detail={"error": detail}, now_ts=self.cfg.now_ts(),
                )
            return {
                "unit_key": unit_key, "outcome": "paused", "pause_kind": "unexpected",
                "detail": detail, "attempts": attempts,
            }

    # ------------------------------------------------------------------
    # Unit body
    # ------------------------------------------------------------------
    def _source_info(self, unit: sqlite3.Row, members: list[sqlite3.Row]) -> dict[str, Any]:
        first = members[0]
        return {
            "unit_key": unit["unit_key"],
            "source_file": unit["source_name"],
            "source_stt": int(first["stt"]),
            "source_mid": int(first["message_id"]),
            "chat_id": int(first["chat_id"]),
        }

    def _process_unit_inner(self, unit_key: str, now: float) -> dict[str, Any]:
        unit = self.conn.execute("SELECT * FROM units WHERE unit_key=?", (unit_key,)).fetchone()
        members = planner.unit_members(self.conn, unit_key)
        work = UnitWorkDirs(self.cfg.data_dir, unit_key)
        if not members:
            self._record_archive_error(
                unit_key, unit["source_name"], None, C.ERR_GROUP_CORRUPT,
                "Unit không có dòng nguồn nào trong Downloads", now,
            )
            return self._finish_unit(unit_key, work, now)

        stats: dict[str, int] = {"posted": 0, "duplicates": 0, "rejected": 0, "invalid": 0}

        # --- content: download sources, then extract / split / verify one
        # origin at a time.  Ready parts are posted between origins so a large
        # 7z never has to be fully extracted before the first upload starts
        # and already-posted parts are deleted from disk immediately.
        if not int(unit["content_done"]):
            if unit["kind"] == C.KIND_7Z_MULTI:
                analysis = planner.unit_set_analysis(self.conn, unit_key)
                if not analysis["complete"]:
                    self._record_missing_volume_error(unit, members, analysis, now)
                    return self._finish_unit(unit_key, work, now)

            source_files = self._ensure_sources(unit, members, work, now)
            if source_files is None:
                unit = self._reload_unit(unit_key)
                self._merge_post_stats(stats, self._post_ready_parts(unit, members, work))
                return self._finish_unit(unit_key, work, now, stats)

            prepared = self._prepare_content(unit, members, source_files, now)
            if prepared is None:
                unit = self._reload_unit(unit_key)
                self._merge_post_stats(stats, self._post_ready_parts(unit, members, work))
                return self._finish_unit(unit_key, work, now, stats)

            specs, nested, top_archive, solid = prepared
            info = self._source_info(unit, members)
            existing = {
                row["origin_key"]: row
                for row in self.conn.execute(
                    "SELECT * FROM origin_items WHERE unit_key=?", (unit_key,)
                )
            }
            remaining = [
                spec for spec in specs
                if existing.get(spec.origin_key) is None
                or existing[spec.origin_key]["status"] not in (
                    C.ORIGIN_DONE, C.ORIGIN_EXPANDED, C.ORIGIN_FAILED,
                )
            ]
            # Bounded lookahead: collect enough ready parts to fill every
            # sender lane, then post that batch before extracting the next
            # origins.  With one lane this is simply extract -> post -> extract.
            lanes = max(1, int(self.cfg.max_parallel_posts or 1))
            if not remaining:
                self._mark_content_done(unit_key, len(specs))

            def after_origin(index: int) -> None:
                is_last = index == len(remaining) - 1
                if is_last:
                    # Mark content complete BEFORE posting the final batch so
                    # a transient send failure resumes at posting without
                    # re-downloading sources or re-testing the archive.
                    self._mark_content_done(unit_key, len(specs))
                ready = self._ready_or_posting_count(unit_key)
                if ready > 0 and (is_last or ready >= lanes):
                    self._merge_post_stats(
                        stats, self._post_ready_parts(self._reload_unit(unit_key), members, work)
                    )

            can_batch = (
                nested
                and solid
                and bool(remaining)
                and int(self.cfg.solid_batch_max_bytes) > 0
                and callable(getattr(self.toolbox, "extract_members", None))
            )
            if can_batch:
                self._process_solid_origins(
                    unit_key, remaining, top_archive, work,
                    info["source_file"], info["source_mid"], now, after_origin,
                )
            else:
                for index, spec in enumerate(remaining):
                    self._process_origin_member(
                        unit_key, spec, top_archive, nested, work,
                        info["source_file"], info["source_mid"], now,
                    )
                    after_origin(index)
            unit = self._reload_unit(unit_key)

        # --- posting: resume path (content_done=1) or final reconciliation.
        self._merge_post_stats(stats, self._post_ready_parts(unit, members, work))
        return self._finish_unit(unit_key, work, now, stats)

    def _reload_unit(self, unit_key: str) -> sqlite3.Row:
        return self.conn.execute("SELECT * FROM units WHERE unit_key=?", (unit_key,)).fetchone()

    def _mark_content_done(self, unit_key: str, origins: int) -> None:
        with dbm.transaction(self.conn):
            self.conn.execute(
                "UPDATE units SET content_done=1, updated_at=? WHERE unit_key=?",
                (dbm.utc_now_str(self.cfg.now_ts()), unit_key),
            )
            dbm.log_event(
                self.conn, "unit.content_done", unit_key=unit_key,
                detail={"origins": origins},
                now_ts=self.cfg.now_ts(),
            )

    @staticmethod
    def _merge_post_stats(total: dict[str, int], stats: dict[str, int] | None) -> None:
        for key, value in (stats or {}).items():
            total[key] = int(total.get(key, 0)) + int(value)

    def _ready_or_posting_count(self, unit_key: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM output_parts WHERE unit_key=? AND status IN (?, ?)",
            (unit_key, C.PART_READY, C.PART_POSTING),
        ).fetchone()
        return int(row["n"])

    # ------------------------------------------------------------------
    # Content processing
    # ------------------------------------------------------------------
    def _ensure_sources(
        self,
        unit: sqlite3.Row,
        members: list[sqlite3.Row],
        work: UnitWorkDirs,
        now: float,
    ) -> list[Path] | None:
        """Download every source row in order; ``None`` means a handled permanent failure."""
        unit_key = unit["unit_key"]
        sources_dir = work.sources
        sources_dir.mkdir(parents=True, exist_ok=True)
        source_files: list[Path] = []
        for m in members:
            file_name = safe_basename(m["file_name"])
            dest = sources_dir / file_name
            expected = int(m["size_bytes"])
            if dest.is_file() and dest.stat().st_size == expected:
                source_files.append(dest)
                continue
            if dest.exists():
                dest.unlink()
            try:
                got = self.transport.download_document(
                    int(m["chat_id"]), int(m["message_id"]), dest
                )
            except PermanentTransportError as exc:
                dest.unlink(missing_ok=True)
                if unit["kind"] == C.KIND_7Z_MULTI:
                    self._record_archive_error(
                        unit_key, unit["source_name"], int(m["message_id"]),
                        C.ERR_GROUP_MISSING_VOLUME,
                        f"Không tải được phần {m['file_name']}: {str(exc)[:1200]}",
                        now, failing_part=m["file_name"],
                    )
                else:
                    self._record_archive_error(
                        unit_key, m["file_name"], int(m["message_id"]),
                        C.ERR_GROUP_CORRUPT,
                        f"Không tải được file nguồn: {str(exc)[:1200]}",
                        now, failing_part=m["file_name"],
                    )
                return None
            except TransientTransportError:
                dest.unlink(missing_ok=True)
                raise
            if not dest.is_file() or dest.stat().st_size != expected or (
                got is not None and int(got) != expected
            ):
                actual = dest.stat().st_size if dest.exists() else None
                dest.unlink(missing_ok=True)
                raise TransientTransportError(
                    f"Kích thước tải về không khớp {m['file_name']}: mong đợi {expected}, "
                    f"nhận {actual if actual is not None else got}"
                )
            with dbm.transaction(self.conn):
                self.conn.execute(
                    "UPDATE unit_members SET state='downloaded' WHERE unit_key=? AND download_stt=?",
                    (unit_key, m["stt"]),
                )
            source_files.append(dest)
        return source_files

    def _prepare_content(
        self,
        unit: sqlite3.Row,
        members: list[sqlite3.Row],
        source_files: list[Path],
        now: float,
    ) -> tuple[list[OriginSpec], bool, Path, bool] | None:
        """Validate the top-level source and list the origins to process.

        Returns ``(specs, nested, top_archive, solid)`` or ``None`` when an
        archive level failure was recorded (with ``content_done`` already
        set).  No extraction happens here; origins are processed one at a
        time (or in solid-7z batches, see D22).
        """
        unit_key = unit["unit_key"]
        info = self._source_info(unit, members)
        source_file = info["source_file"]
        source_mid = info["source_mid"]
        kind = unit["kind"]

        if kind not in (C.KIND_EDZ, C.KIND_7Z_SINGLE, C.KIND_7Z_MULTI):
            self._record_archive_error(
                unit_key, source_file, source_mid, C.ERR_GROUP_UNSUPPORTED,
                f"Loại không hỗ trợ: {kind}", now,
            )
            return None

        top_archive = source_files[0]
        top_is_edz = kind == C.KIND_EDZ
        top_display = safe_basename(members[0]["file_name"])

        # Guarded listing + integrity test of the top-level source.
        try:
            listing = self.toolbox.list_archive(top_archive)
        except ToolError as exc:
            if _is_infra_tool_error(exc):
                raise TransientTransportError(f"Lỗi công cụ khi đọc {source_file}: {exc}") from exc
            self._record_archive_error(
                unit_key, source_file, source_mid, C.ERR_GROUP_CORRUPT,
                f"Không đọc được / file hỏng: {str(exc)[:1200]}", now,
            )
            return None
        if not _archive_test_cached(top_archive):
            try:
                test_ok, test_detail = self.toolbox.test_archive(top_archive)
            except ToolError as exc:
                if _is_infra_tool_error(exc):
                    raise TransientTransportError(f"Lỗi công cụ khi kiểm tra {source_file}: {exc}") from exc
                test_ok, test_detail = False, str(exc)
            if not test_ok:
                self._record_archive_error(
                    unit_key, source_file, source_mid, C.ERR_GROUP_CORRUPT,
                    f"7z test thất bại: {test_detail[:1200]}", now,
                )
                return None
            _mark_archive_tested(top_archive)

        if listing.nested_edz:
            # 7z archive or EDZ bundle containing ready-made EDZ files.
            specs = [
                OriginSpec(
                    origin_key=f"o{idx:03d}",
                    member_path=member.path,
                    display_name=safe_basename(member.path),
                    size_bytes=int(member.size),
                )
                for idx, member in enumerate(listing.nested_edz)
            ]
            return specs, True, top_archive, bool(listing.solid)
        if top_is_edz:
            return [
                OriginSpec(
                    origin_key="o000",
                    member_path=None,
                    display_name=top_display,
                    local_path=top_archive,
                )
            ], False, top_archive, bool(listing.solid)
        self._record_archive_error(
            unit_key, source_file, source_mid, C.ERR_GROUP_NO_EDZ,
            "File 7z không chứa tệp EDZ nào", now,
        )
        return None

    def _process_origin_member(
        self,
        unit_key: str,
        spec: OriginSpec,
        top_archive: Path,
        nested: bool,
        work: UnitWorkDirs,
        source_file: str,
        source_mid: int,
        now: float,
    ) -> None:
        """Extract one nested EDZ member (or use the direct EDZ) and register its parts."""
        origin_dir = work.origin_dir(spec.origin_key)
        if origin_dir.exists():
            shutil.rmtree(origin_dir)
        origin_dir.mkdir(parents=True, exist_ok=True)
        # Stale uncommitted outputs can exist after a crash mid-origin.
        stale_parts = work.parts_dir(spec.origin_key)
        if stale_parts.exists():
            shutil.rmtree(stale_parts)
        local_edz: Path
        if nested:
            member_path = spec.member_path or ""
            local_edz = origin_dir / spec.display_name
            try:
                self.toolbox.extract_member(top_archive, member_path, local_edz)
            except ToolError as exc:
                if _is_infra_tool_error(exc):
                    raise TransientTransportError(f"Lỗi công cụ khi giải nén {member_path}: {exc}") from exc
                self._record_whole_origin_failure(
                    unit_key, spec.origin_key, member_path, spec.display_name,
                    source_file, source_mid, C.ERR_GROUP_CORRUPT,
                    f"7z không giải nén được: {str(exc)[:1200]}", False, now,
                )
                return
            if not local_edz.is_file() or local_edz.stat().st_size != spec.size_bytes:
                local_edz.unlink(missing_ok=True)
                self._record_whole_origin_failure(
                    unit_key, spec.origin_key, member_path, spec.display_name,
                    source_file, source_mid, C.ERR_GROUP_CORRUPT,
                    "Kích thước EDZ giải nén không khớp danh sách 7z", False, now,
                )
                return
        else:
            assert spec.local_path is not None
            local_edz = spec.local_path
        self._process_origin_edz(
            unit_key, spec, local_edz, work, source_file, source_mid,
            whole_failure_archive_level=(not nested and top_archive == spec.local_path), now=now,
        )

    def _process_solid_origins(
        self,
        unit_key: str,
        remaining: list[OriginSpec],
        top_archive: Path,
        work: UnitWorkDirs,
        source_file: str,
        source_mid: int,
        now: float,
        after_origin: Callable[[int], None],
    ) -> None:
        """Extract nested EDZs from a solid 7z in batches and process in order.

        ``7z x -so ... <member>`` restarts a solid block for every call, so
        the per-member cost grows with the member position and a large solid
        archive costs O(N^2).  Each batch here is extracted once into
        ``work.solid_dir``, then the same per-origin flow (inspect, split,
        verify, register, interleaved post) runs on the extracted files and
        removes each one.  A non-infrastructure batch failure falls back to
        the per-member path so error semantics are unchanged (D22).
        """
        batch_root = work.solid_dir
        index = 0
        while index < len(remaining):
            plan = self._solid_batch_plan(remaining, index, work)
            if plan is None:
                spec = remaining[index]
                self._process_origin_member(
                    unit_key, spec, top_archive, True, work,
                    source_file, source_mid, now,
                )
                after_origin(index)
                index += 1
                continue

            batch, batch_bytes = plan
            member_paths = [spec.member_path or "" for spec in batch]
            # Keep already-extracted members across transient unit retries
            # (for example a FloodWait while posting).  A batch directory left
            # by an interrupted attempt still holds the not-yet-processed
            # members, so the next attempt only extracts missing/wrong-size
            # members instead of decoding the solid block all over again.
            # The stamp ties that cache to the exact source file; a changed
            # source invalidates the whole batch.
            source_stamp = _archive_test_stamp(top_archive) or ""
            stamp_path = work.root / "solid.stamp"
            try:
                stamp_matches = stamp_path.read_text(encoding="utf-8").strip() == source_stamp
            except OSError:
                stamp_matches = False
            if not stamp_matches:
                shutil.rmtree(batch_root, ignore_errors=True)
                try:
                    stamp_path.write_text(source_stamp, encoding="utf-8")
                except OSError:
                    pass
            batch_root.mkdir(parents=True, exist_ok=True)
            missing: list[str] = []
            unsafe_path = False
            for spec in batch:
                member_path = spec.member_path or ""
                if not safe_member(member_path):
                    unsafe_path = True
                    break
                local_edz = batch_root / member_path
                if _extracted_matches(local_edz, int(spec.size_bytes)):
                    continue
                if local_edz.is_file():
                    try:
                        local_edz.unlink()
                    except OSError:
                        pass
                missing.append(member_path)
            if unsafe_path:
                # Let RealToolbox.extract_members reject the unsafe path so
                # fallback semantics match an unsanitized first attempt.
                shutil.rmtree(batch_root, ignore_errors=True)
                batch_root.mkdir(parents=True, exist_ok=True)
                missing = list(member_paths)
            reused = len(batch) - len(missing)
            keep_for_resume = False
            try:
                extracted = True
                if missing:
                    try:
                        self.toolbox.extract_members(top_archive, missing, batch_root)
                    except ToolError as exc:
                        if _is_infra_tool_error(exc):
                            raise TransientTransportError(
                                f"Lỗi công cụ khi giải nén {source_file}: {exc}"
                            ) from exc
                        extracted = False
                        with dbm.transaction(self.conn):
                            dbm.log_event(
                                self.conn, "solid.batch_fallback", unit_key=unit_key,
                                detail={
                                    "origins": len(batch), "bytes": batch_bytes,
                                    "missing": len(missing),
                                    "error": str(exc)[:500],
                                },
                                now_ts=self.cfg.now_ts(),
                            )
                if extracted:
                    with dbm.transaction(self.conn):
                        dbm.log_event(
                            self.conn,
                            "solid.batch" if missing else "solid.batch_reused",
                            unit_key=unit_key,
                            detail={
                                "origins": len(batch), "bytes": batch_bytes,
                                "first": batch[0].origin_key,
                                "last": batch[-1].origin_key,
                                "reused": reused, "extracted": len(missing),
                            },
                            now_ts=self.cfg.now_ts(),
                        )
                    for offset, spec in enumerate(batch):
                        position = index + offset
                        local_edz = batch_root / (spec.member_path or "")
                        if _extracted_matches(local_edz, int(spec.size_bytes)):
                            self._process_origin_edz(
                                unit_key, spec, local_edz, work, source_file, source_mid,
                                whole_failure_archive_level=False, now=now,
                            )
                        else:
                            local_edz.unlink(missing_ok=True)
                            self._record_whole_origin_failure(
                                unit_key, spec.origin_key, spec.member_path or "",
                                spec.display_name, source_file, source_mid,
                                C.ERR_GROUP_CORRUPT,
                                "Kích thước EDZ giải nén không khớp danh sách 7z",
                                False, now,
                            )
                        after_origin(position)
                else:
                    if batch_root.exists():
                        shutil.rmtree(batch_root, ignore_errors=True)
                    for offset, spec in enumerate(batch):
                        position = index + offset
                        self._process_origin_member(
                            unit_key, spec, top_archive, True, work,
                            source_file, source_mid, now,
                        )
                        after_origin(position)
            except TransientTransportError:
                keep_for_resume = True
                raise
            finally:
                if not keep_for_resume and batch_root.exists():
                    shutil.rmtree(batch_root, ignore_errors=True)
            index += len(batch)

    def _solid_batch_plan(
        self, specs: list[OriginSpec], start: int, work: UnitWorkDirs
    ) -> tuple[list[OriginSpec], int] | None:
        """Pick the next consecutive batch of members that fits all budgets."""
        max_bytes = int(self.cfg.solid_batch_max_bytes)
        if max_bytes <= 0:
            return None
        free = _disk_free_bytes(work.root)
        budget = min(max_bytes, free - int(self.cfg.solid_batch_min_free_bytes))
        if budget <= 0:
            return None
        max_members = max(1, int(self.cfg.solid_batch_max_members))
        max_arg_bytes = max(1024, int(self.cfg.solid_batch_max_arg_bytes))
        batch: list[OriginSpec] = []
        seen_paths: set[str] = set()
        total = 0
        arg_bytes = 0
        for spec in specs[start:]:
            member_path = spec.member_path or ""
            path_bytes = len(member_path.encode("utf-8")) + 1
            size = max(0, int(spec.size_bytes))
            if not batch:
                if size > budget or path_bytes > max_arg_bytes:
                    return None
            elif (
                total + size > budget
                or len(batch) >= max_members
                or arg_bytes + path_bytes > max_arg_bytes
                or member_path in seen_paths
            ):
                break
            batch.append(spec)
            seen_paths.add(member_path)
            total += size
            arg_bytes += path_bytes
        if not batch:
            return None
        return batch, total

    def _process_origin_edz(
        self,
        unit_key: str,
        spec: OriginSpec,
        local_edz: Path,
        work: UnitWorkDirs,
        source_file: str,
        source_mid: int,
        *,
        whole_failure_archive_level: bool,
        now: float,
    ) -> None:
        origin_key = spec.origin_key
        display = spec.display_name

        def whole_fail(group: str, reason: str) -> None:
            # Nested EDZ members are deleted immediately; a top-level direct
            # EDZ source is only removed during unit cleanup.
            if not whole_failure_archive_level:
                local_edz.unlink(missing_ok=True)
            self._record_whole_origin_failure(
                unit_key, origin_key, spec.member_path or "", display,
                source_file, source_mid, group, reason,
                whole_failure_archive_level, now,
            )

        # 1. EDZ structural inspection (and 7z integrity as an EDZ container).
        try:
            test_ok, test_detail = self.toolbox.test_archive(local_edz)
            if not test_ok:
                whole_fail(C.ERR_GROUP_CORRUPT, f"EDZ hỏng (7z test thất bại): {test_detail[:1000]}")
                return
            inspection: EdzInspection = self.toolbox.inspect_edz(local_edz)
        except ToolError as exc:
            if _is_infra_tool_error(exc):
                raise TransientTransportError(f"Lỗi công cụ khi kiểm tra EDZ {display}: {exc}") from exc
            whole_fail(C.ERR_GROUP_CORRUPT, f"Không đọc được EDZ: {str(exc)[:1200]}")
            return
        if inspection.part_packages < 1:
            whole_fail(C.ERR_GROUP_CORRUPT, "EDZ không có part package nào")
            return

        parts_dir = work.parts_dir(origin_key)

        # 2. Single-part EDZ: verify and post as-is.
        if inspection.part_packages == 1:
            try:
                verify_ok, verify_detail = self.toolbox.verify_edz(local_edz)
            except ToolError as exc:
                if _is_infra_tool_error(exc):
                    raise TransientTransportError(f"Lỗi công cụ khi verify {display}: {exc}") from exc
                verify_ok, verify_detail = False, str(exc)
            if not verify_ok:
                whole_fail(
                    C.ERR_GROUP_SPLIT_VERIFY,
                    f"edzsplit verify thất bại: {verify_detail[:1200]}",
                )
                return
            parts_dir.mkdir(parents=True, exist_ok=True)
            final_path = parts_dir / display
            if final_path.exists():
                final_path.unlink()
            try:
                size = local_edz.stat().st_size
                os.replace(local_edz, final_path)
            except OSError:
                shutil.move(str(local_edz), str(final_path))
                size = final_path.stat().st_size
            if size <= 0:
                final_path.unlink(missing_ok=True)
                whole_fail(C.ERR_GROUP_INVALID_OUTPUT, "EDZ đầu ra rỗng (0 byte)")
                return
            digest = sha256_file(final_path)
            with dbm.transaction(self.conn):
                self._upsert_origin(
                    unit_key, origin_key, display, spec.member_path or "", source_file,
                    size, C.ORIGIN_DONE,
                )
                self._insert_output_part(
                    unit_key, origin_key, spec.member_path or "", display, source_file,
                    final_path, size, digest,
                )
                dbm.log_event(
                    self.conn, "origin.ready", unit_key=unit_key, part_name=display,
                    message_id=source_mid,
                    detail={"origin_key": origin_key, "single_part": True},
                    now_ts=self.cfg.now_ts(),
                )

        # 3. Multi-part EDZ: edzsplit split --closure full --strict-part.
        else:
            split_dir = work.origin_dir(origin_key) / "split"
            split_dir.mkdir(parents=True, exist_ok=True)
            logs_dir = Path(self.cfg.data_dir) / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            try:
                source_sha = sha256_file(local_edz)
            except OSError:
                source_sha = hashlib.sha1(display.encode("utf-8")).hexdigest()
            log_path = logs_dir / f"split-{source_sha[:16]}.jsonl"
            try:
                rc, detail = self.toolbox.split_edz(local_edz, split_dir, log_path)
            except ToolError as exc:
                if _is_infra_tool_error(exc):
                    raise TransientTransportError(f"Lỗi công cụ khi split {display}: {exc}") from exc
                whole_fail(C.ERR_GROUP_SPLIT_VERIFY, f"edzsplit split lỗi: {str(exc)[:1200]}")
                return
            if rc != 0:
                whole_fail(
                    C.ERR_GROUP_SPLIT_VERIFY,
                    f"edzsplit split thất bại (rc={rc}): {detail[:1200]}",
                )
                return
            outputs = sorted(
                [
                    p for p in split_dir.iterdir()
                    if p.is_file() and p.name.lower().endswith(".edz")
                ],
                key=lambda p: natural_key(p.name),
            )
            if not outputs:
                whole_fail(C.ERR_GROUP_SPLIT_VERIFY, "edzsplit không tạo ra tệp EDZ nào")
                return

            valid: list[dict[str, Any]] = []
            failed: list[dict[str, str]] = []
            parts_dir.mkdir(parents=True, exist_ok=True)
            for output in outputs:
                raw_name = output.name
                try:
                    size = output.stat().st_size
                except OSError:
                    size = 0
                try:
                    out_name = safe_basename(raw_name)
                except ValueError:
                    output.unlink(missing_ok=True)
                    failed.append({
                        "part_name": raw_name,
                        "group": C.ERR_GROUP_INVALID_OUTPUT,
                        "reason": "Tên output không an toàn",
                        "size": size,
                    })
                    continue
                failure: tuple[str, str] | None = None
                if size <= 0:
                    failure = (C.ERR_GROUP_INVALID_OUTPUT, "Output rỗng (0 byte)")
                if failure is None:
                    try:
                        ok, vdetail = self.toolbox.test_archive(output)
                    except ToolError as exc:
                        if _is_infra_tool_error(exc):
                            raise TransientTransportError(
                                f"Lỗi công cụ khi kiểm tra output {out_name}: {exc}"
                            ) from exc
                        ok, vdetail = False, str(exc)
                    if not ok:
                        failure = (C.ERR_GROUP_SPLIT_VERIFY, f"7z test output thất bại: {vdetail[:800]}")
                if failure is None:
                    try:
                        ok, vdetail = self.toolbox.verify_edz(output)
                    except ToolError as exc:
                        if _is_infra_tool_error(exc):
                            raise TransientTransportError(
                                f"Lỗi công cụ khi verify output {out_name}: {exc}"
                            ) from exc
                        ok, vdetail = False, str(exc)
                    if not ok:
                        failure = (C.ERR_GROUP_SPLIT_VERIFY, f"edzsplit verify output thất bại: {vdetail[:800]}")
                if failure is None:
                    try:
                        out_inspect = self.toolbox.inspect_edz(output)
                    except ToolError as exc:
                        if _is_infra_tool_error(exc):
                            raise TransientTransportError(
                                f"Lỗi công cụ khi inspect output {out_name}: {exc}"
                            ) from exc
                        failure = (C.ERR_GROUP_SPLIT_VERIFY, f"edzsplit inspect output thất bại: {str(exc)[:800]}")
                    else:
                        if out_inspect.part_packages != 1:
                            failure = (
                                C.ERR_GROUP_INVALID_OUTPUT,
                                f"Output có {out_inspect.part_packages} part package, yêu cầu đúng 1",
                            )
                if failure is not None:
                    output.unlink(missing_ok=True)
                    failed.append({
                        "part_name": out_name,
                        "group": failure[0],
                        "reason": failure[1],
                        "size": size,
                    })
                    continue
                final_path = parts_dir / out_name
                if final_path.exists():
                    final_path.unlink()
                os.replace(output, final_path)
                digest = sha256_file(final_path)
                valid.append({
                    "part_name": out_name, "path": final_path, "size": size, "sha256": digest,
                })

            origin_status = C.ORIGIN_EXPANDED if valid else C.ORIGIN_FAILED
            with dbm.transaction(self.conn):
                self._upsert_origin(
                    unit_key, origin_key, display, spec.member_path or "", source_file,
                    valid[0]["size"] if len(valid) == 1 else 0, origin_status,
                )
                for item in valid:
                    self._insert_output_part(
                        unit_key, origin_key, spec.member_path or "", item["part_name"],
                        source_file, item["path"], item["size"], item["sha256"],
                    )
                for item in failed:
                    e_stt = dbm.insert_error(
                        self.conn,
                        error_group=item["group"],
                        file_part=item["part_name"],
                        source_file=source_file,
                        message_id=source_mid,
                        reason=item["reason"][:2000],
                        status=C.ERR_STATUS_PART_DELETED,
                        occurred_utc=dbm.utc_now_str(now),
                        note=f"Nguồn: {display}" + (f" ({spec.member_path})" if spec.member_path else ""),
                    )
                    self.conn.execute(
                        "INSERT INTO error_links(error_stt, unit_key, part_name, final_status, "
                        "resolved, created_at) VALUES(?,?,?,?,0,?)",
                        (e_stt, unit_key, item["part_name"],
                         C.ERR_STATUS_PART_AND_SOURCE_DELETED, dbm.utc_now_str(now)),
                    )
                    # Keep an audit row for the failed output even though its
                    # file was deleted; it is never picked up for posting.
                    self._insert_output_part(
                        unit_key, origin_key, spec.member_path or "", item["part_name"],
                        source_file, "", int(item.get("size") or 0), "",
                        status=C.PART_ERROR_DELETED, error_stt=e_stt,
                    )
                dbm.log_event(
                    self.conn, "origin.split_done", unit_key=unit_key,
                    message_id=source_mid,
                    detail={
                        "origin_key": origin_key, "origin": display,
                        "valid_parts": len(valid), "failed_parts": len(failed),
                    },
                    now_ts=self.cfg.now_ts(),
                )
        # Remove extracted nested EDZ copies once their parts are registered.
        # A top-level direct EDZ source stays until _finish_unit deletes the
        # whole source tree after every part has been processed.
        if not whole_failure_archive_level:
            local_edz.unlink(missing_ok=True)

    # -- content DB helpers ---------------------------------------------
    def _upsert_origin(
        self, unit_key: str, origin_key: str, origin_name: str, origin_member: str,
        source_file: str, size_bytes: int, status: str,
    ) -> None:
        self.conn.execute(
            "INSERT INTO origin_items(unit_key, origin_key, origin_name, origin_member, "
            "source_file, size_bytes, status, updated_at) VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(unit_key, origin_key) DO UPDATE SET "
            "origin_name=excluded.origin_name, origin_member=excluded.origin_member, "
            "size_bytes=excluded.size_bytes, status=excluded.status, updated_at=excluded.updated_at",
            (
                unit_key, origin_key, origin_name, origin_member, source_file,
                int(size_bytes), status, dbm.utc_now_str(self.cfg.now_ts()),
            ),
        )

    def _insert_output_part(
        self, unit_key: str, origin_key: str, origin_member: str, part_name: str,
        source_file: str, path: Path | str, size_bytes: int, sha256: str,
        *, status: str = C.PART_READY, error_stt: int | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO output_parts(unit_key, origin_key, origin_member, part_name, "
            "part_name_norm, source_file, local_path, size_bytes, sha256, status, error_stt, "
            "updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                unit_key, origin_key, origin_member, part_name, normalize_name(part_name),
                source_file, str(path) if path else "", int(size_bytes), sha256,
                status, error_stt, dbm.utc_now_str(self.cfg.now_ts()),
            ),
        )

    def _record_whole_origin_failure(
        self, unit_key: str, origin_key: str, origin_member: str, failing_part: str,
        source_file: str, source_mid: int | None, group: str, reason: str,
        archive_level: bool, now: float,
    ) -> None:
        final_status = C.ERR_STATUS_SOURCE_DELETED if archive_level else C.ERR_STATUS_PART_AND_SOURCE_DELETED
        with dbm.transaction(self.conn):
            e_stt = dbm.insert_error(
                self.conn,
                error_group=group,
                file_part=failing_part,
                source_file=source_file,
                message_id=source_mid,
                reason=reason[:2000],
                status=C.ERR_STATUS_PART_DELETED,
                occurred_utc=dbm.utc_now_str(now),
                note=f"Nguồn: {source_file}",
            )
            self.conn.execute(
                "INSERT INTO error_links(error_stt, unit_key, part_name, final_status, "
                "resolved, created_at) VALUES(?,?,?,?,0,?)",
                (e_stt, unit_key, failing_part, final_status, dbm.utc_now_str(now)),
            )
            self._upsert_origin(
                unit_key, origin_key, failing_part, origin_member, source_file,
                0, C.ORIGIN_FAILED,
            )
            dbm.log_event(
                self.conn, "origin.failed", unit_key=unit_key, part_name=failing_part,
                message_id=source_mid,
                detail={"origin_key": origin_key, "error_stt": e_stt, "group": group, "reason": reason[:500]},
                now_ts=now,
            )

    def _record_archive_error(
        self, unit_key: str, source_file: str, source_mid: int | None, group: str,
        reason: str, now: float, *, failing_part: str | None = None,
    ) -> None:
        failing = failing_part or source_file
        with dbm.transaction(self.conn):
            e_stt = dbm.insert_error(
                self.conn,
                error_group=group,
                file_part=failing,
                source_file=source_file,
                message_id=source_mid,
                reason=reason[:2000],
                status=C.ERR_STATUS_PART_DELETED,
                occurred_utc=dbm.utc_now_str(now),
                note=f"Nguồn: {source_file}",
            )
            self.conn.execute(
                "INSERT INTO error_links(error_stt, unit_key, part_name, final_status, "
                "resolved, created_at) VALUES(?,?,?,?,0,?)",
                (e_stt, unit_key, failing, C.ERR_STATUS_SOURCE_DELETED, dbm.utc_now_str(now)),
            )
            self.conn.execute(
                "UPDATE units SET content_done=1, updated_at=? WHERE unit_key=?",
                (dbm.utc_now_str(self.cfg.now_ts()), unit_key),
            )
            dbm.log_event(
                self.conn, "unit.archive_error", unit_key=unit_key, part_name=failing,
                message_id=source_mid,
                detail={"error_stt": e_stt, "group": group, "reason": reason[:500]},
                now_ts=now,
            )

    def _record_missing_volume_error(
        self, unit: sqlite3.Row, members: list[sqlite3.Row], analysis: dict[str, Any], now: float
    ) -> None:
        unit_key = unit["unit_key"]
        set_name = unit["source_name"]
        source_mid = int(members[0]["message_id"])
        missing = analysis.get("missing") or []
        failing_parts: list[str] = [f"{set_name}.{n:03d}" for n in missing]
        notes: list[str] = []
        if missing:
            notes.append("Thiếu phần: " + ", ".join(f"{n:03d}" for n in missing))
        if analysis.get("duplicates"):
            notes.append("Phần trùng: " + ", ".join(str(x) for x in analysis["duplicates"]))
        if analysis.get("unparsable"):
            notes.append("STT không đọc được số phần: " + ", ".join(str(x) for x in analysis["unparsable"]))
        if not failing_parts:
            failing_parts = [set_name]
        reason = "Bộ 7z nhiều phần không đầy đủ: " + "; ".join(notes)
        with dbm.transaction(self.conn):
            for failing in failing_parts:
                e_stt = dbm.insert_error(
                    self.conn,
                    error_group=C.ERR_GROUP_MISSING_VOLUME,
                    file_part=failing,
                    source_file=set_name,
                    message_id=source_mid,
                    reason=reason[:2000],
                    status=C.ERR_STATUS_PART_DELETED,
                    occurred_utc=dbm.utc_now_str(now),
                    note=f"Bộ: {set_name}",
                )
                self.conn.execute(
                    "INSERT INTO error_links(error_stt, unit_key, part_name, final_status, "
                    "resolved, created_at) VALUES(?,?,?,?,0,?)",
                    (e_stt, unit_key, failing, C.ERR_STATUS_SOURCE_DELETED, dbm.utc_now_str(now)),
                )
            self.conn.execute(
                "UPDATE units SET content_done=1, updated_at=? WHERE unit_key=?",
                (dbm.utc_now_str(self.cfg.now_ts()), unit_key),
            )
            dbm.log_event(
                self.conn, "unit.missing_volume", unit_key=unit_key,
                detail={"missing": missing, "duplicates": analysis.get("duplicates"), "errors": len(failing_parts)},
                now_ts=now,
            )

    # ------------------------------------------------------------------
    # Posting
    # ------------------------------------------------------------------
    def _existing_upload(self, message_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM uploads WHERE chat_id=? AND message_id=?",
            (self.cfg.dest_chat_id, int(message_id)),
        ).fetchone()

    def _record_posted(
        self, unit_key: str, members: list[sqlite3.Row], part: sqlite3.Row,
        message_id: int, sent_utc: str | None, *, source_file: str,
    ) -> int:
        info = self._source_info(
            self.conn.execute("SELECT * FROM units WHERE unit_key=?", (unit_key,)).fetchone(),
            members,
        )
        now_text = dbm.utc_now_str(self.cfg.now_ts())
        if sent_utc is None:
            sent_text = now_text
        elif isinstance(sent_utc, (int, float)):
            sent_text = dbm.utc_now_str(float(sent_utc))
        else:
            sent_text = str(sent_utc)
        sent_vn = vn_time_from_utc(sent_text)
        note = (
            f"Nguồn: {source_file} (STT {info['source_stt']}, Message ID {info['source_mid']})"
        )
        with dbm.transaction(self.conn):
            existing = self._existing_upload(message_id)
            if existing is not None:
                stt = int(existing["stt"])
            else:
                stt = dbm.insert_upload(
                    self.conn,
                    file_name=part["part_name"],
                    kind=C.KIND_EDZ,
                    size_bytes=int(part["size_bytes"]),
                    sent_utc=sent_text,
                    sent_vn=sent_vn,
                    message_id=int(message_id),
                    chat_id=self.cfg.dest_chat_id,
                    legacy_status=C.UPLOAD_STATUS_ACK,
                    note=note,
                )
            self.conn.execute(
                "UPDATE output_parts SET status=?, upload_stt=?, updated_at=? WHERE id=?",
                (C.PART_POSTED, stt, now_text, int(part["id"])),
            )
            dbm.log_event(
                self.conn, "part.posted", unit_key=unit_key, part_name=part["part_name"],
                message_id=int(message_id),
                detail={"part_id": int(part["id"]), "upload_stt": stt, "source_file": source_file},
                now_ts=self.cfg.now_ts(),
            )
        return stt

    def _delete_local(self, part: sqlite3.Row) -> None:
        try:
            Path(part["local_path"]).unlink(missing_ok=True)
        except OSError:
            pass

    def _post_ready_parts(
        self, unit: sqlite3.Row, members: list[sqlite3.Row], work: UnitWorkDirs
    ) -> dict[str, int]:
        if int(self.cfg.max_parallel_posts or 1) > 1:
            return self._post_ready_parts_parallel(unit, members)
        return self._post_ready_parts_sequential(unit, members)

    def _post_ready_parts_sequential(
        self, unit: sqlite3.Row, members: list[sqlite3.Row]
    ) -> dict[str, int]:
        unit_key = unit["unit_key"]
        info = self._source_info(unit, members)
        source_mid = info["source_mid"]
        source_file = info["source_file"]
        stats = {"posted": 0, "duplicates": 0, "rejected": 0, "invalid": 0}
        rows = self.conn.execute(
            "SELECT * FROM output_parts WHERE unit_key=? AND status IN (?, ?) ORDER BY origin_key, id",
            (unit_key, C.PART_READY, C.PART_POSTING),
        ).fetchall()
        for initial in rows:
            part = self.conn.execute(
                "SELECT * FROM output_parts WHERE id=?", (int(initial["id"]),)
            ).fetchone()
            part_name = part["part_name"]
            now_text = dbm.utc_now_str(self.cfg.now_ts())

            # --- reconcile posting/ambiguous state first ------------------
            if part["status"] == C.PART_POSTING:
                self._reconcile_posting_part(unit_key, members, part, source_file)
                stats["posted"] += 1
                self._sleep_between_posts()
                continue

            kind, local_path, caption = self._prepare_part_for_send(
                unit_key, members, part, source_file, source_mid, now_text
            )
            if kind == "duplicate":
                stats["duplicates"] += 1
                continue
            if kind == "invalid":
                stats["invalid"] += 1
                continue
            assert local_path is not None and caption is not None

            # --- mark posting before the network call ---------------------
            if not self._mark_posting(unit_key, part, source_mid, now_text):
                continue

            try:
                sent: SentMessage = self.transport.send_document(
                    self.cfg.dest_chat_id, local_path, part_name, caption
                )
            except AmbiguousSendError as exc:
                # Never resend blindly: look for the filename on destination.
                try:
                    found = self.transport.find_message_by_filename(self.cfg.dest_chat_id, part_name)
                except TransientTransportError:
                    raise
                if found is None:
                    raise ManualReviewError(
                        f"Gửi '{part_name}' bị mơ hồ ({str(exc)[:300]}) và chưa thấy trên kênh đích; "
                        "part đang ở trạng thái posting, cần kiểm tra thủ công trước khi gửi lại "
                        "(edz-lite resolve-part)."
                    ) from exc
                self._record_posted(
                    unit_key, members, part, int(found), None, source_file=source_file
                )
                self._delete_local(part)
                stats["posted"] += 1
                self._sleep_between_posts()
                continue
            except PermanentTransportError as exc:
                self._record_output_failure(
                    unit_key, members, part, C.ERR_GROUP_TELEGRAM_REJECTED,
                    f"Telegram từ chối vĩnh viễn: {str(exc)[:1200]}",
                    archive_level_final=False,
                )
                self._delete_local(part)
                stats["rejected"] += 1
                continue
            except TransientTransportError:
                # Clean transient rejection: part was not delivered, retry later.
                self._reset_part_ready(part)
                raise

            self._record_posted(
                unit_key, members, part, int(sent.message_id), sent.sent_utc,
                source_file=source_file,
            )
            self._delete_local(part)
            stats["posted"] += 1
            self._sleep_between_posts()
        return stats

    def _post_ready_parts_parallel(
        self, unit: sqlite3.Row, members: list[sqlite3.Row]
    ) -> dict[str, int]:
        """Post parts concurrently while keeping DB writes on the main thread.

        Worker threads only perform the network send; checking duplicates,
        marking ``posting``, recording results and cleanup all happen here.
        """
        unit_key = unit["unit_key"]
        info = self._source_info(unit, members)
        source_mid = info["source_mid"]
        source_file = info["source_file"]
        stats = {"posted": 0, "duplicates": 0, "rejected": 0, "invalid": 0}
        max_workers = max(1, int(self.cfg.max_parallel_posts))
        rows = self.conn.execute(
            "SELECT * FROM output_parts WHERE unit_key=? AND status IN (?, ?) ORDER BY origin_key, id",
            (unit_key, C.PART_READY, C.PART_POSTING),
        ).fetchall()

        pending: list[sqlite3.Row] = []
        for initial in rows:
            part = self.conn.execute(
                "SELECT * FROM output_parts WHERE id=?", (int(initial["id"]),)
            ).fetchone()
            if part["status"] == C.PART_POSTING:
                self._reconcile_posting_part(unit_key, members, part, source_file)
                stats["posted"] += 1
                self._sleep_between_posts()
            elif part["status"] == C.PART_READY:
                pending.append(part)

        deferred: list[sqlite3.Row] = []
        active: dict[Future, tuple[sqlite3.Row, str]] = {}
        active_names: set[str] = set()
        first_error: BaseException | None = None
        stop = False
        pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="edz-post")

        def submit_part(part: sqlite3.Row) -> str:
            """Return 'submitted', 'consumed' or 'deferred'."""
            if stop or len(active) >= max_workers:
                return "deferred"
            norm = part["part_name_norm"]
            if norm in active_names:
                return "deferred"
            now_text = dbm.utc_now_str(self.cfg.now_ts())
            kind, local_path, caption = self._prepare_part_for_send(
                unit_key, members, part, source_file, source_mid, now_text
            )
            if kind == "duplicate":
                stats["duplicates"] += 1
                return "consumed"
            if kind == "invalid":
                stats["invalid"] += 1
                return "consumed"
            assert local_path is not None and caption is not None
            if not self._mark_posting(unit_key, part, source_mid, now_text):
                return "consumed"
            try:
                future = pool.submit(
                    self.transport.send_document,
                    self.cfg.dest_chat_id, local_path, part["part_name"], caption,
                )
            except Exception:
                self._reset_part_ready(part)
                raise
            active[future] = (part, norm)
            active_names.add(norm)
            return "submitted"

        def pump() -> None:
            i = 0
            while not stop and len(active) < max_workers and i < len(pending):
                outcome = submit_part(pending[i])
                if outcome == "deferred":
                    deferred.append(pending.pop(i))
                    continue
                pending.pop(i)
            j = 0
            while not stop and len(active) < max_workers and j < len(deferred):
                outcome = submit_part(deferred[j])
                if outcome == "deferred":
                    j += 1
                    continue
                deferred.pop(j)

        try:
            pump()
            while active:
                done, _ = wait(list(active.keys()), return_when=FIRST_COMPLETED)
                for future in done:
                    part, norm = active.pop(future)
                    active_names.discard(norm)
                    part_name = part["part_name"]
                    try:
                        sent = future.result()
                    except AmbiguousSendError as exc:
                        stop = True
                        try:
                            found = self.transport.find_message_by_filename(
                                self.cfg.dest_chat_id, part_name
                            )
                        except TransientTransportError as lookup_exc:
                            if first_error is None:
                                first_error = lookup_exc
                            continue
                        if found is None:
                            if not isinstance(first_error, ManualReviewError):
                                first_error = ManualReviewError(
                                    f"Gửi '{part_name}' bị mơ hồ ({str(exc)[:300]}) và chưa thấy trên "
                                    "kênh đích; part đang ở trạng thái posting, cần kiểm tra thủ công "
                                    "trước khi gửi lại (edz-lite resolve-part)."
                                )
                            continue
                        self._record_posted(
                            unit_key, members, part, int(found), None, source_file=source_file
                        )
                        self._delete_local(part)
                        stats["posted"] += 1
                    except PermanentTransportError as exc:
                        self._record_output_failure(
                            unit_key, members, part, C.ERR_GROUP_TELEGRAM_REJECTED,
                            f"Telegram từ chối vĩnh viễn: {str(exc)[:1200]}",
                            archive_level_final=False,
                        )
                        self._delete_local(part)
                        stats["rejected"] += 1
                    except TransientTransportError as exc:
                        stop = True
                        self._reset_part_ready(part)
                        if first_error is None:
                            first_error = exc
                    except Exception as exc:  # unexpected: leave posting for reconcile
                        stop = True
                        if first_error is None:
                            first_error = exc
                    else:
                        self._record_posted(
                            unit_key, members, part, int(sent.message_id), sent.sent_utc,
                            source_file=source_file,
                        )
                        self._delete_local(part)
                        stats["posted"] += 1
                if not stop:
                    pump()
        finally:
            pool.shutdown(wait=True)
        if first_error is not None:
            raise first_error
        return stats

    def _reconcile_posting_part(
        self, unit_key: str, members: list[sqlite3.Row], part: sqlite3.Row, source_file: str
    ) -> int:
        part_name = part["part_name"]
        found = self.transport.find_message_by_filename(self.cfg.dest_chat_id, part_name)
        if found is None:
            raise ManualReviewError(
                f"Tệp '{part_name}' đang ở trạng thái posting nhưng không tìm thấy trên kênh đích; "
                "cần kiểm tra thủ công trước khi gửi lại (edz-lite resolve-part)."
            )
        self._record_posted(unit_key, members, part, int(found), None, source_file=source_file)
        self._delete_local(part)
        return int(found)

    def _reset_part_ready(self, part: sqlite3.Row) -> None:
        with dbm.transaction(self.conn):
            self.conn.execute(
                "UPDATE output_parts SET status=?, updated_at=? WHERE id=? AND status=?",
                (
                    C.PART_READY, dbm.utc_now_str(self.cfg.now_ts()),
                    int(part["id"]), C.PART_POSTING,
                ),
            )

    def _prepare_part_for_send(
        self,
        unit_key: str,
        members: list[sqlite3.Row],
        part: sqlite3.Row,
        source_file: str,
        source_mid: int,
        now_text: str,
    ) -> tuple[str, Path | None, str | None]:
        """Classify and prepare one ready part (main thread only)."""
        part_name = part["part_name"]

        # --- duplicate check immediately before sending ---------------
        if dbm.is_name_uploaded(self.conn, part_name):
            with dbm.transaction(self.conn):
                self.conn.execute(
                    "UPDATE output_parts SET status=?, updated_at=? WHERE id=? AND status=?",
                    (C.PART_DUPLICATE, now_text, int(part["id"]), C.PART_READY),
                )
                dbm.record_duplicate(
                    self.conn,
                    unit_key=unit_key,
                    part_name=part_name,
                    source_file=source_file,
                    size_bytes=int(part["size_bytes"]),
                    detected_at=now_text,
                )
                dbm.log_event(
                    self.conn, "part.duplicate", unit_key=unit_key, part_name=part_name,
                    message_id=source_mid,
                    detail={"part_id": int(part["id"]), "source_file": source_file},
                    now_ts=self.cfg.now_ts(),
                )
            self._delete_local(part)
            return "duplicate", None, None

        # --- defensive integrity check of the local output ------------
        local_path = Path(part["local_path"])
        problem: str | None = None
        if not local_path.is_file():
            problem = "Tệp output cục bộ không tồn tại"
        elif local_path.stat().st_size != int(part["size_bytes"]):
            problem = "Kích thước output cục bộ thay đổi"
        elif part["sha256"] and sha256_file(local_path) != part["sha256"]:
            problem = "SHA-256 output cục bộ thay đổi"
        if problem is not None:
            self._record_output_failure(
                unit_key, members, part, C.ERR_GROUP_INVALID_OUTPUT, problem,
                archive_level_final=False,
            )
            self._delete_local(part)
            return "invalid", None, None

        try:
            caption = self.cfg.caption_template.format(
                file_name=part_name,
                source_file=source_file,
                sha256=part["sha256"],
                size_bytes=int(part["size_bytes"]),
            )
        except Exception as exc:
            raise ValueError(f"caption_template lỗi: {exc}") from exc
        return "ready", local_path, caption

    def _mark_posting(
        self, unit_key: str, part: sqlite3.Row, source_mid: int, now_text: str
    ) -> bool:
        with dbm.transaction(self.conn):
            cur = self.conn.execute(
                "UPDATE output_parts SET status=?, post_cursor=COALESCE(post_cursor, 0)+1, "
                "updated_at=? WHERE id=? AND status=?",
                (C.PART_POSTING, now_text, int(part["id"]), C.PART_READY),
            )
            if cur.rowcount == 0:
                return False
            dbm.log_event(
                self.conn, "part.sending", unit_key=unit_key, part_name=part["part_name"],
                message_id=source_mid, detail={"part_id": int(part["id"])},
                now_ts=self.cfg.now_ts(),
            )
        return True

    def _sleep_between_posts(self) -> None:
        # A sender pool paces each lane itself; sleeping here would double
        # the configured delay (and block the DB thread while workers idle).
        if getattr(self.transport, "paces_sends", False):
            return
        if self.cfg.send_delay and self.cfg.send_delay > 0:
            self.cfg.sleep_fn(self.cfg.send_delay)

    def _record_output_failure(
        self, unit_key: str, members: list[sqlite3.Row], part: sqlite3.Row,
        group: str, reason: str, *, archive_level_final: bool,
    ) -> int:
        info = self._source_info(
            self.conn.execute("SELECT * FROM units WHERE unit_key=?", (unit_key,)).fetchone(),
            members,
        )
        now_text = dbm.utc_now_str(self.cfg.now_ts())
        final_status = (
            C.ERR_STATUS_SOURCE_DELETED if archive_level_final
            else C.ERR_STATUS_PART_AND_SOURCE_DELETED
        )
        with dbm.transaction(self.conn):
            e_stt = dbm.insert_error(
                self.conn,
                error_group=group,
                file_part=part["part_name"],
                source_file=part["source_file"],
                message_id=info["source_mid"],
                reason=reason[:2000],
                status=C.ERR_STATUS_PART_DELETED,
                occurred_utc=now_text,
                note=f"Nguồn: {part['source_file']}",
            )
            self.conn.execute(
                "INSERT INTO error_links(error_stt, unit_key, part_name, final_status, "
                "resolved, created_at) VALUES(?,?,?,?,0,?)",
                (e_stt, unit_key, part["part_name"], final_status, now_text),
            )
            self.conn.execute(
                "UPDATE output_parts SET status=?, error_stt=?, updated_at=? WHERE id=?",
                (C.PART_ERROR_DELETED, e_stt, now_text, int(part["id"])),
            )
            dbm.log_event(
                self.conn, "part.error_deleted", unit_key=unit_key, part_name=part["part_name"],
                message_id=info["source_mid"],
                detail={"part_id": int(part["id"]), "error_stt": e_stt, "group": group},
                now_ts=self.cfg.now_ts(),
            )
        return e_stt

    # ------------------------------------------------------------------
    # Cleanup / finish
    # ------------------------------------------------------------------
    def _finish_unit(
        self, unit_key: str, work: UnitWorkDirs, now: float, stats: dict[str, int] | None = None
    ) -> dict[str, Any]:
        # Delete the whole unit work tree (remaining sources, split caches,
        # failed parts) before marking the unit done.
        if work.root.exists():
            shutil.rmtree(work.root)
        now_text = dbm.utc_now_str(self.cfg.now_ts())
        with dbm.transaction(self.conn):
            links = self.conn.execute(
                "SELECT error_stt, final_status FROM error_links WHERE unit_key=? AND resolved=0",
                (unit_key,),
            ).fetchall()
            for link in links:
                self.conn.execute(
                    "UPDATE errors SET status=? WHERE stt=?",
                    (link["final_status"], int(link["error_stt"])),
                )
                self.conn.execute(
                    "UPDATE error_links SET resolved=1 WHERE error_stt=?",
                    (int(link["error_stt"]),),
                )
            cur = self.conn.execute(
                "UPDATE units SET status=?, content_done=1, finished_at=?, next_attempt_at=NULL, "
                "last_error=NULL, updated_at=? WHERE unit_key=?",
                (C.UNIT_DONE, now_text, now_text, unit_key),
            )
            if cur.rowcount == 0:
                raise KeyError(unit_key)
            # Count final part outcomes for reporting.
            part_counts = {
                row["status"]: int(row["n"])
                for row in self.conn.execute(
                    "SELECT status, COUNT(*) AS n FROM output_parts WHERE unit_key=? GROUP BY status",
                    (unit_key,),
                )
            }
            dbm.log_event(
                self.conn, "unit.done", unit_key=unit_key,
                detail={"resolved_errors": len(links), "parts": part_counts},
                now_ts=now,
            )
        result: dict[str, Any] = {
            "errors_resolved": len(links),
            "parts": part_counts,
        }
        if stats:
            result.update(stats)
        return result

    # ------------------------------------------------------------------
    # Operator resolution for ambiguous parts
    # ------------------------------------------------------------------
    def resolve_part(self, part_id: int, *, action: str, message_id: int | None = None) -> dict[str, Any]:
        """Manual resolution for a part stuck in ``posting``.

        ``action='posted'`` requires a destination ``message_id`` confirmed by
        the operator; ``action='retry'`` resets the part to ``ready`` after
        the operator verified the destination channel has no copy.
        """
        part = self.conn.execute("SELECT * FROM output_parts WHERE id=?", (int(part_id),)).fetchone()
        if part is None:
            raise KeyError(f"output_parts id={part_id}")
        if part["status"] != C.PART_POSTING:
            raise ValueError(
                f"Part id={part_id} đang ở trạng thái {part['status']!r}; chỉ resolve được part 'posting'"
            )
        if action == "retry":
            now_text = dbm.utc_now_str(self.cfg.now_ts())
            unit_key = part["unit_key"]
            with dbm.transaction(self.conn):
                self.conn.execute(
                    "UPDATE output_parts SET status=?, updated_at=? WHERE id=?",
                    (C.PART_READY, now_text, int(part_id)),
                )
                dbm.log_event(
                    self.conn, "part.manual_retry", unit_key=unit_key,
                    part_name=part["part_name"], detail={"part_id": int(part_id)},
                    now_ts=self.cfg.now_ts(),
                )
                self.conn.execute(
                    "UPDATE units SET status=?, last_error=NULL, next_attempt_at=NULL, updated_at=? "
                    "WHERE unit_key=? AND status IN (?, ?)",
                    (C.UNIT_PENDING, now_text, unit_key, C.UNIT_PAUSED, C.UNIT_IN_PROGRESS),
                )
            return {"part_id": int(part_id), "status": C.PART_READY, "unit_key": unit_key}
        if action == "posted":
            if message_id is None:
                raise ValueError("action='posted' cần --message-id của tin nhắn trên kênh đích")
            unit = self.conn.execute(
                "SELECT * FROM units WHERE unit_key=?", (part["unit_key"],)
            ).fetchone()
            members = planner.unit_members(self.conn, part["unit_key"])
            if unit is None or not members:
                raise KeyError(f"Không tìm thấy unit/member cho part {part_id}")
            stt = self._record_posted(
                part["unit_key"], members, part, int(message_id), None,
                source_file=part["source_file"],
            )
            self._delete_local(part)
            with dbm.transaction(self.conn):
                self.conn.execute(
                    "UPDATE units SET status=?, last_error=NULL, next_attempt_at=NULL, updated_at=? "
                    "WHERE unit_key=? AND status IN (?, ?)",
                    (C.UNIT_PENDING, dbm.utc_now_str(self.cfg.now_ts()), part["unit_key"],
                     C.UNIT_PAUSED, C.UNIT_IN_PROGRESS),
                )
            return {
                "part_id": int(part_id), "status": C.PART_POSTED,
                "upload_stt": stt, "unit_key": part["unit_key"],
            }
        raise ValueError("action phải là 'posted' hoặc 'retry'")
