# 02 — Operations handover

## 1. Components

- `edz_lite/` — the pipeline package (CLI `python -m edz_lite`).
- `tests/` — the `edz_lite` test suite (own file names, does not touch the
  legacy `edzbot` suite).
- `edzbot/` — legacy code, **not modified** by this work.

## 2. Environment setup

Requires Python 3.12+, SQLite 3.45+, `7z` (p7zip), `edzsplit`, `openpyxl`,
`pytest`, and `telethon` only for live runs.

On the current server:

```bash
cd /home/oumijia/edz-lite/repo
/home/oumijia/edz-lite/venv/bin/python -m pip install -r requirements.txt
/home/oumijia/edz-lite/venv/bin/python -m pip install openpyxl pytest
```

Tool binaries:

```bash
export EDZ_LITE_7Z=/home/oumijia/edz-lite/vendor/p7zip/7z
export EDZ_LITE_EDZSPLIT=/home/oumijia/edz-lite/bin/edzsplit
```

## 3. Environment variables

| Variable | Meaning |
| --- | --- |
| `EDZ_LITE_DB` | Default SQLite path (instead of `--db`) |
| `EDZ_LITE_DATA` | Default data directory (instead of `--data-dir`) |
| `EDZ_LITE_7Z` | `7z` path |
| `EDZ_LITE_EDZSPLIT` | `edzsplit` path |
| `TG_API_ID` / `TG_API_HASH` | Telethon credentials (live only, never printed) |
| `TG_SESSION` | Dedicated Telethon session for the pipeline |

Never put secrets in the repository, logs or SQLite.

## 4. CLI reference

```text
python -m edz_lite import --xlsx <file> --db <sqlite>            # new DB only
python -m edz_lite export --db <sqlite> --out <xlsx> [--overwrite]
python -m edz_lite reconcile --db <sqlite> --xlsx <file>          # rc=1 on mismatch
python -m edz_lite plan --db <sqlite>
python -m edz_lite preview --db <sqlite> [--limit N]
python -m edz_lite status --db <sqlite>
python -m edz_lite check-tools [--sevenzip P] [--edzsplit P]
python -m edz_lite scan --db <sqlite> (--preview | --live) [--data-dir D]
python -m edz_lite run --db <sqlite> --data-dir D --live [--limit N]
                   [--retry-paused] [--max-attempts N]
                   [--backoff-base S] [--backoff-max S] [--send-delay S]
                   [--caption-template T] [--sevenzip P] [--edzsplit P]
python -m edz_lite resolve-part --db <sqlite> --data-dir D \
                   --part-id N --action (posted|retry) [--message-id M]
python -m edz_lite login-live --session <path> --confirm [--overwrite]
```

Every command prints JSON to stdout for easy logging and reconciliation.

## 5. SQLite structure

Public tables (exported to XLSX with the original column order):

- `downloads` (primary key `(chat_id, message_id)`, `stt` UNIQUE)
- `uploads` (primary key `stt`; `(chat_id, message_id)` UNIQUE)
- `errors` (primary key `stt`)

Internal tables: `meta`, `upload_keys`, `units`, `unit_members`,
`origin_items`, `output_parts`, `error_links`, `scan_state`, `events`.

Writes always run inside `BEGIN IMMEDIATE`; the DB uses WAL +
`synchronous=FULL`.

## 6. Runbook

### 6.1 First data load (Phase 0/1)

```bash
export EDZ_LITE_7Z=/home/oumijia/edz-lite/vendor/p7zip/7z
export EDZ_LITE_EDZSPLIT=/home/oumijia/edz-lite/bin/edzsplit
DB=/home/oumijia/edz-lite/data/control.sqlite3
SRC=/home/oumijia/edz-lite/data/SQ_Lite_EDZ_2026-12-19.xlsx

python -m edz_lite check-tools
python -m edz_lite import --xlsx "$SRC" --db "$DB"
python -m edz_lite reconcile --db "$DB" --xlsx "$SRC"     # must be ok=true
python -m edz_lite export --db "$DB" --out /tmp/roundtrip.xlsx
python -m edz_lite reconcile --db "$DB" --xlsx /tmp/roundtrip.xlsx
```

`import` refuses to overwrite a non-empty DB. To reload: back it up and delete
it manually.

