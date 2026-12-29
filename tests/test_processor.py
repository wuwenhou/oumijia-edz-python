from __future__ import annotations

import threading
from pathlib import Path

import pytest

from edz_lite import constants as C
from edz_lite import db as dbm
from edz_lite import planner
from edz_lite.processor import Pipeline, PipelineConfig, UnitWorkDirs
from edz_lite.tools import (
    ArchiveListing,
    ArchiveMember,
    CorruptArchiveError,
    EdzInspection,
)
from edz_lite.transport import (
    AmbiguousSendError,
    FakeTransport,
    PermanentTransportError,
    TransientTransportError,
)
from edz_lite_helpers import (
    FIXED_NOW_TS,
    StubToolbox,
    insert_downloads,
    insert_uploads,
    make_download,
    make_upload,
    open_db,
    write_source_files,
)

DEST = C.DEST_CHAT_ID
CHAT = -1001188194766


class Clock:
    def __init__(self) -> None:
        self.now = FIXED_NOW_TS

    def __call__(self) -> float:
        return self.now

    def utc(self) -> str:
        return dbm.utc_now_str(self.now)

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


def setup(tmp_path, downloads, uploads=None, *, toolbox=None, clock=None, **cfg_kwargs):
    conn = open_db(tmp_path)
    insert_downloads(conn, downloads)
    if uploads is not None:
        insert_uploads(conn, uploads)
    files = write_source_files(tmp_path, downloads)
    clock = clock or Clock()
    transport = FakeTransport(
        files=files, sandbox=tmp_path / "destination", now_fn=clock.utc
    )
    toolbox = toolbox or StubToolbox()
    config_kwargs = {"backoff_base": 10.0, "backoff_max": 100.0}
    config_kwargs.update(cfg_kwargs)
    config = PipelineConfig(
        data_dir=tmp_path / "data",
        now_fn=clock,
        sleep_fn=lambda _s: None,
        send_delay=0.0,
        **config_kwargs,
    )
    planner.build_units(conn)
    pipeline = Pipeline(conn, transport, toolbox, config=config)
    return pipeline, conn, transport, toolbox, clock


def workdir(tmp_path, unit_key):
    return UnitWorkDirs(tmp_path / "data", unit_key).root


def test_single_edz_happy_path(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=1234, message_id=1753)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert len(report.processed) == 1
    result = report.processed[0]
    assert result["outcome"] == "done"
    assert result["unit_key"] == "row:1"
    assert result["posted"] == 1
    assert result["errors_resolved"] == 0

    uploads = conn.execute("SELECT * FROM uploads").fetchall()
    assert len(uploads) == 1
    up = uploads[0]
    assert up["stt"] == 1
    assert up["file_name"] == "PartA.edz"
    assert up["kind"] == C.KIND_EDZ
    assert up["size_bytes"] == 1234
    assert up["size_gb"] == pytest.approx(1234 / 1e9)
    assert up["sent_utc"] == "2026-12-19 10:00:00"
    assert up["sent_vn"] == "2026-12-19 17:00:00"
    assert up["message_id"] == 900001
    assert up["chat_id"] == DEST
    assert up["legacy_status"] == "ACK – đã đăng"
    assert "PartA.edz" in up["note"] and "STT 1" in up["note"] and "Message ID 1753" in up["note"]

    assert transport.download_calls == [(CHAT, 1753)]
    assert len(transport.send_calls) == 1
    call = transport.send_calls[0]
    assert call["chat_id"] == DEST
    assert call["file_name"] == "PartA.edz"
    assert call["caption"] == "PartA.edz"
    assert Path(call["path"]).name == "PartA.edz"
    assert ("list", "PartA.edz") in toolbox.calls
    assert ("test", "PartA.edz") in toolbox.calls
    assert ("inspect", "PartA.edz") in toolbox.calls
    assert ("verify", "PartA.edz") in toolbox.calls

    unit = conn.execute("SELECT * FROM units WHERE unit_key='row:1'").fetchone()
    assert unit["status"] == C.UNIT_DONE
    assert unit["content_done"] == 1
    assert unit["attempts"] == 1
    assert unit["finished_at"] is not None
    assert workdir(tmp_path, "row:1").exists() is False
    part = conn.execute("SELECT * FROM output_parts").fetchone()
    assert part["status"] == C.PART_POSTED
    assert part["upload_stt"] == 1
    assert part["sha256"] == transport.sent[0]["sha256"]
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert dbm.is_name_uploaded(conn, "parta.edz") is True
    events = [r["event"] for r in conn.execute("SELECT event FROM events ORDER BY id")]
    for expected in ("unit.start", "origin.ready", "unit.content_done", "part.sending", "part.posted", "unit.done"):
        assert expected in events
    conn.close()


def test_single_edz_duplicate_skips_send_and_upload(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=100, message_id=100)]
    uploads = [make_upload(1, "pArTa.EDZ", message_id=77)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, uploads)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["duplicates"] == 1
    assert report.processed[0]["posted"] == 0
    assert transport.send_calls == []
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1
    assert conn.execute("SELECT status FROM output_parts").fetchone()[0] == C.PART_DUPLICATE
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_DONE
    dup = conn.execute("SELECT * FROM duplicate_parts").fetchall()
    assert len(dup) == 1
    assert dup[0]["unit_key"] == "row:1"
    assert dup[0]["part_name"] == "PartA.edz"
    assert dup[0]["part_name_norm"] == "parta.edz"
    assert dup[0]["source_file"] == "PartA.edz"
    assert dup[0]["size_bytes"] == 100
    assert dup[0]["matched_upload_stt"] == 1
    assert dup[0]["matched_message_id"] == 77
    assert dup[0]["detected_at"] == clock.utc()
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_duplicate_part_reprocessed_is_recorded_once(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=100, message_id=100)]
    uploads = [make_upload(1, "pArTa.EDZ", message_id=77)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, uploads)
    assert pipeline.run().stop_reason == "queue_empty"
    # Simulate a unit re-open: the part is classified again and the local
    # output is already gone, but the duplicate check runs first.
    with dbm.transaction(conn):
        conn.execute(
            "UPDATE output_parts SET status=? WHERE unit_key='row:1'", (C.PART_READY,)
        )
        conn.execute(
            "UPDATE units SET status=?, content_done=1 WHERE unit_key='row:1'",
            (C.UNIT_PENDING,),
        )
    clock.advance(60)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["duplicates"] == 1
    assert transport.send_calls == []
    dup = conn.execute("SELECT * FROM duplicate_parts").fetchall()
    assert len(dup) == 1
    assert dup[0]["detected_at"] == "2026-12-19 10:00:00"
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1
    conn.close()


