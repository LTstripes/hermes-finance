import { webcrypto } from "node:crypto";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  acceptBrokerSourceFunding,
  acceptBrokerSourceOperation,
  confirmBrokerSourceFunding,
  payoutCountLabel,
  processBrokerMonthlyFiles,
  splitBrokerOperationIssues,
} from "./brokerMonthlyWorkflow";
import type { BrokerMonthPreview, BrokerMonthReadback } from "./brokerMonths";
import type { BrokerSource } from "./brokerSources";
import type { BrokerSourceOperation } from "./brokerSources";
import { ApiClientError } from "./client";
import { mergeBrokerWorkflowFiles, projectBrokerXmlSourceRow } from "./brokerWorkflowProjection";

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
  autoProcess: vi.fn(),
  saveProofName: vi.fn(),
  instruments: vi.fn(),
  inspectStatement: vi.fn(),
  prepareStatement: vi.fn(),
  applyStatement: vi.fn(),
  verifyStatement: vi.fn(),
  flows: vi.fn(),
  cash: vi.fn(),
}));
const readbacks = new Map<string, BrokerMonthReadback>();
const accountByRequest = new Map<string, number>();
const moneyByRequest = new Map<string, Record<string, unknown>>();
let sourceMoney: { kind: string; trade_identity?: string | null; ordinal?: number }[] = [];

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
  ownerCashClaimsFor: (
    plan: { source_set_fingerprint: string; review_context_digest: string },
    reference?: string,
  ) => ({
    provenance_kind: "owner_attested_source_row",
    reference: reference ?? "desktop-account-boundary-review",
    direction: "contribution",
    source_set_fingerprint: plan.source_set_fingerprint,
    review_context_digest: plan.review_context_digest,
    ...Object.fromEntries(
      [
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
      ].map((name) => [name, true]),
    ),
  }),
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
  autoProcessBrokerXmlSource: api.autoProcess,
  readBrokerSources: api.readSources,
  brokerFileIdentity: async () => ({
    document_sha256: "PDF-SHA",
    filename_digest: "FILE-NAME-SHA",
  }),
  saveInvestmentProofDisplayName: api.saveProofName,
}));
vi.mock("./instruments", () => ({ listInstruments: api.instruments }));
vi.mock("./investmentFlows", () => ({ listInvestmentFlows: api.flows }));
vi.mock("./cash", () => ({ listCashBalances: api.cash }));
vi.mock("./statementImport", () => ({
  inspectStatement: api.inspectStatement,
  prepareStatement: api.prepareStatement,
  applyStatement: api.applyStatement,
}));
vi.mock("./statementImportVerification", () => ({
  confirmStatementApply: api.verifyStatement,
}));

const month = { id: 12, year: 2030, month: 1, status: "draft" as const };

it("keeps coupon and dividend issues in payouts and routes other cash issues to funding and transfers", () => {
  const operations = [
    "coupon",
    "dividend",
    "external_deposit",
    "internal_transfer",
    "external_withdrawal",
    "unknown",
  ].map(
    (classification, ordinal): BrokerSourceOperation => ({
      occurrence: { import_id: 1, section: "money", ordinal },
      description: "synthetic operation",
      account_id: null,
      date: null,
      signed_amount: null,
      currency: "RUB",
      classification,
      reason: "synthetic test row",
      action: "review",
    }),
  );

  const split = splitBrokerOperationIssues(operations);

  expect(split.payoutIssues.map((operation) => operation.classification)).toEqual([
    "coupon",
    "dividend",
  ]);
  expect(split.fundingTransferIssues.map((operation) => operation.classification)).toEqual([
    "external_deposit",
    "internal_transfer",
    "external_withdrawal",
    "unknown",
  ]);
});

it("tracks same-filename uploads with different bytes by upload index and digest", async () => {
  const files = [new File(["first bytes"], "same.xml"), new File(["second bytes"], "same.xml")];
  const output = await processBrokerMonthlyFiles(
    month,
    files,
    { items: [] },
    [
      { index: 0, item: null, error: { code: "invalid_file", message: "bad first" } },
      { index: 1, item: null, error: { code: "invalid_file", message: "bad second" } },
    ],
    [
      { index: 0, documentSha256: "bytes-a", filenameDigest: "same-name" },
      { index: 1, documentSha256: "bytes-b", filenameDigest: "same-name" },
    ],
  );

  expect(output.files).toHaveLength(2);
  expect(output.files.map((row) => row.name)).toEqual(["same.xml", "same.xml"]);
  expect(output.files.map((row) => row.uploadIndex)).toEqual([0, 1]);
  expect(output.files.map((row) => row.documentSha256)).toEqual(["bytes-a", "bytes-b"]);
  expect(new Set(output.files.map((row) => row.identityKey)).size).toBe(2);
});

it("keeps same-byte files with different names as separate upload identities", async () => {
  const files = [new File(["same bytes"], "first.xml"), new File(["same bytes"], "renamed.xml")];
  const output = await processBrokerMonthlyFiles(
    month,
    files,
    { items: [] },
    [
      { index: 0, item: null, error: { code: "invalid_file", message: "bad first" } },
      { index: 1, item: null, error: { code: "invalid_file", message: "bad second" } },
    ],
    [
      { index: 0, documentSha256: "same-bytes", filenameDigest: "first-name" },
      { index: 1, documentSha256: "same-bytes", filenameDigest: "second-name" },
    ],
  );

  expect(output.files).toHaveLength(2);
  expect(output.files.map((row) => row.documentSha256)).toEqual(["same-bytes", "same-bytes"]);
  expect(output.files.map((row) => row.filenameDigest)).toEqual(["first-name", "second-name"]);
  expect(new Set(output.files.map((row) => row.identityKey)).size).toBe(2);
});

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

