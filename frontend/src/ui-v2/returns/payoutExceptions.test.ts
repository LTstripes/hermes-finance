import { expect, test } from "vitest";
import type { InstrumentEvent } from "../../api/sourceReturns";
import { instrumentCardFixture } from "./overallFixtures";
import { payoutExceptions } from "./payoutExceptions";

function sample() {
  const [account] = instrumentCardFixture().accounts;
  if (!account.detail) throw new Error("missing synthetic detail");
  const { events } = account.detail.analysis;
  const row: InstrumentEvent<string> = {
    ...events[0],
    event_key: "money:1",
    native_source_account: "SYNTH-A",
    kind: "UNRESOLVED",
    isin: null,
    effective_isin: null,
    current: false,
    counted: false,
    classification: "unknown",
    classification_origin: "user_choice",
    classification_status: "confirmed",
    reason_codes: ["unrecognized_money", "payout_classification_conflict"],
    cash_legs: [
      {
        ownership: "money:1",
        role: "unknown",
        date: "2030-05-12",
        account_cash_kopecks: "12345",
        instrument_flow_kopecks: "-12345",
        source_references: ["private-reference"],
      },
    ],
  };
  return { account, events, row };
}

test("a conflicting deposit can be a payout without being a refusal", () => {
  const { account, events, row } = sample();
  events.push({ ...row, classification: "external_deposit" });
  expect(payoutExceptions(account)).toEqual([
    expect.stringContaining("Возможная выплата по счёту 12.05.2030"),
  ]);
  expect(payoutExceptions(account)[0]).not.toContain("Не принимать");
});

test("one saved decision per account operation, never per source reference", () => {
  const { account, events, row } = sample();
  events.push(row, { ...row, source_references: ["another-reference"] });
  expect(payoutExceptions(account)).toEqual([
    "Возможная выплата по счёту 12.05.2030 · 123,45\u00a0₽. При разборе операции выбрано «Не принимать».",
  ]);
});

test("an assumption, a conflicting choice and missing cash are not a confirmed refusal or zero", () => {
  const { account, events, row } = sample();
  events.push(
    {
      ...row,
      classification_origin: "default_rule",
      classification_status: "assumed",
      cash_legs: [],
    },
    {
      ...row,
      event_key: "other",
      reason_codes: [...row.reason_codes, "overlap_flow_choice_conflict"],
    },
  );
  expect(payoutExceptions(account)).toEqual([
    expect.stringContaining("сумма не подтверждена. Вид операции не подтверждён"),
    expect.stringContaining("Сведения об операции расходятся"),
  ]);
  events.push(row);
  expect(payoutExceptions(account)[0]).toContain("Сведения об одной возможной выплате");
});

test("only unresolved or conflicting payout hints in the selected account and period", () => {
  const { account, events, row } = sample();
  events.push(
    { ...row, kind: "COUPON", reason_codes: ["unattributed_income"] },
    { ...row, kind: "DIVIDEND", reason_codes: ["payout_link_missing"] },
    { ...row, reason_codes: ["unrecognized_money"] },
    { ...row, isin: "RU000A000099" },
    { ...row, native_source_account: "SYNTH-B" },
    { ...row, event_date: "2030-04-30" },
    { ...row, event_date: "2030-06-01" },
  );
  expect(payoutExceptions(account)).toEqual([]);
  events.push({ ...row, event_date: "2030-05-31" });
  expect(payoutExceptions(account)).toEqual([
    expect.stringContaining("31.05.2030 · сумма не подтверждена"),
  ]);
});