def test_7z_single_with_nested_edz_posts_each_in_order(tmp_path):
    data1 = b"nested-edz-one"
    data2 = b"nested-edz-two"
    toolbox = StubToolbox()
    n1 = ArchiveMember("sub/One.edz", len(data1))
    n2 = ArchiveMember("other/Two.edz", len(data2))
    toolbox.listings["Pack.7z"] = ArchiveListing(
        members=[n1, ArchiveMember("readme.txt", 5), n2],
        nested_edz=[n1, n2],
        total_size=len(data1) + len(data2) + 5,
    )
    toolbox.extracts[("Pack.7z", "sub/One.edz")] = data1
    toolbox.extracts[("Pack.7z", "other/Two.edz")] = data2
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Pack.7z", size_bytes=50, message_id=10)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.processed[0]["posted"] == 2
    ups = conn.execute("SELECT * FROM uploads ORDER BY stt").fetchall()
    assert [(u["stt"], u["file_name"]) for u in ups] == [(1, "One.edz"), (2, "Two.edz")]
    assert ups[0]["size_bytes"] == len(data1)
    assert ups[1]["size_bytes"] == len(data2)
    assert all("Pack.7z" in u["note"] and "STT 1" in u["note"] and "Message ID 10" in u["note"] for u in ups)
    assert [c["file_name"] for c in transport.send_calls] == ["One.edz", "Two.edz"]
    assert ("extract", "Pack.7z", "sub/One.edz") in toolbox.calls
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_nested_edz_extracts_and_posts_one_origin_at_a_time(tmp_path):
    data1 = b"nested-edz-one"
    data2 = b"nested-edz-two"
    toolbox = StubToolbox()
    n1 = ArchiveMember("sub/One.edz", len(data1))
    n2 = ArchiveMember("other/Two.edz", len(data2))
    toolbox.listings["Pack.7z"] = ArchiveListing(
        members=[n1, n2], nested_edz=[n1, n2], total_size=len(data1) + len(data2),
    )
    toolbox.extracts[("Pack.7z", "sub/One.edz")] = data1
    toolbox.extracts[("Pack.7z", "other/Two.edz")] = data2
    events: list[tuple[str, str]] = []
    original_extract = toolbox.extract_member

    def recording_extract(archive, member_path, destination):
        events.append(("extract", Path(member_path).name))
        return original_extract(archive, member_path, destination)

    rows = [make_download(1, C.KIND_7Z_SINGLE, "Pack.7z", size_bytes=50, message_id=10)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    toolbox.extract_member = recording_extract
    original_send = transport.send_document

    def recording_send(chat_id, path, file_name, caption=""):
        events.append(("send", file_name))
        return original_send(chat_id, path, file_name, caption)

    transport.send_document = recording_send
    report = pipeline.run()
    assert report.processed[0]["posted"] == 2
    # With one sender lane the first EDZ is uploaded (and deleted) before the
    # next nested EDZ is even extracted from the top-level 7z.
    assert events == [
        ("extract", "One.edz"), ("send", "One.edz"),
        ("extract", "Two.edz"), ("send", "Two.edz"),
    ]
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_nested_edz_transient_send_resumes_without_reextracting(tmp_path):
    data1 = b"nested-edz-one"
    data2 = b"nested-edz-two"
    toolbox = StubToolbox()
    n1 = ArchiveMember("One.edz", len(data1))
    n2 = ArchiveMember("Two.edz", len(data2))
    toolbox.listings["Pack.7z"] = ArchiveListing(
        members=[n1, n2], nested_edz=[n1, n2], total_size=len(data1) + len(data2),
    )
    toolbox.extracts[("Pack.7z", "One.edz")] = data1
    toolbox.extracts[("Pack.7z", "Two.edz")] = data2
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Pack.7z", size_bytes=50, message_id=10)]
    pipeline, conn, transport, toolbox, clock = setup(
        tmp_path, rows, toolbox=toolbox, backoff_base=1, backoff_max=5,
    )
    transport.send_actions = ["ok", TransientTransportError("FloodWait", retry_after=5)]
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    assert conn.execute("SELECT status FROM output_parts WHERE part_name='One.edz'").fetchone()[0] == C.PART_POSTED
    assert conn.execute("SELECT status FROM output_parts WHERE part_name='Two.edz'").fetchone()[0] == C.PART_READY
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0

    clock.advance(5)
    report2 = pipeline.run()
    assert report2.stop_reason == "queue_empty"
    assert [c["file_name"] for c in transport.send_calls] == ["One.edz", "Two.edz", "Two.edz"]
    assert [c for c in toolbox.calls if c == ("extract", "Pack.7z", "One.edz")] == [
        ("extract", "Pack.7z", "One.edz")
    ]
    assert [c for c in toolbox.calls if c == ("extract", "Pack.7z", "Two.edz")] == [
        ("extract", "Pack.7z", "Two.edz")
    ]
    unit = conn.execute("SELECT * FROM units WHERE unit_key='row:1'").fetchone()
    assert unit["status"] == C.UNIT_DONE
    assert unit["content_done"] == 1
    assert unit["attempts"] == 2
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


# ----------------------------------------------------------------------
# Solid 7z batch extraction (D22)
# ----------------------------------------------------------------------
def solid_archive(toolbox, archive_name, payloads, *, solid=True):
    members = [ArchiveMember(path, len(data)) for path, data in payloads.items()]
    toolbox.listings[archive_name] = ArchiveListing(
        members=members,
        nested_edz=members,
        total_size=sum(len(data) for data in payloads.values()),
        solid=solid,
    )
    for path, data in payloads.items():
        toolbox.extracts[(archive_name, path)] = data
    return members


def test_solid_7z_batches_extraction_and_posts_in_order(tmp_path):
    payloads = {f"Festo/FES.{10000 + i}.edz": f"solid-edz-{i}".encode() for i in range(4)}
    toolbox = StubToolbox()
    solid_archive(toolbox, "Solid.7z", payloads)
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Solid.7z", size_bytes=100, message_id=11)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["posted"] == 4
    assert [c for c in toolbox.calls if c[0] == "extract_batch"] == [
        ("extract_batch", "Solid.7z", tuple(payloads))
    ]
    assert [c for c in toolbox.calls if c[0] == "extract"] == []
    expected = [Path(p).name for p in payloads]
    assert [c["file_name"] for c in transport.send_calls] == expected
    ups = conn.execute("SELECT file_name FROM uploads ORDER BY stt").fetchall()
    assert [u["file_name"] for u in ups] == expected
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    events = [r["event"] for r in conn.execute("SELECT event FROM events ORDER BY id")]
    assert events.count("solid.batch") == 1
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_solid_7z_batch_size_limit_splits_into_multiple_passes(tmp_path):
    payloads = {f"Festo/FES.{20000 + i}.edz": bytes([65 + i]) * 10 for i in range(5)}
    toolbox = StubToolbox()
    solid_archive(toolbox, "Solid.7z", payloads)
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Solid.7z", size_bytes=100, message_id=12)]
    pipeline, conn, transport, toolbox, clock = setup(
        tmp_path, rows, toolbox=toolbox,
        solid_batch_max_bytes=20, solid_batch_min_free_bytes=0,
    )
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["posted"] == 5
    paths = list(payloads)
    batch_calls = [c[2] for c in toolbox.calls if c[0] == "extract_batch"]
    assert batch_calls == [tuple(paths[:2]), tuple(paths[2:4]), (paths[4],)]
    ups = [u["file_name"] for u in conn.execute("SELECT file_name FROM uploads ORDER BY stt")]
    assert ups == [Path(p).name for p in paths]
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"solid_batch_max_bytes": 0},
        {"solid_batch_min_free_bytes": 10**18},
    ],
)
def test_solid_7z_streams_per_member_when_batching_disabled_or_no_disk_budget(tmp_path, kwargs):
    payloads = {f"Festo/FES.{30000 + i}.edz": f"stream-edz-{i}".encode() for i in range(2)}
    toolbox = StubToolbox()
    solid_archive(toolbox, "Solid.7z", payloads)
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Solid.7z", size_bytes=100, message_id=13)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox, **kwargs)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["posted"] == 2
    assert [c for c in toolbox.calls if c[0] == "extract_batch"] == []
    assert [c[2] for c in toolbox.calls if c[0] == "extract"] == list(payloads)
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_solid_7z_batch_missing_or_wrong_size_member_records_error_and_continues(tmp_path):
    good_a = b"good-a"
    wrong_c = b"wrong-c-bytes"
    good_d = b"good-d"
    payloads = {
        "Festo/A.edz": good_a,
        "Festo/B.edz": b"missing-b",
        "Festo/C.edz": wrong_c,
        "Festo/D.edz": good_d,
    }
    toolbox = StubToolbox()
    solid_archive(toolbox, "Solid.7z", payloads)

    def partial_extract(out_dir, member_paths):
        (out_dir / "Festo").mkdir(parents=True, exist_ok=True)
        (out_dir / "Festo/A.edz").write_bytes(good_a)
        # B.edz is missing from the extraction output.
        (out_dir / "Festo/C.edz").write_bytes(b"short")
        (out_dir / "Festo/D.edz").write_bytes(good_d)

    toolbox.batch_extracts["Solid.7z"] = partial_extract
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Solid.7z", size_bytes=100, message_id=14)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["posted"] == 2
    assert [c["file_name"] for c in transport.send_calls] == ["A.edz", "D.edz"]
    errs = conn.execute("SELECT * FROM errors ORDER BY stt").fetchall()
    assert [e["file_part"] for e in errs] == ["B.edz", "C.edz"]
    assert {e["error_group"] for e in errs} == {C.ERR_GROUP_CORRUPT}
    assert all("Kích thước EDZ giải nén không khớp" in e["reason"] for e in errs)
    assert all(e["status"] == C.ERR_STATUS_PART_AND_SOURCE_DELETED for e in errs)
    origins = {
        o["origin_name"]: o["status"] for o in conn.execute("SELECT * FROM origin_items")
    }
    assert origins == {
        "A.edz": C.ORIGIN_DONE, "B.edz": C.ORIGIN_FAILED,
        "C.edz": C.ORIGIN_FAILED, "D.edz": C.ORIGIN_DONE,
    }
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_solid_7z_batch_failure_falls_back_to_per_member_extraction(tmp_path):
    payloads = {f"Festo/FES.{40000 + i}.edz": f"fallback-{i}".encode() for i in range(3)}
    toolbox = StubToolbox()
    solid_archive(toolbox, "Solid.7z", payloads)
    toolbox.batch_extracts["Solid.7z"] = CorruptArchiveError("batch rc=2")
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Solid.7z", size_bytes=100, message_id=15)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["posted"] == 3
    assert [c[0] for c in toolbox.calls if c[0] in ("extract_batch", "extract")] == [
        "extract_batch", "extract", "extract", "extract",
    ]
    assert [c["file_name"] for c in transport.send_calls] == [Path(p).name for p in payloads]
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    events = [r["event"] for r in conn.execute("SELECT event FROM events ORDER BY id")]
    assert "solid.batch_fallback" in events
    assert "solid.batch" not in events
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_solid_7z_batch_infra_error_is_transient_and_resumes(tmp_path):
    from edz_lite.tools import ToolError

    payloads = {f"Festo/FES.{50000 + i}.edz": f"retry-{i}".encode() for i in range(2)}
    toolbox = StubToolbox()
    solid_archive(toolbox, "Solid.7z", payloads)
    toolbox.batch_extracts["Solid.7z"] = ToolError("Tool not found: 7z")
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Solid.7z", size_bytes=100, message_id=16)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_RETRY_WAIT
    assert transport.send_calls == []
    assert (workdir(tmp_path, "row:1") / "solid").exists() is True

    toolbox.batch_extracts.pop("Solid.7z")
    clock.advance(10)
    report2 = pipeline.run()
    assert report2.stop_reason == "queue_empty"
    assert report2.processed[0]["posted"] == 2
    assert [c["file_name"] for c in transport.send_calls] == [Path(p).name for p in payloads]
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_solid_7z_batch_transient_send_reuses_extracted_files_on_resume(tmp_path):
    payloads = {
        "Festo/A.edz": b"solid-a",
        "Festo/B.edz": b"solid-b",
        "Festo/C.edz": b"solid-c",
        "Festo/D.edz": b"solid-d",
    }
    toolbox = StubToolbox()
    solid_archive(toolbox, "Solid.7z", payloads)
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Solid.7z", size_bytes=100, message_id=17)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    transport.send_actions = ["ok", TransientTransportError("net")]
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    solid_dir = workdir(tmp_path, "row:1") / "solid"
    assert (solid_dir / "Festo/C.edz").is_file()
    assert (solid_dir / "Festo/D.edz").is_file()
    assert not (solid_dir / "Festo/A.edz").exists()
    assert [c[2] for c in toolbox.calls if c[0] == "extract_batch"] == [tuple(payloads)]
    assert [c for c in toolbox.calls if c == ("test", "Solid.7z")] == [("test", "Solid.7z")]
    ups = [u["file_name"] for u in conn.execute("SELECT file_name FROM uploads ORDER BY stt")]
    assert ups == ["A.edz"]

    clock.advance(10)
    report2 = pipeline.run()
    assert report2.stop_reason == "queue_empty"
    assert [c[2] for c in toolbox.calls if c[0] == "extract_batch"] == [tuple(payloads)]
    assert [c for c in toolbox.calls if c == ("test", "Solid.7z")] == [("test", "Solid.7z")]
    ups = [u["file_name"] for u in conn.execute("SELECT file_name FROM uploads ORDER BY stt")]
    assert ups == ["A.edz", "B.edz", "C.edz", "D.edz"]
    assert [c["file_name"] for c in transport.send_calls] == [
        "A.edz", "B.edz", "B.edz", "C.edz", "D.edz"
    ]
    events = [r["event"] for r in conn.execute("SELECT event FROM events ORDER BY id")]
    assert events.count("solid.batch") == 1
    assert events.count("solid.batch_reused") == 1
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_DONE
    conn.close()


