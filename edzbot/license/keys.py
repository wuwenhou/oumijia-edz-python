"""License-Key normalization, keyed hashing and signed session tokens.

No raw License Key, device id or secret is ever stored: only HMAC-SHA256
values under a server-side pepper. Tokens are self-verifiable so normal
catalogue requests do not need a synchronous License Server round trip.

Session token contract (aligned with Cloudflare src/auth/session.ts):
- canonical unpadded Base64URL segments only;
- HMAC-SHA256 over the ASCII bytes "oumj1.<payload-segment>";
- required claims sub, dev, aud, iat, exp, jti, plan, kid;
- iat/exp are safe integers, exp > iat, exp - iat <= 3600 s;
- iat may not be more than 300 s in the future, exp must be in the future.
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
_B64URL_SEGMENT = re.compile(r"[A-Za-z0-9_-]+")
SESSION_MAX_TTL_SECONDS = 3600
SESSION_FUTURE_IAT_SKEW_SECONDS = 300
SAFE_INTEGER_MAX = 9007199254740991
REQUIRED_CLAIMS = ("sub", "dev", "aud", "iat", "exp", "jti", "plan", "kid")
STRING_CLAIMS = ("sub", "dev", "aud", "jti", "plan", "kid")
MAX_CLAIM_STRING = 512
MAX_TOKEN_LENGTH = 4096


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


def _decode_canonical_segment(segment) -> bytes:
    """Decode only the canonical unpadded Base64URL spelling of the bytes."""
    if not isinstance(segment, str) or not _B64URL_SEGMENT.fullmatch(segment):
        raise KeyError_("UNAUTHORIZED")
    try:
        raw = _unb64url(segment)
    except ValueError:
        raise KeyError_("UNAUTHORIZED") from None
    if _b64url(raw) != segment:
        raise KeyError_("UNAUTHORIZED")
    return raw


def _is_safe_int(value) -> bool:
    # bool is a subclass of int and must be rejected.
    return type(value) is int and 0 <= value <= SAFE_INTEGER_MAX


def issue_session_token(secret: bytes, kid: str, claims: dict) -> str:
    payload = dict(claims)
    payload["kid"] = kid
    body = _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{TOKEN_PREFIX}.{body}".encode("ascii")
    signature = _b64url(hmac.new(secret, signing_input, hashlib.sha256).digest())
    return f"{TOKEN_PREFIX}.{body}.{signature}"


def verify_session_token(secrets_by_kid: dict, token: str, *, audience: str, now=None) -> dict:
    """Return claims or raise KeyError_ with a stable UNAUTHORIZED_* code."""
    now = time.time() if now is None else now
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        raise KeyError_("UNAUTHORIZED")
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        raise KeyError_("UNAUTHORIZED")
    payload = _decode_canonical_segment(parts[1])
    if not isinstance(parts[2], str) or not _B64URL_SEGMENT.fullmatch(parts[2]):
        raise KeyError_("UNAUTHORIZED")
    try:
        claims = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        raise KeyError_("UNAUTHORIZED") from None
    if not isinstance(claims, dict):
        raise KeyError_("UNAUTHORIZED")
    kid = claims.get("kid")
    if not isinstance(kid, str) or kid not in secrets_by_kid:
        raise KeyError_("UNAUTHORIZED_UNKNOWN_KID")
    signing_input = f"{TOKEN_PREFIX}.{parts[1]}".encode("ascii")
    expected = _b64url(hmac.new(secrets_by_kid[kid], signing_input, hashlib.sha256).digest())
    if not hmac.compare_digest(expected, parts[2]):
        raise KeyError_("UNAUTHORIZED")
    for name in REQUIRED_CLAIMS:
        if name not in claims:
            raise KeyError_("UNAUTHORIZED_CLAIMS")
    for name in STRING_CLAIMS:
        value = claims[name]
        if not isinstance(value, str) or not 1 <= len(value) <= MAX_CLAIM_STRING:
            raise KeyError_("UNAUTHORIZED_CLAIMS")
    if claims["aud"] != audience:
        raise KeyError_("UNAUTHORIZED_AUDIENCE")
    iat, exp = claims["iat"], claims["exp"]
    if not _is_safe_int(iat) or not _is_safe_int(exp):
        raise KeyError_("UNAUTHORIZED_CLAIMS")
    if exp <= iat:
        raise KeyError_("UNAUTHORIZED_CLAIMS")
    if exp - iat > SESSION_MAX_TTL_SECONDS:
        raise KeyError_("UNAUTHORIZED_TTL")
    if iat > now + SESSION_FUTURE_IAT_SKEW_SECONDS:
        raise KeyError_("UNAUTHORIZED_IAT_FUTURE")
    if exp <= now:
        raise KeyError_("UNAUTHORIZED_EXPIRED")
    return claims


def new_id(prefix: str) -> str:
    return prefix + "_" + secrets.token_hex(12)
