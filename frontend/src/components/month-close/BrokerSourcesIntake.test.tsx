import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { BrokerSource, BrokerSources } from "../../api/brokerSources";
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
  batches: vi.fn(),
  accounts: vi.fn(),
  mappings: vi.fn(),
  flows: vi.fn(),
}));
vi.mock("../../api/brokerSources", () => ({
  readBrokerSources: api.read,
  uploadBrokerSources: api.upload,
  brokerFileIdentity: api.identity,
  deleteInvestmentProof: api.removeProof,
  deleteBrokerSourceFile: api.deleteFile,
  declineSourceMoneyOperation: api.decline,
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
  };
});
vi.mock("../../api/accounts", () => ({ listAccounts: api.accounts }));
vi.mock("../../api/brokerIdentityMappings", () => ({
  listBrokerIdentityMappings: api.mappings,
}));
vi.mock("../../api/brokerMonths", () => ({ listBrokerMonths: api.batches }));
vi.mock("../../api/cash", () => ({ listCashBalances: async () => [] }));
vi.mock("../../api/investmentFlows", () => ({ listInvestmentFlows: api.flows }));
vi.mock("../../api/instruments", () => ({ listInstruments: async () => [] }));
vi.mock("../../ui-v2/UiV2StatementImportSection", () => ({ confirmStatementApply: vi.fn() }));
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
function mount(closed = false) {
  const onSaved = vi.fn();
  const onReview = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <strong id="month-panel-total" />
      <BrokerSourcesIntake
        month={{ ...month, status: closed ? "closed" : "draft" }}
        onSaved={onSaved}
        onReview={onReview}
      />
    </QueryClientProvider>,
  );
  return { ...view, onSaved, onReview };
}
beforeEach(() => {
  vi.resetAllMocks();
  api.read.mockResolvedValue(state());
  api.batches.mockResolvedValue([]);
  api.accounts.mockResolvedValue([]);
  api.mappings.mockResolvedValue([]);
  api.flows.mockResolvedValue([]);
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
    })),
  }));
  api.removeProof.mockResolvedValue({ retired_proofs: 2, financial_effects: 0 });
  api.deleteFile.mockResolvedValue({ retired_files: 1, retired_proofs: 1, financial_effects: 0 });
  api.decline.mockResolvedValue({ classification: "unknown", status: "confirmed" });
});

afterEach(() => {
  onlineManager.setOnline(true);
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
});

it("lists saved investment PDF coverage and retires only its proof after confirmation", async () => {
  const report = {
    ...source("investment-sha", null),
    kind: "investment_pdf" as const,
    filename: "investment.pdf",
    row_count: 10,
    accepted_count: 10,
    proof_state: "current" as const,
  };
  api.read.mockResolvedValue(state([report]));
  mount();
  const files = await screen.findByRole("region", { name: "Файлы месяца" });
  expect(await within(files).findByText("investment.pdf")).toBeInTheDocument();
  expect(screen.getByText("✓ 10 из 10 совпали")).toBeInTheDocument();
  fireEvent.click(within(files).getByRole("button", { name: "Удалить файл" }));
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
  fireEvent.click(within(files).getByRole("button", { name: "Удалить файл" }));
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
        proof_state: "current",
      },
    ]),
  );
  mount();
  expect(await screen.findByText("✓ 10 из 10 совпали")).toBeInTheDocument();
  expect(screen.queryByText(/Это сверка, не денежная запись/)).not.toBeInTheDocument();
});

it("drops XML and PDF together, keeps successful siblings and retries only the PDF", async () => {
  const first = source("first.xml", 1);
  const second = source("second.xml", 2);
  const pdf = source("income.pdf", null);
  mount();
  await screen.findByText("Для месяца ещё нет файлов.");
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
  fireEvent.click(screen.getByText("Технические подробности"));
  await screen.findByRole("button", { name: "Проверить выплаты" });
  expect(api.upload.mock.calls[1][1]).toEqual([files[2]]);
  expect(api.upload.mock.calls[1][2]).toEqual(api.upload.mock.calls[0][2]);
  expect(screen.queryByText("synthetic")).not.toBeInTheDocument();
});

