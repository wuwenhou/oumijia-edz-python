"""Build and query processing units from the Downloads table.

A unit is the smallest ordered processing step:
  * one single-part row (EDZ, 7z đơn), or
  * one complete multipart 7z set (all rows sharing the set name).

Units are keyed deterministically and created in STT order.  Re-running the
planner is idempotent: existing units keep their status/progress, only new
rows/sets are appended.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from . import constants as C
from . import db as dbm
from .names import normalize_name

_VOLUME_SUFFIX_RE = re.compile(r"^(?P<base>.+\.7z)\.(?P<num>\d{3,})$", re.IGNORECASE)
_DIGITS_RE = re.compile(r"(\d+)")

OVERSIZED_NORMALIZED = frozenset(normalize_name(name) for name in C.OVERSIZED_SETS)


@dataclass
class UnitPlan:
    unit_key: str
    unit_order: int
    kind: str
    source_name: str
    skip_reason: str | None = None
    member_stts: list[int] = field(default_factory=list)


def derive_set_name(file_name: str, set_name: str | None) -> str:
    if set_name and str(set_name).strip():
        return str(set_name)
    m = _VOLUME_SUFFIX_RE.match(str(file_name or ""))
    return m.group("base") if m else str(file_name or "")


def parse_part_number(part: str | None, file_name: str | None = None) -> int | None:
    """Extract an integer part number from the ``Phần`` column or file suffix."""
    text = str(part or "").strip()
    if text:
        m = _DIGITS_RE.search(text)
        if m:
            return int(m.group(1))
    m = _VOLUME_SUFFIX_RE.match(str(file_name or ""))
    if m:
        return int(m.group("num"))
    return None


def analyze_set_parts(rows: list[tuple[int | None, int]]) -> dict[str, Any]:
    """Analyze ``(part_number, stt)`` pairs of a multipart unit.

    Returns ``missing`` (expected 1..max absent), ``duplicates`` (part numbers
    seen twice), ``unparsable`` STTs and ``complete``.
    """
    numbers: list[int] = []
    unparsable: list[int] = []
    seen: dict[int, int] = {}
    duplicates: list[int] = []
    for number, stt in rows:
        if number is None or number <= 0:
            unparsable.append(stt)
            continue
        if number in seen:
            duplicates.append(number)
        else:
            seen[number] = stt
        numbers.append(number)
    if not numbers:
        return {
            "complete": False if rows else True,
            "missing": [],
            "duplicates": duplicates,
            "unparsable": unparsable,
            "expected": 0,
        }
    expected_max = max(numbers)
    missing = [n for n in range(1, expected_max + 1) if n not in seen]
    complete = not missing and not duplicates and not unparsable
    return {
        "complete": complete,
        "missing": missing,
        "duplicates": sorted(set(duplicates)),
        "unparsable": unparsable,
        "expected": expected_max,
    }


def _unit_plans(rows: list[sqlite3.Row]) -> list[UnitPlan]:
    plans: list[UnitPlan] = []
    by_set: dict[str, UnitPlan] = {}
    set_rows: dict[str, list[tuple[int | None, int]]] = {}
    for row in rows:
        stt = int(row["stt"])
        kind = row["kind"]
        if kind == C.KIND_7Z_MULTI:
            source_name = derive_set_name(row["file_name"], row["set_name"])
            unit_key = "set:" + normalize_name(source_name)
            plan = by_set.get(unit_key)
            if plan is None:
                skip = C.SKIP_OVERSIZED if normalize_name(source_name) in OVERSIZED_NORMALIZED else None
                plan = UnitPlan(
                    unit_key=unit_key,
                    unit_order=stt,
                    kind=kind,
                    source_name=source_name,
                    skip_reason=skip,
                )
                by_set[unit_key] = plan
                set_rows[unit_key] = []
                plans.append(plan)
            plan.member_stts.append(stt)
            set_rows[unit_key].append((parse_part_number(row["part"], row["file_name"]), stt))
            continue

        if kind in (C.KIND_EDZ, C.KIND_7Z_SINGLE):
            skip = None
        elif kind == C.KIND_OTHER:
            skip = C.SKIP_UNSUPPORTED
        else:
            skip = C.SKIP_UNSUPPORTED
        plans.append(
            UnitPlan(
                unit_key=f"row:{stt}",
                unit_order=stt,
                kind=kind,
                source_name=row["file_name"],
                skip_reason=skip,
                member_stts=[stt],
            )
        )

    # Order members of multipart sets by part number (then STT).
    for plan in plans:
        if plan.kind == C.KIND_7Z_MULTI:
            pairs = set_rows[plan.unit_key]
            pairs_sorted = sorted(
                pairs, key=lambda p: (p[0] is None, p[0] if p[0] is not None else 0, p[1])
            )
            plan.member_stts = [stt for _, stt in pairs_sorted]
    plans.sort(key=lambda p: (p.unit_order, p.unit_key))
    return plans


def build_units(conn: sqlite3.Connection) -> dict[str, Any]:
    """Create missing units/members from Downloads. Safe to call repeatedly."""
    rows = conn.execute(
        "SELECT stt, kind, file_name, set_name, part FROM downloads ORDER BY stt"
    ).fetchall()
    plans = _unit_plans(rows)
    inserted = 0
    existing = 0
    members_added = 0
    now = dbm.utc_now_str()
    with dbm.transaction(conn):
        for plan in plans:
            status = C.UNIT_SKIPPED if plan.skip_reason else C.UNIT_PENDING
            cur = conn.execute(
                "INSERT INTO units(unit_key, unit_order, kind, source_name, status, "
                "skip_reason, updated_at) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(unit_key) DO NOTHING",
                (
                    plan.unit_key, plan.unit_order, plan.kind, plan.source_name,
                    status, plan.skip_reason, now,
                ),
            )
            if cur.rowcount:
                inserted += 1
            else:
                existing += 1
            for order, stt in enumerate(plan.member_stts):
                cur = conn.execute(
                    "INSERT OR IGNORE INTO unit_members(unit_key, download_stt, member_order, state) "
                    "VALUES(?,?,?,'pending')",
                    (plan.unit_key, stt, order),
                )
                if cur.rowcount:
                    members_added += 1
        summary = queue_summary(conn)
        dbm.log_event(
            conn, "plan.completed",
            detail={
                "inserted_units": inserted,
                "existing_units": existing,
                "members_added": members_added,
                "queue": summary,
            },
        )
    return {
        "inserted_units": inserted,
        "existing_units": existing,
        "members_added": members_added,
        "total_units": len(plans),
        "queue": summary,
    }


def queue_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    by_status = {
        row["status"]: int(row["n"])
        for row in conn.execute("SELECT status, COUNT(*) AS n FROM units GROUP BY status")
    }
    skipped_by_reason = {
        (row["skip_reason"] or ""): int(row["n"])
        for row in conn.execute(
            "SELECT skip_reason, COUNT(*) AS n FROM units WHERE status=? GROUP BY skip_reason",
            (C.UNIT_SKIPPED,),
        )
    }
    by_kind: dict[str, dict[str, int]] = {}
    for row in conn.execute(
        "SELECT kind, status, COUNT(*) AS n FROM units GROUP BY kind, status"
    ):
        by_kind.setdefault(row["kind"], {})[row["status"]] = int(row["n"])
    return {
        "total_units": int(conn.execute("SELECT COUNT(*) FROM units").fetchone()[0]),
        "by_status": by_status,
        "skipped_by_reason": skipped_by_reason,
        "by_kind": by_kind,
    }


def unit_members(conn: sqlite3.Connection, unit_key: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT m.unit_key, m.download_stt, m.member_order, m.state, "
        "d.stt, d.source_group, d.source_link, d.kind, d.file_name, d.set_name, d.part, "
        "d.size_bytes, d.size_gb, d.sent_utc, d.sent_vn, d.message_id, d.chat_id, d.note "
        "FROM unit_members m JOIN downloads d ON d.stt = m.download_stt "
        "WHERE m.unit_key=? ORDER BY m.member_order, m.download_stt",
        (unit_key,),
    ).fetchall()


def unit_set_analysis(conn: sqlite3.Connection, unit_key: str) -> dict[str, Any]:
    unit = conn.execute("SELECT kind FROM units WHERE unit_key=?", (unit_key,)).fetchone()
    if unit is None:
        raise KeyError(unit_key)
    if unit["kind"] != C.KIND_7Z_MULTI:
        return {"complete": True, "missing": [], "duplicates": [], "unparsable": [], "expected": 1}
    pairs = [
        (parse_part_number(row["part"], row["file_name"]), int(row["stt"]))
        for row in unit_members(conn, unit_key)
    ]
    return analyze_set_parts(pairs)


def first_open_unit(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """Return the lowest-order unit that is not done/skipped (strict order gate)."""
    return conn.execute(
        "SELECT * FROM units WHERE status NOT IN (?, ?) ORDER BY unit_order, unit_key LIMIT 1",
        (C.UNIT_DONE, C.UNIT_SKIPPED),
    ).fetchone()


def preview_queue(conn: sqlite3.Connection, limit: int = 10) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM units WHERE status NOT IN (?, ?) ORDER BY unit_order, unit_key LIMIT ?",
        (C.UNIT_DONE, C.UNIT_SKIPPED, int(limit)),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        members = unit_members(conn, row["unit_key"])
        info: dict[str, Any] = {
            "unit_key": row["unit_key"],
            "unit_order": int(row["unit_order"]),
            "kind": row["kind"],
            "source_name": row["source_name"],
            "status": row["status"],
            "skip_reason": row["skip_reason"],
            "attempts": int(row["attempts"]),
            "content_done": bool(row["content_done"]),
            "last_error": row["last_error"],
            "member_count": len(members),
            "total_bytes": sum(int(m["size_bytes"]) for m in members),
            "total_gb": sum(int(m["size_bytes"]) for m in members) / 1e9,
            "members": [
                {
                    "stt": int(m["stt"]),
                    "file_name": m["file_name"],
                    "chat_id": int(m["chat_id"]),
                    "message_id": int(m["message_id"]),
                    "size_bytes": int(m["size_bytes"]),
                }
                for m in members[:3]
            ],
        }
        if row["kind"] == C.KIND_7Z_MULTI:
            info["set_check"] = unit_set_analysis(conn, row["unit_key"])
        result.append(info)
    return result


def reset_paused_units(conn: sqlite3.Connection) -> int:
    """Return paused units to pending so the runner can retry them in order."""
    with dbm.transaction(conn):
        cur = conn.execute(
            "UPDATE units SET status=?, attempts=0, last_error=NULL, next_attempt_at=NULL, "
            "updated_at=? WHERE status=?",
            (C.UNIT_PENDING, dbm.utc_now_str(), C.UNIT_PAUSED),
        )
        count = cur.rowcount
        if count:
            dbm.log_event(conn, "units.reset_paused", detail={"count": count})
    return count
