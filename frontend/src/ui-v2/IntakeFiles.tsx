import { createContext, type ReactNode, useContext, useEffect, useState } from "react";
import { useLocation } from "react-router";
import { subscribeApiWrites } from "../api/client";

type Selection = {
  id: number;
  month: string;
  files: File[];
  revision: string;
  kinds: Record<number, string>;
  broker: number[];
};
const Context = createContext<{
  selection: Selection | null;
  handoff?: { intake?: string; file?: number };
  set: (value: Selection | null) => void;
}>({ selection: null, set: () => {} });

// Volatile files only for this tab and the active monthly workflow. A route
// receives an opaque reference, never a path, file bytes or permission to apply.
export function IntakeFiles({ children }: { children: ReactNode }) {
  const [selection, set] = useState<Selection | null>(null);
  const { pathname, search, state } = useLocation();
  useEffect(() => {
    const period = new URLSearchParams(search).get("month");
    if (!selection) return;
    if (pathname === "/v2/close" && (!period || period === String(selection.id))) return;
    if (
      (pathname === "/v2/spending/import" || pathname === "/v2/spending") &&
      period === selection.month
    )
      return;
    set(null);
  }, [pathname, search, selection]);
  useEffect(
    () =>
      subscribeApiWrites((w) => {
        if (w.pathname.includes("restore")) set(null);
      }),
    [],
  );
  return <Context.Provider value={{ selection, set, handoff: state }}>{children}</Context.Provider>;
}

export const useIntake = () => useContext(Context);

export function useSelectedStatement(month: string) {
  const { selection } = useIntake();
  const { state } = useLocation();
  if (
    !selection ||
    selection.month !== month ||
    state?.intake !== selection.revision ||
    !Number.isInteger(state?.file)
  )
    return {};
  const file = selection.files[state.file - 1];
  const kind = selection.kinds[state.file];
  if (!file) return {};
  return kind === "manual_md"
    ? { manual: file }
    : kind === "alfa_csv" || kind === "sber_pdf"
      ? { statement: file }
      : {};
}

export function useSelectedBrokerFiles(monthId: number) {
  const { selection, handoff: state } = useIntake();
  if (
    !selection ||
    selection.id !== monthId ||
    state?.intake !== selection.revision ||
    !selection.broker.includes(state?.file ?? -1)
  )
    return { load: [], originals: [] };
  return {
    load: selection.broker
      .filter((number) => selection.kinds[number])
      .map((number) => selection.files[number - 1]),
    originals: selection.broker.map((number) => selection.files[number - 1]),
  };
}
