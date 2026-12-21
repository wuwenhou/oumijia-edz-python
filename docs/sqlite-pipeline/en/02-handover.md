# 02 — Operations handover

## 1. Components

- `edz_lite/` — the pipeline package (CLI `python -m edz_lite`), including
  `notify.py` (alert outbox + Bot API sender) and `control.py` (two-way
  `/pause` `/resume` `/scan` `/status`).
- `scripts/edz-lite-watchdog.py` + `scripts/systemd/edz-lite-watchdog.service`
  and `.timer` — stdlib host watchdog for container state and free disk.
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
| `EDZ_LITE_SLEEP_OPERATOR_PAUSE` | Entrypoint sleep seconds while `/pause` is active (default 5) |
| `EDZ_LITE_NOTIFY_INTERVAL` | `notify-daemon` poll interval seconds (default 15) |
| `EDZ_LITE_NOTIFY_ENABLED` | Enable operator alerts (default true) |
| `EDZ_LITE_NOTIFY_CHAT_ID` | Alert destination chat (default `-1004306762566`, “OUMIJIA EDZ Control”) |
| `EDZ_LITE_NOTIFY_TOKEN` | Bot token for alerts; falls back to `TG_SENDER_4_TOKEN`, then `TG_SENDER_1_TOKEN` |
| `EDZ_LITE_NOTIFY_SUMMARY_HOURS` | Periodic summary interval in hours (default 12) |
| `EDZ_LITE_NOTIFY_RETRY_THRESHOLD` | Alert `unit.retry_wait` from this attempt count (default 3) |
| `EDZ_LITE_NOTIFY_RETRY_COOLDOWN_S` | Minimum seconds between retry alerts for the same unit (default 3600) |
| `EDZ_LITE_NOTIFY_DISK_MIN_GB` | Low-disk alert threshold in GB (default 20) |
| `EDZ_LITE_NOTIFY_DISK_PATH` | Path checked for free space (default `EDZ_LITE_DATA`) |
| `EDZ_LITE_NOTIFY_MIN_INTERVAL` | Minimum seconds between info messages (default 300) |
| `EDZ_LITE_NOTIFY_MAX_PER_RUN` | Maximum notifications sent per dispatch pass (default 10) |
| `EDZ_LITE_NOTIFY_BACKLOG` | `1` = alert pre-existing `Errors` on first run (default 0 = set cursor only) |
| `EDZ_LITE_NOTIFY_MAX_ATTEMPTS` | Maximum send attempts before a notification is marked failed (default 5) |
| `EDZ_LITE_CONTROL_ENABLED` | Enable the two-way control bot (default true) |
| `EDZ_LITE_CONTROL_CHAT_ID` | Control chat (fallback: notify chat; default `-1004306762566`) |
| `EDZ_LITE_CONTROL_TOKEN` | Control bot token (fallback: notify token, `TG_SENDER_4_TOKEN`, `TG_SENDER_1_TOKEN`) |
| `EDZ_LITE_CONTROL_ADMIN_IDS` | Optional comma-separated extra admin user IDs; group admins/creator are verified with `getChatMember` |
| `EDZ_LITE_CONTROL_POLL_TIMEOUT` | Bot API long-poll timeout seconds (default 25) |
| `EDZ_LITE_LIBRARY_ENABLED` | Serve the private EDZ library API from `run` (default true) |
| `EDZ_LITE_LIBRARY_TOKEN` | Bearer token for Tool Oumijia (≥32 chars, never printed; unset = API disabled) |
| `EDZ_LITE_LIBRARY_HOST` / `EDZ_LITE_LIBRARY_PORT` | Loopback bind address/port (default `127.0.0.1:19475`; non-loopback is refused) |
| `EDZ_LITE_LIBRARY_MAX_DOWNLOADS` | Concurrent Telegram downloads for library jobs (default 2, range 1-4) |
| `EDZ_LITE_LIBRARY_JOB_HOURS` | Lifetime of a verified library download cache entry (default 24 h) |
| `EDZ_LITE_LIBRARY_DISK_RESERVE_GB` | Free-space reserve kept when downloading library files (default 5 GB) |
| `EDZ_LITE_LIBRARY_ALLOW_NON_LOOPBACK` | `1` allows binding `0.0.0.0` inside a container that publishes the port on host loopback only (default 0) |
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
python -m edz_lite check-senders                                 # verify reader + bots + destination + notify preflight, no sends
python -m edz_lite notifications --db <sqlite> [--state S] [--limit N]
python -m edz_lite notify-test --confirm                         # live test message to the control group
python -m edz_lite notify-startup --db <sqlite> [--boot-id ID]
python -m edz_lite notify-summary --db <sqlite> [--scheduled]
python -m edz_lite notify-dispatch --db <sqlite> [--limit N]
python -m edz_lite notify-daemon --db <sqlite> [--interval S] [--once]
python -m edz_lite control-bot --db <sqlite> [--once]
python -m edz_lite scan --db <sqlite> (--preview | --live) [--data-dir D]
python -m edz_lite run --db <sqlite> --data-dir D --live [--limit N]
                   [--retry-paused] [--max-attempts N]
                   [--backoff-base S] [--backoff-max S] [--send-delay S]
                   [--parallel-posts N]
                   [--caption-template T] [--sevenzip P] [--edzsplit P]
                   [--retry-wait-max S]   # keep serving through short retry waits
                   # serves the EDZ library API (Tool Oumijia) while it runs
                   # when EDZ_LITE_LIBRARY_TOKEN is set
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
`events`, `notifications`, `library_jobs`, `library_hashes`.