function monthPreview(overrides: Partial<BrokerMonthPreview> = {}): BrokerMonthPreview {
  return {
    reporting_month_id: month.id,
    account_id: 41,
    contract_version: "broker_month_v1",
    confirmation_digest: "synthetic-preview",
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
    conflicts: [],
    exceptions: [],
    can_apply: true,
    bookkeeping_ready: true,
    cash_control_difference_kopecks: null,
    opening_date: "2030-01-01",
    ending_date: "2030-01-31",
    ...overrides,
  } as BrokerMonthPreview;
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
  api.autoProcess.mockImplementation(async (monthId: number, intakeId: number, file: File) => {
    const isDeclinedOao = (await file.text()).includes("OAO");
    const inferredIdentity = file.name.toLowerCase().startsWith("b")
      ? "B"
      : file.name.startsWith("unknown")
        ? "unknown"
        : file.name.startsWith("first-contract")
          ? "NEW"
          : "A";
    const [mappings, accounts] = await Promise.all([api.mappings(), api.accounts()]);
    const mapping = mappings.find(
      (row: { provider_identity: string; status: string; hermes_target_id: number }) =>
        row.provider_identity === inferredIdentity && row.status === "effective",
    );
    const account =
      accounts.find(
        (row: { external_code?: string; id: number }) =>
          row.external_code?.trim() === inferredIdentity,
      ) ?? accounts.find((row: { id: number }) => row.id === mapping?.hermes_target_id);
    if (!account)
      return {
        source: undefined,
        base: null,
        status: "partial",
        reason_code: "broker_xml_auto_account_unresolved",
        summary: "Оригинал сохранён; точный идентификатор не определяет счёт однозначно.",
        details: ["account_unresolved"],
        statement_needs_review: false,
        unconfirmed_phase: null,
      };

    const intent = { reporting_month_id: monthId, account_id: account.id };
    const preview = await api.previewMonth(file, intent);
    const exceptions = preview.exceptions ?? [];
    const onlyUnsupportedMoney =
      exceptions.length > 0 &&
      exceptions.every((code: string) => code === "money_semantics_unsupported");
    const aliases = preview.account_aliases ?? [];
    const aliasesMatch =
      aliases.length > 0 &&
      aliases.every(
        (row: { identity: string; hermes_id: number; action: string; mapping_id: number | null }) =>
          row.hermes_id === account.id &&
          ((row.action === "stage_create" && row.mapping_id === null) ||
            mappings.some(
              (candidate: {
                mapping_id: number;
                provider_identity: string;
                hermes_target_id: number;
                status: string;
              }) =>
                candidate.mapping_id === row.mapping_id &&
                candidate.provider_identity === row.identity &&
                candidate.hermes_target_id === account.id &&
                candidate.status === "effective",
            )),
      );
    const instrumentsResolved = (preview.identity?.instruments ?? []).every(
      (row: { hermes_id: number | null; evidence_gaps: string[]; action: string }) =>
        row.hermes_id !== null && row.evidence_gaps.length === 0 && row.action === "reuse",
    );
    if (
      !preview.can_apply ||
      !(preview.bookkeeping_ready || onlyUnsupportedMoney) ||
      preview.conflicts.length ||
      preview.cash_reconciliation ||
      exceptions.some((code: string) => code !== "money_semantics_unsupported") ||
      !aliasesMatch ||
      !instrumentsResolved
    )
      return {
        source: undefined,
        base: null,
        status: "partial",
        reason_code: "broker_xml_auto_ineligible",
        summary: "Оригинал сохранён; счёт или бумаги требуют проверки.",
        details: [
          ...preview.conflicts,
          ...exceptions,
          ...(preview.identity?.evidence_gaps ?? []).map((gap: { code: string }) => gap.code),
        ],
        statement_needs_review: false,
        unconfirmed_phase: null,
      };

    const requestId = `auto-${intakeId}-${account.id}`;
    const existingBase = [...readbacks.values()].find(
      (row) =>
        row.account_id === account.id &&
        row.accepted.document?.document_sha256 === preview.document.document_sha256,
    );
    let base: BrokerMonthReadback;
    if (existingBase) base = await api.readMonth(existingBase.request_id);
    else {
      try {
        await api.applyMonth(
          file,
          intent,
          preview.confirmation_digest,
          requestId,
          preview.account_bindings,
        );
      } catch {
        // The composite route resolves an ambiguous commit by exact receipt read.
      }
      base = await api.readMonth(requestId);
    }
    let statementNeedsReview = false;
    let unconfirmedPhase: string | null = null;
    let statementRequestId: string | null = null;
    try {
      const statement = await api.previewMoney(file, base.request_id);
      if (!statement.can_apply) statementNeedsReview = true;
      else if (statement.existing_request_id) {
        statementRequestId = statement.existing_request_id;
        await api.readMoney(statementRequestId);
      } else {
        statementRequestId = `statement-${base.request_id}`;
        try {
          await api.applyMoney(
            file,
            base.request_id,
            statement.confirmation_digest,
            statementRequestId,
          );
        } catch {
          // Resolve an ambiguous statement receipt without a second write.
        }
        await api.readMoney(statementRequestId);
      }
    } catch (error) {
      const marker = error instanceof ApiClientError ? `${error.code}:${error.message}` : "";
      if (marker.includes("statement_trade_evidence_review_required")) statementNeedsReview = true;
      else if (!marker.includes("statement_trade_or_ignored_money_required"))
        unconfirmedPhase = "Денежные операции";
    }
    const preparation = await api.prepareMoney(file, {
      contract_version: "broker_money_v2",
      base_request_id: base.request_id,
      reporting_month_id: monthId,
      account_id: account.id,
      money_decisions: [],
    });
    let moneyRequestId: string | null = null;
    let acceptedOrdinals: number[] = [];
    if (preparation.intent.money_decisions.length && preparation.preview.can_apply) {
      moneyRequestId = `money-${base.request_id}`;
      let existing = null;
      try {
        existing = await api.readMoney(moneyRequestId);
      } catch (error) {
        if (
          error instanceof ApiClientError &&
          error.status === 404 &&
          error.code === "broker_month_not_found"
        ) {
          existing = null;
        } else {
          unconfirmedPhase = "Денежные операции";
        }
      }
      if (!existing && !unconfirmedPhase) {
        try {
          await api.applyPrepared(
            [file],
            preparation.intent,
            preparation.preview.confirmation_digest,
            moneyRequestId,
          );
        } catch {
          // Resolve an ambiguous Money receipt with its exact GET.
        }
        try {
          existing = await api.readMoney(moneyRequestId);
        } catch {
          unconfirmedPhase = "Денежные операции";
        }
      }
      acceptedOrdinals = (existing?.accepted?.occurrences ?? []).map(
        (row: { ordinal: number }) => row.ordinal,
      );
    }
    let flows = [];
    try {
      flows = await api.flows(monthId, account.id);
    } catch {
      unconfirmedPhase = "выплат";
    }
    const acceptedAliases = aliases.map((row: { identity: string }) => ({
      identity: row.identity,
      account_id: account.id,
    }));
    return {
      source: undefined,
      base,
      status: unconfirmedPhase
        ? "unconfirmed"
        : isDeclinedOao ||
            statementNeedsReview ||
            preparation.rows.some((row: { status: string }) => row.status === "needs_confirmation")
          ? "partial"
          : "processed",
      reason_code: isDeclinedOao
        ? "source_declined_occurrences"
        : statementNeedsReview
          ? "statement_trade_evidence_review_required"
          : null,
      summary: `Счёт «${account.name}»: позиции: ${base.accepted.position_ids.length}; остаток: 1\u00a0686,39\u00a0₽; сделки: ${base.accepted.trade_ids.length}; выплаты: ${flows.length}.${sourceMoney.some((row) => row.kind === "settlement") ? " расчёты сделок включены в подтверждённые сделки." : ""}${isDeclinedOao ? " Сохранённый отказ по денежной операции оставлен без применения." : ""}`,
      details: [
        ...(statementNeedsReview ? ["statement_trade_evidence_review_required"] : []),
        ...(isDeclinedOao ? ["source_declined_occurrences"] : []),
      ],
      statement_needs_review: statementNeedsReview,
      unconfirmed_phase: unconfirmedPhase,
      account_id: account.id,
      account_name: account.name,
      positions_count: base.accepted.position_ids.length,
      trades_count: base.accepted.trade_ids.length,
      ending_cash: "1686.39",
      payout_count: flows.filter((row: { flow_type: string }) =>
        ["coupon", "dividend"].includes(row.flow_type),
      ).length,
      accepted_aliases: acceptedAliases,
      accepted_money_ordinals: acceptedOrdinals,
      receipts: {
        base_request_id: base.request_id,
        statement_request_id: statementRequestId,
        money_request_id: moneyRequestId,
      },
    };
  });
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
    pdf_linked_payout_rows: 2,
    source_accounts: ["A", "B"],
    intervals: [
      {
        source_account: "A",
        closing_date: "2030-01-31",
        reconciliation: {
          xml_payout_occurrences: 1,
          linked_payout_occurrences: 1,
        },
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
  api.cash.mockResolvedValue([]);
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

function v2Receipt(
  base: BrokerMonthReadback,
  occurrences: unknown[],
  targets = [{ role: "coupon", target_id: 1, effective: true, exceptions: [] }],
  currentTargets = targets,
) {
  return {
    contract_version: "broker_money_v2",
    request_id: "money-receipt",
    base_request_id: base.request_id,
    reporting_month_id: month.id,
    account_id: base.account_id,
    confirmation_digest: "a".repeat(64),
    accepted: { occurrences },
    targets,
    current_targets: currentTargets,
    exceptions: [],
    bookkeeping_ready: true,
  } as unknown as NonNullable<BrokerMonthReadback["money_acceptance"]>;
}

async function autoStatementRequestId(baseRequestId: string, item: BrokerSource) {
  const material = JSON.stringify([
    "broker-xml-auto-statement",
    baseRequestId,
    item.document_sha256,
    item.filename_digest,
  ]);
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(material));
  return [...new Uint8Array(bytes)].map((value) => value.toString(16).padStart(2, "0")).join("");
}

function v3Receipt(
  base: BrokerMonthReadback,
  requestId: string,
  typedEvidence: Record<string, unknown>,
  occurrences: { import_id: number; section: string; ordinal: number }[] = [],
  targets: {
    role: string;
    target_id: number | string;
    effective: boolean;
    exceptions: string[];
  }[] = [],
  currentTargets = targets,
) {
  return {
    contract_version: "broker_money_v3",
    request_id: requestId,
    base_request_id: base.request_id,
    reporting_month_id: month.id,
    account_id: base.account_id,
    confirmation_digest: "b".repeat(64),
    accepted: {
      occurrences,
      statement_evidence: { typed_evidence: { issues: [], ...typedEvidence } },
    },
    targets,
    current_targets: currentTargets,
    exceptions: [],
    bookkeeping_ready: true,
  } as unknown as NonNullable<BrokerMonthReadback["money_acceptance"]>;
}

async function recoverLostAckWithMoneyReceipt(
  sourceItem: BrokerSource,
  receipt: (base: BrokerMonthReadback) => NonNullable<BrokerMonthReadback["money_acceptance"]>,
) {
  sourceMoney = [{ kind: "unsupported", trade_identity: null, ordinal: 9 }];
  const file = new File(["A"], "a.xml");
  const item = { ...sourceItem, account_id: sourceItem.account_id ?? 41 };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-strict-money-lost-ack",
      [],
    );
    base.money_acceptance = receipt(base);
    api.readSources.mockResolvedValueOnce({ items: [item] });
    api.batches.mockResolvedValueOnce([base]);
    throw new TypeError("response body read aborted");
  });
  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  return result.files[0];
}

async function recoverLostAckWithV3Evidence(
  sourceItem: BrokerSource,
  evidence: Record<string, unknown>,
) {
  sourceMoney = [{ kind: "unsupported", trade_identity: null, ordinal: 9 }];
  const file = new File(["A"], "a.xml");
  const item = { ...sourceItem, account_id: sourceItem.account_id ?? 41 };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-v3-money-lost-ack",
      [],
    );
    const requestId = await autoStatementRequestId(base.request_id, item);
    const receipt = v3Receipt(base, requestId, evidence);
    readbacks.set(requestId, receipt as unknown as BrokerMonthReadback);
    api.readSources.mockResolvedValueOnce({ items: [item] });
    api.batches.mockResolvedValueOnce([base]);
    throw new TypeError("response body read aborted");
  });
  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);
  return result.files[0];
}

