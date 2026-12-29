# 03 — Decision log

Every decision below was made while building this pipeline and is recorded
with its rationale so future maintainers understand *why*, not just *what*.

## D1. SQLite is the primary store, XLSX is a report export

- **Context**: the Excel workbook was the only source of truth but is unsafe
  for concurrent updates, has no transactions and is hard to query.
- **Decision**: three public tables (`downloads`, `uploads`, `errors`) map 1:1
  to the three sheets with identical headers and column order; internal tables
  hold processing state. `SQ_Lite_EDZ_2026-12-19.xlsx` is the source of truth
  only for the first import.
- **Consequence**: every write uses `BEGIN IMMEDIATE`; the XLSX export keeps
  the original styling so users do not have to learn a new format.

## D2. Duplicate identity = normalized filename

- **Context**: `Uploads` has 6,761 exact duplicate name groups and cannot get a
  UNIQUE constraint on `file_name` because the original data must be preserved.
- **Decision**: duplicate key = basename + NFC + casefold, exactly the legacy
  guard identity (spec V.2), stored in the internal `upload_keys` table. An
  existing name is skipped even when the size differs. Every skipped duplicate
  part is also recorded in the internal `duplicate_parts` table (see D16).
- **Consequence**: original `Uploads` rows stay untouched while future
  case/Unicode variants are still caught. For the current data, normalization
  yields exactly the same groups as raw comparison.

## D3. Severe error classification and `Errors` lifecycle

- **Decision**: write `Errors` for corrupt 7z/EDZ, missing multipart volume,
  7z without EDZ, edzsplit/verify failure, invalid output, unsupported kind and
  permanent Telegram rejection. Infrastructure/transient failures (tool not
  found, timeout, network, FloodWait, expired reference) are retried and never
  produce an error row.
- **Status lifecycle**: write `Đã xóa EDZ lỗi`; when the unit is cleaned up,
  update to `Đã xóa file nguồn` (archive level) or
  `Đã xóa EDZ lỗi; đã xóa file nguồn` (part level).
- **Consequence**: `Errors` only holds real incidents, not transient noise,
  and its status reflects actual local cleanup.

## D4. Archive-level vs part-level error attribution

- **Decision**: archive level when the whole source is unusable (corrupt 7z,
  missing volume, no EDZ, corrupt/verify-failed top-level EDZ, split rc != 0).
  Part level when only one output fails (nested EDZ, unverifiable split output,
  empty/wrong-part-package output, Telegram rejection).
- **Consequence**: `Tên tệp / Part` always names what failed, while
  `File nguồn` still traces back to the parent source.

## D5. Skip 49 `Khác` rows and 3 oversized 7z sets

- **Context**: 49 rows are not EDZ/7z; three sets are huge: `LS Electric.7z`
  (672.41 GB / 162 parts), `Schneider Electric.7z` (271.21 GB / 65),
  `Mitsubishi.7z` (208.44 GB / 50).
- **Decision**: mark them internally `unsupported_kind` / `oversized_set`,
  do not download, do not write `Errors`, keep the rows. The three sets can be
  enabled later.
- **Consequence**: 14,827 units = 14,775 pending + 52 skipped.

## D6. Strict order and stop on transient failure

- **Decision**: the runner always picks the non-terminal unit with the lowest
  `unit_order`. A `retry_wait` unit blocks later units until its retry is due;
  after `max_attempts` it becomes `paused` and the whole queue stops (no
  skipping). Only `run --retry-paused` (or `resolve-part`) resumes it.
- **Consequence**: the `Downloads` download order is strictly preserved; in
  exchange, one failing unit can block progress until an operator handles it.

## D7. Safe posting protocol

- **Decision**: duplicate check immediately before sending; part marked
  `posting` in a transaction before the network call; on success insert the
  `Uploads` row and mark `posted` in the same transaction. On an ambiguous
  send/crash, search the destination for the filename; found → record as
  posted; not found → keep `posting`, pause, wait for
  `resolve-part --action posted|retry`.
- **Consequence**: retries can never double-post; the operator makes the final
  call when the outcome is unknown. With parallel posting (D15) the main thread
  still performs this protocol one part at a time; a clean transient failure is
  reset to `ready` only after all in-flight sends have been drained and
  recorded.

