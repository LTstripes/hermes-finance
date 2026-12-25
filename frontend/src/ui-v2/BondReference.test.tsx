import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { apiMultipart, apiRequest } from "../api/client";
import type { SourceReportPreview } from "../api/sourceReportPreview";
import { saveThreshold, savedThreshold } from "../lib/bondThreshold";
import {
  type Card,
  type Coverage,
  display,
  type Position,
  type Schedule,
} from "./bondReferenceModel";
import { BondReference } from "./BondReference";

vi.mock("../api/client", async (original) => ({
  ...(await original<typeof import("../api/client")>()),
  apiRequest: vi.fn(),
  apiMultipart: vi.fn(),
}));

function response(early = false): Coverage {
  return {
    as_of: "2030-01-31",
    counts: { partial: 1 },
    records: [
      {
        isin: "RU000SYN0012",
        name: "Учебная облигация",
        status: "partial",
        next_rating_check: "2030-03-31",
        agency_review_due_on: "2030-02-20",
        drop_threshold_percent: early ? 5 : null,
        checked_on: "2030-02-02",
        current: {
          "rating.issue.agency": {
            object: "issue",
            agency: "Агентство",
            value: "A",
            scale: "РФ",
            date: "2030-01-10",
            outlook: "Стабильный",
            outlook_date: "2030-01-11",
            review_due_on: "2030-02-20",
          },
          "rating.issuer.agency": {
            object: "issuer",
            agency: "Агентство",
            value: "BBB",
            scale: "РФ",
            date: "2030-01-15",
          },
        },
        known_at_snapshot: { values: {} },
        provider: {},
        provider_checked_on: null,
        subsequent_observations: { values: {} },
        provider_ratings: [],
        missing: ["verify_rating_scope"],
        history: [],
        positions: [
          {
            holding: 1,
            account_name: "Первый счёт",
            confirmed_quote: null,
            basis: {
              dirty_unit_kopecks: null,
              reported_value_kopecks: 90000,
              clean_unit_kopecks: null,
              accrued_unit_kopecks: null,
              currency: "RUB",
              price_date: "2030-01-31",
              basis: "unknown",
              source: "broker_statement_native",
              reason_codes: [],
            },
            price_signal: {
              status: early ? "early_check_due" : "threshold_unavailable",
              evaluated_on: "2030-02-02",
              rating_checked_on: "2030-01-15",
              early_rating_check: early ? true : null,
              reason_codes: [] as string[],
              comparison_basis: "independent_quotes",
              clean_price_change_percent: "-5.1250",
              clean_price_drop_percent: "5.1250",
              previous_price_date: "2029-12-31",
            },
            yields: [
              {
                type: "maturity",
                percent: null,
                evidence_basis: "retrospective_published",
                reason_codes: [
                  "accrued_interest_missing",
                  "dated_nominal_missing",
                  "amortization_unverified",
                ],
              },
              {
                type: "offer",
                percent: null,
                evidence_basis: "as_of_snapshot",
                reason_codes: [
                  "accrued_interest_missing",
                  "dated_nominal_missing",
                  "offer_window_unverified",
                ],
              },
            ],
          },
        ],
      },
    ],
  };
}

function mount() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <BondReference monthId={1} />
    </QueryClientProvider>,
  );
}
afterEach(() => {
  vi.restoreAllMocks();
  sessionStorage.clear();
  localStorage.removeItem("hermes.bonds.ratingCheckDrop");
  vi.resetAllMocks();
});

it("shows both yield explanations, separate rating scopes and a local threshold after reload", async () => {
  const user = userEvent.setup();
  vi.mocked(apiRequest).mockImplementation(async (path) =>
    response(String(path).includes("drop_threshold_percent=5")),
  );
  const page = mount();
  await user.click(await screen.findByText(/Облигации · 1/));
  await user.click(await screen.findByRole("button", { name: "Учебная облигация" }));
  expect(screen.getByText(/Для обеих доходностей/)).toHaveTextContent(
    "нет НКД, нет остаточного номинала",
  );
  expect(screen.getByText("не проверена амортизация")).toBeVisible();
  expect(screen.getByText("не подтверждено окно предъявления")).toBeVisible();
  expect(screen.getByText(/Ретроспективная оценка/)).toBeVisible();
  expect(screen.getByText(/Выпуск · Агентство · A/)).toHaveTextContent("шкала РФ");
  expect(screen.getByText(/Выпуск · Агентство · A/)).toHaveTextContent(
    "прогноз Стабильный · от 11.01.2030 · срок пересмотра агентством 20.02.2030",
  );
  expect(screen.getByText(/квартальная сверка/)).toHaveTextContent(
    "квартальная сверка 31.03.2030 · пересмотр агентством 20.02.2030",
  );
  expect(screen.getByText(/Эмитент · Агентство · BBB/)).toBeVisible();
  expect(screen.getByText(/Сверь объект и шкалу/)).toBeVisible();
  const select = screen.getByLabelText(/Досрочно проверить рейтинг/);
  expect(select).toHaveValue("");
  await user.selectOptions(select, "5");
  expect(await screen.findByText(/Проверь рейтинг досрочно/)).toHaveTextContent("−5,1250%");
  expect(screen.getByText(/Проверь рейтинг досрочно/)).toHaveTextContent("порог 5%");
  page.unmount();
  mount();
  expect(await screen.findByLabelText(/Досрочно проверить рейтинг/)).toHaveValue("5");
  await user.selectOptions(screen.getByLabelText(/Досрочно проверить рейтинг/), "off");
  expect(savedThreshold()).toBe("off");
  expect(vi.mocked(apiRequest).mock.lastCall?.[0]).toContain("drop_threshold_percent=off");
  expect(screen.queryByText(/Проверь рейтинг досрочно/)).not.toBeInTheDocument();
  expect(vi.mocked(apiRequest).mock.calls.every(([_, options]) => !options?.method)).toBe(true);
});

