# AGENTS.md — Finance

Start with the assignment, its issue and latest accepted Integrator notes when available. Read only the sections needed for the task. For a question about supplied material, answer from that material without starting a delivery workflow.

- Product/user journey: [P](docs/MASTER_SPEC.md).
- Financial/data/API/source authority: [C](docs/ARCHITECTURE_AND_CONTRACTS.md).
- Roles/risk/scope: [D1](docs/DEVELOPMENT.md#d1); workspace/bootstrap: [D2](docs/DEVELOPMENT.md#d2); implementation: [D3](docs/DEVELOPMENT.md#d3); checks/review: [D4](docs/DEVELOPMENT.md#d4); delivery/document maintenance: [D5](docs/DEVELOPMENT.md#d5); optional client mechanics: [D6](docs/DEVELOPMENT.md#d6).
- Runtime/release/backup/recovery: [O](docs/OWNER_RUNTIME_OPERATIONS.md).
- Current code/release/installed/UAT/next decisions: [S](docs/CURRENT_STATUS.md), the only changing status document.

<a id="roles"></a>
## Roles and critical boundaries

Owner decides product direction/private UAT; Integrator owns acceptance and authorized integration; Worker owns one candidate without self-acceptance; Reviewer independently assesses it without implementation ownership. Tool access is not authority.

When the Owner starts a direct Finance conversation without assigning another
role, the current agent acts as Integrator regardless of client. For delegated
work, explicitly assign a Worker or Reviewer. The Integrator chooses whether
to implement or delegate based on complexity, risk, and available capacity. If
the Integrator implements, another agent must independently check the candidate
in a separate context before acceptance. The Integrator leads the task through
the agreed outcome, checks, integration, and only those release operations the
Owner authorized; the role does not expand authority.

Finance is a local single-user Windows app, loopback by default. Financial logic uses Decimal, integer minor units and ROUND_HALF_UP, never binary float. CLOSED months require explicit Reopen. Frontend is not financial authority. Preserve UNKNOWN/NULL/zero distinctions, source/receipt/currentness/writer/Close boundaries in C.

User-facing screens lead with useful numbers, graphs and actions. Keep technical
provenance and codes out of the ordinary path; explain a material gap once in
plain language. Do not repeat caveats or render empty blocks. An instrument has
its own page with on-entry loading and a return to the previous filters. P owns
the detailed product rules; green checks never imply Owner UX acceptance.

Owner-requested relevant data reads and ordinary presentation follow D1; secrets never enter output, real payloads never enter tracked code/CI. Reads do not authorize data writes, runtime operations or publication. Task-specific restrictions take precedence.

<a id="default-execution-mode"></a><a id="task-prompt-authority"></a>
## Scope

Follow the role assigned for this invocation ([D6](docs/DEVELOPMENT.md#d6)). Review requests are read-only. The client does not determine the role.

Make routine reversible choices within scope. If one part is blocked, finish the independent parts and report the obstacle. Escalate decisions outside D1 authority before proceeding with the affected part. Do not silently substitute a different outcome.

<a id="sync-before-a-new-task"></a><a id="one-writer-isolated-task-branch"></a>
<a id="parallel-task-isolation--physical-workspace-invariant"></a>
## Workspace

For implementation or local verification, use the isolated checkout and pinned baseline from [D2](docs/DEVELOPMENT.md#d2). Verify an assigned checkout before reuse. Never switch, reset, or clean sibling worktrees or runtime roots. For a read-only review, inspect the assigned base and candidate without changing the writer's checkout.

<a id="canonical-main-and-integration-workstreams"></a><a id="preferred-ownerintegrator-execution-route"></a>
<a id="staged-integration-for-parallel-slices"></a><a id="documentation-synchronization"></a>
<a id="accepted-and-integrated-task"></a><a id="published-release"></a>
## Delivery

The Worker owns changes on its assigned branch. Follow [D5](docs/DEVELOPMENT.md#d5) for publication and integration. Only `main` is releasable. Merge, force-push, destructive Git/ref operations, release and settings remain Owner/Integrator-controlled.

## Verification and completion

For cosmetic-only work, use the [cosmetic scope rule](docs/DEVELOPMENT.md#proportionate-cosmetic-changes).

Use [D4](docs/DEVELOPMENT.md#d4) checks for the exact candidate. Reuse applicable evidence for unchanged work. UI and user journeys require a live browser walkthrough before Owner UAT. Keep independent review and Owner UAT separate. Never report pending or skipped checks as passed.

Use the role-specific handoff in D6. For advice or analysis only, give the conclusion, supporting evidence and material limits. Use existing issues and PRs for records. No implicit queue, separate ledger or model telemetry.
