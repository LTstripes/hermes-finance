import { expect, it } from "vitest";
import type { BrokerSource } from "./brokerSources";
import {
  brokerWorkflowIdentityKey,
  clearBrokerWorkflowFinancialFacts,
  mergeBrokerWorkflowFiles,
  markBrokerXmlMissingFromReadback,
  markBrokerXmlSourceReadUnavailable,
  projectBrokerWorkflowResult,
  projectBrokerXmlSourceRow,
  type BrokerWorkflowFileResult,
} from "./brokerWorkflowProjection";

const operation = {
  occurrence: { import_id: 8, section: "money" as const, ordinal: 2 },
  description: "synthetic coupon",
  account_id: 41,
  date: "2030-01-10",
  signed_amount: "25.00",
  currency: "RUB",
  classification: "coupon",
  reason: "requires review",
  action: "review" as const,
};

function source(
  operationIssues: BrokerSource["operation_issues"] = [],
  moneyDecisions: BrokerSource["money_decisions"] = [],
): BrokerSource {
  return {
    intake_id: 81,
    document_sha256: "xml-digest",
    filename: "statement.xml",
    filename_digest: "name-digest",
    kind: "mybroker_xml",
    slot: "account-41",
    source_accounts: ["account-41"],
    covered_from: "2030-01-01",
    covered_to: "2030-01-31",
    state: "financial_data_accepted",
    exceptions: [],
    operation_issues: operationIssues,
    money_decisions: moneyDecisions,
    head_seq: 1,
    request_ids: ["request"],
  };
}

function acceptedRow(overrides: Partial<BrokerWorkflowFileResult> = {}): BrokerWorkflowFileResult {
  return {
    name: "statement.xml",
    status: "processed",
    summary: "accepted",
    intakeId: 81,
    accountId: 41,
    accountName: "Synthetic account",
    positions: 3,
    trades: 2,
    endingCash: "1200.00",
    payouts: "4 записано",
    payoutsStatus: "ready",
    fundingTransferStatus: "none",
    ...overrides,
  };
}

it("projects fresh remaining operations into both row and workflow headlines", () => {
  const row = projectBrokerXmlSourceRow(acceptedRow(), source([operation]));
  const workflow = projectBrokerWorkflowResult([row]);

  expect(row.status).toBe("partial");
  expect(row.operationIssues).toEqual([{ ...operation, declined: false }]);
  expect(workflow.status).toBe("partial");
  expect(workflow.title).toBe("Выписки обработаны частично");
  expect(workflow.summary).toContain("1 требуют разбора");
  expect(workflow.files[0].status).toBe("partial");
});

it("projects substantive review issues and decision state while ignoring information codes alone", () => {
  const reviewed = projectBrokerXmlSourceRow(acceptedRow(), {
    ...source(),
    review_issues: [{ code: "source_intake_receipt_authority_changed" }],
  });
  const decision = projectBrokerXmlSourceRow(acceptedRow(), {
    ...source(),
    state: "needs_decision",
    exceptions: ["source_intake_receipt_authority_changed"],
  });
  const informational = projectBrokerXmlSourceRow(acceptedRow(), {
    ...source(),
    information_codes: ["source_structure_recognized"],
  });

  expect(projectBrokerWorkflowResult([reviewed])).toMatchObject({
    status: "partial",
    title: "Выписки обработаны частично",
  });
  expect(reviewed.issues).toEqual([{ code: "source_intake_receipt_authority_changed" }]);
  expect(decision.status).toBe("partial");
  expect(decision.issues).toEqual([{ code: "source_intake_receipt_authority_changed" }]);
  expect(informational.status).toBe("processed");
});

it("counts only confirmed unknown decisions as declined operations", () => {
  const externalFundingIssue = {
    ...operation,
    occurrence: { ...operation.occurrence, ordinal: 5 },
    classification: "external_deposit",
  };
  const unknownIssue = {
    ...operation,
    occurrence: { ...operation.occurrence, ordinal: 6 },
    classification: "unknown",
  };
  const row = projectBrokerXmlSourceRow(
    acceptedRow(),
    source(
      [externalFundingIssue, unknownIssue],
      [
        { ordinal: 2, classification: "coupon", status: "confirmed" },
        { ordinal: 5, classification: "external_funding", status: "confirmed" },
        { ordinal: 6, classification: "unknown", status: "confirmed" },
      ],
    ),
  );

  expect(row.summary).toContain("отклонено операций: 1");
  expect(row.summary).not.toContain("отклонено операций: 2");
  expect(row.summary).not.toContain("отклонено операций: 3");
  expect(row.operationIssues?.map((item) => item.declined)).toEqual([false, true]);
});

