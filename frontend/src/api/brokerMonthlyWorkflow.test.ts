import { webcrypto } from "node:crypto";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  acceptBrokerSourceOperation,
  payoutCountLabel,
  processBrokerMonthlyFiles,
} from "./brokerMonthlyWorkflow";
import type { BrokerMonthPreview, BrokerMonthReadback } from "./brokerMonths";
import type { BrokerSource } from "./brokerSources";
import { ApiClientError } from "./client";

const api = vi.hoisted(() => ({
  accounts: vi.fn(),
  mappings: vi.fn(),
  batches: vi.fn(),
  previewMonth: vi.fn(),
  applyMonth: vi.fn(),
  readMonth: vi.fn(),
  previewMoney: vi.fn(),
  prepareMoney: vi.fn(),
  previewBroker: vi.fn(),
  applyMoney: vi.fn(),
  applyPrepared: vi.fn(),
  readMoney: vi.fn(),
  previewProof: vi.fn(),
  confirmProof: vi.fn(),
  readProof: vi.fn(),
  reports: vi.fn(),
  readSources: vi.fn(),
  saveProofName: vi.fn(),
  instruments: vi.fn(),
  inspectStatement: vi.fn(),
  prepareStatement: vi.fn(),
  applyStatement: vi.fn(),
  verifyStatement: vi.fn(),
  flows: vi.fn(),
}));
const readbacks = new Map<string, BrokerMonthReadback>();
const accountByRequest = new Map<string, number>();
const moneyByRequest = new Map<string, Record<string, unknown>>();
let sourceMoney: { kind: string; trade_identity?: string | null }[] = [];

vi.mock("./accounts", () => ({ listAccounts: api.accounts }));
vi.mock("./brokerIdentityMappings", () => ({ listBrokerIdentityMappings: api.mappings }));
vi.mock("./brokerMonths", () => ({
  listBrokerMonths: api.batches,
  previewBrokerMonth: api.previewMonth,
  applyBrokerMonth: api.applyMonth,
  readBrokerMonth: api.readMonth,
}));
vi.mock("./brokerMoney", () => ({
  previewStatementMoney: api.previewMoney,
  prepareBrokerMoney: api.prepareMoney,
  previewBrokerMoney: api.previewBroker,
  applyStatementMoney: api.applyMoney,
  applyBrokerMoney: api.applyPrepared,
  readBrokerMoney: api.readMoney,
}));
vi.mock("./sourceReportPreview", () => ({
  previewSourceReports: api.previewProof,
  confirmInvestmentReport: api.confirmProof,
  getInvestmentProofRequest: api.readProof,
  getInvestmentReports: api.reports,
}));
vi.mock("./brokerSources", () => ({
  readBrokerSources: api.readSources,
  brokerFileIdentity: async () => ({
    document_sha256: "PDF-SHA",
    filename_digest: "FILE-NAME-SHA",
  }),
  saveInvestmentProofDisplayName: api.saveProofName,
}));
vi.mock("./instruments", () => ({ listInstruments: api.instruments }));
vi.mock("./investmentFlows", () => ({ listInvestmentFlows: api.flows }));
vi.mock("./statementImport", () => ({
  inspectStatement: api.inspectStatement,
  prepareStatement: api.prepareStatement,
  applyStatement: api.applyStatement,
}));
vi.mock("../ui-v2/UiV2StatementImportSection", () => ({
  confirmStatementApply: api.verifyStatement,
}));