it("processes two mapped XML accounts and an investment PDF after one batch upload", async () => {
  const xmlA = new File(["A"], "a.xml");
  const xmlB = new File(["B"], "b.xml");
  const pdf = new File(["PDF"], "investment.pdf");
  const a = source("A", "a");
  const b = source("B", "b");
  const input = [xmlA, xmlB, pdf];
  api.cash.mockResolvedValue([
    {
      id: 41,
      reporting_month_id: month.id,
      amount: { amount: "1686.39", currency: "RUB" },
    },
  ]);
  const output = await processBrokerMonthlyFiles(month, input, { items: [a, b] }, [
    { index: 0, item: a, error: null },
    { index: 1, item: b, error: null },
    { index: 2, item: null, error: { code: "broker_source_investment_pdf", message: "PDF" } },
  ]);
  expect(output.status).toBe("success");
  expect(output.summary).toContain("3/3");
  expect(output.files.slice(0, 2).map((file) => file.sourceKind)).toEqual([
    "mybroker_xml",
    "mybroker_xml",
  ]);
  expect(output.files.filter((file) => file.accountId != null).map((file) => file.payouts)).toEqual(
    ["0", "0"],
  );
  expect(output.files.find((file) => file.accountId === 41)?.summary).toContain(
    "1\u00a0686,39\u00a0₽",
  );
  expect(api.autoProcess).toHaveBeenCalledTimes(2);
  expect(api.autoProcess.mock.calls.map((call) => call[2].name)).toEqual(["a.xml", "b.xml"]);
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

it("does not resend composite XML processing after a lost acknowledgement", async () => {
  const file = new File(["A"], "a.xml");
  const item = { ...source("A", "a"), account_id: 41 };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-lost-ack",
      [],
    );
    api.readSources.mockResolvedValue({ items: [item] });
    api.batches.mockResolvedValue([base]);
    throw new ApiClientError(500, {
      code: "internal_error",
      message: "synthetic lost acknowledgement",
      details: [],
    });
  });

  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(api.autoProcess).toHaveBeenCalledTimes(1);
  expect(api.applyMonth).toHaveBeenCalledTimes(1);
  expect(api.applyMoney).not.toHaveBeenCalled();
  expect(result.status).toBe("unconfirmed");
  expect(result.files[0].status).toBe("unconfirmed");
  expect(result.files[0].confirmed).toContain(
    "Базовая финансовая запись XML подтверждена независимым чтением",
  );
  expect(api.readMonth).toHaveBeenCalledWith("auto-lost-ack");
});

it("recovers a lost acknowledgement from the exact base when no standalone phase applies", async () => {
  sourceMoney = [{ kind: "settlement", trade_identity: "trade-1" }];
  const file = new File(["A"], "a.xml");
  const item = { ...source("A", "a"), account_id: 41 };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-base-only-lost-ack",
      [],
    );
    api.readSources.mockResolvedValue({ items: [item] });
    api.batches.mockResolvedValue([base]);
    throw new ApiClientError(500, {
      code: "internal_error",
      message: "synthetic lost acknowledgement",
      details: [],
    });
  });

  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(api.autoProcess).toHaveBeenCalledTimes(1);
  expect(api.readMonth).toHaveBeenCalledWith("auto-base-only-lost-ack");
  expect(result.files[0].status).toBe("processed");
  expect(result.files[0].financialReadbackVerified).toBe(true);
  expect(result.files[0].unconfirmed).toBeUndefined();
  expect(projectBrokerXmlSourceRow(result.files[0], item).status).toBe("processed");
});

it("does not verify a Money occurrence with a mismatched import id after lost acknowledgement", async () => {
  sourceMoney = [{ kind: "coupon", trade_identity: null, ordinal: 9 }];
  const file = new File(["A"], "a.xml");
  const item = { ...source("A", "a"), account_id: 41 };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-wrong-import-lost-ack",
      [],
    );
    base.money_acceptance = {
      contract_version: "broker_money_v2",
      request_id: "money-receipt",
      base_request_id: base.request_id,
      reporting_month_id: month.id,
      account_id: 41,
      confirmation_digest: "a".repeat(64),
      targets: [{ role: "coupon", target_id: 1, effective: true, exceptions: [] }],
      current_targets: [{ role: "coupon", target_id: 1, effective: true, exceptions: [] }],
      accepted: { occurrences: [{ import_id: 99, section: "money", ordinal: 9 }] },
      exceptions: [],
      bookkeeping_ready: true,
    } as unknown as BrokerMonthReadback["money_acceptance"];
    api.readSources.mockResolvedValue({ items: [item] });
    api.batches.mockResolvedValue([base]);
    throw new TypeError("response body read aborted");
  });

  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(api.autoProcess).toHaveBeenCalledTimes(1);
  expect(api.readSources).toHaveBeenCalledTimes(1);
  expect(api.batches).toHaveBeenCalledTimes(1);
  expect(api.readMonth).toHaveBeenCalledWith("auto-wrong-import-lost-ack");
  expect(result.files[0].status).toBe("unconfirmed");
  expect(result.files[0].financialReadbackVerified).toBe(false);
});

it("rejects settlement-only lost-ACK recovery when the base has projection drift", async () => {
  sourceMoney = [{ kind: "settlement", trade_identity: "trade-1", ordinal: 1 }];
  const file = new File(["A"], "a.xml");
  const item = { ...source("A", "a"), account_id: 41 };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-projection-drift-lost-ack",
      [],
    );
    base.exceptions = ["source_projection_changed"];
    base.bookkeeping_ready = false;
    api.readSources.mockResolvedValue({ items: [item] });
    api.batches.mockResolvedValue([base]);
    throw new TypeError("response body read aborted");
  });

  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(api.autoProcess).toHaveBeenCalledTimes(1);
  expect(api.readSources).toHaveBeenCalledTimes(1);
  expect(api.batches).toHaveBeenCalledTimes(1);
  expect(result.files[0].status).toBe("unconfirmed");
  expect(result.files[0].financialReadbackVerified).toBe(false);
});

it("uses the recovered XML account and aliases for same-batch income PDF resolution", async () => {
  sourceMoney = [{ kind: "settlement", trade_identity: "trade-1", ordinal: 1 }];
  const file = new File(["A"], "a.xml");
  const item = {
    ...source("A", "a"),
    account_id: 41,
    source_accounts: ["ROW-UNMAPPED"],
  };
  const pdf = {
    ...source("A", "pdf-sha"),
    kind: "income_pdf" as const,
    row_count: 1,
    accepted_count: 1,
    state: "financial_data_accepted" as const,
    source_accounts: ["ROW-UNMAPPED"],
  };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-pdf-dependency-lost-ack",
      [],
    );
    api.readSources.mockResolvedValue({ items: [item, pdf] });
    api.batches.mockResolvedValue([base]);
    throw new TypeError("response body read aborted");
  });
  api.inspectStatement.mockResolvedValue({
    status: "applicable",
    rows: [{ status: "matched", provider_account_ref: "ROW-UNMAPPED", isin: "RU000A0TEST1" }],
  });

  const output = await processBrokerMonthlyFiles(
    month,
    [file, new File(["PDF"], "income.pdf")],
    { items: [item, pdf] },
    [
      { index: 0, item, error: null },
      { index: 1, item: pdf, error: null },
    ],
  );

  expect(api.autoProcess).toHaveBeenCalledTimes(1);
  expect(api.readSources).toHaveBeenCalledTimes(2);
  expect(api.inspectStatement).toHaveBeenCalledTimes(1);
  expect(api.applyStatement).not.toHaveBeenCalled();
  expect(output.files[0].financialReadbackVerified).toBe(true);
  expect(output.files[1].status).toBe("processed");
});

it("does not use a drifted XML base for a same-batch depositary PDF after lost acknowledgement", async () => {
  sourceMoney = [{ kind: "settlement", trade_identity: "trade-1", ordinal: 1 }];
  const file = new File(["A"], "a.xml");
  const item = { ...source("A", "a"), account_id: 41 };
  const pdf = {
    ...source("A", "pdf-sha"),
    kind: "income_pdf" as const,
    source_accounts: ["A"],
    row_count: 1,
    accepted_count: 0,
    state: "file_saved" as const,
  };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-drifted-base-pdf-lost-ack",
      [],
    );
    base.exceptions = ["source_projection_changed"];
    base.bookkeeping_ready = false;
    api.readSources.mockResolvedValueOnce({ items: [item, pdf] });
    api.batches.mockResolvedValueOnce([base]);
    throw new TypeError("response body read aborted");
  });

  const result = await processBrokerMonthlyFiles(
    month,
    [file, new File(["PDF"], "income.pdf")],
    { items: [item, pdf] },
    [
      { index: 0, item, error: null },
      { index: 1, item: pdf, error: null },
    ],
  );

  const xml = result.files[0];
  expect(xml.status).toBe("unconfirmed");
  expect(xml.financialReadbackVerified).toBe(false);
  expect(xml.confirmed ?? []).not.toContain(
    "Базовая финансовая запись XML подтверждена независимым чтением",
  );
  expect(api.inspectStatement).not.toHaveBeenCalled();
  expect(api.applyStatement).toHaveBeenCalledTimes(0);
});

