import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { BrokerSource, BrokerSources } from "../../api/brokerSources";
import { formatDate } from "../../lib/format";
import { BrokerSourcesIntake } from "./BrokerSourcesIntake";

const api = vi.hoisted(() => ({
  read: vi.fn(),
  upload: vi.fn(),
  intake: vi.fn(),
  identity: vi.fn(),
  workflow: vi.fn(),
  removeProof: vi.fn(),
  deleteFile: vi.fn(),
  decline: vi.fn(),
  acceptOperation: vi.fn(),
  acceptFunding: vi.fn(),
  confirmFunding: vi.fn(),
  batches: vi.fn(),
  accounts: vi.fn(),
  mappings: vi.fn(),
  flows: vi.fn(),
  instruments: vi.fn(),
  positions: vi.fn(),
  linkInstrument: vi.fn(),
}));
vi.mock("../../api/brokerSources", () => ({
  readBrokerSources: api.read,
  uploadBrokerSources: api.upload,
  brokerFileIdentity: api.identity,
  deleteInvestmentProof: api.removeProof,
  deleteBrokerSourceFile: api.deleteFile,
  declineSourceMoneyOperation: api.decline,
  linkBrokerSourceInstrument: api.linkInstrument,
}));
vi.mock("../../api/sourceIntake", () => ({ readSourceIntake: api.intake }));
vi.mock("../../api/brokerMonthlyWorkflow", async () => {
  const actual = await vi.importActual<typeof import("../../api/brokerMonthlyWorkflow")>(
    "../../api/brokerMonthlyWorkflow",
  );
  return {
    ...actual,
    processBrokerMonthlyFiles: api.workflow,
    acceptBrokerSourceOperation: api.acceptOperation,
    acceptBrokerSourceFunding: api.acceptFunding,
    confirmBrokerSourceFunding: api.confirmFunding,
  };
});
vi.mock("../../api/accounts", () => ({ listAccounts: api.accounts }));
vi.mock("../../api/brokerIdentityMappings", () => ({
  listBrokerIdentityMappings: api.mappings,
}));
vi.mock("../../api/brokerMonths", () => ({ listBrokerMonths: api.batches }));
vi.mock("../../api/cash", () => ({ listCashBalances: async () => [] }));
vi.mock("../../api/investmentFlows", () => ({ listInvestmentFlows: api.flows }));
vi.mock("../../api/instruments", () => ({ listInstruments: api.instruments }));
vi.mock("../../api/positions", () => ({ listPositions: api.positions }));
vi.mock("../../api/statementImportVerification", () => ({ confirmStatementApply: vi.fn() }));
vi.mock("../SavedInvestmentReports", () => ({ SavedInvestmentReports: () => null }));
vi.mock("../SourceReportPreviewPanel", () => ({ SourceReportPreviewPanel: () => null }));
vi.mock("../StatementImportPanel", () => ({
  StatementImportPanel: ({ initialFile }: { initialFile?: File }) => (
    <p>Разбор выбранного PDF: {initialFile?.name}</p>
  ),
}));

const month = { id: 12, year: 2030, month: 1, status: "draft" as const };
const source = (name: string, id: number | null = 1): BrokerSource => ({
  intake_id: id,
  receipt_seq: id === null ? 20 : undefined,
  document_sha256: name,
  filename_digest: `${name}-name`,
  kind: id === null ? "income_pdf" : "mybroker_xml",
  slot: name,
  source_accounts: [name],
  covered_from: "2030-01-01",
  covered_to: "2030-01-31",
  state: id === null ? "needs_decision" : "financial_data_accepted",
  exceptions: [],
  head_seq: 1,
  request_ids: ["save"],
});
const state = (items: BrokerSource[] = []): BrokerSources => ({
  reporting_month_id: 12,
  items,
  confirmation_count: items.filter((item) => item.state === "needs_decision").length,
  status: !items.length
    ? "empty"
    : items.some((item) => item.state === "needs_decision")
      ? "needs_confirmation"
      : "ok",
  severity: items.some((item) => item.state === "needs_decision") ? "warning" : null,
  financial_effects: 0,
});
const originalScrollIntoView = HTMLElement.prototype.scrollIntoView;
function mount(
  closed = false,
  monthReview?: ReactNode,
  onDirtyChange?: (dirty: boolean) => void,
  onPendingChange?: (pending: boolean) => void,
  children?: ReactNode,
) {
  const onSaved = vi.fn();
  const onReview = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <strong id="month-panel-total" />
      <BrokerSourcesIntake
        month={{ ...month, status: closed ? "closed" : "draft" }}
        monthReview={monthReview}
        onSaved={onSaved}
        onReview={onReview}
        onDirtyChange={onDirtyChange}
        onPendingChange={onPendingChange}
      >
        {children}
      </BrokerSourcesIntake>
    </QueryClientProvider>,
  );
  return { ...view, onSaved, onReview, client };
}
function openTechnicalDetails() {
  fireEvent.click(screen.getByText("Ручной разбор и технические детали"));
}
async function openResultDetails() {
  const details = await screen.findByTestId("broker-sources-result-details");
  fireEvent.click(details.querySelector(":scope > summary") as HTMLElement);
}
beforeEach(() => {
  vi.resetAllMocks();
  window.sessionStorage.clear();
  api.read.mockResolvedValue(state());
  api.batches.mockResolvedValue([]);
  api.accounts.mockResolvedValue([]);
  api.mappings.mockResolvedValue([]);
  api.flows.mockResolvedValue([]);
  api.instruments.mockResolvedValue([]);
  api.positions.mockResolvedValue([]);
  api.linkInstrument.mockResolvedValue(state());
  api.identity.mockImplementation(async (file: File) => ({
    document_sha256: file.name,
    filename_digest: `${file.name}-name`,
  }));
  api.intake.mockImplementation(async (id: number) => ({
    id,
    document_sha256: id === 1 ? "first.xml" : "second.xml",
    head_seq: 1,
  }));
  api.workflow.mockImplementation(async (_month, files: File[], _sources, results) => ({
    status: "partial",
    title: "Выписки обработаны частично",
    summary: `0/${files.length} файлов получили проверенный финансовый результат`,
    files: files.map((file, index) => ({
      name: file.name,
      status: results[index]?.error ? "failed" : "partial",
      summary: results[index]?.error?.message ?? "Нужно проверить сопоставление.",
      uploadIndex: index,
      intakeId: results[index]?.item?.intake_id ?? undefined,
      documentSha256: results[index]?.item?.document_sha256 ?? file.name,
      filenameDigest: results[index]?.item?.filename_digest ?? `${file.name}-name`,
      identityKey: `upload:${index}:${results[index]?.item?.document_sha256 ?? file.name}:${results[index]?.item?.filename_digest ?? `${file.name}-name`}`,
    })),
  }));
  api.removeProof.mockResolvedValue({ retired_proofs: 2, financial_effects: 0 });
  api.deleteFile.mockResolvedValue({ retired_files: 1, retired_proofs: 1, financial_effects: 0 });
  api.decline.mockResolvedValue({ classification: "unknown", status: "confirmed" });
});

afterEach(() => {
  vi.restoreAllMocks();
  onlineManager.setOnline(true);
  Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
    configurable: true,
    value: originalScrollIntoView,
  });
});

it("reads saved broker sources on a cold mount while the browser reports offline", async () => {
  onlineManager.setOnline(false);
  api.read.mockResolvedValue(
    state([{ ...source("cold.xml"), filename: "cold.xml", state: "file_saved" }]),
  );

  mount();

  expect(await screen.findByText("cold.xml")).toBeVisible();
  expect(screen.queryByText("Загружаем файлы…")).not.toBeInTheDocument();
  expect(api.read).toHaveBeenCalledTimes(1);
  expect(api.upload).not.toHaveBeenCalled();
});

it("keeps two saved files with the same filename visible as separate source identities", async () => {
  const first = { ...source("first-bytes", 71), filename: "same.xml" };
  const second = { ...source("second-bytes", 72), filename: "same.xml" };
  api.read.mockResolvedValue(state([first, second]));
  mount();

  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findAllByText("same.xml")).toHaveLength(2);
  expect(api.upload).not.toHaveBeenCalled();
});

it("lists saved investment PDF coverage and retires only its proof after confirmation", async () => {
  const report = {
    ...source("investment-sha", null),
    kind: "investment_pdf" as const,
    filename: "investment.pdf",
    row_count: 10,
    accepted_count: 10,
    xml_count: 10,
    xml_linked_count: 10,
    proof_state: "current" as const,
  };
  api.read.mockResolvedValue(state([report]));
  mount();
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findByText("investment.pdf")).toBeInTheDocument();
  expect(screen.getByTestId("broker-sources-result-details")).not.toHaveAttribute("open");
  expect(screen.getByText("✓ 10 из 10 совпали")).not.toBeVisible();
  await openResultDetails();
  expect(screen.getByText("✓ 10 из 10 совпали")).toBeInTheDocument();
  fireEvent.click(within(files).getByRole("button", { name: /Удалить файл/ }));
  const dialog = await screen.findByRole("alertdialog", {
    name: "Удалить сохранённый файл?",
  });
  expect(
    within(dialog).getByText(/Денежные записи, позиции и сделки не изменятся/),
  ).toBeInTheDocument();
  fireEvent.click(within(dialog).getByRole("button", { name: "Удалить файл" }));
  await waitFor(() => expect(api.deleteFile).toHaveBeenCalledWith(12, report));
});

it("deletes an unapplied XML source through the safe source journal", async () => {
  const item = { ...source("first.xml"), filename: "first.xml", deletable: true };
  api.read.mockResolvedValue(state([item]));
  mount();
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  await within(files).findByText("first.xml");
  fireEvent.click(within(files).getByRole("button", { name: /Удалить файл/ }));
  const dialog = await screen.findByRole("alertdialog", { name: "Удалить сохранённый файл?" });
  expect(
    within(dialog).getByText(/только неизменённые факты, принадлежащие исключительно этой выписке/),
  ).toBeInTheDocument();
  fireEvent.click(within(dialog).getByRole("button", { name: "Удалить файл" }));
  await waitFor(() => expect(api.deleteFile).toHaveBeenCalledWith(12, item));
});

it("restores the verified PDF summary from saved state after a reload", async () => {
  api.read.mockResolvedValue(
    state([
      {
        ...source("investment-sha", null),
        kind: "investment_pdf",
        filename: "investment.pdf",
        row_count: 10,
        accepted_count: 10,
        xml_count: 10,
        xml_linked_count: 10,
        proof_state: "current",
      },
    ]),
  );
  mount();
  const details = await screen.findByTestId("broker-sources-result-details");
  expect(details).not.toHaveAttribute("open");
  expect(screen.getByText("✓ 10 из 10 совпали")).not.toBeVisible();
  await openResultDetails();
  expect(await screen.findByText("✓ 10 из 10 совпали")).toBeInTheDocument();
  expect(screen.queryByText(/Это сверка, не денежная запись/)).not.toBeInTheDocument();
});

it("does not report a zero count before files have loaded", async () => {
  api.read.mockReturnValue(new Promise(() => {}));
  mount();
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(within(files).getByRole("heading", { name: "Загруженные файлы" })).toBeVisible();
  expect(within(files).getByText(/Загружаем файлы/)).toBeVisible();
});

it("shows a retryable file-read error without reporting zero files", async () => {
  const saved = { ...source("retry.xml"), filename: "retry.xml" };
  api.read.mockRejectedValue(new Error("synthetic GET failure"));
  const { client } = mount();

  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findByRole("alert")).toHaveTextContent(
    "Не удалось прочитать файлы месяца.",
  );
  expect(within(files).getByRole("button", { name: "Повторить" })).toBeVisible();
  expect(within(files).getByRole("heading", { name: "Загруженные файлы" })).toBeVisible();
  expect(within(files).queryByText(/0 файлов/)).toBeNull();

  const readsBeforeRetry = api.read.mock.calls.length;
  api.read.mockResolvedValue(state([saved]));
  fireEvent.click(within(files).getByRole("button", { name: "Повторить" }));
  expect(await within(files).findByText("retry.xml")).toBeVisible();
  expect(api.read.mock.calls.length).toBeGreaterThan(readsBeforeRetry);
});

it("marks a retained workflow result unknown after GET failure and rebuilds it after retry", async () => {
  const pendingOperation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 7 },
    description: "Купон",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "coupon",
    reason: "Нужна ручная проверка выплаты.",
    action: "review" as const,
  };
  const pendingSource = {
    ...source("retry.xml"),
    filename: "retry.xml",
    account_id: 41,
    operation_issues: [pendingOperation],
  };
  const acceptedSource = { ...pendingSource, operation_issues: [] };
  const pdf = {
    ...source("investment.pdf", null),
    kind: "investment_pdf" as const,
    filename: "investment.pdf",
    proof_state: "current" as const,
    row_count: 10,
    accepted_count: 10,
    xml_count: 10,
    xml_linked_count: 10,
  };
  const getFailure = new Error("synthetic source GET failure");
  api.read
    .mockResolvedValueOnce(state([pendingSource, pdf]))
    .mockRejectedValueOnce(getFailure)
    .mockRejectedValueOnce(getFailure)
    .mockRejectedValueOnce(getFailure)
    .mockResolvedValue(state([acceptedSource, pdf]));
  api.accounts.mockResolvedValue([
    { id: 41, name: "Synthetic account", status: "active", account_type: "brokerage" },
  ]);
  api.batches.mockResolvedValue([
    {
      contract_version: "broker_month_v1",
      reporting_month_id: month.id,
      request_id: "source-get-receipt",
      account_id: 41,
      import_id: 41,
      confirmation_digest: "confirmation",
      status: "draft",
      bookkeeping_ready: true,
      exceptions: [],
      accepted: {
        document: { document_sha256: "retry.xml" },
        position_ids: [1],
        cash_id: 1,
        trade_ids: [],
        source_digest: "source",
        projection_digest: "projection",
      },
    },
  ]);
  api.flows.mockResolvedValue([]);
  const { client } = mount();

  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  await within(files).findByText("retry.xml");
  await openResultDetails();
  const details = screen.getByTestId("broker-sources-result-details");
  expect(within(details).getByRole("region", { name: "Сверка выплат" })).toHaveTextContent(
    "ещё ждут решения ниже: 1",
  );
  expect(within(details).getByRole("row", { name: /Выплаты/ })).toHaveTextContent("Нужна проверка");

  await act(async () => {
    await client.refetchQueries({ queryKey: ["broker-sources", month.id] });
  });
  expect(api.read).toHaveBeenCalledTimes(4);
  expect(await screen.findByText("Список выписок не подтверждён", { exact: true })).toBeVisible();
  expect(details.querySelector(":scope > summary")).toHaveTextContent("Данные не обновлены");
  expect(within(details).getByRole("status")).toHaveTextContent(
    "Показан последний доступный результат",
  );
  expect(within(details).getByRole("row", { name: /Выплаты/ })).toHaveTextContent("Нужна проверка");
  expect(within(details).queryByRole("region", { name: "Сверка выплат" })).toBeNull();

  fireEvent.click(within(files).getByRole("button", { name: "Повторить" }));
  await within(files).findByText("Принят");
  await waitFor(() =>
    expect(
      screen.getByTestId("broker-sources-result-details").querySelector(":scope > summary"),
    ).not.toHaveTextContent("Данные не обновлены"),
  );
  await waitFor(() =>
    expect(within(details).getByRole("row", { name: /Выплаты/ })).toHaveTextContent("0"),
  );
  expect(within(details).getByRole("region", { name: "Сверка выплат" })).toHaveTextContent(
    "✓ 10 из 10 совпали",
  );
});

