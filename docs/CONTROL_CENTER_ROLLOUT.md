# OUMIJIA EDZ – Control Center rollout

Baseline: b5c6b85, production Python V2. Preserve SQLite v16, sessions, source IDs, destination receipts, filename dedup, archive original EDZ, existing recovery and Telegram cooldown.

## Requirements recovered
- 28 Nov: submit Telegram links, track completion/state/errors, command console, dashboard, weekly SQLite and source backup.
- 1 Dec: per-module visibility, sources, queue, download, publishers, errors, pause/resume, scan, update; checkpoint and held/ambiguous safety.
- 3 Dec: Vietnamese inline dashboard with 16 sections, actual buttons, not raw flags.
- Older design documents: system metrics, speed, retry-safe, health, alert aggregation, backup verification. These are requirements to finish, not verified live capabilities.

## Increment 1
Vietnamese dashboard (16 pages), actual callback queries, existing command compatibility, confirmed six administrative actions with 120-second expiry, chat/user whitelist and existing durable replay journal. Repeated clicks reuse the initiating confirmation update identity. Read-only queries for current job names/byte progress, output counts, per-slot publication, storage, inventory/caption, heartbeat, backup status and error reasons. Reports remain every 15 minutes. No schema migration or pipeline algorithm change. 

## Next increments
1. Validate on live Telegram: all screens, stale/foreign callbacks, pause/resume only in maintenance window, replay and restart, long filenames, flood handling. Offline smoke tests before container replacement.
2. Rate-limited notification outbox and digest for source completed, held, flood, disk warning/recovery, heartbeat stale, backup success/failure. Store event identity and durable delivery outcome; no secrets, no repeated alerts per worker.
3. Accurate CPU usage from cgroup delta; measured throughput, ETA only with adequate sampling, download reservation, archive batch and waiting volumes; paginated file-level detail. Never fabricate availability or progress.
4. Manual source additions, direct link, updates and safe retry review. Check two-reader access and source/control overlap; never bypass protected documents or re-send uncertain outcomes. Keep source backup weekly host timer and restore test as a separate acceptance gate.
5. Long-run acceptance: 24h with no SQLite lock storm; no duplicate posts; bounded disk; incidents and old ambiguous visible; recovery from restart, disconnect, FloodWait, disk reserve, incomplete multipart, malformed EDZ, permission failure, and backup restore. No reset or mass deletion.

## Failure matrix
- FloodWait/FloodPremiumWait: honor shared cooldown; no forced retry; explain remaining time.
- No positive remote proof: ambiguous/held, retain files, rotate reconciliation; no re-send.
- Known unsent rate limit: release claim only with positive transport evidence.
- Disk reserve: show threshold; retain unconfirmed local file.
- SQLite busy/I/O/corruption: detailed logs, preserve backups; no live repair.
- Source permission / protected file / incomplete multipart / invalid archive: hold or wait; never guess or bypass.
- Unauthorized callback: no data disclosure, no state changes. Stale action: expire; replay: existing audit result.
- Bot API connection/expired callback: preserve command journal, retry polling; no automatic repeat of mutations.
- Backup failure: report state; never claim success without validated backup.
