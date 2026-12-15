# Runtime Integration & Hot-Reload Design

- **Status:** DESIGN + FLAG ENGINE IMPLEMENTED (`edzbot/stability/feature_flags.py`). Runtime publisher integration NOT DONE in this branch.
- **Production:** untouched. No migration, restart or deployment.

## 1. Runtime architecture audit (RC27 source)

| Area | Finding | Source |
|---|---|---|
| Publisher lifecycle | four **coroutines** in one process, each `worker(f"publisher{i}", send, 1)` | `production_runtime_v2.run()` |
| SQLite model | one shared `StateV2` connection; synchronous `db.tx()` guarded by a lock; coroutines share it | `state_v2.py` |
| Publish tables | `publish(part_key PK, state claimed/ambiguous/posted)`, `publish_attempts(token, slot, stage, candidate_message_id)` | `state_v2.py` schema |
| ACK queue | bounded `publisher_v4_queue` (files/bytes), `pressure()` hysteresis; `can_claim()` gates every claim | `publisher_v4.AckQueue` |
| Claim path | `Publisher.claim()` checks `ack_queue.can_claim()`, per-slot `preparing/sending`, then claims one candidate | `publisher_v2.py` |
| Send path | `execute()`: preparing -> sending -> ambiguous/posted; `_hold()` on any uncertainty | `publisher_v2.py` |
| Recovery | startup `recover_exclusive()` converts interrupted claims to ambiguous; recovery worker one token/300 s | `state_v2.py`, `publisher_v4.RecoveryWorker` |
| Pause | `supervisor.pause()/resume()` and `runtime_control.paused` | `supervisor_v2.py` |
| Feature flags today | read from `os.getenv` **once at startup** | `production_runtime_v2.run()` |
| Heal timer | external systemd timer, 30 min, no restart (patched) | `/home/oumijia/edz-tools/edz-heal.sh` |

**Integration points:** (1) flag source, (2) `Publisher.claim()` gate, (3) attempt state transitions in `execute()`, (4) `AckQueue` capacity view, (5) recovery-worker selection, (6) operator pause.

## 2. Mode design

- `off` (default): legacy path is authoritative; new tables are ignored.
- `shadow`: the reconciler classifies and records verdicts, but does not change publication state.
- `lanes`: the new publication path claims through leases. A publication is owned by exactly one path: a `publication_claims` row means the legacy path must not claim it, and vice versa (legacy ownership is mirrored as a lease before enabling a slot).
- No dual-write: the new path writes only the new tables and the append-only event log; the legacy tables stay untouched for the same publication until its handover is complete.

## 3. Hot reload

`FeatureFlags` polls the shared SQLite database (`poll_seconds`, default 5). An update is one `BEGIN IMMEDIATE` transaction: value, version+1, timestamp, actor, reason, plus an audit row. Workers call `ClaimGate.allow_claim()` every loop, so:
- disabling stops **new** claims within one poll;
- in-flight claims are not aborted (`DrainTracker`), they complete or are explicitly released;
- publication state is never deleted by a disable;
- no process restart is needed for the flag itself.

## 4. Rollback

1. Set `EDZ_QUEUE_ISOLATION_MODE=off` (hot).
2. Drain: in-flight claims finish; abandoned leases are recovered as `AMBIGUOUS` (never blindly READY).
3. Legacy path resumes for rows it still owns; rows migrated to the new path stay readable and are reconciled to a terminal state before the legacy path can re-claim them.
4. The additive tables can be left in place (old code ignores them).

## 5. Deployment package (NOT EXECUTED)

- **Image:** would be built from the RC27 runtime source with the flag wiring; **no image was built for this branch** (so no image digest exists).
- **Migration:** `migrations/runtime/0001_queue_isolation_flags.sql` (additive; run while publishers are active is technically possible, but requires the migration gate approval).
- **Preflight:** disk > 40 GiB, `quick_check` ok, no claim older than its lease, 4 publisher heartbeats, ACK queue < 200.
- **Health checks:** heartbeat per slot, posts in the last 10 minutes, no stale `sending` attempt, `ready_capacity > 0`.
- **Rollback script:** set the flag off and verify the legacy claim path resumes; no container restart required if the flag is hot.
- **Runbook:** enable `lanes` for slot 1 only -> observe 10+ min -> slots 2, 3, 4 -> any anomaly: flag off.

## 6. Known limitations

- The publisher integration into `publisher_v2.Publisher` is **not implemented** in this branch; only the flag engine, the queue prototype and the migration are.
- Hot reload of a *code* change still needs one coordinated restart; only the **flag** is hot.
- The migration has not been applied to any database outside tests.
