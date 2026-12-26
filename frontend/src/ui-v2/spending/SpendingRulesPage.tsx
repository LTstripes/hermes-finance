import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, Navigate, useLocation, useSearchParams } from "react-router";
import { spendingApi, type SpendingCategory, type SpendingRule } from "../../api/spending";
import {
  Button,
  ConfirmDialog,
  Input,
  OverflowMenu,
  OverflowMenuItem,
  Select,
  Table,
  Td,
  Th,
} from "../../components/ui";
import sheet from "../ReportSheet.module.css";
import { formatMonthKey } from "../../lib/format";
import { MonthNavigationGuard } from "../MonthNavigationGuard";
import { UiV2DataFrame } from "../UiV2DataShell";
import { UiV2Tabs } from "../UiV2Tabs";
import { UiV2Notice, UiV2Skeleton, UiV2WidgetState } from "../UiV2StateBlocks";
import { invalidateDiaryComparison, Section, TypeSelect, typeLabels, validMonth } from "./common";
import { useDiaryReturn } from "./ExpenseTabs";
import styles from "./Spending.module.css";

type Action =
  | { kind: "merge"; from: SpendingCategory }
  | { kind: "rule"; rule: SpendingRule }
  | { kind: "link"; id: number; category: string };

const sections = {
  categories: { title: "Категории", hint: "Категория, тип или название из банка" },
  merchants: { title: "Правила по продавцам", hint: "Продавец или категория" },
  links: { title: "Связи с месяцем", hint: "Запись или месяц" },
};
type Draft = { id: number; name: string };

function focusCategory(id: number) {
  const trigger = document.querySelector<HTMLElement>(`#category-${id} [aria-haspopup="menu"]`);
  (trigger ?? document.getElementById("rules-search"))?.focus();
}

function CategoryRow({
  category,
  aliases,
  draft,
  onEdit,
  disabled,
  onChange,
  onMerge,
}: {
  category: SpendingCategory;
  aliases: string[];
  draft: Draft | null;
  onEdit: (draft: Draft | null) => void;
  disabled: boolean;
  onChange: (body: Partial<Pick<SpendingCategory, "name" | "expense_type">>) => Promise<boolean>;
  onMerge: () => void;
}) {
  const name = draft?.id === category.id ? draft.name : null;
  const editing = name !== null;
  const row = useRef<HTMLTableRowElement>(null);
  useEffect(() => {
    if (editing) row.current?.querySelector("input")?.focus();
  }, [editing]);
  function finish() {
    onEdit(null);
    requestAnimationFrame(() => focusCategory(category.id));
  }
  const system = category.name === "Без категории";
  return (
    <tr ref={row} id={`category-${category.id}`} className={styles.ruleTarget} tabIndex={-1}>
      <Td>
        {name === null ? (
          category.name
        ) : (
          <form
            className={styles.ruleActions}
            onSubmit={(event) => {
              event.preventDefault();
              if (name.trim() && name.trim() !== category.name)
                void onChange({ name: name.trim() }).then((ok) => {
                  if (ok) finish();
                });
              else finish();
            }}
          >
            <Input
              autoComplete="off"
              aria-label="Название категории"
              maxLength={128}
              value={name}
              disabled={disabled}
              onChange={(event) => onEdit({ id: category.id, name: event.target.value })}
              onKeyDown={(event) => {
                if (event.key === "Escape" && !disabled) finish();
              }}
            />
            <Button type="submit" size="sm" disabled={disabled || !name.trim()}>
              Сохранить
            </Button>
            <Button type="button" size="sm" variant="ghost" disabled={disabled} onClick={finish}>
              Отмена
            </Button>
          </form>
        )}
      </Td>
      <Td>
        <TypeSelect
          disabled={disabled || !!draft}
          value={category.expense_type}
          label={`Тип: ${category.name}`}
          onChange={(expense_type) => void onChange({ expense_type })}
        />
      </Td>
      <Td>{aliases.length ? aliases.join(", ") : "—"}</Td>
      <Td>
        {!system && (
          <OverflowMenu label={`Действия с категорией «${category.name}»`}>
            <OverflowMenuItem
              disabled={disabled || !!draft}
              onClick={() => onEdit({ id: category.id, name: category.name })}
            >
              Переименовать
            </OverflowMenuItem>
            <OverflowMenuItem disabled={disabled || !!draft} onClick={onMerge}>
              Объединить с…
            </OverflowMenuItem>
          </OverflowMenu>
        )}
      </Td>
    </tr>
  );
}
export default function SpendingRulesPage() {
  const { pathname, search, hash, state } = useLocation();
  if (pathname.startsWith("/v2/spending/"))
    return <Navigate replace to={`/v2/data/rules${search}${hash}`} state={state} />;
  return <Rules />;
}

