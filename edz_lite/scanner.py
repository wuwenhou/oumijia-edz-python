"""Monthly source-chat scanner: append new Telegram documents to Downloads.

Rules:
  * cursors live in internal ``scan_state`` and are seeded from the highest
    Message ID already present per chat in Downloads;
  * new rows are appended with continuing STT (``MAX(STT)+1``), never edited;
  * a message already present as ``(chat_id, message_id)`` is skipped;
  * chunks are ordered by message id; rows are classified exactly like the
    existing workbook (EDZ, 7z đơn, 7z nhiều phần, Khác).
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from . import constants as C
from . import db as dbm
from . import planner
from .names import basename
from .transport import ScanBatch, ScanMessage, TransientTransportError

VOLUME_RE = re.compile(r"^(?P<base>.+\.7z)\.(?P<num>\d{3,})$", re.IGNORECASE)


def next_month_start_ts(now_ts: float) -> float:
    """Timestamp of 00:00 UTC on the first day of the following month."""
    dt = datetime.fromtimestamp(now_ts, tz=timezone.utc)
    if dt.month == 12:
        nxt = datetime(dt.year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        nxt = datetime(dt.year, dt.month + 1, 1, tzinfo=timezone.utc)
    return nxt.timestamp()


def vn_from_utc_text(utc_text: str) -> str:
    dt = datetime.strptime(utc_text, "%Y-%m-%d %H:%M:%S")
    return (dt + timedelta(hours=7)).strftime("%Y-%m-%d %H:%M:%S")


def classify_kind(file_name: str) -> dict[str, str]:
    """Return kind/set_name/part following the workbook conventions."""
    name = basename(file_name)
    m = VOLUME_RE.match(name)
    if m:
        return {
            "file_name": name,
            "kind": C.KIND_7Z_MULTI,
            "set_name": m.group("base"),
            "part": m.group("num"),
        }
    lower = name.lower()
    if lower.endswith(".7z"):
        return {"file_name": name, "kind": C.KIND_7Z_SINGLE, "set_name": "", "part": ""}
    if lower.endswith(".edz"):
        return {"file_name": name, "kind": C.KIND_EDZ, "set_name": "", "part": ""}
    return {"file_name": name, "kind": C.KIND_OTHER, "set_name": "", "part": ""}


def _normalize_utc(text: str) -> str:
    """Validate/normalize 'YYYY-MM-DD HH:MM:SS' UTC text."""
    dt = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def append_scan_messages(
    conn: sqlite3.Connection,
    *,
    chat_id: int,
    source_group: str,
    source_link: str,
    batch: ScanBatch,
    now_ts: float,
) -> dict[str, Any]:
    """Append one chat's scan result and advance its cursor atomically."""
    now_text = dbm.utc_now_str(now_ts)
    inserted: list[dict[str, Any]] = []
    skipped_existing = 0
    skipped_no_file = 0
    with dbm.transaction(conn):
        next_stt = dbm.max_stt(conn, "downloads") + 1
        messages = sorted(batch.messages, key=lambda m: int(m.message_id))
        for msg in messages:
            if msg.file_name is None or not str(msg.file_name).strip():
                skipped_no_file += 1
                continue
            exists = conn.execute(
                "SELECT 1 FROM downloads WHERE chat_id=? AND message_id=?",
                (int(chat_id), int(msg.message_id)),
            ).fetchone()
            if exists is not None:
                skipped_existing += 1
                continue
            if msg.sent_utc is None:
                raise ValueError(
                    f"Thiếu ngày gửi cho message {chat_id}/{msg.message_id} ({msg.file_name})"
                )
            sent_utc = _normalize_utc(str(msg.sent_utc))
            info = classify_kind(str(msg.file_name))
            size_bytes = int(msg.size_bytes)
            conn.execute(
                "INSERT INTO downloads(stt, source_group, source_link, kind, file_name, "
                "set_name, part, size_bytes, size_gb, sent_utc, sent_vn, message_id, chat_id, note) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    next_stt,
                    source_group,
                    source_link,
                    info["kind"],
                    info["file_name"],
                    info["set_name"],
                    info["part"],
                    size_bytes,
                    size_bytes / 1_000_000_000,
                    sent_utc,
                    vn_from_utc_text(sent_utc),
                    int(msg.message_id),
                    int(chat_id),
                    "",
                ),
            )
            inserted.append({
                "stt": next_stt,
                "file_name": info["file_name"],
                "kind": info["kind"],
                "message_id": int(msg.message_id),
            })
            next_stt += 1

        state = conn.execute(
            "SELECT last_message_id FROM scan_state WHERE chat_id=?", (int(chat_id),)
        ).fetchone()
        old_cursor = int(state["last_message_id"]) if state else 0
        new_cursor = max([old_cursor, int(batch.max_message_id)] + [int(m.message_id) for m in batch.messages])
        conn.execute(
            "UPDATE scan_state SET last_message_id=?, last_scan_at=?, last_scan_status=?, "
            "next_scan_at=? WHERE chat_id=?",
            (new_cursor, now_text, "ok", next_month_start_ts(now_ts), int(chat_id)),
        )
        dbm.log_event(
            conn, "scan.appended", detail={
                "chat_id": int(chat_id), "inserted": len(inserted),
                "skipped_existing": skipped_existing, "cursor": new_cursor,
            }, now_ts=now_ts,
        )
    return {
        "chat_id": int(chat_id),
        "inserted": inserted,
        "inserted_count": len(inserted),
        "skipped_existing": skipped_existing,
        "skipped_no_file": skipped_no_file,
        "cursor": new_cursor,
    }


