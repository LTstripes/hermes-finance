import type { ReactNode } from "react";

type PanelProps = {
  children: ReactNode;
  id?: string;
  label?: string;
  title?: string;
  titleId?: string;
  action?: ReactNode;
  empty?: boolean;
  className?: string;
  tabIndex?: number;
  as?: "section" | "article" | "div";
  headingLevel?: 2 | 3 | 4;
};

export function Panel({
  children,
  id,
  label,
  title,
  titleId,
  action,
  empty = false,
  className = "",
  tabIndex,
  as: Tag = "section",
  headingLevel = 2,
}: PanelProps) {
  const classes = ["panel", empty ? "panel--empty" : "", className].filter(Boolean).join(" ");
  const Heading = `h${headingLevel}` as "h2" | "h3" | "h4";

  return (
    <Tag className={classes} id={id} aria-labelledby={titleId} tabIndex={tabIndex}>
      {(label || title || action) && (
        <div className="panel__heading">
          <div>
            {label ? <p className="panel__label">{label}</p> : null}
            {title ? (
              <Heading className="panel__title" id={titleId}>
                {title}
              </Heading>
            ) : null}
          </div>
          {action}
        </div>
      )}
      {children}
    </Tag>
  );
}