it("keeps financial XML unconfirmed when payout refresh fails alongside an unverified phase", async () => {
  sourceMoney = [{ kind: "unsupported", trade_identity: null, ordinal: 1 }];
  const file = new File(["A"], "a.xml");
  const item = { ...source("A", "a"), account_id: 41 };
  const pdf = {
    ...source("A", "pdf-sha"),
    kind: "income_pdf" as const,
    source_accounts: ["A"],
    row_count: 1,
    accepted_count: 0,
    state: "file_saved" as const,
  };
  const acceptedPdf = { ...pdf, accepted_count: 1, state: "financial_data_accepted" as const };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-unverified-phase-pdf-lost-ack",
      [],
    );
    api.readSources.mockResolvedValueOnce({ items: [item, pdf] });
    api.readSources.mockResolvedValueOnce({ items: [item, acceptedPdf] });
    api.batches.mockResolvedValueOnce([base]);
    throw new TypeError("response body read aborted");
  });
  api.flows.mockRejectedValueOnce(new Error("synthetic initial payout read failure"));

  const result = await processBrokerMonthlyFiles(
    month,
    [file, new File(["PDF"], "income.pdf")],
    { items: [item, pdf] },
    [
      { index: 0, item, error: null },
      { index: 1, item: pdf, error: null },
    ],
  );

  expect(api.applyStatement).toHaveBeenCalledTimes(1);
  expect(api.flows).toHaveBeenCalledTimes(2);
  expect(result.files[0].status).toBe("unconfirmed");
  expect(result.files[0].financialReadbackVerified).toBe(false);
  expect(result.files[0].unconfirmed).toBe("Автоматическая обработка XML");
});

it("keeps verified financial phases verified after payout read recovers following a PDF", async () => {
  sourceMoney = [{ kind: "coupon", trade_identity: null, ordinal: 9 }];
  const file = new File(["A"], "a.xml");
  const item = { ...source("A", "a"), account_id: 41 };
  const pdf = {
    ...source("A", "pdf-sha"),
    kind: "income_pdf" as const,
    source_accounts: ["A"],
    row_count: 1,
    accepted_count: 0,
    state: "file_saved" as const,
  };
  const acceptedPdf = { ...pdf, accepted_count: 1, state: "financial_data_accepted" as const };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-verified-phase-pdf-lost-ack",
      [],
    );
    base.money_acceptance = v2Receipt(base, [{ import_id: 41, section: "money", ordinal: 9 }]);
    api.readSources.mockResolvedValueOnce({ items: [item, pdf] });
    api.readSources.mockResolvedValueOnce({ items: [item, acceptedPdf] });
    api.batches.mockResolvedValueOnce([base]);
    throw new TypeError("response body read aborted");
  });
  api.flows.mockRejectedValueOnce(new Error("synthetic initial payout read failure"));

  const result = await processBrokerMonthlyFiles(
    month,
    [file, new File(["PDF"], "income.pdf")],
    { items: [item, pdf] },
    [
      { index: 0, item, error: null },
      { index: 1, item: pdf, error: null },
    ],
  );

  expect(api.applyStatement).toHaveBeenCalledTimes(1);
  expect(api.flows).toHaveBeenCalledTimes(2);
  expect(result.files[0].status).toBe("processed");
  expect(result.files[0].financialReadbackVerified).toBe(true);
});

it("does not verify a zero-target V3 receipt with empty ignored-money evidence", async () => {
  sourceMoney = [{ kind: "unsupported", trade_identity: null, ordinal: 4 }];
  const file = new File(["A"], "a.xml");
  const item = { ...source("A", "a"), account_id: 41 };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-empty-v3-lost-ack",
      [],
    );
    const statementId = await autoStatementRequestId(base.request_id, item);
    const v3 = v3Receipt(base, statementId, { ignored_money: [], internal_funding: [] });
    base.money_acceptance = v3;
    readbacks.set(statementId, v3 as unknown as BrokerMonthReadback);
    api.readSources.mockResolvedValueOnce({ items: [item] });
    api.batches.mockResolvedValueOnce([base]);
    throw new TypeError("response body read aborted");
  });

  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(result.files[0].status).toBe("unconfirmed");
  expect(result.files[0].financialReadbackVerified).toBe(false);
});

it("requires V2 current targets to match each accepted role and target id", async () => {
  sourceMoney = [{ kind: "unsupported", trade_identity: null, ordinal: 9 }];
  const file = new File(["A"], "a.xml");
  const item = { ...source("A", "a"), account_id: 41 };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-mismatched-targets-lost-ack",
      [],
    );
    base.money_acceptance = v2Receipt(
      base,
      [{ import_id: 41, section: "money", ordinal: 9 }],
      [{ role: "coupon", target_id: 1, effective: true, exceptions: [] }],
      [{ role: "dividend", target_id: 2, effective: true, exceptions: [] }],
    );
    api.readSources.mockResolvedValueOnce({ items: [item] });
    api.batches.mockResolvedValueOnce([base]);
    throw new TypeError("response body read aborted");
  });

  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(result.files[0].status).toBe("unconfirmed");
  expect(result.files[0].financialReadbackVerified).toBe(false);
});

it("recovers a coupon-only unsupported row from a current V2 receipt without V3", async () => {
  sourceMoney = [{ kind: "unsupported", trade_identity: null, ordinal: 3 }];
  const file = new File(["A"], "a.xml");
  const item = { ...source("A", "a"), account_id: 41 };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-coupon-v2-lost-ack",
      [],
    );
    base.money_acceptance = v2Receipt(base, [{ import_id: 41, section: "money", ordinal: 3 }]);
    api.readSources.mockResolvedValueOnce({ items: [item] });
    api.batches.mockResolvedValueOnce([base]);
    throw new TypeError("response body read aborted");
  });

  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(result.files[0].status).toBe("processed");
  expect(result.files[0].financialReadbackVerified).toBe(true);
});

it("combines V3 gift evidence with V2 coupon coverage after lost acknowledgement", async () => {
  sourceMoney = [
    { kind: "unsupported", trade_identity: null, ordinal: 4 },
    { kind: "unsupported", trade_identity: null, ordinal: 5 },
  ];
  const file = new File(["A"], "a.xml");
  const item = { ...source("A", "a"), account_id: 41 };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-gift-coupon-lost-ack",
      [],
    );
    const statementId = await autoStatementRequestId(base.request_id, item);
    const v3 = v3Receipt(base, statementId, { ignored_money: [{ ordinal: 4 }] });
    base.money_acceptance = v2Receipt(base, [{ import_id: 41, section: "money", ordinal: 5 }]);
    readbacks.set(statementId, v3 as unknown as BrokerMonthReadback);
    api.readSources.mockResolvedValueOnce({ items: [item] });
    api.batches.mockResolvedValueOnce([base]);
    throw new TypeError("response body read aborted");
  });

  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(result.files[0].status).toBe("processed");
  expect(result.files[0].financialReadbackVerified).toBe(true);
});

it("keeps a coupon plus unresolved funding row unconfirmed after lost acknowledgement", async () => {
  sourceMoney = [
    { kind: "unsupported", trade_identity: null, ordinal: 1 },
    { kind: "unsupported", trade_identity: null, ordinal: 2 },
  ];
  const file = new File(["A"], "a.xml");
  const item: BrokerSource = {
    ...source("A", "a"),
    account_id: 41,
    operation_issues: [
      {
        occurrence: { import_id: 41, section: "money", ordinal: 2 },
        description: "unresolved external funding",
        account_id: 41,
        date: "2030-01-15",
        signed_amount: "10.00",
        currency: "RUB",
        classification: "external_deposit",
        reason: "money_semantics_unsupported",
        action: "review",
      },
    ],
  };
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-coupon-funding-lost-ack",
      [],
    );
    base.money_acceptance = v2Receipt(base, [{ import_id: 41, section: "money", ordinal: 1 }]);
    api.readSources.mockResolvedValueOnce({ items: [item] });
    api.batches.mockResolvedValueOnce([base]);
    throw new TypeError("response body read aborted");
  });

  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(result.files[0].status).toBe("unconfirmed");
  expect(result.files[0].financialReadbackVerified).toBe(false);
});

it.each([
  ["missing explicit import_id", [{ section: "money", ordinal: 9 }]],
  [
    "duplicate occurrence",
    [
      { import_id: 41, section: "money", ordinal: 9 },
      { import_id: 41, section: "money", ordinal: 9 },
    ],
  ],
  ["foreign import_id", [{ import_id: 99, section: "money", ordinal: 9 }]],
  ["nested ordinal", [{ import_id: 41, section: "money", occurrence: { ordinal: 9 } }]],
])("does not trust malformed V2 occurrence proof with %s", async (_label, occurrences) => {
  const result = await recoverLostAckWithMoneyReceipt(source("A", "a"), (base) =>
    v2Receipt(base, occurrences),
  );

  expect(result.status).toBe("unconfirmed");
  expect(result.financialReadbackVerified).toBe(false);
});

it("rejects duplicated current targets in a V2 lost-ACK receipt", async () => {
  const target = { role: "coupon", target_id: 1, effective: true, exceptions: [] };
  const result = await recoverLostAckWithMoneyReceipt(source("A", "a"), (base) =>
    v2Receipt(
      base,
      [{ import_id: 41, section: "money", ordinal: 9 }],
      [target],
      [target, { ...target }],
    ),
  );

  expect(result.status).toBe("unconfirmed");
  expect(result.financialReadbackVerified).toBe(false);
});

it("treats a confirmed unknown refusal as resolved on lost-ACK recovery", async () => {
  const item: BrokerSource = {
    ...source("A", "a"),
    account_id: 41,
    money_decisions: [{ ordinal: 9, classification: "unknown", status: "confirmed" }],
  };
  const result = await recoverLostAckWithMoneyReceipt(item, (base) =>
    v2Receipt(base, [{ import_id: 41, section: "money", ordinal: 9 }]),
  );

  expect(result.status).toBe("processed");
  expect(result.financialReadbackVerified).toBe(true);
});

