-- Benchmark-only FTS5 objects for M2. NOT part of the catalog contract and
-- NOT part of the M1 schema. Used to measure token search cost locally and on D1.
-- D1 FTS5 support must be verified on the remote database when authorized.
CREATE VIRTUAL TABLE IF NOT EXISTS catalog_fts USING fts5(
  filename,
  title,
  part_key,
  search_alias,
  tokenize='unicode61 remove_diacritics 2'
);

-- Optional external-content variant is intentionally not used: the benchmark
-- measures an independently populated index, not trigger write amplification.
