"""Review tripwire for derived investment semantics; never a runtime dependency."""

import hashlib
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from hermes_finance.services import source_investment_proofs as proofs

# Keep the semantic module list here only. Include new helpers when extracting
# any parser, classification, payout-linking, Decimal/money/XIRR or evidence logic.
# Whole files deliberately require review even for nonsemantic edits within them.
SEMANTIC_MODULES = (
    "services/bond_valuation.py",
    "services/bond_facts.py",
    "services/bond_terms.py",
    "services/bond_ratings.py",
    "services/bond_pdf_prices.py",
    "services/instrument_reference.py",
    "services/valuation_review.py",
    "services/investment_types.py",
    "services/ai_review_clean_returns.py",
    "services/ai_review_calendar.py",
    "services/ai_capital_evidence.py",
    "services/monthly_capital_change.py",
    "services/capital_broker.py",
    "services/capital_gold.py",
    "services/ai_statement_cash.py",
    "services/ai_review_overview.py",
    "services/overview_limits.py",
    "services/portfolio_evidence.py",
    "services/portfolio_statements.py",
    "services/portfolio_valuations.py",
    "services/budget_evidence.py",
    "services/budget_income.py",
    "services/budget_periods.py",
    "services/payout_scope.py",
    "services/forecast_schedule.py",
    "services/forecast_evidence.py",
    "services/forecast_deposits.py",
    "services/cash_flow_ladder.py",
    "services/forecast_passive_income.py",
    "services/payout_calendar.py",
    "services/investment_reconciliation.py",
    "services/investment_projections.py",
    "services/investment_result_positions.py",
    "services/investment_results.py",
    "services/investment_executions.py",
    "services/investment_review.py",
    "services/flow_authority.py",
    "services/flow_partition.py",
    "services/flow_values.py",
    "services/flow_review.py",
    "services/income_routes.py",
    "services/source_cash_coverage.py",
    "services/source_cash_coverage_lifecycle.py",
    "services/source_cash_trade_money.py",
    "services/performance_availability.py",
    "services/valuation_capture.py",
    "services/valuation_points.py",
    "services/historical_owner_flows.py",
    "services/historical_owner_flow_lifecycle.py",
    "api/read_cache.py",
    "services/returns_home.py",
    "services/returns_overall.py",
    "services/returns_view.py",
    "services/portfolio_annual_return.py",
    "services/portfolio_dietz.py",
    "services/statement_closes.py",
    "services/statement_calendar.py",
    "services/statement_period.py",
    "services/closed_statement_result.py",
    "services/statement_daily_twrr.py",
    "services/statement_exact.py",
    "services/statement_review.py",
    "services/statement_settlement.py",
    "services/statement_endpoints.py",
    "services/statement_payout_coverage.py",
    "domain/daily_twrr.py",
    "domain/daily_return_period.py",
    "services/portfolio_annual_evidence.py",
    "services/benchmark.py",
    "services/benchmark_evidence.py",
    "services/portfolio_xirr.py",
    "domain/clean_instrument_return.py",
    "domain/instrument_return.py",
    "domain/money_security.py",
    "domain/monthly_return_chain.py",
    "domain/source_money_classifications.py",
    "domain/xirr.py",
    "domain/xirr_roots.py",
    "services/broker_internal_funding.py",
    "services/broker_money.py",
    "services/broker_month_journal.py",
    "services/broker_dividends.py",
    "services/broker_proof_scopes.py",
    "services/broker_money_lifecycle.py",
    "services/payout_reconciliation.py",
    "services/payout_entitlements.py",
    "services/payout_review.py",
    "services/applied_statement_events.py",
    "services/mybroker_identity.py",
    "services/mybroker_corrections.py",
    "services/mybroker_dispositions.py",
    "broker_scope_schema.py",
    "services/broker_money_ownership.py",
    "services/broker_statement_money.py",
    "services/broker_statement_evidence.py",
    "services/broker_statement_recheck.py",
    "services/broker_trade_money.py",
    "services/executed_trades.py",
    "services/clean_closed_position.py",
    "services/clean_instrument_return.py",
    "services/clean_gold_returns.py",
    "services/owner_manual_gold_history.py",
    "services/clean_purchase_returns.py",
    "services/purchase_rights.py",
    "services/purchase_totals.py",
    "services/position_results.py",
    "services/clean_repo_pairs.py",
    "services/clean_redemption.py",
    "services/clean_sale_nkd.py",
    "services/mybroker_money_candidates.py",
    "services/returns_read_inputs.py",
    "services/source_investment_proofs.py",
    "services/source_bond_valuation.py",
    "services/source_intake.py",
    "services/source_account_history.py",
    "services/source_instrument_events.py",
    "services/source_instrument_returns.py",
    "services/source_trade_identity.py",
    "services/source_custody_compat.py",
    "services/source_money_classifications.py",
    "services/source_redemption_evidence.py",
    "services/source_monthly_internal_evidence.py",
    "services/source_monthly_returns.py",
    "services/source_report_preview.py",
    "services/source_return_evidence.py",
    "services/source_return_proofs.py",
    "statement_import/broker_intake_evidence.py",
    "statement_import/investment_money.py",
    "statement_import/investment_report.py",
    "statement_import/alfa_bond_prices.py",
    "statement_import/money.py",
    "statement_import/mybroker.py",
    "statement_import/mybroker_draft_structure.py",
    "statement_import/mybroker_empty_money.py",
    "statement_import/mybroker_metadata.py",
    "statement_import/mybroker_return_structure.py",
)

