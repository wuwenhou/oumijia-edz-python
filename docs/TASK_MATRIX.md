# Task matrix
| Phase | Work | Status |
|---|---|---|
| 1 | StateV2, schema migrations, atomic claims and offline unit tests | implemented; integration pending |
| 2 | File-only history/live scan, per-source checkpoints, 24h scan | offline scanner implemented; live adapter and schedule pending |
| 3 | Destination inventory from verified manifests, fail-closed coverage | offline module and tests written; execution and Telegram adapter pending |
| 4 | Download manager, brands, group limits, 20 GiB disk reserve | pending |
| 5 | 7z batches of 20, multipart group, strict Part, single-part byte preservation | pending |
| 6 | Two real publisher identities, shared SQLite, FloodWait, reconciliation | pending |
| 7 | Durable receipts, safe unlink, crash fault injection | pending |
| 8 | Authorized Telegram control, manual links, explicit UPDATE FILE | pending |
| 9 | Full Python 3.12 image tests and deployment gate | pending |
Do not install backup scheduler or deploy live until approved.