it("refreshes one confirmed account's issues while retaining another account in the summary", async () => {
  const operations = Array.from({ length: 3 }, (_, ordinal) => ({
    occurrence: { import_id: 41, section: "money" as const, ordinal },
    description: `Account 41 operation ${ordinal + 1}`,
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "unknown",
    reason: "Нужна проверка.",
    action: "review" as const,
  }));
  const fileName = "confirmed.xml";
  const otherFileName = "other-account.xml";
  const otherOperation = {
    ...operations[0],
    occurrence: { ...operations[0].occurrence, import_id: 42 },
    description: "Account 42 operation",
    account_id: 42,
  };
  const saved = {
    ...source(fileName, 4),
    filename: fileName,
    account_id: 41,
    state: "needs_decision" as const,
    operation_issues: operations,
  };
  const otherSaved = {
    ...source(otherFileName, 5),
    filename: otherFileName,
    account_id: 42,
    state: "needs_decision" as const,
    operation_issues: [otherOperation],
  };
  const afterAcceptance = { ...saved, operation_issues: [operations[2]] };
  api.read.mockResolvedValue(state([saved, otherSaved]));
  api.accounts.mockResolvedValue([
    { id: 41, name: "Synthetic account", status: "active", account_type: "brokerage" },
    { id: 42, name: "Synthetic second account", status: "active", account_type: "brokerage" },
  ]);
  api.batches.mockResolvedValue([
    ...[saved, otherSaved].map((item, index) => ({
      contract_version: "broker_month_v1",
      reporting_month_id: month.id,
      request_id: `confirmed-receipt-${index}`,
      account_id: item.account_id,
      import_id: item.account_id,
      confirmation_digest: "confirmation",
      status: "draft",
      bookkeeping_ready: false,
      exceptions: [],
      accepted: {
        document: { document_sha256: item.document_sha256 },
        position_ids: [1],
        cash_id: 1,
        trade_ids: [],
        source_digest: "source",
        projection_digest: "projection",
      },
    })),
  ]);
  const { client } = mount();

  const decisions = await screen.findByRole("region", { name: "Требуется решение" });
  await waitFor(() => expect(within(decisions).getAllByRole("listitem")).toHaveLength(4));
  expect(screen.getByText(fileName)).toBeVisible();
  expect(screen.getByText(otherFileName)).toBeVisible();

  await openResultDetails();
  const result = screen.getByTestId("broker-sources-result-details");
  expect(result).toHaveTextContent("Счета: 2");
  api.read.mockResolvedValue(state([afterAcceptance, otherSaved]));
  await act(async () => {
    await client.invalidateQueries({ queryKey: ["broker-sources", month.id] });
  });

  await waitFor(() => expect(within(decisions).getAllByRole("listitem")).toHaveLength(2));
  expect(within(decisions).getByText("Account 41 operation 3")).toBeVisible();
  expect(within(decisions).getByText("Account 42 operation")).toBeVisible();
  expect(screen.getByText(fileName)).toBeVisible();
  expect(screen.getByText(otherFileName)).toBeVisible();
  expect(result).toHaveTextContent("Счета: 2");
  expect(within(result).getByText("Synthetic second account")).toBeVisible();
  expect(api.upload).not.toHaveBeenCalled();
});

it("keeps the month review inside the collapsed manual details", () => {
  mount(false, <button type="button">Сохранить данные месяца</button>);
  const action = screen.getByRole("button", { name: "Сохранить данные месяца" });
  const details = screen.getByTestId("broker-sources-technical-details");
  expect(action.closest("details")).toBe(details);
  expect(details).not.toHaveAttribute("open");
});

it("keeps stored review tables collapsed below files and pending decisions", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 7 },
    description: "Пополнение",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "external_deposit",
    reason: "Сопоставь пополнение с внешним источником средств.",
    action: "review" as const,
  };
  const xml = {
    ...source("first.xml", 1),
    filename: "first.xml",
    state: "needs_decision" as const,
    operation_issues: [operation],
  };
  const otherXml = {
    ...source("second.xml", 2),
    filename: "second.xml",
    state: "financial_data_accepted" as const,
  };
  const pdf = {
    ...source("investment.pdf", null),
    kind: "investment_pdf" as const,
    filename: "investment.pdf",
    proof_state: "current" as const,
    row_count: 3,
    accepted_count: 2,
    xml_count: 3,
    xml_linked_count: 2,
  };
  api.read.mockResolvedValue(state([xml, otherXml, pdf]));
  const { onReview } = mount(
    false,
    <div id="month-source-review" tabIndex={-1}>
      <table aria-label="Сохранённые денежные операции и доказательства покупки" />
    </div>,
    undefined,
    undefined,
    <section aria-label="Источники месяца">
      <h3>Сохранённые источники месяца</h3>
    </section>,
  );

  expect(await screen.findByText("Нужно решение: 1")).toBeVisible();
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(within(files).getByRole("heading", { name: "Загруженные файлы · 3" })).toBeVisible();
  expect(within(files).getAllByRole("row")).toHaveLength(4);
  expect(within(files).getByText(/PDF 2\/3 · XML 2\/3 выплат связаны/)).toBeVisible();
  expect(screen.getByRole("region", { name: "Требуется решение" })).toBeVisible();
  const technical = screen.getByTestId("broker-sources-technical-details");
  const summary = within(technical).getByText("Ручной разбор и технические детали");
  expect(technical).not.toHaveAttribute("open");
  const savedMoney = screen.getByRole("table", {
    name: "Сохранённые денежные операции и доказательства покупки",
  });
  expect(savedMoney.closest("details")).toBe(technical);
  expect(savedMoney).not.toBeVisible();
  expect(screen.getByRole("heading", { name: "Сохранённые источники месяца" })).not.toBeVisible();
  expect(screen.getByTestId("broker-sources-result-details")).not.toHaveAttribute("open");

  fireEvent.click(
    within(screen.getByRole("region", { name: "Требуется решение" })).getByRole("button", {
      name: "Разобрать вручную",
    }),
  );
  expect(onReview).toHaveBeenCalledWith(1, true);
  expect(technical).toHaveAttribute("open");
  await waitFor(() =>
    expect(document.activeElement).toBe(document.getElementById("month-source-review")),
  );
  expect(summary).toBeVisible();
});

it("shows closed files read-only with the review details still collapsed", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 7 },
    description: "Пополнение",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "external_deposit",
    reason: "Сопоставь пополнение с внешним источником средств.",
    action: "accept" as const,
  };
  api.read.mockResolvedValue(
    state([
      {
        ...source("closed.xml", 1),
        filename: "closed.xml",
        state: "needs_decision",
        operation_issues: [operation],
      },
    ]),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <BrokerSourcesIntake
        month={{ ...month, status: "closed" }}
        onSaved={vi.fn()}
        onReview={vi.fn()}
      />
    </QueryClientProvider>,
  );

  expect(await screen.findByText("Нужно решение: 1")).toBeVisible();
  expect(screen.getByRole("status")).toHaveTextContent("Месяц закрыт · только просмотр");
  const files = screen.getByRole("region", { name: "Файлы месяца" });
  expect(within(files).getByText("closed.xml")).toBeVisible();
  expect(within(files).queryByRole("button", { name: /Удалить файл/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Загрузить файлы/ })).not.toBeInTheDocument();
  expect(screen.getByTestId("broker-sources-technical-details")).not.toHaveAttribute("open");
  expect(screen.getByRole("button", { name: "Записать из выписки" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Не принимать" })).toBeDisabled();
});

it("shows a short no-files message for an empty closed month", async () => {
  api.read.mockResolvedValue(state());
  mount(true);

  expect(await screen.findByText("Выписки за этот месяц не загружены")).toBeVisible();
  expect(screen.queryByRole("region", { name: "Файлы месяца" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Загрузить файлы/ })).not.toBeInTheDocument();
});

it("drops XML and PDF together, keeps successful siblings and retries only the PDF", async () => {
  const first = source("first.xml", 1);
  const second = source("second.xml", 2);
  const pdf = source("income.pdf", null);
  mount();
  expect(await screen.findByText("Пока ничего не загружено")).toBeVisible();
  expect(screen.queryByRole("region", { name: "Файлы месяца" })).not.toBeInTheDocument();
  expect(screen.getAllByLabelText("Загрузить файлы")).toHaveLength(1);
  api.read.mockResolvedValue(state([first, second]));
  api.upload.mockResolvedValueOnce({
    ...state([first, second]),
    results: [
      { index: 0, item: first, error: null },
      { index: 1, item: second, error: null },
      { index: 2, item: null, error: { code: "synthetic", message: "Не удалось прочитать PDF." } },
    ],
  });
  const files = [
    new File(["a"], "first.xml"),
    new File(["b"], "second.xml"),
    new File(["c"], "income.pdf"),
  ];
  fireEvent.drop(screen.getByRole("button", { name: /Загрузить файлы/ }), {
    dataTransfer: { files },
  });
  await screen.findByText(/Не удалось прочитать PDF/);
  expect(api.upload.mock.calls[0][1]).toEqual(files);
  api.read.mockResolvedValue(state([first, second, pdf]));
  api.upload.mockResolvedValueOnce({
    ...state([first, second, pdf]),
    results: [{ index: 0, item: pdf, error: null, duplicate: false }],
  });
  fireEvent.click(screen.getByRole("button", { name: "Повторить проблемные файлы" }));
  fireEvent.click(screen.getByText("Ручной разбор и технические детали"));
  await screen.findByRole("button", { name: "Проверить выплаты" });
  expect(api.upload.mock.calls[1][1]).toEqual([files[2]]);
  expect(api.upload.mock.calls[1][2]).toEqual(api.upload.mock.calls[0][2]);
  expect(screen.queryByText("synthetic")).not.toBeInTheDocument();
});

it("returns one result after selecting two XML originals and one investment PDF", async () => {
  const first = { ...source("first.xml", 1), filename: "first.xml" };
  const second = { ...source("second.xml", 2), filename: "second.xml" };
  const files = [
    new File(["a"], "first.xml"),
    new File(["b"], "second.xml"),
    new File(["c"], "investment.pdf"),
  ];
  api.read.mockResolvedValue(state([first, second]));
  api.upload.mockResolvedValue({
    ...state([first, second]),
    results: [
      { index: 0, item: first, error: null },
      { index: 1, item: second, error: null },
      {
        index: 2,
        item: null,
        error: {
          code: "broker_source_investment_pdf",
          message: "Инвестиционный отчёт готов к сверке выплат.",
        },
      },
    ],
  });
  api.workflow.mockResolvedValue({
    status: "success",
    title: "Выписки успешно обработаны",
    summary: "3/3 файлов получили проверенный финансовый результат.",
    files: files.map((file) => ({
      name: file.name,
      status: "processed",
      summary: "Сохранено и независимо перечитано.",
    })),
  });
  mount();
  await screen.findByLabelText("Загрузить файлы");
  fireEvent.drop(screen.getByRole("button", { name: /Загрузить файлы/ }), {
    dataTransfer: { files },
  });
  await screen.findByRole("region", { name: "Файлы месяца" });
  const filesRegion = screen.getByRole("region", { name: "Файлы месяца" });
  expect(within(filesRegion).getByText("first.xml")).toBeVisible();
  expect(within(filesRegion).getByText("second.xml")).toBeVisible();
  expect(api.upload).toHaveBeenCalledTimes(1);
  expect(api.upload.mock.calls[0][1]).toEqual(files);
  await waitFor(() => expect(api.workflow).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole("button", { name: "Сохранить данные месяца" })).not.toBeInTheDocument();
});

it("uses post-write source issues for the row and recomputed workflow projection", async () => {
  const file = new File(["xml"], "statement.xml");
  const saved = { ...source("statement.xml", 1), filename: file.name, account_id: 41 };
  const remainingOperation = {
    occurrence: { import_id: 81, section: "money" as const, ordinal: 3 },
    description: "Купон",
    account_id: 41,
    date: "2030-01-12",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "coupon",
    reason: "Операция требует решения.",
    action: "review" as const,
  };
  const refreshed = { ...saved, operation_issues: [remainingOperation] };
  api.batches.mockResolvedValue([
    {
      contract_version: "broker_month_v1",
      reporting_month_id: month.id,
      request_id: "accepted-receipt",
      account_id: 41,
      import_id: saved.intake_id,
      confirmation_digest: "digest",
      status: "draft",
      bookkeeping_ready: true,
      exceptions: [],
      accepted: {
        document: { document_sha256: saved.document_sha256 },
        position_ids: [1, 2, 3],
        cash_id: 1,
        trade_ids: [4, 5],
        source_digest: "source",
        projection_digest: "projection",
      },
    },
  ]);
  let reads = 0;
  api.read.mockImplementation(async () => {
    reads += 1;
    if (reads === 1) return state();
    return state([reads === 2 ? saved : refreshed]);
  });
  mount();
  await screen.findByText("Пока ничего не загружено");
  api.upload.mockResolvedValue({
    ...state([saved]),
    results: [{ index: 0, item: saved, error: null }],
  });
  api.workflow.mockResolvedValue({
    status: "success",
    title: "Выписки успешно обработаны",
    summary: "1/1 файлов получили проверенный финансовый результат.",
    files: [
      {
        name: file.name,
        status: "processed",
        summary: "Проверено.",
        intakeId: saved.intake_id ?? undefined,
        accountId: 41,
        accountName: "Synthetic account",
        positions: 3,
        trades: 2,
        endingCash: "1200.00",
        payouts: "4 записано",
        payoutsStatus: "ready",
        fundingTransferStatus: "none",
      },
    ],
  });
  api.intake.mockResolvedValue({ id: 1, document_sha256: "statement.xml", head_seq: 1 });
  fireEvent.drop(screen.getByRole("button", { name: /Загрузить файлы/ }), {
    dataTransfer: { files: [file] },
  });

  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findByText(/к решению: 1 выплата/)).toBeVisible();
  await openResultDetails();
  expect(
    within(screen.getByTestId("broker-sources-result-details")).getByRole("row", {
      name: /Выплаты/,
    }),
  ).toHaveTextContent("Нужна проверка");
});