def test_solid_7z_batch_resume_extracts_only_missing_members(tmp_path):
    payloads = {
        "Festo/A.edz": b"solid-a",
        "Festo/B.edz": b"solid-b",
        "Festo/C.edz": b"solid-c",
        "Festo/D.edz": b"solid-d",
    }
    toolbox = StubToolbox()
    solid_archive(toolbox, "Solid.7z", payloads)
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Solid.7z", size_bytes=100, message_id=18)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    transport.send_actions = ["ok", TransientTransportError("net")]
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    solid_dir = workdir(tmp_path, "row:1") / "solid"
    (solid_dir / "Festo/C.edz").unlink()

    clock.advance(10)
    report2 = pipeline.run()
    assert report2.stop_reason == "queue_empty"
    assert [c[2] for c in toolbox.calls if c[0] == "extract_batch"] == [
        tuple(payloads), ("Festo/C.edz",),
    ]
    ups = [u["file_name"] for u in conn.execute("SELECT file_name FROM uploads ORDER BY stt")]
    assert ups == ["A.edz", "B.edz", "C.edz", "D.edz"]
    events = [
        (r["event"], r["detail"]) for r in conn.execute(
            "SELECT event, detail FROM events WHERE event LIKE 'solid.%' ORDER BY id"
        )
    ]
    assert events[0][0] == "solid.batch"
    assert events[1][0] == "solid.batch"
    assert '"reused": 1' in events[1][1]
    assert '"extracted": 1' in events[1][1]
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    conn.close()


def test_solid_7z_resume_retests_archive_when_source_changes(tmp_path):
    payloads = {"Festo/A.edz": b"solid-a", "Festo/B.edz": b"solid-b"}
    toolbox = StubToolbox()
    solid_archive(toolbox, "Solid.7z", payloads)
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Solid.7z", size_bytes=100, message_id=19)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    transport.send_actions = [TransientTransportError("net")]
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    assert len([c for c in toolbox.calls if c == ("test", "Solid.7z")]) == 1

    source = workdir(tmp_path, "row:1") / "sources/Solid.7z"
    import os

    stat = source.stat()
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    clock.advance(10)
    report2 = pipeline.run()
    assert report2.stop_reason == "queue_empty"
    assert len([c for c in toolbox.calls if c == ("test", "Solid.7z")]) == 2
    assert [c[2] for c in toolbox.calls if c[0] == "extract_batch"] == [
        tuple(payloads), ("Festo/B.edz",),
    ]
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    conn.close()


def test_7z_without_edz_records_error_and_deletes_source(tmp_path):
    toolbox = StubToolbox()
    toolbox.listings["Empty.7z"] = ArchiveListing(
        members=[ArchiveMember("readme.txt", 5)], nested_edz=[], total_size=5
    )
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Empty.7z", size_bytes=20, message_id=42)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    err = conn.execute("SELECT * FROM errors").fetchone()
    assert err["stt"] == 1
    assert err["error_group"] == C.ERR_GROUP_NO_EDZ
    assert err["file_part"] == "Empty.7z"
    assert err["source_file"] == "Empty.7z"
    assert err["message_id"] == 42
    assert err["status"] == C.ERR_STATUS_SOURCE_DELETED
    assert "không chứa" in err["reason"]
    assert err["note"] == "Nguồn: Empty.7z"
    assert err["occurred_utc"] == "2026-12-19 10:00:00"
    link = conn.execute("SELECT * FROM error_links WHERE error_stt=1").fetchone()
    assert link["unit_key"] == "row:1"
    assert link["resolved"] == 1
    assert link["final_status"] == C.ERR_STATUS_SOURCE_DELETED
    assert transport.send_calls == []
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_DONE
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_corrupt_archive_records_error_and_next_unit_continues(tmp_path):
    toolbox = StubToolbox()
    toolbox.listings["Bad.7z"] = CorruptArchiveError("header broken")
    rows = [
        make_download(1, C.KIND_7Z_SINGLE, "Bad.7z", size_bytes=20, message_id=10),
        make_download(2, C.KIND_EDZ, "Good.edz", size_bytes=30, message_id=20),
    ]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert [p["unit_key"] for p in report.processed] == ["row:1", "row:2"]
    err = conn.execute("SELECT * FROM errors").fetchone()
    assert err["error_group"] == C.ERR_GROUP_CORRUPT
    assert err["file_part"] == "Bad.7z"
    assert err["source_file"] == "Bad.7z"
    assert err["status"] == C.ERR_STATUS_SOURCE_DELETED
    assert "header broken" in err["reason"]
    ups = conn.execute("SELECT file_name FROM uploads").fetchall()
    assert [u["file_name"] for u in ups] == ["Good.edz"]
    assert workdir(tmp_path, "row:1").exists() is False
    assert workdir(tmp_path, "row:2").exists() is False
    conn.close()


