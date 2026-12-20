from __future__ import annotations

import json
import os

import pytest

from edz_lite import cli
from edz_lite import constants as C
from edz_lite import db as dbm
from edz_lite_helpers import make_download, make_error, make_upload, make_workbook


def _json_out(capsys):
    captured = capsys.readouterr()
    return json.loads(captured.out)


def make_inputs(tmp_path):
    xlsx = make_workbook(
        tmp_path / "in.xlsx",
        downloads=[
            make_download(1, C.KIND_EDZ, "a.edz", size_bytes=100, message_id=10),
            make_download(2, C.KIND_OTHER, "notes.txt", size_bytes=5, message_id=11),
            make_download(
                3, C.KIND_7Z_MULTI, "Set.7z.001", set_name="Set.7z", part="001",
                size_bytes=50, message_id=12,
            ),
            make_download(
                4, C.KIND_7Z_MULTI, "Set.7z.002", set_name="Set.7z", part="002",
                size_bytes=60, message_id=13,
            ),
            make_download(
                5, C.KIND_7Z_MULTI, "Mitsubishi.7z.001", set_name="Mitsubishi.7z",
                part="001", size_bytes=70, message_id=14,
            ),
        ],
        uploads=[
            make_upload(1, "Old.edz", message_id=100, note=None),
            make_upload(2, "Old.edz", message_id=101, note="dup"),
        ],
        errors=[
            make_error(1, error_group=C.ERR_GROUP_CORRUPT, file_part="bad.edz",
                       source_file="Pack.7z", message_id=9, status=C.ERR_STATUS_SOURCE_DELETED),
        ],
    )
    return xlsx, tmp_path / "control.sqlite3"


def test_full_cli_flow(tmp_path, capsys):
    xlsx, db = make_inputs(tmp_path)

    rc = cli.main(["import", "--xlsx", str(xlsx), "--db", str(db)])
    assert rc == 0
    out = _json_out(capsys)
    assert out["downloads"] == 5
    assert out["uploads"] == 2
    assert out["errors"] == 1
    assert out["upload_keys"] == {"distinct_names": 1, "rows": 2}

    # Importing into an existing DB is refused.
    with pytest.raises(SystemExit):
        cli.main(["import", "--xlsx", str(xlsx), "--db", str(db)])
    capsys.readouterr()

    rc = cli.main(["reconcile", "--db", str(db), "--xlsx", str(xlsx)])
    assert rc == 0
    report = _json_out(capsys)
    assert report["ok"] is True

    rc = cli.main(["plan", "--db", str(db)])
    assert rc == 0
    plan = _json_out(capsys)
    assert plan["inserted_units"] == 4  # row:1, row:2 skip, set:set.7z, set:mitsubishi skip
    assert plan["queue"]["by_status"] == {"pending": 2, "skipped": 2}

    rc = cli.main(["plan", "--db", str(db)])
    assert rc == 0
    plan2 = _json_out(capsys)
    assert plan2["inserted_units"] == 0 and plan2["existing_units"] == 4

    rc = cli.main(["status", "--db", str(db)])
    assert rc == 0
    status = _json_out(capsys)
    assert status["db"]["counts"] == {"downloads": 5, "uploads": 2, "errors": 1}
    assert status["db"]["max_stt"] == {"downloads": 5, "uploads": 2, "errors": 1}
    assert status["queue"]["total_units"] == 4
    assert len(status["scan_state"]) == 3
    assert status["errors_status"] == {C.ERR_STATUS_SOURCE_DELETED: 1}
    assert status["parts_status"] == {}
    assert status["duplicate_parts"] == 0

    rc = cli.main(["preview", "--db", str(db), "--limit", "5"])
    assert rc == 0
    preview = _json_out(capsys)
    assert preview["first_open_unit"]["unit_key"] == "row:1"
    assert [u["unit_key"] for u in preview["next_units"]] == ["row:1", "set:set.7z"]
    assert preview["next_units"][1]["set_check"]["complete"] is True

    out_xlsx = tmp_path / "out.xlsx"
    rc = cli.main(["export", "--db", str(db), "--out", str(out_xlsx)])
    assert rc == 0
    exported = _json_out(capsys)
    assert exported["counts"] == {"downloads": 5, "uploads": 2, "errors": 1}
    assert out_xlsx.is_file()

    with pytest.raises(SystemExit):
        cli.main(["export", "--db", str(db), "--out", str(out_xlsx)])
    capsys.readouterr()
    rc = cli.main(["export", "--db", str(db), "--out", str(out_xlsx), "--overwrite"])
    assert rc == 0
    capsys.readouterr()

    rc = cli.main(["reconcile", "--db", str(db), "--xlsx", str(out_xlsx)])
    assert rc == 0
    assert _json_out(capsys)["ok"] is True


