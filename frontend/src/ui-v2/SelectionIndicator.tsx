import {
  createContext,
  type ComponentProps,
  type ReactNode,
  useContext,
  useLayoutEffect,
  useRef,
} from "react";
import styles from "./SelectionIndicator.module.css";

type Position = { left: number; top: number; width: number; height: number };
type TabOrigin = { label: string; destination: string; position: Position; keyboard: boolean };
const TabMotion = createContext<{ current: TabOrigin | null } | null>(null);

/** Route tabs may remount under Suspense. Retain only the last click, never report data. */
export function TabMotionProvider({ children }: { children: ReactNode }) {
  const origin = useRef<TabOrigin | null>(null);
  return <TabMotion.Provider value={origin}>{children}</TabMotion.Provider>;
}

function measure(item: HTMLElement): Position {
  return {
    left: item.offsetLeft,
    top: item.offsetTop,
    width: item.offsetWidth,
    height: item.offsetHeight,
  };
}

function place(container: HTMLElement, item: Position) {
  for (const [key, value] of Object.entries(item)) {
    container.style.setProperty(`--selection-${key}`, `${value}px`);
  }
}

/** Read only the selected control's box. CSS retargets the same indicator on every change. */
export function useSelectionIndicator<T extends HTMLElement>(label?: string) {
  const ref = useRef<T>(null);
  const origin = useContext(TabMotion);
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    const item = node.querySelector<HTMLElement>(
      ':scope > :is([aria-pressed="true"],[aria-current="page"])',
    );
    if (!item) {
      node.removeAttribute("data-selection");
      return;
    }
    const start = origin?.current;
    if (
      start &&
      label &&
      start.label === label &&
      item instanceof HTMLAnchorElement &&
      start.destination === item.href
    ) {
      origin.current = null;
      if (!node.hasAttribute("data-selection")) {
        place(node, start.position);
        node.setAttribute("data-selection", "");
        // Commit the origin once before transitioning a newly mounted route.
        node.getBoundingClientRect();
      }
      if (start.keyboard) item.focus({ preventScroll: true });
    }
    const update = () => {
      place(node, measure(item));
      node.setAttribute("data-selection", "");
    };
    update();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(update);
    observer.observe(node);
    observer.observe(item);
    return () => observer.disconnect();
  });
  function remember(destination: string, keyboard: boolean) {
    const current = ref.current?.querySelector<HTMLElement>(':scope > [aria-current="page"]');
    if (origin && label && current)
      origin.current = { label, destination, position: measure(current), keyboard };
  }
  return { ref, remember };
}

/** The caller owns the value, including any URL and server scope. */
export function Segmented({ className, ...props }: ComponentProps<"fieldset">) {
  const { ref } = useSelectionIndicator<HTMLFieldSetElement>();
  return (
    <fieldset
      {...props}
      ref={ref}
      className={[styles.segmented, className].filter(Boolean).join(" ")}
    />
  );
}
