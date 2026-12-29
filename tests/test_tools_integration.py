"""Integration tests against the real 7z and edzsplit binaries.

Skipped automatically when the binaries are not available (set
``EDZ_LITE_7Z`` / ``EDZ_LITE_EDZSPLIT`` or put them on ``PATH``).
"""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from edz_lite import constants as C
from edz_lite import planner
from edz_lite.processor import Pipeline, PipelineConfig
from edz_lite.tools import RealToolbox
from edz_lite.transport import FakeTransport
from edz_lite_helpers import (
    FIXED_NOW_TS,
    insert_downloads,
    make_download,
    open_db,
)


def _sevenzip_path() -> str | None:
    value = os.environ.get("EDZ_LITE_7Z")
    if value and Path(value).is_file():
        return value
    return shutil.which("7z")


def _edzsplit_path() -> str | None:
    value = os.environ.get("EDZ_LITE_EDZSPLIT")
    if value and Path(value).is_file():
        return value
    return shutil.which("edzsplit")


SEVENZIP = _sevenzip_path()
EDZSPLIT = _edzsplit_path()
pytestmark = pytest.mark.skipif(
    not SEVENZIP or not EDZSPLIT,
    reason="real 7z / edzsplit binaries not available (set EDZ_LITE_7Z and EDZ_LITE_EDZSPLIT)",
)


def make_toolbox() -> RealToolbox:
    return RealToolbox(SEVENZIP, EDZSPLIT)


# Synthetic two-part EDZ produced by ``edzsplit selftest`` and saved as
# base64 so the fixture survives the selftest's own temp-directory cleanup.
FIXTURE_B64 = Path(__file__).parent / "fixtures" / "synthetic-two-parts.b64"