it("keeps confirmed XML facts when source refresh fails and marks payouts unavailable", () => {
  const row = markBrokerXmlSourceReadUnavailable(acceptedRow());
  const workflow = projectBrokerWorkflowResult([row]);

  expect(row).toMatchObject({
    status: "unconfirmed",
    unconfirmed: "списка источников",
    positions: 3,
    trades: 2,
    endingCash: "1200.00",
    payouts: "не подтверждены чтением",
    payoutsStatus: "unavailable",
  });
  expect(row.summary).toContain("позиции 3");
  expect(row.summary).toContain("сделки 2");
  expect(row.summary).toContain("200");
  expect(row.summary).not.toContain("выплаты 0");
  expect(workflow.status).toBe("unconfirmed");
  expect(workflow.title).toBe("Результат записи не подтверждён");
});

it("keeps a failed Money readback phase when only the source list is refreshed", () => {
  const moneyUnconfirmed = acceptedRow({
    status: "unconfirmed",
    unconfirmed: "Денежные операции",
    financialReadbackVerified: false,
    summary: "Денежные операции не подтверждены точным чтением.",
  });
  const marked = markBrokerXmlSourceReadUnavailable(moneyUnconfirmed);
  const reconciled = mergeBrokerWorkflowFiles(
    [moneyUnconfirmed],
    [projectBrokerXmlSourceRow(acceptedRow(), source())],
  );

  expect(marked.unconfirmed).toBe("Денежные операции");
  expect(reconciled[0]).toMatchObject({
    status: "unconfirmed",
    unconfirmed: "Денежные операции",
    financialReadbackVerified: false,
    summary: "Денежные операции не подтверждены точным чтением.",
  });
  expect(projectBrokerWorkflowResult(reconciled).title).toBe("Результат записи не подтверждён");
});

it("merges changed saved issues while retaining attempt-only failures", () => {
  const failed = {
    name: "duplicate.xml",
    status: "failed" as const,
    summary: "Оригинал с таким именем не совпадает.",
    uploadIndex: 1,
    documentSha256: "replacement-bytes",
    filenameDigest: "duplicate-name",
    identityKey: "upload:1:replacement-bytes:duplicate-name",
  };
  const prior = acceptedRow({
    identityKey: "intake:81",
    status: "processed",
    documentSha256: "xml-digest",
    filenameDigest: "name-digest",
  });
  const fresh = projectBrokerXmlSourceRow(prior, {
    ...source([operation]),
    state: "needs_decision",
  });
  const merged = mergeBrokerWorkflowFiles([prior, failed], [fresh]);
  const projected = projectBrokerWorkflowResult(merged);

  expect(merged.map((row) => row.status)).toEqual(["partial", "failed"]);
  expect(projected.status).toBe("partial");
  expect(projected.title).toBe("Часть файлов не сохранена");
});

it("preserves an unchanged partial attempt but resolves it when fresh source state changes", () => {
  const partialAttempt = projectBrokerXmlSourceRow(
    acceptedRow({
      status: "partial",
      attemptNeedsReview: true,
      operationIssues: [operation],
      summary: "Операция требует проверки по результату обработки.",
    }),
    source([operation]),
  );
  const unchangedServerState = projectBrokerXmlSourceRow(acceptedRow(), source([operation]));
  const unchanged = mergeBrokerWorkflowFiles([partialAttempt], [unchangedServerState]);
  const resolvedServerState = projectBrokerXmlSourceRow(acceptedRow(), source([]));
  const resolved = mergeBrokerWorkflowFiles([partialAttempt], [resolvedServerState]);

  expect(partialAttempt.attemptNeedsReview).toBe(true);
  expect(partialAttempt.sourceProjectionFingerprint).toBe(
    unchangedServerState.sourceProjectionFingerprint,
  );
  expect(partialAttempt.intakeId).toBe(unchangedServerState.intakeId);
  expect(unchanged).toHaveLength(1);
  expect(unchanged[0]).toMatchObject({ status: "partial", attemptNeedsReview: true });
  expect(unchanged[0].summary).toContain("к решению: 1 выплата");
  expect(resolved[0]).toMatchObject({ status: "processed", operationIssues: [] });
  expect(projectBrokerWorkflowResult(resolved)).toMatchObject({
    status: "success",
    title: "Выписки успешно обработаны",
  });
});

