import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import SpendingImportPage from "./SpendingImportPage";

vi.mock("../UiV2Shell", () => ({
  UiV2Shell: ({ header, children }: { header: ReactNode; children: ReactNode }) => (
    <>
      {header}
      {children}
    </>
  ),
}));
afterEach(() => vi.unstubAllGlobals());

const jan = "2021-01";
const feb = "2021-02";
const csv = (name: string) => new File(["synthetic"], name, { type: "text/csv" });
const saved = {
  month: jan,
  loaded: true,
  has_statement: true,
  has_manual: false,
  included_sources: ["alfa_csv"],
  open_exceptions: { count: 2 },
};
const receipt = { month: saved, added: 2, changed: 0, removed: 1 };
const button = (name: string) => screen.getByRole("button", { name });
const consent = () => screen.getByRole("checkbox", { name: /Понимаю/ });

function setup(
  extra: (path: string, body: RequestInit["body"]) => Promise<Response>,
  previewExtra?: () => object,
) {
  const requests: string[] = [];
  const previews: string[] = [];
  let retry = false;
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
    const route = path.replace("/api/spending/", "");
    requests.push(`${init.method ?? "GET"} ${route}`);
    if (route === "categories") return Response.json([]);
    if (route.startsWith("exceptions?")) return Response.json({ items: [] });
    if (route === "history/inspect" || route === "preview") {
      const body = init.body as FormData;
      const file = body.get("statement") as File;
      if (route === "history/inspect") {
        if (Array.from(body.keys()).join(",") !== "statement") throw new Error();
        if (file.name === "retry.csv" && !retry) {
          retry = true;
          throw new Error();
        }
        const problem = file.name === "bad.csv" ? "multiple_months" : null;
        return Response.json({
          month: problem ? null : file.name === "later.csv" ? feb : jan,
          row_count: 2,
          problem,
        });
      }
      const month = body.get("month");
      previews.push(`${month} ${file.name} ${body.has("manual")}`);
      return Response.json({
        month,
        preview_id: month,
        applicable: true,
        exceptions: [],
        file_errors: [],
        sets: [{ kind: "statement", label: "Счёт", removed_items: [], removed: 1 }],
        coverage: { full: true },
        out_of_month: { count: 0 },
        entry_links: [],
        technical: { count: 0 },
        processing: { count: 0 },
        removed: 1,
        blocking: { needs_removal_confirmation: true },
        ...previewExtra?.(),
      });
    }
    return extra(route, init.body);
  });
  const client = new QueryClient();
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/v2/spending/import?month=2020-06"]}>
        <SpendingImportPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const select = (...names: string[]) =>
    fireEvent.change(screen.getByLabelText("Выбрать несколько выписок"), {
      target: { files: names.map(csv) },
    });
  return { requests, previews, select, client };
}

it("waits for readback before previewing the next month and resets removal consent", async () => {
  let release!: (value: Response) => void;
  const readback = new Promise<Response>((resolve) => {
    release = resolve;
  });
  const { requests, previews, select } = setup(async (path) =>
    path === `months/${jan}` ? readback : Response.json(receipt),
  );
  select("later.csv", "first.csv");
  await screen.findByText("Что изменится в январе 2021");
  expect(button("Применить")).toBeDisabled();
  fireEvent.click(consent());
  fireEvent.click(button("Применить"));
  expect(await screen.findByText("Применяем…")).toBeDisabled();
  expect(button("Пропустить месяц")).toBeDisabled();
  expect(previews).toEqual([`${jan} first.csv false`]);
  fireEvent.click(screen.getByText("← К расходам"));
  expect(await screen.findByRole("alertdialog")).toHaveTextContent(
    "Сохранение ещё не подтверждено",
  );
  fireEvent.click(button("Остаться"));
  release(Response.json(saved));
  await screen.findByText("Что изменится в феврале 2021");
  expect(previews).toEqual([`${jan} first.csv false`, `${feb} later.csv false`]);
  expect(requests).toContain(`GET months/${jan}`);
  expect(consent()).not.toBeChecked();
  expect(button("Применить")).toBeDisabled();
  fireEvent.click(button("Пропустить месяц"));
  expect(screen.getByRole("link", { name: "Открыть расходы" })).toHaveAttribute(
    "href",
    `/v2/spending?month=${jan}`,
  );
  expect(screen.getByText("Пропущено")).toBeVisible();
});