def test_cli_run_and_scan_require_live_flags(tmp_path, capsys):
    xlsx, db = make_inputs(tmp_path)
    cli.main(["import", "--xlsx", str(xlsx), "--db", str(db)])
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc:
        cli.main(["run", "--db", str(db), "--data-dir", str(tmp_path / "data")])
    assert "--live" in str(exc.value)
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc:
        cli.main(["scan", "--db", str(db), "--data-dir", str(tmp_path / "data")])
    assert "--live" in str(exc.value) or "--preview" in str(exc.value)
    capsys.readouterr()

    rc = cli.main(["scan", "--db", str(db), "--preview"])
    assert rc == 0
    preview = _json_out(capsys)
    assert len(preview["scan_state"]) == 3
    assert all("due" in item and "last_message_id" in item for item in preview["scan_state"])


def test_cli_resolve_part_unknown_id_and_login_live_guard(tmp_path, capsys):
    xlsx, db = make_inputs(tmp_path)
    cli.main(["import", "--xlsx", str(xlsx), "--db", str(db)])
    capsys.readouterr()
    with pytest.raises(KeyError):
        cli.main([
            "resolve-part", "--db", str(db), "--data-dir", str(tmp_path / "data"),
            "--part-id", "12345", "--action", "retry",
        ])
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        cli.main(["login-live", "--session", str(tmp_path / "new.session")])
    assert "--confirm" in str(exc.value)
    capsys.readouterr()
    # With --confirm but missing credentials it must refuse cleanly.
    with pytest.raises(SystemExit) as exc:
        cli.main(["login-live", "--session", str(tmp_path / "new.session"), "--confirm"])
    assert "TG_API_ID" in str(exc.value)
    capsys.readouterr()


def test_cli_check_tools_reports_missing_binaries(tmp_path, capsys):
    rc = cli.main([
        "check-tools",
        "--sevenzip", str(tmp_path / "missing-7z"),
        "--edzsplit", str(tmp_path / "missing-edzsplit"),
    ])
    assert rc == 1
    info = _json_out(capsys)
    assert info["sevenzip_version_ok"] is False
    assert info["edzsplit_help_ok"] is False
    assert info["resolved"]["sevenzip"].endswith("missing-7z")