- `notifications(id, event_key UNIQUE, category, severity, unit_key, subject,
  body, state, attempts, next_attempt_at, last_error, created_at, updated_at,
  sent_at, sent_message_id)` — internal alert outbox (schema version 2).
  `state` is `pending/sending/sent/failed`; never exported to XLSX, never part
  of `downloads`/`uploads`/`errors`. Inspect with `python -m edz_lite
  notifications` or the `notifications` key of `status`.

- `duplicate_parts(id, unit_key, part_name, part_name_norm, source_file,
  size_bytes, matched_upload_stt, matched_message_id, detected_at)` — audit log
  of every part skipped because its name already exists in `Uploads`; UNIQUE
  `(unit_key, part_name_norm)`. It is queryable only, **not** exported to XLSX
  and **not** written into `Uploads`. Older duplicate parts
  (`output_parts.status='duplicate'`) are backfilled idempotently whenever the
  DB is opened read-write. Inspect with `python -m edz_lite duplicates`.
- `status` adds a `duplicate_parts` count (reported as 0 for an older DB
  without the table).

- `library_jobs(job_id TEXT PK, upload_stt, status, bytes_done, file_name,
  size_bytes, sha256, file_path, error, created_at, updated_at, expires_at)` —
  EDZ library download jobs for Tool Oumijia. `status` is
  `queued/downloading/ready/failed/cancelled`; the verified file is cached for
  `EDZ_LITE_LIBRARY_JOB_HOURS`. Internal only, never exported.
