import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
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
vi.mock("../../api/brokerMonthlyWorkflow", () => ({ processBrokerMonthlyFiles: api.workflow }));
vi.mock("../../api/accounts", () => ({ listAccounts: async () => [] }));
vi.mock("../../api/brokerIdentityMappings", () => ({
  listBrokerIdentityMappings: async () => [],
}));
vi.mock("../../api/brokerMonths", () => ({
  listBrokerMonths: async () => [],
}));
vi.mock("../../api/cash", () => ({ listCashBalances: async () => [] }));
vi.mock("../../api/investmentFlows", () => ({ listInvestmentFlows: async () => [] }));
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
  state: "needs_decision",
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
  const files = await screen.findByRole("region", { name: "Текущие файлы месяца" });
  expect(await within(files).findByText("investment.pdf")).toBeInTheDocument();
  expect(within(files).getByText(/10\/10/)).toBeInTheDocument();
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
  const files = await screen.findByRole("region", { name: "Текущие файлы месяца" });
  await within(files).findByText("first.xml");
  fireEvent.click(within(files).getByRole("button", { name: "Удалить файл" }));
  const dialog = await screen.findByRole("alertdialog", { name: "Удалить сохранённый файл?" });
  expect(within(dialog).getByText(/XML исчезнет из текущего списка месяца/)).toBeInTheDocument();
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
  expect(
    await screen.findByRole("heading", { name: "Выписки успешно обработаны" }),
  ).toBeInTheDocument();
  expect(screen.getByText(/10\/10 связей подтверждено/)).toBeInTheDocument();
  expect(screen.getByText(/Это сверка, не денежная запись/)).toBeInTheDocument();
});

it("drops XML and PDF together, keeps successful siblings and retries only the PDF", async () => {
  const first = source("first.xml", 1);
  const second = source("second.xml", 2);
  const pdf = source("income.pdf", null);
  mount();
  await screen.findByText("Здесь появятся выписки после загрузки.");
  expect(screen.getAllByLabelText("Выбрать файлы")).toHaveLength(1);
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
  fireEvent.drop(
    screen.getByRole("group", {
      name: "Перетащи сюда XML и PDF",
    }),
    { dataTransfer: { files } },
  );
  await screen.findByText(/Не удалось прочитать PDF/);
  expect(api.upload.mock.calls[0][1]).toEqual(files);
  api.read.mockResolvedValue(state([first, second, pdf]));
  api.upload.mockResolvedValueOnce({
    ...state([first, second, pdf]),
    results: [{ index: 0, item: pdf, error: null, duplicate: false }],
  });
  fireEvent.click(screen.getByRole("button", { name: "Повторить проблемные файлы" }));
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
  await screen.findByLabelText("Выбрать файлы");
  fireEvent.drop(screen.getByRole("group", { name: "Перетащи сюда XML и PDF" }), {
    dataTransfer: { files },
  });
  expect(await screen.findByText("Выписки успешно обработаны")).toBeInTheDocument();
  expect(
    screen.getByText("3/3 файлов получили проверенный финансовый результат."),
  ).toBeInTheDocument();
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
  await screen.findByLabelText("Выбрать файлы");
  fireEvent.change(screen.getByLabelText("Выбрать файлы"), {
    target: { files: [file] },
  });

  expect(await screen.findByText("Результат записи не подтверждён")).toBeInTheDocument();
  expect(screen.getByText("Позиции, остаток и сделки XML записаны и перечитаны.")).toBeVisible();
  expect(screen.queryByText(/Подтверждено чтением:/)).not.toBeInTheDocument();
  expect(screen.getByText(/Не подтверждено: Money/)).toBeVisible();
});

it("recovers a lost upload response through GET without replaying POST", async () => {
  mount();
  await screen.findByText("Здесь появятся выписки после загрузки.");
  api.upload.mockRejectedValueOnce(new Error("lost ACK"));
  fireEvent.change(screen.getByLabelText("Выбрать файлы"), {
    target: { files: [new File(["a"], "first.xml")] },
  });
  await screen.findByText("Ответ загрузки не получен; проверь сохранённый результат.");
  api.read.mockResolvedValue(state([source("first.xml")]));
  fireEvent.click(screen.getByRole("button", { name: "Прочитать результат загрузки" }));
  await screen.findByText("Сохранённые файлы подтверждены.");
  expect(api.upload).toHaveBeenCalledTimes(1);
});

it("reads saved warnings after remount and opens existing decisions without dismissing a finding", async () => {
  api.read.mockResolvedValue(state([source("first.xml")]));
  const first = mount();
  await screen.findByText("Не принято в месяц");
  first.unmount();
  const second = mount();
  await screen.findByText("Не принято в месяц");
  fireEvent.click(screen.getByRole("button", { name: "Проверить и принять" }));
  expect(second.onReview).toHaveBeenCalledWith(1, true);
  expect(screen.getByText("Не принято в месяц")).toBeInTheDocument();
  expect(api.upload).not.toHaveBeenCalled();
});