it("shows partial XML facts without repeating the confirmed readback", async () => {
  const file = new File(["a"], "first.xml");
  const saved = { ...source("first.xml"), filename: file.name };
  api.read.mockResolvedValue(state([saved]));
  api.batches.mockResolvedValue([
    {
      contract_version: "broker_month_v1",
      reporting_month_id: month.id,
      request_id: "accepted-first",
      account_id: 41,
      import_id: saved.intake_id,
      confirmation_digest: "first-confirmation",
      status: "draft",
      bookkeeping_ready: true,
      exceptions: [],
      accepted: {
        document: { document_sha256: saved.document_sha256 },
        position_ids: [1, 2, 3],
        cash_id: 1,
        trade_ids: [4, 5],
        source_digest: "first-source",
        projection_digest: "first-projection",
      },
    },
  ]);
  api.upload.mockResolvedValue({
    ...state([saved]),
    results: [{ index: 0, item: saved, error: null }],
  });
  api.workflow.mockResolvedValue({
    status: "unconfirmed",
    title: "Результат записи не подтверждён",
    summary:
      "0/1 файлов получили проверенный финансовый результат; 1 результат записи не подтверждён чтением.",
    files: [
      {
        name: file.name,
        status: "unconfirmed",
        summary: "Позиции, остаток и сделки XML записаны и перечитаны.",
        confirmed: ["Позиции, остаток и сделки XML"],
        unconfirmed: "Money",
      },
    ],
  });
  mount();
  await screen.findByLabelText("Загрузить файлы");
  fireEvent.change(screen.getByLabelText("Загрузить файлы"), {
    target: { files: [file] },
  });

  const files = screen.getByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findByText("first.xml")).toBeVisible();
  expect(
    await within(files).findByText("Позиции, остаток и сделки XML записаны и перечитаны."),
  ).toBeVisible();
  expect(
    screen.queryByText(/файлов получили проверенный финансовый результат/),
  ).not.toBeInTheDocument();
  expect(screen.getByRole("region", { name: "Файлы месяца" })).toBeVisible();
});

it("preserves accepted XML facts and shows unavailable payouts after the post-write source GET fails", async () => {
  const file = new File(["xml"], "accepted.xml");
  const saved = { ...source("accepted.xml", 1), filename: file.name, account_id: 41 };
  const failure = new Error("synthetic post-write source GET failure");
  let reads = 0;
  api.read.mockImplementation(async () => {
    reads += 1;
    if (reads <= 2) return state([saved]);
    throw failure;
  });
  api.workflow.mockResolvedValue({
    status: "success",
    title: "Выписки успешно обработаны",
    summary: "1/1 файлов получили проверенный финансовый результат.",
    files: [
      {
        name: file.name,
        status: "processed",
        summary: "Проверено.",
        intakeId: saved.intake_id ?? undefined,
        accountId: 41,
        accountName: "Synthetic account",
        positions: 3,
        trades: 2,
        endingCash: "1200.00",
        payouts: "0",
        payoutsStatus: "ready",
        fundingTransferStatus: "none",
      },
    ],
  });
  api.intake.mockResolvedValue({ id: 1, document_sha256: "accepted.xml", head_seq: 1 });
  mount();
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  await within(files).findByText("accepted.xml");
  api.upload.mockResolvedValue({
    ...state([saved]),
    results: [{ index: 0, item: saved, error: null }],
  });
  fireEvent.change(screen.getByLabelText("Загрузить файлы"), { target: { files: [file] } });

  expect(await within(files).findByText(/актуальность операций/)).toBeVisible();
  await openResultDetails();
  const details = screen.getByTestId("broker-sources-result-details");
  expect(details.querySelector(":scope > summary")).toHaveTextContent("Данные не обновлены");
  expect(within(details).getByRole("row", { name: /Позиций/ })).toHaveTextContent("3");
  expect(within(details).getByRole("row", { name: /Сделок/ })).toHaveTextContent("2");
  expect(within(details).getByRole("row", { name: /Остаток/ })).not.toHaveTextContent(
    "Не подтверждён",
  );
  const payouts = within(details).getByRole("row", { name: /Выплаты/ });
  expect(payouts).toHaveTextContent("Нет данных");
  expect(payouts).not.toHaveTextContent("0");
  expect(payouts).not.toHaveTextContent("записано");
});

it("keeps a current-attempt XML row unconfirmed when the invalidated GET omits it", async () => {
  const file = new File(["xml"], "expected.xml");
  const saved = { ...source(file.name, 1), filename: file.name, account_id: 41 };
  const other = { ...source("other.pdf", null), filename: "other.pdf" };
  let reads = 0;
  api.read.mockImplementation(async () => {
    reads += 1;
    if (reads === 1) return state();
    if (reads === 2 || reads === 3) return state([saved]);
    return state([other]);
  });
  api.identity.mockResolvedValue({
    document_sha256: saved.document_sha256,
    filename_digest: saved.filename_digest,
  });
  api.intake.mockResolvedValue({
    id: saved.intake_id,
    document_sha256: saved.document_sha256,
    head_seq: saved.head_seq,
  });
  api.upload.mockResolvedValue({
    ...state([saved]),
    results: [{ index: 0, item: saved, error: null }],
  });
  api.workflow.mockResolvedValue({
    status: "success",
    title: "Выписки успешно обработаны",
    summary: "1/1 файлов получили проверенный финансовый результат.",
    files: [
      {
        name: file.name,
        status: "processed",
        summary: "Проверено.",
        sourceKind: "mybroker_xml",
        uploadIndex: 0,
        intakeId: saved.intake_id ?? undefined,
        documentSha256: saved.document_sha256,
        filenameDigest: saved.filename_digest,
        accountId: 41,
        accountName: "Synthetic account",
        positions: 3,
        trades: 2,
        endingCash: "1200.00",
        payouts: "0",
        payoutsStatus: "ready",
      },
    ],
  });
  const { client } = mount();
  fireEvent.change(await screen.findByLabelText("Загрузить файлы"), { target: { files: [file] } });

  const attention = await screen.findByRole("region", { name: "Последняя загрузка" });
  expect(within(attention).getByText(/ожидаемая XML-выписка отсутствует/i)).toBeVisible();
  expect(screen.getByText(/Нужно проверить:/)).toBeVisible();
  expect(reads).toBe(4);

  api.read.mockResolvedValue(state([{ ...saved, state: "file_saved" as const }]));
  await act(async () => {
    await client.refetchQueries({ queryKey: ["broker-sources", month.id] });
  });
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findByText(file.name)).toBeVisible();
  await waitFor(() => expect(screen.queryByText(/XML-выписка отсутствует/)).toBeNull());
  expect(within(files).getByText(/Оригинал сохранён/)).toBeVisible();
  expect(within(files).queryByText("Принят")).toBeNull();
});

it("clears source staleness on a real same-millisecond invalidate refetch", async () => {
  const file = new File(["xml"], "timestamp-race.xml");
  const saved = { ...source(file.name, 1), filename: file.name, account_id: 41 };
  let reads = 0;
  let finishRecovery!: (value: BrokerSources) => void;
  vi.spyOn(Date, "now").mockReturnValue(123456);
  api.read.mockImplementation(async () => {
    reads += 1;
    if (reads <= 2) return state([saved]);
    if (reads === 3) throw new Error("synthetic post-write source GET failure");
    return new Promise<BrokerSources>((resolve) => {
      finishRecovery = resolve;
    });
  });
  api.workflow.mockResolvedValue({
    status: "success",
    title: "Выписки успешно обработаны",
    summary: "1/1 файлов получили проверенный финансовый результат.",
    files: [
      {
        name: file.name,
        status: "processed",
        summary: "Проверено.",
        uploadIndex: 0,
        intakeId: 1,
        documentSha256: saved.document_sha256,
        filenameDigest: saved.filename_digest,
        accountId: 41,
        accountName: "Synthetic account",
        positions: 3,
        trades: 2,
        endingCash: "1200.00",
        payouts: "0",
        payoutsStatus: "ready",
        fundingTransferStatus: "none",
      },
    ],
  });
  const { client } = mount();
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  await within(files).findByText(file.name);

  await act(async () => {
    client.setQueryData(["broker-sources", month.id], state([saved]));
  });
  expect(client.getQueryState(["broker-sources", month.id])?.dataUpdatedAt).toBe(123456);
  api.upload.mockResolvedValue({
    ...state([saved]),
    results: [{ index: 0, item: saved, error: null }],
  });
  api.intake.mockResolvedValue({ id: 1, document_sha256: saved.document_sha256, head_seq: 1 });
  fireEvent.change(screen.getByLabelText("Загрузить файлы"), {
    target: { files: [file] },
  });

  expect(await within(files).findByText(/актуальность операций/)).toBeVisible();
  await waitFor(() => expect(reads).toBe(4));
  expect(client.getQueryState(["broker-sources", month.id])?.fetchStatus).toBe("fetching");
  await openResultDetails();
  const details = screen.getByTestId("broker-sources-result-details");
  expect(details.querySelector(":scope > summary")).toHaveTextContent("Данные не обновлены");
  expect(within(details).getByRole("status")).toHaveTextContent(
    "Показан последний доступный результат",
  );
  await act(async () => finishRecovery(state([saved])));
  await waitFor(() =>
    expect(within(files).queryByRole("button", { name: "Повторить" })).not.toBeInTheDocument(),
  );
  expect(screen.queryByText(/Данные не обновлены/)).not.toBeInTheDocument();
  expect(client.getQueryState(["broker-sources", month.id])?.dataUpdatedAt).toBe(123456);
  expect(api.read).toHaveBeenCalledTimes(4);
});

it("keeps an unconfirmed Money write through a failed source read and successful recovery", async () => {
  const file = new File(["xml"], "money-unconfirmed.xml");
  const saved = { ...source(file.name, 1), filename: file.name, account_id: 41 };
  let reads = 0;
  let finishRecovery!: (value: BrokerSources) => void;
  api.read.mockImplementation(async () => {
    reads += 1;
    if (reads <= 2) return state([saved]);
    if (reads === 3) throw new Error("post-write source read failed");
    return new Promise<BrokerSources>((resolve) => {
      finishRecovery = resolve;
    });
  });
  api.workflow.mockResolvedValue({
    status: "unconfirmed",
    title: "Результат записи не подтверждён",
    summary:
      "0/1 файлов получили проверенный финансовый результат; 1 результат записи не подтвержден чтением.",
    files: [
      {
        name: file.name,
        status: "unconfirmed",
        unconfirmed: "Денежные операции",
        financialReadbackVerified: false,
        summary: "Денежные операции не подтверждены точным чтением.",
        uploadIndex: 0,
        intakeId: saved.intake_id ?? undefined,
        documentSha256: saved.document_sha256,
        filenameDigest: saved.filename_digest,
        accountId: 41,
        positions: 3,
        trades: 2,
        endingCash: "1200.00",
        payouts: "0",
        payoutsStatus: "ready",
      },
    ],
  });
  const { client } = mount();
  await screen.findByLabelText("Загрузить файлы");
  api.upload.mockResolvedValue({
    ...state([saved]),
    results: [{ index: 0, item: saved, error: null }],
  });
  api.intake.mockResolvedValue({ id: 1, document_sha256: saved.document_sha256, head_seq: 1 });
  fireEvent.change(screen.getByLabelText("Загрузить файлы"), { target: { files: [file] } });

  expect((await screen.findAllByText(/Данные не обновлены/)).length).toBeGreaterThan(0);
  const files = screen.getByRole("region", { name: "Файлы месяца" });
  expect(
    await within(files).findByText(/Денежные операции не подтверждены точным чтением/),
  ).toBeVisible();
  await waitFor(() => expect(api.read).toHaveBeenCalledTimes(4));
  await act(async () => finishRecovery(state([saved])));
  await waitFor(() => expect(screen.queryByText(/Данные не обновлены/)).not.toBeInTheDocument());
  expect(
    within(files).getByText(
      /Финансовая запись \(Денежные операции\) не подтверждена актуальным чтением/,
    ),
  ).toBeVisible();
  expect(api.workflow).toHaveBeenCalledTimes(1);
  expect(client.getQueryState(["broker-sources", month.id])?.status).toBe("success");
});

it.each(["automatic", "manual"])(
  "retains a rejected duplicate row after %s source-read recovery",
  async (mode) => {
    const xml = new File(["accepted bytes"], "same.xml");
    const duplicate = new File(["different bytes"], "same.xml");
    const saved = {
      ...source("same.xml", 1),
      document_sha256: "accepted bytes-sha",
      filename_digest: "same-name-digest",
      filename: "same.xml",
      account_id: 41,
    };
    api.identity.mockImplementation(async (file: File) => ({
      document_sha256: `${await file.text()}-sha`,
      filename_digest: "same-name-digest",
    }));
    api.intake.mockResolvedValue({ id: 1, document_sha256: saved.document_sha256, head_seq: 1 });
    let reads = 0;
    let finishRecovery!: (value: BrokerSources) => void;
    api.read.mockImplementation(async () => {
      reads += 1;
      if (reads <= 2) return state([saved]);
      if (reads === 3 || (mode === "manual" && reads <= 6))
        throw new Error("post-write source read failed");
      return new Promise<BrokerSources>((resolve) => {
        finishRecovery = resolve;
      });
    });
    api.upload.mockResolvedValue({
      ...state([saved]),
      results: [
        { index: 0, item: saved, error: null },
        {
          index: 1,
          item: null,
          error: {
            code: "source_intake_original_mismatch",
            message: "Другой оригинал с этим именем.",
          },
        },
      ],
    });
    mount();
    fireEvent.change(await screen.findByLabelText("Загрузить файлы"), {
      target: { files: [xml, duplicate] },
    });

    const attention = await screen.findByRole("region", { name: "Последняя загрузка" });
    expect(within(attention).getByText("Другой оригинал с этим именем.")).toBeVisible();
    expect(await screen.findByText(/Данные не обновлены/)).toBeVisible();
    if (mode === "manual") {
      await screen.findByText("Список выписок не подтверждён", {}, { timeout: 3000 });
      fireEvent.click(screen.getByRole("button", { name: "Повторить" }));
    }
    await waitFor(() => expect(api.read).toHaveBeenCalledTimes(mode === "manual" ? 7 : 4));
    await act(async () => finishRecovery(state([saved])));
    await waitFor(() => expect(screen.queryByText(/Данные не обновлены/)).not.toBeInTheDocument());
    expect(within(attention).getByText("Другой оригинал с этим именем.")).toBeVisible();
    expect(within(attention).getByText("Ошибка")).toBeVisible();
    expect(screen.getByRole("button", { name: "Повторить проблемные файлы" })).toBeEnabled();
    expect(api.upload).toHaveBeenCalledTimes(1);
  },
);

