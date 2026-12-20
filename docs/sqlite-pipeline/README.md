# OUMIJIA EDZ Lite — SQLite control pipeline

Clean-room rebuild of the EDZ control surface on SQLite. The three public
tables (`Downloads`, `Uploads`, `Errors`) map 1:1 to the three sheets of
`SQ_Lite_EDZ_2026-12-19.xlsx`; SQLite is the primary store and the workbook is
a report export.

## Docs

| Topic | Vietnamese | English |
| --- | --- | --- |
| Plan / scope | [vi/00-ke-hoach.md](vi/00-ke-hoach.md) | [en/00-plan.md](en/00-plan.md) |
| Progress | [vi/01-tien-do.md](vi/01-tien-do.md) | [en/01-progress.md](en/01-progress.md) |
| Handover / runbook | [vi/02-ban-giao.md](vi/02-ban-giao.md) | [en/02-handover.md](en/02-handover.md) |
| Decision log | [vi/03-nhat-ky-quyet-dinh.md](vi/03-nhat-ky-quyet-dinh.md) | [en/03-decision-log.md](en/03-decision-log.md) |

## Code layout

- `edz_lite/` — the pipeline package (CLI: `python -m edz_lite`), including
  `notify.py` (alert outbox + Bot API sender) and `control.py` (two-way
  `/pause` `/resume` `/scan` `/status`).
- `scripts/edz-lite-watchdog.py` + `scripts/systemd/edz-lite-watchdog.service`
  and `.timer` — stdlib host watchdog for container state and free disk.
- `tests/` — `edz_lite` tests; files are prefixed to avoid colliding with the
  legacy `edzbot` suite (`test_names.py`, `test_db_schema.py`, …).
- `edzbot/` — legacy production code; **not modified** by this work.

## Quick start (server layout)

```bash
cd /home/oumijia/edz-lite/repo
export EDZ_LITE_7Z=/home/oumijia/edz-lite/vendor/p7zip/7z
export EDZ_LITE_EDZSPLIT=/home/oumijia/edz-lite/bin/edzsplit

/home/oumijia/edz-lite/venv/bin/python -m edz_lite check-tools
/home/oumijia/edz-lite/venv/bin/python -m edz_lite import \
    --xlsx data/SQ_Lite_EDZ_2026-12-19.xlsx --db data/control.sqlite3
/home/oumijia/edz-lite/venv/bin/python -m edz_lite reconcile \
    --db data/control.sqlite3 --xlsx data/SQ_Lite_EDZ_2026-12-19.xlsx
/home/oumijia/edz-lite/venv/bin/python -m edz_lite plan --db data/control.sqlite3
/home/oumijia/edz-lite/venv/bin/python -m edz_lite preview --db data/control.sqlite3 --limit 10
/home/oumijia/edz-lite/venv/bin/python -m edz_lite status --db data/control.sqlite3
```

Live Telegram work is opt-in only (`--live`). The reader session is a
dedicated Telethon user session; sending is done by a pool of the four
production publisher bot accounts (`TG_SENDER_*`, approved reuse for sending
only — see the handover doc). Nothing in this repository deletes Telegram
messages.

Duplicate parts skipped before sending are recorded in SQLite only
(`duplicate_parts`, read with `python -m edz_lite duplicates`) and never
written to `Uploads` or the XLSX sheets. `python -m edz_lite check-senders`
verifies the reader, the four sender bots, the destination channel and the
notify/control bot preflight without sending anything.

Operator alerts and two-way commands `/pause` `/resume` `/scan` `/status` run
through the Telegram Bot API (text only, Vietnamese) into the control group
“OUMIJIA EDZ Control”. Notifications are stored in the internal
`notifications` outbox table; a Telegram outage never stops the pipeline. See
the handover doc section 6.6 for configuration, the host watchdog timer and
the runbook.

## Safety rules

- Never modify the legacy `/data/state-v2.sqlite3` or the production service.
- No secrets in the repository, chat, logs or SQLite.
- Reader session stays dedicated; only the four publisher bot sessions are
  reused for sending, as runtime inputs from outside the repo.
- Back up the workbook before exporting over it.
- Live runs only after a reviewed dry-run and explicit approval.
