# 01 — Progress

Updated: 2026-12-21 (server time).

Draft PR: [#16](https://github.com/wuwenhou/oumijia-edz-python/pull/16)
(branch `feat/sqlite-control-pipeline`, merge only after owner approval).

## Overall status

| Item | Status |
| --- | --- |
| `edz_lite` source | Complete, runs on the server |
| `edz_lite` test suite | 178 passed, 8 skipped locally; whole repo on the server: 294 passed, 1 skipped (1 pre-existing legacy failure) |
| Legacy `edzbot` tests | No regression; 1 pre-existing failure (see below) |
| Phase 0: import / reconcile / export / plan / preview / status | Done on real data |
| Live Telegram run | `row:1` (1,008 parts) and `row:2` (161 duplicate parts) done; container `edz-lite` running on production with 4 parallel sender bots; `duplicate_parts` backfilled with 500 rows |

## Completed

### Environment (server)

- Ubuntu, Python 3.12.3, SQLite 3.45.1, git 2.43, `gh` logged in.
- Clean repo `/home/oumijia/edz-lite/repo` on branch `feat/sqlite-control-pipeline`.
- venv `/home/oumijia/edz-lite/venv`: openpyxl 3.1.5, pytest 9.2.0,
  telethon 1.46.0 (only to run the legacy test suite).
- Tools: `/home/oumijia/edz-lite/bin/edzsplit`, `/home/oumijia/edz-lite/vendor/p7zip/{7z,7z.so}`.

### Source-data profiling (read-only)

Workbook `SQ_Lite_EDZ_2026-12-19.xlsx`
(SHA-256 `a436bed70ff05f7cacbdb3f6d38e13ad58e7698dc00dfb0a8ebdcd148bad0131`):

- Downloads: 15,247 rows, STT 1..15,248 (21 missing), kinds: EDZ 14,472,
  multipart 7z 445, single 7z 281, other 49.
- 25 complete contiguous multipart sets 001..N; 276 duplicate-name groups
  (552 rows); 5,769 rows (5,547 unique names) already in Uploads.
- Uploads: 396,710 rows, all destination chat `-1004349174061`; 6,761
  normalized collision groups (exact duplicates); no case/Unicode variants;
  62,891 NULL notes; 4 legacy status values.
- Highest Message ID per chat in Downloads:
  `-1004306762566` 4054, `-1002332717534` 14056, `-1001188194766` 1993.

### Code and tests

- `edz_lite/` package: `constants`, `names`, `db`, `excel`, `tools`,
  `planner`, `transport`, `telethon_transport`, `sender_pool`, `scanner`,
  `processor`, `notify`, `control`, `cli`, `__main__`.
- Tests: `test_names`, `test_db_schema`, `test_excel_roundtrip`,
  `test_planner`, `test_processor`, `test_sender_pool`, `test_scanner`,
  `test_tools`, `test_tools_integration`, `test_notify`, `test_control`,
  `test_watchdog`, `test_cli`, fixture `synthetic-two-parts.b64` (a synthetic
  two-part EDZ produced by `edzsplit selftest`, stored as base64 because the
  selftest temp directory is deleted).

### Phase 0 — dry run on real data (2026-12-19)

DB: `/home/oumijia/edz-lite/data/control.sqlite3`.

- `check-tools`: 7z OK, edzsplit OK (rc=0).
- `import`: 15,247 Downloads, 396,710 Uploads, 0 Errors;
  `upload_keys`: 389,941 distinct names from 396,710 rows.
- `reconcile` against the source workbook: `ok=true`, 0 mismatches on all 3 sheets.
- `export` (2 min 47 s), then `reconcile` of the export: `ok=true`, 0 mismatches.
- `plan`: 14,827 units = 14,775 pending + 52 skipped
  (49 `unsupported_kind` + 3 `oversized_set`); multipart: 22 run + 3 skipped;
  single 7z 281; EDZ 14,472.
- `preview`: first unit `row:1` = STT 1 `B&R Industrial Automation.7z`
  (183,315,398 bytes, Message ID 1753, chat `-1001188194766`), then STT 2, 3, 4…
  in exact Downloads order.
- `status`: `max_stt` downloads 15,248; `scan_state` seeded with the 3 chat
  cursors (4054 / 14056 / 1993), `due=true` because no scan ran yet.

### Live trial run (2026-12-19)

- 15:24–17:44, `run --live --limit 10` on the production server (production paused).
- `row:1` (`B&R Industrial Automation.7z`): **done** — 1,008 parts posted,
  339 duplicates skipped, 0 errors.
- `row:2` (`Bachmann Electronic.7z`): `retry_wait` — downloading message 1945
  hit a Telegram timeout 6 times (transient, no `Errors` row).
- `Uploads` 396,710 → 397,718; `Errors` = 0; no part stuck in `posting`.

### Docker switchover (2026-12-20)

- Image `oumijia/edz-lite:dev`; container `edz-lite` (`--restart unless-stopped`).
- Old production container `edz-v2-production` **stopped but kept** for rollback
  (`--restart=no`).
- First source scan inside the container: +20 new rows (all `Khác`) → 14,847
  units, 72 skipped.
- Open follow-ups: throughput (~2 h/unit at a 3 s send delay, now addressed by
  the 0.5 s delay and 4 parallel sender bots), duplicate risk against production
  posts made after the workbook snapshot, no disk-space guard yet.

### Duplicate audit in SQLite + 4 parallel sender bots (2026-12-20)

- `duplicate_parts`: internal table added with idempotent backfill from
  `output_parts.status='duplicate'` whenever the DB is opened read-write. On
  the live DB it created exactly **500 rows** (`row:1`: 339, `row:2`: 161),
  100% resolved to `matched_upload_stt` + `matched_message_id`; nothing added
  to `Uploads` (still 397,718) or `Errors` (still 0), no new XLSX sheet. The
  `duplicates` command and the `duplicate_parts` key in `status` work on the
  live DB.
- 4-bot sender pool: copied `publisher-v2-1..4.session` from
  `/opt/oumijia/edz/data/` to `/home/oumijia/edz-lite/data/senders/` (dir 700,
  files 600, owner `1000:1000`, SHA-256 verified); added `TG_SENDER_COUNT=4` +
  `TG_SENDER_<n>_SESSION/TOKEN` to `/home/oumijia/edz-lite/edz-lite.env` (mode
  600, backup `.bak-20261220`; `TG_API_ID/HASH` equals production
  `API_ID_1/HASH_1`).
- Server tests: `123 passed, 8 skipped` (the edz_lite test files); whole repo
  232 passed with only the pre-existing legacy failure left.
- Build: tagged the old image `oumijia/edz-lite:rollback-bffee15-20261220`,
  rebuilt `oumijia/edz-lite:dev`.
- Stopped the old container at 02:43 UTC (no `posting` rows), ran one-off
  `check-senders`: `ok=true` — the reader (`omegaxz`) and all 4 bots
  (`OUMIJIA_EDZ_01_bot`, `OUMIJIA_EDZ_03_bot`, `OUMIJIA_EDZ_02_bot`,
  `OUMIJIA_EDZ_Control_bot`) see the destination `Eplan EDZ Data Portal`;
  nothing was sent.
- Recreated the `edz-lite` container (new image, same mounts/env,
  `--restart unless-stopped`): log `run start (parallel_posts=4 send_delay=0.5)`;
  `row:3` (`Balluff IEC+NFPA.7z`, 1,778,963,654 bytes ≈ 1.78 GB) was picked up
  again (attempt 2) at 02:44 UTC and restarted its download from scratch
  (~0.6 MB/s, roughly 45 minutes expected).

### Interleaved extract → split → post per origin (2026-12-20)

- Reviewed legacy `edz-v2-production` (v23) and adopted its durable per-output
  registration / independent publisher idea: `edz-lite` now handles one origin
  at a time — extract just that nested EDZ (or use the direct EDZ) →
  inspect/split (`edzsplit split --jobs 1`) → verify and record `output_parts`
  → post as soon as enough `ready` parts fill the sender lanes (or after the
  last origin) → delete posted/duplicate/failed part files and the extracted
  EDZ copy before moving to the next EDZ. The top-level source stays until the
  unit finishes. `content_done=1` is written right after the last origin,
  before the final posting batch, so a send retry never re-downloads the source
  or re-tests the 7z.
- New tests: with one lane the event order is extract → post → extract → post;
  a FloodWait retry does not re-extract finished origins and creates no
  `Errors` row.
- Server tests: `134 passed, 1 skipped` (the `edz_lite` test files with
  `EDZ_LITE_7Z`/`EDZ_LITE_EDZSPLIT` set); whole repo `241 passed, 1 skipped`
  with only the pre-existing legacy failure left.
- Reviewed but not adopted yet (candidates for a later pass, see D17):
  per-part splitting via `--from-file` to cut peak disk further inside one
  multi-part EDZ; disk-headroom admission before extract; persistent FloodWait
  cooldown; fail-closed destination reconciliation by SHA-256 caption + size;
  scheduled delay/rate policy.
- Note: the running container is still the image built at 02:43 UTC (4 lanes,
  without interleaved processing); `row:3` is still processing. Rebuild the
  image and recreate the container after `row:3` finishes to deploy the new
  behaviour.

### Operator notifications, two-way control, host watchdog (2026-12-20)

- `edz_lite/notify.py`: internal SQLite outbox (`notifications` table,
  `SCHEMA_VERSION=2`) + stdlib Bot API sender (plain text, ≤3900 chars, secret
  redaction). Producers: pause/manual-review, exhausted, unexpected error,
  retry at threshold, new-`Errors` digest with cursor, disk low/recovered,
  startup per boot id, periodic summary (first call sets the baseline), run
  crash. Retry with backoff, permanent 4xx fail immediately, stale `sending`
  rows reset, info messages paced, `tick()` isolates every producer.
- `edz_lite/control.py`: two-way `control-bot` for the control group “OUMIJIA
  EDZ Control” (`-1004306762566`, token fallback `EDZ_LITE_CONTROL_TOKEN` →
  notify token → Bot 4 → Bot 1): `/pause [reason]`, `/resume`, `/scan`,
  `/status`, `/help`/`/start`. Admin/creator verification via `getChatMember`
  (fail closed, 60 s cache) or `EDZ_LITE_CONTROL_ADMIN_IDS`; anonymous group
  admin accepted; update offset persisted in meta; non-admins get a denial
  reply; other chats, bots and commands targeted at another bot are ignored.
- Pipeline hook: `PipelineConfig.pause_check` consulted at run start and at
  every unit boundary; stops with `operator_pause` or `scan_due` only after the
  current unit finishes; exceptions swallowed; `/resume` never unpauses a
  unit-level error pause.
- Entrypoint: additive schema init, background `notify-daemon` + `control-bot`,
  startup notification, parking loop while `control.paused=1`, immediate scan
  when `/scan` set `control.scan_pending=1`.
- CLI: `notifications`, `notify-test --confirm`, `notify-startup`,
  `notify-summary`, `notify-dispatch`, `notify-daemon`, `control-bot`; `status`
  adds `notifications`, `control` and `recent_notifications`; `check-senders`
  adds a notify preflight (`getMe`/`getChat`/`getChatMember` admin warning, no
  message sent).
- Host watchdog `scripts/edz-lite-watchdog.py` (stdlib only) + templates
  `scripts/systemd/edz-lite-watchdog.service` and `.timer` (every 60 s):
  container down/OOM (daily reminder), RestartCount/StartedAt/container-ID
  change, missing container, disk below threshold (default 20 GB, daily
  reminder), recovery. JSON state + retrying outbox in
  `/home/oumijia/edz-lite/watchdog-state.json`; `--dry-run` neither saves nor
  sends.
- Tests: new `tests/test_notify.py`, `tests/test_control.py`,
  `tests/test_watchdog.py`; extended `test_db_schema.py` (schema v2 + outbox
  table), `test_cli.py` (new commands/status), `test_processor.py`
  (`pause_check` at start/between units, exceptions swallowed).
- Server tests: `178 passed, 1 skipped` (the `edz_lite` files); whole repo
  `287 passed, 1 skipped` with only the pre-existing legacy failure left.
  Local tests (without tool binaries): `171 passed, 8 skipped`.
- Not deployed yet: the running container is still the 02:43 UTC image; the new
  `EDZ_LITE_NOTIFY_*` / `EDZ_LITE_CONTROL_*` keys are not in
  `/home/oumijia/edz-lite/edz-lite.env` yet; the watchdog timer is not
  installed yet. Deploy after `row:3` finishes (see next steps).

### EDZ library API for Tool Oumijia (2026-12-20)

- `edz_lite/library.py`: private loopback bearer-token HTTP API served by
  `run` (search over the public `Uploads` table, download jobs from the
  destination channel through the reader session, HTTP Range content
  serving, SHA-256 computed on the first verified download and cached).
- Internal `library_jobs` / `library_hashes` tables (`SCHEMA_VERSION=3`);
  the three public tables, XLSX export and row history are untouched.
- Artifact identity is `u<Uploads.STT>` because Telegram stores no content
  hash; the Windows client in Tool Oumijia was updated to send
  `artifact_id` and to verify the server-computed size + SHA-256.
- Tests: `tests/test_library.py` (7 new) plus the existing suite; a
  cross-language integration test on Windows (the real C# client against
  this API with a fake transport) passed 12/12 checks.
- Committed and pushed as `e281c75` on `feat/sqlite-control-pipeline`.
- Tool Oumijia add-in built for the EPLAN 2022 API (0 warnings / 0 errors),
  `EdzUiSmoke` passed, the add-in was installed on the EPLAN Electric P8
  2022.0.3 machine and `OumijiaSelfTest` passed.

### Production deploy of notifications, control and library API (2026-12-20)

- Container recreated at 06:08 UTC from `oumijia/edz-lite:dev` built on this
  branch (rebuilt at 06:17 with the FloodWait/retry-wait fix), publishing
  `127.0.0.1:19475` for the library API; the previous image stays tagged
  `oumijia/edz-lite:rollback-8744230-20261220`.
- Startup/retry alerts delivered to the control group (`notify-test
  --confirm` message 5154), control bot polling, and
  `edz-lite-watchdog.timer` enabled with a clean dry-run.
- Live Kho EDZ check through the SSH tunnel: health, search, verified download
  of `BAL.BCC0CPR.edz` (117,395 bytes; server-computed SHA-256 re-checked on
  Windows), cached hash exposed afterwards.
- `row:3` resumed mid-unit and posts interleaved: 4 lanes busy, 124 posted at
  06:18 UTC, 0 errors.

### Server check after the nightly run (2026-12-21)

- Server reached through the existing stunnel bridge `127.0.0.1:2222` (the
  direct LAN address `192.168.1.4` was unreachable from the Wi-Fi client);
  container `edz-lite` up 21 h, 0 restarts, 0 OOM, 204 GB free.
- `row:3` completed: 3,534 posted + 634 duplicates (4,168 parts) with 40
  attempts (FloodWait; D20 kept the unit alive). `row:4`-`row:8` done;
  `row:9` in progress (22,742 origins, almost all duplicates). `Uploads`
  405,603, `Errors` 0.
- `%APPDATA%\Tool Oumijia\tunnel\start-tunnel.cmd` now targets
  `-host=127.0.0.1 -port=2222` (stunnel); the Kho EDZ live check passed again
  end to end (health, search, verified download of `BAL.BCC0CPR.edz`, cached
  SHA-256 exposed).
- Retry alert spam fixed (D21): 37 alerts for `row:3` -> one per unit per hour
  (`EDZ_LITE_NOTIFY_RETRY_COOLDOWN_S`, default 3600 s).
- Watchdog timer active; the control bot keeps polling through intermittent
  Telegram Bot API connection resets.

### Solid 7z extraction speed-up for `row:24` (`Festo.7z`) (2026-12-29)

- Root cause: `Festo.7z` is a single-block LZMA2 solid 7z with 47,297 EDZs;
  the D17 path ran `7z x -so` per member, decoding the solid block from the
  start every time (O(N²)). By 29 Dec, `row:24` had only finished 35.7k
  origins in almost six days, falling to ~144 parts/h with four idle sender
  lanes.
- D22 (commit `6c2290d`): detect `Solid = +`, batch-extract into `work/solid`
  (caps: 4 GiB / 20,000 members / 1 MiB argv, keep 5 GiB disk free), then run
  the unchanged per-EDZ processing/posting flow; a non-infrastructure batch
  failure logs `solid.batch_fallback` and falls back to per-member extraction.
- Follow-up (commit `9a729a2`): on a unit retry after FloodWait, keep the
  batch directory and extract only missing members; cache the source archive's
  `7z t` result by size + mtime. Retries log `solid.batch_reused` instead of
  re-extracting ~0.8 GB every cycle.
- Tests: local 69 passed, 9 skipped (Windows lacks 7z/edzsplit); server
  314 passed, 1 skipped (only the pre-existing missing `contracts/` fixture).
- Deployed 03:40:38 UTC (10:40:38 VN) from `oumijia/edz-lite:dev`; previous
  images kept as `oumijia/edz-lite:rollback-6c2290d-20261229` (and
  `rollback-82ad1e3-20261229`).
- Measured 03:42–03:45 UTC: the 11,065-EDZ batch (820 MB) unpacked in ~75 s
  including `7z t` + `7z x`; afterwards each FloodWait cycle posts ~80 parts
  in ~22 s then waits ~35–39 s, logging `solid.batch_reused`; steady state is
  ~4,700 parts/h (previously 144 parts/h). `Uploads` 448,124, `Errors` 0,
  `quick_check` ok, container 0 restarts/OOM, 202 GB free disk (work 2.4 GB).
- Expected `row:24` remaining ~10.8k origins finishes in ~2.3 h (~13:00 VN).

## Pre-existing, unrelated failure

- `tests/test_snapshot_watermark_golden.py` (legacy) fails because
  `contracts/snapshot_watermark_v1_golden.json` is missing; `contracts/` was
  never committed to the repo (0 tracked files) and does not exist in the
  production clone either. Left untouched as out of scope.

## Pending / next steps

1. Watch `row:24` finish (expected ~13:00 VN on 29 Dec): confirm throughput,
   no stuck `posting` parts, no new `Errors`, and expected
   `Uploads`/`duplicate_parts` growth; then continue the remaining queue
   (14,752 pending units).
2. Tool Oumijia GUI UAT in EPLAN with the owner (Kho EDZ: search, Tải EDZ,
   Tải & nhập EPLAN on a test Parts Database) and the control-group smoke
   test (`/status`, `/pause`, `/resume`, `/scan`).
3. Export the updated workbook after backing up the original; keep
   `edz-v2-production` stopped for rollback until the owner confirms.
4. Consider rotating the sudo password previously shared in chat.
