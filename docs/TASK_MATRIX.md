# Task matrix
| Phase | Work | Status |
|---|---|---|
| 1 | StateV2, schema migrations, atomic claims and offline unit tests | implemented; integration pending |
| 2 | File-only history/live scan, per-source checkpoints, 24h scan | offline scanner implemented; live adapter and schedule pending |
| 3 | Destination inventory from verified manifests, fail-closed coverage | server regression 136 passed; real adapter pending |
| 4 | Download manager, brands, group limits, 20 GiB disk reserve | server regression 148 passed; real adapter pending |
| 5 | 7z batches of 20, multipart group, strict Part, single-part byte preservation | server regression 159 passed; real archive validation pending |
| 6 | Two real publisher identities, shared SQLite, FloodWait, reconciliation | server regression 171 passed; real adapter pending |
| 7 | Durable receipts, safe unlink, crash fault injection | server regression 185 passed; runtime wiring pending |
| 8 | Authorized Telegram control, manual links, explicit UPDATE FILE | offline dispatcher and update publisher; 13 tests written; server regression and transport pending |
| 9 | Full Python 3.12 image tests and deployment gate | pending |
User update: monthly GitHub source-only backup plus manual /backup approved; install host timer after credentials, permissions and acceptance checks. No automatic runtime data or SQLite backup. 72-hour completed splitter scratch retention added. Production activation still gated.

Additional user requirements: monthly backups of both approved Docker images to private GHCR; centralized HELD diagnostics at /data/held (host /opt/oumijia/edz/held), read-only SFTP access for administrator. Modules, templates and 10 tests written; Phase 9 maintenance scheduling and real backup/restore acceptance pending.