it.each([
  ["not_comparable", "нет позиции в соседних закрытых месяцах"],
  ["below_threshold", "Порог снижения не достигнут"],
  ["already_checked", "Рейтинг уже проверен 01.02.2030"],
])("explains %s without an early alert", async (status, text) => {
  const data = response(true);
  const signal = data.records[0].positions[0].price_signal;
  Object.assign(signal, {
    status,
    rating_checked_on: "2030-02-01",
    early_rating_check: status === "not_comparable" ? null : false,
    comparison_basis: status === "not_comparable" ? null : "position_prices",
    clean_price_change_percent: status === "not_comparable" ? null : "-3.0000",
    clean_price_drop_percent: status === "not_comparable" ? null : "3.0000",
    reason_codes: status === "not_comparable" ? ["previous_snapshot_missing"] : [],
  });
  localStorage.setItem("hermes.bonds.ratingCheckDrop", "5");
  vi.mocked(apiRequest).mockResolvedValue(data);
  mount();
  await userEvent.click(await screen.findByText(/Облигации · 1/));
  await userEvent.click(await screen.findByRole("button", { name: "Учебная облигация" }));
  const region = within(screen.getByRole("region", { name: "Первый счёт" }));
  expect(region.getByText(text, { exact: false })).toHaveTextContent("порог 5%");
  if (status !== "not_comparable")
    expect(region.getByText(text, { exact: false })).toHaveTextContent("цены из позиций");
  expect(screen.queryByText(/Проверь рейтинг досрочно/)).not.toBeInTheDocument();
});

it("keeps the selected threshold for downloads when storage is unavailable", async () => {
  const blocked = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("Synthetic blocked storage");
  });
  try {
    vi.mocked(apiRequest).mockImplementation(async (path) =>
      response(String(path).includes("drop_threshold_percent=5")),
    );
    const page = mount();
    await userEvent.click(await screen.findByText(/Облигации · 1/));
    await userEvent.selectOptions(screen.getByLabelText(/Досрочно проверить рейтинг/), "5");
    expect(await screen.findByText(/Выбор действует до перезагрузки/)).toBeVisible();
    page.unmount();
    expect(savedThreshold()).toBe("5");
  } finally {
    blocked.mockRestore();
    saveThreshold("off");
  }
});

it("can retry a failed read without posting a package", async () => {
  vi.mocked(apiRequest)
    .mockRejectedValueOnce(new Error("Synthetic"))
    .mockResolvedValueOnce(response());
  mount();
  await userEvent.click(await screen.findByRole("button", { name: "Повторить" }));
  expect(await screen.findByText(/Облигации · 1/)).toBeVisible();
});

it("shows a PDF comparison only as a price signal, separately from valuation and yields", async () => {
  const data = response(true);
  data.records[0].positions[0].price_signal.comparison_basis = "alfa_pdf_prices";
  vi.mocked(apiRequest).mockResolvedValue(data);
  mount();
  await userEvent.click(await screen.findByText(/Облигации · 1/));
  await userEvent.click(await screen.findByRole("button", { name: "Учебная облигация" }));
  const account = screen.getByRole("region", { name: "Первый счёт" });
  expect(account).toHaveTextContent(
    "−5,1250% · 31.12.2029 → 31.01.2030 · цены из PDF Альфы · Проверь рейтинг досрочно · порог 5%",
  );
  expect(account).toHaveTextContent("Без НКД—НКД на бумагу—Полная цена—");
  expect(account).toHaveTextContent("нет НКД, нет остаточного номинала");
});

it.each([
  ["alfa_pdf_price_missing", "для сравнения нужны обе цены из PDF"],
  ["alfa_pdf_price_unverified", "не удалось подтвердить цену по PDF"],
  ["alfa_pdf_price_conflict", "данные PDF расходятся с позицией"],
])("explains %s in the table and the card", async (code, message) => {
  const card = bond("Бумага", "RU000SYN0012", null, null, null, null);
  card.positions[0].price_signal.reason_codes = [code];
  const table = await overview(card);
  expect(table.getByText(message)).toBeVisible();
  await userEvent.click(table.getByRole("button", { name: "Бумага" }));
  expect(screen.getByRole("region", { name: "Брокерский" })).toHaveTextContent(
    `Сравнение цен без НКД недоступно · ${message}`,
  );
  expect(screen.queryByText(/Проверь рейтинг досрочно/)).not.toBeInTheDocument();
});

