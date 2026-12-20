#!/usr/bin/env python3
"""Host watchdog for the edz-lite Docker container.

Runs from a systemd timer (every 60s) on the Docker host and alerts the
operator Telegram control group when:

* the ``edz-lite`` container is not running / crashed (exit code, OOM);
* the container restarted unexpectedly (RestartCount or StartedAt changed);
* the data filesystem is running low on free space;
* any of the above recovered.

Design rules:
  * standard library only (no venv needed on the host);
  * reads the bot token from the same env file as the container without ever
    printing or logging it (redacted error messages only);
  * state (last observed container state + pending outbox) lives in a JSON
    file next to the env file; failed sends stay pending and are retried by
    later timer ticks with backoff;
  * transitions are evaluated before sending, so a Telegram outage never
    hides a crash: the alert stays queued until delivery succeeds.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_MESSAGE_CHARS = 3900
MAX_SENT_KEYS = 200
RECENT_EVENT_LIMIT = 120
DISK_STATE_OK = "ok"
DISK_STATE_LOW = "low"


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def utc_text(now_ts: float) -> str:
    return datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def utc_day(now_ts: float) -> str:
    return datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y%m%d")


def iso_utc(now_ts: float) -> str:
    return datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def truncate(text: str, limit: int = MAX_MESSAGE_CHARS) -> str:
    value = str(text)
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def parse_env_file(path: str | Path | None) -> dict[str, str]:
    """Read KEY=VALUE lines without executing shell code."""
    values: dict[str, str] = {}
    if not path:
        return values
    p = Path(path)
    if not p.is_file():
        return values
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def redact(text: Any, token: str | None = None) -> str:
    value = "" if text is None else str(text)
    if token and len(token) >= 6 and token in value:
        value = value.replace(token, "<BOT_TOKEN>")
    # Defensive generic token pattern.
    import re

    value = re.sub(r"\b\d{6,}:[A-Za-z0-9_-]{20,}\b", "<BOT_TOKEN>", value)
    return value


def load_state(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(path: str | Path, state: dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, p)


def inspect_container(container: str, *, docker_bin: str = "docker", timeout: float = 15.0) -> dict[str, Any]:
    """Return a normalized snapshot of the container state (never raises)."""
    try:
        proc = subprocess.run(
            [docker_bin, "inspect", "--type", "container", container],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
    except Exception as exc:
        return {
            "found": False,
            "running": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
    if proc.returncode != 0:
        error = (proc.stderr or proc.stdout or "").strip()[:300]
        return {"found": False, "running": False, "error": error or f"docker inspect rc={proc.returncode}"}
    try:
        payload = json.loads(proc.stdout or "[]")
        item = payload[0] if isinstance(payload, list) and payload else {}
        state_block = item.get("State") or {}
        return {
            "found": True,
            "running": bool(state_block.get("Running")),
            "status": str(state_block.get("Status") or ""),
            "exit_code": state_block.get("ExitCode"),
            "oom_killed": bool(state_block.get("OOMKilled")),
            "started_at": str(state_block.get("StartedAt") or ""),
            "finished_at": str(state_block.get("FinishedAt") or ""),
            "restart_count": int(item.get("RestartCount") or 0),
            "container_id": str(item.get("Id") or "")[:12],
            "name": str(item.get("Name") or "").lstrip("/"),
        }
    except Exception as exc:
        return {"found": False, "running": False, "error": f"parse error: {type(exc).__name__}: {exc}"}


def disk_free_gb(path: str) -> float | None:
    try:
        usage = shutil.disk_usage(path)
        return float(usage.free) / 1_000_000_000
    except Exception:
        return None


# ----------------------------------------------------------------------
# Transition evaluation (pure function for tests)
# ----------------------------------------------------------------------
def _enqueue(events: list[dict[str, str]], key: str, severity: str, text: str) -> None:
    if any(ev["key"] == key for ev in events):
        return
    events.append({"key": key, "severity": severity, "text": text})


def evaluate(
    state: dict[str, Any],
    snapshot: dict[str, Any],
    *,
    container: str,
    now_ts: float,
    free_gb: float | None,
    disk_min_gb: float,
    disk_path: str,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Compare last observed state with the current snapshot.

    Returns ``(new_state, events)`` where events are newly detected transitions
    (deduplicated by stable keys).  Sending happens separately.
    """
    new_state = dict(state)
    events: list[dict[str, str]] = []
    today = utc_day(now_ts)
    now_text = utc_text(now_ts)

    prev_running = state.get("container_running")
    if prev_running is not None:
        prev_running = bool(prev_running)
    prev_started = str(state.get("started_at") or "")
    prev_restarts = state.get("restart_count")
    prev_restarts = int(prev_restarts) if prev_restarts is not None else None
    prev_container_id = str(state.get("container_id") or "")

    running = bool(snapshot.get("running"))
    status = str(snapshot.get("status") or ("running" if running else "missing"))
    started_at = str(snapshot.get("started_at") or "")
    finished_at = str(snapshot.get("finished_at") or "")
    restart_count = int(snapshot.get("restart_count") or 0)
    container_id = str(snapshot.get("container_id") or "")
    exit_code = snapshot.get("exit_code")
    oom_killed = bool(snapshot.get("oom_killed"))
    inspect_error = str(snapshot.get("error") or "")

    # --- container down / recovery ------------------------------------
    if not running:
        if prev_running is not False:
            # Transition to down (or first observation is already down).
            key = f"watchdog:down:{container_id or 'missing'}:{started_at or 'unknown'}:{today}"
            lines = [
                f"[WATCHDOG] Container `{container}` KHÔNG chạy (status={status}).",
            ]
            if exit_code is not None:
                lines.append(f"ExitCode: {exit_code}" + (" · OOMKilled" if oom_killed else ""))
            if finished_at and finished_at.startswith("0001-"):
                finished_at = ""
            if finished_at:
                lines.append(f"Kết thúc (UTC): {finished_at}")
            lines.append(f"RestartCount: {restart_count}")
            if inspect_error:
                lines.append(f"Chi tiết: {inspect_error}")
            lines.append(f"Kiểm tra: docker logs --tail 100 {container}")
            _enqueue(events, key, "critical", "\n".join(lines))
        else:
            # Still down: send a daily reminder (new key per UTC day).
            key = f"watchdog:down:{container_id or 'missing'}:{started_at or 'unknown'}:{today}"
            _enqueue(
                events, key, "critical",
                f"[WATCHDOG] Container `{container}` vẫn KHÔNG chạy (status={status}).\n"
                f"Kiểm tra: docker logs --tail 100 {container}",
            )
    else:
        if prev_running is False:
            key = f"watchdog:recovered:{started_at or iso_utc(now_ts)}"
            _enqueue(
                events, key, "info",
                f"[WATCHDOG] Container `{container}` đã chạy lại.\n"
                f"Bắt đầu (UTC): {started_at or '—'} · RestartCount: {restart_count}",
            )
        elif prev_running is True:
            restarted = False
            reason = ""
            if prev_started and started_at and started_at != prev_started:
                restarted = True
                reason = "StartedAt thay đổi"
            if prev_restarts is not None and restart_count > prev_restarts:
                restarted = True
                reason = f"RestartCount tăng {prev_restarts} → {restart_count}"
            if prev_container_id and container_id and container_id != prev_container_id:
                restarted = True
                reason = "container ID thay đổi (tạo lại)"
            if restarted:
                key = f"watchdog:restart:{started_at or iso_utc(now_ts)}:{restart_count}"
                _enqueue(
                    events, key, "warning",
                    f"[WATCHDOG] Container `{container}` vừa khởi động lại ({reason}).\n"
                    f"Bắt đầu (UTC): {started_at or '—'} · RestartCount: {restart_count}",
                )
        # First observation while running: just record, no alert.

    # --- disk space ---------------------------------------------------
    prev_disk = str(state.get("disk_state") or DISK_STATE_OK)
    prev_disk_date = str(state.get("disk_alert_date") or "")
    if free_gb is None:
        disk_state = prev_disk or DISK_STATE_OK
    elif free_gb < float(disk_min_gb):
        disk_state = DISK_STATE_LOW
        if prev_disk != DISK_STATE_LOW or prev_disk_date != today:
            key = f"watchdog:disk:low:{today}"
            _enqueue(
                events, key, "critical",
                f"[WATCHDOG] Ổ đĩa sắp đầy tại {disk_path} — còn {free_gb:.1f} GB "
                f"(< {float(disk_min_gb):g} GB).\n"
                f"Thời điểm (UTC): {now_text}\n"
                "Hãy dọn work/ hoặc mở rộng dung lượng trước khi pipeline bị dừng.",
            )
        new_state["disk_alert_date"] = today
    else:
        disk_state = DISK_STATE_OK
        if prev_disk == DISK_STATE_LOW:
            key = f"watchdog:disk:ok:{iso_utc(now_ts)}"
            _enqueue(
                events, key, "info",
                f"[WATCHDOG] Ổ đĩa đã hồi phục tại {disk_path} — còn {free_gb:.1f} GB.",
            )
        new_state["disk_alert_date"] = ""

    new_state.update({
        "container_running": running,
        "container_status": status,
        "container_id": container_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "restart_count": restart_count,
        "last_check_utc": now_text,
        "disk_state": disk_state,
    })
    new_state.setdefault("disk_alert_date", "")
    return new_state, events


