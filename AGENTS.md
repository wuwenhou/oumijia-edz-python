# AGENTS.md — OUMIJIA EDZ Production V2

Owner handoff to OpenCode, 2026-12-03. Maintain this system, do not redesign it merely because you are a new agent. Read docs/OPENCODE_HANDOVER.vi.md and docs/CONTROL_CENTER_ROLLOUT.md first. The current branch is chatgpt/edz-phase1-20261202; historical Python/Rust branches and old docs may describe different deployments. Inspect actual container/image and DB schema before acting.

## Hard invariants
- Destination filename inventory is canonical: case-insensitive normalized EDZ filename, not SHA, not number of part records. Existing same-name EDZ is skipped even if SHA differs; manual update only on explicit owner request. Part stem and filename captions should correspond to actual document. Preserve original captions; fill absent ones only with permission.
- Preserve all SQLite receipts, inventory checkpoints, sessions, sources, current job states and confirmed upload proofs. Never reset/rebuild historical destination inventory or download historical documents just to dedupe.
- Direct EDZ: one distinct Part publish intact; multiple Parts split and validate. For .7z and complete .7z.001 sets, extract EDZ members intact, no internal splitting; batch 20, never overwrite conflicting assets. Wait for complete multipart set.
- Never resend an ambiguous publication solely because a search returned nothing. Preserve local file until positive evidence or independently established filename duplicate and cleanup gates; never force-clear uncertainty. SHA/size/request token validate new upload receipts. Cleanup journal and safety checks must stay intact. No Telegram message deletion or protected-content bypass.
- Honor shared Telegram FloodWait/FloodPremiumWait. Shared send default 12 s and reconciliation 5 min per slot. Owner approved adaptive MAX mode (floor 1.2 s) only after live confirmed progress and clean cooldown windows; see docs/OPENCODE_RC7_HANDOVER.vi.md. Preserve all actual server waits and existing send deadlines. No rate-limit evasion.
- Two reader accounts, three concurrent download workers, one processor, four publisher slots (slot 4 also Control/Notify), single shared SQLite. Verify live config, do not invent additional identities.
- Do not print or commit tokens, API hashes, session files, .env, DB, private logs, or vendor content. No arbitrary shell commands from Telegram.
- No force push, no destructive DB edits, no mass deletion, no chmod 777, no secret rotation or changes of chat IDs without owner approval. Do not use sudo automatically. No second live runtime on same sessions or database.

## Operating protocol
1. Run read-only diagnostics first: scripts/inspect_production.sh (requires Docker access); identify current image and health. Do not stop a healthy service for a docs-only commit.
2. If fault, reproduce on synthetic fixture or a separately authorized copy of SQLite. Record exact evidence, root cause, minimal patch, and a regression test. Keep production behavior unchanged unless required.
3. Commit on the current maintenance branch or an isolated repair branch. Do not deploy without explicit approval for that cutover and a verified current backup, sufficient free space, and passing offline tests.
4. Build/test with offline network-disabled smoke suite before stopping live runtime; run relevant/full tests when available. The existing start script has preflight smoke tests and exclusive backup, but no automatic rollback after stop; prepare a rollback image and verify restart plan before proceeding.
5. Verify actual logs, DB state and Telegram UI after approved deployment. Never claim a remote action occurred or a test passed without evidence. Report observed/unknown separately.
6. Update docs/OPENCODE_HANDOVER.vi.md or a dated maintenance log with commit, commands, results and remaining blockers.

EDZSPLIT-RS create research is separate: https://github.com/wuwenhou/edzsplit-rs/tree/research/euchner-edz-create. Do not replace installed splitter, auto-generate or publish new manufacturer libraries until owner explicitly requests and EPLAN import gate is satisfied.

OpenCode is maintenance tooling, not the production runtime. Docker restart policy maintains the existing runtime without an AI agent. A resident monitoring/repair agent or timer requires separate explicit setup and permission; do not assume it already exists.
