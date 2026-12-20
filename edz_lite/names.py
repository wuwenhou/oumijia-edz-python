"""Canonical filename helpers and safe archive paths.

Duplicate control uses the same identity as the legacy production guard
(spec V.2): basename, Unicode NFC, case-folded.  For the current Uploads data
this produces exactly the same duplicate groups as raw filenames, and it also
protects against case/Unicode spelling variants in future uploads.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import PurePosixPath


def basename(name: str) -> str:
    """Return the base filename, accepting both / and \\ separators."""
    text = str(name).replace("\\", "/")
    return PurePosixPath(text).name


def normalize_name(name: str) -> str:
    """Canonical identity for duplicate checks: basename + NFC + casefold."""
    return unicodedata.normalize("NFC", basename(name)).casefold()


def safe_member(path: str) -> bool:
    """Validate an archive member path (no traversal, control chars, links)."""
    if not path or any(ord(c) < 32 or ord(c) == 127 for c in path) or len(path) > 600:
        return False
    text = path.replace("\\", "/")
    if text.startswith("/") or text.startswith("~/") or re.match(r"^[A-Za-z]:", text):
        return False
    parts = text.split("/")
    return all(p not in ("", ".", "..") and len(p) <= 255 for p in parts)


def safe_basename(name: str) -> str:
    """Return a safe base filename or raise ValueError.

    The whole input is validated as a member path first, so traversal inputs
    such as ``../Part.edz`` are rejected instead of silently reduced to
    ``Part.edz``.  Plain relative paths (``folder/Part.edz``) are accepted
    and reduced to their base name.
    """
    text = str(name)
    if not text or not safe_member(text.replace("\\", "/")):
        raise ValueError("Unsafe file name: " + repr(name))
    base = basename(text)
    if not base or base in (".", ".."):
        raise ValueError("Unsafe file name: " + repr(name))
    return base