it("clears a resolved manual-accept row and reprojects the headline with other accounts intact", () => {
  const stale = acceptedRow({
    status: "partial",
    operationIssues: [operation],
    summary: "old partial summary",
  });
  const otherAccount = acceptedRow({
    name: "other.xml",
    intakeId: 82,
    accountId: 42,
    accountName: "Other account",
    documentSha256: "other-digest",
    filenameDigest: "other-name",
  });
  const resolved = projectBrokerXmlSourceRow(stale, source([]));
  const workflow = projectBrokerWorkflowResult([resolved, otherAccount]);

  expect(resolved.status).toBe("processed");
  expect(resolved.operationIssues).toEqual([]);
  expect(resolved.summary).not.toContain("отдельные операции не подтверждены");
  expect(workflow.status).toBe("success");
  expect(workflow.title).toBe("Выписки успешно обработаны");
  expect(workflow.summary).toContain("2/2 файлов");
  expect(workflow.files.map((row) => row.accountId)).toEqual([41, 42]);
});

it("uses typed attempt and source identity instead of filenames", () => {
  const sameNameFirst = brokerWorkflowIdentityKey({
    uploadIndex: 0,
    documentSha256: "bytes-a",
    filenameDigest: "same-name",
  });
  const sameNameSecond = brokerWorkflowIdentityKey({
    uploadIndex: 1,
    documentSha256: "bytes-b",
    filenameDigest: "same-name",
  });
  const renamedFirst = brokerWorkflowIdentityKey({
    intakeId: 81,
    documentSha256: "same-bytes",
    filenameDigest: "first-name",
  });
  const renamedSecond = brokerWorkflowIdentityKey({
    intakeId: 82,
    documentSha256: "same-bytes",
    filenameDigest: "second-name",
  });

  expect(sameNameFirst).not.toBe(sameNameSecond);
  expect(renamedFirst).not.toBe(renamedSecond);
});

it("strips receipt facts and attempt summary when a partial XML has no active receipt", () => {
  const previous = acceptedRow({
    sourceKind: "mybroker_xml",
    status: "partial",
    attemptNeedsReview: true,
    confirmed: ["accepted positions and trades"],
    summary: "stale: positions 3; cash 1200.00; trades 2; payouts 4",
  });
  const freshWithoutReceipt = projectBrokerXmlSourceRow(
    {
      ...clearBrokerWorkflowFinancialFacts(previous),
      status: "partial",
      summary: "Saved XML is no longer connected to an accepted financial receipt.",
      payouts: "не подтверждены чтением",
      payoutsStatus: "unavailable",
    },
    { ...source(), state: "file_saved" },
  );
  const reconciled = mergeBrokerWorkflowFiles([previous], [freshWithoutReceipt]);

  expect(reconciled[0]).toMatchObject({
    status: "partial",
    attemptNeedsReview: true,
    summary: "Saved XML is no longer connected to an accepted financial receipt.",
  });
  expect(reconciled[0]).not.toHaveProperty("accountId", 41);
  expect(reconciled[0]).not.toHaveProperty("positions", 3);
  expect(reconciled[0]).not.toHaveProperty("trades", 2);
  expect(reconciled[0]).not.toHaveProperty("endingCash", "1200.00");
  expect(reconciled[0]).not.toHaveProperty("confirmedPayoutCount", 4);
  expect(reconciled[0].confirmed).toBeUndefined();
  expect(reconciled[0].summary).not.toContain("1200.00");
});

it("clears financial facts idempotently when both XML and its receipt disappear", () => {
  const previous = acceptedRow({
    sourceKind: "mybroker_xml",
    financialReadbackVerified: true,
    confirmed: ["accepted positions and trades"],
  });
  const missing = mergeBrokerWorkflowFiles([previous], [])[0];
  const repeated = mergeBrokerWorkflowFiles([missing], [])[0];

  expect(missing).toMatchObject({
    status: "unconfirmed",
    payoutsStatus: "unavailable",
  });
  for (const row of [missing, repeated]) {
    expect(row.accountId).toBeUndefined();
    expect(row.accountName).toBeUndefined();
    expect(row.positions).toBeUndefined();
    expect(row.trades).toBeUndefined();
    expect(row.endingCash).toBeUndefined();
    expect(row.confirmedPayoutCount).toBeUndefined();
    expect(row.confirmed).toBeUndefined();
    expect(row.financialReadbackVerified).not.toBe(true);
    expect(row.summary).not.toMatch(/positions 3|trades 2|1200\.00|payouts 4/);
    expect(row.summary).toContain("отсутствует в повторном чтении источников");
  }
  expect(repeated.summary).toBe(missing.summary);
});