function bond(
  name: string,
  isin: string,
  coupon: string | null,
  maturity: string | null,
  percent: string | null,
  change: string | null,
): Card {
  const card = response().records[0];
  card.name = name;
  card.isin = isin;
  card.missing = ["group", "provider_rating_without_value"];
  card.provider_ratings = [{ agency: "Агентство", rating: "" }];
  const terms = card.known_at_snapshot.values;
  if (coupon != null) terms.coupon_rate_percent = coupon;
  if (maturity != null) terms.maturity_date = maturity;
  terms.offer_status = "none";
  const p = card.positions[0];
  p.account_name = "Брокерский";
  p.basis.reason_codes = ["bond_valuation_basis_unknown"];
  if (percent != null)
    p.confirmed_quote = {
      price_date: "2030-01-31",
      source: "confirmed_quote",
      basis: "clean",
      clean_unit_kopecks: 85000,
      accrued_unit_kopecks: 150,
      dirty_unit_kopecks: 85150,
    };
  p.yields = [
    {
      type: "maturity",
      percent,
      evidence_basis: "as_of_snapshot",
      reason_codes: percent != null ? [] : ["full_unit_price_missing"],
    },
    {
      type: "offer",
      percent: null,
      evidence_basis: "as_of_snapshot",
      reason_codes: ["offer_not_applicable"],
    },
  ];
  Object.assign(p.price_signal, {
    comparison_basis: change == null ? null : "independent_quotes",
    clean_price_change_percent: change,
    clean_price_drop_percent: null,
    previous_price_date: change == null ? null : "2029-12-31",
    reason_codes: change == null ? ["dated_quote_missing"] : [],
  });
  return card;
}

function copyPosition(position: Position) {
  return { ...structuredClone(position), holding: 2, account_name: "ИИС" };
}

async function overview(...records: Card[]) {
  vi.mocked(apiRequest).mockResolvedValue({ ...response(), records });
  mount();
  await userEvent.click(await screen.findByText(/^Облигации ·/));
  return within(await screen.findByRole("table", { name: "Сравнение облигаций" }));
}

it("sorts signed changes, exact rates and dates in both directions, with missing last, keeping order across expansion", async () => {
  const a = bond("A", "RU000SYN0012", "9.99", "2031-12-31", "10.0001", "-12.0000");
  const b = bond("B", "RU000SYN0020", "10", "2032-01-01", "9.9900", "2.0000");
  const c = bond("C", "RU000SYN0038", "0", "2030-02-01", "0.0000", "0.0000");
  const d = bond("D", "RU000SYN0046", null, null, null, null);
  const table = await overview(d, c, b, a);
  const order = () =>
    table
      .getAllByRole("rowheader")
      .map((cell) => within(cell).getByRole("button").textContent?.slice(1))
      .join("");
  for (const [key, first, second] of [
    ["К погашению", "ABCD", "CBAD"],
    ["Купон", "BACD", "CABD"],
    ["Срок", "CABD", "BACD"],
    ["Цена без НКД", "BCAD", "ACBD"],
  ]) {
    const heading = table.getByRole("button", { name: key });
    await userEvent.click(heading);
    expect(order()).toBe(first);
    await userEvent.click(heading);
    expect(order()).toBe(second);
  }
  expect(table.getByText("+2,0%")).toBeVisible();
  expect(table.getByText("−12,0%")).toBeVisible();
  expect(table.getByText("нет котировки на одну из дат")).toBeVisible();
  const toggle = table.getByRole("button", { name: "C" });
  await userEvent.click(toggle);
  expect(screen.getByText("0,0000%")).toBeVisible();
  await userEvent.click(toggle);
  expect(order()).toBe("ACBD");
  expect(toggle).toHaveFocus();
  await userEvent.selectOptions(screen.getByLabelText("Выпуск"), "RU000SYN0020");
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  await userEvent.selectOptions(screen.getByLabelText("Выпуск"), "");
  expect(within(screen.getByRole("table")).getAllByRole("rowheader")[1]).toHaveTextContent(
    "RU000SYN0038",
  );
  expect(vi.mocked(apiRequest)).toHaveBeenCalledTimes(1);
});

it("keeps agency ratings, account coverage and different yields separate for distinct ISINs with one name", async () => {
  const a = bond("Выпуск", "RU000SYN0012", "10", "2032-11-30", "7.0000", "-15.0000");
  const b = bond(a.name, "RU000SYN0020", "12", "2031-03-31", "10.0000", "3.5000");
  Object.assign(a.positions[0].price_signal, {
    status: "early_check_due",
    early_rating_check: true,
    clean_price_drop_percent: "15.0000",
  });
  a.drop_threshold_percent = 15;
  const other = copyPosition(bond("C", "RU000SYN0038", null, null, null, null).positions[0]);
  a.positions.push(other);
  const second = copyPosition(b.positions[0]);
  second.yields[0].percent = "9.0000";
  b.positions.push(second);
  delete b.current["rating.issue.agency"];
  b.missing = ["issue_rating"];
  const table = await overview(a, b);
  expect(table.getAllByRole("rowheader")).toHaveLength(2);
  expect(screen.getByLabelText("Полнота по выпускам")).toHaveTextContent(
    "К погашению1 из 2 · ещё 1 по части счетов",
  );
  expect(screen.getByLabelText("Полнота по выпускам")).toHaveTextContent("Рейтинг выпуска1 из 2");
  expect(screen.getByLabelText("Полнота по выпускам")).toHaveTextContent("Рейтинг эмитента2 из 2");
  expect(screen.getByLabelText("Полнота по выпускам")).toHaveTextContent("Прочие сведения1 из 2");
  expect(table.getByText("Выпуск · A")).toBeVisible();
  expect(table.getByText("Выпуск · нет оценки")).toBeVisible();
  expect(table.getAllByText("1 из 2 счетов")).toHaveLength(2);
  expect(table.getByText("7,0%")).toBeVisible();
  expect(table.getByText("Разные значения")).toBeVisible();
  expect(screen.queryByText(/Частично/)).not.toBeInTheDocument();
  const [one, two] = table
    .getAllByRole("button", { name: "Выпуск" })
    .filter((b) => b.hasAttribute("aria-expanded"));
  await userEvent.click(one);
  const broker = within(screen.getByRole("region", { name: "Брокерский" }));
  expect(broker.getByText(/Независимая котировка/)).toHaveTextContent("отчёте брокера · 900 ₽");
  expect(broker.getByText(/Проверь рейтинг досрочно/)).toHaveTextContent(
    "−15,0000% · 31.12.2029 → 31.01.2030 · независимые котировки",
  );
  expect(broker.getByText(/Проверь рейтинг досрочно/)).toHaveTextContent(
    "порог 15% · оценка на 02.02.2030",
  );
  for (const value of ["850 ₽", "1,50 ₽", "851,50 ₽", "7,0000%"])
    expect(broker.getByText(value)).toBeVisible();
  expect(screen.getByRole("region", { name: "ИИС" })).toHaveTextContent(
    "нет полной цены одной бумаги",
  );
  expect(screen.getByText(/уточнить · Группа эмитента/)).toBeVisible();
  expect(screen.getByText(/Поставщик не указал/)).toBeVisible();
  await userEvent.click(two);
  expect(screen.getByRole("region", { name: "Брокерский" })).toHaveTextContent("10,0000%");
  expect(screen.getByRole("region", { name: "ИИС" })).toHaveTextContent("9,0000%");
  expect(screen.queryByText("9,5000%")).not.toBeInTheDocument();
});