## D8. Append-only source queue, Message-ID scan cursor

- **Decision**: each month scan the 3 source chats from `last_message_id`
  (seeded with the highest Message ID already in Downloads for that chat); new
  rows get `MAX(STT)+1`; messages already present by `(chat_id, message_id)`
  are skipped.
- **Consequence**: old rows are never edited or deleted and re-scans never
  create duplicate rows.

## D9. Work-directory layout and cleanup

- **Decision**: `<data_dir>/work/units/<hashed unit_key>/{sources,origins,parts}`;
  the whole unit tree is removed when the unit finishes; stale uncommitted
  outputs are cleaned before an origin is retried; process lock at
  `<data_dir>/pipeline.lock`.
- **Consequence**: crash recovery is idempotent and leaves no garbage behind.

## D10. Minimal CLI; every real action is explicit

- **Commands**: `import`, `export`, `reconcile`, `plan`, `preview`, `status`,
  `scan --live|--preview`, `run --live`, `resolve-part`, `check-tools`,
  `login-live`.
- **Decision**: `run`/`scan` refuse to run without `--live` (`scan` also takes
  `--preview`); `login-live` requires `--confirm` and a separate session.
- **Consequence**: Telegram can never be called by accident; every real action
  is visible on the command line.

## D11. Credentials only through environment variables

- **Decision**: Telethon uses `TG_API_ID`, `TG_API_HASH`, `TG_SESSION`; never
  printed and never stored in SQLite, logs or the repo. The reader session stays
  a dedicated user session and never reuses a production user session.
- **Owner-approved exception (2026-12-20)**: the four production publisher bot
  accounts (`publisher-v2-1..4.session` plus their tokens) are reused as the
  sender pool for parallel posting, configured through `TG_SENDER_COUNT`,
  `TG_SENDER_<n>_SESSION`, `TG_SENDER_<n>_TOKEN` (optional
  `TG_SENDER_API_ID` / `TG_SENDER_API_HASH`), supplied from an env file outside
  the repo (mode 600) or runtime secrets. The bots only send; they never
  download or scan.
- **Consequence**: logs and the database never contain secrets, and the reader
  remains fully separate from the posting accounts.

## D12. XLSX floats compared at 16-significant-digit precision

- **Context**: openpyxl writes numeric cells with `%.16g`, so a double may
  lose its last bit in the report export; SQLite stays exact.
- **Decision**: `reconcile` compares `Dung lượng (GB)` by its `%.16g`
  representation rather than exact equality. This is the maximum precision an
  XLSX file written by openpyxl can carry.
- **Consequence**: the DB remains the exact store; the workbook is a report
  and still reveals any difference larger than one ulp.

## D13. Unsafe-name rejection

- **Decision**: `safe_basename` validates the whole input path, so
  `../Part.edz` is rejected instead of silently becoming `Part.edz`.
- **Consequence**: a traversal member in a 7z archive cannot slip through the
  naming step.

## D14. Working branch and PR

- **Decision**: work on `feat/sqlite-control-pipeline` and open a Draft PR
  against `main`; merge only with owner approval; never change `main` directly.
- **Consequence**: the change is tracked and reviewed before landing.

## D15. Parallel posting with 4 lanes inside each unit

- **Context**: a single unit (e.g. `row:1`) can contain thousands of parts;
  posting sequentially with a 0.5 s `send_delay` still takes about 2 hours per
  unit. The owner already runs 4 stable publisher bots in the legacy production
  system.
- **Decision**: reuse those 4 bots as a sender pool (`SenderPoolTransport`): a
  thread-safe queue of 4 senders, each lane owning its own Telethon client and
  sleeping `send_delay` after a send before returning to the pool
  (`paces_sends = True`, so the processor does not sleep again). A dedicated
  reader session handles downloads, scans and destination lookups. Unit order
  stays strict; parts inside one unit post concurrently up to
  `--parallel-posts` (capped by the number of live senders; strictly sequential
  without a pool). The main thread owns all SQLite writes; on a transient or
  ambiguous failure it stops submitting new parts, drains in-flight sends and
  records their outcomes before pausing/retrying.