- `library_hashes(upload_stt PK, sha256, size_bytes, computed_at)` — SHA-256
  cache for `Uploads` rows. Telegram stores no content hash, so a hash is
  computed on the first verified library download (and pre-filled from
  `output_parts` when a part was posted by this pipeline). `status` reports the
  library job states and the cached hash count under `library`.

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
EDZ_LITE_SLEEP_OPERATOR_PAUSE=5
EDZ_LITE_NOTIFY_INTERVAL=15
# Alerts + two-way control (defaults work with Bot 4 token and the control group)
EDZ_LITE_NOTIFY_ENABLED=true
EDZ_LITE_NOTIFY_CHAT_ID=-1004306762566
EDZ_LITE_NOTIFY_TOKEN=
EDZ_LITE_NOTIFY_SUMMARY_HOURS=12
EDZ_LITE_NOTIFY_RETRY_THRESHOLD=3
EDZ_LITE_NOTIFY_RETRY_COOLDOWN_S=3600
EDZ_LITE_NOTIFY_DISK_MIN_GB=20
EDZ_LITE_NOTIFY_MIN_INTERVAL=300
EDZ_LITE_NOTIFY_MAX_PER_RUN=10
EDZ_LITE_NOTIFY_BACKLOG=0
EDZ_LITE_NOTIFY_MAX_ATTEMPTS=5
EDZ_LITE_NOTIFY_DISK_PATH=/data
EDZ_LITE_CONTROL_ENABLED=true
EDZ_LITE_CONTROL_CHAT_ID=-1004306762566
EDZ_LITE_CONTROL_TOKEN=
EDZ_LITE_CONTROL_ADMIN_IDS=
EDZ_LITE_CONTROL_POLL_TIMEOUT=25
```

Leaving `EDZ_LITE_NOTIFY_TOKEN` / `EDZ_LITE_CONTROL_TOKEN` blank reuses
`TG_SENDER_4_TOKEN` (then `TG_SENDER_1_TOKEN`). `.env.example` carries the same
edz_lite block with empty secrets.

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

The entrypoint (`scripts/edz-lite-entrypoint.sh`) first opens the DB once
(additive schema migration to version 2), starts `notify-daemon` and
`control-bot` in the background, enqueues the startup notification, then
loops: park while `control.paused=1` → monthly source scan when due (or
immediately when `/scan` set `control.scan_pending=1`) → `run --live
--send-delay "$EDZ_LITE_SEND_DELAY" --parallel-posts
"$EDZ_LITE_PARALLEL_POSTS"` → sleep. A `paused` unit makes the loop back off.
Helper/notification failures are logged and never stop the loop. Before
building a new image, tag the currently running one for rollback (e.g.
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

### 6.6 Alerts, two-way control and host watchdog

**What the operator receives** (Vietnamese, plain text, ≤3900 chars, control
group `-1004306762566`):

- critical: unit paused for manual review (`resolve-part` hint included),
  exhausted retries, unexpected unit error, low disk (repeated once per UTC
  day), container down/OOM, run crash.
- warning: `unit.retry_wait` once attempts reach `EDZ_LITE_NOTIFY_RETRY_THRESHOLD`
  (default 3), new `Errors` digest, container restart/recreation/missing,
  watchdog disk low.
- info: startup (once per boot id), periodic summary (default every 12 h;
  the first run only sets the baseline), disk/container recovery.

Events are deduplicated by `event_key` in `notifications`; info messages are
paced by `EDZ_LITE_NOTIFY_MIN_INTERVAL`. Failed sends stay in the outbox and
retry with backoff — a Telegram outage never blocks the pipeline.

**Two-way commands** (only in the control chat, only group
admins/creator verified by `getChatMember`, or IDs listed in
`EDZ_LITE_CONTROL_ADMIN_IDS`; everyone else is denied):

| Command | Effect |
| --- | --- |
| `/pause [reason]` | Sets `meta.control.paused=1`; the current unit finishes and the pipeline stops at the next unit boundary. Logs `control.pause`. |
| `/resume` | Clears the operator pause flag (`control.resume`). Unit-level `paused` units (error/max attempts) stay paused and still need `run --retry-paused` / `resolve-part`. |
| `/scan` | Sets every `scan_state.next_scan_at=now` and `meta.control.scan_pending=1` (`control.scan`); the runner yields at the next unit boundary, entrypoint scans, then resumes. |
| `/status` | Read-only summary: queue, posted/duplicate/errors counts, part statuses, operator pause, paused units, notification counts, last scan. |
| `/help`, `/start` | Command list. |

**Check configuration and send a test message**:

```bash
# Preflight (reader, 4 bots, destination, notify getMe/getChat/getChatMember, control summary)
docker run --rm --user 1000:1000 \
  --env-file /home/oumijia/edz-lite/edz-lite.env \
  -v /home/oumijia/edz-lite/data:/data \
  --entrypoint python oumijia/edz-lite:dev -m edz_lite check-senders

# Live test message (requires --confirm; sends one [TEST] message)
docker exec edz-lite python -m edz_lite notify-test --confirm

# Inspect the outbox and control section
docker exec edz-lite python -m edz_lite status --db /data/control.sqlite3
docker exec edz-lite python -m edz_lite notifications --db /data/control.sqlite3 --limit 20
```

**Host watchdog** (`scripts/edz-lite-watchdog.py`, stdlib only, runs outside
the container):

```bash
# Dry-run: inspect container + disk, print JSON, no send and no state write
/usr/bin/python3 /home/oumijia/edz-lite/repo/scripts/edz-lite-watchdog.py --dry-run