def test_cli_import_missing_file_and_reconcile_mismatch(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli.main(["import", "--xlsx", str(tmp_path / "nope.xlsx"), "--db", str(tmp_path / "x.sqlite3")])
    capsys.readouterr()

    xlsx, db = make_inputs(tmp_path)
    cli.main(["import", "--xlsx", str(xlsx), "--db", str(db)])
    capsys.readouterr()
    # Different workbook -> reconcile exit code 1.
    other = make_workbook(tmp_path / "other.xlsx", uploads=[make_upload(1, "Only.edz", message_id=1)])
    rc = cli.main(["reconcile", "--db", str(db), "--xlsx", str(other)])
    assert rc == 1
    report = _json_out(capsys)
    assert report["ok"] is False


def test_module_entrypoint_help():
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-m", "edz_lite", "--help"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    for cmd in ("import", "export", "reconcile", "plan", "preview", "status", "duplicates", "scan", "run", "resolve-part", "check-tools", "check-senders", "login-live", "notifications", "notify-test", "notify-startup", "notify-summary", "notify-dispatch", "notify-daemon", "control-bot"):
        assert cmd in proc.stdout


def test_cli_duplicates_lists_and_filters_recorded_parts(tmp_path, capsys):
    xlsx, db = make_inputs(tmp_path)
    cli.main(["import", "--xlsx", str(xlsx), "--db", str(db)])
    capsys.readouterr()
    conn = dbm.open_store(db)
    try:
        with dbm.transaction(conn):
            dbm.record_duplicate(
                conn, unit_key="row:1", part_name="Old.edz", source_file="a.edz",
                size_bytes=100, detected_at="2026-12-19 10:00:00",
            )
            dbm.record_duplicate(
                conn, unit_key="row:2", part_name="OLD.EDZ", source_file="b.edz",
                size_bytes=200, detected_at="2026-12-19 10:05:00",
            )
    finally:
        conn.close()

    rc = cli.main(["duplicates", "--db", str(db), "--limit", "1"])
    assert rc == 0
    out = _json_out(capsys)
    assert out["total"] == 2
    assert out["returned"] == 1
    assert out["duplicates"][0]["unit_key"] == "row:2"
    assert out["duplicates"][0]["matched_upload_stt"] == 1
    assert out["duplicates"][0]["matched_message_id"] == 100

    rc = cli.main(["duplicates", "--db", str(db), "--unit", "row:1"])
    assert rc == 0
    out = _json_out(capsys)
    assert out["total"] == 1
    assert [d["part_name"] for d in out["duplicates"]] == ["Old.edz"]

    cli.main(["status", "--db", str(db)])
    status = _json_out(capsys)
    assert status["duplicate_parts"] == 2


def test_cli_notifications_status_and_control_commands_offline(tmp_path, capsys, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("EDZ_LITE_NOTIFY_", "EDZ_LITE_CONTROL_", "TG_SENDER_", "TG_API_", "TG_SESSION")):
            monkeypatch.delenv(key, raising=False)
    xlsx, db = make_inputs(tmp_path)
    cli.main(["import", "--xlsx", str(xlsx), "--db", str(db)])
    capsys.readouterr()

    rc = cli.main(["status", "--db", str(db)])
    assert rc == 0
    status = _json_out(capsys)
    assert status["notifications"]["available"] is True
    assert status["notifications"]["by_state"] == {}
    assert status["notifications"]["pending_due"] == 0
    assert status["control"]["paused"] is False
    assert status["recent_notifications"] == []

    rc = cli.main(["notifications", "--db", str(db)])
    assert rc == 0
    out = _json_out(capsys)
    assert out == {"available": True, "total": 0, "counts": {}, "returned": 0, "notifications": []}

    conn = dbm.open_store(db)
    try:
        with dbm.transaction(conn):
            conn.execute(
                "INSERT INTO notifications(event_key, category, severity, unit_key, subject, body, "
                "created_at, updated_at) VALUES('errors:1-1', 'errors', 'warning', 'row:1', "
                "'1 lỗi mới', 'chi tiết', '2026-12-19 10:00:00', '2026-12-19 10:00:00')"
            )
    finally:
        conn.close()

    rc = cli.main(["notifications", "--db", str(db), "--state", "pending", "--limit", "5"])
    assert rc == 0
    out = _json_out(capsys)
    assert out["total"] == 1
    assert out["counts"] == {"pending": 1}
    assert out["notifications"][0]["event_key"] == "errors:1-1"
    assert out["notifications"][0]["category"] == "errors"

    cli.main(["status", "--db", str(db)])
    status = _json_out(capsys)
    assert status["notifications"]["by_state"] == {"pending": 1}
    assert status["notifications"]["pending_due"] == 1
    assert status["recent_notifications"][0]["event_key"] == "errors:1-1"

    # notify-test requires --confirm.
    with pytest.raises(SystemExit) as exc:
        cli.main(["notify-test"])
    assert "--confirm" in str(exc.value)
    capsys.readouterr()

    # Unconfigured notify/control commands are safe no-ops (never touch Telegram).
    rc = cli.main(["notify-dispatch", "--db", str(db)])
    assert rc == 0
    out = _json_out(capsys)
    assert out["configured"] is False
    assert out["dispatch"] == {"sent": 0, "failed": 0, "retried": 0, "skipped": 0}

    rc = cli.main(["notify-startup", "--db", str(db), "--boot-id", "boot-test"])
    assert rc == 0
    out = _json_out(capsys)
    assert out["configured"] is False
    assert out["startup_key"] is None

    rc = cli.main(["notify-daemon", "--db", str(db), "--once"])
    assert rc == 0
    out = _json_out(capsys)
    assert out == {"notify_daemon": {"configured": False, "exited": True}}

    rc = cli.main(["control-bot", "--db", str(db), "--once"])
    assert rc == 0
    out = _json_out(capsys)
    assert out["exited"] is True
    assert out["control"]["configured"] is False

    # notify-test --confirm with no configuration reports an error, exit 1.
    rc = cli.main(["notify-test", "--confirm"])
    assert rc == 1
    out = _json_out(capsys)
    assert out["ok"] is False


def test_cli_status_and_duplicates_tolerate_missing_duplicate_table(tmp_path, capsys):
    xlsx, db = make_inputs(tmp_path)
    cli.main(["import", "--xlsx", str(xlsx), "--db", str(db)])
    capsys.readouterr()
    conn = dbm.open_store(db)
    try:
        with dbm.transaction(conn):
            conn.execute("DROP TABLE duplicate_parts")
    finally:
        conn.close()

    rc = cli.main(["duplicates", "--db", str(db)])
    assert rc == 0
    out = _json_out(capsys)
    assert out == {"total": 0, "returned": 0, "duplicates": []}

    cli.main(["status", "--db", str(db)])
    assert _json_out(capsys)["duplicate_parts"] == 0