def test_corrupt_archive_test_failure(tmp_path):
    toolbox = StubToolbox()
    toolbox.tests["Bad.edz"] = (False, "CRC failed")
    rows = [make_download(1, C.KIND_EDZ, "Bad.edz", size_bytes=20, message_id=11)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    pipeline.run()
    err = conn.execute("SELECT * FROM errors").fetchone()
    assert err["error_group"] == C.ERR_GROUP_CORRUPT
    assert "7z test thất bại" in err["reason"]
    assert err["status"] == C.ERR_STATUS_SOURCE_DELETED
    assert transport.send_calls == []
    conn.close()


def test_multipart_set_complete_posts_nested_edz(tmp_path):
    data = b"set-nested-edz"
    toolbox = StubToolbox()
    n = ArchiveMember("inner/Only.edz", len(data))
    toolbox.listings["SomeSet.7z.001"] = ArchiveListing(
        members=[n], nested_edz=[n], total_size=len(data)
    )
    toolbox.extracts[("SomeSet.7z.001", "inner/Only.edz")] = data
    rows = [
        make_download(1, C.KIND_7Z_MULTI, "SomeSet.7z.001", set_name="SomeSet.7z", part="001", size_bytes=10, message_id=101),
        make_download(2, C.KIND_7Z_MULTI, "SomeSet.7z.002", set_name="SomeSet.7z", part="002", size_bytes=11, message_id=102),
        make_download(3, C.KIND_7Z_MULTI, "SomeSet.7z.003", set_name="SomeSet.7z", part="003", size_bytes=12, message_id=103),
    ]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["unit_key"] == "set:someset.7z"
    assert report.processed[0]["posted"] == 1
    assert transport.download_calls == [(CHAT, 101), (CHAT, 102), (CHAT, 103)]
    ups = conn.execute("SELECT * FROM uploads").fetchall()
    assert len(ups) == 1
    assert ups[0]["file_name"] == "Only.edz"
    assert "SomeSet.7z" in ups[0]["note"]
    assert "STT 1" in ups[0]["note"] and "Message ID 101" in ups[0]["note"]
    assert workdir(tmp_path, "set:someset.7z").exists() is False
    conn.close()


def test_multipart_missing_part_records_errors_without_download(tmp_path):
    rows = [
        make_download(1, C.KIND_7Z_MULTI, "SomeSet.7z.001", set_name="SomeSet.7z", part="001", size_bytes=10, message_id=101),
        make_download(2, C.KIND_7Z_MULTI, "SomeSet.7z.003", set_name="SomeSet.7z", part="003", size_bytes=12, message_id=103),
    ]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert transport.download_calls == []
    assert transport.send_calls == []
    err = conn.execute("SELECT * FROM errors").fetchone()
    assert err["stt"] == 1
    assert err["error_group"] == C.ERR_GROUP_MISSING_VOLUME
    assert err["file_part"] == "SomeSet.7z.002"
    assert err["source_file"] == "SomeSet.7z"
    assert err["message_id"] == 101
    assert err["status"] == C.ERR_STATUS_SOURCE_DELETED
    assert "Thiếu phần: 002" in err["reason"]
    assert err["note"] == "Bộ: SomeSet.7z"
    assert conn.execute("SELECT status FROM units WHERE unit_key='set:someset.7z'").fetchone()[0] == C.UNIT_DONE
    assert workdir(tmp_path, "set:someset.7z").exists() is False
    conn.close()


def test_multipart_download_permanent_failure(tmp_path):
    rows = [
        make_download(1, C.KIND_7Z_MULTI, "SomeSet.7z.001", set_name="SomeSet.7z", part="001", size_bytes=10, message_id=101),
        make_download(2, C.KIND_7Z_MULTI, "SomeSet.7z.002", set_name="SomeSet.7z", part="002", size_bytes=11, message_id=102),
    ]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows)
    transport.download_actions[(CHAT, 102)] = [PermanentTransportError("Document gone")]
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    err = conn.execute("SELECT * FROM errors").fetchone()
    assert err["error_group"] == C.ERR_GROUP_MISSING_VOLUME
    assert err["file_part"] == "SomeSet.7z.002"
    assert err["source_file"] == "SomeSet.7z"
    assert err["status"] == C.ERR_STATUS_SOURCE_DELETED
    assert "Document gone" in err["reason"]
    assert transport.send_calls == []
    assert workdir(tmp_path, "set:someset.7z").exists() is False
    conn.close()


def test_single_download_permanent_failure(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "Gone.edz", size_bytes=10, message_id=55)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows)
    transport.files.clear()
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    err = conn.execute("SELECT * FROM errors").fetchone()
    assert err["error_group"] == C.ERR_GROUP_CORRUPT
    assert err["file_part"] == "Gone.edz"
    assert err["source_file"] == "Gone.edz"
    assert err["message_id"] == 55
    assert err["status"] == C.ERR_STATUS_SOURCE_DELETED
    assert "Không tải được file nguồn" in err["reason"]
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_DONE
    conn.close()


