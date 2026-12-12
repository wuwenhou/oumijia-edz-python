# OUMIJIA EDZ Library v2 — Owner Decisions Review (Section 15)

- **Task:** PHASE 1.5 / AGENT-02 / GitHub Issue #3
- **Contract:** `docs/OUMIJIA_EDZ_Library_v2_Data_Contract_v1.1.md`
- **Contract provenance:** local git commit `1ff03b0c08b2ca006dabfe74006736fda09f289e` (not pushed to GitHub at review time); file SHA-256 `d294a97286ff1233783d63c986195d5978aab9662a70ab51c8835e74fea5b25f`. Verified read-only on Ubuntu at `/home/oumijia/edz-contract-clone/docs/OUMIJIA_EDZ_Library_v2_Data_Contract_v1.1.md`.
- **Backend v2 source reviewed:** branch `chatgpt/rc27-independent-publish-20261208`, commit `1b15b116f604977885cbec968de84f1f20be7899`.
- **Reported production image base:** `3d3c630`. Image-to-source provenance is **NOT VERIFIED**; nothing in this document assumes they are identical.
- **Status of every recommendation below:** a recommendation only. **No decision here is approved by the Owner.** The Owner must decide explicitly.

## Method and constraints

- Read-only review: no production database, no Telegram session, no `.env`, no Docker/service changes.
- Exact decision wording is copied from Section 15 of Contract v1.1 (10 items: 7 from v1, 3 added in v1.1).
- The contract does **not** enumerate a formal option list for any decision. Where the wording implies options, they are listed as "options implied by the wording" and marked as such. No option is invented beyond that.
- Evidence references: source lines from rc27 (`edzbot/...`) and contract sections.
- States used: `OWNER DECISION REQUIRED`, `ALREADY DECIDED` (only if an Owner statement exists in repo/contract), `BLOCKED` (cannot be decided without missing information).

**No decision in this register is `ALREADY DECIDED`.** No Owner-approved decision text exists in the reviewed repository or contract for these 10 items.

## Register (10 decisions)

| ID | Decision (short) | State | Recommended safe default (not approved) | Affects |
|---|---|---|---|---|
| D-01 | SOURCE_ORIGINAL customer visibility | OWNER DECISION REQUIRED | Visible with explicit "EPLAN not verified" label | eligibility, API, Windows |
| D-02 | STRUCTURAL_ONLY visibility/label | OWNER DECISION REQUIRED | Not customer-visible until structured evidence exists; then visible with label | validation, API, Windows |
| D-03 | EPLAN version: one version or matrix | OWNER DECISION REQUIRED | Version matrix, version stored per evidence record | validation evidence, schema |
| D-04 | Default/latest version selection | OWNER DECISION REQUIRED | Latest confirmed publication time, deterministic tie-break, keep all versions | versioning, schema, client |
| D-05 | Filename conflicts: coexist or hide | OWNER DECISION REQUIRED | Coexist as versions, `is_searchable=0` until manual review | identity, dedupe, schema |
| D-06 | First release: snapshot+deltas or measured format | OWNER DECISION REQUIRED | Full snapshot first, deltas after benchmark | distribution, R2, client |
| D-07 | Charge on client SHA confirm or stronger event | OWNER DECISION REQUIRED | Charge on verified client confirmation with idempotency; document it is an assertion | quota, license API |
| D-08 | Evidence precedence LEGACY vs ACK_V24 | OWNER DECISION REQUIRED | Both branches, fail-closed on disagreement; ACK label only when identity validates | evidence, eligibility, quarantine |
| D-09 | Retiring unprovable ambiguous publications | OWNER DECISION REQUIRED | Terminal archived state, excluded from capacity only after explicit command, never "sent" | runtime capacity, quarantine |
| D-10 | Add structured validation writers, and who may call them | OWNER DECISION REQUIRED | Runtime writer for STRUCTURAL (append-only), operator-only for EPLAN | validation, schema, security |

---

## D-01

1. **Exact wording (v1.1 §15.1):** "Whether all `SOURCE_ORIGINAL` files are customer-visible by default, or some require an additional manual review."
2. **Why it exists / evidence:** `SOURCE_ORIGINAL` means `generated = 0` with a matching `output_validation.sha256` (Contract §6; `processor_v2.py:302-316` records the row). It says nothing about EPLAN import. The Owner must decide whether "original source" alone is enough for customers to see it.
3. **Options (implied by wording only; no formal list in contract):** (a) all visible by default; (b) some visible only after manual review; (c) hidden by default. The contract defines no sub-criteria for "some".
4. **Impact:** eligibility view; `is_searchable`/`is_downloadable` defaults (`0001_catalog_schema.sql:49,99-100`); DTO/validation label (§12-13); Windows ranking; no license/R2 impact for visibility, but downloadability still needs blob availability.
5. **Recommended safe default:** visible searchable, but **not** labeled as validated: "Original source file; EPLAN import not independently verified by this status." Manual review is added only for records whose metadata or identity is contradictory. Trade-off: more catalog coverage vs. users may assume originals are safer than generated files.
6. **State:** OWNER DECISION REQUIRED.