function Rules() {
  const [params] = useSearchParams();
  const month = params.getAll("month").length === 1 ? params.get("month") : null;
  const { hash, search, pathname, state } = useLocation();
  const anchor = /^#category-\d+$/.test(hash);
  const requested = params.get("rules");
  const tab =
    !anchor && (requested === "merchants" || requested === "links") ? requested : "categories";
  const [terms, setTerms] = useState({ categories: "", merchants: "", links: "" });
  const [draft, setDraft] = useState<Draft | null>(null);
  const term = terms[tab].trim().toLocaleLowerCase("ru");
  function matches(...texts: string[]) {
    return !term || texts.some((text) => text.toLocaleLowerCase("ru").includes(term));
  }
  function tabPath(id: string) {
    if (id === tab) return pathname + search + hash;
    const next = new URLSearchParams(params);
    if (id === "categories") next.delete("rules");
    else next.set("rules", id);
    return pathname + (next.size ? `?${next}` : "");
  }
  const back = useDiaryReturn(month ?? "");
  const diary = month && validMonth(month);
  const cache = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [action, setAction] = useState<Action | null>(null);
  const [target, setTarget] = useState("");
  const categories = useQuery({
    queryKey: ["spending", "categories"],
    queryFn: ({ signal }) => spendingApi.categories(signal),
    enabled: tab !== "links",
  });
  const rules = useQuery({
    queryKey: ["spending", "rules"],
    queryFn: ({ signal }) => spendingApi.rules(signal),
    enabled: tab !== "links",
  });
  const links = useQuery({
    queryKey: ["spending", "links"],
    queryFn: ({ signal }) => spendingApi.links(signal),
    enabled: tab === "links",
  });
  const aliases = useMemo(() => {
    const map = new Map<number, string[]>();
    for (const rule of rules.data ?? []) {
      if (rule.scope !== "bank_category" || rule.category_id === null) continue;
      const names = map.get(rule.category_id) ?? [];
      names.push(rule.key);
      map.set(rule.category_id, names);
    }
    return map;
  }, [rules.data]);
  const names = useMemo(
    () => new Map(categories.data?.map((item) => [item.id, item.name])),
    [categories.data],
  );
  const categoriesReady = Boolean(
    categories.data && rules.data && !categories.isError && !rules.isError,
  );
  // Back may revisit a category anchor after the user filtered that row out.
  useEffect(() => {
    if (/^#category-\d+$/.test(hash))
      setTerms((current) => (current.categories ? { ...current, categories: "" } : current));
  }, [hash]);
  useEffect(() => {
    if (!categoriesReady || !anchor) return;
    const frame = requestAnimationFrame(() => {
      const row = document.getElementById(hash.slice(1));
      row?.focus({ preventScroll: true });
      row?.scrollIntoView?.({ block: "center" });
    });
    return () => cancelAnimationFrame(frame);
  }, [categoriesReady, anchor, hash]);

  async function write(command: () => Promise<void>) {
    if (busy) return false;
    setBusy(true);
    setFailed(false);
    try {
      await command();
      await cache.invalidateQueries({ queryKey: ["spending"] });
      return true;
    } catch {
      setFailed(true);
      await cache.invalidateQueries({ queryKey: ["spending"] });
      return false;
    } finally {
      invalidateDiaryComparison(cache);
      setBusy(false);
    }
  }

  const merchantRules =
    tab === "merchants" ? (rules.data?.filter((item) => item.scope === "merchant") ?? []) : [];
  const manageableLinks =
    tab === "links" ? (links.data?.filter((row) => row.id !== null && row.confirmed) ?? []) : [];
  const categoryRows =
    tab === "categories"
      ? (categories.data?.filter((item) =>
          matches(item.name, typeLabels[item.expense_type], ...(aliases.get(item.id) ?? [])),
        ) ?? [])
      : [];
  function ruleCategory(rule: SpendingRule) {
    return rule.action === "not_spending"
      ? "Не трата"
      : (rule.category_id !== null && names.get(rule.category_id)) || "—";
  }
  const ruleRows = merchantRules.filter((rule) => matches(rule.key, ruleCategory(rule)));
  const linkRows = manageableLinks.filter((link) =>
    matches(link.entry_category, link.month, formatMonthKey(link.month)),
  );
  const count = categoryRows.length + ruleRows.length + linkRows.length;
  const total =
    tab === "categories"
      ? (categories.data?.length ?? 0)
      : tab === "merchants"
        ? merchantRules.length
        : manageableLinks.length;
  const reads = tab === "links" ? [links] : [categories, rules];
  const errors = reads.filter((read) => read.isError);
  const pending = reads.some((read) => read.isPending);
  const section = sections[tab];
  const empty =
    tab === "categories"
      ? "Категорий пока нет"
      : tab === "merchants"
        ? "Правил по продавцам пока нет"
        : "Подтверждённых связей с месяцем пока нет";
  const tabs = Object.entries(sections).map(([id, { title }]) => ({
    label: title,
    to: tabPath(id),
    active: tab === id,
    state,
  }));
  const targetCategory = categories.data?.find((item) => String(item.id) === target);
  const mergeTargets =
    action?.kind === "merge"
      ? (categories.data?.filter(
          (item) => item.id !== action.from.id && item.name !== "Без категории",
        ) ?? [])
      : [];
  const title =
    action?.kind === "merge"
      ? targetCategory
        ? `Объединить „${action.from.name}“ с „${targetCategory.name}“?`
        : "Объединить с…"
      : action?.kind === "rule"
        ? `Удалить правило для „${action.rule.key}“?`
        : action?.kind === "link"
          ? `Отменить связь для „${action.category}“?`
          : "";
  const description =
    action?.kind === "merge"
      ? targetCategory
        ? `Все операции „${action.from.name}“ за все месяцы перейдут в „${targetCategory.name}“. Категории банка „${action.from.name}“ будут относиться к „${targetCategory.name}“.`
        : "Выбери категорию."
      : action?.kind === "rule"
        ? "Уже загруженные операции не изменятся. При следующей загрузке такие операции снова попадут в „Нужно решить“."
        : "Запись месяца снова будет учитываться отдельно.";

  function confirm() {
    if (!action) return;
    void write(async () => {
      if (action.kind === "merge" && targetCategory) {
        const saved = await spendingApi.mergeCategory(action.from.id, targetCategory.id);
        const rows = await spendingApi.categories();
        if (
          rows.some((row) => row.id === action.from.id) ||
          !rows.some((row) => row.id === saved.id && row.id === targetCategory.id)
        )
          throw new Error();
      } else if (action.kind === "rule") {
        await spendingApi.deleteRule(action.rule.id);
        if ((await spendingApi.rules()).some((rule) => rule.id === action.rule.id))
          throw new Error();
      } else if (action.kind === "link") {
        await spendingApi.unlink(action.id);
        if ((await spendingApi.links()).some((link) => link.id === action.id)) throw new Error();
      }
    }).then((ok) => {
      if (ok) {
        setAction(null);
        requestAnimationFrame(() => document.getElementById("rules-search")?.focus());
      }
    });
  }

  return (
    <UiV2DataFrame
      active="rules"
      title="Категории и правила"
      actions={
        diary && (
          <Link to={back.to} state={back.state}>
            {back.review ? "← К разбору" : "← К расходам"}
          </Link>
        )
      }
    >
      <div className={sheet.sheet}>
        <UiV2Tabs label="Категории и правила" inheritMonth={false} tabs={tabs} />
        <MonthNavigationGuard
          dirty={!!draft}
          pending={busy}
          onDiscard={() => setDraft(null)}
          stateForLink={(to) =>
            to === back.to ? back.state : tabs.find((item) => item.to === to)?.state
          }
        />
        {failed && (
          <UiV2Notice title="Не удалось подтвердить сохранение" alert>
            Проверь категории и правила.
          </UiV2Notice>
        )}
        {errors.length > 0 ? (
          <UiV2WidgetState
            retry={() => {
              for (const read of errors) void read.refetch();
            }}
          />
        ) : pending ? (
          <UiV2Skeleton label={`Загружаем список «${section.title}»`} />
        ) : (
          <Section
            title={section.title}
            actions={
              total > 0 && (
                <>
                  <Input
                    type="search"
                    id="rules-search"
                    className={styles.ruleSearch}
                    aria-label={`Поиск · ${section.title}`}
                    autoComplete="off"
                    placeholder={section.hint}
                    disabled={!!draft}
                    value={terms[tab]}
                    onChange={(e) => setTerms({ ...terms, [tab]: e.target.value })}
                  />
                  <span className={sheet.muted} role="status">
                    {term ? `Найдено ${count} из ${total}` : `Всего ${total}`}
                  </span>
                  <Button
                    type="button"
                    variant="ghost"
                    disabled={!terms[tab] || !!draft}
                    onClick={() => {
                      setTerms({ ...terms, [tab]: "" });
                      document.getElementById("rules-search")?.focus();
                    }}
                  >
                    Сбросить
                  </Button>
                </>
              )
            }
          >
            {!count && <UiV2WidgetState title={total ? "Нет совпадений" : empty} />}
            {categoryRows.length > 0 && (
              <Table className={styles.rulesTable}>
                <thead>
                  <tr>
                    {["Категория", "Тип", "Категории банка", "Действия"].map((label) => (
                      <Th key={label}>{label}</Th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {categoryRows.map((category) => (
                    <CategoryRow
                      key={category.id}
                      category={category}
                      disabled={busy}
                      draft={draft}
                      onEdit={setDraft}
                      aliases={aliases.get(category.id) ?? []}
                      onMerge={() => {
                        setTarget("");
                        setAction({ kind: "merge", from: category });
                      }}
                      onChange={(body) =>
                        write(async () => {
                          const saved = await spendingApi.patchCategory(category.id, body);
                          const read = (await spendingApi.categories()).find(
                            (item) => item.id === category.id,
                          );
                          if (
                            !read ||
                            read.name !== saved.name ||
                            read.expense_type !== saved.expense_type
                          )
                            throw new Error();
                        })
                      }
                    />
                  ))}
                </tbody>
              </Table>
            )}
            {ruleRows.length > 0 && (
              <Table className={styles.rulesTable}>
                <thead>
                  <tr>
                    <Th>Продавец / получатель</Th>
                    <Th>Категория</Th>
                    <Th>Действие</Th>
                  </tr>
                </thead>
                <tbody>
                  {ruleRows.map((rule) => (
                    <tr key={rule.id}>
                      <Td>{rule.key}</Td>
                      <Td>{ruleCategory(rule)}</Td>
                      <Td>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={busy}
                          onClick={() => setAction({ kind: "rule", rule })}
                        >
                          Удалить
                        </Button>
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
            {linkRows.length > 0 && (
              <Table className={styles.rulesTable}>
                <thead>
                  <tr>
                    <Th>Месяц</Th>
                    <Th>Запись месяца</Th>
                    <Th>Действие</Th>
                  </tr>
                </thead>
                <tbody>
                  {linkRows.map((link) => (
                    <tr key={link.id}>
                      <Td>{formatMonthKey(link.month)}</Td>
                      <Td>{link.entry_category}</Td>
                      <Td>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={busy}
                          onClick={() => {
                            if (link.id !== null)
                              setAction({
                                kind: "link",
                                id: link.id,
                                category: link.entry_category,
                              });
                          }}
                        >
                          Отменить
                        </Button>
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
          </Section>
        )}
        <ConfirmDialog
          open={action !== null}
          title={title}
          description={description}
          busy={busy}
          confirmLabel={
            action?.kind === "merge"
              ? "Объединить"
              : action?.kind === "rule"
                ? "Удалить"
                : "Отменить связь"
          }
          confirmDisabled={action?.kind === "merge" && !targetCategory}
          onConfirm={confirm}
          onCancel={() => {
            if (action?.kind === "merge") focusCategory(action.from.id);
            setAction(null);
          }}
        >
          {action?.kind === "merge" && (
            <label className={sheet.select} htmlFor="merge-category">
              Категория{" "}
              <Select
                id="merge-category"
                disabled={busy}
                value={target}
                onChange={(event) => setTarget(event.target.value)}
              >
                <option value="">Выбери категорию</option>
                {mergeTargets.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </Select>
            </label>
          )}
        </ConfirmDialog>
      </div>
    </UiV2DataFrame>
  );
}