def test_split_success_posts_outputs_in_natural_order(tmp_path):
    toolbox = StubToolbox()
    toolbox.inspects["Bundle.edz"] = EdzInspection(part_packages=2, entries=2, packages=2)
    toolbox.splits["Bundle.edz"] = {
        "rc": 0,
        "outputs": {
            "SYN.010.edz": b"ten-padding-data",
            "SYN.002.edz": b"two",
        },
        "detail": "ok",
    }
    rows = [make_download(1, C.KIND_EDZ, "Bundle.edz", size_bytes=500, message_id=55)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.processed[0]["posted"] == 2
    assert ("split", "Bundle.edz") in toolbox.calls
    assert [c["file_name"] for c in transport.send_calls] == ["SYN.002.edz", "SYN.010.edz"]
    ups = conn.execute("SELECT * FROM uploads ORDER BY stt").fetchall()
    assert [(u["stt"], u["file_name"]) for u in ups] == [(1, "SYN.002.edz"), (2, "SYN.010.edz")]
    assert ups[0]["size_bytes"] == 3
    assert ups[1]["size_bytes"] == len(b"ten-padding-data")
    assert all("Bundle.edz" in u["note"] and "STT 1" in u["note"] and "Message ID 55" in u["note"] for u in ups)
    origin = conn.execute("SELECT * FROM origin_items").fetchone()
    assert origin["origin_key"] == "o000"
    assert origin["status"] == C.ORIGIN_EXPANDED
    parts = conn.execute("SELECT * FROM output_parts ORDER BY id").fetchall()
    assert [p["status"] for p in parts] == [C.PART_POSTED, C.PART_POSTED]
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


@pytest.mark.parametrize("rc", [2, 3, 4])
def test_split_nonzero_exit_is_whole_source_failure(tmp_path, rc):
    toolbox = StubToolbox()
    toolbox.inspects["Bundle.edz"] = EdzInspection(part_packages=2)
    toolbox.splits["Bundle.edz"] = {
        "rc": rc,
        "outputs": {"SYN.001.edz": b"partial-output"},
        "detail": "warning quarantine",
    }
    rows = [make_download(1, C.KIND_EDZ, "Bundle.edz", size_bytes=500, message_id=55)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert transport.send_calls == []
    err = conn.execute("SELECT * FROM errors").fetchone()
    assert err["error_group"] == C.ERR_GROUP_SPLIT_VERIFY
    assert err["file_part"] == "Bundle.edz"
    assert err["source_file"] == "Bundle.edz"
    assert err["message_id"] == 55
    assert err["status"] == C.ERR_STATUS_SOURCE_DELETED
    assert f"rc={rc}" in err["reason"]
    assert conn.execute("SELECT COUNT(*) FROM output_parts").fetchone()[0] == 0
    origin = conn.execute("SELECT * FROM origin_items").fetchone()
    assert origin["status"] == C.ORIGIN_FAILED
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_DONE
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_split_output_failure_deletes_part_and_continues_other_parts(tmp_path):
    toolbox = StubToolbox()
    toolbox.inspects["Bundle.edz"] = EdzInspection(part_packages=2)
    toolbox.splits["Bundle.edz"] = {
        "rc": 0,
        "outputs": {"P.001.edz": b"good-data", "P.002.edz": b"bad-data"},
    }
    toolbox.tests["P.002.edz"] = (False, "crc error")
    rows = [make_download(1, C.KIND_EDZ, "Bundle.edz", size_bytes=500, message_id=55)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.processed[0]["posted"] == 1
    ups = conn.execute("SELECT file_name FROM uploads").fetchall()
    assert [u["file_name"] for u in ups] == ["P.001.edz"]
    err = conn.execute("SELECT * FROM errors").fetchone()
    assert err["error_group"] == C.ERR_GROUP_SPLIT_VERIFY
    assert err["file_part"] == "P.002.edz"
    assert err["source_file"] == "Bundle.edz"
    assert err["message_id"] == 55
    assert err["status"] == C.ERR_STATUS_PART_AND_SOURCE_DELETED
    assert "7z test output thất bại" in err["reason"]
    assert "Nguồn: Bundle.edz" in err["note"]
    parts = {
        p["part_name"]: p for p in conn.execute("SELECT * FROM output_parts")
    }
    assert parts["P.001.edz"]["status"] == C.PART_POSTED
    assert parts["P.002.edz"]["status"] == C.PART_ERROR_DELETED
    assert parts["P.002.edz"]["error_stt"] == 1
    link = conn.execute("SELECT * FROM error_links WHERE error_stt=1").fetchone()
    assert link["resolved"] == 1
    assert link["final_status"] == C.ERR_STATUS_PART_AND_SOURCE_DELETED
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_nested_edz_split_output_failure_uses_toplevel_source_name(tmp_path):
    bundle = b"nested-multipart-edz"
    toolbox = StubToolbox()
    nested = ArchiveMember("sub/Bundle.edz", len(bundle))
    toolbox.listings["Pack.7z"] = ArchiveListing(
        members=[nested], nested_edz=[nested], total_size=len(bundle)
    )
    toolbox.extracts[("Pack.7z", "sub/Bundle.edz")] = bundle
    toolbox.inspects["Bundle.edz"] = EdzInspection(part_packages=2)
    toolbox.splits["Bundle.edz"] = {
        "rc": 0,
        "outputs": {"P.001.edz": b"good", "P.002.edz": b"bad"},
    }
    toolbox.inspects["P.002.edz"] = EdzInspection(part_packages=2)  # not single part
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Pack.7z", size_bytes=60, message_id=60)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    pipeline.run()
    ups = conn.execute("SELECT file_name FROM uploads").fetchall()
    assert [u["file_name"] for u in ups] == ["P.001.edz"]
    err = conn.execute("SELECT * FROM errors").fetchone()
    assert err["error_group"] == C.ERR_GROUP_INVALID_OUTPUT
    assert err["file_part"] == "P.002.edz"
    assert err["source_file"] == "Pack.7z"
    assert err["message_id"] == 60
    assert err["status"] == C.ERR_STATUS_PART_AND_SOURCE_DELETED
    assert "sub/Bundle.edz" in err["note"]
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_nested_origin_whole_failure_does_not_stop_other_origin(tmp_path):
    good = b"good-edz-bytes"
    bad = b"bad-edz-bytes"
    toolbox = StubToolbox()
    b_member = ArchiveMember("Bad.edz", len(bad))
    g_member = ArchiveMember("Good.edz", len(good))
    toolbox.listings["Pack.7z"] = ArchiveListing(
        members=[b_member, g_member], nested_edz=[b_member, g_member],
        total_size=len(bad) + len(good),
    )
    toolbox.extracts[("Pack.7z", "Bad.edz")] = bad
    toolbox.extracts[("Pack.7z", "Good.edz")] = good
    toolbox.inspects["Bad.edz"] = EdzInspection(part_packages=2)
    toolbox.splits["Bad.edz"] = {"rc": 4, "outputs": {}, "detail": "split failed"}
    rows = [make_download(1, C.KIND_7Z_SINGLE, "Pack.7z", size_bytes=70, message_id=70)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    ups = conn.execute("SELECT file_name FROM uploads").fetchall()
    assert [u["file_name"] for u in ups] == ["Good.edz"]
    err = conn.execute("SELECT * FROM errors").fetchone()
    assert err["error_group"] == C.ERR_GROUP_SPLIT_VERIFY
    assert err["file_part"] == "Bad.edz"
    assert err["source_file"] == "Pack.7z"
    assert err["message_id"] == 70
    assert err["status"] == C.ERR_STATUS_PART_AND_SOURCE_DELETED
    assert err["note"] == "Nguồn: Pack.7z"
    origins = {o["origin_key"]: o["status"] for o in conn.execute("SELECT * FROM origin_items")}
    assert origins == {"o000": C.ORIGIN_FAILED, "o001": C.ORIGIN_DONE}
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_DONE
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_permanent_telegram_rejection_records_error_and_continues(tmp_path):
    toolbox = StubToolbox()
    toolbox.inspects["Bundle.edz"] = EdzInspection(part_packages=2)
    toolbox.splits["Bundle.edz"] = {
        "rc": 0,
        "outputs": {"P.001.edz": b"one", "P.002.edz": b"two"},
    }
    toolbox.inspects["P.002.edz"] = EdzInspection(part_packages=1)
    rows = [make_download(1, C.KIND_EDZ, "Bundle.edz", size_bytes=500, message_id=55)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    transport.send_actions = ["ok", PermanentTransportError("FilePartsInvalidError")]
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    ups = conn.execute("SELECT file_name FROM uploads").fetchall()
    assert [u["file_name"] for u in ups] == ["P.001.edz"]
    err = conn.execute("SELECT * FROM errors").fetchone()
    assert err["error_group"] == C.ERR_GROUP_TELEGRAM_REJECTED
    assert err["file_part"] == "P.002.edz"
    assert err["source_file"] == "Bundle.edz"
    assert err["status"] == C.ERR_STATUS_PART_AND_SOURCE_DELETED
    assert "Telegram từ chối" in err["reason"]
    parts = {p["part_name"]: p["status"] for p in conn.execute("SELECT * FROM output_parts")}
    assert parts == {"P.001.edz": C.PART_POSTED, "P.002.edz": C.PART_ERROR_DELETED}
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_DONE
    conn.close()


def test_transient_send_failure_backoff_then_success(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=50, message_id=5)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, max_attempts=3, backoff_base=10, backoff_max=25)
    transport.send_actions = [TransientTransportError("FloodWait", retry_after=15)]
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    assert report.processed[0]["outcome"] == "retry_wait"
    assert report.processed[0]["attempts"] == 1
    unit = conn.execute("SELECT * FROM units WHERE unit_key='row:1'").fetchone()
    assert unit["status"] == C.UNIT_RETRY_WAIT
    assert unit["attempts"] == 1
    assert unit["next_attempt_at"] == pytest.approx(FIXED_NOW_TS + 15)
    assert unit["last_error"] == "FloodWait"
    assert conn.execute("SELECT status FROM output_parts").fetchone()[0] == C.PART_READY
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0
    assert len(transport.send_calls) == 1
    assert workdir(tmp_path, "row:1").exists() is True  # not cleaned while in progress

    # Before the retry is due the runner refuses to advance.
    report2 = pipeline.run()
    assert report2.stop_reason == "retry_wait"
    assert report2.processed == []
    assert len(transport.send_calls) == 1

    clock.advance(15)
    report3 = pipeline.run()
    assert report3.stop_reason == "queue_empty"
    assert report3.processed[0]["outcome"] == "done"
    unit = conn.execute("SELECT * FROM units WHERE unit_key='row:1'").fetchone()
    assert unit["status"] == C.UNIT_DONE
    assert unit["attempts"] == 2
    ups = conn.execute("SELECT * FROM uploads").fetchall()
    assert len(ups) == 1
    assert ups[0]["sent_utc"] == "2026-12-19 10:00:15"
    assert ups[0]["sent_vn"] == "2026-12-19 17:00:15"
    assert transport.download_calls == [(CHAT, 5)]  # no re-download after content_done
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_flood_wait_never_exhausts_attempts(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=50, message_id=5)]
    pipeline, conn, transport, toolbox, clock = setup(
        tmp_path, rows, max_attempts=1, backoff_base=5, backoff_max=600
    )
    transport.send_actions = [TransientTransportError("FloodWait", retry_after=9)]
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    unit = conn.execute("SELECT * FROM units WHERE unit_key='row:1'").fetchone()
    assert unit["status"] == C.UNIT_RETRY_WAIT
    assert unit["next_attempt_at"] == pytest.approx(FIXED_NOW_TS + 15)

    # Past max_attempts a FloodWait still retries instead of pausing the queue.
    clock.advance(15)
    transport.send_actions = [TransientTransportError("FloodWait", retry_after=9)]
    report2 = pipeline.run()
    assert report2.stop_reason == "retry_wait"
    unit = conn.execute("SELECT * FROM units WHERE unit_key='row:1'").fetchone()
    assert unit["status"] == C.UNIT_RETRY_WAIT
    assert unit["attempts"] == 2
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    conn.close()


def test_transient_exhaustion_pauses_and_retry_paused_resumes(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=50, message_id=5)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, max_attempts=2, backoff_base=5, backoff_max=5)
    transport.send_actions = [TransientTransportError("net 1"), TransientTransportError("net 2")]
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    clock.advance(5)
    report2 = pipeline.run()
    assert report2.stop_reason == "paused"
    assert report2.processed[0]["pause_kind"] == "exhausted"
    unit = conn.execute("SELECT * FROM units WHERE unit_key='row:1'").fetchone()
    assert unit["status"] == C.UNIT_PAUSED
    assert unit["attempts"] == 2
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0

    # A paused unit blocks everything, including later units.
    report3 = pipeline.run()
    assert report3.stop_reason == "unit_paused"
    assert report3.processed == []
    # Operator resumes explicitly.
    report4 = pipeline.run(retry_paused=True)
    assert report4.stop_reason == "queue_empty"
    assert report4.processed[0]["outcome"] == "done"
    unit = conn.execute("SELECT * FROM units WHERE unit_key='row:1'").fetchone()
    assert unit["status"] == C.UNIT_DONE
    assert unit["attempts"] == 1
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1
    conn.close()


def test_ambiguous_send_delivered_is_reconciled_without_resend(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=50, message_id=5)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows)
    transport.send_actions = [("ambiguous_delivered", AmbiguousSendError("send timeout"))]
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["outcome"] == "done"
    assert len(transport.send_calls) == 1
    assert len(transport.find_calls) == 1
    assert transport.find_calls[0] == (DEST, "PartA.edz")
    assert len(transport.sent) == 1
    ups = conn.execute("SELECT * FROM uploads").fetchall()
    assert len(ups) == 1
    assert ups[0]["message_id"] == transport.sent[0]["message_id"]
    assert ups[0]["file_name"] == "PartA.edz"
    part = conn.execute("SELECT * FROM output_parts").fetchone()
    assert part["status"] == C.PART_POSTED
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_ambiguous_send_not_found_pauses_for_manual_review_then_resolve_retry(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=50, message_id=5)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows)
    transport.send_actions = [AmbiguousSendError("send timeout")]
    report = pipeline.run()
    assert report.stop_reason == "paused"
    assert report.processed[0]["pause_kind"] == "manual_review"
    assert len(transport.send_calls) == 1
    assert len(transport.find_calls) == 1
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    part = conn.execute("SELECT * FROM output_parts").fetchone()
    assert part["status"] == C.PART_POSTING
    assert Path(part["local_path"]).is_file()  # kept for operator resolution
    unit = conn.execute("SELECT * FROM units").fetchone()
    assert unit["status"] == C.UNIT_PAUSED
    assert "posting" in unit["last_error"]

    # Normal run stays blocked.
    blocked = pipeline.run()
    assert blocked.stop_reason == "unit_paused"
    assert len(transport.send_calls) == 1

    resolved = pipeline.resolve_part(int(part["id"]), action="retry")
    assert resolved["status"] == C.PART_READY
    assert conn.execute("SELECT status FROM output_parts").fetchone()[0] == C.PART_READY
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_PENDING

    final = pipeline.run()
    assert final.stop_reason == "queue_empty"
    assert len(transport.send_calls) == 2
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1
    assert conn.execute("SELECT status FROM output_parts").fetchone()[0] == C.PART_POSTED
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_DONE
    conn.close()


