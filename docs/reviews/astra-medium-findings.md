# Astra medium/low methodology findings

PR: [#928](https://github.com/LTstripes/hermes-finance/pull/928).
Assignment: the Owner's current fix request, including the four protected files,
synthetic-only inputs and no commit/push instruction.

- Target / original test baseline: `fd51120dd763a13d3ee98e3619d92c6bbca2db5c`
  (main containing PR #926).
- Fix baseline / unchanged HEAD: `a749d26c534b38325f058d6a453c21a6a53120e1`.
- Branch: `test/astra-medium-xfail`; candidate: the uncommitted working-tree diff.
- The explicitly assigned linked worktree is retained. An exclusive local ownership
  marker is held in its ignored cache and checked before edits/tests/delivery;
  there is no lifecycle enrollment/adoption or sibling checkout operation.
- Live PR #928 metadata and discussion, and PR #926 discussion were read through
  GitHub. Both discussions were empty; no additional Integrator acceptance is
  claimed. Applicable C7 numerical, monthly-chain and income/coverage clauses,
  D2/D4/D5 and current status were read.

## Follow-up

The original findings below record the scope of PR #928. All three deferred
cases now run as ordinary synthetic regressions. Finding 1 is covered by
`test_source_monthly_returns_service.py` with original-bound zero currency
evidence for external Money totals only. The valuation blocker remains.
Finding 2 stays in `test_astra_medium_xfail.py`. Finding 3 is covered by
`test_source_money_classifications_service.py` and the XML/PDF compatibility
tests in `test_statement_import_mybroker_preflight.py`.

## Per-finding outcome in PR #928

| N | Finding | Outcome | Product behavior / deferral reason |
| --- | --- | --- | --- |
| 1 | Zero-quantity irrelevant position blocks known Money totals | **Deferred; strict xfail retained** | Protected `statement_import/mybroker.py` discards the unclassified row instead of retaining its quantities. The saved reader cannot prove zero beginning/ending quantities. Ignoring every `position_row_unclassified` warning would also unblock material/unknown positions and weaken the existing completeness contract. Requires parser evidence under a later authorized change. |
| 2 | «Перевод» + «купонный доход» precedence | **Deferred; strict xfail retained** | `deferred: classifier under concurrent change`. |
| 3 | «в АО» case sensitivity | **Deferred; strict xfail retained** | `deferred: classifier under concurrent change`. |
| 4 | Finite one-day XIRR root missed | **Fixed; xfail removed** | Once the existing sign-variation certificate permits a unique root, expand the Decimal log-rate bracket beyond the initial scan. One-day doubling agrees with `2**365 - 1` to relative error below `1e-24`. Exhausted numerical search reports convergence failure. Rates rounded to the invalid boundary `-1` remain unavailable. |
| 5 | Caller Decimal precision changes XIRR | **Fixed; xfail removed** | Construct year fractions and solve inside an isolated 60-digit `ROUND_HALF_UP` context. Six-digit callers using either `ROUND_DOWN` or `ROUND_UP` agree with the independent power identity within `1e-24`; the caller context remains unchanged. |
| 6 | Missing-month income becomes zero | **Fixed; xfail removed** | Coupon/dividend totals are NULL where calendar-month statement coverage is incomplete, retaining `flow_coverage_gap` in flags/gaps. Covered quiet months remain zero. Backend response fields and the frontend API type allow null; the existing UI formatter already renders it as an em dash. Fully covered months with interpretation gaps retain their existing partial-subtotal behavior. |
| 7 | No source history claims zero flows | **Fixed; xfail removed** | Empty/single-boundary chains return NULL contributions/withdrawals and existing `insufficient_boundaries` reasons. A source-backed quiet interval continues to return zero. |

All four protected files are unchanged:
`services/source_money_classifications.py`, `statement_import/mybroker.py`,
`services/performance_availability.py`, and `services/portfolio_xirr.py`.
No financial writer, receipt, stored classification, migration or runtime is changed.

## Changed files

- `backend/src/hermes_finance/domain/xirr.py`: adaptive bracket and local context.
- `backend/src/hermes_finance/domain/monthly_return_chain.py`: unknown totals without an interval.
- `backend/src/hermes_finance/services/source_monthly_returns.py`: coverage-aware nullable income.
- `backend/src/hermes_finance/api/source_monthly_returns.py` and
  `frontend/src/api/sourceReturns.ts`: matching nullable income types.
- `backend/tests/test_astra_medium_xfail.py`: four findings promoted to ordinary regressions;
  three explicit deferrals, API serialization, rounding, expanded multi-payment
  bracket, iteration-limit and unrepresentable-negative-rate controls.
- `backend/tests/test_monthly_return_chain.py`: assert unknown flow totals for
  empty and single-boundary inputs.
- `CHANGELOG.md`, `docs/CURRENT_STATUS.md`, this report, and the three affected
  clauses in `docs/ARCHITECTURE_AND_CONTRACTS.md`.

## Verification

All database/XML fixtures are synthetic and generated by the tests. No private data,
protected runtime, real statement, authentication or credential file was read.
The normal command runner failed during setup; verification uses the local Node
process runner to invoke this checkout's `backend/.venv/Scripts/python.exe`.

- Baseline regression file: **7 xfailed**, exit 0.
- Updated focused regressions plus monthly-chain suite: **33 passed, 3 xfailed**, exit 0.
- Ruff check and Ruff format/check on all six changed Python files: passed.
- Related backend selection: pending. Discovery is
  `rg -l -i 'xirr|monthly.?return|source|performance' backend/tests -g 'test_*.py'`,
  yielding 149 test files / 4,586 collected cases; run every selected file with
  `backend/.venv/Scripts/python.exe -I -m pytest -q <selected files> --tb=short`.
- Windows-temp diagnostic: the static dependency runtime test fails with an
  \`OSError: [Errno 5] filesystem handle could not be opened\` under the default
  temp root; the same test passes with a fresh checkout-local \`--basetemp\`
  (1 passed). No product changes are used to bypass the physical guard.
- Final privacy, whitespace, protected-file and Git-state readback: pending.

Frontend dependencies are absent from this worktree, so no frontend build or UI
test execution is claimed. The only frontend edit widens the two API income types;
the existing nullable formatter was inspected. Independent financial review,
remote exact-candidate CI and Owner numerical UAT are not performed or implied.
No commit, staging, push, merge, release or runtime operation is authorized.

## Retained audit controls

The existing no-root, ambiguous/hidden-root and convergence controls remain
applicable. Settlement/NKD precedence, timed-flow Dietz weights, negative/zero
chain factors, assumption propagation and instrument all-time aggregation are
outside these fixes and remain covered by the selected existing synthetic tests.
Classification and boundary-XIRR services stay with the concurrent branch.