### 6.2 Plan and preview (Phase 2)

```bash
python -m edz_lite plan --db "$DB"
python -m edz_lite preview --db "$DB" --limit 10
python -m edz_lite status --db "$DB"
```

Expected: 14,827 units; 14,775 pending; 49 `Khác` + 3 oversized sets skipped;
first unit is STT 1 `B&R Industrial Automation.7z`.

### 6.3 Live run (Phase 3, only after approval)

Mandatory conditions:

1. Dry-run reviewed and approved by the project owner.
2. A **dedicated** Telethon session, logged in via `login-live` (never the
   production session).
3. Caption confirmed (default `{file_name}`).

Start small:

```bash
python -m edz_lite run --db "$DB" --data-dir /home/oumijia/edz-lite/data \
    --live --limit 10
python -m edz_lite status --db "$DB"
```

Then raise the limit gradually. Stop when `stop_reason` is `retry_wait`,
`unit_paused` or `paused`; handle it as described in section 7.

### 6.4 Report export

```bash
python -m edz_lite export --db "$DB" --out <workbook.xlsx> --overwrite
```

Always back up the target workbook before overwriting it.

### 6.5 Running in Docker on production

The image is built from `Dockerfile.edz-lite` (no secrets or tool binaries inside):

```bash
cd /home/oumijia/edz-lite/repo
docker build -f Dockerfile.edz-lite -t oumijia/edz-lite:dev .
```

Runtime env file (mode 600, outside the repo):
`/home/oumijia/edz-lite/edz-lite.env`

```text
TG_API_ID=...
TG_API_HASH=...
TG_SESSION=/data/pipeline.session
EDZ_LITE_DB=/data/control.sqlite3
EDZ_LITE_DATA=/data
EDZ_LITE_7Z=/tools/p7zip/7z
EDZ_LITE_EDZSPLIT=/tools/bin/edzsplit
EDZ_LITE_SEND_DELAY=0.5
```

Run the container:

```bash
docker run -d --name edz-lite --restart unless-stopped \
  --env-file /home/oumijia/edz-lite/edz-lite.env \
  --user "$(id -u):$(id -g)" \
  -v /home/oumijia/edz-lite/data:/data \
  -v /home/oumijia/edz-lite/bin:/tools/bin:ro \
  -v /home/oumijia/edz-lite/vendor/p7zip:/tools/p7zip:ro \
  oumijia/edz-lite:dev
```

The entrypoint (`scripts/edz-lite-entrypoint.sh`) loops: monthly source scan
when due → `run --live` → sleep. A `paused` unit makes the loop back off.

Switchover: stop the old container but **keep it** for rollback.

```bash
docker stop edz-v2-production
docker update --restart=no edz-v2-production
# rollback:
docker update --restart=unless-stopped edz-v2-production && docker start edz-v2-production
docker stop edz-lite
```

Never run both pipelines at once: they post to the same destination channel.

## 7. Incidents and recovery

| `stop_reason` | Meaning | Action |
| --- | --- | --- |
| `queue_empty` | Nothing left | Nothing to do |
| `limit_reached` | `--limit` reached | Continue if desired |
| `retry_wait` | Unit waiting for backoff | Re-run after `next_attempt_at` |
| `paused` | `max_attempts` exhausted or unexpected error | Inspect `last_error`; `run --retry-paused` |
| `unit_paused` | A paused unit blocks the queue | Same as above |

### Part stuck in `posting`

When a send is ambiguous and the filename is not visible on the destination,
the pipeline stops and waits. The operator checks the destination channel,
then:

```bash
# The message really exists on the destination (fill in the message id):
python -m edz_lite resolve-part --db "$DB" --data-dir /home/oumijia/edz-lite/data \
    --part-id <id> --action posted --message-id <message_id>

# Confirmed absent from the destination:
python -m edz_lite resolve-part --db "$DB" --data-dir /home/oumijia/edz-lite/data \
    --part-id <id> --action retry
```

## 8. Never do

- Never modify/delete `/data/state-v2.sqlite3` or the production service.
- Never delete Telegram messages.
- Never commit `.env`, sessions, DBs, EDZ/7z samples or logs.
- Never run live without approval; never reuse the production session.
- Never hand-edit old `Downloads` rows in the DB (append via scan only).