it("isolates invalid files and duplicate months without losing the active draft", async () => {
  const { previews, select } = setup(async () => Response.error());
  select("bad.csv", "first.csv", "duplicate.csv", "later.csv");
  await screen.findByText("Что изменится в феврале 2021");
  expect(screen.getAllByText("Несколько выписок за один месяц")).toHaveLength(2);
  expect(screen.getByText("Операции за несколько месяцев")).toBeVisible();
  fireEvent.click(button("Показать проблемы (3)"));
  expect(document.activeElement).toHaveTextContent("bad.csv");
  fireEvent.click(consent());
  fireEvent.click(button("Убрать duplicate.csv"));
  expect(consent()).toBeChecked();
  expect(previews).toEqual([`${feb} later.csv false`]);
  fireEvent.click(button("Пропустить месяц"));
  fireEvent.click(button("Пропустить"));
  await screen.findByText("Что изменится в январе 2021");
  expect(previews.at(-1)).toEqual(`${jan} first.csv false`);
  expect(consent()).not.toBeChecked();
  fireEvent.click(screen.getByText("← К расходам"));
  expect(await screen.findByRole("alertdialog")).toHaveTextContent("Выйти из загрузки истории?");
});

it("retries inspection and uses only the receipt after a lost Apply response", async () => {
  const { requests, select, client } = setup(async (path) => {
    if (path.endsWith("/apply")) throw new Error();
    return Response.json(receipt);
  });
  const comparison = ["closed-report-comparison"];
  const basic = [...comparison, "without-explanation"];
  client.setQueryData(comparison, {});
  client.setQueryData(basic, {});
  select("retry.csv");
  fireEvent.click(await screen.findByRole("button", { name: "Повторить retry.csv" }));
  await screen.findByText("Что изменится в январе 2021");
  expect(client.getQueryData(comparison)).toEqual({});
  fireEvent.click(consent());
  fireEvent.click(button("Применить"));
  const verify = await screen.findByRole("button", { name: "Проверить сохранение ещё раз" });
  expect(client.getQueryData(comparison)).toBeUndefined();
  expect(client.getQueryData(basic)).toEqual({});
  fireEvent.click(verify);
  await screen.findByText("Сохранено 1 из 1");
  expect(screen.getByText("Альфа")).toBeVisible();
  expect(requests.filter((path) => path.endsWith("/apply"))).toEqual([`POST preview/${jan}/apply`]);
  expect(requests).toContain(`GET preview/${jan}/result`);
  await userEvent.click(screen.getByRole("link", { name: "Разобрать (2)" }));
  fireEvent.click(await screen.findByRole("button", { name: "Загрузить заново" }));
  expect(await screen.findByLabelText("Выбрать несколько выписок")).toBeVisible();
  expect(requests.filter((path) => path === "POST history/inspect")).toHaveLength(2);
});

it("starts a new preview if a late duplicate replaces a skipped draft", async () => {
  const { previews, select } = setup(async () => Response.error());
  select("retry.csv", "first.csv");
  await screen.findByText("Что изменится в январе 2021");
  fireEvent.click(consent());
  fireEvent.click(button("Повторить retry.csv"));
  await screen.findAllByText("Несколько выписок за один месяц");
  expect(button("Применить")).toBeDisabled();
  fireEvent.click(button("Пропустить месяц"));
  fireEvent.click(button("Пропустить"));
  await screen.findByText("Что изменится в январе 2021");
  expect(previews).toEqual([`${jan} first.csv false`, `${jan} retry.csv false`]);
  expect(consent()).not.toBeChecked();
});

it("does not offer to overwrite a month already saved when inspection is retried", async () => {
  const { previews, select } = setup(async (path) =>
    Response.json(path.endsWith("/apply") ? receipt : saved),
  );
  select("retry.csv", "first.csv");
  await screen.findByText("Что изменится в январе 2021");
  fireEvent.click(consent());
  fireEvent.click(button("Применить"));
  await screen.findByText("Сохранено 1 из 2");
  fireEvent.click(button("Повторить retry.csv"));
  await screen.findByText("Несколько выписок за один месяц");
  expect(screen.getByText("Сохранено")).toBeVisible();
  expect(previews).toEqual([`${jan} first.csv false`]);
  expect(screen.queryByRole("button", { name: "Применить" })).toBeNull();
});