## D-02

1. **Exact wording (§15.2):** "Whether `STRUCTURAL_ONLY` is customer-visible by default and how it is labeled in the UI."
2. **Why:** structural validation is weaker than EPLAN import; today no structured structural evidence exists (no persisted validator/version/PASS bound to SHA), so no record could honestly carry this level (Contract §6, §6.3).
3. **Options (implied):** visible with label / hidden / visible only after manual review; label wording.
4. **Impact:** validation_evidence constraints (`0001_catalog_schema.sql:176-205`), eligibility, API DTO, Windows UI badges.
5. **Recommended safe default:** `is_searchable=0` for `STRUCTURAL_ONLY` until the Owner defines the label; once structured evidence exists and the label is approved, make it visible. Trade-off: hides technically-checked files vs. avoids implying EPLAN approval.
6. **State:** OWNER DECISION REQUIRED.

## D-03

1. **Exact wording (§15.3):** "Whether `EPLAN_APPROVED` requires one designated EPLAN version or a supported-version matrix."
2. **Why:** EPLAN import success depends on the EPLAN version; the schema stores `tool_version` per validation record (`0001_catalog_schema.sql:189`), so both policies are representable.
3. **Options (implied):** single designated version / supported-version matrix. Contract defines neither list nor naming.
4. **Impact:** validation evidence cardinality; `EPLAN_APPROVED` CHECK (`:194-200`); search filters; customer wording ("tested in EPLAN 2026").
5. **Recommended safe default:** matrix, with the exact version stored and displayed per record; treat a single version as a matrix of one. Trade-off: more evidence rows vs. brittle approval that expires with each EPLAN release.
6. **State:** OWNER DECISION REQUIRED.

## D-04

1. **Exact wording (§15.4):** "How the default/latest version is chosen when the same exact `part_key` has multiple confirmed outputs."
2. **Why:** `publish.part_key` is PRIMARY KEY in the runtime (`state_v2.py:20`), so the runtime keeps only one publish row per Part; the catalog must preserve history separately (Contract §4.1, §8 rule 3).
3. **Options (implied):** explicit deterministic policy (e.g., latest confirmed publication time) vs. arbitrary row order. Contract mentions "for example, latest confirmed publication time".
4. **Impact:** `artifact_versions.is_current` needs a unique partial index (currently absent, `0001_catalog_schema.sql:98`); client default display; search ranking; withdrawal semantics.
5. **Recommended safe default:** latest confirmed publication timestamp (from evidence, not `publish.updated_at`), tie-break by destination message id; all older versions remain visible with `SUPERSEDED`. Trade-off: recency may not equal correctness; user can still pick older versions.
6. **State:** OWNER DECISION REQUIRED.

## D-05

1. **Exact wording (§15.5):** "Whether filename conflicts should coexist as separate versions or be hidden pending manual review."
2. **Why:** the canonical identity is the normalized filename; the runtime dedupes by name, not by bytes (`filename_inventory_v2.py:10-14`, publisher name gate `publisher_v2.py:194-208`).
3. **Options (implied):** coexist as versions / hidden pending review.
4. **Impact:** `catalog_artifacts.filename_key_v1` (no unique constraint, `0001_catalog_schema.sql:44-56`), quarantine codes, `is_searchable`, client display.
5. **Recommended safe default:** coexist as separate versions but `is_searchable=0` and a quarantine reason until a human decides; never overwrite. Trade-off: preserves evidence vs. no automatic customer exposure of conflicts.
6. **State:** OWNER DECISION REQUIRED.

## D-06

1. **Exact wording (§15.6):** "Whether the first release uses a full SQLite snapshot plus deltas or another measured format."
2. **Why:** 3 million rows is a target, not measured; SQLite+FTS5 sizes are unbenchmarked (Contract §11).
3. **Options (implied):** full snapshot + deltas / another measured format.
4. **Impact:** `catalog_snapshots`, `catalog_snapshot_shards` (`0001_catalog_schema.sql:251-267`), R2 layout (`catalog-snapshots/...` in R2 contract), Windows updater.
5. **Recommended safe default:** start with full SQLite snapshot (simple, atomic), add deltas only after benchmark and client updater are proven. Trade-off: bigger transfers vs. much lower implementation risk.
6. **State:** OWNER DECISION REQUIRED.

