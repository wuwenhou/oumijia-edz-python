from __future__ import annotations

from pathlib import Path

import pytest

from edz_lite import tools
from edz_lite.tools import (
    ArchiveLimits,
    ArchiveMember,
    CorruptArchiveError,
    RealToolbox,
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


def test_parse_listing_slt_skips_p7zip_directory_entries_without_folder_field():
    listing = parse_listing_slt(
        "Path = Festo\nSize = 0\nAttributes = D drwxrwxr-x\n\n"
        "Path = Festo/A.edz\nSize = 12\nAttributes = A -rw-r--r--\n"
    )
    assert [m.path for m in listing.members] == ["Festo/A.edz"]
    assert listing.total_size == 12


def test_parse_listing_slt_detects_solid_archive():
    assert parse_listing_slt(SAMPLE_LISTING).solid is False
    solid = SAMPLE_LISTING.replace(
        "Headers Size = 100\n",
        "Headers Size = 100\nMethod = LZMA2:26\nSolid = +\nBlocks = 1\n",
    )
    listing = parse_listing_slt(solid)
    assert listing.solid is True
    assert [m.path for m in listing.nested_edz] == ["inner/One.edz", "sub/Thứ hai.EDZ"]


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


def test_extract_members_builds_batch_command_and_creates_out_dir(tmp_path, monkeypatch):
    toolbox = RealToolbox(sevenzip="fake-7z")
    seen: dict[str, object] = {}

    class Proc:
        returncode = 0
        stdout = b""
        stderr = b""

    def fake_run(args, timeout):
        seen["args"] = args
        seen["timeout"] = timeout
        return Proc()

    monkeypatch.setattr(toolbox, "_run", fake_run)
    out_dir = tmp_path / "batch-out"
    members = ["Festo/One.edz", "Festo/Two.edz"]
    toolbox.extract_members(Path("Solid.7z"), members, out_dir)
    assert out_dir.is_dir()
    assert seen["args"] == [
        "fake-7z", "x", "-y", "-spd", "-sccUTF-8", f"-o{out_dir}",
        "Solid.7z", "--", *members,
    ]
    assert seen["timeout"] == toolbox.timeouts.extract_batch


def test_extract_members_rejects_unsafe_member_before_running(monkeypatch):
    toolbox = RealToolbox(sevenzip="fake-7z")
    called = False

    def fake_run(args, timeout):
        nonlocal called
        called = True
        raise AssertionError("must not run 7z for an unsafe member")

    monkeypatch.setattr(toolbox, "_run", fake_run)
    with pytest.raises(UnsafeArchiveError):
        toolbox.extract_members(Path("Solid.7z"), ["../evil.edz"], Path("out"))
    assert called is False


def test_extract_members_failure_raises_corrupt_archive(tmp_path, monkeypatch):
    toolbox = RealToolbox(sevenzip="fake-7z")

    class Proc:
        returncode = 2
        stdout = b""
        stderr = b"ERROR: Data Error"

    monkeypatch.setattr(toolbox, "_run", lambda args, timeout: Proc())
    with pytest.raises(CorruptArchiveError, match="rc=2"):
        toolbox.extract_members(Path("Solid.7z"), ["Festo/One.edz"], tmp_path / "out")


def test_extract_members_empty_batch_is_noop(tmp_path, monkeypatch):
    toolbox = RealToolbox(sevenzip="fake-7z")

    def fail_run(args, timeout):
        raise AssertionError("empty batch must not invoke 7z")

    monkeypatch.setattr(toolbox, "_run", fail_run)
    out_dir = tmp_path / "out"
    toolbox.extract_members(Path("Solid.7z"), [], out_dir)
    assert out_dir.exists() is False