it("reads internal funding occurrences from the V3 contract occurrence field", async () => {
  const result = await recoverLostAckWithV3Evidence(source("A", "a"), {
    internal_funding: [{ occurrence: { import_id: 41, section: "money", ordinal: 9 } }],
  });

  expect(result.status).toBe("processed");
  expect(result.financialReadbackVerified).toBe(true);
});

it.each([
  ["foreign ignored-money import_id", { ignored_money: [{ import_id: 99, ordinal: 9 }] }],
  ["duplicate ignored-money ordinal", { ignored_money: [{ ordinal: 9 }, { ordinal: 9 }] }],
  [
    "foreign internal-funding import_id",
    { internal_funding: [{ occurrence: { import_id: 99, section: "money", ordinal: 9 } }] },
  ],
])("rejects malformed V3 typed occurrence evidence with %s", async (_label, evidence) => {
  const result = await recoverLostAckWithV3Evidence(source("A", "a"), evidence);

  expect(result.status).toBe("unconfirmed");
  expect(result.financialReadbackVerified).toBe(false);
});

it("preserves a partial server refresh outcome through XML source projection", async () => {
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");
  api.autoProcess.mockResolvedValueOnce({
    source: item,
    base: null,
    statement_evidence: "skipped",
    money: "skipped",
    status: "partial",
    reason_code: "broker_xml_auto_refresh_schedule_failed",
    summary: "Base was saved; refresh needs review.",
    details: ["payout_refresh_schedule_failed"],
    unconfirmed_phase: null,
    statement_needs_review: false,
    account_id: 41,
    account_name: "Synthetic account",
    positions_count: 1,
    trades_count: 1,
    ending_cash: "12.34",
    payout_count: 0,
  });

  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(output.files[0].status).toBe("partial");
  expect(output.files[0].attemptNeedsReview).toBe(true);
  expect(projectBrokerXmlSourceRow(output.files[0], item).status).toBe("partial");
});

it("preserves an independently confirmed base when the source-list read fails", async () => {
  const file = new File(["A"], "a.xml");
  const item = { ...source("A", "a"), account_id: 41 };
  let requestId = "";
  api.autoProcess.mockImplementationOnce(async () => {
    const base = await api.applyMonth(
      file,
      { reporting_month_id: month.id, account_id: 41 },
      "digest-41",
      "auto-source-read-failed",
      [],
    );
    requestId = base.request_id;
    api.readSources.mockRejectedValueOnce(
      new ApiClientError(503, { code: "unavailable", message: "synthetic", details: [] }),
    );
    api.batches.mockResolvedValueOnce([base]);
    throw new ApiClientError(500, {
      code: "internal_error",
      message: "synthetic lost acknowledgement",
      details: [],
    });
  });

  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(api.autoProcess).toHaveBeenCalledTimes(1);
  expect(api.readMonth).toHaveBeenCalledWith(requestId);
  expect(result.files[0].status).toBe("unconfirmed");
  expect(result.files[0].financialReadbackVerified).toBe(false);
  expect(result.files[0].positions).toBe(1);
  expect(result.files[0].accountId).toBe(41);
});

it("auto-applies a monthly XML whose only exception is unsupported money semantics", async () => {
  api.previewMonth.mockResolvedValueOnce(
    monthPreview({
      confirmation_digest: "money-only-preview",
      exceptions: ["money_semantics_unsupported"],
      bookkeeping_ready: false,
    }),
  );
  sourceMoney = [
    { kind: "coupon", trade_identity: null },
    { kind: "dividend", trade_identity: null },
    { kind: "external_deposit", trade_identity: null },
  ];
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");

  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(output.status).toBe("success");
  expect(output.files[0].status).toBe("processed");
  expect(api.applyMonth).toHaveBeenCalledTimes(1);
  expect(api.readMonth).toHaveBeenCalledTimes(1);
  expect(api.prepareMoney).toHaveBeenCalledTimes(1);
  expect(api.previewMoney).toHaveBeenCalledTimes(1);
  expect(api.applyMoney).toHaveBeenCalledTimes(1);
  expect(api.readMoney).toHaveBeenCalledTimes(1);
});

it("leaves a month preview with non-money exceptions for explicit review", async () => {
  api.previewMonth.mockResolvedValueOnce(
    monthPreview({
      confirmation_digest: "structural-exception-preview",
      exceptions: ["money_semantics_unsupported", "quantity_control_mismatch"],
      bookkeeping_ready: false,
    }),
  );
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");

  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(output.status).toBe("partial");
  expect(api.applyMonth).not.toHaveBeenCalled();
  expect(api.prepareMoney).not.toHaveBeenCalled();
});

it("leaves a cash-reconciliation preview for explicit review", async () => {
  api.previewMonth.mockResolvedValueOnce(
    monthPreview({
      confirmation_digest: "cash-reconciliation-preview",
      cash_reconciliation: {
        balance_id: 41,
        recorded_amount: "100.00",
        statement_amount: "125.00",
      },
    }),
  );
  const file = new File(["A"], "a.xml");
  const item = source("A", "a");

  const output = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(output.status).toBe("partial");
  expect(api.applyMonth).not.toHaveBeenCalled();
  expect(api.prepareMoney).not.toHaveBeenCalled();
});

