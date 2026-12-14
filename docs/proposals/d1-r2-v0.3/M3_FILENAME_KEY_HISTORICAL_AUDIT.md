# Read-only audit for historical filename_key_v1 values

**Purpose:** determine whether every persisted M1/D1 `catalog_artifacts.filename_key_v1` can be reproduced by the pinned Unicode 15.1 candidate from `filename_original`.

This is an audit tool only. It never updates, deletes, inserts, migrates, renames or backfills rows. There is deliberately no repair flag.

## Run against a local SQLite copy

Use a local file that has been exported/copied under your normal backup procedure; do not point this at a production License Server database or a live/remote D1 resource.

```bash
python -m edzbot.filename_key_audit --database ./catalog-m1-copy.sqlite
```

The tool opens SQLite using URI `mode=ro`, enables `PRAGMA query_only=ON`, starts a read transaction, verifies the required columns, then scans every `catalog_artifacts` row in BINARY ID order.

The key helper also fails closed unless the running Python interpreter reports `unicodedata.unidata_version == 15.1.0`; the lowercase table alone is not sufficient to claim the full NFC + lowercase contract. The supported CI runtime is CPython 3.13 / UCD 15.1.0.

It emits one JSON report with:
- total / matched / mismatched / invalid row counts;
- classifications for prefix-in-wire, historical Python full lowercase, SQLite ASCII-only lowercase and unexplained mismatches;
- a deterministic SHA-256 digest of the audited source values and decisions;
- at most 25 mismatch samples by default (adjustable with `--max-samples`);
- `actions_taken: []` as an explicit no-write assertion.

Exit codes: `0` all rows match; `2` mismatches require review; `3` database/schema/read failure; `4` empty table (not a pass).

## Interpretation

- `MATCH`: every physical stored value equals the candidate prefixless key.
- `REQUIRES_REVIEW`: at least one historical row differs. Do not enable readers/exports based on this audit.
- `STORED_WITH_WIRE_SENTINEL`: stored value equals the candidate with `@edz-file:` added.
- `PYTHON_FULL_LOWER_LEGACY`: stored value matches NFC + CPython full `str.lower()`, but not the pinned one-scalar candidate.
- `SQLITE_ASCII_LOWER_LEGACY`: stored value matches NFC + ASCII-only lowercase, but not the pinned candidate.
- `KEY_MISMATCH`: no known legacy form explains the stored value.

A mismatch report is evidence only. Any reindex/backfill must be separately designed, reviewed, versioned, backed up and explicitly approved. Never silently overwrite historical keys.

## Validation

`tests/test_filename_key_audit.py` builds synthetic SQLite databases and verifies no-write behavior, deterministic reporting, bounded samples, legacy classification and non-zero exit on mismatch. It does not read any production data.


## Implementation and CI evidence

The read-only command is implemented in `edzbot/filename_key_audit.py` and invoked with `python -m edzbot.filename_key_audit --database <local-copy.sqlite>`. It was tested only against synthetic temporary SQLite databases.

Backend CI run [49195127277](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49195127277) passed **84 tests + 65 subtests** on CPython 3.13.18. The suite includes the audit tests for:
- all-match and empty-database status;
- Python full lowercase, SQLite ASCII lowercase, sentinel-prefixed and unexplained mismatches;
- Windows-style basename extraction;
- BLOB/malformed SQLite values;
- bounded samples and deterministic digest; and
- read-only connection / unchanged DB bytes.

**No production or historical database has been scanned.** The tool does not write or repair data.