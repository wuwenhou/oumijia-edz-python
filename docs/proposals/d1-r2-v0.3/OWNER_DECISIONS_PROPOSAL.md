# OUMIJIA EDZ Library v2 — Owner Decision Sheet (D-01..D-10)

**Status:** Proposed defaults for Owner approval. Nothing below is approved until the Owner explicitly says so.

| ID | Recommended selection | Why this is the safer default |
|---|---|---|
| D-01 | Make `SOURCE_ORIGINAL` searchable after identity/publication gates. UI wording: **Original source file — EPLAN import not independently verified.** | Provides catalogue coverage without claiming EPLAN validation. |
| D-02 | Hide `STRUCTURAL_ONLY` until persisted SHA-bound structural PASS exists and its label is approved. Then show **Package structure checked — EPLAN import not confirmed.** | Prevents an unsaved tool run becoming customer-facing validation. |
| D-03 | Use a supported EPLAN-version matrix. Store exact version/build/environment per validation event. | Supports multiple EPLAN releases without implying universal approval. |
| D-04 | Choose latest using trusted confirmed publication time; tie-break by destination ID then message ID. Keep older outputs. If timestamp is not trustworthy, do not auto-select. | Deterministic and auditable; never misuse `publish.updated_at`. |
| D-05 | Preserve same-filename/different-SHA candidates separately, but quarantine/hide them until review. Never overwrite. | Retains history while preventing ambiguous files from being presented as equivalent. |
| D-06 | Design for snapshot + deltas. First release may ship a full SQLite snapshot; enable deltas after benchmark and replay/rollback tests. | Lowers initial implementation risk while retaining the required sync path. |
| D-07 | Reserve idempotently before issuing URL; commit quota when client reports matching SHA-256 and size; release/expire failures. Treat confirmation as a client assertion. | Keeps direct R2 transfer without routing EDZ bytes through an application server. |
| D-08 | Either complete proof branch can qualify. If both exist for the same message, require exact agreement; any incomplete/conflicting record is quarantined pending reconciliation. | Avoids arbitrary precedence and conflicting proof override. |
| D-09 | Add operator-only `UNPROVEN_ARCHIVED`; preserve history and files; exclude from capacity only after explicit Owner command; never label sent. | Frees capacity without destroying evidence or misrepresenting delivery. |
| D-10 | Add append-only runtime structural validation writer; restrict EPLAN evidence writer to authorized operator/controlled runner. No free-text approval shortcuts. | Makes validation levels real while controlling who may assert EPLAN test success. |

## Important caveat

These are design recommendations only. D-09 requires a separately reviewed runtime task. D-07 requires the License Server quota authority and idempotency model. D-03 and D-10 require validation evidence to be version/build-bound and append-only. D-04 cannot be implemented correctly until `catalog_artifact_id`, `version_id` and product-level grouping have unambiguous meanings.
