# PHASE 1.21 — Cross-Repository Windows Version Audit Coordinator Review

## Verdict: ACCEPTED FOR READ-ONLY AUDIT SCOPE

The Windows audit supplies the missing cross-repository evidence needed to continue the D-20 client-version policy discussion. It does not approve implementation or change any contract.

## 1. Commit and scope verification

- Repository: `wuwenhou/Tool-Oumijia-EPLAN`
- Agent branch: `agent/phase1-21-windows-version-audit`
- Agent commit: `8d4ea6f94a884295e70794984f883ae080f1d914`
- Exact base: `acdd0a9f3d1f88d4cb879e3a4380528dc60b4374`
- GitHub compare: 1 commit ahead / 0 behind; exactly one added file:
  `docs/research/PHASE1_21_WINDOWS_CLIENT_VERSION_AUDIT.md`
- The base was independently compared with Tool repository `main` and was identical.
- Agent reports `git ls-remote` verification of the remote HEAD. Coordinator independently verified the commit and file through GitHub, but did not run `git ls-remote`.
- Reported file SHA-256: `37acc80837794f029e8e9697cd21373cf49028e9de5d64f990d8d97f7e46786d`.

The report is documentation-only. No source, installer, release metadata or backend contract was changed.

## 2. Findings accepted

1. The Tool release version is currently `0.7.3` in the three project files, while the packaged DLL is reported as `0.7.3.0`. These are product/build version identifiers, not an established EDZ catalog protocol version.
2. There is no catalog-client-version field, HTTP client, snapshot/delta parser or version compatibility implementation in the inspected Windows repository at the audited commit. Therefore, the Tool currently sends no client version to the EDZ backend.
3. There is no existing `.NET Version` parser/comparator in the Tool source. The audit correctly warns that using `System.Version` alone would be insufficient: it accepts 2–4 components and leading-zero inputs, while the proposed contract requires exactly four canonical bounded components.
4. The backend PHASE 1.20 inventory independently reports that production backend runtime has no client-version implementation; numeric behavior exists only in documentation and a Python test helper. The Windows and backend audits therefore agree that this is a future cross-platform feature, not an existing integrated path.
5. The proposed shared fixtures cover the essential ordering, canonicality, malformed-input and Int32-bound cases. These should become one source-controlled fixture set consumed by Python, Worker JavaScript and Windows/.NET tests.

## 3. Coordinator clarifications and implementation constraints

### 3.1 Keep product version separate from catalog client version

Do not infer catalog protocol compatibility from the Tool's `0.7.3` product version or DLL `0.7.3.0`. The catalog client version should be an explicit capability/protocol identifier assigned to a build. The build/release metadata should expose both values distinctly, with one authoritative mapping per released Tool build.

A release may update the Tool without changing catalog protocol capability; a catalog protocol capability may change independently of the Tool's product SemVer. The exact metadata mechanism and owner of the mapping remain an owner decision.

### 3.2 Canonical parser

Retain the previously proposed portable rule unless the owner decides otherwise:

- exactly four ASCII decimal components: `MAJOR.MINOR.PATCH.BUILD`;
- each component in `0..2147483647`;
- no sign, whitespace, empty component or leading zero (except the component `0`);
- reject malformed and overflow inputs before comparison;
- compare parsed integer tuples only; never compare version strings lexically;
- parse failure must fail closed and must never be interpreted as a newest/supported version.

.NET `Version.TryParse` may be used only after explicit four-component/canonical validation, or replaced by a strict parser shared in behavior with Python and JavaScript.

### 3.3 Compatibility is not just numeric ordering

Use numeric tuple ordering as the comparison primitive, but keep major/schema compatibility behind an explicit supported-client matrix. A numerically newer major must not automatically be treated as compatible with every older catalog schema.

For retirement/covering, preserve current SQL equality until implementation is separately authorized. The previously proposed future coverage rule is:

- replacement minimum must be numerically less than or equal to the retired artifact's minimum; and
- the replacement's schema/major matrix must cover the supported client cohort and required data watermark.

A numeric comparison alone is not enough to retire a snapshot or delta safely.

## 4. Combined cross-platform work recommended next

Do not create another chain of small phases. The next implementation milestone should be one coordinated, cross-repository package with AGENT-01 and AGENT-02 working in parallel on separate branches after the owner approves the policy:

- **Shared policy and fixtures (Backend / AGENT-02):** define the version-policy manifest and canonical parser contract; create common positive/negative fixture data; test the Python implementation; specify Worker validation behavior; specify snapshot/delta checks, stable client error codes and retirement coverage semantics; retain D1-specific validation as BLOCKED until a disposable D1 environment is authorized.
- **Windows client (AGENT-01):** implement the same strict parser and shared-fixture tests; add a distinct catalog client version to build metadata without changing Tool product version semantics; test package metadata and invalid-version handling. Do not add backend HTTP integration until its API contract and connection milestone are authorized.
- **Cross-repository reconciliation:** compare both implementations against the same fixtures and publish a single compatibility matrix, release-mapping rule and integration checklist.
- Each Agent works on its own feature branch. Neither merges `main`; no production deployment or migration is included.

## 5. Owner decisions still open

The two audits provide evidence, but they do not constitute owner approval. The following policy decisions remain open:

- major/schema compatibility: explicit supported-client matrix as the gate;
- canonical spelling: reject leading zeros;
- component bound: signed Int32 maximum;
- retirement coverage: numeric threshold coverage plus schema/matrix coverage, only after approval;
- client error behavior: stable machine-readable codes such as `CLIENT_VERSION_TOO_OLD`, `CLIENT_VERSION_UNSUPPORTED` and `INVALID_CLIENT_VERSION`; confirm HTTP status and response DTO;
- supported-client matrix source of truth and approval owner;
- minimum version remains per snapshot and per delta, with a separately defined relationship;
- catalog-client-version source and release mapping ownership;
- whether the client should send the version in a request field, header or both, and when backend connectivity is introduced.

## 6. Scope and validation limitations

This is a static review of the Windows audit report and relevant Backend PHASE 1.20 research/Coordinator Review. No Windows build or tests were run by the Coordinator. The Agent reports the remote-ref verification; the Coordinator verified GitHub commit ancestry, diff and report contents.

No SQL/API/client code was changed or frozen. No Cloudflare resource, Worker, D1 or R2 deployment was created. No production migration, Telegram/session/secret, Ubuntu server or production service was touched. No branch was merged to `main`.

Existing GAP/BLOCKED items remain unchanged: F1 source DB verifier, D1 semantics/disposable D1, 3M catalog benchmark, snapshot concurrency, R2 lifecycle/signed URL, Windows Zstandard/.NET provider integration, License Server and image-to-source provenance.
