# Stability hardening deployment and rollback (2026-12-16)

## Image (final)
`oumijia/edz-production-v2:stability-hardening-v23-20261216`
digest `sha256:b4b07b468c70f8ae9dfd4d08f8f60a801ce378e506d52803573f9582db4eb3f4`

v22 digest `sha256:4947abd9814d053d61c826c17160b180c75a520542d52a8b4c0196e9c5dc7f88`
was superseded by v23 after finding the same full-size reservation formula a
third time in `Processor._download_reserved()` (it produced a false
`Insufficient processing headroom` and stalled the processor). v23 fixes that
by using the live active `reserved_bytes` only.

Built from `reservation-fix-20261216` (which already carried the disk-admission
reservation fix) with these overlays:

* `edzbot/retire_unproven_v1.py` (new)
* `edzbot/publisher_v4.py` (retired-token exclusion + stats)
* `edzbot/production_runtime_v2.py` (retire worker + legacy reconcile guard)
* `edzbot/download_manager.py` (per-member reservation, file-reference reset)
* `edzbot/disk_admission_v18.py` (telemetry corrected)

## Deploy procedure used (one coordinated restart, owner-authorized)
```bash
# Preflight + backup (integrity_check ok)
docker run --rm -v /opt/oumijia/edz/data:/data <image> python -c "..."  # sqlite backup

docker stop -t 60 edz-v2-production
docker rename edz-v2-production edz-v2-production-v21-rollback
docker run -d --name edz-v2-production --restart unless-stopped \
  --read-only --tmpfs /tmp:rw,nosuid,nodev,size=512m,mode=1777 \
  --memory 5g --cpus 2 --security-opt no-new-privileges \
  --log-opt max-size=20m --log-opt max-file=5 \
  --env-file /home/oumijia/edz-env-restore2 \
  -v /opt/oumijia/edz/data:/data -v /opt/oumijia/edz/held:/data/held \
  oumijia/edz-production-v2:stability-hardening-v22-20261216 \
  python -m edzbot.production_runtime_v2
```

Backups: `/data/backups/before-stability-hardening-20261216T133231Z.sqlite3`,
`/data/backups/before-v22-20261216T134317Z.sqlite3`.

## Rollback
```bash
docker stop -t 60 edz-v2-production && docker rm edz-v2-production
docker rename edz-v2-production-v21-rollback edz-v2-production
docker start edz-v2-production
```
Older images/containers (`edz-v2-production-resfix-rollback`,
`edz-v2-production-rc27f-rollback`, RC17-RC26) remain on the host. Rolling back
restores the previous image; the `retired_unproven` marker table is additive and
ignored by the old runtime.

## Post-deploy evidence (live)
* Container Up, 0 restarts, no Traceback/ERROR.
* `retire_unproven` worker retired all 235 stranded tokens.
* `download_available_bytes` changed from negative to **+33.09 GiB**;
  `download_budget_exhausted=false`.
* `posted` grew `70 744 -> 70 863` in ~4 min (~123 sends/5 min).
* 3 downloads active, 817 queued; queue drains itself without manual archive.
* Processor resumed (1 active) after v23 removed the false headroom block;
  `posted` grew `70 886 -> 71 001` in ~4 min (119 sends/5 min).
* Automatic retirement also caught 2 more stranded tokens after v23
  (`retired` 235 -> 237); effective queue stays ~12 slots.
* Heal script (`/home/oumijia/edz-tools/edz-heal.sh`) now calls the retire module
  and requeues `FileReferenceExpiredError` downloads after clearing only the
  stale `document_id`: held downloads fell `14 -> 4`.

## Residual, owner-decision items (not system bugs, not auto-retried)
* 4 downloads held with `ValueError` and large durable partials - retries already
  exhausted (5-6 attempts); content-level, no blind requeue.
* 1 process held with `edzsplit exit=3` (missing document inside source archive);
  4 process held with `ValueError: Malformed Part key` (malformed manifest).
  Validation is intentionally strict; relaxing it is an owner decision.
* Disk: `/data/incoming` ~130 GiB, ~61 GiB free. Capacity policy unchanged
  (20 GiB reserve + 8 GiB headroom); cleanup is conservative by design.
* FloodWait and ambiguous-publication semantics are unchanged; nothing is
  resent and no publication state is fabricated.