it("requires an explicit month review before automatic source replacement", async () => {
  const item = { ...source("A", "new"), intake_id: 2 };
  const previous = { ...source("A", "old"), intake_id: 1 };
  const file = new File(["A"], "a.xml");
  api.autoProcess.mockResolvedValueOnce({
    source: item,
    base: null,
    status: "partial",
    reason_code: "broker_xml_auto_replacement_confirmation_required",
    summary: "Требуется подтверждение перед заменой выписки №1.",
    details: ["replace_source_intake_id:1"],
    statement_needs_review: false,
    unconfirmed_phase: null,
  });

  const output = await processBrokerMonthlyFiles(month, [file], { items: [previous, item] }, [
    { index: 0, item, error: null },
  ]);

  expect(output.status).toBe("partial");
  expect(output.files[0].summary).toContain("перед заменой выписки №1");
  expect(api.previewMonth).not.toHaveBeenCalled();
  expect(api.applyMonth).not.toHaveBeenCalled();
  expect(api.prepareMoney).not.toHaveBeenCalled();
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
  expect(output.files[0].payouts).toBe("0");
  expect(output.files[0].payoutsStatus).toBe("ready");
  expect(output.files[0].fundingTransferStatus).toBe("needs_review");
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

it("binds an accepted payout to its exact source intake, import, and ordinal", async () => {
  const baseId = "accepted-payout-base";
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
    role: "coupon",
    seed: { import_id: 41, section: "money" as const, ordinal: 7 },
    instrument_id: 7,
    coupon_claims: { actual_coupon_payment: true },
  };
  api.prepareMoney.mockResolvedValueOnce({
    contract_version: "broker_money_preparation_v1",
    intent: {
      contract_version: "broker_money_v2",
      base_request_id: baseId,
      reporting_month_id: 12,
      account_id: 41,
      money_decisions: [selected],
    },
    rows: [
      {
        occurrence: selected.seed,
        classification: "coupon",
        status: "prepared",
        requires_confirmation: false,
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
    intake_id: 73,
    filename_digest: "FILE-NAME-SHA",
    account_id: 41,
  };
  const operation = {
    occurrence: selected.seed,
    description: "Coupon",
    account_id: 41,
    date: "2030-01-15",
    signed_amount: "1000.00",
    currency: "RUB",
    classification: "coupon",
    instrument_id: 7,
    security_reg_number: "4B02-09-99999-Z-001P",
    reason: "Reviewed payout.",
    action: "accept" as const,
  };

  await acceptBrokerSourceOperation(12, item, operation, new File(["A"], "a.xml"));

  expect(api.applyPrepared).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared.mock.calls[0][4]).toEqual({
    intake_id: 73,
    import_id: 41,
    ordinal: 7,
    expected_instrument_id: 7,
  });
});

it("waits for owner confirmation before attesting and applying external funding", async () => {
  const baseId = "accepted-funding-base";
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
  const occurrence = { import_id: 41, section: "money" as const, ordinal: 9 };
  const sourceItem = {
    ...source("A", "PDF-SHA"),
    filename_digest: "FILE-NAME-SHA",
    account_id: 41,
  };
  const operation = {
    occurrence,
    description: "Пополнение",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "external_deposit",
    reason: "Сопоставь пополнение с внешним источником средств.",
    action: "review" as const,
    narrative: 'из АО "Альфа-Банк"',
  };
  api.readSources.mockResolvedValue({
    reporting_month_id: 12,
    items: [{ ...sourceItem, operation_issues: [operation] }],
  });
  const decision = { role: "account_funding", seed: occurrence };
  const file = new File(["A"], "a.xml");
  api.prepareMoney.mockResolvedValueOnce({
    contract_version: "broker_money_preparation_v1",
    intent: {
      contract_version: "broker_money_v2",
      base_request_id: baseId,
      reporting_month_id: 12,
      account_id: 41,
      money_decisions: [],
    },
    rows: [
      {
        occurrence,
        classification: "external_deposit",
        status: "needs_confirmation",
        requires_confirmation: true,
        review_findings: [],
        existing_payout_candidate_ids: [],
        reason_codes: ["owner_cash_claims_missing"],
      },
    ],
    preview: { can_apply: false, decisions: [] },
    can_apply: false,
  });
  api.previewBroker
    .mockResolvedValueOnce({
      contract_version: "broker_money_v2",
      confirmation_digest: "b".repeat(64),
      account_id: 41,
      reporting_month_id: 12,
      base_request_id: baseId,
      can_apply: false,
      blockers: ["owner_cash_claims_missing"],
      exceptions: [],
      sources: [],
      inventory: [],
      decisions: [
        {
          decision,
          occurrences: [occurrence],
          target_id: null,
          action: "create",
          blockers: ["owner_cash_claims_missing"],
          owner_flow_intent: { account_id: 41, seed: occurrence },
          funding_source_automatic: false,
          h2_plan: {
            source_set_fingerprint: "set-fingerprint",
            review_context_digest: "context-digest",
          },
        },
      ],
    })
    .mockResolvedValueOnce({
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
      decisions: [{ decision, occurrences: [occurrence], blockers: [] }],
    });

  const staged = await acceptBrokerSourceFunding(12, sourceItem, operation, file);
  expect(staged.status).toBe("confirmation_required");
  expect(api.previewBroker).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared).not.toHaveBeenCalled();

  if (staged.status !== "confirmation_required") throw new Error("expected owner confirmation");
  const accepted = await confirmBrokerSourceFunding(staged.review, {
    externalSourceConfirmed: true,
    debitAccountConfirmed: true,
    postingDateConfirmed: true,
    amountDirectionConfirmed: true,
  });
  expect(accepted).not.toBeNull();
  expect(api.previewBroker).toHaveBeenCalledTimes(2);
  const confirmedIntent = api.previewBroker.mock.calls[1][1];
  const claims = confirmedIntent.money_decisions[0].owner_flow_intent.claims;
  expect(claims).toMatchObject({
    reference: "desktop-account-boundary-review",
    direction: "contribution",
    source_set_fingerprint: "set-fingerprint",
    review_context_digest: "context-digest",
    not_tracked_account_transfer: true,
    counterparty_outside_account_boundary: true,
    complete_occurrence_set_is_one_event: true,
  });
  expect(api.applyPrepared).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared.mock.calls[0][1].money_decisions[0].seed).toEqual(occurrence);
  expect(api.applyPrepared.mock.calls[0][4]).toEqual({
    intake_id: 1,
    import_id: 41,
    ordinal: 9,
  });
  expect(api.readMoney).toHaveBeenCalledTimes(3);
});

async function stageFundingConfirmationForRetry() {
  const baseId = "funding-retry-base";
  const occurrence = { import_id: 41, section: "money" as const, ordinal: 9 };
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
    accepted: { document: { document_sha256: "PDF-SHA", money: [], trades: [] } },
  } as unknown as BrokerMonthReadback;
  const sourceItem = {
    ...source("A", "PDF-SHA"),
    filename_digest: "FILE-NAME-SHA",
    account_id: 41,
  };
  const operation = {
    occurrence,
    description: "Funding",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "external_deposit" as const,
    reason: "Review funding source",
    action: "review" as const,
    narrative: "external bank transfer",
  };
  const decision = { role: "account_funding", seed: occurrence };
  const file = new File(["A"], "a.xml");
  api.batches.mockResolvedValue([base]);
  readbacks.set(baseId, base);
  accountByRequest.set(baseId, 41);
  api.prepareMoney.mockResolvedValueOnce({
    intent: {
      contract_version: "broker_money_v2",
      base_request_id: baseId,
      reporting_month_id: 12,
      account_id: 41,
      money_decisions: [],
    },
    rows: [{ occurrence, classification: "external_deposit" }],
  });
  api.previewBroker.mockResolvedValueOnce({
    confirmation_digest: "b".repeat(64),
    account_id: 41,
    reporting_month_id: 12,
    base_request_id: baseId,
    can_apply: false,
    blockers: ["owner_cash_claims_missing"],
    decisions: [
      {
        decision,
        occurrences: [occurrence],
        blockers: ["owner_cash_claims_missing"],
        owner_flow_intent: { account_id: 41, seed: occurrence },
        funding_source_automatic: false,
        h2_plan: { source_set_fingerprint: "set", review_context_digest: "context" },
      },
    ],
  });
  const staged = await acceptBrokerSourceFunding(12, sourceItem, operation, file);
  if (staged.status !== "confirmation_required") throw new Error("expected owner confirmation");
  api.readSources.mockResolvedValue({
    reporting_month_id: 12,
    items: [{ ...sourceItem, operation_issues: [operation] }],
  });
  return { review: staged.review, requestId: "f".repeat(32) };
}

it("recovers a committed funding receipt before re-reading the source row on retry", async () => {
  const { review, requestId } = await stageFundingConfirmationForRetry();
  const readMoney = api.readMoney.getMockImplementation();
  if (!readMoney) throw new Error("expected the default money readback");
  let readCount = 0;
  api.readMoney.mockImplementation(async (id: string) => {
    readCount += 1;
    if (readCount === 3)
      throw new ApiClientError(503, {
        code: "read_unavailable",
        message: "post-apply read unavailable",
        details: [],
      });
    return readMoney(id);
  });
  api.previewBroker.mockResolvedValueOnce({
    confirmation_digest: "c".repeat(64),
    account_id: 41,
    reporting_month_id: 12,
    base_request_id: review.baseRequestId,
    can_apply: true,
    blockers: [],
    decisions: [
      {
        decision: review.decision,
        occurrences: [review.operation.occurrence],
        blockers: [],
      },
    ],
  });
  const attestation = {
    externalSourceConfirmed: true,
    debitAccountConfirmed: true,
    postingDateConfirmed: true,
    amountDirectionConfirmed: true,
  };
  await expect(confirmBrokerSourceFunding(review, attestation, requestId)).rejects.toThrow();
  expect(api.applyPrepared).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared.mock.calls[0][3]).toBe(requestId);

  const recovered = await confirmBrokerSourceFunding(review, attestation, requestId);
  expect(recovered?.request_id).toBe(requestId);
  expect(api.readSources).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared).toHaveBeenCalledTimes(1);
  expect(readCount).toBe(4);
});

it("translates the backend funding stale code found in the API error message", async () => {
  const { review, requestId } = await stageFundingConfirmationForRetry();
  api.previewBroker.mockResolvedValueOnce({
    confirmation_digest: "c".repeat(64),
    account_id: 41,
    reporting_month_id: 12,
    base_request_id: review.baseRequestId,
    can_apply: true,
    blockers: [],
    decisions: [
      {
        decision: review.decision,
        occurrences: [review.operation.occurrence],
        blockers: [],
      },
    ],
  });
  api.applyPrepared.mockRejectedValueOnce(
    new ApiClientError(409, {
      code: "conflict",
      message: "broker_source_funding_occurrence_stale",
      details: [],
    }),
  );
  await expect(
    confirmBrokerSourceFunding(
      review,
      {
        externalSourceConfirmed: true,
        debitAccountConfirmed: true,
        postingDateConfirmed: true,
        amountDirectionConfirmed: true,
      },
      requestId,
    ),
  ).rejects.toMatchObject({
    message: expect.stringContaining(
      "\u041f\u0435\u0440\u0435\u0447\u0438\u0442\u0430\u0439 \u0432\u044b\u043f\u0438\u0441\u043a\u0443",
    ),
  });
  expect(api.applyPrepared).toHaveBeenCalledTimes(1);
});

it("rejects external funding confirmation when its source occurrence was declined", async () => {
  const baseId = "declined-funding-base";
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
    accepted: { document: { document_sha256: "PDF-SHA", money: [], trades: [] } },
  } as unknown as BrokerMonthReadback;
  api.batches.mockResolvedValue([base]);
  readbacks.set(baseId, base);
  accountByRequest.set(baseId, 41);
  const occurrence = { import_id: 41, section: "money" as const, ordinal: 9 };
  const sourceItem = {
    ...source("A", "PDF-SHA"),
    filename_digest: "FILE-NAME-SHA",
    account_id: 41,
  };
  const operation = {
    occurrence,
    description: "Пополнение",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "external_deposit",
    reason: "Сопоставь пополнение с внешним источником средств.",
    action: "review" as const,
    narrative: 'из АО "Альфа-Банк"',
  };
  const decision = { role: "account_funding", seed: occurrence };
  const file = new File(["A"], "a.xml");
  api.prepareMoney.mockResolvedValueOnce({
    intent: {
      contract_version: "broker_money_v2",
      base_request_id: baseId,
      reporting_month_id: 12,
      account_id: 41,
      money_decisions: [],
    },
    rows: [{ occurrence, classification: "external_deposit" }],
  });
  api.previewBroker.mockResolvedValueOnce({
    confirmation_digest: "b".repeat(64),
    account_id: 41,
    reporting_month_id: 12,
    base_request_id: baseId,
    can_apply: false,
    blockers: ["owner_cash_claims_missing"],
    decisions: [
      {
        decision,
        occurrences: [occurrence],
        blockers: ["owner_cash_claims_missing"],
        owner_flow_intent: { account_id: 41, seed: occurrence },
        funding_source_automatic: false,
        h2_plan: { source_set_fingerprint: "set", review_context_digest: "context" },
      },
    ],
  });
  const staged = await acceptBrokerSourceFunding(12, sourceItem, operation, file);
  if (staged.status !== "confirmation_required") throw new Error("expected owner confirmation");

  api.readSources.mockResolvedValueOnce({
    reporting_month_id: 12,
    items: [{ ...sourceItem, operation_issues: [] }],
  });
  await expect(
    confirmBrokerSourceFunding(staged.review, {
      externalSourceConfirmed: true,
      debitAccountConfirmed: true,
      postingDateConfirmed: true,
      amountDirectionConfirmed: true,
    }),
  ).rejects.toThrow("Решение по этому пополнению изменилось");
  expect(api.readSources).toHaveBeenCalledTimes(1);
  expect(api.previewBroker).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared).not.toHaveBeenCalled();
});