# Pin the revision alongside the digest so bumping either alone fails the guard.
# Benchmark preview and canonical settlement checks only gate this comparison.
# Investment proofs, retained inputs and numeric kernels are unchanged.
# V27 adjusts account analytical closing operands without writing balances.
# Historical XML/PDF proofs retain their exact prior account calculations.
# Current file-list names and PDF proof retirement change evidence display only;
# positions, cash flows, parser output, and account calculations stay unchanged.
# V32 enforces saved declines across complete source cohorts and refuses late
# declines after effective booking; unchanged proof receipts retain prior derivation.
# V26 opts into existing pending-trade captions for month DRAFT only.
# V25 accepts signed second trade IDs with a numeric-only v24 receipt compatibility edge.
# Investment proof derivation and inputs are unchanged from V23.
# The overview uses the same pinned inputs and eligibility after batching.
# Shared clean metric projection moved to returns_view; proof derivation and inputs are unchanged.
# The XIRR shortcut reaches the original bracket after certifying a unique root.
# V23 adds clean gold FIFO decomposition. Source operands and receipt
# dependencies stay unchanged; V22 retains exact-dependency compatibility.
# Reviewed read-performance changes affect listing/cache reuse only; proof derivation is unchanged.
# Account comparison shares B9 and R08 classified legs, leaving receipts unchanged.
# B9 adds an independently guarded read projection, without changing receipts.
# V5 carries dated redemption quantity and scopes structure-only confirmations;
# compatibility with older proofs
# requires independent review and unchanged account-proof dependencies.
# V35 adds scoped membership and review of statement executions and valuations.
# V36 retains the exact reviewed trade commission once in instrument cash legs.
# V37 reconciles settlement boundaries, closed positions and execution fees.
# V38 verifies explicit PDF closures and forward marks against delivered XML units.
# Reviewed instrument projections leave source account operands unchanged.
# A dated quote in bond_report affects redemption yields only, outside investment proofs.
# AI account references, units, closure and gold coverage project existing proof results.
# Joint statement rates and historical subtotals only project previously verified evidence.
# Neither the original XML/PDF proof derivation nor its persisted operands changed.
# Statement cash, coverage, activity and bond signals project verified data only.
# The stored proof operands, source classifications and rates remain unchanged.
# Independent bond price changes, local calendars and per-account labels are projections.
# The shared payment iterator preserves verified yield cash flows and v38 statement proofs.
# V39 persists optional clean bond prices only on new confirmations. Unchanged V38
# operands remain readable without a price. The rating reminder has no valuation authority.
# The same V39 release also batches journal classification, binding revisions
# and portfolio reads. Snapshot reuse preserves the accepted inputs and math.
# Optional record dates feed advisory checks only. They do not enter existing
# proof operands, settlement, prices or the redemption yield cash-flow iterator.
# Shared broker checks and batched month reads retain the same classification,
# as-of boundaries, source identities and financial operands in each snapshot.
# V40 seals the exact reviewed promotional cash references separately from the
# saved classifications. Existing receipts never infer a new gift approval.
# Daily TWRR only reads current V40 reports. Optional closing quotes cannot
# change persisted statement proofs or the exact performance register.
# Period comparison composes estimates over the same external ledger only.
# Calendar returns and closed amounts reproject current proofs. Their inputs,
# dependencies, interpretation and saved version remain unchanged.
# Archive flags, snapshot conflicts and compensation attribution affect
# read projections only. They consume existing V40 account evidence without
# changing proof inputs, calculation or validity.
# The AI calendar projects existing statement returns and class prices. Direct
# rate diagnostics affect warnings only. V40 proof operands and validity are unchanged.
# #1529 filters empty archive refs only after the investment evidence has been
# evaluated. Proof operands, confirmations and the result calculation are unchanged.
# #1588 discloses the existing fee adjustment without altering classifications,
# investment proofs, external flows or valuation operands.
# #1582–1584 reconcile account movements, compare dated gold values and
# project proven disposals. V40 proof operands and acceptance remain unchanged.
# #1585 projects existing credited rows and dates. #1589 distinguishes missing
# history at the page boundary. Both leave operands, proofs and returns intact.
# #1432 verifies existing account endpoints, payouts and source cash before
# exact TWRR reads. #1595 projects proofs into per-lot income and costs in
# the card and exports. Neither changes how V40 source reports are sealed.
# #1598 shares evidence inside one read and reuses finished position results
# only under an identical GET snapshot. #1600 projects holding durations
# from existing settlement dates. Neither changes how V40 proofs are sealed.
# #1598 reuses finished read projections and indexes evidence in memory.
# V40 still seals the same native inputs, proofs and financial decisions.
# #1130 adds a cash-only inventory for annual tax comparisons. The ordinary
# return reader still requires every section and preserves its V40 blockers.
# V41 seals the case-insensitive outgoing AO rule on new confirmations only.
# New confirmations require identical Money labels before and after text bounding.
# Exact older proofs use their former grammar. The intake-only zero currency
# fact preserves external Money totals without changing custody or S1 facts.
# A partial investment report must keep the position blocker on period totals.
# V42 requires a new investment review for newly matched nine-month tax notes.
# V43 extends bounded XIRR certification and preserves V42 evidence on read.
# The calendar and R08 independently verify their valuation perimeters. The
# local statement assertion grants no new authority to write financial facts.
# V44 adds dated payout scope, forecast coverage and position evidence.
SEMANTICS_PIN = (
    "source_investment_semantics_v44",
    "03da5ba31c3e1128d52f0f109d1dd258d111e4d621ba7ea0a9db729d59a4fae6",
)