it("updates an existing result when a refreshed source gains review issues", async () => {
  const saved = {
    ...source("review-refresh.xml", 5),
    filename: "review-refresh.xml",
    account_id: 41,
  };
  const reviewed = {
    ...saved,
    state: "needs_decision" as const,
    review_issues: [{ code: "source_intake_receipt_authority_changed" }],
  };
  let reads = 0;
  api.read.mockImplementation(async () => {
    reads += 1;
    return state([reads === 1 ? saved : reviewed]);
  });
  api.accounts.mockResolvedValue([
    { id: 41, name: "Synthetic account", status: "active", account_type: "brokerage" },
  ]);
  api.batches.mockResolvedValue([
    {
      contract_version: "broker_month_v1",
      reporting_month_id: month.id,
      request_id: "receipt",
      account_id: 41,
      import_id: 5,
      confirmation_digest: "digest",
      status: "draft",
      bookkeeping_ready: true,
      exceptions: [],
      accepted: {
        document: { document_sha256: saved.document_sha256 },
        position_ids: [1, 2, 3],
        cash_id: 1,
        trade_ids: [4],
        source_digest: "source",
        projection_digest: "projection",
      },
    },
  ]);
  const { client } = mount();
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  await within(files).findByText("Финансовые данные выписки приняты.");

  await act(async () => {
    await client.refetchQueries({ queryKey: ["broker-sources", month.id] });
  });

  expect(await within(files).findByText(/замечания источника: 1/)).toBeVisible();
  expect(screen.getByText(/замечания источника: 1/)).toBeVisible();
});

it("marks an expected XML unconfirmed when the post-write read omits it", async () => {
  const file = new File(["xml"], "missing-after-write.xml");
  const saved = { ...source(file.name, 9), filename: file.name, account_id: 41 };
  let reads = 0;
  api.read.mockImplementation(async () => {
    reads += 1;
    if (reads === 1) return state();
    if (reads === 2) return state([saved]);
    return state();
  });
  api.upload.mockResolvedValue({
    ...state([saved]),
    results: [{ index: 0, item: saved, error: null }],
  });
  api.intake.mockResolvedValue({ id: 9, document_sha256: saved.document_sha256, head_seq: 1 });
  api.workflow.mockResolvedValue({
    status: "success",
    title: "Выписки успешно обработаны",
    summary: "1/1 файлов получили проверенный финансовый результат.",
    files: [
      {
        name: file.name,
        status: "processed",
        summary: "Проверено.",
        uploadIndex: 0,
        intakeId: 9,
        documentSha256: saved.document_sha256,
        filenameDigest: saved.filename_digest,
        accountId: 41,
        positions: 3,
        trades: 1,
        endingCash: "1200.00",
        payouts: "0",
        payoutsStatus: "ready",
      },
    ],
  });
  mount();
  fireEvent.change(await screen.findByLabelText("Загрузить файлы"), { target: { files: [file] } });

  const attention = await screen.findByRole("region", { name: "Последняя загрузка" });
  expect(within(attention).getByText(/отсутствует в повторном чтении источников/)).toBeVisible();
  expect(within(attention).getByText("Нужна проверка")).toBeVisible();
  expect(screen.queryByTestId("broker-sources-result-details")).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Результат" })).not.toBeInTheDocument();
  expect(screen.queryByText("1200.00")).not.toBeInTheDocument();
});

it("preserves an unapplied XML attempt summary across upload and source refresh", async () => {
  const file = new File(["xml"], "unapplied.xml");
  const saved = { ...source(file.name, 9), filename: file.name, state: "file_saved" as const };
  const attemptSummary = "Оригинал сохранён; точный идентификатор не определяет счёт однозначно.";
  const genericSummary = "Оригинал сохранён; финансовая запись для этой версии не подтверждена.";
  let reads = 0;
  api.read.mockImplementation(async () => {
    reads += 1;
    return reads === 1 ? state() : state([saved]);
  });
  api.upload.mockResolvedValue({
    ...state([saved]),
    results: [{ index: 0, item: saved, error: null }],
  });
  api.intake.mockResolvedValue({ id: 9, document_sha256: saved.document_sha256, head_seq: 1 });
  let resolveWorkflow!: (result: {
    status: "partial";
    title: string;
    summary: string;
    files: Array<{
      name: string;
      status: "partial";
      summary: string;
      uploadIndex: number;
      intakeId: number;
      documentSha256: string;
      filenameDigest: string;
    }>;
  }) => void;
  api.workflow.mockReturnValue(
    new Promise((resolve) => {
      resolveWorkflow = resolve;
    }),
  );
  mount();
  const input = await screen.findByLabelText("Загрузить файлы");
  await waitFor(() => expect(api.batches).toHaveBeenCalled());
  fireEvent.change(input, { target: { files: [file] } });

  await waitFor(() => expect(api.workflow).toHaveBeenCalledTimes(1));
  expect(screen.queryByText(genericSummary)).not.toBeInTheDocument();
  await act(async () => {
    resolveWorkflow({
      status: "partial",
      title: "Выписки обработаны частично",
      summary: "0/1 файлов получили проверенный финансовый результат.",
      files: [
        {
          name: file.name,
          status: "partial",
          summary: attemptSummary,
          uploadIndex: 0,
          intakeId: 9,
          documentSha256: saved.document_sha256,
          filenameDigest: saved.filename_digest,
        },
      ],
    });
  });

  expect(await screen.findByText(attemptSummary)).toBeVisible();
  await waitFor(() => expect(api.read).toHaveBeenCalledTimes(4));
  expect(screen.getByText(attemptSummary)).toBeVisible();
  expect(screen.queryByText(genericSummary)).not.toBeInTheDocument();
});

it("keeps an accepted account summary beside a newer unaccepted XML replacement", async () => {
  const accepted = {
    ...source("accepted-version.xml", 80),
    filename: "accepted-version.xml",
    account_id: 41,
    state: "financial_data_accepted" as const,
  };
  const replacement = {
    ...source("replacement-version.xml", 81),
    filename: "replacement-version.xml",
    account_id: 41,
    state: "file_saved" as const,
  };
  api.read.mockResolvedValue(state([accepted, replacement]));
  api.accounts.mockResolvedValue([
    { id: 41, name: "Synthetic account", status: "active", account_type: "brokerage" },
  ]);
  api.batches
    .mockResolvedValueOnce([
      {
        contract_version: "broker_month_v1",
        reporting_month_id: month.id,
        request_id: "accepted-receipt",
        account_id: 41,
        import_id: 80,
        confirmation_digest: "digest",
        status: "draft",
        bookkeeping_ready: true,
        exceptions: [],
        accepted: {
          document: { document_sha256: accepted.document_sha256 },
          position_ids: [1, 2, 3],
          cash_id: 1,
          trade_ids: [4, 5],
          source_digest: "source",
          projection_digest: "projection",
          cash_reconciliation: { statement_amount: "1200.00" },
        },
      },
    ])
    .mockResolvedValue([]);
  api.flows.mockResolvedValue([{ flow_type: "dividend" }]);
  const { client } = mount();

  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findByText("accepted-version.xml")).toBeVisible();
  expect(await within(files).findByText("replacement-version.xml")).toBeVisible();
  await openResultDetails();
  const details = screen.getByTestId("broker-sources-result-details");
  expect(within(details).getByText(/Счета: 1 · позиций: 3 · сделок: 2 · выплат: 1/)).toBeVisible();
  await waitFor(() => expect(api.flows).toHaveBeenCalledTimes(1));

  await act(async () => {
    await client.refetchQueries({ queryKey: ["broker-months", month.id] });
  });
  await waitFor(() => expect(api.batches).toHaveBeenCalledTimes(2));
  expect(api.flows).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.queryByTestId("broker-sources-result-details")).toBeNull());
  const acceptedRow = within(files).getByRole("row", { name: /accepted-version\.xml/ });
  expect(acceptedRow).toHaveTextContent(
    "Сохранённый XML не связан с принятой финансовой записью; финансовые показатели не подтверждены.",
  );
  expect(acceptedRow).not.toHaveTextContent("1200.00");
});

it("recovers a lost upload response through GET without replaying POST", async () => {
  mount();
  expect(await screen.findByText("Пока ничего не загружено")).toBeVisible();
  api.upload.mockRejectedValueOnce(new Error("lost ACK"));
  fireEvent.change(screen.getByLabelText("Загрузить файлы"), {
    target: { files: [new File(["a"], "first.xml")] },
  });
  await screen.findByText("Ответ загрузки не получен; проверь сохранённый результат.");
  api.read.mockResolvedValue(state([source("first.xml")]));
  fireEvent.click(screen.getByRole("button", { name: "Прочитать результат загрузки" }));
  await screen.findByText("Сохранённые файлы подтверждены.");
  expect(api.upload).toHaveBeenCalledTimes(1);
});

it("keeps non-actionable reviewer remarks out of the decision status after remount", async () => {
  api.read.mockResolvedValue(
    state([
      {
        ...source("first.xml"),
        state: "needs_decision",
        review_issues: [{ code: "source_intake_currency_conflict", name: "Synthetic bond" }],
      },
    ]),
  );
  const first = mount();
  await screen.findByText("Нужна проверка");
  expect(screen.queryByText("Требует проверки")).not.toBeInTheDocument();
  first.unmount();
  const second = mount();
  await screen.findByText("Нужна проверка");
  expect(screen.queryByText("Требует проверки")).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("Ручной разбор и технические детали"));
  fireEvent.click(screen.getByRole("button", { name: "Проверить и принять" }));
  expect(second.onReview).toHaveBeenCalledWith(1, true);
  expect(
    within(screen.getByRole("region", { name: "Файлы месяца" })).getByText("Нужна проверка"),
  ).toBeInTheDocument();
  expect(api.upload).not.toHaveBeenCalled();
});

it("requires the original PDF after reload and reuses it in the existing selected-row review", async () => {
  const pdf = source("income.pdf", null);
  api.read.mockResolvedValue(state([pdf]));
  mount();
  fireEvent.click(await screen.findByText("Ручной разбор и технические детали"));
  await screen.findByRole("button", { name: "Проверить выплаты" });
  fireEvent.click(screen.getByRole("button", { name: "Проверить выплаты" }));
  await screen.findByText(
    "Выбери исходный PDF в зоне загрузки, чтобы проверить и принять его выплаты.",
  );
  api.upload.mockResolvedValueOnce({
    ...state([pdf]),
    results: [{ index: 0, item: pdf, error: null, duplicate: true }],
  });
  fireEvent.change(screen.getByLabelText("Загрузить файлы"), {
    target: { files: [new File(["c"], "income.pdf")] },
  });
  await waitFor(() => expect(api.workflow).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole("button", { name: "Проверить выплаты" }));
  await screen.findByText("Разбор выбранного PDF: income.pdf");
  expect(screen.getAllByLabelText("Загрузить файлы")).toHaveLength(1);
});

it("does not offer uploading in a closed month", async () => {
  api.read.mockResolvedValue(state([{ ...source("first.xml"), state: "financial_data_accepted" }]));
  mount(true);
  await screen.findByText("Принят");
  expect(screen.queryByLabelText("Загрузить файлы")).not.toBeInTheDocument();
  await waitFor(() => expect(api.upload).not.toHaveBeenCalled());
});

it("keeps recognized structure information in details after remount without requesting confirmation", async () => {
  const saved = {
    ...source("first.xml"),
    state: "file_saved" as const,
    exceptions: ["4_Transfers_unsupported"],
    information_codes: ["4_Transfers_unsupported"],
    review_issues: [],
  };
  api.read.mockResolvedValue(state([saved]));
  const first = mount();
  await screen.findByText("Нужна проверка");
  first.unmount();
  mount();
  await screen.findByText("Нужна проверка");
  fireEvent.click(screen.getByText("Ручной разбор и технические детали"));
  expect(screen.getByRole("button", { name: "Проверить и принять" })).toBeEnabled();
  expect(screen.queryByText(/Нужен разбор файлов/)).not.toBeInTheDocument();
  expect(api.upload).not.toHaveBeenCalled();
  expect(screen.queryByText("4_Transfers_unsupported")).not.toBeInTheDocument();
});

it("keeps all closed-month file remarks under the details", async () => {
  const item = source("SYNTHETIC-CONTRACT");
  item.review_issues = Array.from({ length: 7 }, (_, index) => ({
    code: "source_intake_currency_conflict",
    name: `Synthetic instrument ${index}`,
    ordinal: index,
  }));
  api.read.mockResolvedValue(state([item]));
  mount(true);
  fireEvent.click(screen.getByText("Ручной разбор и технические детали"));
  const remarks = await screen.findByRole("region", { name: "Замечания к выпискам" });
  expect(within(remarks).getByRole("heading")).toHaveTextContent("Замечания к выпискам");
  expect(within(remarks).getAllByRole("listitem")).toHaveLength(7);
  expect(api.upload).not.toHaveBeenCalled();
});

it("accepts one saved operation directly, then hides it after an independent read", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 7 },
    description: "Пополнение",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "external_deposit",
    reason: "Запись ещё не подтверждена чтением денежных операций.",
    action: "accept" as const,
  };
  const item = { ...source("first.xml"), intake_id: 4, operation_issues: [operation] };
  api.read.mockResolvedValueOnce(state([item]));
  api.read.mockResolvedValue(
    state([{ ...item, operation_issues: [], state: "financial_data_accepted" }]),
  );
  api.acceptOperation.mockResolvedValue({ request_id: "money-v2" });
  const { onReview } = mount();
  expect(await screen.findByRole("region", { name: "Требуется решение" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Записать из выписки" }));
  const original = new File(["xml"], "first.xml");
  fireEvent.change(screen.getByLabelText("Загрузить файлы"), {
    target: { files: [original] },
  });
  await waitFor(() =>
    expect(api.acceptOperation).toHaveBeenCalledWith(12, item, operation, original, undefined),
  );
  await waitFor(() =>
    expect(screen.queryByRole("region", { name: "Требуется решение" })).not.toBeInTheDocument(),
  );
  expect(onReview).not.toHaveBeenCalled();
  expect(api.upload).not.toHaveBeenCalled();
});

it("keeps manual acceptance unconfirmed after a failed source GET and retries without another write", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 7 },
    description: "Купон",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "coupon",
    reason: "Нужна проверка выплаты.",
    action: "accept" as const,
  };
  const item = { ...source("first.xml", 4), account_id: 41, operation_issues: [operation] };
  const updated = { ...item, operation_issues: [], state: "financial_data_accepted" as const };
  let reads = 0;
  api.read.mockImplementation(async () => {
    reads += 1;
    if (reads === 1) return state([item]);
    if (reads === 2) throw new Error("manual source read failed");
    if (reads === 3) return state();
    return state([updated]);
  });
  api.acceptOperation.mockResolvedValue({ request_id: "money-accept" });
  mount();
  const decisions = await screen.findByRole("region", { name: "Требуется решение" });
  fireEvent.click(within(decisions).getByRole("button", { name: "Записать из выписки" }));
  fireEvent.change(screen.getByLabelText("Загрузить файлы"), {
    target: { files: [new File(["xml"], "first.xml")] },
  });

  expect(
    await screen.findByText(/Запись отправлена, но обновление источника не подтверждено чтением/),
  ).toBeVisible();
  const files = screen.getByRole("region", { name: "Файлы месяца" });
  expect(within(files).getByRole("button", { name: "Повторить" })).toBeVisible();
  expect(screen.getAllByText(/Данные не обновлены/).length).toBeGreaterThan(0);
  fireEvent.click(within(files).getByRole("button", { name: "Повторить" }));

  // The previous error already has a Retry button. Wait for the new, empty
  // snapshot before retrying so a click cannot join the still-pending GET.
  expect(await screen.findByText(/отсутствует в повторном чтении источников/)).toBeVisible();
  expect(api.read).toHaveBeenCalledTimes(3);
  expect(within(files).getByText(/Данные не обновлены/)).toBeVisible();
  fireEvent.click(within(files).getByRole("button", { name: "Повторить" }));

  await waitFor(() => expect(api.read).toHaveBeenCalledTimes(4));
  await waitFor(() => expect(screen.queryByText(/Данные не обновлены/)).not.toBeInTheDocument());
  expect(api.acceptOperation).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("region", { name: "Требуется решение" })).not.toBeInTheDocument();
});

