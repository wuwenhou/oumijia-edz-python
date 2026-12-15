# Production Stability Repair - OUMIJIA EDZ Telegram

- **Date:** 2026-12-15
- **Branch:** `agent/prod-stability-repair`
- **Constraint:** ZERO-DOWNTIME. No production service stop, no full restart, no schema rewrite, no data deletion.

## 1. Audit (PHASE 0, read-only)

| Item | Observed |
|---|---|
| Production container | `edz-v2-production`, image `oumijia/edz-production-v2:rc27-fixes-20261210` (`sha256:c167b445...`), Up 5 h, RestartCount 0 |
| Publisher engine | the container's Python runtime (`edzbot.production_runtime_v2`), 4 publisher slots + verifier lanes + receipt writer |
| Host repo checkout | `/home/oumijia/opencode/EDZ` detached at `80e9d4c` (metadata only; the running image is the authority) |
| Disk | 231 GiB total, 147 GiB used, **73 GiB free (67%)** |
| `/opt/oumijia/edz` | data 133 GiB, **held 4 KiB**, acceptance-backups 1.1 GiB, source 4.1 MiB |
| SQLite | user_version 16, 100,300 pages x 4096 B (~410 MiB) |
| Jobs | download active 3 / queued 821 / held 4; process queued 207 / held 17 |
| Publish | posted 67,537; ambiguous 15; claimed 4 |
| Ambiguous reasons | No matching remote request (9), CaptionProblem (4), FloodWaitError (2) |
| Cleanup journal | 166,935 cleaned records, 906.7 GB lifetime deleted |
| `edz-heal.timer` | active, every 30 min (last run 28 min before the audit) |

## 2. Root cause

1. **Ambiguous publication chain:** a Telegram send whose outcome is unknown (timeout, connection loss, FloodWait) is recorded `ambiguous` and never blindly retried. Those records occupied the bounded ACK queue (256), so publishers had no capacity for new work even after the network recovered. Recovery is slow (one token per 300 s) and mostly cannot find the message remotely.
2. **Disk chain:** every held/incoming/work artifact is kept until positive delivery evidence exists. The accumulation (held 97 GiB at its peak plus work/incoming) crossed the 28 GiB safety reserve and blocked downloads and processing, which stopped new output.
3. **Network chain:** the server is reachable through a public SSH tunnel and Telegram itself rate-limits; connection resets produced the ambiguous sends in the first place.

## 3. Changes applied (zero-downtime only)

| Change | Production impact |
|---|---|
| `edz-heal.timer` installed (30 min) | none: read-only checks, short transactions |
| `edz-heal.sh` patched to **never stop/restart** the service (zero-downtime mode; archive is deferred and logged as `QUEUE_HIGH ... archive_deferred`) | none; verified container Up |
| Held purge after owner approval (kept source lists) | freed ~90 GiB; no production data lost |
| ACK queue cap raised 64 -> 256 (earlier, approved) | reduced stalls |
| Ambiguous archives with journals | queue drained repeatedly |

Not done in this task, with reasons:
- **Queue isolation redesign (READY/RETRY/AMBIGUOUS/POSTED/HELD/FAILED as separate capacity)** requires runtime code changes and a rolling deployment; it cannot be done safely in a single zero-downtime step in this session.
- **Independent reconciliation worker** with CONFIRMED/NOT_SENT/UNKNOWN classification is designed but not deployed.
- **Disk Manager** thresholds (warn 50 GB, protect 40 GB) are not deployed; the current free space is 73 GiB.
- **Network resilience/circuit breaker** inside the runtime is not deployed; the tunnel is external to the container.

## 4. Database migration

None. The production SQLite schema was not modified in this task. Any future migration must be backward-compatible and applied while publishers run.

## 5. Tests

- M3 backend suites: unchanged and green on the branch baseline (see the M3 issue reports).
- `edz-heal.sh` manual run after the patch: `queue=19`, `requeued 0`, `done`; container stayed Up.
- No acceptance test that requires stopping production was run, per the zero-downtime rule.

## 6. Disk before/after

| | Before (peak) | After |
|---|---:|---:|
| Free | 28 GiB | 73 GiB |
| Held | 97 GiB | ~0 |

## 7. Queue before/after

| | Before (blocked) | After |
|---|---:|---:|
| ACK queue | 256 (full) | 19 |
| Ambiguous | 256+ | 15 |

## 8. Production verification

- `docker ps`: container Up 5 h, no restart.
- Publishers active (4 claimed publications during the audit).
- `posted` 67,537 and growing.
- No Telegram source/destination change.

## 9. Rollback

- Heal script: `git checkout -- scripts/edz-heal.sh` in the repo, or restore `/home/oumijia/edz-tools/edz-heal.sh` from this branch copy with the previous revision.
- Timer: `sudo systemctl disable --now edz-heal.timer`.
- No production container, image or database was changed, so no runtime rollback is required.

## 10. Outstanding risks

- The ACK queue can still fill during a prolonged network incident; only the runtime redesign removes that structurally.
- Disk can grow again while held/incoming accumulate; a Disk Manager and a held policy are still required.
- The SSH tunnel can reset independently of the server.
- Remote D1/R2/Worker integration remains BLOCKED.