it("applies automatically identified external funding after one allowed preview", async () => {
  const baseId = "automatic-funding-base";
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
    accepted: { document: { document_sha256: "PDF-SHA", money: [], trades: [] } },
  } as unknown as BrokerMonthReadback;
  api.batches.mockResolvedValue([base]);
  readbacks.set(baseId, base);
  accountByRequest.set(baseId, 41);
  const occurrence = { import_id: 41, section: "money" as const, ordinal: 9 };
  const item = { ...source("A", "PDF-SHA"), filename_digest: "FILE-NAME-SHA", account_id: 41 };
  const operation = {
    occurrence,
    description: "Пополнение",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "external_deposit",
    reason: "Проверь источник пополнения.",
    action: "review" as const,
    narrative: 'из АО "Альфа-Банк"',
  };
  const decision = { role: "account_funding", seed: occurrence };
  const file = new File(["A"], "a.xml");
  api.prepareMoney.mockResolvedValueOnce({
    intent: {
      contract_version: "broker_money_v2",
      base_request_id: baseId,
      reporting_month_id: 12,
      account_id: 41,
      money_decisions: [],
    },
    rows: [{ occurrence, classification: "external_deposit" }],
  });
  api.previewBroker.mockResolvedValueOnce({
    confirmation_digest: "d".repeat(64),
    account_id: 41,
    reporting_month_id: 12,
    base_request_id: baseId,
    can_apply: true,
    decisions: [
      {
        decision,
        occurrences: [occurrence],
        funding_source_automatic: true,
      },
    ],
  });

  const result = await acceptBrokerSourceFunding(12, item, operation, file);

  expect(result.status).toBe("applied");
  expect(api.previewBroker).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared.mock.calls[0][1].money_decisions[0]).not.toHaveProperty(
    "owner_flow_intent",
  );
});

it("does not apply an inline external deposit when the final preview blocks it", async () => {
  const baseId = "blocked-funding-base";
  const occurrence = { import_id: 41, section: "money" as const, ordinal: 9 };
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
    accepted: { document: { document_sha256: "PDF-SHA", money: [], trades: [] } },
  } as unknown as BrokerMonthReadback;
  api.batches.mockResolvedValue([base]);
  readbacks.set(baseId, base);
  accountByRequest.set(baseId, 41);
  api.prepareMoney.mockResolvedValueOnce({
    intent: {
      contract_version: "broker_money_v2",
      base_request_id: baseId,
      reporting_month_id: 12,
      account_id: 41,
      money_decisions: [],
    },
    rows: [{ occurrence, classification: "external_deposit" }],
  });
  const decision = { role: "account_funding", seed: occurrence };
  api.previewBroker
    .mockResolvedValueOnce({
      account_id: 41,
      reporting_month_id: 12,
      base_request_id: baseId,
      can_apply: false,
      blockers: ["owner_cash_claims_missing"],
      decisions: [
        {
          decision,
          occurrences: [occurrence],
          blockers: ["owner_cash_claims_missing"],
          owner_flow_intent: { account_id: 41, seed: occurrence },
          funding_source_automatic: false,
          h2_plan: { source_set_fingerprint: "set", review_context_digest: "context" },
        },
      ],
    })
    .mockResolvedValueOnce({
      account_id: 41,
      reporting_month_id: 12,
      base_request_id: baseId,
      can_apply: false,
      decisions: [{ decision, occurrences: [occurrence] }],
    });
  const staged = await acceptBrokerSourceFunding(
    12,
    { ...source("A", "PDF-SHA"), filename_digest: "FILE-NAME-SHA", account_id: 41 },
    {
      occurrence,
      description: "Пополнение",
      account_id: 41,
      date: "2030-01-17",
      signed_amount: "500.00",
      currency: "RUB",
      classification: "external_deposit",
      reason: "Сопоставь пополнение с внешним источником средств.",
      action: "review",
      narrative: 'из АО "Альфа-Банк"',
    },
    new File(["A"], "a.xml"),
  );
  expect(staged.status).toBe("confirmation_required");
  if (staged.status !== "confirmation_required") throw new Error("expected owner confirmation");
  api.readSources.mockResolvedValueOnce({
    reporting_month_id: 12,
    items: [
      {
        ...source("A", "PDF-SHA"),
        filename_digest: "FILE-NAME-SHA",
        account_id: 41,
        operation_issues: [staged.review.operation],
      },
    ],
  });
  await expect(
    confirmBrokerSourceFunding(staged.review, {
      externalSourceConfirmed: true,
      debitAccountConfirmed: true,
      postingDateConfirmed: true,
      amountDirectionConfirmed: true,
    }),
  ).rejects.toThrow("Пополнение изменилось или требует проверки; запись не выполнена.");
  expect(api.applyPrepared).not.toHaveBeenCalled();
});

it("does not request external-funding attestation for a tracked Hermes transfer blocker", async () => {
  const baseId = "tracked-transfer-base";
  const occurrence = { import_id: 41, section: "money" as const, ordinal: 9 };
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
    accepted: { document: { document_sha256: "PDF-SHA", money: [], trades: [] } },
  } as unknown as BrokerMonthReadback;
  api.batches.mockResolvedValue([base]);
  readbacks.set(baseId, base);
  accountByRequest.set(baseId, 41);
  const operation = {
    occurrence,
    description: "Пополнение",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "external_deposit",
    reason: "Сопоставь пополнение с внешним источником средств.",
    action: "review" as const,
    narrative: "перевод со счёта, уже учтённого в Hermes",
  };
  api.prepareMoney.mockResolvedValueOnce({
    intent: {
      contract_version: "broker_money_v2",
      base_request_id: baseId,
      reporting_month_id: 12,
      account_id: 41,
      money_decisions: [],
    },
    rows: [{ occurrence, classification: "external_deposit" }],
  });
  api.previewBroker.mockResolvedValueOnce({
    account_id: 41,
    reporting_month_id: 12,
    base_request_id: baseId,
    can_apply: false,
    blockers: ["owner_cash_claims_missing", "tracked_funding_source_requires_transfer"],
    decisions: [
      {
        decision: { role: "account_funding", seed: occurrence },
        occurrences: [occurrence],
        blockers: ["owner_cash_claims_missing", "tracked_funding_source_requires_transfer"],
        owner_flow_intent: { account_id: 41, seed: occurrence },
        funding_source_automatic: false,
        h2_plan: { source_set_fingerprint: "set", review_context_digest: "context" },
      },
    ],
  });

  await expect(
    acceptBrokerSourceFunding(
      12,
      { ...source("A", "PDF-SHA"), filename_digest: "FILE-NAME-SHA", account_id: 41 },
      operation,
      new File(["A"], "a.xml"),
    ),
  ).rejects.toThrow("уже учтённый в Hermes");
  expect(api.previewBroker).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared).not.toHaveBeenCalled();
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
  expect(output.files[0].payouts).toBe("0");
  expect(output.files[0].payoutsStatus).toBe("ready");
  expect(output.files[0].fundingTransferStatus).toBe("needs_review");
});