it("keeps a completed funding confirmation readable after its source is missing and retries only the GET", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 9 },
    description: "Пополнение",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "external_deposit",
    reason: "Сопоставь пополнение с внешним источником средств.",
    action: "review" as const,
    narrative: "из внешнего счёта",
  };
  const item = { ...source("first.xml", 4), account_id: 41, operation_issues: [operation] };
  const updated = { ...item, operation_issues: [], state: "financial_data_accepted" as const };
  let reads = 0;
  api.read.mockImplementation(async () => {
    reads += 1;
    if (reads === 1) return state([item]);
    if (reads === 2) throw new Error("funding source read failed");
    return state([updated]);
  });
  api.accounts.mockResolvedValue([
    { id: 41, name: "Synthetic brokerage", status: "active", account_type: "brokerage" },
  ]);
  api.acceptFunding.mockResolvedValue({ status: "confirmation_required", review: {} });
  api.confirmFunding.mockResolvedValue({ request_id: "funding-confirmed" });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Записать как внешнее пополнение" }));
  fireEvent.change(screen.getByLabelText("Загрузить файлы"), {
    target: { files: [new File(["xml"], "first.xml")] },
  });
  const dialog = await screen.findByRole("alertdialog");
  fireEvent.click(within(dialog).getByRole("checkbox"));
  fireEvent.click(within(dialog).getByRole("button", { name: "Подтвердить и записать" }));

  expect(
    await screen.findByText(/Запись отправлена, но обновление источника не подтверждено чтением/),
  ).toBeVisible();
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  const files = screen.getByRole("region", { name: "Файлы месяца" });
  fireEvent.click(within(files).getByRole("button", { name: "Повторить" }));
  await waitFor(() => expect(api.read).toHaveBeenCalledTimes(3));
  await waitFor(() => expect(screen.queryByText(/Данные не обновлены/)).not.toBeInTheDocument());
  expect(api.confirmFunding).toHaveBeenCalledTimes(1);
  expect(api.acceptFunding).toHaveBeenCalledTimes(1);
});

it("keeps a declined decision pending when the post-write read omits its source", async () => {
  const operation = {
    occurrence: { import_id: 9, section: "money" as const, ordinal: 7 },
    description: "Спорная операция",
    account_id: 41,
    date: "2030-01-15",
    signed_amount: "1000.00",
    currency: "RUB",
    classification: "unknown",
    reason: "Не удалось однозначно определить тип операции.",
    action: "review" as const,
  };
  const item = { ...source("first.xml", 4), account_id: 41, operation_issues: [operation] };
  const resolved = {
    ...item,
    operation_issues: [],
    money_decisions: [{ ordinal: 7, classification: "unknown", status: "confirmed" as const }],
  };
  api.intake.mockResolvedValue({
    id: 4,
    document_sha256: "first.xml",
    head_seq: 1,
    money_classifications: [
      { source_reference: `money:4:money:7:${"a".repeat(64)}`, classification: "unknown" },
    ],
  });
  let reads = 0;
  api.read.mockImplementation(async () => {
    reads += 1;
    if (reads === 1) return state([item]);
    if (reads === 2) return state();
    return state([resolved]);
  });
  mount();
  const decisions = await screen.findByRole("region", { name: "Требуется решение" });
  fireEvent.click(within(decisions).getByRole("button", { name: "Не принимать" }));

  expect(
    await screen.findByText(/ожидаемый источник отсутствует в повторном чтении/),
  ).toBeVisible();
  expect(screen.getAllByText(/Данные не обновлены/).length).toBeGreaterThan(0);
  const files = screen.getByRole("region", { name: "Файлы месяца" });
  fireEvent.click(within(files).getByRole("button", { name: "Повторить" }));
  await waitFor(() => expect(api.read).toHaveBeenCalledTimes(3));
  await waitFor(() => expect(screen.queryByText(/Данные не обновлены/)).not.toBeInTheDocument());
  expect(api.decline).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("region", { name: "Требуется решение" })).not.toBeInTheDocument();
});

it.each([
  { count: 1, expected: "1 выплата ждёт решения ниже" },
  { count: 11, expected: "11 выплат ждут решения ниже" },
  { count: 21, expected: "21 выплата ждёт решения ниже" },
  { count: 22, expected: "22 выплаты ждут решения ниже" },
])("uses Russian agreement for $count pending payout decisions", async ({ count, expected }) => {
  const operationIssues = Array.from({ length: count }, (_, ordinal) => ({
    occurrence: { import_id: 1, section: "money" as const, ordinal },
    description: "Выплата купона",
    account_id: 1,
    date: "2030-01-15",
    signed_amount: "100.00",
    currency: "RUB",
    classification: "coupon",
    reason: "Требуется решение.",
    action: "accept" as const,
  }));
  const xml = { ...source("payouts.xml"), operation_issues: operationIssues };
  const pdf = {
    ...source("investment.pdf", null),
    filename: "investment.pdf",
    kind: "investment_pdf" as const,
    proof_state: "current" as const,
    row_count: count,
    accepted_count: count,
    xml_count: count,
    xml_linked_count: 0,
  };
  api.read.mockResolvedValue(state([xml, pdf]));

  mount();

  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(
    await within(files).findByText(
      `PDF ${count}/${count} · XML 0/${count} выплат связаны · ${expected}`,
    ),
  ).toBeVisible();
});

it("shortens the file summary when a payout needs review", async () => {
  const operation = {
    occurrence: { import_id: 4, section: "money" as const, ordinal: 0 },
    description: "Выплата купона",
    account_id: 41,
    date: "2030-01-15",
    signed_amount: "100.00",
    currency: "RUB",
    classification: "coupon",
    reason: "Требуется решение.",
    action: "accept" as const,
  };
  const item = {
    ...source("pending.xml", 4),
    filename: "pending.xml",
    operation_issues: [operation],
  };
  api.read.mockResolvedValue(state([item]));
  api.batches.mockResolvedValue([
    {
      contract_version: "broker_month_v1",
      reporting_month_id: month.id,
      request_id: "pending-request",
      account_id: 41,
      import_id: 4,
      confirmation_digest: "pending-confirmation",
      status: "draft",
      bookkeeping_ready: false,
      exceptions: [],
      accepted: {
        document: { document_sha256: "pending.xml" },
        position_ids: [1],
        trade_ids: [],
        cash_id: 3,
        source_digest: "pending-source",
        projection_digest: "pending-projection",
      },
    },
  ]);

  mount();

  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  await within(files).findByText(/к решению: 1 выплата/u);
  const row = within(files).getByRole("row", { name: /pending\.xml/u });
  expect(row).toHaveTextContent("Нужна проверка");
  expect(row).toHaveTextContent("к решению: 1 выплата");
  expect(row).not.toHaveTextContent("выплаты Нужна проверка");
});

it("keeps non-payout unknown operations out of payouts and recovers the saved payout count", async () => {
  const operation = {
    occurrence: { import_id: 9, section: "money" as const, ordinal: 7 },
    description: "Пополнение",
    account_id: 41,
    date: "2030-01-15",
    signed_amount: "1000.00",
    currency: "RUB",
    classification: "unknown",
    reason: "Не удалось однозначно определить тип операции.",
    action: "review" as const,
  };
  const item = { ...source("first.xml", 4), operation_issues: [operation] };
  api.read.mockResolvedValue(state([item]));
  api.batches.mockResolvedValue([
    {
      contract_version: "broker_month_v1",
      reporting_month_id: month.id,
      request_id: "accepted-payout-count",
      account_id: 41,
      import_id: 4,
      confirmation_digest: "payout-confirmation",
      status: "draft",
      bookkeeping_ready: true,
      exceptions: [],
      accepted: {
        document: { document_sha256: item.document_sha256 },
        position_ids: [1],
        cash_id: 1,
        trade_ids: [],
        source_digest: "payout-source",
        projection_digest: "payout-projection",
      },
    },
  ]);
  api.upload.mockResolvedValue({ ...state([item]), results: [{ index: 0, item, error: null }] });
  api.intake.mockResolvedValue({
    id: 4,
    document_sha256: "first.xml",
    head_seq: 1,
    money_classifications: [
      { source_reference: `money:4:money:7:${"a".repeat(64)}`, classification: "unknown" },
    ],
  });
  api.workflow.mockResolvedValue({
    status: "partial",
    title: "",
    summary: "",
    files: [
      {
        name: "first.xml",
        intakeId: 4,
        accountId: 41,
        accountName: "Счёт",
        status: "partial",
        payouts: "2 записано",
        confirmedPayoutCount: 2,
        payoutsStatus: "needs_review",
        fundingTransferStatus: "none",
        operationIssues: [operation],
        summary: "",
      },
    ],
  });
  api.flows.mockResolvedValue([{ flow_type: "coupon" }, { flow_type: "dividend" }]);
  mount();
  fireEvent.change(await screen.findByLabelText("Загрузить файлы"), {
    target: { files: [new File(["xml"], "first.xml")] },
  });
  await openResultDetails();
  const result = await screen.findByRole("region", { name: "Результат" });
  const payouts = () =>
    within(within(result).getByRole("table")).getByRole("row", { name: /Выплаты/ });
  const funding = () =>
    within(within(result).getByRole("table")).getByRole("row", {
      name: /Пополнения и переводы/,
    });
  await within(payouts()).findByText("2 записано");
  expect(within(payouts()).queryByText("Нужна проверка")).not.toBeInTheDocument();
  expect(within(funding()).getByText("Нужна проверка")).toBeVisible();
  expect(api.flows).toHaveBeenCalledTimes(1);
  api.read.mockResolvedValue(state([{ ...item, operation_issues: [] }]));
  fireEvent.click(screen.getByRole("button", { name: "Не принимать" }));
  await waitFor(() =>
    expect(within(result).getByRole("row", { name: /Выплаты/ })).toHaveTextContent("2 записано"),
  );
});

it("opens technical details and scrolls to manual review for an unprepared deposit", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 7 },
    description: "Пополнение",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "external_deposit",
    reason: "Сопоставь пополнение с внешним источником средств.",
    action: "review" as const,
  };
  const item = { ...source("first.xml"), intake_id: 4, operation_issues: [operation] };
  api.read.mockResolvedValue(state([item]));
  const scrollIntoView = vi.fn();
  Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
    configurable: true,
    value: scrollIntoView,
  });
  const { onReview } = mount(false, <div id="month-source-review" tabIndex={-1} />);
  const decisions = await screen.findByRole("region", { name: "Требуется решение" });

  fireEvent.click(within(decisions).getByRole("button", { name: "Разобрать вручную" }));

  expect(onReview).toHaveBeenCalledWith(4, true);
  expect(screen.getByRole("button", { name: "Записать как внешнее пополнение" })).toBeVisible();
  expect(document.querySelector("details")).toHaveProperty("open", true);
  await waitFor(() =>
    expect(scrollIntoView).toHaveBeenCalledWith({ behavior: "smooth", block: "start" }),
  );
  expect(document.activeElement).toBe(document.getElementById("month-source-review"));
  expect(api.acceptOperation).not.toHaveBeenCalled();
});

it("preselects a unique held issuer match after reload and leaves payout recording explicit", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 7 },
    description: "Купон",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "coupon",
    reason: "Сначала сопоставь выплату с конкретной бумагой.",
    action: "instrument" as const,
    narrative: 'погашение купона 4B02-44-65045-D-001P (облигации ОАО "РЖД") д.ф.20.11.26',
    security_reg_number: "4B02-44-65045-D-001P",
    security_issuer: 'ОАО "РЖД"',
  };
  const item = { ...source("first.xml", 4), operation_issues: [operation] };
  const linkedOperation = { ...operation, action: "accept" as const };
  const updated = { ...item, operation_issues: [linkedOperation] };
  api.read.mockResolvedValueOnce(state([item]));
  api.read.mockResolvedValue(state([updated]));
  api.instruments.mockResolvedValue([
    {
      id: 7,
      name: 'ОАО "РЖД"',
      instrument_type: "bond",
      currency: "RUB",
      isin: "RU000A012345",
      is_active: true,
    },
    {
      id: 8,
      name: "Synthetic USD bond",
      instrument_type: "bond",
      currency: "USD",
      isin: "RU000A012346",
      is_active: true,
    },
  ]);
  api.positions.mockResolvedValue([{ instrument_id: 7 }]);
  api.linkInstrument.mockResolvedValue({
    ...state([updated]),
    linked: { reg_number: operation.security_reg_number, isin: "RU000A012345" },
  });

  mount();

  const decisions = await screen.findByRole("region", { name: "Требуется решение" });
  const select = await within(decisions).findByLabelText("Бумага для сопоставления");
  await waitFor(() => expect(select).toHaveValue("7"));
  expect(within(decisions).getByText("Предложено по счёту — подтверди")).toBeVisible();
  expect(within(select).queryByRole("option", { name: /Synthetic USD bond/ })).toBeNull();
  expect(api.linkInstrument).not.toHaveBeenCalled();
  expect(api.acceptOperation).not.toHaveBeenCalled();
  expect(within(decisions).getByRole("group", { name: "Облигации этого счёта" })).toBeVisible();
  fireEvent.click(within(decisions).getByRole("button", { name: "Привязать бумагу" }));

  await waitFor(() =>
    expect(api.linkInstrument).toHaveBeenCalledWith(12, {
      intake_id: 4,
      ordinal: 7,
      reg_number: "4B02-44-65045-D-001P",
      instrument_id: 7,
    }),
  );
  expect(await screen.findByText(/Связка бумаги сохранена/)).toBeVisible();
  expect(within(decisions).getByRole("button", { name: "Записать из выписки" })).toBeVisible();
  expect(api.acceptOperation).not.toHaveBeenCalled();
});