def run_scan(
    conn: sqlite3.Connection,
    transport: Any,
    *,
    now_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Scan every source chat for messages newer than its cursor, then plan."""
    now_ts = float(now_fn()) if now_fn else __import__("time").time()
    with dbm.transaction(conn):
        dbm.seed_scan_state(conn, next_scan_at=next_month_start_ts(now_ts))
    chat_order = {
        int(item["chat_id"]): idx for idx, item in enumerate(C.SOURCE_CHANNELS)
    }
    states = conn.execute("SELECT * FROM scan_state ORDER BY chat_id").fetchall()
    states = sorted(
        states,
        key=lambda row: (
            chat_order.get(int(row["chat_id"]), len(chat_order)),
            int(row["chat_id"]),
        ),
    )
    chats: dict[str, Any] = {}
    total_inserted = 0
    for state in states:
        chat_id = int(state["chat_id"])
        cursor = int(state["last_message_id"])
        try:
            batch = transport.scan_messages(chat_id, min_message_id=cursor)
        except TransientTransportError as exc:
            detail = str(exc)[:1000]
            with dbm.transaction(conn):
                conn.execute(
                    "UPDATE scan_state SET last_scan_at=?, last_scan_status=? WHERE chat_id=?",
                    (dbm.utc_now_str(now_ts), f"transient: {detail}", chat_id),
                )
                dbm.log_event(
                    conn, "scan.failed", detail={"chat_id": chat_id, "error": detail, "transient": True},
                    now_ts=now_ts,
                )
            chats[str(chat_id)] = {
                "status": "transient_error", "error": detail, "cursor": cursor,
            }
            continue
        except Exception as exc:  # transport/auth failure: keep cursor, report
            detail = repr(exc)[:1000]
            with dbm.transaction(conn):
                conn.execute(
                    "UPDATE scan_state SET last_scan_at=?, last_scan_status=? WHERE chat_id=?",
                    (dbm.utc_now_str(now_ts), f"error: {detail}", chat_id),
                )
                dbm.log_event(
                    conn, "scan.failed", detail={"chat_id": chat_id, "error": detail, "transient": False},
                    now_ts=now_ts,
                )
            chats[str(chat_id)] = {"status": "error", "error": detail, "cursor": cursor}
            continue
        outcome = append_scan_messages(
            conn,
            chat_id=chat_id,
            source_group=state["source_group"],
            source_link=state["source_link"],
            batch=batch,
            now_ts=now_ts,
        )
        total_inserted += outcome["inserted_count"]
        chats[str(chat_id)] = {
            "status": "ok",
            "inserted": outcome["inserted_count"],
            "skipped_existing": outcome["skipped_existing"],
            "skipped_no_file": outcome["skipped_no_file"],
            "cursor": outcome["cursor"],
            "rows": outcome["inserted"],
        }
    plan_summary = planner.build_units(conn)
    return {
        "chats": chats,
        "appended": total_inserted,
        "plan": plan_summary,
    }


def scan_due_chats(conn: sqlite3.Connection, now_ts: float) -> list[dict[str, Any]]:
    result = []
    for row in conn.execute("SELECT * FROM scan_state ORDER BY chat_id"):
        due = row["next_scan_at"] is None or float(row["next_scan_at"]) <= now_ts
        result.append({
            "chat_id": int(row["chat_id"]),
            "source_group": row["source_group"],
            "last_message_id": int(row["last_message_id"]),
            "last_scan_at": row["last_scan_at"],
            "last_scan_status": row["last_scan_status"],
            "next_scan_at": row["next_scan_at"],
            "due": due,
        })
    return result