it("shows the applicable offer, historical terms and the planned calendar only on demand in the instrument", async () => {
  const card = bond("Бумага с офертой", "RU000SYN0012", "9.99", "2050-12-31", null, null);
  const payments = Array.from({ length: 120 }, (_, i) => ({
    date: `${2030 + Math.floor(i / 12)}-${String((i % 12) + 1).padStart(2, "0")}-28`,
    coupon_kopecks: 1000,
    principal_kopecks: i === 119 ? 100000 : 0,
    total_kopecks: i === 119 ? 98000 : 1000,
  })).slice(1);
  const plan: Schedule = {
    payments,
    settlement_date: "2030-01-31",
    complete: true,
    end_date_confirmed: true,
    redemption_kopecks: 97000,
  };
  const key = "offer_schedule.2030-01-31";
  Object.assign(card.known_at_snapshot.values, {
    offer_date: "2039-12-28",
    offer_status: "put",
    [key]: plan,
  });
  card.current.offer_status = "none";
  card.subsequent_observations.values.offer_status = "none";
  card.history.push({
    revision: 1,
    field: key,
    value: plan,
    source: "https://agency.example/",
    checked_on: "2030-02-02",
    published_on: "2029-12-01",
  });
  card.positions[0].yields[0].reason_codes = ["offer_absence_unconfirmed"];
  Object.assign(card.positions[0].yields[1], { percent: "11.1000", reason_codes: [] });
  card.positions[0].confirmed_quote = {
    source: "confirmed_quote",
    basis: "dirty",
    clean_unit_kopecks: null,
    accrued_unit_kopecks: null,
    dirty_unit_kopecks: 100000,
    price_date: "2030-01-31",
  };
  vi.mocked(apiRequest).mockResolvedValue({ ...response(), records: [card] });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <BondReference isin="RU000SYN0012" />
    </QueryClientProvider>,
  );
  await userEvent.click(await screen.findByText(/^Карточка облигации ·/));
  const details = await screen.findByRole("region", { name: /Карточка · Бумага с офертой/ });
  expect(details).toHaveTextContent("28.02.2030 · 10 ₽");
  expect(details).toHaveTextContent("28.12.2039 · по требованию держателя");
  expect(details).toHaveTextContent("Без НКД—НКД на бумагу—Полная цена1 000 ₽");
  expect(details).toHaveTextContent("11,1000%");
  expect(details).toHaveTextContent("есть оферта, расчёт только до выкупа");
  expect(details).not.toHaveTextContent("подтвердить отсутствие оферты");
  expect(screen.queryByRole("table", { hidden: true })).not.toBeInTheDocument();
  await userEvent.click(screen.getByText(/^План выплат до оферты/));
  const table = within(await screen.findByRole("table", { name: "План выплат до оферты" }));
  expect(table.getAllByRole("row")).toHaveLength(120);
  expect(table.getAllByRole("row").at(-1)).toHaveTextContent("28.12.203910 ₽—970 ₽980 ₽");
  await userEvent.click(screen.getByText("История и источники"));
  expect(await screen.findByRole("link", { name: "02.02.2030" })).toHaveAttribute(
    "href",
    "https://agency.example/",
  );
  expect(screen.getByText(/публикация 01.12.2029/)).toBeVisible();
  expect(vi.mocked(apiRequest)).toHaveBeenCalledTimes(1);
  expect(vi.mocked(apiRequest).mock.calls[0][0]).toContain("?isin=RU000SYN0012");
});

