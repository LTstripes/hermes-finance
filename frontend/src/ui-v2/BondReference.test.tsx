import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { apiRequest } from "../api/client";
import { BondReference } from "./BondReference";

vi.mock("../api/client", () => ({ apiRequest: vi.fn(), formatApiError: String }));

function response(early = false) {
  return {
    as_of: "2030-01-31",
    counts: { partial: 1 },
    records: [
      {
        isin: "RU000SYN0012",
        name: "Учебная облигация",
        status: "partial",
        next_rating_check: "2030-03-31",
        checked_on: "2030-02-02",
        current: {
          "rating.issue.agency": {
            object: "issue",
            agency: "Агентство",
            value: "A",
            scale: "РФ",
            date: "2030-01-10",
            outlook: "Стабильный",
          },
          "rating.issuer.agency": {
            object: "issuer",
            agency: "Агентство",
            value: "BBB",
            scale: "РФ",
            date: "2030-01-15",
          },
        },
        subsequent_observations: { values: {} },
        provider_ratings: [],
        missing: ["verify_rating_scope"],
        history: [],
        positions: [
          {
            holding: 1,
            basis: { dirty_unit_kopecks: null, reason_codes: [] },
            price_signal: {
              early_rating_check: early,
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
  await user.click(screen.getByText(/Учебная облигация · Частично/));
  expect(screen.getByText(/Для обеих доходностей/)).toHaveTextContent(
    "нет НКД, нет остаточного номинала",
  );
  expect(screen.getByText(/К погашению/)).toHaveTextContent("не проверена амортизация");
  expect(screen.getByText(/К оферте/)).toHaveTextContent("не подтверждено окно предъявления");
  expect(screen.getByText(/Ретроспективная оценка/)).toBeVisible();
  expect(screen.getByText(/Выпуск · Агентство · A/)).toHaveTextContent("шкала РФ");
  expect(screen.getByText(/Эмитент · Агентство · BBB/)).toBeVisible();
  expect(screen.getByText(/Сверь объект и шкалу/)).toBeVisible();
  const select = screen.getByLabelText(/Досрочно проверить рейтинг/);
  expect(select).toHaveValue("");
  await user.selectOptions(select, "5");
  expect(await screen.findByText(/Проверь рейтинг досрочно/)).toHaveTextContent("5,1250 %");
  page.unmount();
  mount();
  expect(await screen.findByLabelText(/Досрочно проверить рейтинг/)).toHaveValue("5");
  expect(vi.mocked(apiRequest).mock.calls.every(([_, options]) => !options?.method)).toBe(true);
});

it("can retry a failed read without posting a package", async () => {
  vi.mocked(apiRequest)
    .mockRejectedValueOnce(new Error("Synthetic"))
    .mockResolvedValueOnce(response());
  mount();
  await userEvent.click(await screen.findByRole("button", { name: "Повторить" }));
  expect(await screen.findByText(/Облигации · 1/)).toBeVisible();
});
