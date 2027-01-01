import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import type { PackageReview } from "../../api/brokerPackage";
import { ApiClientError, apiMultipart } from "../../api/client";
import { BrokerPackageReview } from "./BrokerPackageReview";

vi.mock("../../api/client", async () => ({
  ...(await vi.importActual<typeof import("../../api/client")>("../../api/client")),
  apiMultipart: vi.fn(),
}));

const request = vi.mocked(apiMultipart);
const syntheticReviewDigest = "f".repeat(64);
const props = {
  monthId: 1,
  xmlFiles: [new File(["xml1"], "one.xml")],
  pdf: new File(["pdf1"], "report.pdf"),
  disabled: false,
  onPendingChange: vi.fn(),
  onDirtyChange: vi.fn(),
  onRefresh: vi.fn(async () => {}),
};

function plan(phase: PackageReview["phase"]): PackageReview {
  const saved = phase === "done";
  return {
    reporting_month_id: 1,
    start: "2030-01-01",
    end: "2030-01-31",
    pdf_payout_count: 1,
    mappings: saved ? [] : [{ reg_number: "1-01-00000-A", isin: "RU000A000000" }],
    pending_count: saved ? 0 : 1,
    pending_net_kopecks: saved ? "0" : "1250",
    accepted_count: saved ? 1 : 0,
    phase,
    preview_token: syntheticReviewDigest,
    accounts: [
      {
        intake_id: 4,
        source_account: "1234567",
        account_id: 1,
        account_name: "Учебный",
        base_accepted: phase !== "bases",
        positions: 1,
        closing_cash_kopecks: "41250",
        trades: 2,
        prior_trades: 1,
        pending_trades: 0,
        settlement_count: 1,
        settlement_kopecks: "-100000",
        fee_count: 1,
        fee_kopecks: "-3",
        statement: saved ? "accepted" : "pending",
        sections: saved ? [] : ["4_Transfers"],
        exceptions: [],
        forecast_as_of: "2029-12-31",
        return_status: "partial",
        payouts: [
          {
            ordinal: 1,
            instrument_name: "Учебная акция",
            kind: "dividend",
            isin: "RU000A000000",
            registration: "1-01-00000-A",
            net_kopecks: "1250",
            date: "2030-01-20",
            planned_dates: ["2030-01-18"],
            status: saved ? "accepted" : "pending",
          },
        ],
      },
    ],
  };
}
beforeEach(() => {
  vi.clearAllMocks();
  request.mockReset();
});

it("reads after each grouped write, requires the bridge separately and never retries a lost acknowledgement", async () => {
  request
    .mockResolvedValueOnce(plan("bases"))
    .mockResolvedValueOnce(plan("review"))
    .mockResolvedValueOnce(plan("review"))
    .mockRejectedValueOnce(new Error("lost"))
    .mockResolvedValueOnce(plan("done"));
  render(<BrokerPackageReview {...props} />);
  fireEvent.click(screen.getByText("Сверить XML и PDF вместе"));
  const first = await screen.findByText("Записать позиции и сделки");
  expect(first).toBeDisabled();
  expect(screen.getByText("18.01.2030")).toBeVisible();
  expect(screen.getByText("20.01.2030")).toBeVisible();
  expect(screen.getByText(/Из прошлого периода/)).toHaveTextContent("−0,03 ₽");
  expect(screen.getByText(/данные неполные/)).toBeVisible();
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(first);
  const second = await screen.findByText("Применить подтверждённые решения");
  expect(request.mock.calls[1][1].get("links")).toBe("no");
  expect(screen.getByText(/1-01-00000-A → RU000A000000/)).toBeVisible();
  fireEvent.click(screen.getByLabelText(/Подтверждаю расчёты/));
  expect(second).toBeDisabled();
  fireEvent.click(screen.getByLabelText(/Подтверждаю соответствие/));
  expect(second).toBeEnabled();
  fireEvent.click(second);
  expect(await screen.findByText(/Сверка завершена/)).toBeVisible();
  expect(screen.getByText(/после прерывания/)).toBeVisible();
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(request.mock.calls.map(([path]) => path.split("-").at(-1))).toEqual([
    "preview",
    "apply",
    "preview",
    "apply",
    "preview",
  ]);
  const [, form] = request.mock.calls[3];
  expect(form.get("token")).toBe(syntheticReviewDigest);
  expect(form.get("links")).toBe("yes");
  expect(form.get("confirmed")).toBe("yes");
  expect(form.getAll("xml")).toHaveLength(1);
  expect(props.onRefresh).toHaveBeenCalledTimes(2);
  expect(props.onPendingChange).toHaveBeenLastCalledWith(false);
});

it("resumes with original files and clears consent if a same-named file changes", async () => {
  request.mockResolvedValueOnce(plan("review")).mockRejectedValueOnce(
    new ApiClientError(409, {
      code: "payout_registration_mapping_conflict",
      message: "conflict",
      details: [],
    }),
  );
  const view = render(<BrokerPackageReview {...props} xmlFiles={[]} pdf={null} />);
  expect(screen.getByRole("button")).toHaveTextContent("Выбрать XML и PDF");
  expect(request).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Исходные документы для сверки"), {
    target: { files: [props.pdf, ...props.xmlFiles] },
  });
  fireEvent.click(screen.getByText("Сверить XML и PDF вместе"));
  await screen.findByText("Применить подтверждённые решения");
  fireEvent.click(screen.getByLabelText(/Подтверждаю соответствие/));
  expect(props.onDirtyChange).toHaveBeenLastCalledWith(true);
  view.rerender(<BrokerPackageReview {...props} pdf={new File(["pdf2"], "report.pdf")} />);
  expect(screen.queryByRole("checkbox")).toBeNull();
  fireEvent.click(screen.getByText("Сверить XML и PDF вместе"));
  expect(await screen.findByRole("alert")).toHaveTextContent("другой бумагой");
  expect(request.mock.calls.every(([path]) => path.endsWith("-preview"))).toBe(true);
});
