import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import { MyBrokerImportPanel } from "./MyBrokerImportPanel";

describe("single broker upload entry", () => {
  it("routes new originals to broker statements in the selected month", () => {
    const { container } = render(
      <MemoryRouter>
        <MyBrokerImportPanel />
      </MemoryRouter>,
    );

    expect(screen.getByRole("region", { name: "Импорт выписки" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Загрузить в месяце…" })).toHaveAttribute(
      "href",
      "/v2/close?panel=brokers",
    );
    expect(container.querySelector('input[type="file"]')).toBeNull();
  });
});