it("withholds a buyback on a date that disagrees with the offer", async () => {
  const card = bond("Проверка даты", "RU000SYN0012", "12", "2032-01-31", null, null);
  Object.assign(card.known_at_snapshot.values, {
    offer_status: "call",
    offer_date: "2031-09-30",
    "offer_schedule.2030-01-31": {
      settlement_date: "2030-01-31",
      complete: true,
      end_date_confirmed: false,
      redemption_kopecks: 97000,
      payments: [
        {
          date: "2031-01-31",
          record_date: "2031-01-28",
          coupon_kopecks: 5000,
          principal_kopecks: 100000,
          total_kopecks: null,
        },
      ],
    },
  });
  card.positions[0].yields[1].reason_codes = ["cash_flow_conflict"];
  const table = await overview(card);
  await userEvent.click(table.getByRole("button", { name: "Проверка даты" }));
  expect(screen.getByText("Проверь дату последнего платежа")).toBeVisible();
  await userEvent.click(screen.getByText(/дата выкупа не подтверждена/));
  const calendar = await screen.findByRole("table", { name: "План выплат до оферты" });
  expect(calendar).toHaveTextContent("Фиксация прав 28.01.2031");
  expect(calendar).not.toHaveTextContent("970 ₽");
  expect(calendar).not.toHaveTextContent("1 020 ₽");
});

it("distinguishes all broker conventions for an otherwise identical quote", () => {
  const key = "quote.2030-01-31";
  const quote = { price_date: "2030-01-31", value: "100", basis: "clean", unit: "percent" };
  expect(display(key, quote)).toContain("учёт НКД в итоге брокера неизвестен");
  expect(display(key, { ...quote, statement_basis: "included" })).toContain("итог брокера с НКД");
  expect(display(key, { ...quote, statement_basis: "excluded" })).toContain("итог брокера без НКД");
});

it("sorts known offer yields ahead of unknown terms and confirmed absence", async () => {
  const first = bond("A", "RU000SYN0012", "9.99", "2031-12-31", null, null);
  const second = bond("B", "RU000SYN0020", "10", "2032-01-01", null, null);
  const none = bond("C", "RU000SYN0038", "0", "2030-02-01", "0.0000", "0.0000");
  const unknown = bond("D", "RU000SYN0046", null, null, null, null);
  for (const card of [first, second]) {
    Object.assign(card.known_at_snapshot.values, { offer_status: "put", offer_date: "2030-12-31" });
    Object.assign(card.positions[0].yields[1], {
      percent: card === first ? "0.0000" : "2.0000",
      reason_codes: [],
    });
  }
  delete unknown.known_at_snapshot.values.offer_status;
  unknown.positions[0].yields[1].reason_codes = ["offer_not_confirmed"];
  const table = await overview(unknown, none, first, second);
  await userEvent.click(table.getByRole("button", { name: "К оферте" }));
  expect(table.getAllByRole("rowheader")[0]).toHaveTextContent("RU000SYN0020");
  expect(table.getByText("Оферты нет")).toBeVisible();
  expect(table.getByText("условия оферты неизвестны")).toBeVisible();
  await userEvent.click(table.getByRole("button", { name: "К оферте" }));
  expect(table.getAllByRole("rowheader")[0]).toHaveTextContent("RU000SYN0012");
  expect(table.getAllByRole("row")[1]).toHaveTextContent("0,0%");
});

it.each([false, true])(
  "keeps other snapshots reachable after empty or failed reads (error %s)",
  async (fails) => {
    if (fails) vi.mocked(apiRequest).mockRejectedValueOnce(new Error("Synthetic failure"));
    vi.mocked(apiRequest).mockImplementation(async (path) =>
      String(path).includes("month_id=1") ? response() : { as_of: "2029-12-31", records: [] },
    );
    const months = [
      {
        id: 1,
        year: 2030,
        month: 1,
        status: "closed" as const,
        snapshot_date: "2030-01-31",
        source: "manual",
      },
      {
        id: 2,
        year: 2029,
        month: 12,
        status: "closed" as const,
        snapshot_date: "2029-12-31",
        source: "manual",
      },
    ];
    render(
      <QueryClientProvider client={new QueryClient()}>
        <BondReference monthId={1} months={months} />
      </QueryClientProvider>,
    );
    await userEvent.click(await screen.findByText(/^Облигации ·/));
    if (fails) expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось проверить");
    else {
      await userEvent.click(screen.getByText("Добавить или уточнить данные"));
      fireEvent.change(screen.getByLabelText("Изменения по ISIN"), { target: { value: "draft" } });
      vi.mocked(apiRequest).mockRejectedValueOnce(new Error("Synthetic failure"));
      await userEvent.selectOptions(screen.getByLabelText(/Досрочно проверить рейтинг/), "15");
      expect(await screen.findByLabelText("Черновик изменений по ISIN")).toHaveValue("draft");
      await userEvent.click(screen.getByRole("button", { name: "Очистить черновик" }));
      expect(screen.getByLabelText("Снимок облигаций")).toBeEnabled();
    }
    await userEvent.selectOptions(screen.getByLabelText("Снимок облигаций"), "2");
    expect(await screen.findByText(/в портфеле нет облигаций/)).toBeVisible();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Снимок облигаций"), "1");
    expect(await screen.findByRole("table", { name: "Сравнение облигаций" })).toBeVisible();
  },
);

