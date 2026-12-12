# PHASE 1.18 — Backend Coordinator Review

## Verdict: ACCEPTED FOR P1 SCOPE — canonical manifest SHA-256 guards are present; one residual P2 test-coverage case remains

- Agent branch: `agent/phase1-18-manifest-hash-integrity`
- Agent commit: `d6aec767b8d56f2fbf5030846e61182642ecba0f`
- Exact base: `3447840fc15b34a10d197e805d04f643deb90813` (Phase 1.17)
- GitHub compare: 1 commit ahead / 0 behind; exactly 4 changed files.
- Agent reports that `git ls-remote` confirmed the remote branch HEAD. Coordinator independently confirmed the commit and its four-file diff through GitHub.
- Agent-reported regression suite: 42/42 PASS (SQLite prototype only). The coordinator reviewed the commit diff, SQL, design, report and test source statically; tests were not independently rerun. This is not Cloudflare D1 evidence.

## Accepted

### P1 — Canonical manifest SHA-256

Both `catalog_snapshots.manifest_sha256` and `catalog_delta_batches.manifest_sha256` now use:

```sql
TEXT NOT NULL CHECK(
  length(manifest_sha256)=64
  AND manifest_sha256 NOT GLOB '*[^0-9a-f]*'
)
```

The rule matches the canonical lowercase-hex checks used for blob and snapshot-shard SHA-256 fields. T42 tests valid lowercase values and rejects uppercase, non-hex, and 63/65-character values for both columns. The prior Phase 1.17 P2-R length-only GAP is therefore closed at the SQLite schema/prototype level.

### P2 — T39 READY coverage repaired

The test now exercises INSERT/UPDATE/DELETE rejection while a snapshot is READY before it is retired, in addition to RETIRED and FAILED parent cases. It also tests moves from READY/FAILED into BUILDING, moves from BUILDING into READY/FAILED, and the allowed BUILDING-to-BUILDING move.

The SQL guards are consistent with the intended invariant:
- INSERT requires the new parent to be BUILDING.
- UPDATE requires both old and new parents to be BUILDING.
- DELETE requires the old parent to be BUILDING.

No SQL bypass was identified in the reviewed trigger predicates.

## Residual P2 — one direct T39 assertion is still missing

T39 does not explicitly attempt a move **from a BUILDING snapshot into a RETIRED snapshot**. It tests the BUILDING-to-READY/FAILED targets before transitioning the READY snapshot to RETIRED, and subsequently tests mutations and moves out of the RETIRED parent. The UPDATE trigger predicate appears to reject the missing direction because it requires the new parent to be BUILDING, so this is a test-completeness gap rather than an identified SQL defect.

Recommended narrow follow-up: after `s2` is changed to RETIRED, attempt to move the shard in `s5` or `s7` into `s2` and assert `sqlite3.IntegrityError`. Keep the positive BUILDING-to-BUILDING move.

## GAP / BLOCKED — unchanged

- Minimum-client-version compatibility remains equality-only.
- Retention duration and supported-client list remain policy configuration.
- BLOCKED: F1 private source DB verifier; Cloudflare D1 semantics and disposable D1; 3M benchmark; snapshot concurrency; R2 lifecycle/signed URL; Windows Zstandard/.NET provider; License Server; image-to-source provenance.

No Cloudflare resources/deployment, production migration, Telegram/session/secrets/Ubuntu changes, API/SQL freeze or merge to main were performed or authorized.

## Files reviewed

1. `docs/proposals/d1-r2-v0.3/AGENT02_PHASE1_18_REPORT.md`
2. `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md`
3. `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
4. `tests/test_catalog_contract_v03.py`

Coordinator review is static source review and does not replace disposable-D1 validation or the blocked integration evidence.
