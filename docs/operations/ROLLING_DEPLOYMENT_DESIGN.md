# Rolling Deployment Design

- **Status:** DESIGN ONLY. No production change was made.
- **Constraint:** zero downtime; never start a second publisher against the same production queue.

## 1. Verified topology (decisive)

The production audit shows **one** container `edz-v2-production` running **one** Python process (`edzbot.production_runtime_v2`) that hosts the four publisher slots as **asyncio coroutines** sharing one SQLite database and one Telethon client set. The "four bots" are four Telegram bot identities inside one process - **not four independent processes or services**.

Consequence: there is no per-publisher process to replace. A rolling replacement of one publisher as a separate binary is **impossible** in the current architecture. `docker restart` restarts all four at once; `docker rm/run` replaces the whole runtime.

## 2. Options

| Option | Downtime | Risk | Verdict |
|---|---|---|---|
| A. In-process versioned lanes | none | needs dual-code compatibility inside one process | recommended first step |
| B. Blue/green containers with two SQLite writers | none claimed | two writers on one DB violates single-owner invariants | **rejected** unless the data layer gets an ownership lease and the old runtime is drained |
| C. Stop -> replace image -> start | ~1 min | violates the zero-downtime rule | only with explicit owner approval |

## 3. Recommended smallest viable solution (Option A)

1. All schema changes are additive and backward compatible (new tables/columns with defaults; old code ignores them).
2. New publisher logic ships behind a runtime flag (`EDZ_QUEUE_ISOLATION_V1`), default off, inside the **existing** process.
3. Leases guarantee one owner per publication across old and new code (the prototype `publication_claims` table).
4. Handover: enable the flag for slot 1 only; verify slot 1 health and that slots 2-4 still publish; then 2, 3, 4 one at a time. No process restart is required - the runtime reads the flag at worker start.
5. In-flight protection: a publication claimed by old code is not claimable by new code (lease PK), and vice versa.
6. Rollback: set the flag off and let new-code claims drain to AMBIGUOUS/complete; the old path still reads the legacy tables.

If a runtime change cannot be hot-loaded (flag read once at startup), then the smallest deployment is a **single whole-runtime restart at a handover point**, which needs explicit owner approval; otherwise production stays as is.

## 4. Version compatibility

- Old and new code share the database: new tables are additive; the legacy `publish`/`publish_attempts` rows stay authoritative until the switch.
- New lease states are ignored by old code (it never reads them).
- Evidence is append-only, so an old reader sees a consistent prefix.

## 5. Health checks before replacing the next slot

- publisher heartbeat for the slot,
- no claim older than its lease,
- `ready_capacity() > 0` and posts continue in the last 10 min,
- SQLite `quick_check` ok,
- disk above the protection threshold.

## 6. Exact blocker

The runtime reads its feature flags at worker start, so a rolling *code* change needs either hot-reload support or one coordinated restart. Until that is built and tested, zero-downtime code replacement is **not possible**; only external, non-runtime changes (timers, monitoring, disk cleanup) are safe.