def test_investment_semantic_modules_match_revision_pin():
    package = Path(proofs.__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for name in SEMANTIC_MODULES:
        digest.update(name.encode("utf-8") + b"\0")
        # Git checkouts can use LF or CRLF on Windows; normalize only newlines.
        digest.update((package / name).read_text(encoding="utf-8").encode("utf-8") + b"\0")
    actual = (proofs.SEMANTICS_REVISION, digest.hexdigest())
    assert actual == SEMANTICS_PIN, (
        "Investment semantic modules changed: bump SEMANTICS_REVISION and update "
        f"SEMANTICS_PIN after reviewing the semantic module list. Actual: {actual!r}"
    )


def test_oao_annual_invalidation_is_bound_to_the_proof_original():
    narrative = (
        'Дивиденды за 2030 год по акциям ОАО "Synthetic issuer" '
        "(1-01-00000-A). (Удержан налог 13.00 руб.)."
    )
    october = SimpleNamespace(
        document_sha256="october-bound",
        covered_from=date(2030, 10, 1),
        covered_to=date(2030, 10, 31),
    )
    longer = SimpleNamespace(
        document_sha256="october-through-november",
        covered_from=date(2030, 10, 1),
        covered_to=date(2030, 11, 30),
    )
    selected = [
        (october, {"money_classifications": []}, None),
        (longer, {"money_classifications": [{"narrative": narrative}]}, None),
    ]

    assert (
        proofs._has_new_oao_annual_dividend(
            selected, date(2030, 10, 1), date(2030, 10, 31), source_sha256="october-bound"
        )
        is False
    )
    assert (
        proofs._has_new_oao_annual_dividend(
            selected,
            date(2030, 10, 1),
            date(2030, 10, 31),
            source_sha256="october-through-november",
        )
        is True
    )
    assert (
        proofs._has_new_oao_annual_dividend(selected, date(2030, 10, 1), date(2030, 10, 31)) is True
    )


def test_custody_compatibility_is_bound_to_reviewed_implementation():
    from hermes_finance.services import source_custody_compat, source_return_proofs

    actual = hashlib.sha256(Path(source_return_proofs.__file__).read_bytes()).hexdigest()
    assert actual == source_custody_compat.CURRENT_CUSTODY_CODE_SHA256


# A grammar/meaning change must advance the scoped custody revision; an ordinary
# release must not invalidate its immutable source evidence merely by file bytes.
CUSTODY_MODULES = (
    "services/source_return_proofs.py",
    "statement_import/mybroker.py",
    "statement_import/mybroker_return_structure.py",
    "statement_import/mybroker_draft_structure.py",
    "statement_import/mybroker_metadata.py",
)
# Coupon record dates are optional money metadata. They do not alter
# the custody grammar, quantities or settlement evidence.
# #1130 never opts custody into the separate tax money inventory. Unknown
# transfers still block the full report, including after a successful tax read.
# V5 recognizes the exact final tax caption as a display control only.
CUSTODY_PIN = (
    "source_custody_structure_v5",
    "33640187aacba929809c78d9c031996c28f5c9e8e0e3773b60eb2ad97ad3a982",
)


def test_scoped_custody_semantics_match_reviewed_grammar():
    from hermes_finance.services import source_return_proofs

    package = Path(proofs.__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for name in CUSTODY_MODULES:
        digest.update(name.encode() + b"\0")
        digest.update((package / name).read_text(encoding="utf8").encode() + b"\0")
    assert (source_return_proofs.STRUCTURE_SEMANTICS, digest.hexdigest()) == CUSTODY_PIN