# ----------------------------------------------------------------------
# Outbox + Telegram Bot API
# ----------------------------------------------------------------------
def queue_events(state: dict[str, Any], events: list[dict[str, str]], now_ts: float) -> list[dict[str, Any]]:
    pending = list(state.get("pending") or [])
    recent = list(state.get("recent_events") or [])
    known_keys = {str(item.get("key")) for item in pending}
    known_keys.update(str(k) for k in (state.get("sent_keys") or []))
    for ev in events:
        key = str(ev["key"])
        recent.append({"at": utc_text(now_ts), "key": key, "severity": ev.get("severity", "info")})
        if key in known_keys:
            # Already queued or delivered (e.g. still-down reminder on the same
            # UTC day): never enqueue the same transition twice.
            continue
        pending.append({
            "key": key,
            "text": truncate(str(ev["text"])),
            "attempts": 0,
            "next_attempt_at": 0.0,
            "created_at": utc_text(now_ts),
        })
        known_keys.add(key)
    if len(recent) > RECENT_EVENT_LIMIT:
        recent = recent[-RECENT_EVENT_LIMIT:]
    state["pending"] = pending
    state["recent_events"] = recent
    return pending


def send_telegram(token: str, chat_id: str, text: str, *, timeout: float = 15.0) -> dict[str, Any]:
    """Plain-text Bot API sendMessage with redacted errors."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": str(chat_id),
        "text": truncate(text),
        "disable_web_page_preview": "true",
    }).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(1_000_000)
    except urllib.error.HTTPError as exc:
        description = ""
        retry_after: float | None = None
        try:
            payload = json.loads(exc.read(65536).decode("utf-8", "replace"))
            description = str(payload.get("description") or "")
            params = payload.get("parameters") or {}
            if isinstance(params, dict) and params.get("retry_after") is not None:
                retry_after = float(params["retry_after"])
        except Exception:
            description = ""
        err = RuntimeError(redact(f"Bot API {exc.code}: {description or 'HTTP error'}", token))
        setattr(err, "retry_after", retry_after)
        setattr(err, "permanent", int(exc.code) in (400, 401, 403, 404))
        raise err from None
    except Exception as exc:
        raise RuntimeError(redact(f"Lỗi mạng Bot API: {type(exc).__name__}: {exc}", token)) from None
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except Exception as exc:
        raise RuntimeError("Phản hồi Bot API không phải JSON") from exc
    if not isinstance(payload, dict) or not payload.get("ok"):
        description = str((payload or {}).get("description") or "") if isinstance(payload, dict) else ""
        raise RuntimeError(redact(f"Bot API từ chối: {description[:300]}", token))
    result = payload.get("result") or {}
    return {"ok": True, "message_id": result.get("message_id") if isinstance(result, dict) else None}


def dispatch_pending(
    state: dict[str, Any],
    *,
    token: str,
    chat_id: str,
    now_ts: float,
    max_per_run: int = 10,
    send_fn=None,
) -> dict[str, int]:
    counts = {"sent": 0, "failed": 0, "deferred": 0}
    pending = list(state.get("pending") or [])
    sent_keys = list(state.get("sent_keys") or [])
    sent_set = set(str(k) for k in sent_keys)
    remaining: list[dict[str, Any]] = []
    attempts_this_run = 0
    send_fn = send_fn or send_telegram
    for item in pending:
        key = str(item.get("key"))
        try:
            next_at = float(item.get("next_attempt_at") or 0.0)
        except (TypeError, ValueError):
            next_at = 0.0
        if next_at > now_ts or attempts_this_run >= max(1, int(max_per_run)):
            counts["deferred"] += 1
            remaining.append(item)
            continue
        attempts_this_run += 1
        item["attempts"] = int(item.get("attempts") or 0) + 1
        try:
            send_fn(token, chat_id, str(item.get("text") or ""))
        except Exception as exc:
            counts["failed"] += 1
            permanent = bool(getattr(exc, "permanent", False))
            retry_after = getattr(exc, "retry_after", None)
            backoff = min(60.0 * (2 ** min(item["attempts"] - 1, 5)), 1800.0)
            if retry_after is not None:
                backoff = max(backoff, float(retry_after))
            # Permanent config errors (bad token/chat) are retried slowly so a
            # fixed env file recovers without manual state cleanup.
            if permanent:
                backoff = max(backoff, 900.0)
            item["next_attempt_at"] = now_ts + backoff
            item["last_error"] = redact(f"{type(exc).__name__}: {exc}", token)[:500]
            remaining.append(item)
        else:
            counts["sent"] += 1
            if key not in sent_set:
                sent_keys.append(key)
                sent_set.add(key)
            item["sent_at"] = utc_text(now_ts)
    if len(sent_keys) > MAX_SENT_KEYS:
        sent_keys = sent_keys[-MAX_SENT_KEYS:]
    state["pending"] = remaining
    state["sent_keys"] = sent_keys
    return counts


def resolve_notify_settings(env_file: str | None, environ: dict[str, str] | None = None) -> dict[str, Any]:
    file_values = parse_env_file(env_file)
    env = dict(os.environ if environ is None else environ)
    def get(key: str) -> str:
        return (env.get(key) or file_values.get(key) or "").strip()
    token = ""
    source = ""
    for key in ("EDZ_LITE_NOTIFY_TOKEN", "TG_SENDER_4_TOKEN", "TG_SENDER_1_TOKEN"):
        value = get(key)
        if value:
            token = value
            source = key
            break
    chat_id = get("EDZ_LITE_NOTIFY_CHAT_ID") or "-1004306762566"
    try:
        disk_min_gb = float(get("EDZ_LITE_NOTIFY_DISK_MIN_GB") or "20")
    except ValueError:
        disk_min_gb = 20.0
    enabled_raw = get("EDZ_LITE_NOTIFY_ENABLED")
    enabled = True
    if enabled_raw:
        enabled = enabled_raw.lower() not in ("0", "false", "no", "off", "disabled")
    return {
        "token": token,
        "token_source": source,
        "chat_id": chat_id,
        "disk_min_gb": disk_min_gb,
        "enabled": enabled,
    }


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def run_watchdog(args: argparse.Namespace, *, now_ts: float | None = None) -> dict[str, Any]:
    now_ts = float(time.time() if now_ts is None else now_ts)
    settings = resolve_notify_settings(args.env_file)
    state = load_state(args.state_file)
    snapshot = inspect_container(args.container, docker_bin=args.docker_bin)
    free_gb = disk_free_gb(args.disk_path)
    new_state, events = evaluate(
        state,
        snapshot,
        container=args.container,
        now_ts=now_ts,
        free_gb=free_gb,
        disk_min_gb=float(args.disk_min_gb if args.disk_min_gb is not None else settings["disk_min_gb"]),
        disk_path=args.disk_path,
    )
    queue_events(new_state, events, now_ts)
    result: dict[str, Any] = {
        "checked_at": utc_text(now_ts),
        "container": args.container,
        "running": bool(snapshot.get("running")),
        "status": snapshot.get("status") or ("missing" if not snapshot.get("found") else ""),
        "restart_count": snapshot.get("restart_count"),
        "free_gb": round(free_gb, 2) if free_gb is not None else None,
        "new_events": [ev["key"] for ev in events],
        "pending_before": len(list(new_state.get("pending") or [])),
    }
    dispatch_counts = {"sent": 0, "failed": 0, "deferred": 0}
    if new_state.get("pending"):
        if args.dry_run:
            # Dry run never sends Telegram messages and never saves state.
            result["dry_run"] = True
        elif settings["enabled"] and settings["token"] and settings["chat_id"]:
            dispatch_counts = dispatch_pending(
                new_state,
                token=settings["token"],
                chat_id=settings["chat_id"],
                now_ts=now_ts,
                max_per_run=int(args.max_per_run),
            )
        else:
            result["notify_disabled"] = True
    result["dispatch"] = dispatch_counts
    result["pending_after"] = len(list(new_state.get("pending") or []))
    if not args.dry_run:
        save_state(args.state_file, new_state)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Host watchdog for the edz-lite container")
    parser.add_argument("--container", default="edz-lite")
    parser.add_argument("--env-file", default="/home/oumijia/edz-lite/edz-lite.env")
    parser.add_argument("--state-file", default="/home/oumijia/edz-lite/watchdog-state.json")
    parser.add_argument("--disk-path", default="/home/oumijia/edz-lite/data")
    parser.add_argument("--disk-min-gb", type=float, default=None)
    parser.add_argument("--max-per-run", type=int, default=10)
    parser.add_argument("--docker-bin", default="docker")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_watchdog(args)
    except Exception as exc:
        print(json.dumps({"watchdog_error": redact(f"{type(exc).__name__}: {exc}")}, ensure_ascii=False))
        return 2
    print(json.dumps({"watchdog": result}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