const month = { id: 12, year: 2030, month: 1, status: "draft" as const };
function source(identity: string, sha: string): BrokerSource {
  return {
    intake_id: 1,
    document_sha256: sha,
    filename_digest: `${sha}-filename`,
    filename_account: identity,
    kind: "mybroker_xml",
    slot: identity,
    source_accounts: [identity],
    covered_from: "2030-01-01",
    covered_to: "2030-01-31",
    state: "file_saved",
    exceptions: [],
    head_seq: 1,
    request_ids: ["save"],
  };
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.stubGlobal("crypto", webcrypto);
  readbacks.clear();
  accountByRequest.clear();
  moneyByRequest.clear();
  sourceMoney = [{ kind: "coupon", trade_identity: null }];
  api.accounts.mockResolvedValue([
    { id: 41, name: "Основной", account_type: "brokerage", status: "active" },
    { id: 42, name: "ИИС", account_type: "iis", status: "active" },
  ]);
  api.mappings.mockResolvedValue([
    {
      mapping_id: 1,
      status: "effective",
      subject_kind: "account",
      provider_identity: "A",
      hermes_target_id: 41,
    },
    {
      mapping_id: 2,
      status: "effective",
      subject_kind: "account",
      provider_identity: "B",
      hermes_target_id: 42,
    },
  ]);
  api.batches.mockResolvedValue([]);
  api.previewMonth.mockImplementation(
    async (_file: File, intent: { account_id: number }) =>
      ({
        reporting_month_id: 12,
        account_id: intent.account_id,
        contract_version: "broker_month_v1",
        confirmation_digest: `digest-${intent.account_id}`,
        account_bindings: [],
        account_aliases: [
          {
            identity: intent.account_id === 41 ? "A" : "B",
            hermes_id: intent.account_id,
            origins: ["filename_account"],
            target_name: null,
            action: "reuse",
            mapping_id: intent.account_id === 41 ? 1 : 2,
          },
        ],
        document: { document_sha256: intent.account_id === 41 ? "a" : "b" },
        identity: { instruments: [], evidence_gaps: [] },
        conflicts: [],
        exceptions: [],
        can_apply: true,
        bookkeeping_ready: true,
        cash_control_difference_kopecks: null,
        opening_date: "2030-01-01",
        ending_date: "2030-01-31",
      }) as unknown as BrokerMonthPreview,
  );
  api.applyMonth.mockImplementation(async (_file, intent, digest, requestId) => {
    accountByRequest.set(requestId, intent.account_id);
    const result = {
      contract_version: "broker_month_v1",
      reporting_month_id: 12,
      account_id: intent.account_id,
      request_id: requestId,
      confirmation_digest: digest,
      import_id: intent.account_id,
      status: "draft",
      exceptions: [],
      bookkeeping_ready: true,
      accepted: {
        document: {
          document_sha256: intent.account_id === 41 ? "a" : "b",
          money: sourceMoney,
          trades: [{ identity: "trade-1" }],
        },
        position_ids: [intent.account_id],
        cash_id: intent.account_id,
        trade_ids: [],
        source_digest: `source-${intent.account_id}`,
        projection_digest: `projection-${intent.account_id}`,
      },
    } as unknown as BrokerMonthReadback;
    readbacks.set(requestId, result);
    return result;
  });
  api.readMonth.mockImplementation(async (id: string) => readbacks.get(id));
  api.previewMoney.mockImplementation(async (_file: File, baseId: string) => ({
    confirmation_digest: "a".repeat(64),
    can_apply: true,
    blockers: [],
    intent: {
      base_request_id: baseId,
      reporting_month_id: 12,
      account_id: accountByRequest.get(baseId),
    },
  }));
  api.prepareMoney.mockImplementation(async (_file: File, intent: Record<string, unknown>) => ({
    contract_version: "broker_money_preparation_v1",
    intent: { ...intent, money_decisions: [] },
    rows: [],
    preview: { confirmation_digest: "b".repeat(64), can_apply: true, decisions: [] },
    can_apply: true,
  }));
  api.applyMoney.mockImplementation(async (_file, baseId, digest, requestId) => {
    const accountId = accountByRequest.get(baseId);
    const accepted = {
      contract_version: "broker_money_v3",
      request_id: requestId,
      base_request_id: baseId,
      confirmation_digest: digest,
      account_id: accountId,
      reporting_month_id: 12,
      accepted: {},
      targets: [],
      current_targets: [],
      exceptions: [],
      bookkeeping_ready: true,
    };
    moneyByRequest.set(requestId, accepted);
    return accepted;
  });
  api.readMoney.mockImplementation(async (requestId: string) => {
    const item = moneyByRequest.get(requestId);
    if (!item)
      throw new ApiClientError(404, {
        code: "broker_month_not_found",
        message: "not found",
        details: [],
      });
    const accountId = accountByRequest.get(String(item?.base_request_id));
    return {
      contract_version: "broker_money_v3",
      account_id: accountId,
      reporting_month_id: 12,
      targets: [],
      current_targets: [],
      accepted: item?.accepted ?? {},
      exceptions: [],
      bookkeeping_ready: true,
      ...item,
    };
  });
  api.applyPrepared.mockImplementation(async (_files, intent, digest, requestId) => {
    const targets = intent.money_decisions.map((decision: { role: string }, index: number) => ({
      role: decision.role,
      target_id: index + 1,
      effective: true,
      exceptions: [],
    }));
    const accepted = {
      contract_version: "broker_money_v2",
      request_id: requestId,
      base_request_id: intent.base_request_id,
      confirmation_digest: digest,
      account_id: intent.account_id,
      reporting_month_id: intent.reporting_month_id,
      accepted: {
        occurrences: intent.money_decisions.map(
          (decision: { seed: { import_id: number; section: string; ordinal: number } }) =>
            decision.seed,
        ),
      },
      targets,
      current_targets: targets,
      exceptions: [],
      bookkeeping_ready: true,
    };
    moneyByRequest.set(requestId, accepted);
    return accepted;
  });
  api.previewProof.mockResolvedValue({
    contract: "xml-pdf-source-return-preview-v1",
    financial_apply_available: false,
    close_available: false,
    pdf_period: { covered_from: "2030-01-01", covered_to: "2030-01-31" },
    pdf_payout_rows: 2,
    source_accounts: ["A", "B"],
    intervals: [
      {
        source_account: "A",
        closing_date: "2030-01-31",
        reconciliation: { xml_payout_occurrences: 1, linked_payout_occurrences: 1 },
        unresolved_movements: [],
        unallocated_payouts: [],
      },
    ],
    persistence: {
      available: true,
      reason_codes: [],
      preview_digest: "proof-digest",
      form_token: "synthetic-form-token",
      replacements: [],
    },
  });
  api.confirmProof.mockImplementation(
    async (intent: { request_id: string; preview_digest: string }) => ({
      ...intent,
      proof_ids: [8],
      current: true,
      financial_authority: "none",
    }),
  );
  api.readProof.mockImplementation(async (requestId: string) => ({
    request_id: requestId,
    preview_digest: "proof-digest",
    proof_ids: [8],
    current: true,
    financial_authority: "none",
  }));
  api.reports.mockResolvedValue({ reports: [{ proof_id: 8, status: "current", interval: {} }] });
  api.instruments.mockResolvedValue([{ id: 91, isin: "RU000A0TEST1", is_active: true }]);
  api.flows.mockResolvedValue([]);
  api.saveProofName.mockResolvedValue({ saved_proofs: 1, financial_effects: 0 });
  api.inspectStatement.mockResolvedValue({
    status: "applicable",
    rows: [{ status: "matched", provider_account_ref: "A", isin: "RU000A0TEST1" }],
  });
  api.prepareStatement.mockResolvedValue({
    document_sha256: "income-pdf-sha",
    rows: [
      {
        status: "matched",
        duplicate_class: null,
        candidates: [],
        natural_identity: "payout-1",
        material_fingerprint: "payout-fp-1",
        expected_hermes_account_id: 41,
        expected_hermes_instrument_id: 91,
        expected_candidate_ids: [],
        event_date: "2030-01-15",
      },
    ],
  });
  api.applyStatement.mockResolvedValue({
    success: true,
    selected_count: 1,
    items: [
      {
        natural_identity: "payout-1",
        material_fingerprint: "payout-fp-1",
        applied_statement_event_id: 5,
        investment_cash_flow_id: 16,
      },
    ],
  });
  api.verifyStatement.mockResolvedValue(undefined);
});

afterEach(() => vi.unstubAllGlobals());

it("processes two mapped XML accounts and an investment PDF after one batch upload", async () => {
  const xmlA = new File(["A"], "a.xml");
  const xmlB = new File(["B"], "b.xml");
  const pdf = new File(["PDF"], "investment.pdf");
  const a = source("A", "a");
  const b = source("B", "b");
  const input = [xmlA, xmlB, pdf];
  const output = await processBrokerMonthlyFiles(month, input, { items: [a, b] }, [
    { index: 0, item: a, error: null },
    { index: 1, item: b, error: null },
    { index: 2, item: null, error: { code: "broker_source_investment_pdf", message: "PDF" } },
  ]);
  expect(output.status).toBe("success");
  expect(output.summary).toContain("3/3");
  expect(output.files.filter((file) => file.accountId != null).map((file) => file.payouts)).toEqual(
    ["0", "0"],
  );
  expect(api.previewMonth).toHaveBeenCalledTimes(2);
  expect(api.applyMonth).toHaveBeenCalledTimes(2);
  expect(api.readMonth).toHaveBeenCalledTimes(2);
  expect(api.previewMoney).toHaveBeenCalledTimes(2);
  expect(api.readMoney).toHaveBeenCalledTimes(2);
  expect(api.previewProof).toHaveBeenCalledTimes(1);
  expect(api.confirmProof).toHaveBeenCalledTimes(1);
  expect(api.readProof).toHaveBeenCalledTimes(1);
  expect(api.reports).toHaveBeenCalledTimes(1);
});

