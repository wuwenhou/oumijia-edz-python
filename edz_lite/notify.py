"""Operator notifications for edz-lite (Telegram Bot API, text only).

The notifier is deliberately isolated from the processing core:

* every alert is first stored in the internal SQLite ``notifications`` table;
* the table is an outbox with unique ``event_key`` deduplication and retry
  bookkeeping, never exported to XLSX and never mixed with the three public
  tables (Downloads / Uploads / Errors);
* failures to send a notification are recorded and retried, but never raise
  into the pipeline;
* bot tokens, API hashes and session paths are never written to SQLite, CLI
  output or error messages.

Messages are sent as plain text (no ``parse_mode``) and truncated to 3900
characters.  Only the Python standard library is used.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from . import __version__
from . import constants as C
from . import db as dbm
from . import planner

MAX_MESSAGE_CHARS = 3900
MAX_SUBJECT_CHARS = 300
MAX_BODY_CHARS = 3600
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_MIN_INTERVAL = 300.0

CATEGORY_TAGS = {
    "pause": "PAUSE",
    "errors": "ERROR",
    "retry": "RETRY",
    "disk": "DISK",
    "startup": "STARTUP",
    "summary": "SUMMARY",
    "crash": "CRASH",
    "test": "TEST",
    "control": "CONTROL",
}

_TOKEN_RE = re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{20,}\b")
_BOT_URL_RE = re.compile(r"(api\.telegram\.org/bot)[^/\s]+", re.IGNORECASE)


class NotifyError(RuntimeError):
    """Safe notification error: never contains the bot token or request URL."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int | None = None,
        retry_after: float | None = None,
        permanent: bool = False,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.retry_after = retry_after
        self.permanent = bool(permanent)


# ----------------------------------------------------------------------
# Secret redaction
# ----------------------------------------------------------------------
def _env_secret_values(extra: list[str] | None = None) -> list[str]:
    secrets: list[str] = []
    for key, value in os.environ.items():
        upper = key.upper()
        if not value or len(value) < 6:
            continue
        if upper.endswith("_TOKEN") or upper.endswith("_API_HASH") or upper.endswith("_PASSWORD"):
            secrets.append(value)
    for item in extra or []:
        if item and len(str(item)) >= 6:
            secrets.append(str(item))
    # Longest first so a full token is replaced before any shorter prefix.
    return sorted(set(secrets), key=len, reverse=True)


def redact_secrets(text: Any, extra: list[str] | None = None) -> str:
    value = "" if text is None else str(text)
    value = _BOT_URL_RE.sub(r"\1<TOKEN>", value)
    value = _TOKEN_RE.sub("<BOT_TOKEN>", value)
    for secret in _env_secret_values(extra):
        if secret in value:
            value = value.replace(secret, "<SECRET>")
    return value


def truncate(text: str, limit: int, suffix: str = "…") -> str:
    value = str(text)
    if len(value) <= limit:
        return value
    if limit <= len(suffix):
        return value[:limit]
    return value[: limit - len(suffix)] + suffix


def utc_text(now_ts: float | None = None) -> str:
    return dbm.utc_now_str(now_ts)


def _iso_utc(now_ts: float) -> str:
    return datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")


# ----------------------------------------------------------------------
# Telegram Bot API (stdlib urllib, token-safe errors)
# ----------------------------------------------------------------------
def _parse_http_error(exc: urllib.error.HTTPError, token: str | None) -> NotifyError:
    status = int(getattr(exc, "code", 0) or 0)
    description = ""
    retry_after: float | None = None
    try:
        raw = exc.read(65536)
        payload = json.loads(raw.decode("utf-8", "replace"))
        if isinstance(payload, dict):
            description = str(payload.get("description") or "")
            parameters = payload.get("parameters") or {}
            if isinstance(parameters, dict) and parameters.get("retry_after") is not None:
                retry_after = float(parameters["retry_after"])
    except Exception:
        description = ""
    if not description:
        description = f"HTTP {status}"
    permanent = status in (400, 401, 403, 404)
    message = redact_secrets(f"Bot API {status}: {description[:300]}", [token] if token else None)
    return NotifyError(
        message, http_status=status, retry_after=retry_after, permanent=permanent
    )


