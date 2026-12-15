"""Strict catalog-client version policy (pure library).

Canonical grammar: MAJOR.MINOR.PATCH.BUILD
- exactly four components
- ASCII digits only
- each component 0..2147483647
- no leading zeros except the value 0
- comparison is the numeric tuple, never the string

This module is NOT wired into the Telegram runtime. It is the Backend
reference implementation for the version policy and the shared cross-platform
fixtures (tests/fixtures/catalog_client_version_fixtures.v1.json).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

COMPONENT_COUNT = 4
COMPONENT_MIN = 0
COMPONENT_MAX = 2147483647

_ASCII_DIGITS = frozenset("0123456789")
_CANONICAL_COMPONENT = re.compile(r"0|[1-9][0-9]*")

# Stable machine codes (mirrored in the API DTO).
NULL_INPUT = "NULL_INPUT"
NON_STRING = "NON_STRING"
EMPTY = "EMPTY"
COMPONENT_COUNT_ERROR = "COMPONENT_COUNT"
EMPTY_COMPONENT = "EMPTY_COMPONENT"
NON_NUMERIC = "NON_NUMERIC"
NON_ASCII_DIGIT = "NON_ASCII_DIGIT"
INVALID_CHARACTER = "INVALID_CHARACTER"
LEADING_ZERO = "LEADING_ZERO"
COMPONENT_OVERFLOW = "COMPONENT_OVERFLOW"

_ORDERED_CODES = (NULL_INPUT, NON_STRING, EMPTY, COMPONENT_COUNT_ERROR, EMPTY_COMPONENT,
                  NON_NUMERIC, NON_ASCII_DIGIT, INVALID_CHARACTER, LEADING_ZERO, COMPONENT_OVERFLOW)


class ClientVersionError(ValueError):
    """Raised for any non-canonical version; ``code`` is a stable machine code."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def parse_client_version(value) -> tuple[int, int, int, int]:
    """Return ``(major, minor, patch, build)`` or raise :class:`ClientVersionError`.

    Fails closed: an invalid value is never coerced to a number.
    """
    if value is None:
        raise ClientVersionError(NULL_INPUT)
    if not isinstance(value, str):
        raise ClientVersionError(NON_STRING)
    if value == "":
        raise ClientVersionError(EMPTY)
    for ch in value:
        if ch in _ASCII_DIGITS or ch == ".":
            continue
        if ch.isdigit():
            raise ClientVersionError(NON_ASCII_DIGIT)
        raise ClientVersionError(NON_NUMERIC if ch.isalpha() else INVALID_CHARACTER)
    parts = value.split(".")
    if len(parts) != COMPONENT_COUNT:
        raise ClientVersionError(COMPONENT_COUNT_ERROR)
    if any(part == "" for part in parts):
        raise ClientVersionError(EMPTY_COMPONENT)
    for part in parts:
        if not _CANONICAL_COMPONENT.fullmatch(part):
            raise ClientVersionError(LEADING_ZERO if part.startswith("0") else NON_NUMERIC)
    components = []
    for part in parts:
        # Reject oversized components before any integer conversion: Int32 max
        # has 10 digits, and Python may refuse very long digit strings.
        if len(part) > 10 or (len(part) == 10 and part > "2147483647"):
            raise ClientVersionError(COMPONENT_OVERFLOW)
        try:
            components.append(int(part))
        except ValueError:  # defensive: normalize any conversion failure
            raise ClientVersionError(COMPONENT_OVERFLOW) from None
    return tuple(components)


def compare_versions(left: str, right: str) -> int:
    """Return -1, 0 or 1 comparing the numeric tuples of two canonical versions."""
    a, b = parse_client_version(left), parse_client_version(right)
    return (a > b) - (a < b)


def is_at_least(client: str, minimum: str) -> bool:
    """True when ``client`` is numerically >= ``minimum`` (both must parse)."""
    return compare_versions(client, minimum) >= 0


def load_support_matrix(path) -> dict:
    """Load and validate the compatibility manifest; invalid structure fails closed."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("compatibility matrix must be an object")
    if raw.get("default_action") != "DENY":
        raise ValueError("compatibility matrix must default to DENY")
    if raw.get("status") not in ("DRAFT", "APPROVED"):
        raise ValueError("compatibility matrix has an unknown status")
    entries = raw.get("active_supported_clients")
    if not isinstance(entries, list):
        raise ValueError("active_supported_clients must be a list")
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("matrix entry must be an object")
        for key in ("min_version", "max_version", "catalog_schema_version", "status"):
            if key not in entry:
                raise ValueError("matrix entry missing " + key)
        low = parse_client_version(entry["min_version"])
        high = parse_client_version(entry["max_version"])
        if low >= high:
            raise ValueError("matrix entry range must be increasing")
        if type(entry["catalog_schema_version"]) is not int or entry["catalog_schema_version"] <= 0:
            raise ValueError("matrix entry schema must be a positive integer")
        if entry["status"] not in ("ACTIVE", "DRAFT", "RETIRED"):
            raise ValueError("matrix entry has an unknown status")
    if not isinstance(raw.get("owner_approval", {}), dict):
        raise ValueError("owner_approval must be an object")
    return raw


def client_support(client_version, minimum_version, catalog_schema_version: int, matrix: dict) -> str:
    """Return OK, CLIENT_VERSION_TOO_OLD or CLIENT_VERSION_UNSUPPORTED.

    Fails closed: only an APPROVED matrix may authorize, and only through an
    ACTIVE entry for the artifact schema whose [min, max) range contains the
    client. Numeric ordering alone never authorizes a major or schema jump.
    """
    client = parse_client_version(client_version)
    minimum = parse_client_version(minimum_version)
    if client < minimum:
        return "CLIENT_VERSION_TOO_OLD"
    if matrix.get("status") != "APPROVED" or matrix.get("default_action") != "DENY":
        return "CLIENT_VERSION_UNSUPPORTED"
    for entry in matrix.get("active_supported_clients", []):
        if entry.get("status") != "ACTIVE":
            continue
        if int(entry["catalog_schema_version"]) != int(catalog_schema_version):
            continue
        low = parse_client_version(entry["min_version"])
        high = parse_client_version(entry["max_version"])
        if low <= client < high:
            return "OK"
    return "CLIENT_VERSION_UNSUPPORTED"
