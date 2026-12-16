# Incident 2026-12-16 - network loss + reservation deadlock

- **Branch:** `agent/incident-network-auto-recovery-20261216`
- **Constraint:** zero downtime; production container was never restarted for this incident.

## Symptom

Publishers stopped and downloads/processing showed 0 active jobs while the host had Internet again.

## Diagnosis (live, read-only)

| Layer | Result |
|---|---|
| Host Internet / DNS / Telegram TCP | OK (api.telegram.org 302, DNS resolves, TCP 443 in 0.28 s) |
| Container DNS + TCP to Telegram | OK |
| Container | `edz-v2-production`, Up 29 h |
| Flood deadlines | past (no active FloodWait) |
| Disk | 75 GiB free, yet admission blocked: `DISK_ADMISSION_V18_BLOCKED stage=download available_bytes=-1297825806` |
| Volume plans | 8 admitted groups holding 86.99 GB; 13 of their members `held` = **51.07 GB reserved by jobs that cannot run** |

Root cause: a self-deadlock. Held multipart members keep their admitted-group disk reservation, which drives admission negative, which prevents every download from starting. The production container was healthy; the pipeline was blocked by its own reservation accounting after the network outage produced held downloads.

## Recovery action (no restart)

1. Un-admitted the 5 groups containing held members (reversible; the download manager re-admits when space allows; no data deleted).
2. Result: 3 downloads active, processor active, no admission warnings.

## Before/after

| Metric | Before | After |
|---|---|---|
| download active | 0 | 3 |
| process active | 0 | 1 |
| admitted group reservation | 86.99 GB | 33.66 GB |
| admission | negative | positive |

## Supervisor extension (zero downtime)

`/home/oumijia/edz-tools/edz-heal.sh` (systemd `edz-heal.timer`, 30 min) now also:
- runs `edz-unadmit-deadlocked.py` to relieve the reservation deadlock automatically;
- requeues downloads held by network errors;
- never stops or restarts the production service (archive is deferred while queue high).

## Modified files / units

- `/home/oumijia/edz-tools/edz-heal.sh` (host, versioned in this repo as `scripts/edz-heal.sh`)
- `/home/oumijia/edz-tools/edz-unadmit-deadlocked.py` (host)
- `edz-heal.timer` / `edz-heal.service` unchanged.

## Rollback

- Restore the previous heal script from git history, or `sudo systemctl disable --now edz-heal.timer`.
- Re-admit any group with `UPDATE volume_plan SET admitted=1` (the manager does this automatically when space allows).

## Remaining risks

- Held members still reserve until their group is re-admitted or their downloads retry.
- A runtime-level fix (bound group reservations) still needs a rolling deployment and separate approval.
- The SSH tunnel can drop independently; the production container keeps running with its restart policy.