it("keeps the import scoped to the chosen ISIN, preserving preview and confirmation", async () => {
  const data = response();
  const preview = {
    token: "synthetic-preview",
    write_count: 1,
    instruments: [
      {
        isin: "RU000SYN0012",
        changes: [{ status: "add", field: "group", before: null, after: "Группа А" }],
      },
    ],
  };
  vi.mocked(apiRequest)
    .mockResolvedValueOnce(data)
    .mockResolvedValueOnce(preview)
    .mockResolvedValueOnce(preview)
    .mockRejectedValueOnce(new Error("Synthetic read failure"))
    .mockResolvedValue(data);
  mount();
  await userEvent.click(await screen.findByText(/^Облигации ·/));
  await userEvent.selectOptions(screen.getByLabelText("Выпуск"), "RU000SYN0012");
  await userEvent.click(screen.getByText("Добавить или уточнить данные"));
  await userEvent.click(screen.getByRole("button", { name: "Заполнить шаблон" }));
  const field = screen.getByLabelText("Изменения по ISIN") as HTMLTextAreaElement;
  const batch = JSON.parse(field.value);
  expect(batch.instruments[0].isin).toBe("RU000SYN0012");
  fireEvent.change(field, {
    target: { value: JSON.stringify({ instruments: [{ isin: "RU000SYN0020" }] }) },
  });
  await userEvent.click(screen.getByRole("button", { name: "Проверить изменения" }));
  expect(screen.getByText(/Проверь набор/)).toBeVisible();
  expect(vi.mocked(apiRequest)).toHaveBeenCalledTimes(1);
  fireEvent.change(field, { target: { value: JSON.stringify(batch) } });
  await userEvent.click(screen.getByRole("button", { name: "Проверить изменения" }));
  expect(await screen.findByText(/→ Группа А/)).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: /Подтвердить изменения/ }));
  await waitFor(() => expect(vi.mocked(apiRequest)).toHaveBeenCalledTimes(4));
  expect(vi.mocked(apiRequest).mock.calls[2]).toEqual([
    "/api/owner-reference/bonds/apply",
    { method: "POST", body: { batch, token: preview.token } },
  ]);
  expect(await screen.findByText("Сохранено полей · 1")).toBeVisible();
  await userEvent.click(await screen.findByRole("button", { name: "Повторить" }));
  await userEvent.click(await screen.findByText("Добавить или уточнить данные"));
  expect(screen.getByLabelText("Изменения по ISIN")).toHaveValue("");
  expect(vi.mocked(apiRequest).mock.calls.filter(([path]) => path.endsWith("/apply"))).toHaveLength(
    1,
  );
});

it("keeps quote and rating conflicts visible without presenting the disputed price or suggesting a check", async () => {
  const card = bond("Бумага", "RU000SYN0012", "10", "2032-11-30", "7.0000", null);
  card.status = "stale";
  card.missing = ["verify_primary_source", "reference_conflict"];
  const p = card.positions[0];
  p.basis.reason_codes = ["quote_conflict"];
  Object.assign(p.yields[0], {
    percent: null,
    reason_codes: ["full_unit_price_missing", "quote_conflict"],
  });
  p.price_signal.reason_codes = ["reference_conflict"];
  const table = await overview(card);
  expect(table.getByText("Сверить источники")).toBeVisible();
  expect(table.getByText("Пора проверить")).toBeVisible();
  await userEvent.click(table.getByRole("button", { name: "Бумага" }));
  const details = screen.getByRole("region", { name: "Карточка · Бумага" });
  expect(details).toHaveTextContent("Рейтинги расходятся, сверь публикацию агентства");
  expect(details).toHaveTextContent("котировка расходится со снимком");
  expect(details).toHaveTextContent("условия выпуска расходятся с данными поставщика");
  expect(details).not.toHaveTextContent("851,50");
  expect(details).not.toHaveTextContent("Проверь рейтинг досрочно");
});

it("does not conflate unknown identity with an issue or use newer terms for a historical snapshot", async () => {
  const card = bond("Учебный выпуск", "RU000SYN0012", null, null, null, null);
  card.current.coupon_rate_percent = "11.00";
  card.subsequent_observations.values.coupon_rate_percent = "11.00";
  const unknown = bond(card.name, "RU000SYN0020", "12", null, null, null);
  unknown.isin = null;
  unknown.positions[0].holding = 2;
  const table = await overview(card, unknown);
  expect(screen.getByText(/Облигации · 1 выпуск · 1 без ISIN/)).toBeVisible();
  expect(table.getAllByRole("rowheader")).toHaveLength(2);
  expect(table.getByText("Нет ставки")).toBeVisible();
  expect(table.queryByText("11,00%")).not.toBeInTheDocument();
  expect(screen.getByLabelText("Полнота по выпускам")).toHaveTextContent("Рейтинг выпуска1 из 1");
  await userEvent.selectOptions(screen.getByLabelText("Выпуск"), "RU000SYN0012");
  await userEvent.click(screen.getByText("Условия выпуска и данные поставщика"));
  expect(await screen.findByText(/11,00% · вне расчёта/)).toBeVisible();
});

const january = {
  id: 1,
  year: 2030,
  month: 1,
  snapshot_date: "2030-01-31",
  status: "closed" as const,
  source: "manual",
};
const monthlyFiles = [
  new File(["synthetic 1"], "broker.xml"),
  new File(["synthetic 2"], "iis.xml"),
];
const report = new File(["synthetic report"], "january.pdf");
const checkLabel = "Сверить цены из PDF Альфы";
const inspect = () => screen.getByRole("button", { name: "Сверить выплаты и цены" });
const save = () => screen.queryByRole("button", { name: "Сохранить сверку" });

