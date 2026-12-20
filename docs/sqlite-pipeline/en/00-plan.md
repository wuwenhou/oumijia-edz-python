# 00 — Plan: rebuilding EDZ control on SQLite

## Objective

Clean-room rebuild of the OUMIJIA EDZ control system on SQLite, with a public
control surface of exactly three tables mirroring the three sheets of
`SQ_Lite_EDZ_2026-12-19.xlsx` 1:1:

| Table | Sheet | Role |
| --- | --- | --- |
| `downloads` | Downloads | Source queue: one Telegram row to download and process |
| `uploads` | Uploads | Full destination inventory (396,710 rows) — duplicate baseline |
| `errors` | Errors | Severe-error log with parent source and lifecycle status |

SQLite is the primary store. The XLSX workbook is only a report export that
keeps the original styling (headers, colors, column widths, number formats,
freeze panes, autofilter).

## Invariants

1. **Strict download order**: process in `Downloads` order (ascending STT; STT
   is monotonic row order). No unit may overtake an earlier one.
2. **Downloads is append-only**: the monthly source scan only appends new rows
   with continuing STT; old rows are never edited or deleted.
3. **Telegram messages are never deleted**; only local files are removed.
4. **Severe errors**: write to `Errors` (including the parent source), delete
   the failed local part, continue the remaining parts of that source, then
   delete the parent source locally once all its parts are processed.
5. **Transient errors** (network, FloodWait, timeout, expired file reference):
   retry with backoff; never write `Errors`; after exhaustion pause at that
   unit to preserve order.
6. **Duplicate safety**: before sending, check the canonical name
   (basename + NFC + casefold) against the `upload_keys` index built from
   `Uploads`. An existing name is skipped even if the size differs. Every
   skipped duplicate part is recorded as a row in the internal SQLite table
   `duplicate_parts` (audit only; nothing is written to `Uploads` or to any
   XLSX sheet).
7. **Ambiguous sends are reconciled before resending**: a part is marked
   `posting` before the network call; on timeout/crash the destination channel
   is searched for the filename first, never a blind resend.
8. **Parallel posting within a unit, strict unit order**: up to 4 send lanes
   (the 4 publisher bot accounts) post parts of the same unit concurrently; no
   unit may overtake an earlier one. All SQLite work, duplicate checks,
   `posting` marks and result recording happen on the main thread.

## Processing model

### Unit

A **unit** is the smallest ordered step:

- one single row (EDZ or single 7z), or
- one complete multipart 7z set (all rows sharing the set name).

Units have deterministic keys (`row:<STT>`, `set:<normalized set name>`) and
are created in one `BEGIN IMMEDIATE` transaction. Re-running the planner is
idempotent.

### Origin and part

- **Origin**: one EDZ file inside a source (direct EDZ, EDZ nested in 7z, or a
  child EDZ of a bundle).
- **Part**: one postable output EDZ, after `edzsplit split --closure full
  --strict-part --jobs 1` (or an EDZ that already has a single part).

Content flow (processing and posting are interleaved per origin):

1. Download sources by `(chat_id, message_id)` into the work directory.
2. Guarded `7z l` member listing + `7z t` integrity test of the source.
3. For each EDZ inside the 7z, in order: extract just that EDZ with
   `7z x -so -spd`, run `edzsplit inspect --json`; if `partPackages == 1` →
   verify and post as-is; if `> 1` → `edzsplit split --jobs 1`, then verify
   each output (7z test + `edzsplit verify` + inspect `partPackages == 1` +
   size > 0 + sha256). Valid parts are registered in `output_parts`
   immediately; the extracted nested EDZ copy is deleted after registration.
4. After each origin, once enough `ready` parts exist to fill the sender lanes
   (or no origins remain), post those parts in natural filename order; posted,
   duplicate and failed part files are deleted from disk immediately. With one
   lane this is extract → split → post → extract the next EDZ. The top-level
   source file is only deleted when the unit finishes.
5. `content_done=1` is written as soon as the last origin has been processed,
   **before** posting the final batch, so a transient send failure retries at
   posting without re-downloading or re-testing the archive.

### Parallel posting, 4 lanes (sender pool)

- The **reader** (dedicated user session, `TG_SESSION`) only downloads sources,
  runs the monthly source scan and looks up the destination channel.
- The **sender pool** holds up to 4 publisher bots (`TG_SENDER_COUNT=4`,
  `TG_SENDER_<n>_SESSION` + `TG_SENDER_<n>_TOKEN`) that post parts of the same
  unit concurrently; each lane sleeps `send_delay` after a send before it
  returns to the pool. No Telethon client is ever shared across threads.
- The main thread owns all SQLite writes: duplicate checks, `posting` marks,
  `Uploads` / `duplicate_parts` / `Errors` recording and local file cleanup.
  Worker threads only perform the network send.
- On a transient or ambiguous error the main thread stops submitting new
  parts, drains and records the in-flight sends, resets the unsent failed part
  to `ready`, then pauses/retries.
- `--parallel-posts` is capped by the number of live senders (strictly
  sequential without a pool) so no part is marked `posting` while waiting for a
  lane.
- `check-senders` verifies the reader, all 4 bots and the destination channel
  without sending any message.

### Work layout

```
<data_dir>/work/units/<hashed unit_key>/
    sources/            downloaded source files
    origins/<origin>/   intermediate EDZ, split logs
    parts/<origin>/     verified output EDZ files
```

The unit directory is deleted when the unit finishes. Process lock:
`<data_dir>/pipeline.lock`. Split logs: `<data_dir>/logs/split-<sha16>.jsonl`.

