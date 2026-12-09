# AGENTS.md — Finance

Read the current issue and latest applicable accepted Integrator notes, then only the five-book sections needed for this task.

- Product/user journey: [P](docs/MASTER_SPEC.md).
- Financial/data/API/source authority: [C](docs/ARCHITECTURE_AND_CONTRACTS.md).
- Roles/risk/scope: [D1](docs/DEVELOPMENT.md#d1); workspace/bootstrap: [D2](docs/DEVELOPMENT.md#d2); implementation: [D3](docs/DEVELOPMENT.md#d3); checks/review: [D4](docs/DEVELOPMENT.md#d4); delivery/document maintenance: [D5](docs/DEVELOPMENT.md#d5); optional client mechanics: [D6](docs/DEVELOPMENT.md#d6).
- Runtime/release/backup/recovery: [O](docs/OWNER_RUNTIME_OPERATIONS.md).
- Current code/release/installed/UAT/next decisions: [S](docs/CURRENT_STATUS.md), the only changing status document.

<a id="roles"></a>
## Roles and critical boundaries

Owner decides product direction/private UAT; Integrator owns acceptance and authorized integration; Worker owns one candidate without self-acceptance; Reviewer independently assesses it without implementation ownership. Tool access is not authority.

Finance is a local single-user Windows app, loopback by default. Financial logic uses Decimal, integer minor units and ROUND_HALF_UP, never binary float. CLOSED months require explicit Reopen. Frontend is not financial authority. Preserve UNKNOWN/NULL/zero distinctions, source/receipt/currentness/writer/Close boundaries in C.

User-facing screens lead with useful numbers, graphs and actions. Keep technical
provenance and codes out of the ordinary path; explain a material gap once in
plain language. Do not repeat caveats or render empty blocks. An instrument has
its own page with on-entry loading and a return to the previous filters. P owns
the detailed product rules; green checks never imply Owner UX acceptance.

Owner-requested relevant data reads and ordinary presentation follow D1; secrets never enter output, real payloads never enter tracked code/CI. Reads do not authorize data writes, runtime operations or publication. Task-specific restrictions take precedence.

<a id="default-execution-mode"></a><a id="task-prompt-authority"></a>
## Scope

Default one accountable Worker completes the assigned result. Routine reversible implementation choices proceed; stop only at a concrete contract/authority failure or material scope expansion (D1). No implicit queue or model accounting.

<a id="sync-before-a-new-task"></a><a id="one-writer-isolated-task-branch"></a>
<a id="parallel-task-isolation--physical-workspace-invariant"></a>
## Workspace

Fetch and pin the authorized baseline (`main` unless assigned otherwise). One active writer/local verification task owns one isolated physical checkout (an independent clone or a linked `git worktree` of `main`, never of `Stable` or `Test`). Never switch, reset, or clean sibling worktrees or runtime roots. When coordinating across external clients, the optional `cleanup-workspaces.ps1` (`Invoke-WorkerLifecycle`) helper may be used; ordinary isolated branches/worktrees under a single orchestrator do not require it.

<a id="canonical-main-and-integration-workstreams"></a><a id="preferred-ownerintegrator-execution-route"></a>
<a id="staged-integration-for-parallel-slices"></a><a id="documentation-synchronization"></a>
<a id="accepted-and-integrated-task"></a><a id="published-release"></a>
## Delivery

Worker may commit/push its assigned branch and complete its work end-to-end without unnecessary handoffs. `main` alone is canonical/releasable; `staging` is not release. Merge, force-push, destructive Git/ref operations, release, and settings remain Owner/Integrator-controlled unless explicitly delegated. D5 owns guarded integration, PR CI, exact-main push CI, and affected-document maintenance.

## Verification and completion

For cosmetic-only work, use the [cosmetic scope rule](docs/DEVELOPMENT.md#proportionate-cosmetic-changes).

Use D4's proportional checks and actual exact-candidate evidence; do not repeat full suites across handoffs when the candidate has not changed. For UI or user-journey changes, verify the real application behavior in a live browser before handing off to Owner UAT; green unit tests alone do not prove UX readiness. Required independent review (for financial, migration, data-safety, or runtime risk) and Owner UAT remain separate. Never report pending checks as passed. Return baseline/target, exact candidate SHA, branch/workspace, changed files, actual checks/limits, and final HEAD/working-tree status. Use existing issue/PR receipts; no new ledger or model telemetry.
