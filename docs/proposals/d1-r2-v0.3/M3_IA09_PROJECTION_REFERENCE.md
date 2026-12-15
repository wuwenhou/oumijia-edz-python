# IA-09 projection reference materializer — local-only candidate

**Status: REFERENCE CODE / MOCK-TESTED / NOT FROZEN.**  
**No D1/Worker route/exporter exists.** The reference code does not connect to SQLite, D1, R2, the License Server or customer traffic.

## Scope

edzbot/catalog_projection.py contains a pure local implementation of parts of IA-09:
- reduce v_catalog_searchable to eligible artifact/publication/version anchors;
- require exactly one PRIMARY relation and expand all PRIMARY/RELATED links;
- form record_id = version_id + ':' + product_id and fail duplicate identities;
- hide a quarantined RELATED product as is_conflict_hidden=1 and make that relation non-downloadable;
- derive download capability by version, not by product, because D1 v_catalog_downloadable is built from v_catalog_searchable, whose rows are PRIMARY-only;
- apply the D1 C8 availability mapping; and
- build sorted contiguous row-count shards with a required caller-supplied cap.

This is a reference for conformance tests, not the final projection query or byte-size partitioner. The row-count cap is supplied by each test; it is not a production capacity recommendation.

## Critical relational rule

The D1 view v_catalog_searchable contains relation_type='PRIMARY' only. The exporter must take distinct catalog_artifact_id, publication_id, version_id anchors from that view, then join artifact_product_links to expand RELATED rows.

Likewise v_catalog_downloadable returns the PRIMARY product_id because it selects from v_catalog_searchable. For a RELATED catalogue row, do not require d.product_id = related.product_id; instead require an EXISTS match on the same version_id. A RELATED product quarantine still hides that relation and forces download_capable=0.

## Tests

tests/test_catalog_projection.py covers:
- PRIMARY/RELATED expansion from a PRIMARY-only eligibility anchor;
- version-level downloadability applying to a valid RELATED association;
- quarantined RELATED relation hidden and non-downloadable;
- primary quarantine, duplicate PRIMARY, duplicate record identity and duplicate version ID fail-closed cases;
- C8 availability state mapping;
- deterministic record ordering and contiguous shard ranges.

The source and tests are added to the no-deploy Backend CI workflow. These tests use synthetic in-memory values only.