it("requires an exact payout-kind choice and never offers another instrument type", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 7 },
    description: "Купон",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "coupon",
    reason: "Сначала сопоставь выплату с конкретной бумагой.",
    action: "instrument" as const,
    security_reg_number: "4B02-44-65045-D-001P",
    security_issuer: 'ОАО "РЖД"',
  };
  api.read.mockResolvedValue(state([{ ...source("first.xml", 4), operation_issues: [operation] }]));
  api.instruments.mockResolvedValue([
    {
      id: 8,
      name: "Synthetic held stock",
      instrument_type: "stock",
      currency: "RUB",
      isin: "RU000A012346",
      is_active: true,
    },
  ]);
  api.positions.mockResolvedValue([{ instrument_id: 8 }]);
  mount();

  const decisions = await screen.findByRole("region", { name: "Требуется решение" });
  expect(
    await within(decisions).findByText("Нет активных облигаций с корректным ISIN."),
  ).toBeVisible();
  expect(within(decisions).queryByRole("combobox")).toBeNull();
  expect(within(decisions).queryByRole("group", { name: "Остальные бумаги каталога" })).toBeNull();
});
it("preselects a unique issuer match and links/records only after an explicit click", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 7 },
    description: "Купон",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "coupon",
    reason: "Сначала сопоставь выплату с конкретной бумагой.",
    action: "instrument" as const,
    narrative: 'погашение купона 4B02-44-65045-D-001P (облигации ОАО "РЖД") д.ф.20.11.26',
    security_reg_number: "4B02-44-65045-D-001P",
    security_issuer: 'ОАО "РЖД"',
  };
  const savedSource = {
    ...source("first.xml", 1),
    filename: "first.xml",
    operation_issues: [operation],
  };
  const acceptedOperation = { ...operation, action: "accept" as const };
  const linkedSource = { ...savedSource, operation_issues: [acceptedOperation] };
  const readbackSource = { ...savedSource, operation_issues: [] };
  let phase: "initial" | "saved" | "linked" | "accepted" = "initial";
  api.read.mockImplementation(async () => {
    if (phase === "initial") return state();
    if (phase === "linked") return state([linkedSource]);
    if (phase === "accepted") return state([readbackSource]);
    return state([savedSource]);
  });
  api.upload.mockImplementation(async () => {
    phase = "saved";
    return { ...state([savedSource]), results: [{ index: 0, item: savedSource, error: null }] };
  });
  api.workflow.mockResolvedValue({
    status: "partial",
    title: "Выписки обработаны частично",
    summary: "1 файл требует решения.",
    files: [{ name: "first.xml", status: "partial", summary: "Нужно решить судьбу выплаты." }],
  });
  api.instruments.mockResolvedValue([
    {
      id: 7,
      name: 'ОАО "РЖД"',
      instrument_type: "bond",
      currency: "RUB",
      isin: "RU000A012345",
      is_active: true,
    },
  ]);
  api.positions.mockResolvedValue([{ instrument_id: 7 }]);
  let finishLink: (() => void) | null = null;
  api.linkInstrument.mockImplementation(async () => {
    await new Promise<void>((resolve) => {
      finishLink = resolve;
    });
    phase = "linked";
    return { ...state([linkedSource]), linked: { reg_number: operation.security_reg_number } };
  });
  api.acceptOperation.mockImplementation(async () => {
    phase = "accepted";
    return { request_id: "payout-readback" };
  });
  mount();

  expect(await screen.findByText("Пока ничего не загружено")).toBeVisible();
  const file = new File(["xml"], "first.xml");
  fireEvent.change(screen.getByLabelText("Загрузить файлы"), { target: { files: [file] } });
  const decisions = await screen.findByRole("region", { name: "Требуется решение" });
  const select = await within(decisions).findByLabelText("Бумага для сопоставления");
  await waitFor(() => expect(select).toHaveValue("7"));
  expect(within(decisions).getByText("Предложено по счёту — подтверди")).toBeVisible();
  expect(api.linkInstrument).not.toHaveBeenCalled();
  expect(api.acceptOperation).not.toHaveBeenCalled();
  const linkAndRecord = within(decisions).getByRole("button", { name: "Привязать и записать" });
  expect(linkAndRecord).toBeEnabled();
  fireEvent.click(linkAndRecord);
  expect(within(decisions).getByRole("button", { name: "Не принимать" })).toBeDisabled();
  expect(finishLink).not.toBeNull();
  await act(async () => finishLink?.());

  await waitFor(() =>
    expect(api.acceptOperation).toHaveBeenCalledWith(12, linkedSource, acceptedOperation, file, 7),
  );
  expect(api.linkInstrument).toHaveBeenCalledWith(12, {
    intake_id: 1,
    ordinal: 7,
    reg_number: operation.security_reg_number,
    instrument_id: 7,
  });
  await waitFor(() =>
    expect(screen.queryByRole("region", { name: "Требуется решение" })).toBeNull(),
  );
  expect(api.upload).toHaveBeenCalledTimes(1);
});

it("uses explicit inline confirmation and the exact XML for an external deposit", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 9 },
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
  const item = { ...source("first.xml", 4), account_id: 41, operation_issues: [operation] };
  api.read.mockResolvedValueOnce(state([item]));
  api.read.mockResolvedValue(state([{ ...item, operation_issues: [] }]));
  api.accounts.mockResolvedValue([
    { id: 41, name: "Synthetic brokerage", status: "active", account_type: "brokerage" },
  ]);
  api.acceptFunding.mockResolvedValue({ status: "confirmation_required", review: {} });
  api.confirmFunding.mockResolvedValue({ request_id: "funding-readback" });
  mount();

  const decisions = await screen.findByRole("region", { name: "Требуется решение" });
  expect(within(decisions).getByText('Из выписки: из АО "Альфа-Банк"')).toBeVisible();
  fireEvent.click(
    within(decisions).getByRole("button", { name: "Записать как внешнее пополнение" }),
  );
  const file = new File(["xml"], "first.xml");
  fireEvent.change(screen.getByLabelText("Загрузить файлы"), { target: { files: [file] } });

  await waitFor(() => expect(api.acceptFunding).toHaveBeenCalledWith(12, item, operation, file));
  const dialog = await screen.findByRole("alertdialog");
  expect(within(dialog).getByText(formatDate(operation.date))).toBeVisible();
  expect(within(dialog).getByText("Synthetic brokerage")).toBeVisible();
  expect(within(dialog).getByText(/500.*₽/)).toBeVisible();
  expect(within(dialog).getByText(operation.narrative)).toBeVisible();
  expect(dialog).toHaveTextContent(
    "Это не должен быть перевод между твоими счетами в Hermes, выплата или возврат",
  );
  expect(api.confirmFunding).not.toHaveBeenCalled();
  const attestation = within(dialog).getByRole("checkbox");
  expect(attestation).toHaveAccessibleName(
    /счёт списания.*внешний счёт вне Hermes.*фактическую дату зачисления.*сумму и направление/,
  );
  expect(within(dialog).getByText("Дата зачисления по выписке")).toBeVisible();
  const confirmButton = within(dialog).getByRole("button", { name: "Подтвердить и записать" });
  expect(confirmButton).toBeDisabled();
  expect(within(dialog).getAllByRole("checkbox")).toHaveLength(1);
  expect(confirmButton).toBeDisabled();
  fireEvent.click(attestation);
  expect(confirmButton).toBeEnabled();
  fireEvent.click(confirmButton);
  await waitFor(() =>
    expect(api.confirmFunding).toHaveBeenCalledWith(
      {},
      {
        externalSourceConfirmed: true,
        debitAccountConfirmed: true,
        postingDateConfirmed: true,
        amountDirectionConfirmed: true,
      },
      expect.stringMatching(/^[a-f0-9]{32}$/),
    ),
  );
  expect(api.acceptOperation).not.toHaveBeenCalled();
  expect(api.upload).not.toHaveBeenCalled();
});

it("keeps pending funding dirty and reuses its request id after retry", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 9 },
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
  const item = { ...source("first.xml", 4), account_id: 41, operation_issues: [operation] };
  const dirtyStates: boolean[] = [];
  api.read.mockResolvedValue(state([item]));
  api.accounts.mockResolvedValue([
    { id: 41, name: "Synthetic brokerage", status: "active", account_type: "brokerage" },
  ]);
  api.acceptFunding.mockResolvedValue({ status: "confirmation_required", review: {} });
  api.confirmFunding
    .mockRejectedValueOnce(new Error("temporary readback failure"))
    .mockResolvedValue({ request_id: "funding-readback" });
  const storageKey = "broker-source-funding:12:4:41:9";
  let view = mount(false, undefined, (dirty) => dirtyStates.push(dirty));

  async function openConfirmation() {
    fireEvent.click(await screen.findByRole("button", { name: "Записать как внешнее пополнение" }));
    fireEvent.change(screen.getByLabelText("Загрузить файлы"), {
      target: { files: [new File(["xml"], "first.xml")] },
    });
    return screen.findByRole("alertdialog");
  }

  let dialog = await openConfirmation();
  const firstRequestId = window.sessionStorage.getItem(storageKey);
  expect(firstRequestId).toMatch(/^[a-f0-9]{32}$/);
  await waitFor(() => expect(dirtyStates.at(-1)).toBe(true));
  fireEvent.click(within(dialog).getByRole("checkbox"));
  fireEvent.click(within(dialog).getByRole("button", { name: "Подтвердить и записать" }));
  await within(dialog).findByRole("alert");
  expect(dialog).toHaveTextContent("temporary readback failure");
  expect(window.sessionStorage.getItem(storageKey)).toBe(firstRequestId);
  view.unmount();

  api.read
    .mockResolvedValueOnce(state([item]))
    .mockResolvedValue(state([{ ...item, operation_issues: [] }]));
  view = mount(false, undefined, (dirty) => dirtyStates.push(dirty));
  dialog = await openConfirmation();
  expect(window.sessionStorage.getItem(storageKey)).toBe(firstRequestId);
  fireEvent.click(within(dialog).getByRole("checkbox"));
  fireEvent.click(within(dialog).getByRole("button", { name: "Подтвердить и записать" }));

  await waitFor(() => expect(api.confirmFunding).toHaveBeenCalledTimes(2));
  expect(api.confirmFunding.mock.calls.map((call) => call[2])).toEqual([
    firstRequestId,
    firstRequestId,
  ]);
  await waitFor(() => expect(window.sessionStorage.getItem(storageKey)).toBeNull());
  expect(dirtyStates).toContain(false);
  view.unmount();
});

it("does not apply a payout if its XML request is cancelled while hashing", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 7 },
    description: "Coupon",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "coupon",
    instrument_id: 7,
    reason: "Recognized payout.",
    action: "accept" as const,
  };
  const item = { ...source("first.xml", 4), filename: "first.xml", operation_issues: [operation] };
  let finishIdentity:
    | ((identity: { document_sha256: string; filename_digest: string }) => void)
    | null = null;
  api.read.mockResolvedValue(state([item]));
  api.identity.mockImplementationOnce(
    () =>
      new Promise<{ document_sha256: string; filename_digest: string }>((resolve) => {
        finishIdentity = resolve;
      }),
  );
  mount();

  const decisions = await screen.findByRole("region", {
    name: "Требуется решение",
  });
  fireEvent.click(within(decisions).getAllByRole("button")[0]);
  const input = document.querySelector<HTMLInputElement>('input[type="file"][multiple]');
  if (!input) throw new Error("Expected the broker source file picker");
  fireEvent.change(input, { target: { files: [new File(["xml"], "first.xml")] } });
  await waitFor(() => expect(api.identity).toHaveBeenCalledOnce());
  const promptText = await screen.findByText(/Ожидается исходный файл выписки/);
  const prompt = promptText.closest("p");
  if (!prompt) throw new Error("Expected the pending XML prompt");
  fireEvent.click(within(prompt).getByRole("button"));

  await act(async () =>
    finishIdentity?.({ document_sha256: "first.xml", filename_digest: "first.xml-name" }),
  );
  expect(api.acceptOperation).not.toHaveBeenCalled();
});

it("reports payout writes as pending without marking navigation dirty", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 7 },
    description: "Coupon",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "coupon",
    instrument_id: 7,
    reason: "Recognized payout.",
    action: "accept" as const,
  };
  const item = { ...source("first.xml", 4), filename: "first.xml", operation_issues: [operation] };
  const dirtyStates: boolean[] = [];
  const pendingStates: boolean[] = [];
  let finishApply: (() => void) | null = null;
  api.read
    .mockResolvedValueOnce(state([item]))
    .mockResolvedValue(state([{ ...item, operation_issues: [] }]));
  api.acceptOperation.mockImplementation(
    () => new Promise<void>((resolve) => (finishApply = resolve)),
  );
  mount(
    false,
    undefined,
    (dirty) => dirtyStates.push(dirty),
    (pending) => pendingStates.push(pending),
  );

  const decisions = await screen.findByRole("region", {
    name: "Требуется решение",
  });
  fireEvent.click(within(decisions).getAllByRole("button")[0]);
  const input = document.querySelector<HTMLInputElement>('input[type="file"][multiple]');
  if (!input) throw new Error("Expected the broker source file picker");
  fireEvent.change(input, { target: { files: [new File(["xml"], "first.xml")] } });
  await waitFor(() => expect(api.acceptOperation).toHaveBeenCalledOnce());
  await waitFor(() => expect(pendingStates.at(-1)).toBe(true));
  expect(dirtyStates.at(-1)).toBe(false);
  await act(async () => finishApply?.());
});