def test_ambiguous_send_resolved_as_posted_with_manual_message_id(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=50, message_id=5)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows)
    transport.send_actions = [AmbiguousSendError("send timeout")]
    pipeline.run()
    part = conn.execute("SELECT * FROM output_parts").fetchone()
    assert part["status"] == C.PART_POSTING
    resolved = pipeline.resolve_part(int(part["id"]), action="posted", message_id=777)
    assert resolved["status"] == C.PART_POSTED
    assert resolved["upload_stt"] == 1
    ups = conn.execute("SELECT * FROM uploads").fetchall()
    assert len(ups) == 1 and ups[0]["message_id"] == 777
    assert ups[0]["legacy_status"] == C.UPLOAD_STATUS_ACK
    assert conn.execute("SELECT status FROM output_parts").fetchone()[0] == C.PART_POSTED
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_PENDING
    assert len(transport.send_calls) == 1

    final = pipeline.run()
    assert final.stop_reason == "queue_empty"
    assert len(transport.send_calls) == 1  # no resend
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_DONE
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_stale_posting_part_reconciled_on_startup(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=50, message_id=5)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows)
    transport.send_actions = [AmbiguousSendError("timeout")]
    pipeline.run()  # pauses with part in 'posting'
    # Operator manually puts unit back to pending (or a crash left it in_progress).
    # The destination now shows the file (found by filename lookup).
    transport.sent.append({
        "chat_id": DEST, "message_id": 555, "file_name": "PartA.edz",
        "name_norm": "parta.edz", "size_bytes": 50, "sha256": "",
        "caption": "", "sent_utc": None, "stored_path": None,
    })
    with dbm.transaction(conn):
        conn.execute("UPDATE units SET status='in_progress' WHERE unit_key='row:1'")
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert len(transport.send_calls) == 1  # still never resent
    ups = conn.execute("SELECT * FROM uploads").fetchall()
    assert len(ups) == 1 and ups[0]["message_id"] == 555
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_DONE
    conn.close()


def test_resolve_part_rejects_wrong_state_and_missing_message_id(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=50, message_id=5)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows)
    pipeline.run()  # posted
    part = conn.execute("SELECT * FROM output_parts").fetchone()
    with pytest.raises(ValueError):
        pipeline.resolve_part(int(part["id"]), action="retry")
    conn.close()

    pipeline2, conn2, transport2, toolbox2, clock2 = setup(tmp_path / "other", [
        make_download(1, C.KIND_EDZ, "PartB.edz", size_bytes=50, message_id=6)
    ])
    transport2.send_actions = [AmbiguousSendError("timeout")]
    pipeline2.run()
    part2 = conn2.execute("SELECT * FROM output_parts").fetchone()
    with pytest.raises(ValueError):
        pipeline2.resolve_part(int(part2["id"]), action="posted")
    with pytest.raises(KeyError):
        pipeline2.resolve_part(99999, action="retry")
    conn2.close()


def test_strict_order_and_stop_on_transient(tmp_path):
    rows = [
        make_download(1, C.KIND_EDZ, "A.edz", size_bytes=10, message_id=1),
        make_download(2, C.KIND_EDZ, "B.edz", size_bytes=10, message_id=2),
        make_download(3, C.KIND_EDZ, "C.edz", size_bytes=10, message_id=3),
    ]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, backoff_base=1, backoff_max=1)
    transport.send_actions = [TransientTransportError("net")]
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    assert [p["unit_key"] for p in report.processed] == ["row:1"]
    assert transport.download_calls == [(CHAT, 1)]
    statuses = {r["unit_key"]: r["status"] for r in conn.execute("SELECT * FROM units")}
    assert statuses == {
        "row:1": C.UNIT_RETRY_WAIT, "row:2": C.UNIT_PENDING, "row:3": C.UNIT_PENDING,
    }
    clock.advance(1)
    report2 = pipeline.run()
    assert report2.stop_reason == "queue_empty"
    assert [p["unit_key"] for p in report2.processed] == ["row:1", "row:2", "row:3"]
    ups = conn.execute("SELECT stt, file_name FROM uploads ORDER BY stt").fetchall()
    assert [(u["stt"], u["file_name"]) for u in ups] == [(1, "A.edz"), (2, "B.edz"), (3, "C.edz")]
    conn.close()


def test_limit_processes_exact_number_and_resumes(tmp_path):
    rows = [
        make_download(1, C.KIND_EDZ, "A.edz", size_bytes=10, message_id=1),
        make_download(2, C.KIND_EDZ, "B.edz", size_bytes=10, message_id=2),
        make_download(3, C.KIND_EDZ, "C.edz", size_bytes=10, message_id=3),
    ]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows)
    report = pipeline.run(limit=2)
    assert report.stop_reason == "limit_reached"
    assert len(report.processed) == 2
    statuses = {r["unit_key"]: r["status"] for r in conn.execute("SELECT * FROM units")}
    assert statuses == {"row:1": C.UNIT_DONE, "row:2": C.UNIT_DONE, "row:3": C.UNIT_PENDING}
    report2 = pipeline.run()
    assert report2.stop_reason == "queue_empty"
    assert [p["unit_key"] for p in report2.processed] == ["row:3"]
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 3
    # Idempotent empty run.
    report3 = pipeline.run()
    assert report3.stop_reason == "queue_empty"
    assert report3.processed == []
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 3
    conn.close()


def test_skipped_units_are_never_downloaded_or_recorded_as_errors(tmp_path):
    rows = [
        make_download(1, C.KIND_OTHER, "notes.txt", size_bytes=10, message_id=1),
        make_download(2, C.KIND_7Z_MULTI, "LS Electric.7z.001", set_name="LS Electric.7z", part="001", size_bytes=10, message_id=2),
        make_download(3, C.KIND_EDZ, "Good.edz", size_bytes=10, message_id=3),
    ]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert [p["unit_key"] for p in report.processed] == ["row:3"]
    assert transport.download_calls == [(CHAT, 3)]
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1
    skipped = {
        r["unit_key"]: (r["status"], r["skip_reason"])
        for r in conn.execute("SELECT * FROM units WHERE status=?", (C.UNIT_SKIPPED,))
    }
    assert skipped == {
        "row:1": (C.UNIT_SKIPPED, C.SKIP_UNSUPPORTED),
        "set:ls electric.7z": (C.UNIT_SKIPPED, C.SKIP_OVERSIZED),
    }
    conn.close()


def test_post_resume_after_transient_mid_source(tmp_path):
    toolbox = StubToolbox()
    toolbox.inspects["Bundle.edz"] = EdzInspection(part_packages=2)
    toolbox.splits["Bundle.edz"] = {
        "rc": 0, "outputs": {"P.001.edz": b"one", "P.002.edz": b"two"},
    }
    toolbox.inspects["P.002.edz"] = EdzInspection(part_packages=1)
    rows = [make_download(1, C.KIND_EDZ, "Bundle.edz", size_bytes=500, message_id=55)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox, backoff_base=5, backoff_max=5)
    transport.send_actions = ["ok", TransientTransportError("net")]
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    ups = conn.execute("SELECT file_name FROM uploads ORDER BY stt").fetchall()
    assert [u["file_name"] for u in ups] == ["P.001.edz"]
    parts = {p["part_name"]: p["status"] for p in conn.execute("SELECT * FROM output_parts")}
    assert parts == {"P.001.edz": C.PART_POSTED, "P.002.edz": C.PART_READY}
    # The split must not run again; only P.002 is sent.
    split_calls_before = sum(1 for c in toolbox.calls if c[0] == "split")
    clock.advance(5)
    report2 = pipeline.run()
    assert report2.stop_reason == "queue_empty"
    split_calls_after = sum(1 for c in toolbox.calls if c[0] == "split")
    assert split_calls_before == split_calls_after == 1
    assert transport.download_calls == [(CHAT, 55)]
    ups = conn.execute("SELECT stt, file_name FROM uploads ORDER BY stt").fetchall()
    assert [(u["stt"], u["file_name"]) for u in ups] == [(1, "P.001.edz"), (2, "P.002.edz")]
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_DONE
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_custom_caption_template_and_size_mismatch_transient(tmp_path):
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=1234, message_id=5)]
    pipeline, conn, transport, toolbox, clock = setup(
        tmp_path, rows, caption_template="{file_name}|{source_file}|{size_bytes}"
    )
    # First download returns wrong size -> transient retry, no upload attempt.
    files = dict(transport.files)
    small = tmp_path / "small.edz"
    small.write_bytes(b"short")
    transport.files[(CHAT, 5)] = small
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    assert "Kích thước tải về không khớp" in report.processed[0]["detail"]
    assert transport.send_calls == []
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert workdir(tmp_path, "row:1").exists() is True
    # Restore full-size source and advance past backoff.
    transport.files[(CHAT, 5)] = files[(CHAT, 5)]
    clock.advance(100)
    report2 = pipeline.run()
    assert report2.stop_reason == "queue_empty"
    assert transport.send_calls[0]["caption"] == "PartA.edz|PartA.edz|1234"
    conn.close()


