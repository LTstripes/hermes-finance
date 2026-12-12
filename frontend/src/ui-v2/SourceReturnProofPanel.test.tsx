import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { expect, it, vi } from "vitest";
import { SourceReturnProofPanel } from "./SourceReturnProofPanel";

const props = {
  account: "SYNTH",
  expected: [{ intake_id: 1, manifest_digest: "b".repeat(64) }],
  loading: false,
  refresh: vi.fn(async () => undefined),
};

it("shows the saved proof and directs new uploads to the month workspace", () => {
  render(
    <MemoryRouter>
      <SourceReturnProofPanel
        {...props}
        proof={{
          status: "current",
          proof_id: 3,
          version: "source_return_custody_v1",
          confirmed_at: "2030-05-01T00:00:00Z",
          currentness: "current",
          reason_codes: [],
          financial_authority: "none",
        }}
      />
    </MemoryRouter>,
  );

  expect(screen.getByText(/Источник подтверждён: №3/)).toBeVisible();
  expect(screen.getByRole("link", { name: "Загрузить в месяце…" })).toHaveAttribute(
    "href",
    "/v2/close?panel=brokers",
  );
  expect(screen.queryByLabelText(/Оригиналы для подтверждения/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Сохранить подтверждение/ })).not.toBeInTheDocument();
});

it("retains unknown compatibility state without creating another confirmation", () => {
  render(
    <MemoryRouter>
      <SourceReturnProofPanel
        {...props}
        proof={{
          status: "compatibility_unchecked",
          proof_id: 7,
          version: "source_return_custody_v1",
          confirmed_at: "2030-05-01T00:00:00Z",
          currentness: null,
          reason_codes: ["source_return_proof_compatibility_unchecked"],
          financial_authority: "none",
        }}
      />
    </MemoryRouter>,
  );
  expect(screen.getByRole("status")).toHaveTextContent("Подтверждение сохранено");
  expect(screen.queryByLabelText(/Оригиналы для подтверждения/)).not.toBeInTheDocument();
});