it("labels an empty payout count as zero while keeping positive counts explicit", () => {
  expect(payoutCountLabel(0)).toBe("0");
  expect(payoutCountLabel(3)).toBe("3 записано");
});

it("applies each prepared money row when a sibling needs review", async () => {
  api.prepareMoney.mockImplementationOnce(
    async (_file: File, baseIntent: Record<string, unknown>) => {
      const acceptedOccurrence = { import_id: 41, section: "money" as const, ordinal: 1 };
      const disputedOccurrence = { import_id: 41, section: "money" as const, ordinal: 3 };
      const decision = { role: "coupon", seed: acceptedOccurrence, instrument_id: 91 };
      return {
        contract_version: "broker_money_preparation_v1",
        intent: { ...baseIntent, money_decisions: [decision] },
        rows: [
          {
            occurrence: acceptedOccurrence,
            classification: "coupon",
            status: "prepared",
            requires_confirmation: true,
            review_findings: [],
            existing_payout_candidate_ids: [],
            reason_codes: [],
          },
          {
            occurrence: disputedOccurrence,
            classification: "unknown",
            status: "needs_confirmation",
            requires_confirmation: true,
            review_findings: [],
            existing_payout_candidate_ids: [],
            reason_codes: ["specific_money_review_required"],
          },
        ],
        preview: {
          confirmation_digest: "c".repeat(64),
          can_apply: true,
          decisions: [
            {
              decision,
              occurrences: [acceptedOccurrence],
              target_id: 1,
              action: "create",
              blockers: [],
            },
          ],
        },
        can_apply: true,
      };
    },
  );
  const file = new File(["A"], "a.xml");
  const item: BrokerSource = {
    ...source("A", "a"),
    operation_issues: [
      {
        occurrence: { import_id: 41, section: "money", ordinal: 1 },
        description: "Купон",
        account_id: 41,
        date: "2030-01-15",
        signed_amount: "10.00",
        currency: "RUB",
        classification: "coupon",
        reason: "Запись ещё не подтверждена чтением денежных операций.",
        action: "accept",
      },
      {
        occurrence: { import_id: 41, section: "money", ordinal: 3 },
        description: "Денежная операция",
        account_id: 41,
        date: "2030-01-16",
        signed_amount: "2.00",
        currency: "RUB",
        classification: "unknown",
        reason: "Не удалось однозначно определить тип операции.",
        action: "review",
      },
    ],
  };
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  expect(output.status).toBe("partial");
  expect(api.prepareMoney).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared.mock.calls[0][1].money_decisions).toHaveLength(1);
  expect(output.files[0].operationIssues?.map((row) => row.occurrence.ordinal)).toEqual([3]);
  expect(output.files[0].payouts).toBe("Требует проверки");
});

it("reuses the exact Money v2 receipt when the same XML is imported again", async () => {
  api.batches.mockImplementation(async () => [...readbacks.values()]);
  api.prepareMoney.mockImplementation(async (_file: File, baseIntent: Record<string, unknown>) => {
    const occurrence = { import_id: 41, section: "money" as const, ordinal: 1 };
    const decision = { role: "coupon" as const, seed: occurrence, instrument_id: 91 };
    return {
      contract_version: "broker_money_preparation_v1",
      intent: { ...baseIntent, money_decisions: [decision] },
      rows: [
        {
          occurrence,
          classification: "coupon",
          status: "prepared",
          requires_confirmation: true,
          review_findings: [],
          existing_payout_candidate_ids: [],
          reason_codes: [],
        },
      ],
      preview: {
        contract_version: "broker_money_v2",
        confirmation_digest: "c".repeat(64),
        account_id: 41,
        reporting_month_id: 12,
        base_request_id: baseIntent.base_request_id,
        can_apply: true,
        blockers: [],
        exceptions: [],
        sources: [],
        inventory: [],
        decisions: [
          { decision, occurrences: [occurrence], target_id: 1, action: "create", blockers: [] },
        ],
      },
      can_apply: true,
    };
  });
  api.flows.mockImplementation(async () =>
    [...moneyByRequest.values()]
      .filter((receipt) => receipt.contract_version === "broker_money_v2")
      .map(() => ({ flow_type: "coupon" })),
  );
  const item: BrokerSource = source("A", "a");
  const upload = [{ index: 0, item, error: null }];
  const first = await processBrokerMonthlyFiles(
    month,
    [new File(["A"], "a.xml")],
    { items: [item] },
    upload,
  );
  const second = await processBrokerMonthlyFiles(
    month,
    [new File(["A"], "a.xml")],
    { items: [item] },
    upload,
  );

  expect(first.status).toBe("success");
  expect(second.status).toBe("success");
  expect(api.applyPrepared).toHaveBeenCalledTimes(1);
  const moneyReceipts = [...moneyByRequest.entries()].filter(
    ([, receipt]) => receipt.contract_version === "broker_money_v2",
  );
  expect(moneyReceipts).toHaveLength(1);
  expect(api.readMoney.mock.calls.filter(([id]) => id === moneyReceipts[0][0])).toHaveLength(3);
});

