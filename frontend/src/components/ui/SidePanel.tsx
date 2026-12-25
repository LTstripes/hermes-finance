import { type ReactNode, useId, useLayoutEffect, useRef } from "react";
import styles from "./SidePanel.module.css";

/** Keep the dialog mounted while closed so the browser can reverse a pending transition. */
export function SidePanel({
  open,
  title,
  children,
  onClose,
  fallbackFocusId,
}: {
  open: boolean;
  title: string;
  children: ReactNode;
  onClose: () => void;
  /** Trigger for a panel reopened from browser history, without a local click. */
  fallbackFocusId?: string;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useLayoutEffect(() => {
    const element = dialog.current;
    if (!element || !open) return;
    const trigger = document.activeElement;
    element.showModal();
    return () => {
      // The route may restore its scroll after the modal reopens on Back.
      const { scrollX, scrollY } = window;
      element.close();
      const target =
        trigger instanceof HTMLElement && trigger !== document.body && trigger.isConnected
          ? trigger
          : fallbackFocusId && document.getElementById(fallbackFocusId);
      if (target) target.focus({ preventScroll: true });
      if (window.scrollX !== scrollX || window.scrollY !== scrollY)
        window.scrollTo({ left: scrollX, top: scrollY, behavior: "instant" });
    };
  }, [open, fallbackFocusId]);
  return (
    <dialog
      className={styles.panel}
      ref={dialog}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onPointerDown={(event) => {
        if (
          event.target === event.currentTarget &&
          event.clientX < event.currentTarget.getBoundingClientRect().left
        )
          onClose();
      }}
    >
      <header>
        <h2 id={titleId}>{title}</h2>
        <button type="button" className="btn btn--sm" onClick={onClose}>
          Закрыть
        </button>
      </header>
      <div className={styles.body}>{children}</div>
    </dialog>
  );
}