def test_tool_infra_error_is_transient_not_error_row(tmp_path):
    from edz_lite.tools import ToolError

    toolbox = StubToolbox()
    toolbox.listings["PartA.edz"] = ToolError("Tool not found: 7z")
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=10, message_id=5)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_RETRY_WAIT
    conn.close()


def test_unexpected_exception_pauses_in_place(tmp_path):
    toolbox = StubToolbox()
    toolbox.listings["PartA.edz"] = RuntimeError("unexpected bug")
    rows = [make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=10, message_id=5)]
    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, toolbox=toolbox)
    report = pipeline.run()
    assert report.stop_reason == "paused"
    assert report.processed[0]["pause_kind"] == "unexpected"
    assert conn.execute("SELECT status FROM units").fetchone()[0] == C.UNIT_PAUSED
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    conn.close()


def test_operator_pause_check_before_first_unit_processes_nothing(tmp_path):
    rows = [
        make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=50, message_id=5),
        make_download(2, C.KIND_EDZ, "PartB.edz", size_bytes=60, message_id=6),
    ]
    calls = []

    def pause_check():
        calls.append(1)
        return "operator_pause"

    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, pause_check=pause_check)
    report = pipeline.run()
    assert report.stop_reason == "operator_pause"
    assert report.processed == []
    assert report.queue["by_status"] == {C.UNIT_PENDING: 2}
    assert len(calls) == 1
    statuses = [r["status"] for r in conn.execute("SELECT status FROM units ORDER BY unit_order")]
    assert statuses == [C.UNIT_PENDING, C.UNIT_PENDING]
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0
    conn.close()


def test_operator_pause_check_honoured_between_units_not_mid_unit(tmp_path):
    rows = [
        make_download(1, C.KIND_EDZ, "PartA.edz", size_bytes=50, message_id=5),
        make_download(2, C.KIND_EDZ, "PartB.edz", size_bytes=60, message_id=6),
        make_download(3, C.KIND_EDZ, "PartC.edz", size_bytes=70, message_id=7),
    ]
    state = {"calls": 0}

    def pause_check():
        state["calls"] += 1
        # First boundary allows unit 1; second raises (must be ignored);
        # third returns a yield reason so unit 2 never starts.
        if state["calls"] == 2:
            raise RuntimeError("transient sqlite glitch")
        if state["calls"] >= 3:
            return "scan_due"
        return None

    pipeline, conn, transport, toolbox, clock = setup(tmp_path, rows, pause_check=pause_check)
    report = pipeline.run()
    assert report.stop_reason == "scan_due"
    assert [item["unit_key"] for item in report.processed] == ["row:1"]
    assert report.processed[0]["outcome"] == "done"
    statuses = {r["unit_key"]: r["status"] for r in conn.execute("SELECT unit_key, status FROM units")}
    assert statuses == {"row:1": C.UNIT_DONE, "row:2": C.UNIT_PENDING, "row:3": C.UNIT_PENDING}
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1
    assert state["calls"] == 3
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    conn.close()


# ----------------------------------------------------------------------
# Parallel posting (4 publisher bots)
# ----------------------------------------------------------------------
class ControlledFakeTransport(FakeTransport):
    """Thread-safe FakeTransport with a per-filename hook for parallel tests."""

    def __init__(self, *, hook=None, **kwargs):
        super().__init__(**kwargs)
        self._lock = threading.RLock()
        self._hook = hook
        self._active_sends = 0
        self.max_active_sends = 0

    def send_document(self, chat_id, path, file_name, caption=""):
        with self._lock:
            self._active_sends += 1
            self.max_active_sends = max(self.max_active_sends, self._active_sends)
        try:
            outcome = self._hook(self, file_name) if self._hook is not None else None
            with self._lock:
                if outcome is None:
                    return super().send_document(chat_id, path, file_name, caption)
                self.send_calls.append({
                    "chat_id": chat_id, "path": str(path),
                    "file_name": file_name, "caption": caption,
                })
                if outcome == "ambiguous_delivered":
                    self._deliver(chat_id, Path(path), file_name, caption)
                    raise AmbiguousSendError(f"send timeout: {file_name}")
                if outcome == "ambiguous_not_delivered":
                    raise AmbiguousSendError(f"send timeout: {file_name}")
                if isinstance(outcome, BaseException):
                    raise outcome
                raise AssertionError(f"Unknown hook outcome: {outcome!r}")
        finally:
            with self._lock:
                self._active_sends -= 1

    def find_message_by_filename(self, chat_id, file_name, *, limit=100):
        with self._lock:
            return super().find_message_by_filename(chat_id, file_name, limit=limit)


def make_split_toolbox(n):
    toolbox = StubToolbox()
    toolbox.inspects["Bundle.edz"] = EdzInspection(part_packages=n)
    outputs = {f"P.{i:03d}.edz": f"part-{i}".encode() for i in range(1, n + 1)}
    toolbox.splits["Bundle.edz"] = {"rc": 0, "outputs": outputs}
    return toolbox, outputs


def attach_controlled(pipeline, tmp_path, clock, base_transport, hook=None):
    transport = ControlledFakeTransport(
        files=base_transport.files,
        sandbox=tmp_path / "destination",
        now_fn=clock.utc,
        hook=hook,
    )
    pipeline.transport = transport
    return transport


def test_parallel_posting_runs_sends_concurrently(tmp_path):
    toolbox, outputs = make_split_toolbox(4)
    rows = [make_download(1, C.KIND_EDZ, "Bundle.edz", size_bytes=500, message_id=55)]
    pipeline, conn, base, toolbox, clock = setup(
        tmp_path, rows, toolbox=toolbox, max_parallel_posts=4
    )
    barrier = threading.Barrier(4)

    def hook(_transport, _file_name):
        barrier.wait(timeout=5)
        return None

    transport = attach_controlled(pipeline, tmp_path, clock, base, hook)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["outcome"] == "done"
    assert report.processed[0]["posted"] == 4
    assert transport.max_active_sends == 4
    assert len(transport.send_calls) == 4
    ups = conn.execute("SELECT file_name FROM uploads ORDER BY stt").fetchall()
    assert sorted(u["file_name"] for u in ups) == sorted(outputs)
    parts = conn.execute("SELECT status FROM output_parts").fetchall()
    assert {p["status"] for p in parts} == {C.PART_POSTED}
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM duplicate_parts").fetchone()[0] == 0
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_parallel_posting_keeps_unit_order(tmp_path):
    toolbox = StubToolbox()
    for unit_name in ("A.edz", "B.edz"):
        toolbox.inspects[unit_name] = EdzInspection(part_packages=2)
        toolbox.splits[unit_name] = {
            "rc": 0,
            "outputs": {
                f"{unit_name[0]}.001.edz": f"{unit_name}-one".encode(),
                f"{unit_name[0]}.002.edz": f"{unit_name}-two".encode(),
            },
        }
    rows = [
        make_download(1, C.KIND_EDZ, "A.edz", size_bytes=500, message_id=55),
        make_download(2, C.KIND_EDZ, "B.edz", size_bytes=500, message_id=56),
    ]
    pipeline, conn, base, toolbox, clock = setup(
        tmp_path, rows, toolbox=toolbox, max_parallel_posts=2
    )
    transport = attach_controlled(pipeline, tmp_path, clock, base)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert [p["unit_key"] for p in report.processed] == ["row:1", "row:2"]
    sent_names = [c["file_name"] for c in transport.send_calls]
    assert set(sent_names[:2]) == {"A.001.edz", "A.002.edz"}
    assert set(sent_names[2:]) == {"B.001.edz", "B.002.edz"}
    ups = conn.execute("SELECT file_name FROM uploads ORDER BY stt").fetchall()
    assert set(u["file_name"] for u in ups) == {"A.001.edz", "A.002.edz", "B.001.edz", "B.002.edz"}
    conn.close()