## Error policy

| Group | `Errors` row | Deleted |
| --- | --- | --- |
| Corrupt/unreadable 7z or EDZ | Yes | Failed part |
| Missing multipart volume | Yes | Missing part (recorded) |
| 7z without EDZ | Yes | Source |
| edzsplit/verify failure | Yes | Failed part |
| Invalid output (empty, wrong part package, unsafe name) | Yes | That output |
| Permanent Telegram rejection | Yes | Part |
| Network/FloodWait/timeout/expired reference | No | No |

Error attribution:

- **Archive level** when the whole source is unusable: corrupt 7z, missing
  volume, 7z with no EDZ, corrupt/verify-failed top-level EDZ, split rc != 0.
  `Tên tệp / Part` = source name; final status `Đã xóa file nguồn`.
- **Part level** when one specific output fails: `Tên tệp / Part` = part or
  nested EDZ name; `File nguồn` = parent source name; final status
  `Đã xóa EDZ lỗi; đã xóa file nguồn`.

`Trạng thái` lifecycle: `Đã xóa EDZ lỗi` when the error is written; updated to
the final status when the unit is cleaned up.

## Monthly source scan

- Scans the 3 source chats confirmed in the workbook.
- Cursor = highest Message ID seen per chat (seeded from existing Downloads),
  stored in the internal `scan_state` table.
- Only document attachments are appended; classification matches the
  workbook: `EDZ`, `7z đơn`, `7z nhiều phần` (regex `^(.+\.7z)\.(\d{3,})$`,
  case-insensitive), otherwise `Khác`.
- Next scan time: first day of next month (`next_scan_at`).

## Operator notifications, two-way control and host watchdog

- **Internal outbox**: `notifications` (schema version 2) stores every alert
  with a unique `event_key`, retry bookkeeping and delivery status. It is never
  exported to XLSX and never touches the three public tables. Delivery uses the
  Telegram Bot API (plain text, Vietnamese, ~3900 chars, no token in logs).
- **Alerts**: unit paused for manual review / exhausted / unexpected error;
  retry wait once attempts reach the threshold (default 3); new `Errors` digest
  with cursor; low disk once per day + recovery; startup per boot id; periodic
  summary (default 12 h); unexpected run crash. Events are deduplicated by key
  and info messages are paced.
- **Two-way commands** from the existing control group “OUMIJIA EDZ Control”
  (`-1004306762566`): `/pause [reason]`, `/resume`, `/scan`, `/status`,
  `/help` (group admins/creator only, verified fail-closed). `/pause` is
  cooperative: the current unit finishes and the pipeline stops at the next
  unit boundary; `/resume` clears only the operator flag (unit-level error
  pauses stay); `/scan` makes all source chats due immediately and yields at
  the next unit boundary.
- **Host watchdog** (`scripts/edz-lite-watchdog.py` + systemd timer templates):
  checks container `edz-lite` (down/OOM, restart, missing) and free disk on the
  host every 60 s, with its own retrying alert outbox.
- **Isolation rule**: notification, control and watchdog failures never stop or
  alter processing.

## EDZ library API for Tool Oumijia

- **Purpose**: let the Tool Oumijia EPLAN add-in ("Kho EDZ") search the posted
  EDZ catalogue and download a file from the Telegram destination channel.
- **Where**: `edz_lite/library.py`, served by the `run` process through the
  shared reader session when `EDZ_LITE_LIBRARY_TOKEN` is set. Loopback only
  (`127.0.0.1:19475`); reach it from Windows through an SSH tunnel or Tailscale
  Serve, never a public listener.
- **Catalogue**: the public `Uploads` table, read-only. Artifact identity is
  `u<STT>`; the SHA-256 is computed at the first verified download (Telegram
  stores no content hash) and cached in the internal `library_hashes` table.
- **Download jobs**: internal `library_jobs` table; the exact destination
  `(chat_id, message_id)` is downloaded through the reader, size-checked
  against `Uploads`, hashed and served with HTTP Range. Verified files are
  cached for `EDZ_LITE_LIBRARY_JOB_HOURS` (default 24 h).
- **Isolation rule**: library errors never stop or alter processing, and the
  three public tables, the XLSX export and row history are never modified.

## Phases

- **Phase 0** — Environment: clean repo on `feat/sqlite-control-pipeline`,
  venv, `7z`/`edzsplit` binaries, sample data.
- **Phase 1** — Data load: `import` the workbook into SQLite; `reconcile`
  cell-by-cell against the source; `export` and reconcile again.
- **Phase 2** — Dry-run: `plan` (14,827 units), `preview`, `status`; check
  order, missing multipart volumes, skipped items.
- **Phase 3** — Live run (pending approval): separate Telethon session,
  `run --live` with limits, duplicate reconciliation, error handling, `export`
  to update the workbook.
- **Phase 4** — Handover: docs updates, Draft PR, monitoring.

## Acceptance criteria

- Import/export/reconcile: 15,247 Downloads + 396,710 Uploads match cell by cell.
- `plan`: 14,827 units = 14,775 pending + 49 `Khác` + 3 oversized sets skipped.
- First unit is row STT 1 (`B&R Industrial Automation.7z`).
- Every duplicate part is recorded in `duplicate_parts` (nothing added to
  `Uploads` or XLSX); 4 bots post in parallel within each unit while unit
  order stays strict.
- Nothing deletes Telegram messages or touches `state-v2.sqlite3`.
- The `edz_lite` test suite is green on the server with no legacy regressions.