it("does not call a server-present but filtered XML missing from the readback", () => {
  const previous = acceptedRow({
    sourceKind: "mybroker_xml",
    uploadIndex: 0,
    identityKey: "upload:0:xml-digest:name-digest",
    documentSha256: "xml-digest",
    filenameDigest: "name-digest",
    summary: "prior row retained while a newer replacement is shown",
  });
  const identityKeys = new Set([
    brokerWorkflowIdentityKey({ intakeId: previous.intakeId }),
    brokerWorkflowIdentityKey({
      documentSha256: previous.documentSha256,
      filenameDigest: previous.filenameDigest,
    }),
  ]);
  const reconciled = mergeBrokerWorkflowFiles([previous], [], identityKeys);

  expect(reconciled).toEqual([previous]);
  expect(reconciled[0].summary).not.toContain("отсутствует в повторном чтении источников");
});

it("keeps an unresolved Money phase across missing XML and base-receipt recovery", () => {
  const moneyUnconfirmed = acceptedRow({
    sourceKind: "mybroker_xml",
    status: "unconfirmed",
    unconfirmed: "Денежные операции",
    financialReadbackVerified: false,
    summary: "Денежные операции не подтверждены точным чтением.",
  });
  const missing = markBrokerXmlMissingFromReadback(moneyUnconfirmed);
  const baseReceiptOnly = projectBrokerXmlSourceRow(
    acceptedRow({ financialReadbackVerified: true }),
    source(),
  );
  const recovered = mergeBrokerWorkflowFiles([missing], [baseReceiptOnly])[0];

  expect(missing.unconfirmed).toBe("Денежные операции");
  expect(missing.positions).toBeUndefined();
  expect(recovered).toMatchObject({
    status: "unconfirmed",
    unconfirmed: "Денежные операции",
    financialReadbackVerified: false,
  });
  expect(recovered.positions).toBe(3);
  const restored = projectBrokerXmlSourceRow(missing, source());
  expect(restored.summary).toContain("Денежные операции");
  expect(JSON.stringify(restored)).not.toContain("XML-выписка отсутствует");
  expect(recovered.summary).toContain("Денежные операции");
  expect(JSON.stringify(recovered)).not.toContain("XML-выписка отсутствует");
});

it("uses intake identity before digests when checking whether XML is present on server", () => {
  const previous = acceptedRow({
    sourceKind: "mybroker_xml",
    intakeId: 81,
    documentSha256: "same-xml-digest",
    filenameDigest: "same-filename-digest",
  });
  const serverHasDifferentIntakeWithSameDigests = new Set([
    brokerWorkflowIdentityKey({ intakeId: 82 }),
    brokerWorkflowIdentityKey({
      documentSha256: "same-xml-digest",
      filenameDigest: "same-filename-digest",
    }),
  ]);

  const result = mergeBrokerWorkflowFiles(
    [previous],
    [],
    serverHasDifferentIntakeWithSameDigests,
  )[0];

  expect(result.status).toBe("unconfirmed");
  expect(result.unconfirmed).toBe("списка источников");
  expect(result.summary).toContain("отсутствует в повторном чтении источников");
  expect(result.positions).toBeUndefined();
});

it("keeps exact proof uncertainty and outstanding PDF issues when counts alone match", () => {
  const current: BrokerWorkflowFileResult = {
    name: "saved.pdf",
    sourceKind: "investment_pdf",
    documentSha256: "same-pdf",
    filenameDigest: "saved-name",
    status: "processed",
    proofIds: [8],
    summary: "Сверка сохранена.",
  };
  const prior: BrokerWorkflowFileResult = {
    ...current,
    name: "renamed.pdf",
    filenameDigest: "other-name",
    uploadIndex: 0,
    status: "partial",
    details: ["unresolved movement"],
    summary: "Часть данных требует сверки.",
  };
  const uncertain: BrokerWorkflowFileResult = {
    ...prior,
    status: "unconfirmed",
    unconfirmed: "сверки инвестиционного PDF",
  };
  expect(mergeBrokerWorkflowFiles([prior], [current])).toEqual([prior]);
  expect(mergeBrokerWorkflowFiles([uncertain], [current])).toEqual([uncertain]);
  expect(mergeBrokerWorkflowFiles([prior], [{ ...current, proofIds: [9] }])).toMatchObject([
    { name: "renamed.pdf", status: "processed", proofIds: [9] },
  ]);
});