- **Consequence**: much higher throughput without relaxing inter-unit ordering
  or sharing a Telethon client across threads. Run `check-senders` before a
  live run to verify the reader, all 4 bots and the destination channel.

## D16. Duplicate parts recorded in SQLite (`duplicate_parts`), not XLSX

- **Context**: duplicates were only flagged internally
  (`output_parts.status='duplicate'`), which was hard to query and audit; the
  owner asked for every duplicate part to be stored explicitly in SQLite but
  **not** as a new workbook sheet/column and **not** in `Uploads`.
- **Decision**: add the internal table `duplicate_parts(id, unit_key,
  part_name, part_name_norm, source_file, size_bytes, matched_upload_stt,
  matched_message_id, detected_at)` with UNIQUE `(unit_key, part_name_norm)`.
  Whenever a part is skipped as a duplicate, the processor inserts one row via
  `record_duplicate()` (including the first matching `Uploads` STT/message_id).
  When the schema is opened read-write, `_backfill_duplicate_parts()` fills in
  older duplicate parts with `INSERT OR IGNORE` (idempotent, keeps the first
  `detected_at`). The read-only `duplicates` command lists/filters by unit;
  `status` adds `duplicate_parts` (reported as 0 for an older DB lacking the
  table).
- **Consequence**: duplicates are queryable via SQL/CLI, the three public sheets
  stay untouched, and `Uploads`/`Errors` are unchanged; older DBs backfill
  automatically the first time the new build opens them.

## D17. Interleaved extract → split → post per origin

- **Context**: the first `edz-lite` build extracted/split the whole 7z before
  posting anything, so a large 7z (e.g. `Balluff IEC+NFPA.7z`, 1.78 GB) waited
  for every nested EDZ before the first upload and used temporary disk for all
  extracted content plus all split outputs. The legacy `edz-v2-production`
  registered each durable output immediately and let its publisher run
  independently, overlapping posting with processing.
- **Decision**: inside a unit, process one origin at a time: extract just that
  EDZ (or use the direct EDZ), inspect/split (`--jobs 1`, adopted from legacy
  `split_one`), verify and record `output_parts`; post as soon as enough `ready`
  parts exist to fill the sender lanes (or after the last origin); delete
  posted/duplicate/failed part files and the extracted nested EDZ copy
  immediately after registration. The top-level source stays until
  `_finish_unit` removes the unit tree. `content_done=1` is written right after
  the last origin, before the final posting batch, so a send retry never
  re-downloads the source or re-tests the 7z.
- **Reviewed but not adopted yet from legacy production** (candidates for a
  later pass): per-part splitting with `edzsplit split --from-file
  --strict-part --verify-structural --fix-refs never --jobs 1` (further cuts
  peak disk inside one multi-part EDZ at the cost of reopening the archive per
  part); disk-headroom admission before extract + `deferred/held` states;
  persistent FloodWait cooldown (`flood_until`, never shortened); fail-closed
  destination reconciliation by caption `^SHA-256: <64hex>$` + size; scheduled
  delay/rate policy.
- **Consequence**: RAM stays roughly flat (Telethon/7z stream in chunks), but
  peak temporary disk drops to roughly one EDZ plus its split outputs instead
  of the whole 7z, and the first upload starts much sooner. Trade-offs: after a
  mid-unit transient send failure the retry must list/test the top-level 7z
  again (finished origins are skipped via `origin_items`), and a solid 7z may
  be decompressed from the start for each nested EDZ.

## D18. Operator notifications, two-way control and host watchdog

- **Context**: a live run needs operator visibility and basic control without
  SSH access. Requirements: Telegram alerts for pauses, retries at threshold,
  new `Errors`, low disk, startup, periodic summary and crashes; two-way
  `/pause [reason]`, `/resume`, `/scan` and `/status` from the existing control
  group “OUMIJIA EDZ Control” (`-1004306762566`, Bot 4 token). Hard rules:
  Bot API only, text only, Vietnamese, ~3900 chars, never expose
  token/session/API hash in repo, chat, logs or SQLite, notification failure
  must never stop the pipeline, and nothing may change the three public tables,
  the XLSX export or row history.
