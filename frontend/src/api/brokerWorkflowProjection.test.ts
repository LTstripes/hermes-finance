import { expect, it } from "vitest";
import type { BrokerSource } from "./brokerSources";
import {
  brokerWorkflowIdentityKey,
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
