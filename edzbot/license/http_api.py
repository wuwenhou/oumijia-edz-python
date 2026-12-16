"""Minimal stdlib HTTP API for the License Server prototype.

Server-to-server only (Cloudflare Worker -> License Server). Every request is
signed with HMAC-SHA256:

    X-OUMIJIA-Timestamp: unix seconds
    X-OUMIJIA-Nonce:     8..64 chars, single use
    X-OUMIJIA-Signature: hex HMAC-SHA256(secret,
        METHOD + "\\n" + path + "\\n" + timestamp + "\\n" + nonce + "\\n" + sha256_hex(body))

Timestamps outside +/- 300 s and replayed nonces are rejected. No raw License
Key, device id or secret is ever logged or echoed.

Routes
    POST /internal/v1/licenses/activate
    POST /internal/v1/reservations
    POST /internal/v1/reservations/{reservation_id}/commit
    POST /internal/v1/reservations/{reservation_id}/release
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .service import LicenseError

MAX_BODY = 64 * 1024
CLOCK_SKEW_SECONDS = 300
NONCE_RETENTION_SECONDS = 600

STATUS = {
    "INVALID_LICENSE_KEY": 401, "UNKNOWN_LICENSE": 401,
    "UNAUTHORIZED": 401, "UNAUTHORIZED_UNKNOWN_KID": 401, "UNAUTHORIZED_AUDIENCE": 401,
    "UNAUTHORIZED_EXPIRED": 401, "UNAUTHORIZED_REVOKED": 401,
    "UNAUTHORIZED_STALE": 401, "UNAUTHORIZED_REPLAY": 401,
    "LICENSE_REVOKED": 403, "LICENSE_EXPIRED": 403, "DEVICE_MISMATCH": 403,
    "INVALID_DEVICE_ID": 400, "INVALID_CLIENT_VERSION": 400, "INVALID_VERSION_ID": 400,
    "INVALID_SHA256": 400, "INVALID_SIZE": 400, "INVALID_IDEMPOTENCY_KEY": 400,
    "INVALID_REASON": 400, "UNKNOWN_PLAN": 409,
    "UNKNOWN_RESERVATION": 404,
    "IDEMPOTENCY_CONFLICT": 409, "COMMIT_CONFLICT": 409,
    # Owner decision (Issue #5 comment 7770508507): EXPIRED is 410 at the
    # internal HTTP boundary as well, not a generic 409.
    "RESERVATION_NOT_ACTIVE": 409, "RESERVATION_EXPIRED": 410,
    "HASH_MISMATCH": 422,
    "LIMIT_REACHED": 429,
    # Legacy codes are kept only so an older caller still gets a safe status.
    "CANNOT_RELEASE_COMMITTED": 409, "QUOTA_EXHAUSTED": 429,
}


def canonical_signature_input(method, path, timestamp, nonce, body: bytes) -> bytes:
    return "\n".join((method.upper(), path, str(timestamp), nonce, hashlib.sha256(body).hexdigest())).encode()


class RequestSigner:
    """Mock Worker-side signer used by tests (never stores the secret in output)."""

    def __init__(self, secret: bytes, clock=time.time):
        self.secret = secret
        self.clock = clock

    def headers(self, method, path, body: bytes):
        timestamp = int(self.clock())
        nonce = hashlib.sha256(f"{timestamp}:{time.monotonic_ns()}".encode()).hexdigest()[:24]
        signature = hmac.new(self.secret, canonical_signature_input(method, path, timestamp, nonce, body),
                             hashlib.sha256).hexdigest()
        return {"X-OUMIJIA-Timestamp": str(timestamp), "X-OUMIJIA-Nonce": nonce,
                "X-OUMIJIA-Signature": signature, "Content-Type": "application/json"}


class _Handler(BaseHTTPRequestHandler):
    server_version = "oumijia-license-prototype"
    service = None
    secret = None
    clock = time.time

    def log_message(self, fmt, *args):  # never log headers/bodies
        pass

    def _send(self, status, payload):
        body = json.dumps(payload, sort_keys=True).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, exc):
        """Stable error envelope; structured details (e.g. retry_after) are
        exposed as top-level `details`, never inside headers or logs."""
        payload = {"error": {"code": exc.code, "detail": exc.detail}}
        if isinstance(exc.detail, dict):
            payload["details"] = exc.detail
        # Every token/signature failure is an auth failure, including the
        # claim-level codes (UNAUTHORIZED_TTL, UNAUTHORIZED_CLAIMS, ...).
        status = 401 if exc.code.startswith("UNAUTHORIZED") else STATUS.get(exc.code, 400)
        self._send(status, payload)

    def _verify(self, body):
        timestamp = self.headers.get("X-OUMIJIA-Timestamp", "")
        nonce = self.headers.get("X-OUMIJIA-Nonce", "")
        signature = self.headers.get("X-OUMIJIA-Signature", "")
        if not re.fullmatch(r"(?:0|[1-9][0-9]{0,11})", timestamp) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", nonce or "") or not re.fullmatch(r"[0-9a-f]{64}", signature or ""):
            raise LicenseError("UNAUTHORIZED")
        if abs(self.clock() - int(timestamp)) > CLOCK_SKEW_SECONDS:
            raise LicenseError("UNAUTHORIZED_STALE")
        expected = hmac.new(self.secret, canonical_signature_input(self.command, self.path, timestamp, nonce, body),
                            hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise LicenseError("UNAUTHORIZED")
        now = int(self.clock())
        with self.service.tx():
            self.service.db.execute("DELETE FROM request_nonces WHERE seen_at<?", (str(now - NONCE_RETENTION_SECONDS),))
            try:
                self.service.db.execute("INSERT INTO request_nonces VALUES(?,?)", (nonce, str(now)))
            except Exception:
                raise LicenseError("UNAUTHORIZED_REPLAY") from None

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_BODY:
                raise LicenseError("INVALID_REQUEST_SIZE")
            body = self.rfile.read(length)
            self._verify(body)
            try:
                payload = json.loads(body)
            except ValueError:
                raise LicenseError("INVALID_JSON") from None
            if not isinstance(payload, dict):
                raise LicenseError("INVALID_JSON")
            status, response = self._dispatch(payload)
            self._send(status, response)
        except LicenseError as exc:
            self._error(exc)
        except Exception:  # never leak internals
            self._send(500, {"error": {"code": "INTERNAL"}})

    def do_GET(self):
        """Deferred-URL poll: GET /internal/v1/reservations/{download_id}.

        The session token travels in X-OUMIJIA-Session-Token (never in the URL);
        the request itself is HMAC-signed over the empty body and raw path.
        """
        try:
            self._verify(b"")
            match = re.fullmatch(r"/internal/v1/reservations/([A-Za-z0-9_]+)", self.path)
            if not match:
                raise LicenseError("NOT_FOUND")
            claims = self.service.verify_session(self.headers.get("X-OUMIJIA-Session-Token", ""))
            row = self.service.get_reservation(match.group(1), claims["dev"])
            self._send(200, _reservation_dto(row))
        except LicenseError as exc:
            self._error(exc)
        except Exception:
            self._send(500, {"error": {"code": "INTERNAL"}})

    def _dispatch(self, payload):
        path = self.path
        service = self.service
        if path == "/internal/v1/licenses/activate":
            result = service.activate(payload.get("license_key"), payload.get("device_id"), payload.get("client_version"))
            return 200, result
        if path == "/internal/v1/reservations":
            claims = service.verify_session(payload.get("session_token"))
            row = service.reserve(claims, payload.get("version_id"), payload.get("idempotency_key"),
                                  payload.get("expected_sha256"), payload.get("expected_size_bytes"))
            return 200, _reservation_dto(row)
        match = re.fullmatch(r"/internal/v1/reservations/([A-Za-z0-9_]+)/(commit|release)", path)
        if match:
            claims = service.verify_session(payload.get("session_token"))
            if match.group(2) == "commit":
                row = service.commit(match.group(1), claims["dev"], payload.get("sha256"), payload.get("size_bytes"))
                return 200, _reservation_dto(row)
            row = service.release(match.group(1), claims["dev"], payload.get("reason"))
            return 200, _reservation_dto(row)
        raise LicenseError("NOT_FOUND")


def _reservation_dto(row):
    """Public reservation DTO.

    `download_id` is the client-facing alias of `reservation_id`; the License
    Server never issues an R2 URL, so `url` is always null here. The Worker
    fills the URL when ready and Windows polls GET by the same download_id.
    """
    row = dict(row)
    dto = {k: row[k] for k in ("reservation_id", "state", "expires_at", "expected_sha256",
                               "expected_size_bytes", "created_at", "committed_at", "released_at")}
    dto["download_id"] = row["reservation_id"]
    dto["url"] = None
    return dto


def start_server(service, secret: bytes, *, host="127.0.0.1", port=0, clock=time.time):
    handler = type("BoundHandler", (_Handler,), {"service": service, "secret": secret, "clock": staticmethod(clock)})
    httpd = ThreadingHTTPServer((host, port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, httpd.server_address[1]
