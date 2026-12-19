from __future__ import annotations

import unicodedata

import pytest

from edz_lite.names import basename, normalize_name, safe_basename, safe_member


def test_basename_handles_posix_and_windows_separators():
    assert basename("dir/sub/File.edz") == "File.edz"
    assert basename("dir\\sub\\File.edz") == "File.edz"
    assert basename("File.edz") == "File.edz"


def test_normalize_name_is_basename_nfc_casefold():
    decomposed = unicodedata.normalize("NFD", "Café.EDZ")
    assert normalize_name("some/dir/Café.edz") == "café.edz"
    assert normalize_name(decomposed) == normalize_name("Café.edz")
    assert normalize_name("A\\B\\TEST.EDZ") == "test.edz"


@pytest.mark.parametrize(
    "path",
    [
        "../evil.edz",
        "/abs/path.edz",
        "a/../../b.edz",
        "C:\\Windows\\evil.edz",
        "c:/evil.edz",
        "~/evil.edz",
        "bad\x00name.edz",
        "bad\nname.edz",
        "",
        "a//b.edz",
        "./file.edz",
    ],
)
def test_safe_member_rejects_unsafe_paths(path):
    assert safe_member(path) is False


@pytest.mark.parametrize(
    "path",
    [
        "file.edz",
        "folder/file.edz",
        "folder/sub/Ünïcödé.edz",
        "folder.with.dots/a-b_c.edz",
    ],
)
def test_safe_member_accepts_relative_paths(path):
    assert safe_member(path) is True


def test_safe_basename_returns_base_or_raises():
    assert safe_basename("folder/Part.edz") == "Part.edz"
    assert safe_basename("Part.edz") == "Part.edz"
    with pytest.raises(ValueError):
        safe_basename("../Part.edz")
    with pytest.raises(ValueError):
        safe_basename("")
    with pytest.raises(ValueError):
        safe_basename("..")
