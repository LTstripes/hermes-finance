import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { MonthNavigationGuard } from "./MonthNavigationGuard";

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="location">{location.pathname}</output>;
}

function renderGuard(onDiscard = vi.fn()) {
  return render(
    <MemoryRouter initialEntries={["/v2/close"]}>
      <LocationProbe />
      <Routes>
        <Route
          path="/v2/close"
          element={
            <>
              <a href="/v2/reports">Все месяцы</a>
              <MonthNavigationGuard dirty pending={false} onDiscard={onDiscard} />
            </>
          }
        />
        <Route path="/v2/reports" element={<p>Архив месяцев</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("MonthNavigationGuard", () => {
  it("asks before leaving a dirty form and keeps it on cancel", () => {
    renderGuard();

    fireEvent.click(screen.getByRole("link", { name: "Все месяцы" }));

    expect(screen.getByRole("alertdialog", { name: "Несохранённые изменения" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Остаться" }));
    expect(screen.getByTestId("location")).toHaveTextContent("/v2/close");
  });

  it("discards the draft and navigates after confirmation", () => {
    const onDiscard = vi.fn();
    renderGuard(onDiscard);

    fireEvent.click(screen.getByRole("link", { name: "Все месяцы" }));
    fireEvent.click(screen.getByRole("button", { name: "Перейти без сохранения" }));

    expect(onDiscard).toHaveBeenCalledWith("/v2/reports");
    expect(screen.getByTestId("location")).toHaveTextContent("/v2/reports");
  });

  it("leaves the current page after confirming a browser Back popstate", async () => {
    const onDiscard = vi.fn();
    renderGuard(onDiscard);
    const go = vi.spyOn(window.history, "go").mockImplementation(() => undefined);

    fireEvent(window, new PopStateEvent("popstate"));
    expect(screen.getByRole("alertdialog", { name: "Несохранённые изменения" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Перейти без сохранения" }));

    await waitFor(() => expect(go).toHaveBeenCalledWith(-2));
    expect(onDiscard).toHaveBeenCalledWith();
    go.mockRestore();
  });
});