# Install the 60-second timer from the repo templates
sudo cp /home/oumijia/edz-lite/repo/scripts/systemd/edz-lite-watchdog.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now edz-lite-watchdog.timer
systemctl list-timers edz-lite-watchdog.timer --no-pager
journalctl -u edz-lite-watchdog.service -n 20 --no-pager
```

The watchdog reads the token/chat/threshold from
`/home/oumijia/edz-lite/edz-lite.env` (never prints them) and keeps its JSON
state + retrying alert outbox in `/home/oumijia/edz-lite/watchdog-state.json`
(mode 600, next to the env file). It alerts when container `edz-lite` stops or
is OOM-killed, when `RestartCount`, `StartedAt` or the container ID changes,
when the container is missing, when free space on `/home/oumijia/edz-lite/data`
drops below `EDZ_LITE_NOTIFY_DISK_MIN_GB` (daily reminder), and on recovery.

### 6.7 EDZ library API for Tool Oumijia ("Kho EDZ")

`run` also serves a private read-only library API for the Tool Oumijia EPLAN
add-in when `EDZ_LITE_LIBRARY_TOKEN` is set. It searches the public `Uploads`
table and downloads the exact destination message through the reader session.
It lives inside the `run` process, so it is only reachable while the pipeline is
running.

- Bind: loopback only (`127.0.0.1:19475` by default). Reach it from Windows
  through an SSH tunnel (Bitvise `stnlc`) or Tailscale Serve; never a public
  listener. In Docker the API listens on `0.0.0.0` inside the container
  (`EDZ_LITE_LIBRARY_ALLOW_NON_LOOPBACK=1`) and the container is started
  with a host-loopback publish only: `-p 127.0.0.1:19475:19475`; never
  publish `0.0.0.0:19475`.
- Auth: `Authorization: Bearer <EDZ_LITE_LIBRARY_TOKEN>` on every request.
- Endpoints: `GET /api/v1/health`, `GET /api/v1/edz?q=&brand=&limit=&offset=`,
  `GET /api/v1/edz/<artifact_id>`, `POST /api/v1/downloads`
  (`{"artifact_id":"u<STT>"}` or a known `sha256`),
  `GET /api/v1/downloads/<job_id>`, `GET /api/v1/downloads/<job_id>/content`
  (HTTP Range), `DELETE /api/v1/downloads/<job_id>`.
- Artifact identity is `u<Uploads.STT>`. Telegram stores no content hash, so
  the catalogue SHA is empty until the first verified download; the server
  computes it, checks the size (and the cached hash when present) and the
  Windows client verifies size + SHA-256 again before saving.

Windows side: Tool Oumijia "Kho EDZ" stores its connection in
`%APPDATA%\Tool Oumijia\library-api\` as `base-url.txt` (plain URL) and
`token.dpapi` (DPAPI CurrentUser). Enter `http://127.0.0.1:19475` and the token
once in "Kết nối"; the token is never stored in plain text.

Tunnel (Windows, existing Bitvise key). The server is reached through the
existing stunnel bridge `127.0.0.1:2222` (opentunnel.xyz); the direct LAN
address `192.168.1.4` may be unreachable from the Wi-Fi client:

```powershell
& 'C:\Program Files (x86)\Bitvise SSH Client\stnlc.exe' `
  -host=127.0.0.1 -port=2222 -user=oumijia -pk=g1 `
  -hostKeyFp=ED25519,SHA256:dYw5TIlhvFdOxu28McdA+Sm3mVUUXHFl9XdsGq27vWQ `
  -c2s=127.0.0.1,19475,127.0.0.1,19475 -unat
```

The helper `%APPDATA%\Tool Oumijia\tunnel\start-tunnel.cmd` runs exactly this.
Quick check from Windows:

```powershell
Invoke-RestMethod http://127.0.0.1:19475/api/v1/health `
  -Headers @{ Authorization = "Bearer <token>" }
```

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

### Operator pause / forced scan / watchdog alert

- `/pause` is cooperative: let the current unit finish. While
  `meta.control.paused=1` the entrypoint parks; `/resume` clears only that
  flag. A `paused` unit still blocks the queue and must be handled with
  `resolve-part` or `run --retry-paused`.
- `/scan` only sets cursors due and a pending flag; it takes effect at the next
  unit boundary. The entrypoint runs `scan --live` first, then `run`.
- If the control group reports the `edz-lite` container down or the disk low,
  check `docker ps -a`, `docker logs --tail 100 edz-lite`,
  `journalctl -u edz-lite-watchdog.service -n 20`, and the JSON state file;
  the watchdog retries undelivered alerts on later ticks.

### Kho EDZ (Tool Oumijia) cannot connect

- Confirm a `run` process is active (`docker ps`, `docker logs --tail 50
  edz-lite`; the container prints `{"library_api": ...}` at run start when
  configured) and that the tunnel is running.
- `EDZ_LITE_LIBRARY_TOKEN` must be in the container environment (≥32 chars);
  without it the API does not start.
- Test `http://127.0.0.1:19475/api/v1/health` from Windows with the bearer
  token: `401` = wrong token, connection refused = tunnel or API down.
- A failed library download never affects the pipeline; job errors are stored
  in `library_jobs.error` and `status` shows the library job counts.

## 8. Never do

- Never modify/delete `/data/state-v2.sqlite3` or the production service.
- Never delete Telegram messages.
- Never commit `.env`, sessions, tokens, DBs, EDZ/7z samples or logs.
- Never run live without approval; the reader never uses a production user
  session; production bots are used only for sending as described in D11.
- Never write duplicate parts into `Uploads` or an XLSX sheet; use
  `duplicate_parts` only.
- Never hand-edit old `Downloads` rows in the DB (append via scan only).
- Never put bot tokens, API hashes or session paths into the repo, logs,
  SQLite, or notification/control messages; the notifier redacts them and
  `notifications`/`events`/`meta` store no secrets.
- Never expose the EDZ library API on a public or LAN interface; keep it on
  loopback behind a tunnel and never paste its token into chat, issues or logs.
