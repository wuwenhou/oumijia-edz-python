# Queue Isolation Test Report

- **Command:** `docker run --rm --network none --user 1000:1000 -v <repo>:/src -w /src oumijia/edz-production-v2:rc27-fixes-20261210 python -m unittest discover -s tests -p 'test_queue_isolation.py'`
- **Result:** 9 tests, **OK** (SQLite prototype).
- **Environment:** production image, SQLite 3.40.1, no Telegram, no production database.

| Required scenario | Test |
|---|---|
| More than 256 ambiguous records | `test_more_than_256_ambiguous_do_not_consume_ready` (300 ambiguous, READY capacity still 10) |
| READY continues processing | `test_ready_keeps_processing` |
| Duplicate publication prevention | `test_duplicate_claim_prevented` |
| Crash during publication | `test_crash_during_publication_becomes_ambiguous` (lease expiry -> AMBIGUOUS) |
| Reconciliation after restart | `test_reconciliation_after_restart` (CONFIRMED/NOT_SENT/UNKNOWN after reopen) |
| Old/new runtime compatibility | `test_legacy_rows_and_additive_schema`, `test_rollback_reads_new_rows` |
| Rolling replacement of one publisher | `test_rolling_replacement_claim_ownership` (documented as in-process, see rolling design) |
| Rollback during deployment | `test_rollback_reads_new_rows` |
| Evidence required for POSTED | `test_confirmed_requires_evidence` |

## Limits

- SQLite prototype, not the production runtime and not Cloudflare D1.
- No production database was read or written by these tests.
- Runtime integration and the rolling deployment remain DESIGN ONLY (see the rolling design).