it("drops older review counts when another month may have changed merchant rules", async () => {
  const { select } = setup(async (path) => {
    const month = { ...saved, month: path.includes(feb) ? feb : jan };
    return Response.json(path.endsWith("/apply") ? { ...receipt, month } : month);
  });
  select("first.csv", "later.csv");
  for (const title of ["Что изменится в январе 2021", "Что изменится в феврале 2021"]) {
    await screen.findByText(title);
    fireEvent.click(consent());
    fireEvent.click(button("Применить"));
  }
  await screen.findByText("Сохранено 2 из 2");
  expect(screen.getByRole("link", { name: "Открыть" })).toHaveAttribute(
    "href",
    `/v2/spending?month=${jan}`,
  );
  expect(screen.getByRole("link", { name: "Разобрать (2)" })).toHaveAttribute(
    "href",
    `/v2/spending/import?month=${feb}&review=1`,
  );
});

it.each(["unchanged", "occupied", "recurrence removed"])(
  "restores compatible links in order after a lost response (%s)",
  async (changed) => {
    const ids: number[] = [];
    const remembered: boolean[] = [];
    const match = {
      id: "entry:4",
      expense_entry_id: 4,
      recurring: changed === "recurrence removed",
      group: "entry_link",
      category: "Продукты",
      amount: { amount: "500.00" },
      candidates: [
        { id: 1, description: "Покупка", amount_kopecks: 50000, operation_date: "2021-01-02" },
      ],
    };
    const link = (id: number) => ({
      expense_entry_id: id,
      automatic: true,
      entry_category: "Продукты",
      operation_ids: [id],
      diary_amount: { amount: "500.00" },
      month_amount: { amount: "800.00" },
    });
    const { select } = setup(
      async (_path, body) => {
        const decision = JSON.parse(String(body)).entry_links[0];
        ids.push(decision.expense_entry_id);
        if (decision.action === "link") remembered.push(decision.remember);
        if (ids.length === 3) throw new Error();
        return Response.json({
          preview_id: jan,
          month: jan,
          applicable: true,
          exceptions:
            ids.at(-1) === 1 ? [{ ...match, recurring: match.recurring && ids.length === 1 }] : [],
          file_errors: [],
          sets: [{ kind: "statement", label: "Счёт", removed_items: [], removed: 0 }],
          entry_links: [link(2)],
          coverage: { full: true },
          out_of_month: { count: 0 },
          technical: { count: 0 },
          processing: { count: 0 },
          blocking: { needs_removal_confirmation: false },
        });
      },
      () => ({
        exceptions: [{ ...match, recurring: match.recurring && !ids.length }],
        entry_links: [
          {
            ...link(changed === "occupied" && ids.length ? 3 : 1),
            confirmed: true,
            operation_ids: [1],
          },
          link(2),
        ],
      }),
    );
    select("first.csv");
    fireEvent.click(await screen.findByText("Связано автоматически: 2"));
    fireEvent.click(screen.getAllByRole("button", { name: "Отменить связь" })[0]);
    await screen.findByText("Связано автоматически: 1");
    fireEvent.click(button("Пропустить месяц"));
    fireEvent.click(button("Остаться"));
    fireEvent.click(screen.getByRole("radio", { name: "Это она" }));
    await screen.findByText(/✓ Это она/);
    fireEvent.click(button("Отменить связь"));
    fireEvent.click(await screen.findByRole("button", { name: "Проверить заново" }));
    if (changed !== "unchanged") await screen.findByText("Не все решения перенесены");
    if (changed === "occupied") {
      expect(ids).toEqual([1, 4, 2]);
      return;
    }
    await waitFor(() => expect(button("Применить")).toBeEnabled());
    if (changed === "recurrence removed") {
      expect(ids).toEqual([1, 4, 2, 1]);
      fireEvent.click(screen.getByRole("radio", { name: "Это она" }));
      await screen.findByText(/✓ Это она/);
      expect(remembered).toEqual([true, false]);
    }
    expect(ids).toEqual([1, 4, 2, 1, 4]);
  },
);

