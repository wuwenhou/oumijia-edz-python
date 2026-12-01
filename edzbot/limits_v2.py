"""Shared v2 storage defaults, read once at process startup."""
import os

GIB = 1024**3

def _group_limit():
    raw = os.getenv("MAX_GROUP_GIB", "150").strip()
    if not raw.isascii() or not raw.isdecimal() or not 1 <= int(raw) <= 1024:
        raise ValueError("MAX_GROUP_GIB must be an integer from 1 to 1024")
    return int(raw)*GIB

MAX_GROUP = _group_limit()
RESERVE = 20*GIB
PROCESS_HEADROOM = 8*GIB
