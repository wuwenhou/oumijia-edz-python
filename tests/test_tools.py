from __future__ import annotations

import pytest

from edz_lite import tools
from edz_lite.tools import (
    ArchiveLimits,
    ArchiveMember,
    CorruptArchiveError,
    UnsafeArchiveError,
    parse_listing_slt,
    tail,
)

SAMPLE_LISTING = """7-Zip [64] 26.02 : Copyright (c) 1999-2026 Igor Pavlov

Listing archive: Pack.7z

--
Path = Pack.7z
Type = 7z
Physical Size = 200
Headers Size = 100

----------
Path = inner/One.edz
Size = 17
Packed Size = 10
Folder = -
Attributes = A

Path = folder
Size = 0
Folder = +

Path = sub/Thứ hai.EDZ
Size = 50
Attributes = A
"""


def test_parse_listing_slt_extracts_files_and_nested_edz():
    listing = parse_listing_slt(SAMPLE_LISTING)
    assert [m.path for m in listing.members] == ["inner/One.edz", "sub/Thứ hai.EDZ"]
    assert [m.size for m in listing.members] == [17, 50]
    assert listing.total_size == 67
    assert [m.path for m in listing.nested_edz] == ["inner/One.edz", "sub/Thứ hai.EDZ"]


def test_parse_listing_slt_handles_crlf():
    listing = parse_listing_slt(SAMPLE_LISTING.replace("\n", "\r\n"))
    assert len(listing.members) == 2


def test_parse_listing_rejects_traversal_paths():
    bad = "Path = ../evil.edz\nSize = 5\nFolder = -\n"
    with pytest.raises(UnsafeArchiveError):
        parse_listing_slt(bad)


def test_parse_listing_rejects_symlinks_and_hardlinks():
    symlink = (
        "Path = link.edz\nSize = 0\nFolder = -\n"
        "Symbolic Link = /etc/passwd\nAttributes = A\n"
    )
    with pytest.raises(UnsafeArchiveError):
        parse_listing_slt(symlink)
    attr_link = "Path = link.edz\nSize = 1\nFolder = -\nAttributes = lrwxrwxrwx\n"
    with pytest.raises(UnsafeArchiveError):
        parse_listing_slt(attr_link)
    hardlink = "Path = hard.edz\nSize = 1\nFolder = -\nHard Link = target.edz\n"
    with pytest.raises(UnsafeArchiveError):
        parse_listing_slt(hardlink)


def test_parse_listing_rejects_invalid_sizes():
    with pytest.raises(CorruptArchiveError):
        parse_listing_slt("Path = a.edz\nSize = abc\nFolder = -\n")
    with pytest.raises(CorruptArchiveError):
        parse_listing_slt("Path = a.edz\nSize = -1\nFolder = -\n")


def test_parse_listing_limits():
    with pytest.raises(UnsafeArchiveError):
        parse_listing_slt(SAMPLE_LISTING, ArchiveLimits(max_files=1))
    with pytest.raises(UnsafeArchiveError):
        parse_listing_slt(SAMPLE_LISTING, ArchiveLimits(max_unpack_bytes=10))


def test_parse_listing_unsafe_member_path():
    with pytest.raises(UnsafeArchiveError):
        parse_listing_slt("Path = /abs/a.edz\nSize = 1\nFolder = -\n")


def test_tail_truncates_at_end():
    assert tail("abc", 10) == "abc"
    out = tail("x" * 50, 10)
    assert len(out) == 10 and out == "x" * 10
