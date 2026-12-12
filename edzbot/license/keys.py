"""License-Key normalization, keyed hashing and signed session tokens.

No raw License Key, device id or secret is ever stored: only HMAC-SHA256
values under a server-side pepper. Tokens are self-verifiable so normal
catalogue requests do not need a synchronous License Server round trip.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time

TOKEN_PREFIX = "oumj1"
KEY_PATTERN = re.compile(r"^[A-Z0-9]{4}(-[A-Z0-9]{4}){3,7}$")


class KeyError_(ValueError):
    """Stable error for key/device/token validation."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def normalize_license_key(raw) -> str:
    """Uppercase, strip spaces; reject anything outside the documented shape."""
    if not isinstance(raw, str):
        raise KeyError_("INVALID_LICENSE_KEY")
    key = raw.strip().upper().replace(" ", "")
    if not KEY_PATTERN.fullmatch(key):
        raise KeyError_("INVALID_LICENSE_KEY")
    return key


def keyed_hash(pepper: bytes, value: str, domain: str) -> str:
    """Domain-separated HMAC-SHA256 hex digest."""
    return hmac.new(pepper, f"{domain}:{value}".encode("utf-8"), hashlib.sha256).hexdigest()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue_session_token(secret: bytes, kid: str, claims: dict) -> str:
    payload = dict(claims)
    payload["kid"] = kid
    body = _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{TOKEN_PREFIX}.{body}".encode("ascii")
    signature = _b64url(hmac.new(secret, signing_input, hashlib.sha256).digest())
    return f"{TOKEN_PREFIX}.{body}.{signature}"


def verify_session_token(secrets_by_kid: dict, token: str, *, audience: str, now=None) -> dict:
    """Return claims or raise KeyError_(UNAUTHORIZED_*)."""
    now = time.time() if now is None else now
    if not isinstance(token, str):
        raise KeyError_("UNAUTHORIZED")
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        raise KeyError_("UNAUTHORIZED")
    try:
        claims = json.loads(_unb64url(parts[1]))
    except (ValueError, json.JSONDecodeError):
        raise KeyError_("UNAUTHORIZED") from None
    kid = claims.get("kid")
    secret = secrets_by_kid.get(kid)
    if secret is None:
        raise KeyError_("UNAUTHORIZED_UNKNOWN_KID")
    expected = _b64url(hmac.new(secret, f"{TOKEN_PREFIX}.{parts[1]}".encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(expected, parts[2]):
        raise KeyError_("UNAUTHORIZED")
    if claims.get("aud") != audience:
        raise KeyError_("UNAUTHORIZED_AUDIENCE")
    if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] <= now:
        raise KeyError_("UNAUTHORIZED_EXPIRED")
    return claims


def new_id(prefix: str) -> str:
    return prefix + "_" + secrets.token_hex(12)
