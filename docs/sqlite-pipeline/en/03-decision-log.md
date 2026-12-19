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
  existing name is skipped even when the size differs.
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
  call when the outcome is unknown.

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
  printed and never stored in SQLite, logs or the repo. The production session
  is never reused.
- **Consequence**: logs and the database never contain secrets.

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