it("directly accepts only the selected saved money occurrence through Money v2", async () => {
  const baseId = "accepted-base";
  const base = {
    contract_version: "broker_month_v1",
    reporting_month_id: 12,
    account_id: 41,
    request_id: baseId,
    confirmation_digest: "a".repeat(64),
    import_id: 41,
    status: "draft",
    exceptions: [],
    bookkeeping_ready: true,
    accepted: {
      document: { document_sha256: "PDF-SHA", money: [], trades: [] },
      position_ids: [],
      cash_id: 41,
      trade_ids: [],
      source_digest: "source-digest",
      projection_digest: "projection-digest",
    },
  } as unknown as BrokerMonthReadback;
  api.batches.mockResolvedValue([base]);
  readbacks.set(baseId, base);
  accountByRequest.set(baseId, 41);
  const selected = {
    role: "account_funding",
    seed: { import_id: 41, section: "money" as const, ordinal: 7 },
  };
  const sibling = {
    role: "account_funding",
    seed: { import_id: 41, section: "money" as const, ordinal: 8 },
  };
  api.prepareMoney.mockResolvedValueOnce({
    contract_version: "broker_money_preparation_v1",
    intent: {
      contract_version: "broker_money_v2",
      base_request_id: baseId,
      reporting_month_id: 12,
      account_id: 41,
      money_decisions: [selected, sibling],
    },
    rows: [
      {
        occurrence: selected.seed,
        classification: "external_deposit",
        status: "prepared",
        requires_confirmation: true,
        review_findings: [],
        existing_payout_candidate_ids: [],
        reason_codes: [],
      },
      {
        occurrence: sibling.seed,
        classification: "external_deposit",
        status: "prepared",
        requires_confirmation: true,
        review_findings: [],
        existing_payout_candidate_ids: [],
        reason_codes: [],
      },
    ],
    preview: { confirmation_digest: "b".repeat(64), can_apply: true, decisions: [] },
    can_apply: true,
  });
  api.previewBroker.mockResolvedValueOnce({
    contract_version: "broker_money_v2",
    confirmation_digest: "c".repeat(64),
    account_id: 41,
    reporting_month_id: 12,
    base_request_id: baseId,
    can_apply: true,
    blockers: [],
    exceptions: [],
    sources: [],
    inventory: [],
    decisions: [{ decision: selected, occurrences: [selected.seed] }],
  });
  const item = {
    ...source("A", "PDF-SHA"),
    filename_digest: "FILE-NAME-SHA",
    account_id: 41,
  };
  const operation = {
    occurrence: selected.seed,
    description: "Пополнение",
    account_id: 41,
    date: "2030-01-15",
    signed_amount: "1000.00",
    currency: "RUB",
    classification: "external_deposit",
    reason: "Запись ещё не подтверждена чтением денежных операций.",
    action: "accept" as const,
  };
  const file = new File(["A"], "a.xml");

  const read = await acceptBrokerSourceOperation(12, item, operation, file);

  if (!read) throw new Error("Expected an exact Money readback");
  expect(read.accepted).toMatchObject({ occurrences: [selected.seed] });
  expect(api.previewBroker).toHaveBeenCalledTimes(1);
  expect(api.previewBroker.mock.calls[0][1].money_decisions).toEqual([selected]);
  expect(api.applyPrepared).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared.mock.calls[0][1].contract_version).toBe("broker_money_v2");
  expect(api.applyPrepared.mock.calls[0][1].money_decisions).toEqual([selected]);
  expect(api.readMoney).toHaveBeenCalledTimes(2);
});

it("does not auto-apply when a security has no exact matched instrument", async () => {
  api.previewMonth.mockResolvedValueOnce({
    reporting_month_id: 12,
    account_id: 41,
    contract_version: "broker_month_v1",
    confirmation_digest: "pending-instrument",
    account_bindings: [],
    account_aliases: [
      {
        identity: "A",
        hermes_id: 41,
        origins: ["filename_account"],
        target_name: null,
        action: "reuse",
        mapping_id: 1,
      },
    ],
    document: { document_sha256: "a" },
    identity: {
      instruments: [
        {
          action: "stage_create",
          mapping_action: "stage_create",
          hermes_id: null,
          evidence_gaps: [],
        },
      ],
      evidence_gaps: [],
    },
    conflicts: [],
    exceptions: [],
    can_apply: true,
    bookkeeping_ready: true,
    cash_control_difference_kopecks: null,
    opening_date: "2030-01-01",
    ending_date: "2030-01-31",
  } as unknown as BrokerMonthPreview);
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  expect(output.status).toBe("partial");
  expect(api.applyMonth).not.toHaveBeenCalled();
  expect(output.files[0].summary).toContain("бумаги требуют проверки");
});

it("keeps an unresolved money row visible without blocking other prepared rows", async () => {
  api.prepareMoney.mockResolvedValueOnce({
    contract_version: "broker_money_preparation_v1",
    intent: {
      contract_version: "broker_money_v2",
      base_request_id: "month-request",
      reporting_month_id: 12,
      account_id: 41,
      money_decisions: [],
    },
    rows: [
      {
        occurrence: { import_id: 41, ordinal: 3, section: "money" },
        classification: "unknown",
        status: "needs_confirmation",
        requires_confirmation: true,
        review_findings: [],
        existing_payout_candidate_ids: [],
        reason_codes: ["specific_money_review_required"],
      },
    ],
    preview: { confirmation_digest: "b".repeat(64), can_apply: true, decisions: [] },
    can_apply: true,
  });
  const file = new File(["A"], "a.xml");
  const item: BrokerSource = {
    ...source("A", "a"),
    operation_issues: [
      {
        occurrence: { import_id: 41, section: "money", ordinal: 3 },
        description: "Денежная операция",
        account_id: 41,
        date: "2030-01-15",
        signed_amount: "10.00",
        currency: "RUB",
        classification: "unknown",
        reason: "Не удалось однозначно определить тип операции.",
        action: "review",
      },
    ],
  };
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  expect(output.status).toBe("partial");
  expect(api.applyPrepared).not.toHaveBeenCalled();
  expect(output.files[0].operationIssues).toHaveLength(1);
  expect(output.files[0].payouts).toBe("Требует проверки");
});

it("does not treat a clean caller-supplied Preview as account identity evidence", async () => {
  api.mappings.mockResolvedValue([]);
  api.previewMonth.mockImplementation(
    async (_file: File, intent: { account_id: number }) =>
      ({
        reporting_month_id: 12,
        account_id: intent.account_id,
        contract_version: "broker_month_v1",
        confirmation_digest: "new-alias-digest",
        account_bindings: [{ identity: "NEW", hermes_id: 41 }],
        account_aliases: [
          {
            identity: "NEW",
            hermes_id: 41,
            origins: ["filename_account"],
            target_name: "Основной",
            action: "stage_create",
            mapping_id: null,
          },
        ],
        document: { document_sha256: "a" },
        identity: { instruments: [], evidence_gaps: [] },
        conflicts: intent.account_id === 41 ? [] : ["account_mapping_conflict"],
        exceptions: [],
        can_apply: intent.account_id === 41,
        bookkeeping_ready: true,
        cash_control_difference_kopecks: null,
        opening_date: "2030-01-01",
        ending_date: "2030-01-31",
      }) as unknown as BrokerMonthPreview,
  );
  const file = new File(["A"], "first-contract.xml");
  const item = source("NEW", "a");
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  expect(output.status).toBe("partial");
  expect(output.files[0].summary).toContain("точный идентификатор не определяет счёт");
  expect(api.previewMonth).not.toHaveBeenCalled();
  expect(api.applyMonth).not.toHaveBeenCalled();
});