it("does not automatically apply an OAO coupon saved as declined on XML reupload", async () => {
  const file = new File(["synthetic OAO coupon XML"], "a.xml");
  const item: BrokerSource = { ...source("A", "a"), operation_issues: [] };
  api.prepareMoney.mockResolvedValueOnce({
    contract_version: "broker_money_preparation_v1",
    intent: {
      contract_version: "broker_money_v2",
      base_request_id: "month-request",
      reporting_month_id: 12,
      account_id: 41,
      money_decisions: [],
    },
    rows: [],
    preview: { confirmation_digest: "d".repeat(64), can_apply: true, decisions: [] },
    can_apply: true,
  });

  const result = await processBrokerMonthlyFiles(month, [file], { items: [item] }, [
    { index: 0, item, error: null },
  ]);

  expect(result.status).toBe("partial");
  expect(api.prepareMoney).toHaveBeenCalledTimes(1);
  expect(api.applyPrepared).not.toHaveBeenCalled();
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
        filename_digest: "pdf-sha-filename",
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
        filename_digest: "pdf-sha-filename",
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

it("refreshes XML payout counts after a depositary PDF creates a payout", async () => {
  api.readSources.mockResolvedValue({
    items: [
      {
        kind: "income_pdf",
        document_sha256: "pdf-sha",
        filename_digest: "pdf-sha-filename",
        state: "financial_data_accepted",
        accepted_count: 1,
        row_count: 1,
      },
    ],
  });
  api.flows.mockResolvedValueOnce([]).mockResolvedValueOnce([{ flow_type: "dividend" }]);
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

  expect(output.files[0]).toMatchObject({
    confirmedPayoutCount: 1,
    payouts: "1 записано",
    payoutsStatus: "ready",
  });
  expect(api.flows).toHaveBeenCalledTimes(2);
  expect(api.flows).toHaveBeenLastCalledWith(12, 41);
});

it("refreshes the XML payout count when PDF Apply succeeds but confirmation fails", async () => {
  api.readSources.mockResolvedValue({
    items: [
      {
        kind: "income_pdf",
        document_sha256: "pdf-sha",
        filename_digest: "pdf-sha-filename",
        state: "financial_data_accepted",
        accepted_count: 1,
        row_count: 1,
      },
    ],
  });
  api.verifyStatement.mockRejectedValueOnce(new Error("confirmation read failed"));
  api.flows.mockResolvedValueOnce([]).mockResolvedValueOnce([{ flow_type: "dividend" }]);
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

  expect(api.applyStatement).toHaveBeenCalledTimes(1);
  expect(output.files[0]).toMatchObject({
    confirmedPayoutCount: 1,
    payouts: "1 записано",
    payoutsStatus: "ready",
  });
  expect(output.files[0].payouts).not.toBe("0");
  expect(output.files[1].status).toBe("unconfirmed");
});

it("preserves an unresolved Money readback when the later PDF payout read succeeds", async () => {
  api.readSources.mockResolvedValue({
    items: [
      {
        kind: "income_pdf",
        document_sha256: "pdf-sha",
        filename_digest: "pdf-sha-filename",
        state: "financial_data_accepted",
        accepted_count: 1,
        row_count: 1,
      },
    ],
  });
  api.readMoney.mockRejectedValueOnce(new Error("Money exact GET unavailable"));
  api.flows.mockResolvedValue([{ flow_type: "dividend" }]);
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
  const xmlRow = output.files[0];

  expect(xmlRow).toMatchObject({
    status: "unconfirmed",
    unconfirmed: "Денежные операции",
    confirmedPayoutCount: 1,
    payoutsStatus: "ready",
    financialReadbackVerified: false,
  });
  const recovered = mergeBrokerWorkflowFiles(
    [xmlRow],
    [
      projectBrokerXmlSourceRow(
        {
          ...xmlRow,
          status: "processed",
          unconfirmed: undefined,
          financialReadbackVerified: true,
        },
        xmlItem,
      ),
    ],
  );
  expect(recovered[0]).toMatchObject({
    status: "unconfirmed",
    unconfirmed: "Денежные операции",
    financialReadbackVerified: false,
  });
});

it("clears a failed initial payout read after the final post-PDF read succeeds", async () => {
  api.readSources.mockResolvedValue({
    items: [
      {
        kind: "income_pdf",
        document_sha256: "pdf-sha",
        filename_digest: "pdf-sha-filename",
        state: "financial_data_accepted",
        accepted_count: 1,
        row_count: 1,
      },
    ],
  });
  api.flows.mockRejectedValueOnce(new Error("initial flow read failed"));
  api.flows.mockResolvedValueOnce([{ flow_type: "coupon" }]);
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

  expect(output.files[0]).toMatchObject({
    status: "processed",
    unconfirmed: undefined,
    confirmedPayoutCount: 1,
    payoutsStatus: "ready",
  });
});

it("keeps statement evidence review partial after the final payout read succeeds", async () => {
  api.previewMoney.mockRejectedValueOnce(
    new ApiClientError(422, {
      code: "validation_error",
      message: "statement_trade_evidence_review_required",
      details: [],
    }),
  );
  api.readSources.mockResolvedValue({
    items: [
      {
        kind: "income_pdf",
        document_sha256: "pdf-sha",
        filename_digest: "pdf-sha-filename",
        state: "financial_data_accepted",
        accepted_count: 1,
        row_count: 1,
      },
    ],
  });
  api.flows
    .mockRejectedValueOnce(new Error("initial flow read failed"))
    .mockResolvedValueOnce([{ flow_type: "dividend" }]);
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

  expect(output.files[0]).toMatchObject({
    status: "partial",
    attemptNeedsReview: true,
    confirmedPayoutCount: 1,
    payoutsStatus: "ready",
    financialReadbackVerified: true,
  });
  expect(output.status).toBe("partial");
  expect(output.title).not.toBe("Выписки успешно обработаны");
});

it("keeps XML payouts unavailable when the post-PDF flow refresh fails", async () => {
  api.readSources.mockResolvedValue({
    items: [
      {
        kind: "income_pdf",
        document_sha256: "pdf-sha",
        filename_digest: "pdf-sha-filename",
        state: "financial_data_accepted",
        accepted_count: 1,
        row_count: 1,
      },
    ],
  });
  api.flows.mockResolvedValueOnce([]).mockRejectedValueOnce(new Error("flow refresh failed"));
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

  expect(output.files[0]).toMatchObject({
    status: "unconfirmed",
    payouts: "не подтверждены чтением",
    payoutsStatus: "unavailable",
  });
  expect(output.files[0].summary).not.toContain("выплаты 0");
  expect(api.flows).toHaveBeenCalledTimes(2);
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
        filename_digest: "pdf-sha-filename",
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

it("links renamed copies of an investment PDF to one proof while retaining both attempts", async () => {
  const xml = source("A", "a");
  const route = { item: null, error: { code: "broker_source_investment_pdf", message: "PDF" } };
  const preview = await api.previewProof();
  api.previewProof
    .mockResolvedValueOnce(preview)
    .mockResolvedValueOnce({
      ...preview,
      persistence: {
        available: false,
        reason_codes: ["investment_proof_already_saved"],
        proof_ids: [8],
        replacements: [],
      },
    });
  api.reports.mockResolvedValue({
    reports: [
      {
        proof_id: 8,
        filename: "original.pdf",
        pdf_sha256: "PDF-SHA",
        status: "current",
        financial_authority: "none",
        covered_to: "2030-01-31",
        interval: { closing_date: "2030-01-31" },
      },
    ],
  });
  const result = await processBrokerMonthlyFiles(
    month,
    [new File(["A"], "a.xml"), new File(["PDF"], "original.pdf"), new File(["PDF"], "copy.pdf")],
    { items: [xml] },
    [
      { index: 0, item: xml, error: null },
      { index: 1, ...route },
      { index: 2, ...route },
    ],
    [
      { index: 1, documentSha256: "PDF-SHA", filenameDigest: "first" },
      { index: 2, documentSha256: "PDF-SHA", filenameDigest: "second" },
    ],
  );
  expect(result.status).toBe("success");
  expect(result.files.slice(1)).toMatchObject([
    { name: "original.pdf", status: "processed", proofIds: [8] },
    { name: "copy.pdf", status: "reused", proofIds: [8] },
  ]);
  expect(result.files[2].summary).toContain("Использована ранее сохранённая сверка");
  expect(api.confirmProof).toHaveBeenCalledTimes(1);
});

it("reuses the exact current investment proof after Reload without another confirmation", async () => {
  api.previewProof.mockResolvedValueOnce({
    contract: "xml-pdf-source-return-preview-v1",
    financial_apply_available: false,
    close_available: false,
    pdf_period: { covered_from: "2030-01-01", covered_to: "2030-01-31" },
    pdf_payout_rows: 2,
    pdf_linked_payout_rows: 2,
    source_accounts: ["A"],
    intervals: [
      {
        source_account: "A",
        closing_date: "2030-01-31",
        reconciliation: {
          xml_payout_occurrences: 1,
          linked_payout_occurrences: 1,
        },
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
        pdf_linked_payout_rows: 1,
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
        pdf_linked_payout_rows: 1,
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

it.each([
  { pdfRows: 2, pdfLinked: 1, xmlCount: 1, xmlLinked: 1, pdfText: "1/2", xmlText: "1/1" },
  { pdfRows: 1, pdfLinked: 1, xmlCount: 2, xmlLinked: 1, pdfText: "1/1", xmlText: "1/2" },
])(
  "keeps PDF Apply partial for a one-sided reconciliation gap: $pdfText / $xmlText",
  async (counts) => {
    api.previewProof.mockResolvedValueOnce({
      contract: "xml-pdf-source-return-preview-v1",
      financial_apply_available: false,
      close_available: false,
      pdf_period: { covered_from: "2030-01-01", covered_to: "2030-01-31" },
      pdf_payout_rows: counts.pdfRows,
      pdf_linked_payout_rows: counts.pdfLinked,
      source_accounts: ["A"],
      intervals: [
        {
          source_account: "A",
          closing_date: "2030-01-31",
          reconciliation: {
            xml_payout_occurrences: counts.xmlCount,
            linked_payout_occurrences: counts.xmlLinked,
          },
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
    const xml = new File(["A"], "a.xml");
    const pdf = new File(["PDF"], "investment.pdf");
    const item = source("A", "a");
    const output = await processBrokerMonthlyFiles(month, [xml, pdf], { items: [item] }, [
      { index: 0, item, error: null },
      { index: 1, item: null, error: { code: "broker_source_investment_pdf", message: "PDF" } },
    ]);
    const pdfFile = output.files.find((row) => row.name === "investment.pdf");
    expect(pdfFile?.status).toBe("partial");
    expect(pdfFile?.summary).toContain(`PDF ${counts.pdfLinked}/${counts.pdfRows}`);
    expect(pdfFile?.summary).toContain(`XML ${counts.xmlLinked}/${counts.xmlCount}`);
    expect(output.status).toBe("partial");
  },
);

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