it("returns one result after selecting two XML originals and one investment PDF", async () => {
  const first = source("first.xml", 1);
  const second = source("second.xml", 2);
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
  expect(
    within(screen.getByRole("region", { name: "Файлы месяца" })).getAllByText("XML-выписка"),
  ).toHaveLength(2);
  expect(api.upload).toHaveBeenCalledTimes(1);
  expect(api.upload.mock.calls[0][1]).toEqual(files);
  expect(api.workflow).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("button", { name: "Сохранить данные месяца" })).not.toBeInTheDocument();
});

it("shows partial XML facts without repeating the confirmed readback", async () => {
  const file = new File(["a"], "first.xml");
  const saved = source("first.xml");
  api.read.mockResolvedValue(state([saved]));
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

  expect(screen.getAllByText("XML-выписка")[0]).toBeVisible();
  expect(
    screen.queryByText(/файлов получили проверенный финансовый результат/),
  ).not.toBeInTheDocument();
  expect(screen.getByRole("region", { name: "Файлы месяца" })).toBeVisible();
});

it("recovers a lost upload response through GET without replaying POST", async () => {
  mount();
  await screen.findByText("Для месяца ещё нет файлов.");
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
  await screen.findByText("Файл сохранён · данные не подтверждены");
  expect(screen.queryByText("Требует проверки")).not.toBeInTheDocument();
  first.unmount();
  const second = mount();
  await screen.findByText("Файл сохранён · данные не подтверждены");
  expect(screen.queryByText("Требует проверки")).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("Технические подробности"));
  fireEvent.click(screen.getByRole("button", { name: "Проверить и принять" }));
  expect(second.onReview).toHaveBeenCalledWith(1, true);
  expect(screen.getByText("Файл сохранён · данные не подтверждены")).toBeInTheDocument();
  expect(api.upload).not.toHaveBeenCalled();
});

it("requires the original PDF after reload and reuses it in the existing selected-row review", async () => {
  const pdf = source("income.pdf", null);
  api.read.mockResolvedValue(state([pdf]));
  mount();
  fireEvent.click(await screen.findByText("Технические подробности"));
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
  await screen.findByText("✓ Загружен");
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
  await screen.findByText("Файл сохранён · данные не подтверждены");
  first.unmount();
  mount();
  await screen.findByText("Файл сохранён · данные не подтверждены");
  fireEvent.click(screen.getByText("Технические подробности"));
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
  fireEvent.click(screen.getByText("Технические подробности"));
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
  fireEvent.click(screen.getByRole("button", { name: "Принять из выписки" }));
  const original = new File(["xml"], "first.xml");
  fireEvent.change(screen.getByLabelText("Загрузить файлы"), {
    target: { files: [original] },
  });
  await waitFor(() =>
    expect(api.acceptOperation).toHaveBeenCalledWith(12, item, operation, original),
  );
  await waitFor(() =>
    expect(screen.queryByRole("region", { name: "Требуется решение" })).not.toBeInTheDocument(),
  );
  expect(onReview).not.toHaveBeenCalled();
  expect(api.upload).not.toHaveBeenCalled();
});

it("refreshes payout summary immediately after declining a disputed operation", async () => {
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
        payouts: "Требует проверки",
        operationIssues: [operation],
        summary: "",
      },
    ],
  });
  mount();
  fireEvent.change(await screen.findByLabelText("Загрузить файлы"), {
    target: { files: [new File(["xml"], "first.xml")] },
  });
  const result = await screen.findByRole("region", { name: "Результат" });
  await within(result).findByText("Требует проверки");
  api.read.mockResolvedValue(state([{ ...item, operation_issues: [] }]));
  fireEvent.click(screen.getByRole("button", { name: "Не принимать" }));
  await waitFor(() =>
    expect(within(result).queryByText("Требует проверки")).not.toBeInTheDocument(),
  );
});