it("distinguishes incomplete PDF reconciliation from changed proof dependencies", async () => {
  const operation = {
    occurrence: { import_id: 41, section: "money" as const, ordinal: 7 },
    description: "Coupon",
    account_id: 41,
    date: "2030-01-17",
    signed_amount: "500.00",
    currency: "RUB",
    classification: "coupon",
    reason: "Pending payout decision.",
    action: "accept" as const,
  };
  const xml = { ...source("first.xml", 4), operation_issues: [operation] };
  const report = {
    ...source("investment.pdf", null),
    kind: "investment_pdf" as const,
    filename: "investment.pdf",
    row_count: 10,
    accepted_count: 10,
    xml_count: 2,
    xml_linked_count: 1,
    proof_state: "current" as const,
    exceptions: ["investment_report_reconciliation_incomplete"],
  };
  api.read.mockResolvedValue(state([xml, report]));
  let view = mount();
  await openResultDetails();

  let reconciliation = await screen.findByRole("region", {
    name: "\u0421\u0432\u0435\u0440\u043a\u0430 \u0432\u044b\u043f\u043b\u0430\u0442",
  });
  expect(
    within(reconciliation).getByText(
      "\u041f\u043e PDF-\u043e\u0442\u0447\u0451\u0442\u0443: 10 \u0432\u044b\u043f\u043b\u0430\u0442 \u00b7 \u0435\u0449\u0451 \u0436\u0434\u0443\u0442 \u0440\u0435\u0448\u0435\u043d\u0438\u044f \u043d\u0438\u0436\u0435: 1",
    ),
  ).toBeVisible();
  expect(
    within(reconciliation).queryByText(
      "\u0421\u0432\u0435\u0440\u043a\u0430 PDF \u0443\u0441\u0442\u0430\u0440\u0435\u043b\u0430 \u043f\u043e\u0441\u043b\u0435 \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u044f \u0438\u0441\u0442\u043e\u0447\u043d\u0438\u043a\u043e\u0432 \u2014 \u043f\u043e\u0441\u043b\u0435 \u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u0438\u044f \u0440\u0430\u0437\u0431\u043e\u0440\u0430 \u0437\u0430\u0433\u0440\u0443\u0437\u0438 \u0438\u043d\u0432\u0435\u0441\u0442\u0438\u0446\u0438\u043e\u043d\u043d\u044b\u0439 PDF \u043f\u043e\u0432\u0442\u043e\u0440\u043d\u043e.",
    ),
  ).not.toBeInTheDocument();
  expect(within(reconciliation).queryByText(/\u2713 10 \u0438\u0437 10/)).not.toBeInTheDocument();
  let files = screen.getByRole("region", {
    name: "\u0424\u0430\u0439\u043b\u044b \u043c\u0435\u0441\u044f\u0446\u0430",
  });
  expect(within(files).getAllByText("Нужна проверка")).toHaveLength(2);
  expect(
    within(files).getByText(
      /PDF 10\/10 · XML 1\/2 \u0432\u044b\u043f\u043b\u0430\u0442 \u0441\u0432\u044f\u0437\u0430\u043d\u044b/,
    ),
  ).toBeVisible();

  api.read.mockResolvedValue(state([xml, { ...report, accepted_count: 7, exceptions: [] }]));
  view.unmount();
  view = mount();
  await openResultDetails();
  reconciliation = await screen.findByRole("region", {
    name: "\u0421\u0432\u0435\u0440\u043a\u0430 \u0432\u044b\u043f\u043b\u0430\u0442",
  });
  files = screen.getByRole("region", {
    name: "\u0424\u0430\u0439\u043b\u044b \u043c\u0435\u0441\u044f\u0446\u0430",
  });
  expect(
    within(reconciliation).getByText(
      "7 \u0438\u0437 10 \u0441\u043e\u0432\u043f\u0430\u043b\u0438 \u00b7 3 \u0442\u0440\u0435\u0431\u0443\u044e\u0442 \u0441\u0432\u0435\u0440\u043a\u0438",
    ),
  ).toBeVisible();
  expect(
    within(files).getByText(
      /PDF 7\/10 · XML 1\/2 \u0432\u044b\u043f\u043b\u0430\u0442 \u0441\u0432\u044f\u0437\u0430\u043d\u044b/,
    ),
  ).toBeVisible();
  expect(
    within(reconciliation).queryByText(
      "\u0421\u0432\u0435\u0440\u043a\u0430 PDF \u0443\u0441\u0442\u0430\u0440\u0435\u043b\u0430 \u043f\u043e\u0441\u043b\u0435 \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u044f \u0438\u0441\u0442\u043e\u0447\u043d\u0438\u043a\u043e\u0432 \u2014 \u043f\u043e\u0441\u043b\u0435 \u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u0438\u044f \u0440\u0430\u0437\u0431\u043e\u0440\u0430 \u0437\u0430\u0433\u0440\u0443\u0437\u0438 \u0438\u043d\u0432\u0435\u0441\u0442\u0438\u0446\u0438\u043e\u043d\u043d\u044b\u0439 PDF \u043f\u043e\u0432\u0442\u043e\u0440\u043d\u043e.",
    ),
  ).not.toBeInTheDocument();

  api.read.mockResolvedValue(
    state([
      xml,
      {
        ...report,
        accepted_count: 7,
        xml_linked_count: 2,
        exceptions: ["investment_report_reconciliation_incomplete"],
      },
    ]),
  );
  view.unmount();
  view = mount();
  await openResultDetails();
  const filesAfterPdfGap = await screen.findByRole("region", {
    name: "\u0424\u0430\u0439\u043b\u044b \u043c\u0435\u0441\u044f\u0446\u0430",
  });
  await within(filesAfterPdfGap).findByText(
    /PDF 7\/10 · XML 2\/2 \u0432\u044b\u043f\u043b\u0430\u0442 \u0441\u0432\u044f\u0437\u0430\u043d\u044b/,
  );
  expect(
    within(filesAfterPdfGap).getAllByText(
      "\u041d\u0443\u0436\u043d\u0430 \u043f\u0440\u043e\u0432\u0435\u0440\u043a\u0430",
    ),
  ).toHaveLength(2);

  api.read.mockResolvedValue(
    state([
      xml,
      { ...report, accepted_count: null, exceptions: ["investment_proof_dependencies_changed"] },
    ]),
  );
  view.unmount();
  view = mount();
  await openResultDetails();
  expect(
    await screen.findByText(
      "\u0421\u0432\u0435\u0440\u043a\u0430 PDF \u0443\u0441\u0442\u0430\u0440\u0435\u043b\u0430 \u043f\u043e\u0441\u043b\u0435 \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u044f \u0438\u0441\u0442\u043e\u0447\u043d\u0438\u043a\u043e\u0432 \u2014 \u043f\u043e\u0441\u043b\u0435 \u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u0438\u044f \u0440\u0430\u0437\u0431\u043e\u0440\u0430 \u0437\u0430\u0433\u0440\u0443\u0437\u0438 \u0438\u043d\u0432\u0435\u0441\u0442\u0438\u0446\u0438\u043e\u043d\u043d\u044b\u0439 PDF \u043f\u043e\u0432\u0442\u043e\u0440\u043d\u043e.",
    ),
  ).toBeVisible();
});

it("keeps a current PDF with an unreadable payout row out of green reconciliation", async () => {
  const pdf = {
    ...source("malformed-investment.pdf", null),
    kind: "investment_pdf" as const,
    proof_state: "current" as const,
    row_count: 1,
    accepted_count: 1,
    xml_count: 1,
    xml_linked_count: 1,
    exceptions: ["pdf_payout_row_invalid"],
  };
  api.read.mockResolvedValue(state([pdf]));

  mount();
  await openResultDetails();

  const reconciliation = await screen.findByRole("region", { name: "Сверка выплат" });
  expect(
    within(reconciliation).getByText(
      "Сверка неполная: в инвестиционном PDF есть неразборчивые строки выплат.",
    ),
  ).toBeVisible();
  expect(within(reconciliation).queryByText("✓ 1 из 1 совпали")).not.toBeInTheDocument();
});

it("marks malformed PDF rows for review in the file status and reload summary", async () => {
  const pdf = {
    ...source("malformed-investment.pdf", null),
    kind: "investment_pdf" as const,
    proof_state: "current" as const,
    row_count: 1,
    accepted_count: 1,
    xml_count: 1,
    xml_linked_count: 1,
    exceptions: ["pdf_payout_row_invalid"],
  };
  api.read.mockResolvedValue(state([pdf]));

  mount();

  const files = await screen.findByRole("region", { name: /Файлы месяца/ });
  expect(await within(files).findAllByText("Нужна проверка")).not.toHaveLength(0);
  expect(
    await within(files).findByText(
      "Сверка неполная: в инвестиционном PDF есть неразборчивые строки выплат.",
    ),
  ).toBeVisible();
});

it("keeps the batch result concise and hides technical or non-actionable details", async () => {
  const item = source("first.xml");
  api.read.mockResolvedValue(state([item]));
  api.upload.mockResolvedValue({
    ...state([item]),
    results: [{ index: 0, item, error: null }],
  });
  api.workflow.mockResolvedValue({
    status: "partial",
    title: "Загружено частично",
    summary: "Проверена часть финансового результата.",
    files: [
      {
        name: "first.xml",
        status: "partial",
        summary: "Позиции и остаток сохранены; один перевод не обработан.",
        confirmed: ["Позиции, остаток и сделки XML записаны и перечитаны"],
        details: ["5_UFSR_unsupported", "pending_not_cash", "4_Transfers_unsupported"],
      },
    ],
  });
  mount();
  fireEvent.change(await screen.findByLabelText("Загрузить файлы"), {
    target: { files: [new File(["xml"], "first.xml")] },
  });

  expect(await screen.findByText("Принят")).toBeVisible();
  expect(screen.queryByText("Требуется решение")).not.toBeInTheDocument();
  expect(screen.queryByText("5_UFSR_unsupported")).not.toBeInTheDocument();
  expect(screen.queryByText("pending_not_cash")).not.toBeInTheDocument();
});

it("lets the owner explicitly decline one disputed row and reads the saved choice", async () => {
  const operation = {
    occurrence: { import_id: 9, section: "money" as const, ordinal: 7 },
    description: "Пополнение",
    account_id: 41,
    date: "2030-01-15",
    signed_amount: "1000.00",
    currency: "RUB",
    classification: "unknown",
    reason: "Не удалось однозначно определить тип операции.",
    action: "review" as const,
  };
  const item = { ...source("first.xml"), intake_id: 4, operation_issues: [operation] };
  const resolved = {
    ...item,
    operation_issues: [],
    money_decisions: [{ ordinal: 7, classification: "unknown", status: "confirmed" as const }],
  };
  api.read.mockResolvedValueOnce(state([item]));
  api.read.mockResolvedValue(state([resolved]));
  api.intake.mockResolvedValue({
    id: 4,
    document_sha256: "first.xml",
    head_seq: 1,
    money_classifications: [
      { source_reference: `money:4:money:7:${"a".repeat(64)}`, classification: "unknown" },
    ],
  });
  mount();
  expect(await screen.findByRole("region", { name: "Требуется решение" })).toBeVisible();
  expect(screen.getByText("Пополнение")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Не принимать" }));
  await waitFor(() =>
    expect(api.decline).toHaveBeenCalledWith(4, `money:4:money:7:${"a".repeat(64)}`),
  );
  await waitFor(() =>
    expect(screen.queryByRole("region", { name: "Требуется решение" })).not.toBeInTheDocument(),
  );
  expect(api.upload).not.toHaveBeenCalled();
});

it("shows a green saved status without a decision section when no operation is unresolved", async () => {
  const legacy = {
    ...source("legacy.xml"),
    filename: null,
    filename_account: undefined,
    source_accounts: ["123456789-000"],
    operation_issues: [],
    review_issues: [],
  };
  api.read.mockResolvedValue(state([legacy]));
  const { container } = mount();
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findByText("Выписка")).toBeVisible();
  expect(await within(files).findByText("Принят")).toBeVisible();
  expect(screen.queryByText("123456789-000")).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Требуется решение" })).not.toBeInTheDocument();
  expect(container.querySelectorAll("h3")).toHaveLength(1);
  expect(container.querySelector("#month-panel-total")?.textContent).toBe("");
});

it("distinguishes a saved XML and a stale PDF from accepted data", async () => {
  const xml = { ...source("saved.xml"), state: "file_saved" as const, filename: "saved.xml" };
  const pdf = {
    ...source("report.pdf", null),
    kind: "investment_pdf" as const,
    proof_state: "stale" as const,
    filename: "report.pdf",
  };
  api.read.mockResolvedValue(state([xml, pdf]));
  mount();
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findByText("Нужна проверка")).toBeVisible();
  expect(within(files).getByText(/Сверка PDF устарела/)).toBeVisible();
  expect(within(files).queryByText("Принят")).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Требуется решение" })).not.toBeInTheDocument();
});

it("shows a BrokerMonth-accepted file as loaded while bookkeeping remains incomplete", async () => {
  const xml = { ...source("accepted.xml"), state: "file_saved" as const, filename: "accepted.xml" };
  api.read.mockResolvedValue(state([xml]));
  api.batches.mockResolvedValue([
    {
      contract_version: "broker_month_v1",
      reporting_month_id: month.id,
      request_id: "accepted-request",
      account_id: 1,
      import_id: 1,
      confirmation_digest: "confirmation",
      status: "draft",
      bookkeeping_ready: false,
      exceptions: [],
      accepted: {
        document: { document_sha256: "accepted.xml" },
        position_ids: [],
        cash_id: 1,
        trade_ids: [],
        source_digest: "source",
        projection_digest: "projection",
      },
    },
  ]);

  mount();

  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findByText("Принят")).toBeVisible();
  expect(within(files).queryByText("Нужна проверка")).toBeNull();
});

it("shows the checklist warning count instead of a healthy file-ingestion status", async () => {
  api.read.mockResolvedValue(state([{ ...source("SYNTH-01"), state: "file_saved" }]));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <BrokerSourcesIntake
        month={{ ...month, status: "closed" }}
        step={
          {
            id: "brokers",
            state: "attention",
            attention_count: 22,
          } as import("../../api/monthCloseWorkflow").MonthChecklistStep
        }
        onSaved={vi.fn()}
        onReview={vi.fn()}
      />
    </QueryClientProvider>,
  );
  expect(await screen.findByText("Есть замечания: 22")).toBeInTheDocument();
  expect(screen.queryByText("Всё в порядке")).not.toBeInTheDocument();
  expect(api.upload).not.toHaveBeenCalled();
});

it("shows closed-month accepted XML as loaded and formats 0-row PDF + delete copy cleanly", async () => {
  const xml = { ...source("closed.xml"), state: "file_saved" as const, filename: "closed.xml" };
  const pdf = {
    ...source("empty.pdf", null),
    kind: "investment_pdf" as const,
    proof_state: "current" as const,
    row_count: 0,
    accepted_count: 0,
    xml_count: 0,
    xml_linked_count: 0,
    filename: "empty.pdf",
  };
  api.read.mockResolvedValue(state([xml, pdf]));
  api.batches.mockResolvedValue([
    {
      contract_version: "broker_month_v1",
      reporting_month_id: month.id,
      request_id: "closed-req",
      account_id: 1,
      import_id: 1,
      confirmation_digest: "d",
      status: "closed",
      bookkeeping_ready: true,
      exceptions: [],
      accepted: {
        document: { document_sha256: "closed.xml" },
        position_ids: [],
        cash_id: 1,
        trade_ids: [],
        source_digest: "s",
        projection_digest: "p",
      },
    },
  ]);

  const closedView = mount(true);
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findAllByText("Принят")).toHaveLength(2);
  expect(within(files).queryByRole("button", { name: /Удалить файл/ })).not.toBeInTheDocument();
  expect(screen.getByTestId("broker-sources-result-details")).not.toHaveAttribute("open");
  await openResultDetails();
  expect(screen.getByText("Выплат для сверки в PDF не найдено")).toBeVisible();
  expect(screen.queryByText(/✓ 0 из 0/)).not.toBeInTheDocument();

  closedView.unmount();
  mount(false);
  const deleteButtons = await screen.findAllByRole("button", { name: /Удалить файл/ });
  fireEvent.click(deleteButtons[1]);
  expect(await screen.findByText(/Будет снята только сверка этого PDF/)).toBeVisible();
});

