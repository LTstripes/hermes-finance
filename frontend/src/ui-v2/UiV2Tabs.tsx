import type { MouseEvent } from "react";
import { Link, useLocation } from "react-router";

import { useSelectionIndicator } from "./SelectionIndicator";
import { sectionEntry } from "./sectionEntry";
import styles from "./UiV2Tabs.module.css";

/** Section navigation keeps the selected reporting month on every destination. */
export function UiV2Tabs({
  label,
  tabs,
  onNavigate,
  inheritMonth = true,
}: {
  label: string;
  tabs: { label: string; to: string; active: boolean; startAtTop?: boolean; state?: unknown }[];
  onNavigate?: (event: MouseEvent<HTMLAnchorElement>, to: string) => void;
  /** Callers with an exact query already built can retain invalid/repeated values. */
  inheritMonth?: boolean;
}) {
  const { ref, remember } = useSelectionIndicator<HTMLElement>(label);
  const { search } = useLocation();
  const months = new URLSearchParams(search).getAll("month");
  return (
    <nav ref={ref} aria-label={label} className={styles.tabs}>
      {tabs.map((tab) => {
        const [path, hash] = tab.to.split("#");
        const [pathname, query] = path.split("?");
        const params = new URLSearchParams(query);
        if (inheritMonth && months.length) {
          params.delete("month");
          for (const month of months) params.append("month", month);
        }
        const to = `${pathname}${params.size ? `?${params}` : ""}${hash ? `#${hash}` : ""}`;
        return (
          <Link
            aria-current={tab.active ? "page" : undefined}
            key={tab.to}
            to={to}
            state={tab.state}
            {...(tab.startAtTop && sectionEntry(to))}
            onClick={(event) => {
              onNavigate?.(event, to);
              if (
                !event.defaultPrevented &&
                !event.ctrlKey &&
                !event.metaKey &&
                !event.altKey &&
                !event.shiftKey
              ) {
                remember(event.currentTarget.href, event.detail === 0);
              }
            }}
          >
            {tab.label}
          </Link>
        );
      })}
    </nav>
  );
}