it("uses an exact native external code before accepting a first-seen alias", async () => {
  api.mappings.mockResolvedValue([]);
  api.accounts.mockResolvedValue([
    { id: 41, name: "Основной", account_type: "brokerage", status: "active", external_code: "NEW" },
  ]);
  api.previewMonth.mockResolvedValueOnce({
    reporting_month_id: 12,
    account_id: 41,
    contract_version: "broker_month_v1",
    confirmation_digest: "new-alias-digest",
    account_bindings: [{ identity: "NEW", hermes_id: 41 }],
    account_aliases: [
      {
        identity: "NEW",
        hermes_id: 41,
        origins: ["filename_account"],
        target_name: "Основной",
        action: "stage_create",
        mapping_id: null,
      },
    ],
    document: { document_sha256: "a" },
    identity: { instruments: [], evidence_gaps: [] },
    conflicts: [],
    exceptions: [],
    can_apply: true,
    bookkeeping_ready: true,
    cash_control_difference_kopecks: null,
    opening_date: "2030-01-01",
    ending_date: "2030-01-31",
  } as unknown as BrokerMonthPreview);
  const file = new File(["A"], "first-contract.xml");
  const item = source("NEW", "a");
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  expect(output.status).toBe("success");
  expect(api.previewMonth).toHaveBeenCalledTimes(1);
  expect(api.applyMonth).toHaveBeenCalledTimes(1);
  expect(api.applyMonth.mock.calls[0][1]).toEqual({ reporting_month_id: 12, account_id: 41 });
  expect(api.applyMonth.mock.calls[0][4]).toEqual([{ identity: "NEW", hermes_id: 41 }]);
});

it("reuses a known catalog security while staging only its new provider mapping", async () => {
  api.previewMonth.mockResolvedValueOnce({
    reporting_month_id: 12,
    account_id: 41,
    contract_version: "broker_month_v1",
    confirmation_digest: "new-instrument-alias",
    account_bindings: [],
    account_aliases: [
      {
        identity: "A",
        hermes_id: 41,
        origins: ["filename_account"],
        target_name: "Основной",
        action: "reuse",
        mapping_id: 1,
      },
    ],
    document: { document_sha256: "a" },
    identity: {
      instruments: [
        {
          isin: "RU000A0TEST1",
          hermes_id: 91,
          action: "reuse",
          mapping_action: "stage_create",
          evidence_gaps: [],
        },
      ],
      evidence_gaps: [],
    },
    conflicts: [],
    exceptions: [],
    can_apply: true,
    bookkeeping_ready: true,
    cash_control_difference_kopecks: null,
    opening_date: "2030-01-01",
    ending_date: "2030-01-31",
  } as unknown as BrokerMonthPreview);
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  expect(output.status).toBe("success");
  expect(api.applyMonth).toHaveBeenCalledTimes(1);
});

it("applies and verifies only the unambiguous payout subset in a depositary PDF", async () => {
  api.prepareStatement.mockResolvedValueOnce({
    document_sha256: "income-pdf-sha",
    rows: [
      {
        status: "matched",
        duplicate_class: null,
        candidates: [],
        natural_identity: "safe",
        material_fingerprint: "safe-fp",
        expected_hermes_account_id: 41,
        expected_hermes_instrument_id: 91,
        expected_candidate_ids: [],
        event_date: "2030-01-15",
      },
      {
        status: "ambiguous",
        duplicate_class: null,
        candidates: [],
        natural_identity: null,
        material_fingerprint: null,
        expected_hermes_account_id: null,
        expected_hermes_instrument_id: null,
        expected_candidate_ids: [],
        event_date: "2030-01-16",
      },
    ],
  });
  api.applyStatement.mockResolvedValueOnce({
    success: true,
    selected_count: 1,
    items: [
      {
        natural_identity: "safe",
        material_fingerprint: "safe-fp",
        applied_statement_event_id: 7,
        investment_cash_flow_id: 18,
      },
    ],
  });
  api.readSources.mockResolvedValue({
    items: [
      {
        kind: "income_pdf",
        document_sha256: "pdf-sha",
        state: "needs_decision",
        accepted_count: 1,
        row_count: 2,
      },
    ],
  });
  const xml = new File(["A"], "a.xml");
  const xmlItem = source("A", "a");
  const file = new File(["PDF"], "depository.pdf");
  const pdf = {
    ...source("A", "pdf-sha"),
    kind: "income_pdf" as const,
    row_count: 2,
    source_accounts: ["A"],
  };
  const output = await processBrokerMonthlyFiles(month, [xml, file], { items: [xmlItem, pdf] }, [
    { index: 0, item: xmlItem, error: null },
    { index: 1, item: pdf, error: null },
  ]);
  expect(output.status).toBe("partial");
  expect(api.applyMonth).toHaveBeenCalledTimes(1);
  expect(api.applyStatement).toHaveBeenCalledTimes(1);
  expect(api.verifyStatement).toHaveBeenCalledWith(
    12,
    expect.objectContaining({ submittedCount: 1, selectedCount: 1 }),
  );
  expect(output.files[1].summary).toContain("однозначных выплат");
});

it("automatically imports and independently rereads an exact depositary payout", async () => {
  api.readSources.mockResolvedValue({
    items: [
      {
        kind: "income_pdf",
        document_sha256: "pdf-sha",
        state: "financial_data_accepted",
        accepted_count: 1,
        row_count: 1,
      },
    ],
  });
  const xml = new File(["A"], "a.xml");
  const xmlItem = source("A", "a");
  const file = new File(["PDF"], "depository.pdf");
  const pdf = {
    ...source("A", "pdf-sha"),
    kind: "income_pdf" as const,
    row_count: 1,
    source_accounts: ["A"],
  };
  const output = await processBrokerMonthlyFiles(month, [xml, file], { items: [xmlItem, pdf] }, [
    { index: 0, item: xmlItem, error: null },
    { index: 1, item: pdf, error: null },
  ]);
  expect(output.status).toBe("success");
  expect(api.inspectStatement).toHaveBeenCalledTimes(1);
  expect(api.prepareStatement).toHaveBeenCalledTimes(1);
  expect(api.applyStatement).toHaveBeenCalledTimes(1);
  expect(api.verifyStatement).toHaveBeenCalledTimes(1);
  expect(output.files[1].summary).toContain("выплат проверены повторным чтением");
});

