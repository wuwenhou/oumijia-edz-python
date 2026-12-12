# PHASE 1.11 BACKEND COORDINATOR REVIEW

## Verdict

**ACCEPTED AS A DELIVERABLE — F1, F6/F7/F8 improvements accepted at the SQLite-prototype / contract level; F5 and snapshot-watermark integrity retain P1 gaps.**

Phase 1.11 materially improves the backend proposal and adds meaningful regression coverage. It does **not** close the event-retention and snapshot-cursor invariants completely. Do not freeze the API DTO or SQL proposal, and do not deploy this SQL to Cloudflare D1.

## Reviewed revision

- Repository: `wuwenhou/oumijia-edz-python`
- Agent branch: `agent/phase1-11-backend-invariant-fixes`
- Commit: `c2c9224381af5f8440fcc05310bd679ba1e21d23`
- Base: `4ee1fafeee1f7cf998978ece2406d3f2b611b082` (Phase 1.10)
- GitHub compare: **1 commit ahead / 0 behind**, exactly four modified files.
- Files:
  1. `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md`
  2. `docs/proposals/d1-r2-v0.3/API_DTO_CONTRACT_v0.3.md`
  3. `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
  4. `tests/test_catalog_contract_v03.py`
- Agent reports remote HEAD verified by `git ls-remote`. The coordinator independently confirmed the GitHub branch reference is one commit ahead of the exact Phase 1.10 base and reviewed the commit diff and files.
- Agent-reported regression result: **29/29 OK**. Tests are SQLite prototype evidence only. The coordinator reviewed test source and SQL statically; the suite was not independently executed in this review.

## Accepted improvements

### F1 — Legacy source-output linkage

The legacy mirror now carries the source output ID and publish output ID, and checks equality of output ID, part key, SHA-256 and size against the receipt/proof mirror. T22 now includes legacy predicates and mismatch cases; T28 checks the valid linked row.

**Disposition:** accepted as a stronger, typed mirror contract in the SQLite proposal. The `verifier_contract` value and mirrored fields still rely on a trusted ingestion verifier to establish that the referenced output really exists in the private rc27 source database. That source-to-D1 integration is not tested here and remains a later integration gate; SQLite mirror tests alone do not establish it.

### F6 — Delta batch sealing

The proposal now prevents updates/deletes to a published delta batch, prevents updates to event rows, prevents deletion of events already inside a published range, and prevents a later event from being inserted into a sealed range. T33 exercises the post-publication mutation guards.

**Disposition:** the sealing mechanism is accepted for the tested SQLite cases. The watermark validity gap below remains P1.

### F7 — Download ordering

The DTO now orders eligibility → availability → License Server reservation → signed URL. `PENDING_CACHE` and `UNAVAILABLE` are specified to return before reservation.

**Disposition:** accepted as the API contract order. T17 is a text-order assertion and T18 checks catalog-view reachability; neither proves actual License Server side effects. The design correctly leaves reservation behavior unproven until a License Server implementation/integration test exists.

### F8/F9 — Evidence terminal state and traceability

The SQL candidate now permits only `UNVERIFIED → VERIFIED | INCOMPLETE | CONFLICT`, then blocks subsequent updates/deletes of terminal publication evidence. The traceability matrix narrows PASS claims to the named assertions.

**Disposition:** accepted at the SQLite trigger/prototype level. D1 trigger compatibility remains BLOCKED.

## Remaining findings

### P1 — F5-R1: event deletion is not restricted to the pruned low end

Relevant SQL:
- `trg_sync_event_no_delete_head` blocks deletion of the newest event.
- `trg_sync_event_no_delete_sealed` blocks deletion only when the event already belongs to a published delta range.
- `trg_sync_state_monotonic` prevents watermark regression but does not make deletion a low-end-only operation.

There is no delete guard requiring `OLD.event_seq <= pruned_through_seq`, nor an equivalent transactional prune operation that ensures only a contiguous low-end prefix is removed. Therefore, an event in the middle of an unsealed retained range can still be deleted while newer events remain. The retained stream can then contain an invisible hole. A later delta batch calculates `event_count` from the rows that still exist, so the count check can agree with the damaged set and does not prove that no event was lost.

T25 deletes the oldest event and then advances `pruned_through_seq`; it does not attempt to delete a middle event while the prune cursor remains below it.

**Required correction:** define one transactional low-end pruning contract. The database must reject deletion outside the authorized pruned prefix, and the prune cursor/delete operation must not silently permit a hole in the retained event stream. Add tests for deleting a middle event, deleting a low-end prefix, attempting out-of-order/partial prune, and creating a delta after each case.

### P1 — F5-R2: high watermark can be advanced independently of an event insert

`trg_sync_event_watermark` correctly advances `high_watermark_seq` after an event insert, but `trg_sync_state_monotonic` only prevents decreases. It does not require a new high watermark to correspond to the maximum committed event sequence. A direct update can therefore set `high_watermark_seq` above `MAX(catalog_sync_events.event_seq)` without inserting an event.

That creates a false cursor and can also block the next implicit rowid allocation: the next generated event sequence may be less than or equal to the manually advanced high watermark and be rejected by `trg_sync_event_watermark`.

T25 tests regression rejection, not an arbitrary forward jump or equality between the stored high watermark and the committed event stream.

**Required correction:** bind high-watermark changes to the actual committed event sequence (or otherwise make direct independent advancement impossible). Add positive and negative tests that compare the stored watermark with the maximum committed event sequence, including a direct attempted jump.

### P1 — F6-R1: snapshot watermark is not bounded by the sync high watermark

`catalog_snapshots.data_watermark_seq` has no CHECK/trigger tying it to `catalog_sync_state.high_watermark_seq`. `trg_delta_batch_valid` checks that `to_seq` does not exceed the base snapshot's watermark, but that does not prove the snapshot watermark itself is valid against the committed event stream.

T33 currently inserts a snapshot with `data_watermark_seq = seqs[1] + 1` while the two inserted events have maximum sequence `seqs[1]`. It then publishes a delta whose `to_seq` is that larger value. This demonstrates that the prototype accepts a snapshot cursor that is ahead of the actual event high watermark. The batch seals that range; a subsequent implicit insert can attempt the next rowid inside the sealed range and be rejected. More generally, a client may accept a cursor that claims it has passed an event sequence that was never committed.

**Required correction:** validate snapshot watermark against the event high watermark at the snapshot publication/READY boundary, and ensure a delta batch cannot exceed the validated watermark. Revise T33 to use a valid high watermark while still testing a vacant sequence inside an already valid range (for example, create a real sequence gap below the actual high watermark), and add a negative test that rejects a snapshot watermark above the current high watermark.

## Phase 1.11 disposition

| Area | Coordinator disposition |
|---|---|
| F1 Legacy output mirror | ACCEPTED as SQLite mirror contract; source verifier integration remains unproven |
| F5 Event sequence / retention | PARTIAL — P1-R1 and P1-R2 remain |
| F6 Delta batch sealing | PARTIAL — sealing accepted; P1 snapshot-watermark gap remains |
| F7 Download precedence | ACCEPTED as DTO ordering; License Server side effects BLOCKED |
| F8 Evidence transitions | ACCEPTED at SQLite prototype level; D1 trigger semantics BLOCKED |
| F9 Traceability | ACCEPTED |
| Regression tests | Agent-reported 29/29; SQLite prototype only; not independently rerun in this review |
| D1 SQL / API DTO freeze | NOT ACCEPTED |
| D1 deployment / production | NOT AUTHORIZED |

## Required next phase

Create **Phase 1.12** from the exact Phase 1.11 commit `c2c9224381af5f8440fcc05310bd679ba1e21d23` on a new Agent branch. Address P1 F5-R1, F5-R2 and F6-R1 with SQL-level guards and regression tests. Keep the F1 source-verifier limitation explicit as an integration gate; do not claim it is proven by the SQLite mirror tests.

Strict holds remain: no Cloudflare resources, D1 deployment, production migration, Worker/R2 implementation, Telegram/session changes, secrets, API/SQL freeze or merge to main. Continue to label all SQLite test results as prototype-only.