- **Decision**:
  - Add internal SQLite table `notifications` (`SCHEMA_VERSION=2`) as a durable
    outbox: `event_key UNIQUE`, `category`, `severity`, `unit_key`, `subject`,
    `body`, `state` (`pending/sending/sent/failed`), retry bookkeeping
    (`attempts`, `next_attempt_at`, `last_error`) and timestamps
    (`created_at`, `updated_at`, `sent_at`, `sent_message_id`). It is never
    exported and never mixed with `downloads`/`uploads`/`errors`.
  - `edz_lite/notify.py` calls the Bot API with stdlib `urllib` (plain text, no
    `parse_mode`, truncated to 3900 chars, `<BOT_TOKEN>` redaction in every
    error). Token resolution: `EDZ_LITE_NOTIFY_TOKEN` → `TG_SENDER_4_TOKEN` →
    `TG_SENDER_1_TOKEN`; destination default `-1004306762566`
    (`EDZ_LITE_NOTIFY_CHAT_ID`).
  - Event producers and dedupe keys: `pause:<unit>:<event_id>` for
    `unit.manual_review` / `unit.paused_exhausted` / `unit.unexpected_error`
    (critical); `retry:<unit>:<event_id>` for `unit.retry_wait` only when
    `attempts >= EDZ_LITE_NOTIFY_RETRY_THRESHOLD` (default 3);
    `errors:<first>-<last>` digest driven by `notify.error_cursor` (first run
    only sets the cursor unless `EDZ_LITE_NOTIFY_BACKLOG=1`); `disk:low:<date>`
    once per UTC day and `disk:recovered:<iso>`; `startup:<boot_id>` once per
    container boot; `summary:<bucket>` every `EDZ_LITE_NOTIFY_SUMMARY_HOURS`
    (default 12 h, first call only establishes the baseline; manual force adds
    `:manual:<ts>`); `crash:<boot_id>:<ts>` for an unexpected `run` exception.
  - Delivery: send due rows in severity order (critical → warning → info), pace
    info messages through `notify.last_info_at` + `EDZ_LITE_NOTIFY_MIN_INTERVAL`
    (default 300 s), cap a batch at `EDZ_LITE_NOTIFY_MAX_PER_RUN` (default 10),
    retry transient failures with backoff (FloodWait `retry_after` honoured, max
    `EDZ_LITE_NOTIFY_MAX_ATTEMPTS` default 5), fail permanent 4xx errors
    immediately, reset stale `sending` rows, and let `tick()` isolate every
    producer so a notification bug can never break `run`. The entrypoint starts
    `notify-daemon` in the background, enqueues the startup notice and ignores
    helper failures.
  - Two-way control (`edz_lite/control.py`, `control-bot`): Bot API long
    polling with the offset persisted in `meta.control.update_offset`. Accept
    commands only from the control chat, and only from group
    administrators/creator verified with `getChatMember` (60 s cache, fail
    closed) or user IDs in `EDZ_LITE_CONTROL_ADMIN_IDS`; Telegram's anonymous
    group admin id `1087968824` is accepted from the same chat. Other chats,
    bots, non-commands and commands targeted at another bot are ignored;
    non-admins receive a denial reply. Commands: `/pause [reason]` sets
    `meta.control.paused=1` (+ `paused_by/at/reason`, event `control.pause`);
    `/resume` clears only the operator flag (event `control.resume`; unit-level
    `paused` units are untouched); `/scan` sets every
    `scan_state.next_scan_at=now`, `meta.control.scan_pending=1` and event
    `control.scan` (cleared by `cmd_scan` with event `control.scan_cleared`);
    `/status` is read-only; `/help` and `/start` return the command list.
  - Pipeline cooperation: `PipelineConfig.pause_check` is consulted at run start
    and at every unit boundary, never mid-unit; it returns `operator_pause` or
    `scan_due`, and exceptions are swallowed. The current unit always finishes.
    The entrypoint parks while paused and runs `scan` before the next `run`
    when `/scan` set the pending flag.
  - Host watchdog: `scripts/edz-lite-watchdog.py` (stdlib only) runs from the
    templates `scripts/systemd/edz-lite-watchdog.service` + `.timer` every
    60 s on the Docker host, reads the mode-600 env file, inspects container
    `edz-lite`, and alerts on down/OOM (daily reminder), RestartCount /
    StartedAt / container-ID changes, missing container, disk below
    `EDZ_LITE_NOTIFY_DISK_MIN_GB` (default 20 GB, daily reminder) and recovery.
    State and pending outbox live in
    `/home/oumijia/edz-lite/watchdog-state.json`; failed sends are retried with
    backoff; `--dry-run` neither saves state nor sends.
  - CLI/observability: `status` adds `notifications`, `control` and
    `recent_notifications`; new read-only `notifications`; `notify-test
    --confirm`, `notify-startup`, `notify-summary`, `notify-dispatch`,
    `notify-daemon`, `control-bot`; `check-senders` adds a notify preflight
    (`getMe`, `getChat`, `getChatMember` admin warning, sends nothing).