it("keeps the existing single-month form once a file is selected", () => {
  setup(async () => Response.error());
  fireEvent.change(screen.getByLabelText("Выписка Альфа-Банка (CSV) или Сбера (PDF)"), {
    target: { files: [csv("first.csv")] },
  });
  expect(screen.queryByLabelText("Выбрать несколько выписок")).toBeNull();
  expect(screen.getByLabelText("Ручной файл (.md)")).toBeEnabled();
  expect(button("Проверить")).toBeEnabled();
});

it("sends a Sber PDF through the monthly form and previews controls without changing report income", async () => {
  const money = (amount: string) => ({ amount, currency: "RUB" });
  const { previews } = setup(
    async () => Response.error(),
    () => ({
      statement_coverage: [
        {
          source: "sber_pdf",
          label: "Сбер ··0000",
          periods: [{ from: "2020-06-01", to: "2020-06-15" }],
          full: false,
        },
      ],
      sets: [
        {
          kind: "statement",
          label: "Сбер ··0000",
          removed_items: [],
          removed: 0,
          added: 3,
          control: {
            opening: money("100.00"),
            credits: money("600.00"),
            debits: money("300.00"),
            closing: money("400.00"),
          },
          income_by_kind: { salary: money("500.00"), travel_reimbursement: money("100.00") },
        },
      ],
    }),
  );
  const input = screen.getByLabelText("Выписка Альфа-Банка (CSV) или Сбера (PDF)");
  expect(input).toHaveAttribute("accept", ".csv,.pdf");
  await userEvent.upload(
    input,
    new File(["%PDF-synthetic"], "monthly.PDF", { type: "application/pdf" }),
  );
  fireEvent.click(button("Проверить"));
  await screen.findByText(/Сверка выписки/);
  expect(previews).toEqual(["2020-06 monthly.PDF false"]);
  expect(screen.getByText(/01.06–15.06 · частично/)).toBeVisible();
  expect(screen.getByText(/Зарплата/)).toHaveTextContent("500");
  expect(screen.getByText(/Возмещение командировочных/)).toHaveTextContent("100");
  expect(screen.getByText(/Доходы в отчёте за месяц не изменятся/)).toBeVisible();
});

it("requires separate consent for an isolated Sber closing mismatch and resets on recheck", async () => {
  const rub = (amount: string) => ({ amount, currency: "RUB" });
  let applied: unknown;
  setup(
    async (route, body) => {
      if (route.endsWith("/apply")) applied = JSON.parse(String(body));
      return Response.error();
    },
    () => ({
      revision: "current",
      coverage: { full: false },
      sets: [
        {
          kind: "statement",
          label: "Сбер ··0000",
          removed_items: [],
          removed: 0,
          added: 3,
          control: {
            opening: rub("100.00"),
            credits: rub("1000.00"),
            debits: rub("75.40"),
            closing: rub("1024.60"),
          },
          closing_mismatch: {
            bank: rub("1030.00"),
            ledger: rub("1024.60"),
            difference: rub("-5.40"),
            page: 1,
            operation: 1,
          },
        },
      ],
      blocking: { needs_partial_confirmation: true, needs_removal_confirmation: false },
    }),
  );
  await userEvent.upload(
    screen.getByLabelText("Выписка Альфа-Банка (CSV) или Сбера (PDF)"),
    new File(["%PDF-synthetic"], "synthetic.pdf", { type: "application/pdf" }),
  );
  fireEvent.click(button("Проверить"));
  await screen.findByText(/Конечный остаток в шапке/);
  expect(screen.getByText(/По строкам всего документа/)).toHaveTextContent("5,40");
  const approval = () => screen.getByRole("checkbox", { name: /Принимаю проверенные операции/ });
  expect(button("Применить")).toBeDisabled();
  fireEvent.click(approval());
  expect(button("Применить")).toBeEnabled();
  fireEvent.click(button("Проверить"));
  await waitFor(() => expect(button("Проверить")).toBeEnabled());
  expect(approval()).not.toBeChecked();
  fireEvent.click(approval());
  fireEvent.click(button("Применить"));
  await waitFor(() =>
    expect(applied).toMatchObject({ confirm_partial: true, revision: "current" }),
  );
});