function jointPreview(): SourceReportPreview {
  const metric = { value: null, status: "unknown", reason_codes: [] };
  const accounts = ["broker", "iis"];
  const period = { covered_from: "2030-01-01", covered_to: january.snapshot_date };
  return {
    contract: "xml-pdf-source-return-preview-v1",
    financial_apply_available: false,
    close_available: false,
    pdf_period: period,
    pdf_bond_price_rows: 2,
    pdf_payout_rows: 1,
    pdf_linked_payout_rows: 1,
    source_accounts: accounts,
    comparison: [],
    persistence: {
      form_token: "synthetic",
      preview_digest: "d".repeat(64),
      available: true,
      reason_codes: [],
      replacements: [{ source_account: "iis", proof_id: 5, ...period }],
    },
    intervals: accounts.map((source_account) => ({
      source_account,
      source_sha256: source_account.repeat(8),
      opening_date: "2029-12-31",
      closing_date: january.snapshot_date,
      period_kind: "monthly",
      history_from_zero: false,
      pnl: metric,
      modified_dietz: metric,
      xirr_period: metric,
      xirr_annualized: metric,
      reason_codes: [],
      instruments: [],
      account_only: [],
      unallocated_payouts: [],
      reconciliation: {
        xml_payout_occurrences: 1,
        linked_payout_occurrences: 1,
        cash_delta_kopecks: "0",
        pdf_closing_delta_kopecks: "0",
        pdf_pnl_delta_kopecks: null,
      },
    })),
  };
}

async function openRecheck() {
  const client = new QueryClient();
  const refresh = vi.spyOn(client, "invalidateQueries");
  const months = [
    january,
    { ...january, id: 2, month: 2, status: "draft" as const, snapshot_date: "2030-02-28" },
  ];
  const view = render(
    <QueryClientProvider client={client}>
      <BondReference monthId={1} months={months} />
    </QueryClientProvider>,
  );
  await userEvent.click(await screen.findByText(/Облигации · 1/));
  const summary = await screen.findByText(new RegExp(checkLabel));
  expect(summary.closest("details")).not.toHaveAttribute("open");
  await userEvent.click(summary);
  return { ...view, refresh };
}

function chooseReports(files = monthlyFiles) {
  fireEvent.change(screen.getByLabelText(/Исходные XML/), { target: { files } });
  fireEvent.change(screen.getByLabelText("Инвестиционный PDF Альфы"), {
    target: { files: [report] },
  });
  fireEvent.click(inspect());
}

it("scopes the recheck to the closed table and discards a late response after changing months", async () => {
  vi.mocked(apiRequest).mockImplementation(async (path) => ({
    ...response(),
    as_of: path.includes("month_id=2") ? "2030-02-28" : january.snapshot_date,
  }));
  let resolve!: (value: unknown) => void;
  vi.mocked(apiMultipart).mockReturnValueOnce(
    new Promise((done) => {
      resolve = done;
    }),
  );
  await openRecheck();
  expect(inspect()).toBeDisabled();
  expect(screen.getByText(/итоги закрытого месяца не изменятся/)).toBeVisible();
  chooseReports();
  const [path, form, signal] = vi.mocked(apiMultipart).mock.calls[0];
  expect(path).toBe("/api/mybroker-preflight/preview");
  expect(form.getAll("files")).toEqual(monthlyFiles);
  expect(form.get("income_report")).toEqual(report);
  expect(form.get("intent")).toBe('{"bond_price_recheck":true}');
  const months = screen.getByLabelText("Снимок облигаций");
  await userEvent.selectOptions(months, "2");
  await screen.findByText(/Облигации · 1 выпуск · 28.02.2030/);
  expect(screen.queryByText(checkLabel)).not.toBeInTheDocument();
  expect(signal?.aborted).toBe(true);
  await userEvent.selectOptions(months, "1");
  await userEvent.click(await screen.findByText(checkLabel));
  await act(async () => resolve({ source_return_preview: jointPreview() }));
  expect(inspect()).toBeDisabled();
  expect(save()).toBeNull();
  await userEvent.selectOptions(screen.getByLabelText("Выпуск"), "RU000SYN0012");
  expect(screen.queryByText(checkLabel)).not.toBeInTheDocument();
  expect(vi.mocked(apiRequest).mock.calls.every(([, options]) => !options?.method)).toBe(true);
});

it.each([
  ["absent prices", /не нашлось подтверждённых цен/],
  ["zero prices", /не нашлось подтверждённых цен/],
  ["different PDF", /Периоды не совпадают/],
  ["one old XML", /Периоды не совпадают/],
  ["other replacement", /другой счёт или период/],
  ["incomplete prior batch", /нужны XML всех счетов/],
  ["changed evidence", /Исходные документы или условия расчёта отличаются от прежней сверки/],
  ["missing saved XML", /исходные XML уже загруженных выписок/],
] as const)("shows the preview but never offers a save with %s", async (scenario, reason) => {
  const preview = jointPreview();
  if (!preview.persistence) throw new Error("Expected synthetic form");
  if (scenario === "absent prices") delete preview.pdf_bond_price_rows;
  if (scenario === "zero prices") preview.pdf_bond_price_rows = 0;
  if (scenario === "different PDF") preview.pdf_period.covered_from = "2029-12-01";
  if (scenario === "one old XML") preview.intervals[1].opening_date = "2029-11-30";
  if (scenario === "incomplete prior batch") {
    preview.persistence.available = false;
    preview.persistence.reason_codes = ["investment_proof_joint_xml_required"];
  }
  if (scenario === "other replacement")
    preview.persistence.replacements[0].source_account = "other";
  if (scenario === "changed evidence")
    preview.persistence.replacements[0].same_source_evidence = false;
  if (scenario === "missing saved XML") preview.persistence.available = false;
  vi.mocked(apiRequest).mockResolvedValue(response());
  vi.mocked(apiMultipart).mockResolvedValue({ source_return_preview: preview });
  await openRecheck();
  chooseReports();
  expect(await screen.findByText(reason)).toBeVisible();
  expect(screen.getByText(/Строк выплат в PDF · 1/)).toBeVisible();
  await userEvent.click(screen.getByText("Подробности сверки"));
  expect(screen.getByText(/Период PDF/)).toBeVisible();
  expect(save()).toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(apiRequest).toHaveBeenCalledOnce();
});