- **Consequence**: the operator gets deduplicated alerts and can pause, resume
  or force a scan from the existing control group; the outbox is auditable in
  SQLite; the three public tables, XLSX export and row history are untouched;
  a Telegram outage delays alerts but never blocks processing; tokens are
  never stored or printed.
## D19. EDZ library API for Tool Oumijia over Uploads + destination channel

- **Context**: Tool Oumijia (the EPLAN add-in) has a "Kho EDZ" window that
  speaks a private bearer-token HTTP API (`/api/v1/...`) over a Telegram-backed
  EDZ catalogue. Its client was written against the legacy edzbot API
  (`artifacts` table); after the edz-lite migration that bot is retired but the
  destination channel is unchanged. The owner asked to connect the Tool so it
  can download EDZ files from Telegram.
- **Decision**:
  - Serve the API from edz-lite (`edz_lite/library.py`) inside the `run`
    process so it shares the reader session; loopback only (default
    `127.0.0.1:19475`), bearer token of at least 32 characters
    (`EDZ_LITE_LIBRARY_TOKEN`, never printed), API disabled when unset.
  - The catalogue is the public `Uploads` table, read-only. Search matches the
    file name; the brand filter is only a hint against the source note.
  - Artifact identity is `u<Uploads.STT>`. Telegram does not store a content
    SHA-256, so the catalogue hash stays empty until the first verified
    download; the server computes it, checks size (and the cached hash when
    present) and caches it in `library_hashes` (pre-filled from
    `output_parts`). The Windows client was updated to send `artifact_id` and
    to verify the server-computed size + SHA-256 before saving.
  - Internal tables only: `library_jobs` (job state, verified cache path and
    expiry) and `library_hashes`. The three public tables, the XLSX export and
    row history are never modified.
  - A job downloads the exact destination `(chat_id, message_id)` through the
    reader transport, serves the verified file with HTTP Range support and is
    cached for `EDZ_LITE_LIBRARY_JOB_HOURS` (default 24 h). Errors stay in the
    job row and never stop the pipeline.
  - The Windows client reaches the loopback API through an SSH tunnel
    (Bitvise `stnlc`, existing key) and stores the URL in plain text plus the
    token with DPAPI CurrentUser under `%APPDATA%\Tool Oumijia\library-api\`.
- **Consequence**: Tool Oumijia can search and download any posted EDZ from the
  Telegram library with size + SHA-256 verification, without exposing Telegram
  credentials to Windows. Availability follows the `run` process (the API is
  served while the pipeline runs); a future service split can decouple it. No
  new dependency, no public listener, no secret in the repo, logs or SQLite.

## D20. FloodWait never exhausts a unit; short retry waits stay in-process

- **Context**: a 4168-part unit hit Telegram FloodWait twice in the first
  minutes after the interleaved deploy; every hit incremented `attempts`, and
  the fifth would have paused the whole queue for manual intervention even
  though rate limiting is temporary and expected at this unit size. The old
  edzbot treated FloodWait as a global cooldown and kept intake running.
- **Decision**: a `TransientTransportError` carrying `retry_after` (FloodWait,
  expired file reference) never triggers the `max_attempts` pause; it retries
  with a bounded cooldown `min(max(retry_after, 15 s), backoff_max)`. Other
  transient errors keep the 5-attempt policy. `run` additionally sleeps until
  a short `retry_wait` is due (`--retry-wait-max`, default 900 s) and resumes
  in the same process, so the reader session and the EDZ library API stay
  available instead of bouncing through the entrypoint every 60 s.
- **Consequence**: ordinary rate limiting can no longer park a large unit; the
  operator still receives `unit.retry_wait` alerts past the configured
  threshold. A genuinely stuck send still pauses through the non-FloodWait
  path or manual review.

## D21. Retry alerts are throttled per unit (one per cooldown)

- **Context**: D20 let FloodWait retry without pausing; a 4,168-part unit hit
  37 FloodWaits and every event past the threshold (3) became its own Telegram
  alert (`retry:<unit>:<event id>`), flooding the control group.
- **Decision**: `unit.retry_wait` alerts keep the `retry_threshold`, but once a
  retry alert is enqueued for a unit, further retry alerts for that unit are
  suppressed for `EDZ_LITE_NOTIFY_RETRY_COOLDOWN_S` (default 3600 s). Pause and
  manual-review alerts are unaffected (separate keys). The per-unit timestamp
  lives in `meta` (`notify.retry_alert_at:<unit>`), so restarts keep the
  cooldown.
- **Consequence**: at most one retry alert per unit per hour; a unit that
  exhausts retries still gets its critical pause alert immediately.

## D22. Batch extraction for solid 7z archives

- **Context**: `Festo.7z` (47,297 EDZs) is a single-block LZMA2 solid 7z. The
  D17 path extracted each EDZ with `7z x -so ... <member>`, so every call
  decoded the solid block from the start again (O(N²)). By 29 Dec 2026,
  `row:24` had completed ~35.7k origins over almost six days and throughput
  fell to ~144 parts/h even with four idle sender lanes.
- **Decision**: `7z l -slt` now also parses `Solid = +` (and skips p7zip
  16.02 directory entries, which have no `Folder` field). For a solid 7z with
  nested EDZs, consecutive remaining origins are extracted in batches with one
  `7z x -y -spd -sccUTF-8 -o<dir> <archive> -- <members...>` call into
  `work/solid`; each batch defaults to at most 4 GiB unpacked, 20,000 members,
  1 MiB argv and must leave 5 GiB of free disk untouched. Each EDZ in the
  batch then follows the unchanged D17 flow (test/inspect/split/verify,
  record `output_parts`, post interleaved across lanes) and is removed right
  after processing; the batch directory is removed after each batch and in
  `finally`. Exception: when a `TransientTransportError` (for example a
  FloodWait while posting) makes the unit retry, the batch directory is kept;
  the next attempt verifies the sizes of the remaining EDZs and calls `7z x`
  only for missing/wrong-size members, so the solid block is not decoded again
  on every Telegram wait. The source archive's `7z t` result is marked next to
  the source file by size + mtime, and the batch is bound to a source stamp
  (`work/solid.stamp`); a changed source triggers a fresh test and full
  re-extraction. Origins already `done/expanded/failed` are still skipped on
  resume. If a batch extraction fails for a non-infrastructure reason, the
  pipeline logs `solid.batch_fallback`, clears the batch directory and falls
  back to the existing per-member extraction so per-origin `Errors` rows stay
  identical; infrastructure errors (`Tool not found:`, `timed out`) become
  `TransientTransportError`. A missing or wrong-size EDZ after batch
  extraction records a corrupt error for that origin only and continues.
  `solid.batch` records `reused`/`extracted`; when no extraction was needed it
  logs `solid.batch_reused`. Non-solid 7z, or batching disabled via
  `solid_batch_max_bytes=0` / no disk budget, keeps the D17 path unchanged.
- **Consequence**: the remaining ~0.9 GB / 11.6k EDZs of `Festo.7z` unpack
  once in tens of seconds instead of ~94 hours; the bottleneck moves to
  processing and posting across four lanes. Each FloodWait cycle now only
  posts the ready parts and waits for `retry_after` instead of re-extracting
  ~0.86 GB and re-running `7z t` over the whole archive. Trade-offs: peak
  temporary disk rises to at most ~4 GiB per batch (still below the 5 GiB
  reserve), and a non-infrastructure batch failure falls back to the old slow
  per-member path.
