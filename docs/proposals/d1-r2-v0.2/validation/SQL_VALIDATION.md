# Local SQL Validation — v0.2

- SQLite runtime: 3.46.1
- Schema execution: PASS
- Tables created: 17
- Indexes created: 47
- Fail-closed defaults (`is_searchable=0`, `is_downloadable=0`): PASS
- Exact version-to-SHA composite foreign key: PASS
- Validation evidence with wrong SHA rejected: PASS
- `EPLAN_APPROVED` missing tool/version/operator/evidence URI rejected: PASS

**Limits:** local SQLite success does not establish Cloudflare D1 compatibility, target-account quotas, D1 transaction behavior, FTS requirements, scale performance, or production suitability. D1 runtime testing remains mandatory.
