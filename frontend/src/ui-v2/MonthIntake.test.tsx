import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { apiMultipart } from "../api/client";
import { IntakeFiles, useSelectedBrokerFiles } from "./IntakeFiles";
import { MonthIntake } from "./MonthIntake";

vi.mock("../api/client", () => ({ apiMultipart: vi.fn(), subscribeApiWrites: () => () => {} }));
const preview = vi.mocked(apiMultipart);
const diary = { known: null, total: null, pending: 0, unresolved: false };
const result = {
  month_id: 2,
  month: "2030-03",
  closed: false,
  revision: "a",
  accounts: [],
  not_seen: [],
  before: diary,
  after: diary,
  report: { total: null, basis: "manual", changed: false, partial: null },
  checks: [],
  incomes: [],
  documents: [{ file: 1, source: "alfa_csv", status: "new" }],
};
function Broker() {
  const selected = useSelectedBrokerFiles(2);
  return (
    <p>
      Сверка {selected.originals.length}, загрузка {selected.load.length}
    </p>
  );
}
function setup(closed = false) {
  render(
    <MemoryRouter initialEntries={["/v2/close?month=2"]}>
      <IntakeFiles>
        <Routes>
          <Route
            path="/v2/close"
            element={
              <>
                <MonthIntake id={2} month="2030-03" closed={closed} />
                <Broker />
              </>
            }
          />
        </Routes>
      </IntakeFiles>
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByText(/Сверить выписки за месяц/));
}
function file(name: string, path?: string) {
  const f = new File(["synthetic"], name);
  if (path) Object.defineProperty(f, "webkitRelativePath", { value: path });
  return f;
}
const choose = (files: File[]) =>
  fireEvent.change(screen.getByLabelText("Папка за месяц"), { target: { files } });
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});
it("shows valuation gaps and routes to existing checks without writing in a closed month", async () => {
  preview.mockResolvedValueOnce({
    ...result,
    closed: true,
    documents: [],
    valuations: {
      as_of: "2030-03-31",
      gold: [
        {
          name: "Золото",
          account: "Сейф",
          account_id: 4,
          instrument_id: 7,
          value_rub: "5300.22",
          price_date: "2030-03-31",
          confirmed_through: "2030-02-28",
          gap_from: "2030-03-01",
          gap_to: "2030-03-31",
          gaps: ["history_gap"],
          can_preview_extension: true,
          history_result_rub: "120.01",
          history_result_date: "2030-02-28",
        },
      ],
      bonds: [
        {
          name: "Выпуск",
          account: "ИИС",
          account_id: 5,
          instrument_id: 8,
          value_rub: "1000.32",
          gaps: ["statement_basis", "accrued_unit", "schedule"],
          checks: ["xml_pdf"],
        },
      ],
    },
  });
  setup(true);
  fireEvent.click(screen.getByText("Сверить уже загруженное"));
  await screen.findByText(/История подтверждена по 28.02.2030.*01.03.2030.*31.03.2030/);
  expect(screen.getByText(/Результат за доступную историю/)).toBeVisible();
  expect(screen.getByText(/Проверить продление/)).toHaveAttribute(
    "href",
    "/v2/returns?capital_account=4&gold_instrument=7#returns-gold",
  );
  fireEvent.click(screen.getByText(/позиций для проверки/));
  expect(screen.getByText(/входит ли НКД.*НКД на бумагу.*график выплат/)).toBeVisible();
  expect(screen.getByText(/сверь исходные XML/)).toBeVisible();
  expect(screen.getByText(/Проверить справочник/)).toHaveAttribute(
    "href",
    "/v2/data/files#files-exports-title",
  );
  expect(preview).toHaveBeenCalledTimes(1);
});
it("sends bare filenames and carries only new files into a resumable broker upload", async () => {
  preview.mockResolvedValueOnce({
    ...result,
    documents: [
      { file: 1, source: "mybroker_xml", status: "current" },
      { file: 2, source: "mybroker_xml", status: "new" },
      { file: 3, source: "investment_pdf", status: "new" },
    ],
  });
  setup();
  choose([
    file("a.xml", "folder/a.xml"),
    file("b.xml", "folder/b.xml"),
    file("report.pdf", "folder/report.pdf"),
    file("extra.csv", "folder/sub/extra.csv"),
    file("note.txt"),
  ]);
  await screen.findByText(/Пропущено файлов других/);
  const [path, form] = preview.mock.calls[0];
  expect(path).toBe("/api/months/2/intake/preview");
  expect(
    form.getAll("files").map((f) => [(f as File).name, (f as File).webkitRelativePath || ""]),
  ).toEqual([
    ["a.xml", ""],
    ["b.xml", ""],
    ["report.pdf", ""],
  ]);
  fireEvent.click(screen.getByText(/Сверить комплект/));
  await screen.findByText("Сверка 3, загрузка 2");
  expect(preview).toHaveBeenCalledTimes(1);
});
it("drops an obsolete response and keeps closed months read only", async () => {
  let finish!: (value: unknown) => void;
  preview
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    )
    .mockResolvedValueOnce({ ...result, closed: true });
  setup(true);
  choose([file("old.csv")]);
  choose([file("current.csv")]);
  expect(preview.mock.calls[0][2]?.aborted).toBe(true);
  await screen.findByText(/только сравнение/);
  finish(result);
  await waitFor(() => expect(screen.getByText(/current.csv/)).toBeVisible());
  expect(screen.queryByText(/old.csv/)).toBeNull();
  expect(screen.queryByText(/Проверить в дневнике/)).toBeNull();
});
it("clears earlier choices when unsupported files replace the selection", async () => {
  preview.mockResolvedValueOnce(result);
  setup();
  choose([file("a.csv")]);
  await screen.findByText(/Проверить в дневнике/);
  choose([file("skip.txt")]);
  expect(screen.getByRole("alert")).toHaveTextContent("Нет выписок");
  expect(screen.queryByText(/Проверить в дневнике/)).toBeNull();
  expect(preview).toHaveBeenCalledTimes(1);
});
