import { type ReactNode, useId, useLayoutEffect, useRef } from "react";
import styles from "./SidePanel.module.css";

/** Keep the dialog mounted while closed so the browser can reverse a pending transition. */
export function SidePanel({
  open,
  title,
  children,
  onClose,
}: {
  open: boolean;
  title: string;
  children: ReactNode;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useLayoutEffect(() => {
    const element = dialog.current;
    if (!element || !open) return;
    const trigger = document.activeElement;
    const { scrollX, scrollY } = window;
    element.showModal();
    return () => {
      element.close();
      if (trigger instanceof HTMLElement && trigger.isConnected) {
        trigger.focus({ preventScroll: true });
        if (window.scrollX !== scrollX || window.scrollY !== scrollY)
          window.scrollTo({ left: scrollX, top: scrollY, behavior: "instant" });
      }
    };
  }, [open]);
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
