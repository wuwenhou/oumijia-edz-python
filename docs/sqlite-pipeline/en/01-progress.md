# 01 — Progress

Updated: 2026-12-19 (server time).

Draft PR: [#16](https://github.com/wuwenhou/oumijia-edz-python/pull/16)
(branch `feat/sqlite-control-pipeline`, merge only after owner approval).

## Overall status

| Item | Status |
| --- | --- |
| `edz_lite` source | Complete, runs on the server |
| `edz_lite` test suite | 107 passed, 1 skipped (gated real-workbook test; run separately: 8/8 passed) |
| Legacy `edzbot` tests | No regression; 1 pre-existing failure (see below) |
| Phase 0: import / reconcile / export / plan / preview / status | Done on real data |
| Live Telegram run | Trial run of `row:1` (1,008 parts posted); container `edz-lite` now running on production |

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
  `planner`, `transport`, `telethon_transport`, `scanner`, `processor`,
  `cli`, `__main__`.
- Tests: `test_names`, `test_db_schema`, `test_excel_roundtrip`,
  `test_planner`, `test_processor`, `test_scanner`, `test_tools`,
  `test_tools_integration`, `test_cli`, fixture `synthetic-two-parts.b64`
  (a synthetic two-part EDZ produced by `edzsplit selftest`, stored as base64
  because the selftest temp directory is deleted).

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
- Open follow-ups: throughput (~2 h/unit at a 3 s send delay; the container uses
  0.5 s), duplicate risk against production posts made after the workbook
  snapshot, no disk-space guard yet.

## Pre-existing, unrelated failure

- `tests/test_snapshot_watermark_golden.py` (legacy) fails because
  `contracts/snapshot_watermark_v1_golden.json` is missing; `contracts/` was
  never committed to the repo (0 tracked files) and does not exist in the
  production clone either. Left untouched as out of scope.

## Pending / next steps

1. Review the dry-run results and accept the plan.
2. Owner approval for the live run + caption confirmation (default `{file_name}`).
3. Create a dedicated Telethon session (`login-live`) with
   `TG_API_ID`/`TG_API_HASH`.
4. `run --live --limit 10`, inspect, then raise the limit; export the updated
   workbook after backing up the original.
