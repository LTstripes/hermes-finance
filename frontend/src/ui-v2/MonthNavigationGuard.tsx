import { useEffect, useId, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router";
import { ConfirmDialog } from "../components/ui";
import { guardedDestination } from "./sectionEntry";

/** One navigation guard for a mounted month form. Pending writes are never discarded. */
export function MonthNavigationGuard({
  dirty,
  pending,
  onDiscard,
  stateForLink,
  discardTitle = "Несохранённые изменения",
  discardDescription = "Есть несохранённые изменения. Перейти и потерять их?",
  discardLabel = "Перейти без сохранения",
}: {
  dirty: boolean;
  pending: boolean;
  onDiscard?: (destination?: string) => void;
  /** Preserve the route's in-memory return context when resuming a cancelled Link click. */
  stateForLink?: (destination: string) => unknown;
  discardTitle?: string;
  discardDescription?: string;
  discardLabel?: string;
}) {
  const location = useLocation();
  const navigate = useNavigate();
  const [destination, setDestination] = useState<ReturnType<typeof guardedDestination> | null>(
    null,
  );
  const [popPending, setPopPending] = useState(false);
  const href = `${location.pathname}${location.search}${location.hash}`;
  const token = useId();
  const historyGuard = useRef(false);
  const allowPop = useRef(false);
  const blocked = dirty || pending;

  useEffect(() => {
    if (!blocked) return;
    const protect = () => {
      historyGuard.current = true;
      allowPop.current = false;
      window.history.pushState({ ...window.history.state, monthNavigationGuard: token }, "", href);
    };
    if (!historyGuard.current || window.history.state?.monthNavigationGuard !== token) protect();
    const guardBack = () => {
      if (allowPop.current) return;
      protect();
      setDestination(null);
      setPopPending(true);
    };
    window.addEventListener("popstate", guardBack);
    return () => window.removeEventListener("popstate", guardBack);
  }, [blocked, href, token]);

  useEffect(() => {
    if (blocked) return;
    // A write can settle while the Back prompt is still waiting for an answer.
    setDestination(null);
    setPopPending(false);
    if (!historyGuard.current || window.history.state?.monthNavigationGuard !== token) return;
    allowPop.current = true;
    historyGuard.current = false;
    window.history.back();
  }, [blocked, token]);

  useEffect(() => {
    if (!dirty && !pending) return;
    const guardLinks = (event: MouseEvent) => {
      if (event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey)
        return;
      const anchor = (event.target as Element).closest("a[href]");
      if (!anchor || anchor.getAttribute("target") === "_blank") return;
      const url = new URL(anchor.getAttribute("href") ?? "", window.location.href);
      if (url.origin !== window.location.origin) return;
      const next = `${url.pathname}${url.search}${url.hash}`;
      if (next === href) return;
      if (url.pathname === location.pathname && url.search === location.search) return;
      event.preventDefault();
      event.stopPropagation();
      setPopPending(false);
      setDestination(guardedDestination(next, anchor));
    };
    const guardUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    document.addEventListener("click", guardLinks, true);
    window.addEventListener("beforeunload", guardUnload);
    return () => {
      document.removeEventListener("click", guardLinks, true);
      window.removeEventListener("beforeunload", guardUnload);
    };
  }, [dirty, pending, href, location.pathname, location.search]);

  return (
    <ConfirmDialog
      open={blocked && (destination !== null || popPending)}
      title={pending ? "Сохранение ещё не подтверждено" : discardTitle}
      description={
        pending
          ? "Сначала дождись завершения запроса или перечитай его результат. Повторная отправка не выполняется."
          : discardDescription
      }
      cancelLabel="Остаться"
      confirmLabel={pending ? "Вернуться к форме" : discardLabel}
      onCancel={() => {
        setDestination(null);
        setPopPending(false);
      }}
      onConfirm={() => {
        if (pending) {
          setDestination(null);
          setPopPending(false);
          return;
        }
        if (popPending) {
          allowPop.current = true;
          historyGuard.current = false;
          onDiscard?.();
          setPopPending(false);
          window.setTimeout(() => window.history.go(-2), 0);
        } else if (destination) {
          const replace = window.history.state?.monthNavigationGuard === token;
          allowPop.current = true;
          historyGuard.current = false;
          onDiscard?.(destination.to);
          navigate(destination.to, {
            replace,
            state: stateForLink?.(destination.to) ?? destination.state,
          });
        }
        setDestination(null);
      }}
    />
  );
}