it("keeps the source prompt after native cancel and routes a dropped XML to the pending operation", async () => {
  const operation = {
    action: "accept" as const,
    account_id: 1,
    classification: "coupon",
    description: "Coupon",
    reason: "Pending payout decision.",
    occurrence: { import_id: 1, section: "money" as const, ordinal: 0 },
    date: "2030-01-15",
    signed_amount: "100.00",
    currency: "RUB",
  };
  const pending: BrokerSource = {
    ...source("op.xml"),
    filename: "op.xml",
    filename_digest: "op.xml-name",
    operation_issues: [operation],
  };
  const resolved = { ...pending, operation_issues: [] };
  let readCount = 0;
  api.read.mockImplementation(async () => {
    readCount += 1;
    return state([readCount === 1 ? pending : resolved]);
  });
  api.acceptOperation.mockResolvedValue(undefined);
  mount();

  fireEvent.click(
    await screen.findByRole("button", {
      name: "\u0417\u0430\u043f\u0438\u0441\u0430\u0442\u044c \u0438\u0437 \u0432\u044b\u043f\u0438\u0441\u043a\u0438",
    }),
  );
  const input = screen.getByLabelText(
    "\u0417\u0430\u0433\u0440\u0443\u0437\u0438\u0442\u044c \u0444\u0430\u0439\u043b\u044b",
    { selector: "input" },
  );
  fireEvent(input, new Event("cancel"));
  expect(await screen.findByText(/Ожидается исходный файл выписки/)).toBeVisible();

  fireEvent.drop(
    screen.getByRole("button", {
      name: /\u0417\u0430\u0433\u0440\u0443\u0437\u0438\u0442\u044c.*\u0444\u0430\u0439\u043b\u044b/,
    }),
    {
      dataTransfer: { files: [new File(["x"], "op.xml")] },
    },
  );
  await waitFor(() => expect(api.acceptOperation).toHaveBeenCalledTimes(1));
  expect(api.acceptOperation).toHaveBeenCalledWith(
    12,
    pending,
    operation,
    expect.any(File),
    undefined,
  );
  expect(api.upload).not.toHaveBeenCalled();
  expect(api.workflow).not.toHaveBeenCalled();
  await waitFor(() =>
    expect(screen.queryByText(/Ожидается исходный файл выписки/)).not.toBeInTheDocument(),
  );
});

it("keeps pending prompts after native picker cancel and resets on explicit cancel or upload click", async () => {
  const scrollIntoView = vi.fn();
  Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
    configurable: true,
    value: scrollIntoView,
  });
  const opSource: BrokerSource = {
    ...source("op.xml"),
    filename: "op.xml",
    operation_issues: [
      {
        action: "accept",
        account_id: 1,
        classification: "coupon",
        description: "Выплата купона",
        reason: "Операция распознана, но ещё не записана в выплаты месяца.",
        occurrence: { import_id: 1, section: "money", ordinal: 0 },
        date: "2030-01-15",
        signed_amount: "100.00",
        currency: "RUB",
      },
    ],
  };
  api.read.mockResolvedValue(state([opSource]));
  api.accounts.mockResolvedValue([
    {
      id: 1,
      name: "Счёт по внешнему коду",
      account_type: "brokerage",
      status: "active",
      external_code: "ACC-1",
    },
  ]);
  mount();

  fireEvent.click(await screen.findByRole("button", { name: "Записать из выписки" }));
  expect(await screen.findByText(/Ожидается исходный файл выписки для операции/)).toBeVisible();
  await waitFor(() =>
    expect(scrollIntoView).toHaveBeenCalledWith({ behavior: "smooth", block: "center" }),
  );

  fireEvent.click(screen.getByRole("button", { name: "Отмена" }));
  expect(
    screen.queryByText(/Ожидается исходный файл выписки для операции/),
  ).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Записать из выписки" }));
  const input = screen.getByLabelText("Загрузить файлы", { selector: "input" });
  fireEvent(input, new Event("cancel"));
  await waitFor(() => expect(screen.getByText(/Ожидается исходный файл выписки/)).toBeVisible());
  fireEvent.click(screen.getByRole("button", { name: "\u041e\u0442\u043c\u0435\u043d\u0430" }));
  expect(screen.queryByText(/Ожидается исходный файл выписки/)).not.toBeInTheDocument();

  // Syncs post-upload issues and renders partial non-saved file + invalidates mappings.
  const partialPdf = new File(["pdf"], "inv-only.pdf");
  const cleanXml: BrokerSource = {
    ...source("clean.xml"),
    filename: "clean.xml",
    filename_account: "ACC-1",
    source_accounts: ["ACC-1"],
    operation_issues: [],
  };
  api.intake.mockResolvedValue({ id: 1, document_sha256: "clean.xml", head_seq: 1 });
  api.read.mockResolvedValue(state([cleanXml]));
  api.upload.mockResolvedValueOnce({
    ...state([cleanXml]),
    results: [
      { index: 0, item: cleanXml, error: null },
      { index: 1, item: null, error: null },
    ],
  });
  api.workflow.mockResolvedValueOnce({
    status: "partial",
    title: "Выписки обработаны частично",
    summary: "1/2",
    files: [
      {
        name: "clean.xml",
        intakeId: 1,
        status: "partial",
        payouts: "Нужна проверка",
        payoutsStatus: "needs_review",
        fundingTransferStatus: "none",
        accountId: 1,
        accountName: "Счёт по внешнему коду",
        positions: 1,
        trades: 0,
        endingCash: "10.00",
        summary: "Ожидает перепроверки",
        operationIssues: opSource.operation_issues,
      },
      {
        name: "inv-only.pdf",
        status: "partial",
        investmentProof: "awaiting_xml",
        summary: "PDF сохранён для сеанса; без XML сверить выплаты нельзя.",
      },
    ],
  });
  fireEvent.click(screen.getByRole("button", { name: "Записать из выписки" }));
  fireEvent.click(screen.getByRole("button", { name: /Загрузить.*файлы/ }));
  expect(
    screen.queryByText(/Ожидается исходный файл выписки для операции/),
  ).not.toBeInTheDocument();

  const dropZone = screen.getByRole("button", { name: /Загрузить.*файлы/ });
  fireEvent.drop(dropZone, {
    dataTransfer: { files: [new File(["x"], "clean.xml"), partialPdf] },
  });
  await expect(await screen.findByRole("region", { name: "Последняя загрузка" })).toHaveTextContent(
    "inv-only.pdf",
  );
  expect(
    within(screen.getByRole("region", { name: "Файлы месяца" })).getAllByText("Нужна проверка")
      .length,
  ).toBeGreaterThan(0);
  expect(screen.getAllByText(/Выписка · Счёт по внешнему коду/).length).toBeGreaterThan(0);
});

it("does not mask unconfirmed/partial attempt on saved file, omits checkmark on 0/2 PDF, and avoids raw Apply/Money Preview", async () => {
  const xml = {
    ...source("saved.xml"),
    state: "financial_data_accepted" as const,
    filename: "saved.xml",
  };
  const pdfPartial = {
    ...source("partial.pdf", null),
    kind: "investment_pdf" as const,
    proof_state: "current" as const,
    row_count: 2,
    accepted_count: 0,
    xml_count: 2,
    xml_linked_count: 2,
    filename: "partial.pdf",
  };
  api.read.mockResolvedValue(state([xml, pdfPartial]));
  api.batches.mockResolvedValue([
    {
      contract_version: "broker_month_v1",
      reporting_month_id: month.id,
      request_id: "req-saved",
      account_id: 1,
      import_id: 1,
      confirmation_digest: "d",
      status: "draft",
      bookkeeping_ready: true,
      exceptions: [],
      accepted: {
        document: { document_sha256: "saved.xml" },
        position_ids: [],
        cash_id: 1,
        trade_ids: [],
        source_digest: "s",
        projection_digest: "p",
      },
    },
  ]);
  api.intake.mockResolvedValue({ id: 1, document_sha256: "saved.xml", head_seq: 1 });
  api.upload.mockResolvedValueOnce({
    ...state([xml]),
    results: [{ index: 0, item: xml, error: null }],
  });
  api.workflow.mockResolvedValueOnce({
    status: "partial",
    title: "Частично",
    summary: "ignored",
    files: [
      {
        name: "saved.xml",
        intakeId: 1,
        status: "partial",
        summary: "Комиссия требует проверки.",
      },
    ],
  });

  mount();
  await openResultDetails();
  expect(await screen.findByText("0 из 2 совпали · 2 требуют сверки")).toBeVisible();
  expect(screen.queryByText(/✓ 0 из 2/)).not.toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("Загрузить файлы", { selector: "input" }), {
    target: { files: [new File(["x"], "saved.xml")] },
  });
  await waitFor(() => expect(api.workflow).toHaveBeenCalledOnce());
  const files = screen.getByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findAllByText("Нужна проверка")).not.toHaveLength(0);
  expect(await within(files).findByText("Комиссия требует проверки.")).toBeVisible();
  expect(within(files).queryByText("Принят")).toBeNull();
});

it("refreshes a pending investment PDF after manual reconciliation", async () => {
  const file = new File(["pdf"], "report.pdf");
  const report = {
    ...source(file.name, null),
    filename: file.name,
    kind: "investment_pdf" as const,
    proof_state: "current" as const,
    row_count: 1,
    accepted_count: 1,
    xml_count: 1,
    xml_linked_count: 1,
  };
  const { client } = mount();
  api.upload.mockResolvedValue({
    ...state(),
    results: [
      { index: 0, item: null, error: { code: "broker_source_investment_pdf", message: "PDF" } },
    ],
  });
  api.workflow.mockResolvedValue({
    files: [
      {
        name: file.name,
        status: "partial",
        sourceKind: "investment_pdf",
        investmentProof: "awaiting_xml",
        summary: "PDF сохранён для сеанса; без XML сверить выплаты нельзя.",
      },
    ],
  });
  fireEvent.change(await screen.findByLabelText("Загрузить файлы"), { target: { files: [file] } });
  expect(await screen.findByText(/без XML сверить/)).toBeVisible();
  api.read.mockResolvedValue(state([{ ...report, accepted_count: null }]));
  await act(async () => {
    await client.refetchQueries({ queryKey: ["broker-sources", month.id] });
  });
  const pending = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(pending).findByText("Нужна проверка")).toBeVisible();
  api.read.mockResolvedValue(state([report]));
  await act(async () => {
    await client.refetchQueries({ queryKey: ["broker-sources", month.id] });
  });
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findByText("Принят")).toBeVisible();
  expect(screen.queryByText(/без XML сверить/)).toBeNull();
  expect(api.upload).toHaveBeenCalledTimes(1);
  expect(api.workflow).toHaveBeenCalledTimes(1);
});

it.each(["gap", "movement", "preview_failure"])(
  "shows a PDF attempt separately from completeness after source refresh (%s)",
  async (outcome) => {
    const file = new File(["pdf"], "report.pdf");
    const report = {
      ...source(file.name, null),
      filename: file.name,
      kind: "investment_pdf" as const,
      proof_state: "current" as const,
      head_seq: 8,
      row_count: 2,
      accepted_count: outcome === "gap" ? 1 : 2,
      xml_count: 1,
      xml_linked_count: 1,
    };
    const { client } = mount();
    api.upload.mockResolvedValue({
      ...state(),
      results: [
        { index: 0, item: null, error: { code: "broker_source_investment_pdf", message: "PDF" } },
      ],
    });
    const failed = outcome === "preview_failure";
    api.workflow.mockResolvedValue({
      files: [
        {
          name: file.name,
          sourceKind: "investment_pdf",
          status: "partial",
          investmentProof: failed ? "preview_failed" : "reused",
          proofIds: failed ? undefined : [8],
          details: outcome === "movement" ? ["review"] : [],
          summary: failed ? "PDF не сверён: другой набор XML." : "Часть данных требует сверки.",
        },
      ],
    });
    fireEvent.change(await screen.findByLabelText("Загрузить файлы"), {
      target: { files: [file] },
    });
    await screen.findByRole("region", { name: "Последняя загрузка" });
    api.read.mockResolvedValue(state([report]));
    await act(async () => {
      await client.refetchQueries({ queryKey: ["broker-sources", month.id] });
    });
    const files = await screen.findByRole("region", { name: "Файлы месяца" });
    expect(await within(files).findByText("Нужна проверка")).toBeVisible();
    expect(files).toHaveTextContent(
      failed ? "PDF не сверён: другой набор XML." : "Использована ранее сохранённая сверка PDF",
    );
    if (!failed) {
      expect(files).toHaveTextContent(
        outcome === "gap" ? "PDF 1/2" : "Часть операций требует сверки.",
      );
      api.read.mockResolvedValue(state([{ ...report, head_seq: 9, accepted_count: 2 }]));
      await act(async () => {
        await client.refetchQueries({ queryKey: ["broker-sources", month.id] });
      });
      expect(await within(files).findByText("Принят")).toBeVisible();
      expect(files).not.toHaveTextContent("Использована ранее сохранённая сверка PDF");
    }
    expect(api.workflow).toHaveBeenCalledTimes(1);
  },
);

it("keeps an absent intake in the last upload when a different intake has the same digests", async () => {
  const file = new File(["xml"], "same.xml");
  const first = { ...source(file.name, 81), filename: file.name };
  const replacement = { ...first, intake_id: 82 };
  api.read
    .mockResolvedValueOnce(state())
    .mockResolvedValueOnce(state([first]))
    .mockResolvedValue(state([replacement]));
  api.intake.mockResolvedValue({ id: 81, document_sha256: first.document_sha256, head_seq: 1 });
  api.upload.mockResolvedValue({
    ...state([first]),
    results: [{ index: 0, item: first, error: null }],
  });
  api.workflow.mockResolvedValue({
    files: [
      {
        name: file.name,
        intakeId: 81,
        sourceKind: "mybroker_xml",
        status: "saved",
        summary: "Оригинал сохранён.",
      },
    ],
  });
  mount();
  fireEvent.change(await screen.findByLabelText("Загрузить файлы"), { target: { files: [file] } });
  const attention = await screen.findByRole("region", { name: "Последняя загрузка" });
  expect(within(attention).getByText(/XML-выписка отсутствует/)).toBeVisible();
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findByText("Принят")).toBeVisible();
  expect(within(files).queryByText(/XML-выписка отсутствует/)).toBeNull();
});
