# Network auto recovery

## Implemented (external supervisor, zero downtime)

`edz-heal.timer` runs `edz-heal.sh` every 30 minutes:
- checks the service is running (never stops/restarts it);
- logs the ACK queue level and defers archiving in zero-downtime mode;
- un-admits volume groups whose members are held (reversible deadlock relief);
- requeues downloads held by `ConnectionError`/`TimeoutError`/`OperationalError`.

## Runtime behavior

The EDZ runtime already has its own retry/backoff and FloodWait handling; it reconnects Telethon clients and resumes claims when dependencies allow. Network and admission recovery cooperate: admission is reopened first, then downloads resume, then processing, then publishing.

## Test status

- Host-level connectivity checks (Internet, DNS, Telegram TCP, container DNS/TCP): PASS on 2026-12-16.
- Offline simulation of Internet/DNS/Telegram/Docker loss against the live runtime: NOT RUN (would require changing the production network; forbidden by the zero-downtime rule).
- Tunnel loss: the SSH management tunnel is independent of the production container; it was observed down and recovered, with production unaffected.

## Remaining risks

- A held member still reserves until its group is un-admitted; the timer handles this within 30 minutes.
- FloodWait is never bypassed.
- Ambiguous publications are never resent without evidence.