function currentReports(preview: SourceReportPreview) {
  return {
    reports: preview.intervals.map((interval, i) => ({
      ...preview.pdf_period,
      pdf_period: preview.pdf_period,
      pdf_sha256: "d".repeat(64),
      pdf_payout_rows: 1,
      pdf_linked_payout_rows: 1,
      proof_id: i + 1,
      source_account: interval.source_account,
      status: "current",
      reason_codes: [],
      financial_authority: "none",
      interval,
    })),
  };
}

it("accepts one saved XML and rereads the bond signal when saving a matching replacement", async () => {
  const preview = jointPreview();
  preview.intervals.shift();
  preview.source_accounts.shift();
  if (!preview.persistence) throw new Error("Expected synthetic form");
  preview.persistence.replacements[0].same_source_evidence = true;
  vi.mocked(apiMultipart).mockResolvedValue({ source_return_preview: preview });
  const after = response(true);
  after.records[0].positions[0].price_signal.comparison_basis = "alfa_pdf_prices";
  vi.mocked(apiRequest)
    .mockResolvedValueOnce(response())
    .mockImplementationOnce(async (_, options) => ({
      ...(options?.body as object),
      proof_ids: [1],
      financial_authority: "none",
      current: true,
    }))
    .mockResolvedValueOnce(currentReports(preview))
    .mockResolvedValue(after);
  await openRecheck();
  chooseReports([monthlyFiles[1]]);
  fireEvent.click(await screen.findByLabelText(/Заменить сохранённую сверку/));
  fireEvent.click(screen.getByRole("button", { name: "Сохранить сверку" }));
  expect(await screen.findByText("Сверка сохранена.")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Учебная облигация" }));
  expect(await screen.findByText(/цены из PDF Альфы · Проверь рейтинг досрочно/)).toBeVisible();
  const paths = vi.mocked(apiRequest).mock.calls.map(([path]) => path);
  expect(paths).toEqual([
    expect.stringContaining("/api/owner-reference/bonds"),
    "/api/source-returns/investment-reports/confirm",
    "/api/source-returns/investment-reports",
    expect.stringContaining("/api/owner-reference/bonds"),
  ]);
});

it("requires fresh consent for each PDF and recovers the two-account write once by GET after reload", async () => {
  const preview = jointPreview();
  vi.mocked(apiMultipart).mockResolvedValue({ source_return_preview: preview });
  let submitted: { request_id: string; preview_digest: string } | undefined;
  vi.mocked(apiRequest).mockImplementation(async (path, options) => {
    if (path.endsWith("/confirm")) {
      submitted = options?.body as typeof submitted;
      throw new Error("lost acknowledgement");
    }
    if (path.endsWith(`/requests/${submitted?.request_id}`))
      return { ...submitted, proof_ids: [1, 2], financial_authority: "none", current: true };
    if (path.endsWith("/investment-reports")) return currentReports(preview);
    return response();
  });
  const ordinary = "hermes-investment-proof-pending-v1";
  sessionStorage.setItem(ordinary, JSON.stringify({ request_id: "ordinary" }));
  const page = await openRecheck();
  chooseReports();
  await screen.findByText(/Строк с ценами облигаций · 2/);
  expect(save()).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox"));
  expect(save()).toBeEnabled();
  fireEvent.change(screen.getByLabelText("Инвестиционный PDF Альфы"), {
    target: { files: [new File(["new"], "new.pdf")] },
  });
  expect(save()).toBeNull();
  fireEvent.click(inspect());
  fireEvent.click(await screen.findByLabelText(/Заменить сохранённую сверку/));
  fireEvent.click(screen.getByRole("button", { name: "Сохранить сверку" }));
  await screen.findByText(/Не удалось подтвердить сохранение сверки/);
  expect(screen.getByLabelText("Снимок облигаций")).toBeDisabled();
  expect(screen.getByLabelText(/Исходные XML/)).toBeDisabled();
  expect(save()).toBeDisabled();
  expect(submitted).toMatchObject({
    display_filename: "new.pdf",
    replace_existing: true,
    attested: true,
  });
  page.unmount();
  const { refresh } = await openRecheck();
  expect(await screen.findByText("Сверка сохранена.")).toBeVisible();
  expect(screen.getByLabelText("Снимок облигаций")).toBeEnabled();
  expect(sessionStorage.getItem(ordinary)).toContain("ordinary");
  const requests = vi.mocked(apiRequest).mock.calls;
  expect(requests.filter(([, options]) => options?.method === "POST")).toHaveLength(1);
  expect(requests.some(([path]) => path.endsWith(`/requests/${submitted?.request_id}`))).toBe(true);
  for (const key of ["bond-reference", "source-returns", "returns", "broker-sources"])
    expect(refresh).toHaveBeenCalledWith({ queryKey: [key] });
});