## D-07

1. **Exact wording (§15.7):** "Whether download completion is charged based on client SHA confirmation or a stronger server-verifiable transfer event."
2. **Why:** direct R2 downloads return a client assertion of the hash; the server cannot verify retention or import (Contract §10).
3. **Options (implied):** client SHA confirmation / stronger server-verifiable event (e.g., controlled transfer gateway).
4. **Impact:** license/quota tables are **MISSING** from the D1 candidate schema; API semantics; cost/bandwidth.
5. **Recommended safe default:** charge on client confirmation with idempotency key, and **document** it as an assertion, not proof; revisit a gateway if abuse is measured. Trade-off: cheap vs. weaker anti-abuse.
6. **State:** OWNER DECISION REQUIRED.

## D-08

1. **Exact wording (§15.8):** "Which evidence type wins when both `LEGACY_UPLOAD_PROOF` and `ACK_V24` exist for the same publication."
2. **Why / source evidence:** two independent writers exist: `publisher_v2.commit_upload_receipt()` writes `receipts`+`upload_proofs` (`publisher_v2.py:67-93`) after identity checks (`:283-308`); `ack_commit_v24.commit_ack()` writes `receipts`+`publish_ack_v24` (`ack_commit_v24.py:30-80`) and does not write `upload_proofs` (`:57-71`).
3. **Options (implied):** prefer LEGACY / prefer ACK / no precedence (both must validate). The contract does not define any.
4. **Impact:** eligibility branch, `evidence_type` label, quarantine `CONFLICT`, schema `publication_evidence.evidence_kind` (`0001_catalog_schema.sql:118-121`), DTO.
5. **Recommended safe default (detailed in "Cross-cutting analysis 1"):** do not use "winner takes all". A publication is eligible if **any** evidence branch fully validates; if **both** exist they must agree on part key, destination message id, SHA-256 and size, otherwise quarantine. Use `ACK_V24` as the display label only when its identity validates against the posted attempt; otherwise `LEGACY_UPLOAD_PROOF`. Trade-off: strictest and safest, but conflicting records stay quarantined instead of being auto-resolved.
6. **State:** OWNER DECISION REQUIRED.

## D-09

1. **Exact wording (§15.9):** "How unprovable ambiguous publications are retired (they currently block capacity indefinitely)."
2. **Why / evidence:** `publisher_v4_queue` keeps 46 unprovable records; capacity and pressure checks count them (`publisher_v4.py` usage/pressure), and the runtime never retires them. Observed effect: sending stalls when the queue is full.
3. **Options (implied):** keep forever / archive terminally and exclude from capacity / manual review. The contract does not specify mechanics.
4. **Impact:** runtime capacity, quarantine reason codes, operator workflow, cleanup gates (local files stay until evidence exists).
5. **Recommended safe default:** introduce a terminal operator-visible state `UNPROVEN_ARCHIVED` that (a) never claims the file was sent, (b) keeps all receipts/attempts/queue rows in history, (c) is excluded from capacity accounting only after an explicit Owner-run command, (d) keeps local files until a separate cleanup decision, (e) still allows low-rate background proof attempts. Trade-off: frees capacity vs. gives up automatic proof chances.
6. **State:** OWNER DECISION REQUIRED.

## D-10

1. **Exact wording (§15.10):** "Whether v2 should add structured structural/EPLAN validation writers, and who may call them."
2. **Why / evidence:** `edzsplit verify` runs (`archive.py:100-104`) but its result is not persisted; `approve_generated` (`publisher_v2.py:109-118`) is never called in v2; `approval` is free text (`state_v2.py:52`).
3. **Options (implied):** add writers or not; runtime vs. operator-only callers. No formal list.
4. **Impact:** `validation_evidence` table (already strong constraints, `0001_catalog_schema.sql:176-205`), assignment of `STRUCTURAL_ONLY`/`EPLAN_APPROVED`, security (who can approve).
5. **Recommended safe default:** add an append-only runtime writer for structural PASS evidence (validator name/version, SHA, timestamp) and an operator-only writer for EPLAN evidence. Trade-off: more code paths vs. makes the levels real instead of theoretical.
6. **State:** OWNER DECISION REQUIRED.

---

# Cross-cutting analyses

## 1. Evidence precedence: `LEGACY_UPLOAD_PROOF` vs `ACK_V24`