it("requires the original PDF after reload and reuses it in the existing selected-row review", async () => {
  const pdf = source("income.pdf", null);
  api.read.mockResolvedValue(state([pdf]));
  mount();
  await screen.findByRole("button", { name: "Проверить выплаты" });
  fireEvent.click(screen.getByRole("button", { name: "Проверить выплаты" }));
  await screen.findByText(
    "Выбери исходный PDF в зоне загрузки, чтобы проверить и принять его выплаты.",
  );
  api.upload.mockResolvedValueOnce({
    ...state([pdf]),
    results: [{ index: 0, item: pdf, error: null, duplicate: true }],
  });
  fireEvent.change(screen.getByLabelText("Выбрать файлы"), {
    target: { files: [new File(["c"], "income.pdf")] },
  });
  await waitFor(() => expect(api.workflow).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole("button", { name: "Проверить выплаты" }));
  await screen.findByText("Разбор выбранного PDF: income.pdf");
  expect(screen.getAllByLabelText("Выбрать файлы")).toHaveLength(1);
});

it("does not offer uploading in a closed month", async () => {
  api.read.mockResolvedValue(state([{ ...source("first.xml"), state: "financial_data_accepted" }]));
  mount(true);
  await screen.findByText("Принято в месяц");
  expect(screen.queryByLabelText("Выбрать файлы")).not.toBeInTheDocument();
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
  await screen.findByText("Не принято в месяц");
  first.unmount();
  mount();
  await screen.findByText("Не принято в месяц");
  expect(screen.getByRole("button", { name: "Проверить и принять" })).toBeEnabled();
  expect(screen.queryByText(/Нужен разбор файлов/)).not.toBeInTheDocument();
  expect(api.upload).not.toHaveBeenCalled();
  expect(screen.getByText("4_Transfers_unsupported").closest("details")).not.toHaveAttribute(
    "open",
  );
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
  fireEvent.click(screen.getByText("Подробнее о разборе файлов"));
  fireEvent.click(screen.getByText("Подробности источников и исправление сопоставлений"));
  const remarks = await screen.findByRole("region", { name: "Замечания к выпискам" });
  expect(within(remarks).getByRole("heading")).toHaveTextContent("7");
  expect(within(remarks).getAllByRole("listitem")).toHaveLength(7);
  expect(api.upload).not.toHaveBeenCalled();
});

it("shows the witnessed operation and one review action while accepted siblings remain saved", async () => {
  api.read.mockResolvedValue(
    state([
      {
        ...source("IIS"),
        review_issues: [
          {
            code: "source_intake_currency_conflict",
            name: "Synthetic bond",
            isin: "RU000A000001",
            source_account: "IIS",
            date: "2030-01-17",
            amount: "500.00",
            currency: "RUB",
            section: "money",
            ordinal: 2,
          },
        ],
      },
      { ...source("Broker", 2), state: "financial_data_accepted" },
    ]),
  );
  const { onReview } = mount();
  await screen.findByText("Не принято в месяц");
  expect(screen.getByText(/Synthetic bond/)).not.toBeVisible();
  fireEvent.click(screen.getByText("Подробнее о разборе файлов"));
  expect(screen.getByText(/Synthetic bond/)).toBeVisible();
  expect(screen.getByText(/17.01.2030.*Сумма:/)).toBeVisible();
  expect(screen.getAllByRole("button", { name: "Проверить и принять" })).toHaveLength(1);
  expect(screen.getAllByText("Принято в месяц")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Проверить и принять" }));
  expect(onReview).toHaveBeenCalledWith(1, true);
  expect(api.upload).not.toHaveBeenCalled();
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
  fireEvent.change(await screen.findByLabelText("Выбрать файлы"), {
    target: { files: [new File(["xml"], "first.xml")] },
  });

  expect(
    await screen.findByText("Позиции и остаток сохранены; один перевод не обработан."),
  ).toBeVisible();
  expect(screen.queryByText("Подтверждено чтением:")).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("Проверить сведения · 1"));
  expect(screen.getByText("Переводы требуют сверки")).toBeVisible();
  expect(screen.queryByText("5_UFSR_unsupported")).not.toBeInTheDocument();
  expect(screen.queryByText("pending_not_cash")).not.toBeInTheDocument();
});

it("lets the owner explicitly decline one disputed row and reads the saved choice", async () => {
  const item = { ...source("first.xml"), intake_id: 4 };
  api.read.mockResolvedValue(state([item]));
  api.upload.mockResolvedValue({
    ...state([item]),
    results: [{ index: 0, item, error: null }],
  });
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
    title: "Выписки обработаны частично",
    summary: "Факты записаны; одна строка требует решения.",
    files: [
      {
        name: "first.xml",
        status: "partial",
        intakeId: 4,
        summary: "Счёт: позиции 1; остаток 100 ₽; сделки 0; выплаты 0 записано.",
        operationIssues: [
          {
            occurrence: { import_id: 9, ordinal: 7, section: "money" },
            classification: "unknown",
            status: "needs_confirmation",
            requires_confirmation: true,
            review_findings: [],
            existing_payout_candidate_ids: [],
            candidate_kind: "account_cash_in_candidate",
            description: "Пополнение",
            date: "2030-01-15",
            signed_amount: "1000.00",
            currency: "RUB",
            reasons: ["specific_money_review_required"],
          },
        ],
      },
    ],
  });
  mount();
  fireEvent.change(await screen.findByLabelText("Выбрать файлы"), {
    target: { files: [new File(["xml"], "first.xml")] },
  });
  fireEvent.click(await screen.findByText("Спорные денежные операции · 1"));
  expect(await screen.findByText(/Пополнение · 15\.01\.2030/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Не принимать" }));
  await waitFor(() =>
    expect(api.decline).toHaveBeenCalledWith(4, `money:4:money:7:${"a".repeat(64)}`),
  );
  expect(await screen.findByText("Не записана по твоему решению.")).toBeVisible();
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
