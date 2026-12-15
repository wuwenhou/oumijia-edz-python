# Local-only D1 emulator harness (Wrangler/Miniflare)

LOCAL ONLY. Never use `--remote`, never log in, never create a Cloudflare resource.
The database id is a placeholder used only by the local emulator.

## Run

From `tools/catalog_benchmark/d1_local/`:

```bash
npx --yes wrangler@latest d1 migrations apply oumijia-edz-m2-validation-20261212 --local
npx --yes wrangler@latest d1 execute oumijia-edz-m2-validation-20261212 --local --json --command "PRAGMA foreign_key_list(catalog_delta_batches)"
npx --yes wrangler@latest d1 execute oumijia-edz-m2-validation-20261212 --local --json --command "INSERT INTO client_versions VALUES('1.5.0.0.0',1.5,0,0,0)"
```

Expected: the migration applies; the FK list contains `catalog_schema_cohorts`; the fractional insert is rejected.

## What this proves and does not prove

- Proves: Wrangler/Miniflare local emulation behavior for the checked statements.
- Does not prove: Cloudflare D1 production semantics, quota, remote storage, or the remote database. Remote D1 remains BLOCKED.