def test_parallel_transient_failure_drains_inflight_and_retries_remaining(tmp_path):
    toolbox, outputs = make_split_toolbox(6)
    rows = [make_download(1, C.KIND_EDZ, "Bundle.edz", size_bytes=500, message_id=55)]
    pipeline, conn, base, toolbox, clock = setup(
        tmp_path, rows, toolbox=toolbox, max_parallel_posts=2,
        backoff_base=10.0, backoff_max=10.0,
    )
    p1_entered = threading.Event()
    p2_failed = threading.Event()
    state = {"block": True}

    def hook(_transport, file_name):
        if not state["block"]:
            return None
        if file_name == "P.001.edz":
            p1_entered.set()
            assert p2_failed.wait(timeout=5)
            return None
        if file_name == "P.002.edz":
            assert p1_entered.wait(timeout=5)
            state["block"] = False
            p2_failed.set()
            return TransientTransportError("FloodWait")
        return None

    transport = attach_controlled(pipeline, tmp_path, clock, base, hook)
    report = pipeline.run()
    assert report.stop_reason == "retry_wait"
    assert report.processed[0]["outcome"] == "retry_wait"
    names = sorted(c["file_name"] for c in transport.send_calls)
    assert names == ["P.001.edz", "P.002.edz"]
    ups = conn.execute("SELECT file_name FROM uploads").fetchall()
    assert [u["file_name"] for u in ups] == ["P.001.edz"]
    statuses = {p["part_name"]: p["status"] for p in conn.execute("SELECT * FROM output_parts")}
    assert statuses["P.001.edz"] == C.PART_POSTED
    assert all(statuses[n] == C.PART_READY for n in statuses if n != "P.001.edz")
    assert conn.execute("SELECT COUNT(*) FROM output_parts WHERE status='posting'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    unit = conn.execute("SELECT * FROM units WHERE unit_key='row:1'").fetchone()
    assert unit["status"] == C.UNIT_RETRY_WAIT
    assert workdir(tmp_path, "row:1").exists() is True

    clock.advance(10)
    report2 = pipeline.run()
    assert report2.stop_reason == "queue_empty"
    assert report2.processed[0]["outcome"] == "done"
    ups = conn.execute("SELECT file_name FROM uploads ORDER BY stt").fetchall()
    assert sorted(u["file_name"] for u in ups) == sorted(outputs)
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 6
    assert {p["status"] for p in conn.execute("SELECT status FROM output_parts")} == {C.PART_POSTED}
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM units WHERE unit_key='row:1'").fetchone()[0] == C.UNIT_DONE
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_parallel_permanent_rejection_records_error_and_continues(tmp_path):
    toolbox, outputs = make_split_toolbox(4)
    rows = [make_download(1, C.KIND_EDZ, "Bundle.edz", size_bytes=500, message_id=55)]
    pipeline, conn, base, toolbox, clock = setup(
        tmp_path, rows, toolbox=toolbox, max_parallel_posts=2
    )

    def hook(_transport, file_name):
        if file_name == "P.002.edz":
            return PermanentTransportError("FilePartsInvalidError")
        return None

    transport = attach_controlled(pipeline, tmp_path, clock, base, hook)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["outcome"] == "done"
    ups = conn.execute("SELECT file_name FROM uploads ORDER BY stt").fetchall()
    assert sorted(u["file_name"] for u in ups) == ["P.001.edz", "P.003.edz", "P.004.edz"]
    errors = conn.execute("SELECT * FROM errors").fetchall()
    assert len(errors) == 1
    assert errors[0]["error_group"] == C.ERR_GROUP_TELEGRAM_REJECTED
    assert errors[0]["file_part"] == "P.002.edz"
    assert errors[0]["status"] == C.ERR_STATUS_PART_AND_SOURCE_DELETED
    parts = {p["part_name"]: p["status"] for p in conn.execute("SELECT * FROM output_parts")}
    assert parts == {
        "P.001.edz": C.PART_POSTED, "P.002.edz": C.PART_ERROR_DELETED,
        "P.003.edz": C.PART_POSTED, "P.004.edz": C.PART_POSTED,
    }
    assert conn.execute("SELECT status FROM units WHERE unit_key='row:1'").fetchone()[0] == C.UNIT_DONE
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_parallel_ambiguous_delivered_is_reconciled_without_resend(tmp_path):
    toolbox, outputs = make_split_toolbox(2)
    rows = [make_download(1, C.KIND_EDZ, "Bundle.edz", size_bytes=500, message_id=55)]
    pipeline, conn, base, toolbox, clock = setup(
        tmp_path, rows, toolbox=toolbox, max_parallel_posts=2
    )
    state = {"ambiguous": True}

    def hook(_transport, file_name):
        if file_name == "P.002.edz" and state["ambiguous"]:
            state["ambiguous"] = False
            return "ambiguous_delivered"
        return None

    transport = attach_controlled(pipeline, tmp_path, clock, base, hook)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["outcome"] == "done"
    assert report.processed[0]["posted"] == 2
    assert sorted(c["file_name"] for c in transport.send_calls) == ["P.001.edz", "P.002.edz"]
    assert len(transport.send_calls) == 2
    assert len(transport.find_calls) == 1
    assert transport.find_calls[0] == (DEST, "P.002.edz")
    ups = conn.execute("SELECT file_name FROM uploads ORDER BY stt").fetchall()
    assert sorted(u["file_name"] for u in ups) == sorted(outputs)
    assert {p["status"] for p in conn.execute("SELECT status FROM output_parts")} == {C.PART_POSTED}
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_parallel_ambiguous_not_found_pauses_then_manual_retry_completes(tmp_path):
    toolbox, outputs = make_split_toolbox(2)
    rows = [make_download(1, C.KIND_EDZ, "Bundle.edz", size_bytes=500, message_id=55)]
    pipeline, conn, base, toolbox, clock = setup(
        tmp_path, rows, toolbox=toolbox, max_parallel_posts=2
    )
    state = {"ambiguous": True}

    def hook(_transport, file_name):
        if file_name == "P.002.edz" and state["ambiguous"]:
            state["ambiguous"] = False
            return "ambiguous_not_delivered"
        return None

    transport = attach_controlled(pipeline, tmp_path, clock, base, hook)
    report = pipeline.run()
    assert report.stop_reason == "paused"
    assert report.processed[0]["pause_kind"] == "manual_review"
    parts = {p["part_name"]: p for p in conn.execute("SELECT * FROM output_parts")}
    assert parts["P.001.edz"]["status"] == C.PART_POSTED
    assert parts["P.002.edz"]["status"] == C.PART_POSTING
    assert Path(parts["P.002.edz"]["local_path"]).is_file()
    ups = conn.execute("SELECT file_name FROM uploads").fetchall()
    assert [u["file_name"] for u in ups] == ["P.001.edz"]
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    unit = conn.execute("SELECT * FROM units WHERE unit_key='row:1'").fetchone()
    assert unit["status"] == C.UNIT_PAUSED
    assert "posting" in unit["last_error"]

    resolved = pipeline.resolve_part(int(parts["P.002.edz"]["id"]), action="retry")
    assert resolved["status"] == C.PART_READY
    final = pipeline.run()
    assert final.stop_reason == "queue_empty"
    assert final.processed[0]["outcome"] == "done"
    assert len(transport.send_calls) == 3  # P.001 once, P.002 ambiguous once, P.002 retry once
    ups = conn.execute("SELECT file_name FROM uploads ORDER BY stt").fetchall()
    assert sorted(u["file_name"] for u in ups) == sorted(outputs)
    assert {p["status"] for p in conn.execute("SELECT status FROM output_parts")} == {C.PART_POSTED}
    assert conn.execute("SELECT status FROM units WHERE unit_key='row:1'").fetchone()[0] == C.UNIT_DONE
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()


def test_parallel_duplicate_part_recorded_and_other_part_posted(tmp_path):
    toolbox, outputs = make_split_toolbox(2)
    uploads = [make_upload(1, "p.001.EDZ", message_id=77)]
    rows = [make_download(1, C.KIND_EDZ, "Bundle.edz", size_bytes=500, message_id=55)]
    pipeline, conn, base, toolbox, clock = setup(
        tmp_path, rows, uploads, toolbox=toolbox, max_parallel_posts=2
    )
    transport = attach_controlled(pipeline, tmp_path, clock, base)
    report = pipeline.run()
    assert report.stop_reason == "queue_empty"
    assert report.processed[0]["duplicates"] == 1
    assert report.processed[0]["posted"] == 1
    assert [c["file_name"] for c in transport.send_calls] == ["P.002.edz"]
    ups = conn.execute("SELECT file_name FROM uploads ORDER BY stt").fetchall()
    assert [u["file_name"] for u in ups] == ["p.001.EDZ", "P.002.edz"]
    dup = conn.execute("SELECT * FROM duplicate_parts").fetchall()
    assert len(dup) == 1
    assert dup[0]["unit_key"] == "row:1"
    assert dup[0]["part_name"] == "P.001.edz"
    assert dup[0]["part_name_norm"] == "p.001.edz"
    assert dup[0]["source_file"] == "Bundle.edz"
    assert dup[0]["size_bytes"] == len(b"part-1")
    assert dup[0]["matched_upload_stt"] == 1
    assert dup[0]["matched_message_id"] == 77
    parts = {p["part_name"]: p["status"] for p in conn.execute("SELECT * FROM output_parts")}
    assert parts == {"P.001.edz": C.PART_DUPLICATE, "P.002.edz": C.PART_POSTED}
    assert conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0] == 0
    assert workdir(tmp_path, "row:1").exists() is False
    conn.close()