@pytest.fixture(scope="module")
def selftest_fixture(tmp_path_factory) -> dict[str, Path]:
    """Materialize the synthetic two-part EDZ and split it into verified parts."""
    root = tmp_path_factory.mktemp("edz-fixture")
    archive = root / "synthetic-two-parts.edz"
    encoded = "".join(
        line.strip()
        for line in FIXTURE_B64.read_text(encoding="ascii").splitlines()
        if line.strip()
    )
    archive.write_bytes(base64.b64decode(encoded))
    assert archive.stat().st_size == 1863, archive
    out_dir = root / "parts-out"
    proc = subprocess.run(
        [
            EDZSPLIT, "split", str(archive), "--out", str(out_dir),
            "--closure", "full", "--strict-part",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    parts = sorted(p for p in out_dir.glob("*.edz") if p.is_file())
    assert len(parts) == 2, f"expected two split parts in {out_dir}, got {parts}"
    return {
        "archive": archive,
        "out_dir": out_dir,
        "parts": parts,
        "single_part": parts[0],
    }


def test_tool_versions_reports_ok():
    toolbox = make_toolbox()
    info = toolbox.tool_versions()
    assert info["sevenzip_version_ok"] is True, info
    assert info["edzsplit_help_ok"] is True, info


def test_real_7z_solid_listing_and_batch_extract(selftest_fixture, tmp_path):
    toolbox = make_toolbox()
    source = selftest_fixture["single_part"]
    data = source.read_bytes()
    bundle_dir = tmp_path / "bundle-src"
    (bundle_dir / "Festo").mkdir(parents=True)
    names = [f"Festo/FES.{10000 + i}.edz" for i in range(4)]
    for name in names:
        (bundle_dir / name).write_bytes(data)
    archive = tmp_path / "Solid.7z"
    proc = subprocess.run(
        [SEVENZIP, "a", "-t7z", "-ms=on", "-mx=1", str(archive), "Festo"],
        cwd=bundle_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    listing = toolbox.list_archive(archive)
    assert listing.solid is True
    assert [m.path.replace("\\", "/") for m in listing.nested_edz] == names
    assert all(m.size == len(data) for m in listing.members)

    out_dir = tmp_path / "batch-out"
    selected = [names[1], names[3]]
    toolbox.extract_members(archive, selected, out_dir)
    extracted = sorted(
        p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*") if p.is_file()
    )
    assert extracted == selected
    for name in selected:
        assert (out_dir / name).read_bytes() == data


def test_pipeline_real_tools_solid_7z_uses_one_batch_extract(selftest_fixture, tmp_path):
    toolbox = make_toolbox()
    source = selftest_fixture["single_part"]
    data = source.read_bytes()
    bundle_dir = tmp_path / "bundle-src"
    (bundle_dir / "Festo").mkdir(parents=True)
    names = [f"Festo/FES.{20000 + i}.edz" for i in range(3)]
    for name in names:
        (bundle_dir / name).write_bytes(data)
    archive = tmp_path / "Solid.7z"
    proc = subprocess.run(
        [SEVENZIP, "a", "-t7z", "-ms=on", "-mx=1", str(archive), "Festo"],
        cwd=bundle_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    batch_calls: list[tuple[str, ...]] = []
    single_calls: list[str] = []
    original_batch = toolbox.extract_members
    original_single = toolbox.extract_member

    def recording_batch(archive_path, member_paths, out_dir):
        batch_calls.append(tuple(member_paths))
        return original_batch(archive_path, member_paths, out_dir)

    def recording_single(archive_path, member_path, destination):
        single_calls.append(member_path)
        return original_single(archive_path, member_path, destination)

    toolbox.extract_members = recording_batch
    toolbox.extract_member = recording_single

    conn = open_db(tmp_path)
    insert_downloads(conn, [
        make_download(
            1, C.KIND_7Z_SINGLE, "Solid.7z", size_bytes=archive.stat().st_size,
            message_id=505, chat_id=-1001188194766,
        )
    ])
    planner.build_units(conn)
    transport = FakeTransport(
        files={(-1001188194766, 505): archive}, sandbox=tmp_path / "dest",
        now_fn=lambda: "2026-12-19 10:00:00",
    )
    cfg = PipelineConfig(data_dir=tmp_path / "data", send_delay=0.0, sleep_fn=lambda _s: None)
    report = Pipeline(conn, transport, toolbox, config=cfg).run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["posted"] == 3
    assert batch_calls == [tuple(names)]
    assert single_calls == []
    ups = conn.execute("SELECT file_name, size_bytes FROM uploads ORDER BY stt").fetchall()
    assert [u["file_name"] for u in ups] == [Path(n).name for n in names]
    assert all(u["size_bytes"] == len(data) for u in ups)
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    events = [r["event"] for r in conn.execute("SELECT event FROM events ORDER BY id")]
    assert "solid.batch" in events
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_DONE
    conn.close()


def test_real_split_verify_roundtrip(selftest_fixture, tmp_path):
    toolbox = make_toolbox()
    archive = selftest_fixture["archive"]
    inspection = toolbox.inspect_edz(archive)
    assert inspection.part_packages >= 2
    out_dir = tmp_path / "split-out"
    log_path = tmp_path / "logs" / "split.jsonl"
    log_path.parent.mkdir(parents=True)
    rc, detail = toolbox.split_edz(archive, out_dir, log_path)
    assert rc == 0, detail
    assert log_path.is_file() and log_path.stat().st_size > 0
    outputs = sorted(out_dir.glob("*.edz"))
    assert len(outputs) == inspection.part_packages
    for output in outputs:
        ok, tdetail = toolbox.test_archive(output)
        assert ok, f"{output.name}: {tdetail}"
        vok, vdetail = toolbox.verify_edz(output)
        assert vok, f"{output.name}: {vdetail}"
        out_inspect = toolbox.inspect_edz(output)
        assert out_inspect.part_packages == 1, output.name


def test_real_7z_list_and_extract_nested_edz(selftest_fixture, tmp_path):
    toolbox = make_toolbox()
    source = selftest_fixture["single_part"]
    bundle_dir = tmp_path / "bundle-src"
    (bundle_dir / "sub").mkdir(parents=True)
    shutil.copyfile(source, bundle_dir / "sub" / "One.edz")
    (bundle_dir / "readme.txt").write_text("hello", encoding="utf-8")
    archive = tmp_path / "Pack.7z"
    proc = subprocess.run(
        [SEVENZIP, "a", "-t7z", str(archive), "sub/One.edz", "readme.txt"],
        cwd=bundle_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    listing = toolbox.list_archive(archive)
    assert [m.path.replace("\\", "/") for m in listing.nested_edz] == ["sub/One.edz"]
    ok, detail = toolbox.test_archive(archive)
    assert ok, detail
    extracted = tmp_path / "extracted" / "One.edz"
    toolbox.extract_member(archive, listing.nested_edz[0].path, extracted)
    assert extracted.read_bytes() == source.read_bytes()


def test_pipeline_real_tools_single_part_edz(selftest_fixture, tmp_path):
    toolbox = make_toolbox()
    source = selftest_fixture["single_part"]
    data = source.read_bytes()
    conn = open_db(tmp_path)
    rows = [
        make_download(
            1, C.KIND_EDZ, "SYN.001.edz", size_bytes=len(data), message_id=101,
            chat_id=-1001188194766,
        )
    ]
    insert_downloads(conn, rows)
    planner.build_units(conn)
    transport = FakeTransport(
        files={(-1001188194766, 101): source}, sandbox=tmp_path / "dest",
        now_fn=lambda: "2026-12-19 10:00:00",
    )
    cfg = PipelineConfig(data_dir=tmp_path / "data", send_delay=0.0, sleep_fn=lambda _s: None)
    report = Pipeline(conn, transport, toolbox, config=cfg).run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["posted"] == 1
    ups = conn.execute("SELECT * FROM uploads").fetchall()
    assert len(ups) == 1
    assert ups[0]["file_name"] == "SYN.001.edz"
    assert ups[0]["size_bytes"] == len(data)
    assert transport.sent[0]["sha256"] == __import__("hashlib").sha256(data).hexdigest()
    conn.close()


def test_pipeline_real_tools_splits_multipart_edz(selftest_fixture, tmp_path):
    toolbox = make_toolbox()
    archive = selftest_fixture["archive"]
    data = archive.read_bytes()
    conn = open_db(tmp_path)
    rows = [
        make_download(
            1, C.KIND_EDZ, archive.name, size_bytes=len(data), message_id=202,
            chat_id=-1001188194766,
        )
    ]
    insert_downloads(conn, rows)
    planner.build_units(conn)
    transport = FakeTransport(
        files={(-1001188194766, 202): archive}, sandbox=tmp_path / "dest",
        now_fn=lambda: "2026-12-19 10:00:00",
    )
    cfg = PipelineConfig(data_dir=tmp_path / "data", send_delay=0.0, sleep_fn=lambda _s: None)
    report = Pipeline(conn, transport, toolbox, config=cfg).run()
    assert report.stop_reason == "queue_empty"
    assert len(transport.send_calls) >= 2
    ups = conn.execute("SELECT * FROM uploads ORDER BY stt").fetchall()
    assert len(ups) == len(transport.send_calls)
    assert all(u["legacy_status"] == C.UPLOAD_STATUS_ACK for u in ups)
    sent_names = [c["file_name"] for c in transport.send_calls]
    assert len(set(sent_names)) == len(sent_names)
    assert all(name.lower().endswith(".edz") for name in sent_names)
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    parts = conn.execute("SELECT status FROM output_parts").fetchall()
    assert [p["status"] for p in parts] == [C.PART_POSTED] * len(parts)
    conn.close()


def test_pipeline_real_tools_nested_edz_in_7z(selftest_fixture, tmp_path):
    toolbox = make_toolbox()
    source = selftest_fixture["single_part"]
    bundle_dir = tmp_path / "bundle-src"
    bundle_dir.mkdir()
    shutil.copyfile(source, bundle_dir / "Inner.edz")
    archive = tmp_path / "Pack.7z"
    proc = subprocess.run(
        [SEVENZIP, "a", "-t7z", str(archive), "Inner.edz"],
        cwd=bundle_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = archive.read_bytes()
    conn = open_db(tmp_path)
    insert_downloads(conn, [
        make_download(
            1, C.KIND_7Z_SINGLE, "Pack.7z", size_bytes=len(data), message_id=303,
            chat_id=-1001188194766,
        )
    ])
    planner.build_units(conn)
    transport = FakeTransport(
        files={(-1001188194766, 303): archive}, sandbox=tmp_path / "dest",
        now_fn=lambda: "2026-12-19 10:00:00",
    )
    cfg = PipelineConfig(data_dir=tmp_path / "data", send_delay=0.0, sleep_fn=lambda _s: None)
    report = Pipeline(conn, transport, toolbox, config=cfg).run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["posted"] == 1
    ups = conn.execute("SELECT * FROM uploads").fetchall()
    assert len(ups) == 1
    assert ups[0]["file_name"] == "Inner.edz"
    assert ups[0]["size_bytes"] == source.stat().st_size
    assert "Pack.7z" in ups[0]["note"]
    conn.close()


def test_pipeline_real_tools_multipart_7z(selftest_fixture, tmp_path):
    toolbox = make_toolbox()
    source = selftest_fixture["single_part"]
    bundle_dir = tmp_path / "bundle-src"
    bundle_dir.mkdir()
    shutil.copyfile(source, bundle_dir / "Inner.edz")
    archive = tmp_path / "Multi.7z"
    proc = subprocess.run(
        [SEVENZIP, "a", "-t7z", "-mx=0", "-v1k", str(archive), "Inner.edz"],
        cwd=bundle_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    volumes = sorted(tmp_path.glob("Multi.7z.[0-9][0-9][0-9]"))
    assert len(volumes) >= 2, f"expected multipart volumes, got {volumes}"
    conn = open_db(tmp_path)
    rows = []
    for idx, vol in enumerate(volumes, start=1):
        rows.append(
            make_download(
                idx, C.KIND_7Z_MULTI, vol.name, set_name="Multi.7z", part=f"{idx:03d}",
                size_bytes=vol.stat().st_size, message_id=400 + idx,
                chat_id=-1001188194766,
            )
        )
    insert_downloads(conn, rows)
    planner.build_units(conn)
    transport = FakeTransport(
        files={(-1001188194766, 400 + i): v for i, v in enumerate(volumes, start=1)},
        sandbox=tmp_path / "dest", now_fn=lambda: "2026-12-19 10:00:00",
    )
    cfg = PipelineConfig(data_dir=tmp_path / "data", send_delay=0.0, sleep_fn=lambda _s: None)
    report = Pipeline(conn, transport, toolbox, config=cfg).run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["unit_key"] == "set:multi.7z"
    assert report.processed[0]["posted"] == 1
    ups = conn.execute("SELECT * FROM uploads").fetchall()
    assert len(ups) == 1 and ups[0]["file_name"] == "Inner.edz"
    assert "Multi.7z" in ups[0]["note"]
    conn.close()
