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
| `EDZ_LITE_SEND_DELAY` | Per-lane pause between sends (entrypoint default: 0.5 s) |
| `EDZ_LITE_PARALLEL_POSTS` | Concurrent send lanes per unit (default 4, capped by sender count) |
| `EDZ_LITE_SLEEP_IDLE` / `EDZ_LITE_SLEEP_ERROR` | Entrypoint sleep seconds when idle / on error or a `paused` unit |
| `TG_API_ID` / `TG_API_HASH` | Telethon credentials for the reader (live only, never printed) |
| `TG_SESSION` | Dedicated user Telethon session for the reader (downloads, scans, destination lookups) |
| `TG_SENDER_COUNT` | Number of sender bots (0 or unset = sequential posting with the reader as before) |
| `TG_SENDER_<n>_SESSION` | Session path of sender bot `n` (e.g. `/data/senders/publisher-v2-1.session`) |
| `TG_SENDER_<n>_TOKEN` | Bot token of sender bot `n` (used with `bot.start(bot_token=...)`) |
| `TG_SENDER_API_ID` / `TG_SENDER_API_HASH` | Optional API ID/hash for sender bots; falls back to `TG_API_ID`/`TG_API_HASH` |

Never put secrets in the repository, logs or SQLite. The reader always uses a
dedicated session; the only approved exception is reusing the four production
publisher bots as the sender pool (send only, never download or scan).

## 4. CLI reference

```text
python -m edz_lite import --xlsx <file> --db <sqlite>            # new DB only
python -m edz_lite export --db <sqlite> --out <xlsx> [--overwrite]
python -m edz_lite reconcile --db <sqlite> --xlsx <file>          # rc=1 on mismatch
python -m edz_lite plan --db <sqlite>
python -m edz_lite preview --db <sqlite> [--limit N]
python -m edz_lite status --db <sqlite>
python -m edz_lite duplicates --db <sqlite> [--unit UNIT_KEY] [--limit N]
python -m edz_lite check-tools [--sevenzip P] [--edzsplit P]
python -m edz_lite check-senders                                 # verify reader + bots + destination, no sends
python -m edz_lite scan --db <sqlite> (--preview | --live) [--data-dir D]
python -m edz_lite run --db <sqlite> --data-dir D --live [--limit N]
                   [--retry-paused] [--max-attempts N]
                   [--backoff-base S] [--backoff-max S] [--send-delay S]
                   [--parallel-posts N]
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

Internal tables: `meta`, `upload_keys`, `duplicate_parts`, `units`,
`unit_members`, `origin_items`, `output_parts`, `error_links`, `scan_state`,
`events`.

- `duplicate_parts(id, unit_key, part_name, part_name_norm, source_file,
  size_bytes, matched_upload_stt, matched_message_id, detected_at)` — audit log
  of every part skipped because its name already exists in `Uploads`; UNIQUE
  `(unit_key, part_name_norm)`. It is queryable only, **not** exported to XLSX
  and **not** written into `Uploads`. Older duplicate parts
  (`output_parts.status='duplicate'`) are backfilled idempotently whenever the
  DB is opened read-write. Inspect with `python -m edz_lite duplicates`.
- `status` adds a `duplicate_parts` count (reported as 0 for an older DB
  without the table).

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
2. The reader uses a **dedicated** Telethon user session, logged in via
   `login-live` (never the production user session). The four production
   publisher bots may be reused as the sender pool (send only) when
   `TG_SENDER_*` is configured.
3. `python -m edz_lite check-senders` returns `ok=true` (reader, every sender
   bot and the destination channel all see each other; the command sends
   nothing).
4. Caption confirmed (default `{file_name}`).

Start small:

```bash
python -m edz_lite run --db "$DB" --data-dir /home/oumijia/edz-lite/data \
    --live --limit 10 --parallel-posts 4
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
TG_SENDER_COUNT=4
TG_SENDER_1_SESSION=/data/senders/publisher-v2-1.session
TG_SENDER_1_TOKEN=...
TG_SENDER_2_SESSION=/data/senders/publisher-v2-2.session
TG_SENDER_2_TOKEN=...
TG_SENDER_3_SESSION=/data/senders/publisher-v2-3.session
TG_SENDER_3_TOKEN=...
TG_SENDER_4_SESSION=/data/senders/publisher-v2-4.session
TG_SENDER_4_TOKEN=...
EDZ_LITE_DB=/data/control.sqlite3
EDZ_LITE_DATA=/data
EDZ_LITE_7Z=/tools/p7zip/7z
EDZ_LITE_EDZSPLIT=/tools/bin/edzsplit
EDZ_LITE_SEND_DELAY=0.5
EDZ_LITE_PARALLEL_POSTS=4
```

Put the four bot session files in `/home/oumijia/edz-lite/data/senders/`
(directory mode 700, files mode 600, owner `1000:1000`, mounted at
`/data/senders`). Never copy sessions or tokens into the repo or the image.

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

Verify the reader, the four bots and the destination before running (one-off
container, sends nothing):

```bash
docker run --rm --user 1000:1000 \
  --env-file /home/oumijia/edz-lite/edz-lite.env \
  -v /home/oumijia/edz-lite/data:/data \
  --entrypoint python oumijia/edz-lite:dev -m edz_lite check-senders
```

The entrypoint (`scripts/edz-lite-entrypoint.sh`) loops: monthly source scan
when due → `run --live --send-delay "$EDZ_LITE_SEND_DELAY" --parallel-posts
"$EDZ_LITE_PARALLEL_POSTS"` → sleep. A `paused` unit makes the loop back off.
Before building a new image, tag the currently running one for rollback (e.g.
`oumijia/edz-lite:rollback-<commit>-<date>`) so the previous container can be
recreated if needed.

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

With 4-lane parallel posting, if one part hits a transient error (FloodWait,
timeout, network), the main thread stops submitting new parts, waits for all
in-flight sends to finish and records their outcomes, resets only the cleanly
failed part to `ready`, and only then pauses the unit. An ambiguous send is
looked up on the destination first; if not found it stays `posting` and waits
for `resolve-part` as below. Quick inspection of `posting`/`ready` parts and
recorded duplicates:

```bash
python -m edz_lite status --db "$DB"
python -m edz_lite duplicates --db "$DB" --unit "<unit_key>" --limit 20
```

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
- Never commit `.env`, sessions, tokens, DBs, EDZ/7z samples or logs.
- Never run live without approval; the reader never uses a production user
  session; production bots are used only for sending as described in D11.
- Never write duplicate parts into `Uploads` or an XLSX sheet; use
  `duplicate_parts` only.
- Never hand-edit old `Downloads` rows in the DB (append via scan only).