it("changes only selected holds, sends latest revision, and rereads after a lost result", async () => {
  const items = ["Трамвай", "Маркет"].map((description, i) => ({
    id: i + 1,
    source: "alfa_csv",
    operation_date: "2021-01-20",
    description,
    amount_kopecks: 10000,
    currency: "RUR",
    fingerprint: "same",
    ordinal: i + 1,
  }));
  let current = items.map(() => null as string | null);
  const draft = () => ({
    month: jan,
    preview_id: "synthetic",
    revision: JSON.stringify(current),
    applicable: true,
    exceptions: [],
    file_errors: [],
    sets: [{ kind: "statement", label: "Альфа", removed_items: [], removed: 0 }],
    coverage: { full: true },
    out_of_month: { count: 0 },
    entry_links: [],
    technical: { count: 0 },
    processing: { count: 2 },
    pending_items: items.map((row, i) => ({ ...row, pending_decision: current[i] })),
    blocking: { needs_removal_confirmation: false },
  });
  let writes = 0;
  const bodies: unknown[] = [];
  const { select, requests } = setup(async (route, body) => {
    if (route.endsWith("/decisions")) {
      const answer = JSON.parse(String(body));
      bodies.push(answer);
      current = current.map(
        (value, i) =>
          answer.pending.find((item: { ordinal: number }) => item.ordinal === i + 1)?.action ??
          value,
      );
      return Response.json(draft());
    }
    if (route.endsWith("/apply")) {
      writes++;
      bodies.push(JSON.parse(String(body)));
      throw new Error("response lost");
    }
    if (route.endsWith("/result")) return Response.json(receipt);
    return Response.error();
  }, draft);
  select("first.csv");
  await screen.findByText(/Платежи в обработке · 2/);
  expect(button("Принять в расходы")).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", { name: /Трамвай/ }));
  fireEvent.click(button("Исключить"));
  await screen.findByText("Исключён");
  expect(bodies[0]).toEqual({
    revision: "[null,null]",
    pending: [{ action: "exclude", ordinal: 1, fingerprint: "same" }],
  });
  fireEvent.click(screen.getByRole("checkbox", { name: /Выбрать все платежи/ }));
  fireEvent.click(button("Принять в расходы"));
  await waitFor(() => expect(screen.getAllByText("Принят")).toHaveLength(2));
  expect(bodies[1]).toEqual({
    revision: JSON.stringify(["exclude", null]),
    pending: [
      { action: "accept", ordinal: 1, fingerprint: "same" },
      { action: "accept", ordinal: 2, fingerprint: "same" },
    ],
  });
  fireEvent.click(button("Применить"));
  await screen.findByText("Проверить сохранение ещё раз");
  expect(bodies[2]).toMatchObject({ revision: JSON.stringify(["accept", "accept"]) });
  fireEvent.click(button("Проверить сохранение ещё раз"));
  await waitFor(() => expect(requests).toContain("GET preview/synthetic/result"));
  expect(writes).toBe(1);
});

it.each([
  ["sber_format", "Не удалось прочитать выписку Сбера"],
  ["sber_balance", "Суммы в выписке Сбера не сходятся"],
  ["sber_period", "Проверь период выписки Сбера"],
])("explains %s on the upload form", async (code, title) => {
  setup(
    async () => Response.error(),
    () => ({
      applicable: false,
      sets: [],
      file_errors: [{ file: "statement", code, page: 2, operation: 4 }],
    }),
  );
  fireEvent.change(screen.getByLabelText("Выписка Альфа-Банка (CSV) или Сбера (PDF)"), {
    target: { files: [new File(["%PDF-synthetic"], "invalid.pdf")] },
  });
  fireEvent.click(button("Проверить"));
  await screen.findByText(title);
  if (code === "sber_period") {
    expect(screen.getByText(/Для каждого месяца можно загрузить тот же PDF/)).toBeVisible();
  }
  expect(screen.queryByText(/колонок выписки Альфа-Банка/)).toBeNull();
});