it("shows the concrete source-matching action for an unprepared deposit", async () => {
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
  const { onReview } = mount();
  const decisions = await screen.findByRole("region", { name: "Требуется решение" });

  fireEvent.click(
    within(decisions).getByRole("button", { name: "Сопоставить источник пополнения" }),
  );

  expect(onReview).toHaveBeenCalledWith(4, true);
  expect(screen.queryByRole("button", { name: "Принять из выписки" })).not.toBeInTheDocument();
  expect(api.acceptOperation).not.toHaveBeenCalled();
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

  expect(await screen.findByText("✓ Загружен")).toBeVisible();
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
  api.read.mockResolvedValueOnce(state([item]));
  api.read.mockResolvedValue(state([]));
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
  expect(await within(files).findByText("XML-выписка")).toBeVisible();
  expect(await within(files).findByText("✓ Загружен")).toBeVisible();
  expect(screen.queryByText("123456789-000")).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Требуется решение" })).not.toBeInTheDocument();
  expect(container.querySelectorAll("h3")).toHaveLength(0);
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
  expect(await within(files).findByText("Файл сохранён · данные не подтверждены")).toBeVisible();
  expect(within(files).getByText("Сверка устарела")).toBeVisible();
  expect(within(files).queryByText("✓ Загружен")).not.toBeInTheDocument();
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
  expect(await within(files).findByText("✓ Загружен")).toBeVisible();
  expect(within(files).queryByText("Файл сохранён · данные не подтверждены")).toBeNull();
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
  expect(await within(files).findAllByText("✓ Загружен")).toHaveLength(2);
  expect(screen.getByText("Выплат для сверки в PDF не найдено")).toBeVisible();
  expect(screen.queryByText(/✓ 0 из 0 совпали/)).not.toBeInTheDocument();

  closedView.unmount();
  mount(false);
  const deleteButtons = await screen.findAllByRole("button", { name: "Удалить файл" });
  fireEvent.click(deleteButtons[1]);
  expect(await screen.findByText(/Будет снята только сверка этого PDF/)).toBeVisible();
});

it("resets pendingOperation on cancel, dialog cancel, upload click, and drop; renders partial missing file and syncs post-upload state", async () => {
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

  fireEvent.click(await screen.findByRole("button", { name: "Принять из выписки" }));
  expect(await screen.findByText(/Ожидается исходный XML для операции/)).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: "Отмена" }));
  expect(screen.queryByText(/Ожидается исходный XML для операции/)).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Принять из выписки" }));
  const input = screen.getByLabelText("Загрузить файлы", { selector: "input" });
  fireEvent(input, new Event("cancel"));
  await waitFor(() =>
    expect(screen.queryByText(/Ожидается исходный XML для операции/)).not.toBeInTheDocument(),
  );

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
        payouts: "Требует проверки",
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
        summary: "PDF сохранён для сеанса; без XML сверить выплаты нельзя.",
      },
    ],
  });
  fireEvent.click(screen.getByRole("button", { name: "Принять из выписки" }));
  fireEvent.click(screen.getByRole("button", { name: /Загрузить файлы/ }));
  expect(screen.queryByText(/Ожидается исходный XML для операции/)).not.toBeInTheDocument();

  const dropZone = screen.getByRole("button", { name: /Загрузить файлы/ });
  fireEvent.drop(dropZone, {
    dataTransfer: { files: [new File(["x"], "clean.xml"), partialPdf] },
  });
  expect(await screen.findByText("inv-only.pdf")).toBeVisible();
  expect(screen.getByText("Частично")).toBeVisible();
  expect(screen.getAllByText("Счёт по внешнему коду").length).toBeGreaterThan(0);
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
  expect(await screen.findByText("0 из 2 совпали · 2 требуют сверки")).toBeVisible();
  expect(screen.queryByText(/✓ 0 из 2/)).not.toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("Загрузить файлы", { selector: "input" }), {
    target: { files: [new File(["x"], "saved.xml")] },
  });
  expect(await screen.findByText("Нужна проверка данных")).toBeVisible();
  expect(screen.getByText("Комиссия требует проверки.")).toBeVisible();
  const files = screen.getByRole("region", { name: "Файлы месяца" });
  expect(within(files).queryByText("✓ Загружен")).toBeNull();
});
