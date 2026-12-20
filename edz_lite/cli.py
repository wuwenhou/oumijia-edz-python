"""Command line interface for the OUMIJIA EDZ Lite SQLite pipeline."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import constants as C
from . import db as dbm
from . import excel, planner, scanner
from .processor import Pipeline, PipelineConfig
from .tools import RealToolbox
from .transport import TransientTransportError


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _resolve_db(args: argparse.Namespace) -> Path:
    value = getattr(args, "db", None) or os.environ.get("EDZ_LITE_DB")
    if not value:
        raise SystemExit("Thiếu --db (hoặc biến môi trường EDZ_LITE_DB)")
    return Path(value)


def _resolve_data_dir(args: argparse.Namespace) -> Path:
    value = getattr(args, "data_dir", None) or os.environ.get("EDZ_LITE_DATA")
    if not value:
        raise SystemExit("Thiếu --data-dir (hoặc biến môi trường EDZ_LITE_DATA)")
    return Path(value)


@contextmanager
def _run_lock(data_dir: Path) -> Iterator[None]:
    lock_path = data_dir / "pipeline.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+")
    locked = False
    try:
        try:
            import fcntl  # type: ignore
        except ImportError:  # pragma: no cover - Windows dev hosts
            fcntl = None
        if fcntl is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except BlockingIOError as exc:
                raise SystemExit(f"Pipeline đang chạy ở tiến trình khác (lock: {lock_path})") from exc
        yield
    finally:
        if locked:
            try:
                import fcntl  # type: ignore
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
        fh.close()


# ----------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------
def cmd_import(args: argparse.Namespace) -> int:
    db_path = _resolve_db(args)
    xlsx = Path(args.xlsx)
    if not xlsx.is_file():
        raise SystemExit(f"Không tìm thấy workbook: {xlsx}")
    if db_path.exists() and db_path.stat().st_size > 0:
        raise SystemExit(
            f"DB đã tồn tại: {db_path}. Không ghi đè; hãy dùng đường dẫn DB mới hoặc sao lưu rồi xoá thủ công."
        )
    conn = dbm.open_store(db_path)
    try:
        summary = excel.import_workbook(conn, xlsx)
        summary["db"] = str(db_path)
        _print_json(summary)
    finally:
        conn.close()
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    db_path = _resolve_db(args)
    out = Path(args.out)
    if out.exists() and not args.overwrite:
        raise SystemExit(f"File đã tồn tại: {out}. Dùng --overwrite nếu muốn ghi đè báo cáo.")
    conn = dbm.open_store(db_path, readonly=True)
    try:
        result = excel.export_workbook(conn, out)
        _print_json(result)
    finally:
        conn.close()
    return 0


def cmd_reconcile(args: argparse.Namespace) -> int:
    db_path = _resolve_db(args)
    xlsx = Path(args.xlsx)
    conn = dbm.open_store(db_path, readonly=True)
    try:
        report = excel.reconcile_workbook(conn, xlsx)
    finally:
        conn.close()
    _print_json(report)
    return 0 if report["ok"] else 1


def _has_table(conn, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1", (name,)
        ).fetchone()
        is not None
    )


def _summary_counts(conn) -> dict[str, Any]:
    counts = dbm.table_counts(conn)
    return {
        "db": {
            "counts": counts,
            "max_stt": {
                "downloads": dbm.max_stt(conn, "downloads"),
                "uploads": dbm.max_stt(conn, "uploads"),
                "errors": dbm.max_stt(conn, "errors"),
            },
            "upload_name_keys": int(conn.execute("SELECT COUNT(*) FROM upload_keys").fetchone()[0]),
            "imported_at": dbm.meta_get(conn, "imported_at"),
            "source_workbook": dbm.meta_get(conn, "source_workbook"),
            "source_sha256": dbm.meta_get(conn, "source_sha256"),
        },
        "queue": planner.queue_summary(conn),
        "scan_state": scanner.scan_due_chats(conn, time.time()),
        "errors_status": {
            row["status"]: int(row["n"])
            for row in conn.execute("SELECT status, COUNT(*) AS n FROM errors GROUP BY status")
        },
        "parts_status": {
            row["status"]: int(row["n"])
            for row in conn.execute("SELECT status, COUNT(*) AS n FROM output_parts GROUP BY status")
        },
        "duplicate_parts": (
            int(conn.execute("SELECT COUNT(*) FROM duplicate_parts").fetchone()[0])
            if _has_table(conn, "duplicate_parts")
            else 0
        ),
    }


def cmd_status(args: argparse.Namespace) -> int:
    db_path = _resolve_db(args)
    conn = dbm.open_store(db_path, readonly=True)
    try:
        data = _summary_counts(conn)
        data["recent_events"] = [
            dict(row) for row in conn.execute(
                "SELECT at, event, unit_key, part_name, message_id, detail FROM events ORDER BY id DESC LIMIT 12"
            )
        ]
        _print_json(data)
    finally:
        conn.close()
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    db_path = _resolve_db(args)
    conn = dbm.open_store(db_path)
    try:
        summary = planner.build_units(conn)
        summary["counts"] = dbm.table_counts(conn)
        _print_json(summary)
    finally:
        conn.close()
    return 0


def cmd_preview(args: argparse.Namespace) -> int:
    db_path = _resolve_db(args)
    conn = dbm.open_store(db_path, readonly=True)
    try:
        first = planner.first_open_unit(conn)
        data = {
            "queue": planner.queue_summary(conn),
            "first_open_unit": dict(first) if first is not None else None,
            "next_units": planner.preview_queue(conn, limit=args.limit),
        }
        _print_json(data)
    finally:
        conn.close()
    return 0


def cmd_duplicates(args: argparse.Namespace) -> int:
    db_path = _resolve_db(args)
    conn = dbm.open_store(db_path, readonly=True)
    try:
        if not _has_table(conn, "duplicate_parts"):
            # Old database not yet opened read-write by the new build.
            rows: list[dict[str, Any]] = []
            total = 0
        else:
            where = ""
            params: list[Any] = []
            if args.unit:
                where = " WHERE unit_key=?"
                params.append(args.unit)
            total = int(
                conn.execute("SELECT COUNT(*) FROM duplicate_parts" + where, params).fetchone()[0]
            )
            rows = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM duplicate_parts" + where + " ORDER BY id DESC LIMIT ?",
                    (*params, int(args.limit)),
                )
            ]
    finally:
        conn.close()
    _print_json({"total": total, "returned": len(rows), "duplicates": rows})
    return 0


def cmd_check_tools(args: argparse.Namespace) -> int:
    toolbox = RealToolbox(args.sevenzip, args.edzsplit)
    info = toolbox.tool_versions()
    info["resolved"] = {"sevenzip": toolbox.sevenzip, "edzsplit": toolbox.edzsplit}
    _print_json(info)
    ok = info.get("sevenzip_version_ok") and info.get("edzsplit_help_ok")
    return 0 if ok else 1


def cmd_check_senders(args: argparse.Namespace) -> int:
    """Verify reader + sender bots can see the destination (never sends)."""
    from .sender_pool import SenderPoolTransport, build_transport_from_env

    transport = build_transport_from_env(send_delay=0.0, include_senders=True)
    result: dict[str, Any] = {
        "ok": True,
        "destination": {"chat_id": C.DEST_CHAT_ID},
        "senders": [],
    }
    try:
        is_pool = isinstance(transport, SenderPoolTransport)
        reader = transport.reader if is_pool else transport
        try:
            result["reader"] = {"ok": True, **reader.identity()}
            try:
                chat = reader.check_chat(C.DEST_CHAT_ID)
                result["destination"].update({"ok": True, **chat})
            except Exception as exc:
                result["destination"]["ok"] = False
                result["destination"]["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                result["ok"] = False
        except Exception as exc:
            result["reader"] = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
            result["destination"]["ok"] = False
            result["ok"] = False

        senders = transport.senders if is_pool else []
        for slot, sender in enumerate(senders, 1):
            item: dict[str, Any] = {"slot": slot, "ok": True}
            try:
                ident = sender.identity()
                item.update(ident)
                if not ident.get("bot"):
                    item["ok"] = False
                    item["error"] = "Session không phải tài khoản bot"
                try:
                    chat = sender.check_chat(C.DEST_CHAT_ID)
                    item["destination_ok"] = True
                    item["destination_title"] = chat.get("title")
                except Exception as exc:
                    item["destination_ok"] = False
                    item["error"] = (
                        f"Không thấy kênh đích: {type(exc).__name__}: {str(exc)[:200]}"
                    )
                    item["ok"] = False
            except Exception as exc:
                item["ok"] = False
                item["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            if not item["ok"]:
                result["ok"] = False
            result["senders"].append(item)
    finally:
        transport.close()
    _print_json(result)
    return 0 if result["ok"] else 1


def _build_transport(*, include_senders: bool = True, send_delay: float = 0.0):
    from .sender_pool import build_transport_from_env

    return build_transport_from_env(send_delay=send_delay, include_senders=include_senders)


def cmd_run(args: argparse.Namespace) -> int:
    if not args.live:
        raise SystemExit(
            "Lệnh run chỉ chạy Telegram thật khi có --live (cần phê duyệt trước). "
            "Dùng 'preview' để xem hàng đợi mà không thay đổi gì."
        )
    db_path = _resolve_db(args)
    data_dir = _resolve_data_dir(args)
    data_dir.mkdir(parents=True, exist_ok=True)
    toolbox = RealToolbox(args.sevenzip, args.edzsplit)
    cfg = PipelineConfig(
        data_dir=data_dir,
        max_attempts=int(args.max_attempts),
        backoff_base=float(args.backoff_base),
        backoff_max=float(args.backoff_max),
        send_delay=float(args.send_delay),
        caption_template=args.caption_template,
        max_parallel_posts=int(args.parallel_posts),
    )
    with _run_lock(data_dir):
        conn = dbm.open_store(db_path)
        transport = None
        try:
            transport = _build_transport(include_senders=True, send_delay=cfg.send_delay)
            # Every submitted part is marked 'posting' before it reaches a
            # worker, so never submit more parts than there are senders that
            # can transmit immediately.  Without a sender pool the single
            # dedicated session stays strictly sequential.
            from .sender_pool import SenderPoolTransport

            if isinstance(transport, SenderPoolTransport):
                cfg.max_parallel_posts = max(
                    1, min(int(cfg.max_parallel_posts or 1), len(transport.senders))
                )
            else:
                cfg.max_parallel_posts = 1
            pipeline = Pipeline(conn, transport, toolbox, config=cfg)
            report = pipeline.run(limit=args.limit, retry_paused=args.retry_paused)
        finally:
            if transport is not None:
                transport.close()
            conn.close()
    _print_json(report.as_dict())
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    db_path = _resolve_db(args)
    if args.preview:
        conn = dbm.open_store(db_path, readonly=True)
        try:
            _print_json({"scan_state": scanner.scan_due_chats(conn, time.time())})
        finally:
            conn.close()
        return 0
    if not args.live:
        raise SystemExit(
            "Lệnh scan cần --live (Telegram thật) hoặc --preview (chỉ xem trạng thái cursor)."
        )
    data_dir = _resolve_data_dir(args)
    data_dir.mkdir(parents=True, exist_ok=True)
    with _run_lock(data_dir):
        conn = dbm.open_store(db_path)
        transport = None
        try:
            transport = _build_transport(include_senders=False)
            report = scanner.run_scan(conn, transport, now_fn=time.time)
        finally:
            if transport is not None:
                transport.close()
            conn.close()
    _print_json(report)
    return 0


def cmd_resolve_part(args: argparse.Namespace) -> int:
    db_path = _resolve_db(args)
    data_dir = _resolve_data_dir(args)
    conn = dbm.open_store(db_path)

    class _NoTransport:
        pass

    try:
        cfg = PipelineConfig(data_dir=data_dir)
        pipeline = Pipeline(conn, _NoTransport(), None, config=cfg)  # type: ignore[arg-type]
        result = pipeline.resolve_part(
            int(args.part_id), action=args.action,
            message_id=int(args.message_id) if args.message_id is not None else None,
        )
    finally:
        conn.close()
    _print_json(result)
    return 0


def cmd_login_live(args: argparse.Namespace) -> int:
    if not args.confirm:
        raise SystemExit("Đăng nhập Telethon là hành động live; thêm --confirm để tiếp tục.")
    api_id = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()
    if not api_id or not api_hash:
        raise SystemExit("Thiếu TG_API_ID / TG_API_HASH trong môi trường.")
    session = Path(args.session)
    if session.exists() and not args.overwrite:
        raise SystemExit(f"Session đã tồn tại: {session}. Không ghi đè nếu chưa chắc chắn.")
    from .telethon_transport import authorize_interactive

    authorize_interactive(session, api_id=int(api_id), api_hash=api_hash)
    return 0


# ----------------------------------------------------------------------
# Parser
# ----------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="edz-lite",
        description="OUMIJIA EDZ Lite - SQLite 3-table control surface pipeline",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("import", help="Import XLSX into a NEW SQLite database")
    p.add_argument("--xlsx", required=True)
    p.add_argument("--db", required=True)
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("export", help="Export SQLite to XLSX report")
    p.add_argument("--db", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("reconcile", help="Compare SQLite against a workbook (read-only)")
    p.add_argument("--db", required=True)
    p.add_argument("--xlsx", required=True)
    p.set_defaults(func=cmd_reconcile)

    p = sub.add_parser("plan", help="Build/update processing units from Downloads")
    p.add_argument("--db", required=True)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("status", help="Show counts, queue, scan cursor and recent events")
    p.add_argument("--db", required=True)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("preview", help="Preview next units in strict order (read-only)")
    p.add_argument("--db", required=True)
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(func=cmd_preview)

    p = sub.add_parser("duplicates", help="List duplicate parts recorded in SQLite (read-only)")
    p.add_argument("--db", required=True)
    p.add_argument("--unit", default=None)
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_duplicates)

    p = sub.add_parser("check-tools", help="Check 7z and edzsplit paths")
    p.add_argument("--sevenzip", default=None)
    p.add_argument("--edzsplit", default=None)
    p.set_defaults(func=cmd_check_tools)

    p = sub.add_parser("check-senders", help="Verify reader + sender bots and destination (no sends)")
    p.set_defaults(func=cmd_check_senders)

    p = sub.add_parser("run", help="Process units in strict order (requires --live)")
    p.add_argument("--db", required=True)
    p.add_argument("--data-dir", default=None)
    p.add_argument("--live", action="store_true")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--retry-paused", action="store_true")
    p.add_argument("--max-attempts", type=int, default=5)
    p.add_argument("--backoff-base", type=float, default=30.0)
    p.add_argument("--backoff-max", type=float, default=1800.0)
    p.add_argument("--send-delay", type=float, default=3.0)
    p.add_argument("--parallel-posts", type=int, default=1)
    p.add_argument("--caption-template", default="{file_name}")
    p.add_argument("--sevenzip", default=None)
    p.add_argument("--edzsplit", default=None)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("scan", help="Scan 3 source chats for new documents (requires --live or --preview)")
    p.add_argument("--db", required=True)
    p.add_argument("--data-dir", default=None)
    p.add_argument("--live", action="store_true")
    p.add_argument("--preview", action="store_true")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("resolve-part", help="Resolve a part stuck in 'posting' after manual check")
    p.add_argument("--db", required=True)
    p.add_argument("--data-dir", default=None)
    p.add_argument("--part-id", type=int, required=True)
    p.add_argument("--action", choices=["posted", "retry"], required=True)
    p.add_argument("--message-id", type=int, default=None)
    p.set_defaults(func=cmd_resolve_part)

    p = sub.add_parser("login-live", help="Interactive login for a NEW dedicated Telethon session")
    p.add_argument("--session", required=True)
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(func=cmd_login_live)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