def bot_api_call(
    token: str,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    timeout: float = 15.0,
) -> Any:
    """Call a Telegram Bot API method. Raises :class:`NotifyError` on failure."""
    clean_token = (token or "").strip()
    if not clean_token:
        raise NotifyError("Thiếu token Bot API", permanent=True)
    url = f"https://api.telegram.org/bot{clean_token}/{method}"
    data: bytes | None = None
    if params:
        data = urllib.parse.urlencode(
            {k: v for k, v in params.items() if v is not None}
        ).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(4_000_000)
    except urllib.error.HTTPError as exc:
        raise _parse_http_error(exc, clean_token) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", None) or type(exc).__name__
        raise NotifyError(
            redact_secrets(f"Lỗi mạng Bot API ({method}): {type(exc).__name__}: {reason}", [clean_token])
        ) from None
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except Exception as exc:
        raise NotifyError(f"Phản hồi Bot API không phải JSON ({method})") from exc
    if not isinstance(payload, dict) or not payload.get("ok"):
        description = ""
        if isinstance(payload, dict):
            description = str(payload.get("description") or "")
        raise NotifyError(
            redact_secrets(f"Bot API từ chối ({method}): {description[:300]}", [clean_token]),
            permanent=False,
        )
    return payload.get("result")


def send_bot_message(
    token: str,
    chat_id: int | str,
    text: str,
    *,
    timeout: float = 15.0,
    reply_to_message_id: int | None = None,
    disable_notification: bool = False,
    reply_markup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send one plain-text message, optionally with an inline keyboard.
    Never logs or embeds the token in errors."""
    message = truncate(redact_secrets(text), MAX_MESSAGE_CHARS)
    params: dict[str, Any] = {
        "chat_id": str(chat_id),
        "text": message,
        "disable_web_page_preview": "true",
    }
    if reply_to_message_id is not None:
        params["reply_to_message_id"] = str(int(reply_to_message_id))
        params["allow_sending_without_reply"] = "true"
    if disable_notification:
        params["disable_notification"] = "true"
    if reply_markup is not None:
        params["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    result = bot_api_call(token, "sendMessage", params, timeout=timeout)
    message_id = 0
    if isinstance(result, dict):
        try:
            message_id = int(result.get("message_id") or 0)
        except (TypeError, ValueError):
            message_id = 0
    return {"ok": True, "message_id": message_id}


def get_updates(
    token: str,
    offset: int = 0,
    *,
    poll_timeout: int = 25,
) -> list[dict[str, Any]]:
    params = {
        "offset": str(int(offset)),
        "timeout": str(int(poll_timeout)),
        "allowed_updates": json.dumps(["message", "callback_query"]),
    }
    result = bot_api_call(token, "getUpdates", params, timeout=float(poll_timeout) + 10.0)
    return [item for item in (result or []) if isinstance(item, dict)]


def answer_callback_query(
    token: str,
    callback_query_id: str,
    text: str = "",
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Acknowledge an inline-button press. Raises NotifyError on failure."""
    params: dict[str, Any] = {"callback_query_id": str(callback_query_id)}
    if text:
        params["text"] = str(text)[:200]
    result = bot_api_call(token, "answerCallbackQuery", params, timeout=timeout)
    return result if isinstance(result, dict) else {}


def delete_bot_message(
    token: str,
    chat_id: int | str,
    message_id: int,
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Delete one message (e.g. a message containing a freshly created key)."""
    result = bot_api_call(
        token,
        "deleteMessage",
        {"chat_id": str(chat_id), "message_id": str(int(message_id))},
        timeout=timeout,
    )
    return result if isinstance(result, dict) else {}


def get_chat_member(token: str, chat_id: int | str, user_id: int) -> dict[str, Any]:
    result = bot_api_call(
        token, "getChatMember", {"chat_id": str(chat_id), "user_id": str(int(user_id))}, timeout=10.0
    )
    return result if isinstance(result, dict) else {}


# ----------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------
def _env_bool(value: str | None, default: bool) -> bool:
    if value is None or not str(value).strip():
        return default
    return str(value).strip().lower() not in ("0", "false", "no", "off", "disabled")


def _env_int(value: str | None, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _env_float(value: str | None, default: float) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


@dataclass
class NotifyConfig:
    chat_id: int | None
    token: str | None
    enabled: bool = True
    summary_hours: float = 12.0
    retry_threshold: int = 3
    retry_alert_cooldown_s: float = 3600.0
    disk_min_gb: float = 20.0
    max_per_run: int = 10
    min_interval: float = DEFAULT_MIN_INTERVAL
    backlog: bool = False
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    disk_path: str = "."
    token_source: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.token and self.chat_id is not None)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "NotifyConfig":
        env = dict(os.environ if env is None else env)
        token = ""
        token_source = ""
        for key in ("EDZ_LITE_NOTIFY_TOKEN", "TG_SENDER_4_TOKEN", "TG_SENDER_1_TOKEN"):
            value = (env.get(key) or "").strip()
            if value:
                token = value
                token_source = key
                break
        chat_raw = (env.get("EDZ_LITE_NOTIFY_CHAT_ID") or "").strip()
        chat_id: int | None
        if chat_raw:
            try:
                chat_id = int(chat_raw)
            except ValueError:
                chat_id = None
        else:
            chat_id = int(C.CONTROL_CHAT_ID)
        enabled = _env_bool(env.get("EDZ_LITE_NOTIFY_ENABLED"), True)
        disk_path = (
            (env.get("EDZ_LITE_NOTIFY_DISK_PATH") or "").strip()
            or (env.get("EDZ_LITE_DATA") or "").strip()
            or "."
        )
        return cls(
            chat_id=chat_id,
            token=token or None,
            enabled=enabled,
            summary_hours=_env_float(env.get("EDZ_LITE_NOTIFY_SUMMARY_HOURS"), 12.0),
            retry_threshold=max(1, _env_int(env.get("EDZ_LITE_NOTIFY_RETRY_THRESHOLD"), 3)),
            retry_alert_cooldown_s=max(0.0, _env_float(env.get("EDZ_LITE_NOTIFY_RETRY_COOLDOWN_S"), 3600.0)),
            disk_min_gb=_env_float(env.get("EDZ_LITE_NOTIFY_DISK_MIN_GB"), 20.0),
            max_per_run=max(1, _env_int(env.get("EDZ_LITE_NOTIFY_MAX_PER_RUN"), 10)),
            min_interval=max(0.0, _env_float(env.get("EDZ_LITE_NOTIFY_MIN_INTERVAL"), DEFAULT_MIN_INTERVAL)),
            backlog=_env_bool(env.get("EDZ_LITE_NOTIFY_BACKLOG"), False),
            max_attempts=max(1, _env_int(env.get("EDZ_LITE_NOTIFY_MAX_ATTEMPTS"), DEFAULT_MAX_ATTEMPTS)),
            disk_path=disk_path,
            token_source=token_source,
        )

    def safe_summary(self) -> dict[str, Any]:
        """Non-secret summary for CLI output (no token, no chat id)."""
        return {
            "configured": self.configured,
            "enabled": bool(self.enabled),
            "token_configured": bool(self.token),
            "chat_configured": self.chat_id is not None,
            "summary_hours": self.summary_hours,
            "retry_threshold": self.retry_threshold,
            "retry_alert_cooldown_s": self.retry_alert_cooldown_s,
            "disk_min_gb": self.disk_min_gb,
            "max_per_run": self.max_per_run,
            "min_interval": self.min_interval,
            "backlog": self.backlog,
            "max_attempts": self.max_attempts,
        }


# ----------------------------------------------------------------------
# Notifier
# ----------------------------------------------------------------------
class Notifier:
    def __init__(
        self,
        conn: sqlite3.Connection,
        config: NotifyConfig | None = None,
        *,
        now_fn: Callable[[], float] = time.time,
        send_fn: Callable[[str, Any, str], dict[str, Any]] | None = None,
        api_fn: Callable[..., Any] | None = None,
        disk_usage_fn: Callable[[str], Any] | None = None,
    ) -> None:
        self.conn = conn
        self.cfg = config or NotifyConfig.from_env()
        self.now_fn = now_fn
        self.send_fn = send_fn or (lambda token, chat_id, text: send_bot_message(token, chat_id, text))
        self.api_fn = api_fn or (
            lambda token, method, params=None, timeout=15.0: bot_api_call(
                token, method, params, timeout=timeout
            )
        )
        self.disk_usage_fn = disk_usage_fn or (lambda path: shutil.disk_usage(path))

    # -- helpers ---------------------------------------------------------
    def _now(self) -> float:
        return float(self.now_fn())

    def _free_gb(self) -> float | None:
        try:
            usage = self.disk_usage_fn(self.cfg.disk_path)
            free = getattr(usage, "free", None)
            if free is None:
                free = usage[2]
            return float(free) / 1_000_000_000
        except Exception:
            return None

    def _clean(self, value: str, limit: int) -> str:
        return truncate(redact_secrets(value, [self.cfg.token] if self.cfg.token else None), limit)

    def format_message(self, row: sqlite3.Row | dict[str, Any]) -> str:
        category = str(row["category"])
        tag = CATEGORY_TAGS.get(category, category.upper())
        subject = redact_secrets(row["subject"], [self.cfg.token] if self.cfg.token else None)
        body = redact_secrets(row["body"], [self.cfg.token] if self.cfg.token else None)
        text = f"[{tag}] {subject}".strip()
        if body:
            text += "\n" + body
        return truncate(text, MAX_MESSAGE_CHARS)

    def enqueue(
        self,
        event_key: str,
        category: str,
        severity: str,
        subject: str,
        body: str = "",
        *,
        unit_key: str | None = None,
    ) -> bool:
        """Insert one notification if its event_key is new (idempotent)."""
        now_text = utc_text(self._now())
        clean_subject = self._clean(subject, MAX_SUBJECT_CHARS)
        clean_body = self._clean(body, MAX_BODY_CHARS)
        try:
            with dbm.transaction(self.conn):
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO notifications("
                    "event_key, category, severity, unit_key, subject, body, state, "
                    "attempts, next_attempt_at, created_at, updated_at) "
                    "VALUES(?, ?, ?, ?, ?, ?, 'pending', 0, NULL, ?, ?)",
                    (
                        str(event_key), category, severity, unit_key,
                        clean_subject, clean_body, now_text, now_text,
                    ),
                )
                return cur.rowcount == 1
        except sqlite3.OperationalError:
            # Old database opened read-only without the notifications table.
            return False

    # -- outbox dispatch -------------------------------------------------
    def reset_stale_sending(self, stale_seconds: float = 900.0) -> int:
        now_ts = self._now()
        now_text = utc_text(now_ts)
        cutoff = utc_text(now_ts - float(stale_seconds))
        with dbm.transaction(self.conn):
            cur = self.conn.execute(
                "UPDATE notifications SET state='pending', next_attempt_at=NULL, "
                "last_error='stale sending reset', updated_at=? "
                "WHERE state='sending' AND updated_at < ?",
                (now_text, cutoff),
            )
            return int(cur.rowcount or 0)

    def dispatch(self, *, limit: int | None = None) -> dict[str, int]:
        counts = {"sent": 0, "failed": 0, "retried": 0, "skipped": 0}
        if not self.cfg.configured:
            return counts
        now_ts = self._now()
        max_batch = max(1, int(limit if limit is not None else self.cfg.max_per_run))
        due_rows = self.conn.execute(
            "SELECT id FROM notifications WHERE state='pending' "
            "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
            "ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, id "
            "LIMIT ?",
            (now_ts, max_batch),
        ).fetchall()
        for item in due_rows:
            now_ts = self._now()
            now_text = utc_text(now_ts)
            current = self.conn.execute(
                "SELECT * FROM notifications WHERE id=?", (int(item["id"]),)
            ).fetchone()
            if current is None or current["state"] != "pending":
                continue
            # Pace low-priority info messages (startup/summary/recovered) so a
            # burst cannot flood the control group.
            if current["severity"] == "info" and self.cfg.min_interval > 0:
                raw_last = dbm.meta_get(self.conn, "notify.last_info_at")
                last_info = float(raw_last) if raw_last else 0.0
                if last_info and now_ts - last_info < self.cfg.min_interval:
                    with dbm.transaction(self.conn):
                        self.conn.execute(
                            "UPDATE notifications SET next_attempt_at=?, updated_at=? WHERE id=?",
                            (last_info + self.cfg.min_interval, now_text, int(current["id"])),
                        )
                    counts["skipped"] += 1
                    continue
            with dbm.transaction(self.conn):
                cur = self.conn.execute(
                    "UPDATE notifications SET state='sending', attempts=attempts+1, updated_at=? "
                    "WHERE id=? AND state='pending'",
                    (now_text, int(current["id"])),
                )
                claimed = cur.rowcount == 1
            if not claimed:
                counts["skipped"] += 1
                continue
            row = self.conn.execute(
                "SELECT * FROM notifications WHERE id=?", (int(current["id"]),)
            ).fetchone()
            attempts = int(row["attempts"] or 0)
            text = self.format_message(row)
            try:
                result = self.send_fn(self.cfg.token, self.cfg.chat_id, text)
            except NotifyError as exc:
                error_text = self._clean(str(exc), 500)
                permanent = bool(exc.permanent)
                retry_after = exc.retry_after
            except Exception as exc:  # defensive: never let notify break the caller
                error_text = self._clean(f"{type(exc).__name__}: {exc}", 500)
                permanent = False
                retry_after = None
            else:
                message_id = 0
                if isinstance(result, dict):
                    try:
                        message_id = int(result.get("message_id") or 0)
                    except (TypeError, ValueError):
                        message_id = 0
                with dbm.transaction(self.conn):
                    self.conn.execute(
                        "UPDATE notifications SET state='sent', sent_at=?, sent_message_id=?, "
                        "last_error=NULL, next_attempt_at=NULL, updated_at=? WHERE id=?",
                        (now_text, message_id, now_text, int(row["id"])),
                    )
                    if row["severity"] == "info":
                        dbm.meta_set(self.conn, "notify.last_info_at", str(now_ts))
                counts["sent"] += 1
                continue
            if permanent or attempts >= int(self.cfg.max_attempts):
                with dbm.transaction(self.conn):
                    self.conn.execute(
                        "UPDATE notifications SET state='failed', last_error=?, "
                        "next_attempt_at=NULL, updated_at=? WHERE id=?",
                        (error_text, now_text, int(row["id"])),
                    )
                counts["failed"] += 1
            else:
                delay = min(60.0 * (2 ** max(0, attempts - 1)), 1800.0)
                if retry_after is not None:
                    delay = max(delay, float(retry_after))
                with dbm.transaction(self.conn):
                    self.conn.execute(
                        "UPDATE notifications SET state='pending', last_error=?, "
                        "next_attempt_at=?, updated_at=? WHERE id=?",
                        (error_text, now_ts + delay, now_text, int(row["id"])),
                    )
                counts["retried"] += 1
        return counts

    # -- event producers -------------------------------------------------
    def check_disk(self, *, force_min_gb: float | None = None) -> str | None:
        if not self.cfg.configured:
            return None
        free_gb = self._free_gb()
        if free_gb is None:
            return None
        threshold = float(force_min_gb if force_min_gb is not None else self.cfg.disk_min_gb)
        now_ts = self._now()
        today = datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y%m%d")
        prev_state = dbm.meta_get(self.conn, "notify.disk_state") or "ok"
        prev_date = dbm.meta_get(self.conn, "notify.disk_alert_date") or ""
        result: str | None = None
        if free_gb < threshold:
            if prev_state != "low" or prev_date != today:
                key = f"disk:low:{today}"
                self.enqueue(
                    key, "disk", "critical",
                    f"Ổ đĩa sắp đầy — còn {free_gb:.1f} GB (< {threshold:g} GB)",
                    f"Đường dẫn: {self.cfg.disk_path}\n"
                    f"Hãy dọn work/ hoặc mở rộng dung lượng trước khi pipeline bị dừng.",
                )
                result = key
            with dbm.transaction(self.conn):
                dbm.meta_set(self.conn, "notify.disk_state", "low")
                dbm.meta_set(self.conn, "notify.disk_alert_date", today)
        else:
            if prev_state == "low":
                key = f"disk:recovered:{_iso_utc(now_ts)}"
                self.enqueue(
                    key, "disk", "info",
                    f"Ổ đĩa đã hồi phục — còn {free_gb:.1f} GB",
                    f"Đường dẫn: {self.cfg.disk_path}",
                )
                result = key
            with dbm.transaction(self.conn):
                dbm.meta_set(self.conn, "notify.disk_state", "ok")
                dbm.meta_set(self.conn, "notify.disk_alert_date", "")
        return result

    def poll_new_errors(self) -> int:
        """Enqueue one digest for new Errors rows (cursor in meta)."""
        if not self.cfg.configured:
            return 0
        cursor_raw = dbm.meta_get(self.conn, "notify.error_cursor")
        if cursor_raw is None:
            cursor = 0 if self.cfg.backlog else dbm.max_stt(self.conn, "errors")
            with dbm.transaction(self.conn):
                dbm.meta_set(self.conn, "notify.error_cursor", str(cursor))
        else:
            try:
                cursor = int(cursor_raw)
            except ValueError:
                cursor = dbm.max_stt(self.conn, "errors")
        rows = self.conn.execute(
            "SELECT stt, error_group, file_part, source_file, message_id, reason, occurred_utc "
            "FROM errors WHERE stt > ? ORDER BY stt LIMIT 10",
            (cursor,),
        ).fetchall()
        if not rows:
            return 0
        first = int(rows[0]["stt"])
        last = int(rows[-1]["stt"])
        lines: list[str] = []
        for row in rows:
            mid = row["message_id"] if row["message_id"] is not None else "—"
            lines.append(
                f"#{int(row['stt'])} · {row['error_group']} · {row['file_part'] or '—'}\n"
                f"   Nguồn: {row['source_file'] or '—'} · Msg: {mid} · {row['occurred_utc']}\n"
                f"   Lý do: {truncate(str(row['reason'] or ''), 260)}"
            )
        subject = (
            f"Lỗi mới #{first}" if len(rows) == 1 else f"{len(rows)} lỗi mới (#{first}–#{last})"
        )
        key = f"errors:{first}-{last}"
        self.enqueue(key, "errors", "warning", subject, "\n".join(lines))
        with dbm.transaction(self.conn):
            dbm.meta_set(self.conn, "notify.error_cursor", str(last))
        return len(rows)

    def poll_unit_events(self) -> int:
        """Turn new pause/retry events into notifications.

        Uses ``events.id`` (not ``units.attempts``) as the dedupe identity so a
        later ``retry-paused`` reset (which zeroes attempts) cannot re-alert an
        old event.
        """
        if not self.cfg.configured:
            return 0
        cursor_raw = dbm.meta_get(self.conn, "notify.event_cursor")
        if cursor_raw is None:
            max_row = self.conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM events").fetchone()
            cursor = 0 if self.cfg.backlog else int(max_row["m"])
            with dbm.transaction(self.conn):
                dbm.meta_set(self.conn, "notify.event_cursor", str(cursor))
        else:
            try:
                cursor = int(cursor_raw)
            except ValueError:
                cursor = 0
        rows = self.conn.execute(
            "SELECT id, at, event, unit_key, part_name, message_id, detail "
            "FROM events WHERE id > ? ORDER BY id LIMIT 200",
            (cursor,),
        ).fetchall()
        if not rows:
            return 0
        enqueued = 0
        for row in rows:
            try:
                detail = json.loads(row["detail"]) if row["detail"] else {}
            except Exception:
                detail = {}
            if not isinstance(detail, dict):
                detail = {}
            kind = str(row["event"])
            if kind not in (
                "unit.manual_review", "unit.paused_exhausted", "unit.unexpected_error",
                "unit.retry_wait",
            ):
                continue
            unit_key = row["unit_key"] or "?"
            unit = self.conn.execute(
                "SELECT source_name FROM units WHERE unit_key=?", (unit_key,)
            ).fetchone()
            source_name = str(unit["source_name"]) if unit is not None else ""
            subject = f"{unit_key} — {source_name}" if source_name else unit_key
            error_text = truncate(str(detail.get("error") or ""), 700)
            if kind == "unit.retry_wait":
                attempts = int(detail.get("attempts") or 0)
                if attempts < int(self.cfg.retry_threshold):
                    continue
                # One retry alert per unit per cooldown window: a large unit can
                # hit dozens of FloodWaits in a row, and each event would
                # otherwise become its own message (D21).
                cooldown = float(self.cfg.retry_alert_cooldown_s)
                alert_key = f"notify.retry_alert_at:{unit_key}"
                if cooldown > 0:
                    last_raw = dbm.meta_get(self.conn, alert_key)
                    if last_raw:
                        try:
                            if self._now() - float(last_raw) < cooldown:
                                continue
                        except ValueError:
                            pass
                next_at = detail.get("next_attempt_at")
                try:
                    next_text = dbm.utc_now_str(float(next_at)) if next_at is not None else "—"
                except (TypeError, ValueError):
                    next_text = "—"
                body = (
                    f"Thử lại lần {attempts} (ngưỡng {self.cfg.retry_threshold}).\n"
                    f"Lỗi: {error_text}\n"
                    f"Lần kế tiếp (UTC): {next_text}"
                )
                key = f"retry:{unit_key}:{int(row['id'])}"
                if self.enqueue(key, "retry", "warning", subject, body, unit_key=unit_key):
                    enqueued += 1
                    if cooldown > 0:
                        with dbm.transaction(self.conn):
                            dbm.meta_set(self.conn, alert_key, str(self._now()))
                continue
            labels = {
                "unit.manual_review": "Cần kiểm tra thủ công (kết quả gửi mơ hồ)",
                "unit.paused_exhausted": "Hết số lần thử lại",
                "unit.unexpected_error": "Lỗi bất ngờ khi xử lý unit",
            }
            lines = [f"Loại: {labels[kind]}"]
            if detail.get("attempts") is not None:
                lines.append(f"Lần thử: {detail.get('attempts')}/{self.cfg.max_attempts}")
            if error_text:
                lines.append(f"Chi tiết: {error_text}")
            lines.append(f"Thời điểm (UTC): {row['at']}")
            if kind == "unit.manual_review":
                posting = self.conn.execute(
                    "SELECT id, part_name FROM output_parts WHERE unit_key=? AND status=? "
                    "ORDER BY id LIMIT 3",
                    (unit_key, C.PART_POSTING),
                ).fetchall()
                if posting:
                    parts = ", ".join(f"#{int(p['id'])} {p['part_name']}" for p in posting)
                    lines.append(f"Part đang 'posting': {parts}")
                    lines.append(
                        "Xử lý: kiểm tra kênh đích rồi chạy resolve-part --part-id "
                        f"{int(posting[0]['id'])} --action posted|retry"
                    )
                else:
                    lines.append("Xử lý: kiểm tra kênh đích và output_parts rồi resolve-part.")
            else:
                lines.append(
                    "Xử lý: xem log, khắc phục nguyên nhân rồi chạy run --live --retry-paused."
                )
            key = f"pause:{unit_key}:{int(row['id'])}"
            if self.enqueue(key, "pause", "critical", subject, "\n".join(lines), unit_key=unit_key):
                enqueued += 1
        with dbm.transaction(self.conn):
            dbm.meta_set(self.conn, "notify.event_cursor", str(int(rows[-1]["id"])))
        return enqueued

    def _queue_line(self) -> tuple[str, dict[str, Any]]:
        queue = planner.queue_summary(self.conn)
        by_status = queue.get("by_status", {})
        total = int(queue.get("total_units", 0))
        done = int(by_status.get(C.UNIT_DONE, 0)) + int(by_status.get(C.UNIT_SKIPPED, 0))
        line = (
            f"Hàng đợi: {done}/{total} unit xong · {int(by_status.get(C.UNIT_PENDING, 0))} chờ · "
            f"{int(by_status.get(C.UNIT_PAUSED, 0))} tạm dừng · "
            f"{int(by_status.get(C.UNIT_RETRY_WAIT, 0))} chờ thử lại · "
            f"{int(by_status.get(C.UNIT_IN_PROGRESS, 0))} đang chạy"
        )
        return line, queue

    def _counts_line(self) -> str:
        counts = dbm.table_counts(self.conn)
        dup_row = self.conn.execute("SELECT COUNT(*) FROM duplicate_parts").fetchone()
        posting_row = self.conn.execute(
            "SELECT COUNT(*) FROM output_parts WHERE status=?", (C.PART_POSTING,)
        ).fetchone()
        free_gb = self._free_gb()
        disk = f"{free_gb:.1f} GB trống" if free_gb is not None else "không đọc được"
        return (
            f"Đã đăng: {counts['uploads']} · Trùng: {int(dup_row[0] if dup_row else 0)} · "
            f"Lỗi: {counts['errors']} · Part đang gửi: {int(posting_row[0] if posting_row else 0)} · "
            f"Ổ đĩa: {disk}"
        )

    def maybe_startup(self, boot_id: str | None = None) -> str | None:
        if not self.cfg.configured:
            return None
        boot = (boot_id or os.environ.get("EDZ_LITE_BOOT_ID") or "").strip()
        if not boot:
            boot = "manual-" + _iso_utc(self._now())
        key = f"startup:{boot}"
        queue_line, _ = self._queue_line()
        body = "\n".join([
            queue_line,
            self._counts_line(),
            f"Thông báo: bật (ngưỡng đĩa {self.cfg.disk_min_gb:g} GB, tổng kết mỗi "
            f"{self.cfg.summary_hours:g}h)",
        ])
        if self.enqueue(key, "startup", "info", f"edz-lite {__version__} khởi động", body):
            return key
        return None

    def maybe_summary(self, *, force: bool = False) -> str | None:
        if not self.cfg.configured:
            return None
        now_ts = self._now()
        period_sec = max(0.0, float(self.cfg.summary_hours) * 3600.0)
        if period_sec <= 0 and not force:
            return None
        last_raw = dbm.meta_get(self.conn, "notify.last_summary_at")
        last_ts: float | None = None
        if last_raw:
            try:
                last_ts = float(last_raw)
            except ValueError:
                last_ts = None
        if last_ts is None and not force:
            # First run: establish the baseline; the first summary is due after
            # one full period instead of immediately at startup.
            with dbm.transaction(self.conn):
                dbm.meta_set(self.conn, "notify.last_summary_at", str(now_ts))
            return None
        if not force and last_ts is not None and now_ts - last_ts < period_sec:
            return None
        window_start = last_ts if last_ts is not None else now_ts - (period_sec or 12 * 3600.0)
        window_start = min(window_start, now_ts)
        start_text = utc_text(window_start)
        bucket = int(now_ts // period_sec) if period_sec > 0 else int(now_ts)
        key = f"summary:{bucket}"
        exists = self.conn.execute(
            "SELECT 1 FROM notifications WHERE event_key=?", (key,)
        ).fetchone()
        if exists is not None:
            if not force:
                return None
            key = f"summary:{bucket}:manual:{int(now_ts)}"

        def _count(sql: str, *params: Any) -> int:
            row = self.conn.execute(sql, params).fetchone()
            return int(row[0] if row else 0)

        units_done = _count(
            "SELECT COUNT(*) FROM units WHERE status=? AND finished_at >= ?",
            C.UNIT_DONE, start_text,
        )
        posted = _count("SELECT COUNT(*) FROM uploads WHERE sent_utc >= ?", start_text)
        dups = _count("SELECT COUNT(*) FROM duplicate_parts WHERE detected_at >= ?", start_text)
        errors = _count("SELECT COUNT(*) FROM errors WHERE occurred_utc >= ?", start_text)
        queue_line, _ = self._queue_line()
        hours_label = f"{self.cfg.summary_hours:g}h" if self.cfg.summary_hours > 0 else "thủ công"
        body = "\n".join([
            f"Trong kỳ: +{units_done} unit xong · +{posted} part đã đăng · "
            f"+{dups} trùng · +{errors} lỗi mới",
            queue_line,
            self._counts_line(),
        ])
        enqueued = self.enqueue(key, "summary", "info", f"Tổng kết {hours_label}", body)
        with dbm.transaction(self.conn):
            dbm.meta_set(self.conn, "notify.last_summary_at", str(now_ts))
        return key if enqueued else None

    def enqueue_crash(self, exc: BaseException, boot_id: str | None = None) -> str:
        boot = (boot_id or os.environ.get("EDZ_LITE_BOOT_ID") or "manual").strip()
        key = f"crash:{boot}:{int(self._now())}"
        body = f"Loại lỗi: {type(exc).__name__}\nChi tiết: {truncate(str(exc), 1200)}\nThời điểm (UTC): {utc_text(self._now())}"
        self.enqueue(key, "crash", "critical", "edz-lite gặp lỗi không xử lý", body)
        return key

    def tick(self) -> dict[str, Any]:
        """One periodic pass used by the notify daemon."""
        result: dict[str, Any] = {"configured": self.cfg.configured}
        if not self.cfg.configured:
            return result
        try:
            result["stale_reset"] = self.reset_stale_sending()
        except Exception as exc:
            result["stale_reset_error"] = redact_secrets(f"{type(exc).__name__}: {exc}", [self.cfg.token])
        try:
            result["errors"] = self.poll_new_errors()
        except Exception as exc:
            result["errors_error"] = redact_secrets(f"{type(exc).__name__}: {exc}", [self.cfg.token])
        try:
            result["events"] = self.poll_unit_events()
        except Exception as exc:
            result["events_error"] = redact_secrets(f"{type(exc).__name__}: {exc}", [self.cfg.token])
        try:
            result["disk"] = self.check_disk()
        except Exception as exc:
            result["disk_error"] = redact_secrets(f"{type(exc).__name__}: {exc}", [self.cfg.token])
        try:
            result["summary"] = self.maybe_summary()
        except Exception as exc:
            result["summary_error"] = redact_secrets(f"{type(exc).__name__}: {exc}", [self.cfg.token])
        try:
            result["dispatch"] = self.dispatch()
        except Exception as exc:
            result["dispatch_error"] = redact_secrets(f"{type(exc).__name__}: {exc}", [self.cfg.token])
        return result

    # -- direct test/preflight ------------------------------------------
    def send_test(self) -> dict[str, Any]:
        if not self.cfg.configured:
            raise NotifyError("Thông báo chưa được cấu hình (cần token bot và chat điều hành)")
        text = (
            f"[TEST] edz-lite {__version__} — thử thông báo người vận hành\n"
            f"Thời điểm (UTC): {utc_text(self._now())}\n"
            "Kênh này sẽ nhận cảnh báo pause, lỗi mới, retry, đĩa thấp, khởi động và tổng kết."
        )
        return self.send_fn(self.cfg.token, self.cfg.chat_id, text)

    def preflight(self) -> dict[str, Any]:
        """Read-only Bot API check (getMe + getChat), never sends a message."""
        if not self.cfg.configured:
            return {"configured": False, "ok": True}
        result: dict[str, Any] = {"configured": True, "ok": True}
        try:
            me = self.api_fn(self.cfg.token, "getMe", {}, 10.0)
            if isinstance(me, dict):
                result["bot_username"] = me.get("username")
                result["bot_id"] = me.get("id")
            chat = self.api_fn(
                self.cfg.token, "getChat", {"chat_id": str(self.cfg.chat_id)}, 10.0
            )
            if isinstance(chat, dict):
                result["chat_title"] = chat.get("title")
                result["chat_type"] = chat.get("type")
            if isinstance(me, dict) and me.get("id") is not None:
                # Read-only membership check: for two-way commands the bot
                # should be a group admin (privacy mode then delivers every
                # /command, not only /command@bot_username).
                member = self.api_fn(
                    self.cfg.token,
                    "getChatMember",
                    {"chat_id": str(self.cfg.chat_id), "user_id": str(int(me["id"]))},
                    10.0,
                )
                status = str((member or {}).get("status") or "") if isinstance(member, dict) else ""
                result["bot_member_status"] = status or "unknown"
                if status not in ("administrator", "creator"):
                    result["warnings"] = [
                        "Bot chưa là admin của nhóm điều hành: lệnh hai chiều nên gửi dạng "
                        "/lenh@bot_username hoặc cấp quyền admin cho bot."
                    ]
        except NotifyError as exc:
            result["ok"] = False
            result["error"] = redact_secrets(str(exc), [self.cfg.token])
        except Exception as exc:
            result["ok"] = False
            result["error"] = redact_secrets(f"{type(exc).__name__}: {exc}", [self.cfg.token])
        return result
