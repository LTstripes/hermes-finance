const ownerCashClaimNames = [
  "original_row_identifiable",
  "posted_cash_date_confirmed",
  "signed_cash_convention_confirmed",
  "owner_capital_crossing",
  "not_income_tax_promotion_or_internal_cash",
  "not_settlement_or_commission",
  "cash_not_in_kind",
  "not_tracked_account_transfer",
  "counterparty_outside_account_boundary",
  "complete_occurrence_set_is_one_event",
] as const;

export function ownerCashClaimsFor(
  plan: { source_set_fingerprint: string; review_context_digest: string },
  reference = "desktop-account-boundary-review",
) {
  return {
    provenance_kind: "owner_attested_source_row",
    reference,
    direction: "contribution",
    source_set_fingerprint: plan.source_set_fingerprint,
    review_context_digest: plan.review_context_digest,
    ...Object.fromEntries(ownerCashClaimNames.map((name) => [name, true])),
  };
}