Facts:
- Both evidence types attach to the same remote identity `(destination_id, message_id, part_key)` through `receipts` (`state_v2.py:21`).
- ACK carries `filename`, `name_key`, `local_sha256`, `size_bytes`, `ack_at` and is committed atomically with `publish=posted` (`ack_commit_v24.py:30-80`).
- Legacy proof carries `sha256`/`size_bytes` and is written after a receipt identity check; it does not record a filename.
- Neither proves EPLAN import.

Proposed rule set (PROPOSED, not approved):
1. Evidence branches are independent; eligibility = OR of fully validated branches.
2. If two evidence rows exist for the **same destination message**, require `sha256`, `size_bytes`, `part_key` equal; disagreement → `CONFLICT` quarantine, `is_searchable=0`, `is_downloadable=0`.
3. If they point to **different destination messages**, they are different publication instances; keep both (no precedence).
4. Label rule: `ACK_V24` only when `publish_attempts.candidate_message_id = message_id` and `publish.state='posted'`; otherwise `LEGACY_UPLOAD_PROOF`.
5. A failing/conflicted branch is never overridden by a passing branch (fail closed).

## 2. Ambiguous / incomplete / conflicting evidence

- `ambiguous` publication (runtime `publish.state='ambiguous'`, reason such as `No matching remote request found`) is **never** catalog-eligible (Contract §5 gate 4; `library_api.py:127-135` for the v1 query).
- Incomplete evidence (missing SHA/size identity) → `INCOMPLETE` quarantine, never defaulted.
- Conflicting evidence → `CONFLICT` quarantine.
- None of these may be silently retired as "sent"; retiring capacity is D-09 and must not create a publication record.

## 3. Prerequisites for `STRUCTURAL_ONLY` and `EPLAN_APPROVED`

- `STRUCTURAL_ONLY` requires a persisted structured record: artifact identity, exact SHA-256, validation type, validator + version, PASS, timestamp, evidence reference, performer. `edzsplit verify` alone without persistence is insufficient (Contract §6; `archive.py:100-104` shows only the run).
- `EPLAN_APPROVED` additionally requires EPLAN version/build, environment/runner, PASS, timestamp, evidence reference, performer (D-03 decides version policy; D-10 decides writer).
- Free-text `output_validation.approval` is never evidence (Contract §6.1; `state_v2.py:52`, `publisher_v2.py:109-118`).

## 4. Proposed exact rules for `is_searchable` and `is_downloadable`

PROPOSED (Owner must approve; the contract deliberately leaves these open):
- `is_searchable = 1` only if: lifecycle ACTIVE; not quarantined; identity resolved (exact part key and `filename_key_v1`); publication evidence VERIFIED for at least one branch; validation level allowed by D-01/D-02/D-03.
- `is_downloadable = 1` only if `is_searchable = 1` AND version is current (or explicitly selected) AND `blob_objects.object_state='AVAILABLE'` AND blob `sha256`/`size_bytes` equal `artifact_versions.sha256` and the verified evidence size AND license/quota policy authorizes.
- Withdrawal/quarantine forces both to 0 in the same transaction as the state change.
- Neither flag may be set from `SOURCE_INVENTORY` evidence alone.

## 5. Metadata absent or contradictory

- Absent: store `NULL`, `metadata_state='MISSING'` (or `LEGACY_ONLY` when only the legacy parser could provide it); never fabricate.
- Contradictory (e.g., two different manufacturers for one artifact): `REVIEW_REQUIRED`, keep raw values in `raw_metadata_json`, never pick silently.
- Filename-derived brand is a hint only; it is not verified EDZ metadata.
- `EAN` only with format/checksum validation.

## 6. Versioning, publication identity, withdrawal

- `publication_id` must be immutable and derived from durable remote identity: proposed `publication:{destination_id}:{destination_message_id}:{part_key}`. Attempt tokens are provenance, not identity.
- Multiple publications per artifact are allowed; `is_current` must be unique per artifact (a unique partial index is missing).
- Withdrawal is a state change (`WITHDRAWN`) plus a sync tombstone event; rows are never deleted.
- `SUPERSEDED` ≠ `WITHDRAWN`.
- Telegram-side deletion or edit is not something this system can perform or assume; the catalog records its own state only.

---

## BLOCKED items

- D-01..D-10: all blocked on Owner decision.
- Evidence precedence cannot be implemented until D-08 is decided.
- `is_searchable`/`is_downloadable` cannot be finalized until D-01, D-02, D-03, D-05 are decided.
- Retirement mechanics (D-09) require a runtime change and Owner approval; not implemented in this task.
- Image-to-source provenance (`3d3c630` vs `1b15b11`) remains unverified.
- Posting the ACK/RESULT comments on Issue #3 is blocked by missing GitHub write credentials on this machine.

**Explicit statement:** all recommendations in this document are proposals. They are not Owner-approved decisions.
