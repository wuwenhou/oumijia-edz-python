# Git Backup, Recovery and Rollback Procedure

## What Git does and does not back up

Each pushed commit is a recoverable source snapshot. A branch preserves a line of work; a PR records the review boundary; a release tag can pin an accepted source version. Git does **not** back up D1 contents, R2 objects, production secrets, environment variables, customer installations or external service state.

## Before every non-trivial change

Record in the relevant task Issue and agent ledger:
- repository and branch;
- base SHA and current HEAD;
- clean/dirty worktree status;
- files expected to change;
- migrations/configuration/API compatibility impact;
- last-known-good SHA and rollback plan.

Never overwrite user changes. Never force-push or amend/rebase commits already shared with other agents unless the Owner explicitly authorizes a coordinated history rewrite.

## Commit and branch policy

- One task/agent per branch.
- Use small, descriptive commits.
- Push every milestone to GitHub promptly.
- Keep the base SHA, commit SHA and PR URL in the ledger.
- Never commit secrets, tokens, License Keys, private customer data, database dumps or signed URLs.
- Do not delete old branches until the replacement is accepted and recovery retention is agreed.
- Prefer a corrective commit or `git revert` over resetting a shared branch.

## Rollback procedure

1. Stop/disable the affected candidate path or feature flag. For production, follow the separately approved operational runbook.
2. Identify the last-known-good commit from the ledger; verify repository and branch.
3. Revert only the faulty commit(s) on a new corrective commit. Do not force-push.
4. Re-run unit, integration and exact-head CI.
5. For database migrations, use a specifically reviewed forward-fix/restore plan. Do not assume D1 migration rollback is safe or that dropping new columns is harmless.
6. Verify the old path and data integrity, then record the recovery SHA, CI URL and residual risk in the issue, agent ledger and incident register.

## Data-plane backups (separate from Git)

Before any approved production D1/R2 change, define and verify:
- D1 backup/export or point-in-time recovery capability and restoration test;
- R2 object inventory/versioning/retention and sampled SHA-256 verification;
- secret/configuration escrow and rotation procedure (never store secret values in Git);
- restore owner, RPO/RTO and rollback decision trigger.

No production data-plane operation is authorized by this document. For current project, no production D1/R2 has been deployed by the M3 Worker branch.