it("keeps a depositary PDF partial and write-free when uploaded alone", async () => {
  const file = new File(["PDF"], "depository.pdf");
  const pdf = {
    ...source("A", "pdf-sha"),
    kind: "income_pdf" as const,
    row_count: 1,
    source_accounts: ["A"],
  };
  const output = await processBrokerMonthlyFiles(month, [file], { items: [pdf] }, [
    { index: 0, item: pdf, error: null },
  ]);
  expect(output.status).toBe("partial");
  expect(output.files[0].summary).toContain("нужен принятый XML");
  expect(api.inspectStatement).not.toHaveBeenCalled();
  expect(api.prepareStatement).not.toHaveBeenCalled();
  expect(api.applyStatement).not.toHaveBeenCalled();
  expect(api.verifyStatement).not.toHaveBeenCalled();
});

it("keeps a PDF write-free when its XML failed or belongs to another account", async () => {
  api.previewMonth.mockResolvedValueOnce({
    reporting_month_id: 12,
    account_id: 41,
    contract_version: "broker_month_v1",
    confirmation_digest: "blocked-account-a",
    account_bindings: [],
    account_aliases: [
      {
        identity: "A",
        hermes_id: 41,
        origins: ["filename_account"],
        target_name: null,
        action: "reuse",
        mapping_id: 1,
      },
    ],
    document: { document_sha256: "a" },
    identity: { instruments: [], evidence_gaps: [] },
    conflicts: ["cash_reconciliation_conflict"],
    exceptions: [],
    can_apply: false,
    bookkeeping_ready: false,
    cash_control_difference_kopecks: null,
    opening_date: "2030-01-01",
    ending_date: "2030-01-31",
  } as unknown as BrokerMonthPreview);
  const xmlA = new File(["A"], "a.xml");
  const xmlB = new File(["B"], "b.xml");
  const pdfFile = new File(["PDF"], "depository.pdf");
  const itemA = source("A", "a");
  const itemB = source("B", "b");
  const pdf = {
    ...source("A", "pdf-sha"),
    kind: "income_pdf" as const,
    row_count: 1,
    source_accounts: ["A"],
  };
  const output = await processBrokerMonthlyFiles(
    month,
    [xmlA, xmlB, pdfFile],
    { items: [itemA, itemB, pdf] },
    [
      { index: 0, item: itemA, error: null },
      { index: 1, item: itemB, error: null },
      { index: 2, item: pdf, error: null },
    ],
  );
  expect(output.status).toBe("partial");
  expect(output.files[0].status).toBe("partial");
  expect(output.files[1].status).toBe("processed");
  expect(output.files[2].status).toBe("partial");
  expect(output.files[2].summary).toContain("нет новых однозначных выплат");
  expect(api.applyMonth).toHaveBeenCalledTimes(1);
  expect(api.applyMonth.mock.calls[0][1].account_id).toBe(42);
  expect(api.applyStatement).not.toHaveBeenCalled();
  expect(api.verifyStatement).not.toHaveBeenCalled();
});

it("marks an unconfirmed depositary Apply separately from the accepted XML", async () => {
  api.applyStatement.mockRejectedValueOnce(new Error("connection reset after PDF Apply"));
  api.readSources.mockRejectedValueOnce(new Error("source readback unavailable"));
  const xml = new File(["A"], "a.xml");
  const xmlItem = source("A", "a");
  const file = new File(["PDF"], "depository.pdf");
  const pdf = {
    ...source("A", "pdf-sha"),
    kind: "income_pdf" as const,
    row_count: 1,
    source_accounts: ["A"],
  };
  const output = await processBrokerMonthlyFiles(month, [xml, file], { items: [xmlItem, pdf] }, [
    { index: 0, item: xmlItem, error: null },
    { index: 1, item: pdf, error: null },
  ]);
  expect(output.status).toBe("unconfirmed");
  expect(output.files[0].status).toBe("processed");
  expect(output.files[0].confirmed).toContain(
    "Позиции, остаток и сделки XML записаны и перечитаны",
  );
  expect(output.files[1].status).toBe("unconfirmed");
  expect(output.files[1].unconfirmed).toBe("депозитарного PDF");
  expect(output.files[1].summary).toContain("результат записи не подтверждён");
  expect(api.applyStatement).toHaveBeenCalledTimes(1);
  expect(api.verifyStatement).not.toHaveBeenCalled();
});

it("links one exact existing payout candidate without asking for a manual decision", async () => {
  api.prepareStatement.mockResolvedValueOnce({
    document_sha256: "income-pdf-sha",
    rows: [
      {
        status: "matched",
        duplicate_class: null,
        candidates: [
          {
            investment_cash_flow_id: 29,
            reporting_month_id: 12,
            account_id: 41,
            instrument_id: 91,
            flow_type: "coupon",
            event_date: "2030-01-15",
            gross_amount_kopecks: 10000,
            tax_amount_kopecks: 1300,
            commission_amount_kopecks: null,
            net_amount_kopecks: 8700,
            currency: "RUB",
            source: "manual",
          },
        ],
        natural_identity: "payout-1",
        material_fingerprint: "payout-fp-1",
        expected_hermes_account_id: 41,
        expected_hermes_instrument_id: 91,
        expected_candidate_ids: [29],
        event_date: "2030-01-15",
        net_amount: "87.00",
        net_currency: "RUB",
        gross_amount: "100.00",
        gross_currency: "RUB",
        tax_available: true,
        tax_amount: "13.00",
      },
    ],
  });
  api.readSources.mockResolvedValue({
    items: [
      {
        kind: "income_pdf",
        document_sha256: "pdf-sha",
        state: "financial_data_accepted",
        accepted_count: 1,
        row_count: 1,
      },
    ],
  });
  const xml = new File(["A"], "a.xml");
  const xmlItem = source("A", "a");
  const file = new File(["PDF"], "depository.pdf");
  const pdf = {
    ...source("A", "pdf-sha"),
    kind: "income_pdf" as const,
    row_count: 1,
    source_accounts: ["A"],
  };
  const output = await processBrokerMonthlyFiles(month, [xml, file], { items: [xmlItem, pdf] }, [
    { index: 0, item: xmlItem, error: null },
    { index: 1, item: pdf, error: null },
  ]);
  expect(output.status).toBe("success");
  expect(api.applyStatement.mock.calls[0][2]).toEqual([
    expect.objectContaining({ action: "link_existing", existing_cash_flow_id: 29 }),
  ]);
  expect(api.verifyStatement).toHaveBeenCalledTimes(1);
});

