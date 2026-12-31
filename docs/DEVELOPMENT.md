# Development, verification and integration

Normative development handbook for Finance. Current delivery, installed versions, and next actions live in [CURRENT_STATUS](CURRENT_STATUS.md). Historical evidence lives in the [migration map](archive/2026-10-18/MIGRATION_MAP.md) and is not required for ordinary work.

[1. Roles, scope, authority and risk](#d1) | [2. Workspace and environment](#d2) | [3. API/UI implementation discipline](#d3) | [4. Verification, browser check and review](#d4) | [5. Delivery and documentation](#d5) | [6. Orchestration and clients](#d6)

<a id="d1"></a>
## 1. Roles, scope, authority and risk

Finance is a local single-user Windows app (`127.0.0.1:8000` by default). Keep the workflow fast and simple while protecting money, history, and runtime stability.

- **Owner**: sets product direction, makes business/UX decisions, and performs private/live UAT.
- **Integrator**: plans work, coordinates execution, reviews diffs/contracts, merges accepted PRs to `main`, and keeps affected durable docs in sync.
- **Worker**: one accountable writer investigates, implements, tests and fixes its own candidate. Coordinate the D4 live UI check with the Integrator where applicable. Cannot self-accept or merge to `main`.
- **Reviewer**: independent check in a separate context (e.g., another model via CLI or a separate review agent) without implementation ownership. Required only when real risk warrants it.

### Scope discipline and product invariants

- When the Owner starts a direct Finance conversation without assigning another role, the current agent acts as **Integrator**, regardless of client. For delegated work, explicitly assign a Worker or Reviewer. The Integrator chooses to implement or delegate based on complexity, risk, and available agent capacity.
- An Integrator who implements a candidate must have it independently checked by another agent in a separate context before acceptance. The Integrator leads the task through the agreed result and its checks, integration, and only the release operations the Owner authorized. This role assignment does not expand authority.
- Fix task-caused defects and pick routine reversible implementation details without extra approval gates.
- Do not mix unrelated refactoring, infra cleanups, or backlog inventions into a focused bugfix or feature PR.
- Stop and escalate to Integrator/Owner only on: conflicting/undefined contracts, changed financial/tax/return/goal semantics, potentially lossy migrations, expanded privacy/network/runtime boundaries, or materially larger scope.
- **Financial invariants**: no binary `float` in financial logic; use `Decimal`, integer minor units, and `ROUND_HALF_UP`. `CLOSED` reporting months are immutable until explicit `Reopen`. The frontend is never the financial authority.

### Risk classes and review

| Risk | Surface | Required review |
| --- | --- | --- |
| Low | Docs, bounded tests, copy/styles/layout without contract changes | Integrator diff check (+ visual/browser check if UI changed). If the Integrator authored the candidate, another agent checks it in a separate context. No separate Reviewer is otherwise needed. |
| Medium | Backend/frontend behavior or APIs under existing contracts | Capable Worker + Integrator acceptance + live browser check for user-facing journeys; if the Integrator implements, another agent independently checks the candidate in a separate context. |
| High | Financial formulas/semantics, DB migrations, data deletion/restore, privacy/security, runtime/release scripts | Independent Reviewer (separate context/model) + Integrator acceptance + Owner UAT where applicable. |

<a id="d1-owner_data_workflow-5"></a>
### Owner data authority and boundaries

- Owner-requested analysis, diagnosis, or UAT authorizes reading the relevant local Owner records, DBs (read-only connections, no migration-capable startup), statements, and screenshots in the authorized conversation. Do not copy or link production DBs, `.env`, or backups into tracked code or CI fixtures.
- Credentials, tokens, recovery keys, and real `.env` contents must never enter output, Git, or CI.
- Reading/analyzing real data does not authorize DB writes, migrations, runtime mutations, or public GitHub/CI publication. Automated tests and CI always use synthetic data.

<a id="d2"></a>
## 2. Workspace and environment

- Before implementation or local verification, fetch canonical refs and pin the authorized baseline (`main` unless assigned otherwise). When the Integrator already prepared the checkout, verify its path, branch, baseline and working state against the assignment. Reuse it if they match. Resolve unexpected changes with the Integrator without discarding them.
- Each active writing/verification task uses one isolated checkout: an independent clone or a linked `git worktree` of `main`, never a linked worktree of `Stable` or `Test`. Never switch, reset, or clean sibling worktrees or runtime roots (`Stable`, `Test`, `Owner`, `Ops`).
- For coordinated external-client runs, the optional `scripts/cleanup-workspaces.ps1` (`Invoke-WorkerLifecycle`) helper may be used; single-orchestrator subagent `git worktree` isolation does not require it.
- Development setup in an isolated checkout:
  - Backend: `uv sync --project backend --locked --group dev`
  - Frontend: `npm ci --prefix frontend`
- **Migrations**: Alembic changes must preserve compatibility and forward-recovery contracts. Never rewrite already-released migration files or expected digests (`backend/migrations/README` is part of the released digest) to force CI green.

<a id="d3"></a>
## 3. API/UI implementation discipline

- Keep fonts and required UI assets local (no required external font/CDN requests at runtime).
- Keep financial calculations, rounding, and domain authority in backend services; React renders authoritative DTOs. Any necessary frontend aggregation uses exact integer minor units / `BigInt`; JS `Number` is permitted only at final chart-geometry rendering.
- Preserve explicit `UNKNOWN` / `NULL` / `0`, loading / empty / error / partial / saving / readback-failed states, and `CLOSED` read-only protection.
- Bind async requests to entity/month/account/scope identity so late responses cannot overwrite a newer selection; preserve dirty input and warn on dirty navigation.
- After backup restore, discard pre-restore caches/confirmations and reread restored months.
- User-facing screens lead with useful numbers, charts, and clear actions; keep technical codes and provenance out of the primary path and explain material gaps once in plain Russian.

<a id="d4"></a>
## 4. Verification, browser check and review

Verify changed behavior proportionally to actual risk — do not run the exact same full suite redundantly at every role handoff.

### Proportional verification matrix

| Change type | Sufficient local check | Required CI / gate |
| --- | --- | --- |
| Docs / process only | Diff, links/anchors, `privacy_check.py`, `test-docs-only-ci.py`, clean whitespace | PR `docs-only` fast path (`ci-ok`) |
| Cosmetic UI (copy, styles, layout; contracts unchanged) | Visual/browser check at desktop 1280–1440 px + frontend lint/format | PR `frontend` / `visual-audit` |
| Backend under accepted contract | Targeted pytest regressions + `ruff check` / `ruff format --check` | Relevant PR CI lanes |
| Frontend / API / user journey | Targeted Vitest + real browser walkthrough of the user flow | Relevant PR CI lanes (`frontend`, `g04-browser`, `visual-audit`) |
| High-risk (financial semantics, migrations, delete/restore, runtime/release scripts) | Targeted failure/boundary tests + full affected layer + Windows probe if runtime/path-sensitive | Full required PR CI + independent Reviewer + Owner UAT in `Test` |
| Release candidate | Exact-SHA validation | Full canonical `main` push CI (never skipped for release) |

<a id="proportionate-cosmetic-changes"></a>
### Proportionate cosmetic changes

Classify actual effects first: text, static icons, and layout changes are cosmetic only when data meaning, calculations, privacy, security, and runtime contracts are unchanged. Use visual inspection + frontend lint/format + CI without forcing DB backups, migrations, or full backend suites. Prefer batching cosmetic polish into the next planned release rather than cutting an isolated release.

### Mandatory live browser verification

Green unit tests and mocked component specs do not prove that a UI change works or feels right for the user. Before handing any UI or user-journey change over for Owner UAT, the Worker or Integrator must start the app locally (or on an isolated test stand) and **walk through the actual end-to-end scenario in a browser** (including reload, error states, and desktop 1280–1440 px layout/focus/Back behavior).

### Desktop-only UI policy

Finance is desktop/laptop only (Windows, typically 1280–1440 px). Phone layouts, 390 px emulators, and mobile UAT are retired and must not be added or required.

### CI, semantic lanes, and targeted commands

Executable workflow definitions in [.github/workflows/ci.yml](../.github/workflows/ci.yml), [scripts/ci_paths.py](../scripts/ci_paths.py), and [backend/tests/_test_taxonomy.py](../backend/tests/_test_taxonomy.py) are the single source of truth for CI jobs, shards, and path filters. Do not duplicate shard lists or timeout tables in documentation.

- Add regressions to existing semantic test files where possible instead of creating `test_rXX_*` files for every issue. Replace obsolete scenarios when the supported journey changes. Keep coverage of previous data formats, closed months, failed writes and recovery.
- Tests that only need the current empty SQLAlchemy schema can use `empty_database_factory` from `backend/tests/conftest.py`. Each test owns its SQLite file, connection pool and seed data. Exercise schema creation, upgrades and migrations through their actual paths.
- On CI failure, diagnose the failed node/job and rerun targeted tests first; do not re-run the entire suite blindly after every edit.
- For month UI changes before push, run `.\scripts\ui_check.ps1` from the repository root. It runs month-related component tests, a CLOSED-month deep link at 1920 px, four desktop month-editor regressions at 1440 px, then builds once before the real-backend Monthly Close edit/reopen flow and two representative broker-source scenarios. The fixtures use synthetic data and project-specific loopback ports; this focused group took about 2 minutes in the Windows checkout used for issue #1347.
- Select a smaller group when iterating: `.\scripts\ui_check.ps1 -Group unit` runs the related Vitest files; `.\scripts\ui_check.ps1 -Group visual` runs the two targeted desktop visual checks; `.\scripts\ui_check.ps1 -Group broker` builds and runs the two broker-source E2E scenarios; the default `-Group month` runs all focused monthly checks. The runner prints each result, returns nonzero if a check fails, and skips browser E2E when the build fails.
- To watch a PR after pushing, use `gh pr checks PR_NUMBER -R LTstripes/hermes-finance --watch --fail-fast --interval 15`. This surfaces the first failing check, including the separate **Synthetic UI comparison**, without waiting for aggregate **ci-ok**. Read that failed job output and rerun its local group first. This watch does not replace or change required CI.
- Useful local commands:
  - Backend (from `backend/`): `uv run --locked ruff check .`, `uv run --locked ruff format --check .`, `uv run --locked python -I -m pytest -q -m domain`, `uv run --locked python -I -m pytest -q -m "migration or persistence"`, `uv run --locked python -I -m pytest -q`
  - Frontend (from `frontend/`): `npm run lint`, `npm run format-check`, `npm test -- --maxWorkers=1`, `npm run build`, `npm run test:e2e -- --project=<name> --retries=0`
  - Benchmarks (explicit perf checks): `uv run python benchmarks/r07_t02_long_history.py --years 1 5 10 20 --repeats 5` (see [r07_t02_long_history.py](../backend/benchmarks/r07_t02_long_history.py)).

### Owner UAT and runtime checks

A separate `Test` environment (`scripts/prepare-preview.ps1`, `scripts/start-local.ps1 -PreviewPort <port>`) and manual Owner UAT are required when a change affects user-facing journeys, financial workflows, or high-risk data/migration behavior. Never report pending or skipped checks as `PASS`. Always verify a backup before updating `Stable` (see [OWNER_RUNTIME_OPERATIONS.md](OWNER_RUNTIME_OPERATIONS.md#o3)).

<a id="d5"></a>
## 5. Delivery and documentation

### Delivery flow

- Fix release/task scope upfront; keep independent tasks parallel on separate branches/worktrees and merge related fixes cleanly.
- Agree who publishes the candidate. By default the Worker commits and pushes only its assigned task branch and opens a PR to `main` (or an `integration/<package>` staging branch only for interdependent slices that need joint testing). If the Integrator reserves any of these steps, hand off at that boundary. Avoid duplicate PRs.
- Integrator verifies diff, privacy, contracts, applicable independent review, and required PR checks, then merges to `main`.
- Only `main` is canonical and releasable. Release publication uses `scripts/prepare_release_version.py X.Y.Z`, requires a green full canonical `main` push CI on the exact release SHA, and follows [OWNER_RUNTIME_OPERATIONS.md](OWNER_RUNTIME_OPERATIONS.md#o3). Link the version notes in [CHANGELOG](../CHANGELOG.md). Keep the update date inside S1 for a release-status-only change.
- Force-push, destructive reset/rebase, branch/tag deletion, repo settings, and release publication remain Owner/Integrator-controlled.

### One canonical home per rule

Update only the documentation whose meaning actually changed. Do not create per-PR closeout docs, checklists, or duplicate status ledgers — use existing GitHub issues/PRs.

| Book | Owns | When to update |
| --- | --- | --- |
| `P` — [MASTER_SPEC.md](MASTER_SPEC.md) | Product scope, user journeys, screens, UX | Accepted change alters a user-visible scenario or product behavior |
| `C` — [ARCHITECTURE_AND_CONTRACTS.md](ARCHITECTURE_AND_CONTRACTS.md) | Financial formulas, data/API/source contracts, exports | Accepted change alters formulas, units, source authority, schema, or API DTOs |
| `D` — [DEVELOPMENT.md](DEVELOPMENT.md) | Roles, workspace, verification, delivery rules | Accepted process/CI/verification rule changes |
| `O` — [OWNER_RUNTIME_OPERATIONS.md](OWNER_RUNTIME_OPERATIONS.md) | `Stable` / `Test` runtime, backup, recovery, release ops | Accepted operational script, boundary, or recovery procedure changes |
| `S` — [CURRENT_STATUS.md](CURRENT_STATUS.md) | Current release SHA, installed versions, UAT state, next actions | Release, installation, UAT outcome, or next-step priorities change |

<a id="d6"></a>
## 6. Orchestration and clients

Roles follow the task assignment, not the client. All clients follow the same [repository instructions](../AGENTS.md). Keep local paths, model choices and personal preferences in client configuration.

1. **Start and assign.** When the Owner starts a direct conversation in Finance without assigning another role, the current agent acts as Integrator regardless of client. The Integrator chooses whether to implement or delegate based on complexity, risk, and available agent capacity. A delegated task must explicitly assign a Worker or Reviewer and specify the outcome, acceptance criteria, scope, checkout, base, and branch or candidate SHA. Identify reserved publishing steps and who runs the live browser check. Link applicable decisions and existing evidence.
2. **Implement.** An assigned Worker follows D1–D4 and owns one candidate; return fixes to the same Worker when possible. If the Integrator implements directly, the Integrator follows the same implementation and verification rules, then obtains an independent check from another agent in a separate context before acceptance. Report the baseline/target, workspace, branch, changed files, checks and limits, final HEAD and working-tree status. Identify uncommitted work explicitly. A HEAD SHA alone cannot identify uncommitted changes.
3. **Review.** For required independent review or a requested second opinion, start a fresh read-only session on the exact base and candidate SHAs. Do not resume the implementation session as Reviewer. Return findings by severity with location, impact and reproduction or evidence, plus coverage gaps. If no issues were found, say what was examined. The Reviewer does not edit, publish or accept the candidate.
4. **Accept and deliver.** The Integrator checks the actual diff and D4 evidence, routes actionable findings back to the Worker, and verifies fixes on the updated candidate. When the Integrator authored the candidate, the separate check is part of that acceptance. Reassess affected checks and review after changes. Integrate or perform release operations only when authorized under D5 and the applicable Owner boundaries. Owner UAT remains separate.

If a required check cannot run, state the missing check, cause and effect on acceptance. Finish independent work. A substitute check can provide partial evidence but cannot silently satisfy the original requirement.
