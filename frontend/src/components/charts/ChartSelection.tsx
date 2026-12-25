import {
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { SidePanel } from "../ui/SidePanel";
import styles from "./ChartSelection.module.css";

/** Preview only. Server scope, period, domain and the committed selection stay with the chart. */
export function useChartSelection(keys: readonly (string | number)[]) {
  const id = useId();
  const [key, setKey] = useState<string | number | null>(null);
  const [tab, setTab] = useState<string | number | null>(null);
  const active = key === null ? -1 : keys.indexOf(key);
  const entry = Math.max(0, tab === null ? 0 : keys.indexOf(tab));
  const buttons = useRef(new Map<number, HTMLButtonElement>());
  useEffect(() => {
    if (key === null) return;
    const dismiss = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") setKey(null);
    };
    document.addEventListener("keydown", dismiss);
    return () => document.removeEventListener("keydown", dismiss);
  }, [key]);

  function bind(index: number) {
    const value = keys[index];
    const leave = (target: EventTarget | null) => {
      if (target instanceof HTMLElement && target.dataset.chart === id) return;
      setKey(null);
    };
    return {
      ref: (node: HTMLButtonElement | null) => {
        if (node) buttons.current.set(index, node);
        else buttons.current.delete(index);
      },
      "data-chart": id,
      "data-preview": active < 0 ? undefined : index === active,
      "aria-describedby": active === index ? id : undefined,
      tabIndex: index === entry ? 0 : -1,
      onPointerEnter: () => setKey(value),
      onPointerLeave: (event: PointerEvent<HTMLButtonElement>) => leave(event.relatedTarget),
      onFocus: () => {
        setKey(value);
        setTab(value);
      },
      onBlur: (event: React.FocusEvent<HTMLButtonElement>) => leave(event.relatedTarget),
      onKeyDown: (event: KeyboardEvent<HTMLButtonElement>) => {
        const next =
          event.key === "ArrowRight" || event.key === "ArrowDown"
            ? index + 1
            : event.key === "ArrowLeft" || event.key === "ArrowUp"
              ? index - 1
              : event.key === "Home"
                ? 0
                : event.key === "End"
                  ? keys.length - 1
                  : null;
        if (next === null) return;
        event.preventDefault();
        buttons.current.get(next)?.focus();
      },
    };
  }
  return { id, active, bind, dismiss: () => setKey(null) };
}

/** Stable width and one numeric left target prevent flips at the edge of the plot. */
export function ChartTip({
  id,
  x,
  children,
  wide = false,
}: {
  id: string;
  /** Horizontal plot coordinate in [0, 1]. */
  x: number;
  children: ReactNode;
  wide?: boolean;
}) {
  const tip = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const node = tip.current;
    const plot = node?.parentElement;
    const viewport = plot?.closest<HTMLElement>("[data-chart-scroll]");
    if (!node || !plot || !viewport) return;
    // Roving keyboard focus can scroll a long history without changing its scale.
    const update = () => {
      const bounds = plot.getBoundingClientRect();
      if (!bounds.width) return;
      const scale = plot.clientWidth / bounds.width;
      const frame = viewport.getBoundingClientRect();
      const start = Math.max(0, (frame.left - bounds.left) * scale);
      const end = Math.min(plot.clientWidth, (frame.right - bounds.left) * scale);
      node.style.setProperty("--tip-start", `${start}px`);
      node.style.setProperty("--tip-visible", `${Math.max(0, end - start)}px`);
    };
    update();
    viewport.addEventListener("scroll", update, { passive: true });
    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(update) : null;
    observer?.observe(viewport);
    observer?.observe(plot);
    return () => {
      observer?.disconnect();
      viewport.removeEventListener("scroll", update);
    };
  }, []);
  return (
    <div
      ref={tip}
      id={id}
      role="tooltip"
      className={styles.tip}
      data-wide={wide}
      style={{
        left: `clamp(var(--tip-start, 0px), calc(${x * 100}% ${x < 0.5 ? "+ 14px" : "- var(--tip-width) - 14px"}), var(--tip-start, 0px) + var(--tip-visible, 100%) - var(--tip-width))`,
      }}
    >
      {children}
    </div>
  );
}

type Mark = {
  key: string | number;
  label: string;
  content: ReactNode;
  detail?: ReactNode;
  /** Use for a continuous axis such as dates. */
  x?: number;
};

/** A separate hit surface includes gaps and zeros without changing the underlying SVG. */
export function ChartSelection({
  label,
  marks,
  children,
  columns = false,
  inset,
  wide,
  onSelect,
}: {
  label: string;
  marks: Mark[];
  children: (active: number) => ReactNode;
  columns?: boolean;
  inset: { left: number; right: number; top?: number; bottom?: number };
  wide?: boolean;
  onSelect?: (index: number) => void;
}) {
  const { id, active, bind, dismiss } = useChartSelection(marks.map((m) => m.key));
  const [detail, setDetail] = useState<Mark["key"] | null>(null);
  const [open, setOpen] = useState(false);
  const selected = marks.find((m) => m.key === detail);
  const position = (i: number) =>
    marks[i]?.x ??
    (columns || marks.length === 1 ? (i + 0.5) / marks.length : i / (marks.length - 1));
  const edge = (i: number) =>
    i <= 0 ? 0 : i >= marks.length ? 1 : (position(i - 1) + position(i)) / 2;
  const current = marks[active];
  return (
    <div className={styles.chart}>
      {children(active)}
      <fieldset aria-label={label} className={styles.targets} style={inset}>
        {marks.map((mark, index) => (
          <button
            key={mark.key}
            type="button"
            aria-label={mark.label}
            {...bind(index)}
            style={{
              left: `${100 * edge(index)}%`,
              width: `${100 * (edge(index + 1) - edge(index))}%`,
            }}
            onClick={() => {
              if (onSelect) return onSelect(index);
              dismiss();
              setDetail(mark.key);
              setOpen(true);
            }}
          />
        ))}
        {current && !open && (
          <>
            {!columns && (
              <span
                aria-hidden="true"
                className={styles.guide}
                style={{ left: `${100 * position(active)}%` }}
              />
            )}
            <ChartTip id={id} x={position(active)} wide={wide}>
              {current.content}
            </ChartTip>
          </>
        )}
      </fieldset>
      {selected && (
        <SidePanel
          title={label}
          open={open}
          onClose={() => {
            setOpen(false);
            dismiss();
          }}
        >
          {selected.detail ?? selected.content}
        </SidePanel>
      )}
    </div>
  );
}