it("recovers a lost Apply acknowledgement with the exact GET and no second write", async () => {
  const persistedApply = api.applyMonth.getMockImplementation();
  api.applyMonth.mockImplementationOnce(async (...args: Parameters<typeof api.applyMonth>) => {
    await persistedApply?.(...args);
    throw new Error("connection reset after Apply");
  });
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  expect(output.status).toBe("success");
  expect(api.applyMonth).toHaveBeenCalledTimes(1);
  expect(api.readMonth).toHaveBeenCalledTimes(1);
});

it("recovers a lost Money Apply acknowledgement by the exact request id", async () => {
  const persistedApply = api.applyMoney.getMockImplementation();
  api.applyMoney.mockImplementationOnce(async (...args: Parameters<typeof api.applyMoney>) => {
    await persistedApply?.(...args);
    throw new Error("connection reset after Money Apply");
  });
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  expect(output.status).toBe("success");
  expect(api.applyMoney).toHaveBeenCalledTimes(1);
  expect(api.readMoney).toHaveBeenCalledTimes(1);
});

it("marks unknown Money outcome separately and reconciles it after reselect without another write", async () => {
  const apply = api.applyMoney.getMockImplementation();
  api.applyMoney.mockImplementationOnce(async (...args: Parameters<typeof api.applyMoney>) => {
    await apply?.(...args);
    throw new Error("connection reset after Money Apply");
  });
  api.readMoney.mockRejectedValueOnce(new Error("Money exact GET unavailable"));
  api.batches
    .mockResolvedValueOnce([])
    .mockImplementation(
      async () =>
        [[...readbacks.values()][0]] as unknown as Awaited<ReturnType<typeof api.batches>>,
    );
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");
  const upload = [{ index: 0, item, error: null }];

  const first = await processBrokerMonthlyFiles(month, [file], { items: [item] }, upload);
  expect(first.status).toBe("unconfirmed");
  expect(first.files[0].confirmed).toContain("Позиции, остаток и сделки XML записаны и перечитаны");
  expect(first.files[0].unconfirmed).toBe("Денежные операции");
  expect(first.files[0].summary).toContain("XML записаны и перечитаны");
  expect(first.files[0].summary).toContain("результат записи не подтверждён");
  const acceptedMoneyRequest = api.applyMoney.mock.calls[0][3];

  api.previewMoney.mockResolvedValueOnce({
    confirmation_digest: "b".repeat(64),
    existing_request_id: acceptedMoneyRequest,
    can_apply: true,
    blockers: [],
    intent: {
      base_request_id: [...readbacks.keys()][0],
      reporting_month_id: 12,
      account_id: 41,
    },
  });
  const recovered = await processBrokerMonthlyFiles(month, [file], { items: [item] }, upload);
  expect(recovered.status).toBe("success");
  expect(api.applyMonth).toHaveBeenCalledTimes(1);
  expect(api.applyMoney).toHaveBeenCalledTimes(1);
  expect(api.readMoney).toHaveBeenCalledTimes(2);
});

it("recovers a lost investment PDF confirmation by reading its exact request", async () => {
  const persistedConfirm = api.confirmProof.getMockImplementation();
  api.confirmProof.mockImplementationOnce(async (...args: Parameters<typeof api.confirmProof>) => {
    await persistedConfirm?.(...args);
    throw new Error("connection reset after PDF confirmation");
  });
  const xml = new File(["A"], "a.xml");
  const pdf = new File(["PDF"], "investment.pdf");
  const item = source("A", "a");
  const output = await processBrokerMonthlyFiles(month, [xml, pdf], { items: [item] }, [
    { index: 0, item, error: null },
    { index: 1, item: null, error: { code: "broker_source_investment_pdf", message: "PDF" } },
  ]);
  expect(output.status).toBe("success");
  expect(api.confirmProof).toHaveBeenCalledTimes(1);
  expect(api.readProof).toHaveBeenCalledTimes(2);
});

it("reuses the exact current investment proof after Reload without another confirmation", async () => {
  api.previewProof.mockResolvedValueOnce({
    contract: "xml-pdf-source-return-preview-v1",
    financial_apply_available: false,
    close_available: false,
    pdf_period: { covered_from: "2030-01-01", covered_to: "2030-01-31" },
    pdf_payout_rows: 2,
    source_accounts: ["A"],
    intervals: [
      {
        source_account: "A",
        closing_date: "2030-01-31",
        reconciliation: { xml_payout_occurrences: 1, linked_payout_occurrences: 1 },
        unresolved_movements: [],
        unallocated_payouts: [],
      },
    ],
    persistence: {
      available: false,
      reason_codes: ["investment_proof_already_saved"],
      proof_ids: [8],
      replacements: [],
    },
  });
  api.reports.mockResolvedValueOnce({
    reports: [
      {
        proof_id: 8,
        pdf_sha256: "PDF-SHA",
        status: "current",
        financial_authority: "none",
        covered_to: "2030-01-31",
        interval: { closing_date: "2030-01-31" },
      },
    ],
  });
  api.reports.mockResolvedValueOnce({
    reports: [
      {
        proof_id: 9,
        pdf_sha256: "PDF-SHA",
        filename: "investment.pdf",
        status: "current",
        financial_authority: "none",
        covered_to: "2030-01-31",
        interval: { closing_date: "2030-01-31" },
      },
    ],
  });
  const xml = new File(["A"], "a.xml");
  const pdf = new File(["PDF"], "investment.pdf");
  const item = source("A", "a");
  const output = await processBrokerMonthlyFiles(month, [xml, pdf], { items: [item] }, [
    { index: 0, item, error: null },
    { index: 1, item: null, error: { code: "broker_source_investment_pdf", message: "PDF" } },
  ]);
  expect(output.status).toBe("success");
  expect(api.confirmProof).not.toHaveBeenCalled();
  expect(api.saveProofName).toHaveBeenCalledWith(12, "PDF-SHA", "investment.pdf");
  expect(api.reports).toHaveBeenCalledTimes(2);
});

