"""Pinned filename_key_v1 candidate for cross-runtime M3 conformance.

The Unicode lowercase map is loaded from the shared versioned contract file.
Do not replace it with str.lower(), casefold(), or SQL lower().
"""
from __future__ import annotations

import bisect
import hashlib
import json
import unicodedata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "contracts" / "filename_key_v1_unicode_15_1.json"
CONTRACT: dict[str, Any] = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
PREFIX = "@edz-file:"

if CONTRACT.get("unicode_version") != "15.1.0":
    raise RuntimeError("UNSUPPORTED_FILENAME_KEY_UNICODE_VERSION")

# NFC is provided by Python unicodedata, whose tables are tied to the
# interpreter build. Refuse to claim Unicode 15.1 conformance on another UCD.
if unicodedata.unidata_version != CONTRACT["unicode_version"]:
    raise RuntimeError("UNSUPPORTED_FILENAME_KEY_NORMALIZATION_VERSION")

_RANGE_TEXT = CONTRACT["lowercase_ranges"]
if hashlib.sha256(_RANGE_TEXT.encode("ascii")).hexdigest() != CONTRACT["lowercase_ranges_sha256"]:
    raise RuntimeError("FILENAME_KEY_MAPPING_CHECKSUM_MISMATCH")

_RANGES: list[tuple[int, int, int]] = []
for item in _RANGE_TEXT.split(","):
    span, delta_text = item.split(":", 1)
    start_text, end_text = span.split("-", 1)
    sign = -1 if delta_text.startswith("-") else 1
    offset = sign * int(delta_text[1:], 16)
    _RANGES.append((int(start_text, 16), int(end_text, 16), offset))
_STARTS = [item[0] for item in _RANGES]


def _lower_scalar_table(value: str) -> str:
    result: list[str] = []
    for char in value:
        code_point = ord(char)
        if 0xD800 <= code_point <= 0xDFFF:
            raise ValueError("Filename contains an invalid Unicode scalar.")
        index = bisect.bisect_right(_STARTS, code_point) - 1
        if index >= 0:
            start, end, offset = _RANGES[index]
            if code_point <= end:
                code_point += offset
        result.append(chr(code_point))
    return "".join(result)


def _basename(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Filename input must not be empty.")
    basename = value[max(value.rfind("/"), value.rfind("\\")) + 1 :]
    if not basename:
        raise ValueError("Filename input must end with a basename.")
    return basename


def stored_key_v1(value: str) -> str:
    """Return the prefixless application-computed key for BINARY storage."""
    nfc = unicodedata.normalize("NFC", _basename(value))
    return _lower_scalar_table(nfc)


def wire_key_v1(value: str) -> str:
    """Return the proposed customer wire key including the sentinel."""
    return PREFIX + stored_key_v1(value)


def wire_to_stored_key_v1(value: str) -> str:
    if not isinstance(value, str) or not value.startswith(PREFIX):
        raise ValueError("Wire filename_key_v1 must start with @edz-file:.")
    stored = value[len(PREFIX) :]
    if not stored or stored != _lower_scalar_table(unicodedata.normalize("NFC", stored)):
        raise ValueError("Wire filename_key_v1 is not canonical.")
    if "/" in stored or "\\" in stored:
        raise ValueError("Wire filename_key_v1 must contain a basename, not a path.")
    return stored


def search_prefix_to_stored_key_v1(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Filename prefix must be a string.")
    without_prefix = value[len(PREFIX) :] if value.startswith(PREFIX) else value
    if not without_prefix or "/" in without_prefix or "\\" in without_prefix:
        raise ValueError("Filename prefix must contain a basename prefix, not a path.")
    return _lower_scalar_table(unicodedata.normalize("NFC", without_prefix))