it("reconciles the backend-selected current Money receipt despite a regenerated no-op digest", async () => {
  api.batches.mockImplementationOnce(async () => {
    const id = "exact-money-request";
    const baseId = "accepted-month-request";
    const accepted = {
      contract_version: "broker_month_v1",
      reporting_month_id: 12,
      account_id: 41,
      request_id: baseId,
      confirmation_digest: "month-digest",
      import_id: 41,
      status: "draft",
      exceptions: [],
      bookkeeping_ready: true,
      accepted: {
        document: { document_sha256: "a", money: sourceMoney, trades: [] },
        position_ids: [41],
        cash_id: 41,
        trade_ids: [],
        source_digest: "source-41",
        projection_digest: "projection-41",
      },
    } as unknown as BrokerMonthReadback;
    readbacks.set(baseId, accepted);
    accountByRequest.set(baseId, 41);
    moneyByRequest.set(id, {
      request_id: id,
      base_request_id: baseId,
      confirmation_digest: "c".repeat(64),
      account_id: 41,
      reporting_month_id: 12,
    });
    return [accepted];
  });
  api.previewMoney.mockResolvedValueOnce({
    confirmation_digest: "d".repeat(64),
    existing_request_id: "exact-money-request",
    can_apply: true,
    blockers: [],
    intent: {
      base_request_id: "accepted-month-request",
      reporting_month_id: 12,
      account_id: 41,
    },
  });
  api.readMoney.mockResolvedValueOnce({
    request_id: "exact-money-request",
    base_request_id: "accepted-month-request",
    confirmation_digest: "c".repeat(64),
    account_id: 41,
    reporting_month_id: 12,
    bookkeeping_ready: false,
    // Account-wide Close advisories do not invalidate this exact current
    // receipt. The canonical target readbacks below remain authoritative.
    exceptions: ["pending_not_cash", "commission_basis_unresolved", "unparsed_source_rows"],
    targets: [{ effective: true, exceptions: [] }],
    current_targets: [{ effective: true, exceptions: [] }],
  } as Awaited<ReturnType<typeof api.readMoney>>);
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  // Account-wide statement evidence is independent of this XML's payout facts.
  expect(output.status).toBe("success");
  expect(output.files[0].status).toBe("processed");
  expect(output.files[0].unconfirmed).toBeUndefined();
  expect(api.applyMoney).not.toHaveBeenCalled();
  expect(api.readMoney).toHaveBeenCalledWith("exact-money-request");
});

it("continues Money preparation when current readback includes independent targets", async () => {
  const baseId = "accepted-source-request";
  const base = {
    contract_version: "broker_month_v1",
    reporting_month_id: 12,
    account_id: 41,
    request_id: baseId,
    confirmation_digest: "a".repeat(64),
    import_id: 41,
    status: "draft",
    exceptions: [],
    bookkeeping_ready: true,
    accepted: {
      document: { document_sha256: "a", money: sourceMoney, trades: [] },
      position_ids: [],
      cash_id: 41,
      trade_ids: [],
      source_digest: "source-digest",
      projection_digest: "projection-digest",
    },
  } as unknown as BrokerMonthReadback;
  api.batches.mockResolvedValueOnce([base]);
  readbacks.set(baseId, base);
  accountByRequest.set(baseId, 41);
  api.previewMoney.mockResolvedValueOnce({
    confirmation_digest: "b".repeat(64),
    existing_request_id: "exact-statement-receipt",
    can_apply: true,
    blockers: [],
    intent: { base_request_id: baseId, reporting_month_id: 12, account_id: 41 },
  });
  const acceptedTradeTarget = { role: "trade", target_id: 7, effective: true, exceptions: [] };
  api.readMoney.mockResolvedValueOnce({
    request_id: "exact-statement-receipt",
    base_request_id: baseId,
    confirmation_digest: "c".repeat(64),
    account_id: 41,
    reporting_month_id: 12,
    bookkeeping_ready: true,
    accepted: {},
    targets: [acceptedTradeTarget],
    current_targets: [
      acceptedTradeTarget,
      { role: "coupon", target_id: 8, effective: true, exceptions: [] },
    ],
  } as unknown as Awaited<ReturnType<typeof api.readMoney>>);

  const file = new File(["A"], "a.xml");
  const item = source("A", "a");
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(api.prepareMoney).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared).not.toHaveBeenCalled();
  expect(output.status).toBe("success");
});

it("does not send a trade settlement through Money a second time", async () => {
  sourceMoney = [{ kind: "settlement", trade_identity: "trade-1" }];
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  expect(output.status).toBe("success");
  expect(api.prepareMoney).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared).not.toHaveBeenCalled();
  expect(output.files[0].summary).toContain("расчёты сделок включены в подтверждённые сделки");
});

it("does not guess when one XML contract has no exact account binding", async () => {
  const file = new File(["A"], "unknown.xml");
  const item = source("unknown", "unknown");
  api.mappings.mockResolvedValue([]);
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  expect(output.status).toBe("partial");
  expect(output.files[0].summary).toContain("точный идентификатор не определяет счёт");
  expect(api.previewMonth).not.toHaveBeenCalled();
  expect(api.applyMonth).not.toHaveBeenCalled();
});

it("treats 422 statement_trade_or_ignored_money_required as a clean skip without partial error", async () => {
  api.previewMoney.mockRejectedValueOnce(
    new ApiClientError(422, {
      code: "validation_error",
      message: "statement_trade_or_ignored_money_required",
      details: [],
    }),
  );
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  expect(output.status).toBe("success");
  expect(api.prepareMoney).toHaveBeenCalledTimes(1);
  expect(output.summary).not.toMatch(/BrokerMonth|Money Preview|basename|\bApply\b|\bGET\b/);
  expect(output.files[0].summary).not.toMatch(
    /BrokerMonth|Money Preview|basename|\bApply\b|\bGET\b/,
  );
});

it("keeps partial status when statement evidence needs review (422)", async () => {
  api.previewMoney.mockRejectedValueOnce(
    new ApiClientError(422, {
      code: "validation_error",
      message: "statement_trade_evidence_review_required",
      details: [],
    }),
  );
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");
  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  expect(output.status).toBe("partial");
  expect(api.prepareMoney).toHaveBeenCalledTimes(1);
});
