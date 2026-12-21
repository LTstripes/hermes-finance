import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  applyBrokerMoney,
  applyStatementMoney,
  type MoneyDecision,
  type MoneyIntent,
  type MoneyPreview,
  type MoneyReadback,
  previewBrokerMoney,
  previewStatementMoney,
  readBrokerMoney,
} from "../../api/brokerMoney";
import { ownerCashClaimsFor } from "../../api/brokerMoneyClaims";
import { formatApiError } from "../../api/client";
import { listInstruments } from "../../api/instruments";
import { formatDate } from "../../lib/format";
import { moneyText } from "../../ui-v2/valueFormat";
import { Button, Table, Td, Th } from "../ui";
import styles from "./BrokerMonthReview.module.css";

const identity = (row: { import_id: number; ordinal: number }) => `${row.import_id}:${row.ordinal}`;
function formatMoney(value: string | null | undefined, options: { empty?: string } = {}) {
  return moneyText(value == null ? null : { amount: value, currency: "RUB" }, options.empty);
}
const roleLabel = (role: string) =>
  role === "account_fee"
    ? "Комиссия по счёту"
    : role === "broker_bonus"
      ? "Бонус брокера"
      : role === "trade"
        ? "НКД и комиссия покупки"
        : role === "coupon"
          ? "Купон"
          : role === "dividend"
            ? "Дивиденд"
            : "Пополнение счёта";
function minor(value: string | null | undefined) {
  if (value == null || !/^\d+$/.test(value)) return null;
  const amount = BigInt(value);
  return `${amount / 100n}.${String(amount % 100n).padStart(2, "0")}`;
}
function signedMinor(value: string | null | undefined) {
  if (value == null || !/^-?\d+$/.test(value)) return null;
  return `${value.startsWith("-") ? "-" : ""}${minor(value.replace("-", ""))}`;
}

export function MoneyStored({ saved }: { saved: MoneyReadback }) {
  return (
    <div className={styles.stack}>
      <p role="status">
        Принятые денежные операции:{" "}
        {saved.bookkeeping_ready
          ? "компонент счёта готов к общей проверке"
          : "черновик остаётся неполным"}
        . Внешний взнос портфеля не подтверждён.
      </p>
      <Table className={styles.moneyStoredTable}>
        <caption>Сохранённые денежные операции и доказательства покупки</caption>
        <thead>
          <tr>
            <Th>Событие</Th>
            <Th>Цель</Th>
            <Th numeric>После налога / остаток по счёту</Th>
            <Th>Налог</Th>
            <Th>Источник</Th>
          </tr>
        </thead>
        <tbody>
          {(saved.current_targets ?? saved.targets).map((target) => (
            <tr key={`${target.role}:${target.target_id}`}>
              <Td>
                {target.cash_proof?.proof_variant === "stock_buy_separate_fee_v1"
                  ? "Комиссия покупки акции"
                  : target.cash_proof?.proof_variant === "bond_source_caption_v1"
                    ? "Сделка с облигацией"
                    : target.cash_proof?.proof_variant === "statement_non_bond_separate_fee_v1"
                      ? "Комиссия по сделке"
                      : roleLabel(target.role)}
              </Td>
              <Td>
                {target.target_id}
                {target.role === "trade" && ` · ревизия ${target.trade_revision?.revision ?? "?"}`}
              </Td>
              <Td numeric>
                {target.role === "trade" &&
                target.cash_proof?.proof_variant === "bond_source_caption_v1" ? (
                  <span>
                    НКД по выписке:{" "}
                    {formatMoney(target.cash_proof.nkd_leg?.source_amount, { empty: "неизвестно" })}
                  </span>
                ) : target.role === "trade" ? (
                  <span
                    className={
                      target.cash_proof?.proof_variant === "stock_buy_separate_fee_v1"
                        ? styles.stockEvidence
                        : undefined
                    }
                  >
                    Расчёт: {formatMoney(signedMinor(target.cash_proof?.signed_minor?.settlement))},{" "}
                    {target.cash_proof?.proof_variant !== "stock_buy_separate_fee_v1" &&
                      target.cash_proof?.proof_variant !== "statement_non_bond_separate_fee_v1" && (
                        <>
                          НКД: {formatMoney(signedMinor(target.cash_proof?.signed_minor?.paid_nkd))}
                          ,{" "}
                        </>
                      )}
                    комиссия:{" "}
                    {formatMoney(signedMinor(target.cash_proof?.signed_minor?.commission))}. Сумма
                    сделки:{" "}
                    {formatMoney(signedMinor(target.cash_proof?.signed_minor?.native_total))},{" "}
                    {target.cash_proof?.proof_variant === "stock_buy_separate_fee_v1" && (
                      <>
                        брокерская комиссия B:{" "}
                        {formatMoney(signedMinor(target.cash_proof.signed_minor?.native_fee))},{" "}
                      </>
                    )}
                    {target.cash_proof?.proof_variant === "stock_buy_separate_fee_v1"
                      ? `без комиссии; независимое основание: ${target.cash_proof.claims?.basis_reference ?? "неизвестно"}`
                      : target.cash_proof?.proof_variant === "statement_non_bond_separate_fee_v1"
                        ? "без комиссии"
                        : target.cash_proof?.claims?.native_total_basis === "includes_paid_nkd"
                          ? "включает НКД"
                          : target.cash_proof?.claims?.native_total_basis === "excludes_paid_nkd"
                            ? "не включает НКД"
                            : "основание не указано"}
                  </span>
                ) : target.role === "account_fee" || target.role === "broker_bonus" ? (
                  formatMoney(target.facts?.amount, { empty: "неизвестно" })
                ) : (
                  formatMoney(
                    minor(
                      target.facts?.[
                        target.role === "coupon" || target.role === "dividend"
                          ? "net_amount_kopecks"
                          : "boundary_amount_kopecks"
                      ],
                    ),
                  )
                )}
              </Td>
              <Td>
                {target.role === "coupon" || target.role === "dividend"
                  ? formatMoney(
                      minor(
                        target.components
                          ? target.components.tax_amount_kopecks
                          : target.facts?.tax_amount_kopecks,
                      ),
                      { empty: "Неизвестно" },
                    )
                  : target.role === "broker_bonus"
                    ? "Неизвестно"
                    : "Не применяется"}
              </Td>
              <Td>
                {target.effective ? (
                  "Подтверждено"
                ) : (
                  <>
                    <strong>Требуется сверка</strong>
                    <p>
                      {target.exceptions.includes("money_source_changed") ||
                      target.exceptions.includes("money_source_union_changed")
                        ? "Изменились выписка или набор её подтверждений."
                        : target.exceptions.includes("money_mapping_changed") ||
                            target.exceptions.includes("dividend_identity_changed")
                          ? "Изменилась привязка счёта или бумаги."
                          : target.exceptions.includes("h2_authority_unavailable")
                            ? "Подтверждение пополнения утратило силу. Проверь разделы выписки и источник перевода."
                            : "Прежнее подтверждение утратило силу. Денежный факт сохранён."}
                    </p>
                    {["account_funding", "coupon", "dividend", "trade"].includes(target.role) && (
                      <p>
                        В открытом месяце выбери исходную выписку и строку операции. В меню
                        «Действие» выбери «Повторно подтвердить» и сверь дату, сумму и прежнюю
                        операцию в предпросмотре.
                      </p>
                    )}
                  </>
                )}
              </Td>
            </tr>
          ))}
        </tbody>
      </Table>
      <p>
        Сумма до налога и комиссия новых выплат неизвестны. Остаток в рублях не увеличивается.
        Полнота портфеля и точная доходность не подтверждены.
      </p>
      {saved.exceptions.length > 0 && (
        <details>
          <summary>Сохранившиеся ограничения</summary>
          <ul>
            {saved.exceptions.map((code) => (
              <li key={code}>{code}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

export function BrokerMoneyReview({
  baseRequestId,
  monthId,
  accountId,
  importId,
  closed,
  stored,
  originalFile,
  guided = false,
  sessionEpoch,
}: {
  baseRequestId: string;
  monthId: number;
  accountId: number;
  importId: number;
  closed: boolean;
  stored?: MoneyReadback | null;
  originalFile?: File;
  guided?: boolean;
  sessionEpoch?: number;
}) {
  const cache = useQueryClient();
  const [dividends, setDividends] = useState(false);
  const [dividendReferences, setDividendReferences] = useState<Record<string, string>>({});
  const instruments = useQuery({
    queryKey: ["money-bonds", dividends],
    queryFn: ({ signal }) => listInstruments(dividends ? {} : { instrument_type: "bond" }, signal),
    enabled: !closed,
  });
  const [files, setFiles] = useState<File[]>(() => (originalFile ? [originalFile] : []));
  const [preview, setPreview] = useState<MoneyPreview | null>(null);
  const [decisions, setDecisions] = useState<MoneyDecision[]>([]);
  const [tradeBases, setTradeBases] = useState<
    Record<string, "includes_paid_nkd" | "excludes_paid_nkd" | "">
  >({});
  const [stockBasisReferences, setStockBasisReferences] = useState<Record<string, string>>({});
  const stockSeed = (seed: MoneyDecision["seed"]) =>
    preview?.inventory.some(
      (row) =>
        identity(row.occurrence) === identity(seed) &&
        row.s1_kind === "commission" &&
        row.trade_identity != null,
    );
  const [reviewed, setReviewed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [currentPlan, setCurrentPlan] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<MoneyReadback | null>(null);
  const [pending, setPending] = useState<{
    committed: MoneyReadback | null;
    contract?: "broker_money_v3";
    digest: string;
    id: string;
  } | null>(null);
  const active = useRef(true);
  const generation = useRef(0);
  const scope = `${baseRequestId}:${monthId}:${accountId}:${sessionEpoch}`;
  const currentScope = useRef(scope);
  const closedRef = useRef(closed);
  closedRef.current = closed;
  const request = useRef<string | null>(null);
  useLayoutEffect(() => {
    currentScope.current = scope;
    generation.current++;
    setFiles(originalFile && !closed ? [originalFile] : []);
    setPreview(null);
    setDecisions([]);
    setTradeBases({});
    setStockBasisReferences({});
    setDividends(false);
    setDividendReferences({});
    setReviewed(false);
    setCurrentPlan(false);
    setPending(null);
    setSaved(null);
    setBusy(false);
    setError(null);
    request.current = null;
  }, [originalFile, scope, closed]);
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);
  useEffect(() => {
    if (stored) setSaved(null);
  }, [stored]);
  const intent = (selected = decisions): MoneyIntent => ({
    contract_version: dividends ? "broker_money_v2" : "broker_money_v1",
    base_request_id: baseRequestId,
    reporting_month_id: monthId,
    account_id: accountId,
    money_decisions: selected,
  });
  function invalidate() {
    generation.current++;
    setReviewed(false);
    setCurrentPlan(false);
    request.current = null;
    setError(null);
  }
  function valid(
    result: Pick<
      MoneyReadback,
      "contract_version" | "account_id" | "reporting_month_id" | "base_request_id"
    >,
    contract?: "broker_money_v3",
  ) {
    if (
      result.contract_version !==
        (contract ?? (dividends ? "broker_money_v2" : "broker_money_v1")) ||
      result.account_id !== accountId ||
      result.reporting_month_id !== monthId ||
      result.base_request_id !== baseRequestId
    )
      throw new Error("Получены денежные операции другого счёта, месяца или источника.");
  }
  async function applyRecognized() {
    if (files.length !== 1 || busy || closed || pending) return;
    invalidate();
    const version = generation.current;
    const current = () =>
      active.current &&
      generation.current === version &&
      currentScope.current === scope &&
      !closedRef.current;
    setBusy(true);
    try {
      const plan = await previewStatementMoney(files[0], baseRequestId);
      valid({ ...plan.intent, contract_version: "broker_money_v3" }, "broker_money_v3");
      if (!current()) return;
      if (plan.existing_request_id) {
        const read = await readBrokerMoney(plan.existing_request_id);
        valid(read, "broker_money_v3");
        if (current() && read.request_id === plan.existing_request_id) setSaved(read);
        return;
      }
      const command = {
        committed: null,
        contract: "broker_money_v3" as const,
        digest: plan.confirmation_digest,
        id: crypto.randomUUID(),
      };
      setPending(command);
      const committed = await applyStatementMoney(
        files[0],
        baseRequestId,
        command.digest,
        command.id,
      );
      if (current()) setPending({ ...command, committed });
      const read = await readBrokerMoney(command.id);
      checkReadback(read, { ...command, committed });
      if (!current()) return;
      setSaved(read);
      setPending(null);
      setPreview(null);
      await cache.invalidateQueries();
    } catch (e) {
      if (current()) setError(formatApiError(e));
    } finally {
      if (current()) setBusy(false);
    }
  }
  async function inspect(selected = decisions) {
    if (!files.length || busy || closed) return;
    invalidate();
    const version = generation.current;
    setBusy(true);
    try {
      const result = await previewBrokerMoney(files, intent(selected));
      valid(result);
      if (
        active.current &&
        generation.current === version &&
        currentScope.current === scope &&
        !closedRef.current
      ) {
        setPreview(result);
        setCurrentPlan(true);
      }
    } catch (e) {
      if (
        active.current &&
        generation.current === version &&
        currentScope.current === scope &&
        !closedRef.current
      )
        setError(formatApiError(e));
    } finally {
      if (
        active.current &&
        generation.current === version &&
        currentScope.current === scope &&
        !closedRef.current
      )
        setBusy(false);
    }
  }
  const fundingCandidates = (preview?.inventory ?? []).filter(
    (row) =>
      row.candidate_kind === "account_cash_in_candidate" &&
      !row.funding_source_tracked &&
      row.occurrence.import_id === importId &&
      !decisions.some((decision) => identity(decision.seed) === identity(row.occurrence)),
  );
  function inspectFunding() {
    const selected: MoneyDecision[] = [
      ...decisions,
      ...fundingCandidates.map(({ occurrence: { import_id, ordinal, section } }) => ({
        role: "account_funding" as const,
        seed: { import_id, ordinal, section },
      })),
    ];
    setDecisions(selected);
    void inspect(selected);
  }
  async function apply() {
    if (!preview || !reviewed || !currentPlan || busy || closed || pending) return;
    const version = generation.current;
    setBusy(true);
    setError(null);
    try {
      const selected = preview.decisions.map((proposed) => {
        const decision = { ...proposed.decision };
        if (decision.role === "coupon" && proposed.action !== "reuse")
          decision.coupon_claims = {
            reference: "desktop-specific-money-review",
            review_context_digest: proposed.review_context_digest ?? "",
            actual_coupon_payment: true,
            exact_row_instrument_link: true,
            complete_occurrence_set_is_one_event: true,
            existing_target_is_same_payment: decision.investment_cash_flow_id != null,
          };
        if (decision.role === "dividend" && proposed.action !== "reuse") {
          const reference = dividendReferences[identity(decision.seed)]?.trim();
          if (!reference || !/^[a-zA-Z0-9_-]{1,64}$/.test(reference))
            throw new Error("Укажи независимое основание окончательной суммы после налога.");
          decision.dividend_claims = {
            reference: "desktop-specific-dividend-review",
            independent_net_basis_reference: reference,
            review_context_digest: proposed.review_context_digest ?? "",
            actual_ordinary_stock_dividend: true,
            exact_row_stock_link: true,
            complete_occurrence_set_is_one_event: true,
            posted_amount_is_final_net_credit: true,
            withholding_is_embedded_not_additional_cash_leg: true,
            existing_target_is_same_payment: proposed.target_id != null,
          };
        }
        if (
          decision.role === "account_funding" &&
          proposed.h2_plan &&
          proposed.owner_flow_intent &&
          !proposed.funding_source_automatic
        )
          decision.owner_flow_intent = {
            ...proposed.owner_flow_intent,
            claims: ownerCashClaimsFor(proposed.h2_plan),
          };
        if (decision.role === "trade" && proposed.action !== "reuse") {
          if (stockSeed(decision.seed)) {
            const basisReference = stockBasisReferences[identity(decision.seed)]?.trim();
            if (!basisReference || !/^[a-zA-Z0-9_-]{1,64}$/.test(basisReference))
              throw new Error(
                "Укажи ссылку на независимо проверенное основание суммы без комиссии.",
              );
            decision.trade_claims = {
              proof_variant: "stock_buy_separate_fee_v1",
              reference: "desktop-specific-stock-fee-review",
              basis_reference: basisReference,
              review_context_digest: proposed.review_context_digest ?? "",
              exact_row_settled_buy_link: true,
              complete_occurrence_set_is_one_event: true,
              fee_separately_charged: true,
              native_total_basis_independently_proved: true,
              native_total_basis: "excludes_separate_fee",
            };
          } else {
            const basis = tradeBases[identity(decision.seed)];
            if (!basis)
              throw new Error("Подтверди независимое доказательство включения НКД в сумму сделки.");
            decision.trade_claims = {
              reference: "desktop-specific-native-cash-basis-review",
              review_context_digest: proposed.review_context_digest ?? "",
              exact_row_settled_buy_link: true,
              complete_occurrence_set_is_one_event: true,
              nkd_separately_posted: true,
              fee_separately_charged: true,
              native_total_basis_independently_proved: true,
              native_total_basis: basis,
            };
          }
        }
        return decision;
      });
      const requested = intent(selected);
      const confirmed = await previewBrokerMoney(files, requested);
      valid(confirmed);
      if (
        !active.current ||
        generation.current !== version ||
        currentScope.current !== scope ||
        closedRef.current
      )
        return;
      if (!confirmed.can_apply) {
        if (
          active.current &&
          generation.current === version &&
          currentScope.current === scope &&
          !closedRef.current
        ) {
          setPreview(confirmed);
          setReviewed(false);
        }
        throw new Error(confirmed.blockers.join("; "));
      }
      request.current ??= crypto.randomUUID();
      setPending({ committed: null, digest: confirmed.confirmation_digest, id: request.current });
      const committed = await applyBrokerMoney(
        files,
        requested,
        confirmed.confirmation_digest,
        request.current,
      );
      const awaiting = { committed, digest: confirmed.confirmation_digest, id: request.current };
      if (
        active.current &&
        generation.current === version &&
        currentScope.current === scope &&
        !closedRef.current
      )
        setPending(awaiting);
      const read = await readBrokerMoney(awaiting.id);
      valid(read);
      if (
        read.request_id !== request.current ||
        read.confirmation_digest !== confirmed.confirmation_digest ||
        JSON.stringify(read.accepted) !== JSON.stringify(committed.accepted) ||
        JSON.stringify(read.targets) !== JSON.stringify(committed.targets) ||
        JSON.stringify(read.current_targets) !== JSON.stringify(committed.current_targets)
      )
        throw new Error(
          "Независимое чтение не подтвердило сохранённые операции. Обнови состояние; повтор не создаёт новые деньги.",
        );
      if (
        !active.current ||
        generation.current !== version ||
        currentScope.current !== scope ||
        closedRef.current
      )
        return;
      setSaved(read);
      setPending(null);
      setPreview(null);
      setReviewed(false);
      await cache.invalidateQueries();
    } catch (e) {
      if (
        active.current &&
        generation.current === version &&
        currentScope.current === scope &&
        !closedRef.current
      )
        setError(formatApiError(e));
    } finally {
      if (
        active.current &&
        generation.current === version &&
        currentScope.current === scope &&
        !closedRef.current
      )
        setBusy(false);
    }
  }
  async function retryRead() {
    if (!pending || busy) return;
    const version = generation.current;
    setBusy(true);
    setError(null);
    try {
      const read = await readBrokerMoney(pending.id);
      checkReadback(read, pending);
      if (
        !active.current ||
        generation.current !== version ||
        currentScope.current !== scope ||
        closedRef.current
      )
        return;
      setSaved(read);
      setPending(null);
      setPreview(null);
      setReviewed(false);
      await cache.invalidateQueries();
    } catch (e) {
      if (
        active.current &&
        generation.current === version &&
        currentScope.current === scope &&
        !closedRef.current
      )
        setError(formatApiError(e));
    } finally {
      if (
        active.current &&
        generation.current === version &&
        currentScope.current === scope &&
        !closedRef.current
      )
        setBusy(false);
    }
  }
  function checkReadback(read: MoneyReadback, command: NonNullable<typeof pending>) {
    valid(read, command.contract);
    if (
      read.request_id !== command.id ||
      read.confirmation_digest !== command.digest ||
      (command.committed !== null &&
        (JSON.stringify(read.accepted) !== JSON.stringify(command.committed.accepted) ||
          JSON.stringify(read.targets) !== JSON.stringify(command.committed.targets) ||
          JSON.stringify(read.current_targets) !==
            JSON.stringify(command.committed.current_targets)))
    )
      throw new Error("Независимое чтение денежных операций не совпало с сохранённой записью.");
  }
  function update(decision: MoneyDecision) {
    setDecisions((rows) =>
      rows.map((row) => (identity(row.seed) === identity(decision.seed) ? decision : row)),
    );
    invalidate();
  }
  const current = saved ?? stored;
  const basisMissing = preview?.decisions.some(
    (p) =>
      (p.decision.role === "dividend" &&
        !/^[a-zA-Z0-9_-]{1,64}$/.test(
          dividendReferences[identity(p.decision.seed)]?.trim() ?? "",
        )) ||
      (p.decision.role === "trade" &&
        p.action !== "reuse" &&
        (stockSeed(p.decision.seed)
          ? !/^[a-zA-Z0-9_-]{1,64}$/.test(
              stockBasisReferences[identity(p.decision.seed)]?.trim() ?? "",
            )
          : !tradeBases[identity(p.decision.seed)])),
  );
  return (
    <div className={styles.stack}>
      {current && <MoneyStored saved={current} />}
      {pending && (
        <Button type="button" disabled={busy} onClick={() => void retryRead()}>
          Повторить чтение операций
        </Button>
      )}
      {!closed && (
        <details open={guided || undefined}>
          <summary>
            {guided ? "Разобрать денежные операции" : "Принять денежные операции в этот черновик"}
          </summary>
          <div className={styles.stack}>
            <Button
              type="button"
              disabled={busy || pending != null || files.length !== 1}
              onClick={() => void applyRecognized()}
            >
              Применить распознанные комиссии, промовыплаты, НКД и связанные переводы
            </Button>
            {!guided && (
              <p>
                Счёт #{accountId}. Точные даты и суммы в рублях взяты из источника. Одна запись
                дополняет существующий черновик. НКД и комиссия требуют отдельной доказанной связи с
                покупкой и независимого основания. Неразобранные строки сохраняют ограничения.
              </p>
            )}
            <label className={styles.field}>
              <input
                type="checkbox"
                checked={dividends}
                disabled={busy || pending != null}
                onChange={(e) => {
                  setDividends(e.target.checked);
                  setDecisions([]);
                  setPreview(null);
                  setDividendReferences({});
                  invalidate();
                }}
              />
              {guided
                ? "Проверить зачисления дивидендов"
                : "Проверять также точную чистую сумму дивидендов"}
            </label>
            <label className={styles.field}>
              {guided
                ? "Оригиналы XML для проверки операций"
                : "Оригинальные XML с денежными операциями, включая принятые пересекающиеся отчёты"}
              <input
                type="file"
                accept=".xml"
                multiple
                disabled={busy || pending != null}
                onChange={(e) => {
                  const additions = Array.from(e.target.files ?? []);
                  setFiles((prior) => [...prior, ...additions]);
                  e.target.value = "";
                  setDecisions([]);
                  setTradeBases({});
                  setPreview(null);
                  invalidate();
                }}
              />
            </label>
            <p>
              {guided
                ? "Добавь все принятые выписки, в которых есть эти операции."
                : "Сохранённый оригинал — только начальный кандидат. Добавь все принятые пересекающиеся отчёты; один файл не подтверждает полноту операций."}
            </p>
            <ul aria-label="Выбранные оригиналы с денежными операциями">
              {files.map((file, index) => (
                // biome-ignore lint/suspicious/noArrayIndexKey: Preserve duplicate exact originals for backend conflict checks; these rows have no local state.
                <li key={`${index}:${file.name}`}>
                  {file.name}{" "}
                  <Button
                    type="button"
                    disabled={busy || pending != null}
                    onClick={() => {
                      setFiles((prior) => prior.filter((_, i) => i !== index));
                      setDecisions([]);
                      setTradeBases({});
                      setStockBasisReferences({});
                      setPreview(null);
                      invalidate();
                    }}
                  >
                    Убрать {file.name}
                  </Button>
                </li>
              ))}
            </ul>
            <Button
              type="button"
              disabled={busy || !files.length || pending != null}
              onClick={() => void inspect()}
            >
              {guided ? "Проверить операции" : "Проверить денежные операции"}
            </Button>
            {preview && (
              <>
                {fundingCandidates.length > 0 && (
                  <Button type="button" disabled={busy || pending != null} onClick={inspectFunding}>
                    Подготовить распознанные пополнения
                  </Button>
                )}
                <Table>
                  <caption>Все наблюдения по денежным операциям</caption>
                  <thead>
                    <tr>
                      <Th>Источник / строка</Th>
                      <Th>Дата</Th>
                      <Th numeric>Сумма, ₽</Th>
                      <Th>Наблюдение</Th>
                      <Th>Решение</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {preview.inventory.map((row) => (
                      <tr key={identity(row.occurrence)}>
                        <Td>
                          #{row.occurrence.import_id} / {row.occurrence.ordinal + 1}
                        </Td>
                        <Td>{formatDate(row.date)}</Td>
                        <Td numeric>{formatMoney(row.signed_amount)}</Td>
                        <Td>
                          {row.description}
                          <br />
                          {row.candidate_kind}
                        </Td>
                        <Td>
                          {row.funding_source_tracked ? (
                            "Перевод между счетами. Сверь связанные проводки."
                          ) : row.occurrence.import_id === importId &&
                            ([
                              "coupon_paid_candidate",
                              "dividend_paid_candidate",
                              "account_cash_in_candidate",
                              "trade_paid_nkd_candidate",
                            ].includes(row.candidate_kind) ||
                              (row.s1_kind === "commission" &&
                                preview.trade_choices?.some(
                                  (trade) =>
                                    trade.source_identity === row.trade_identity &&
                                    trade.instrument_type === "stock",
                                ))) ? (
                            <label>
                              <input
                                type="checkbox"
                                disabled={busy}
                                checked={decisions.some(
                                  (d) => identity(d.seed) === identity(row.occurrence),
                                )}
                                onChange={(e) => {
                                  const seed = {
                                    import_id: row.occurrence.import_id,
                                    section: "money" as const,
                                    ordinal: row.occurrence.ordinal,
                                  };
                                  setDecisions((items) =>
                                    e.target.checked
                                      ? [
                                          ...items,
                                          {
                                            role:
                                              row.candidate_kind === "coupon_paid_candidate"
                                                ? "coupon"
                                                : row.candidate_kind === "dividend_paid_candidate"
                                                  ? "dividend"
                                                  : row.candidate_kind ===
                                                        "trade_paid_nkd_candidate" ||
                                                      row.s1_kind === "commission"
                                                    ? "trade"
                                                    : "account_funding",
                                            seed,
                                          },
                                        ]
                                      : items.filter((d) => identity(d.seed) !== identity(seed)),
                                  );
                                  invalidate();
                                }}
                              />
                              {row.s1_kind === "commission"
                                ? "Комиссия покупки акции"
                                : "Принять эту конкретную строку"}
                            </label>
                          ) : (
                            "Наблюдение / ограничение"
                          )}
                        </Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
                {preview.sources
                  .filter((source) => source.original_required)
                  .map((source) => (
                    <p role="alert" key={source.import_id}>
                      Нужен принятый оригинал источника #{source.import_id},{" "}
                      {source.source.covered_from} — {source.source.covered_to}.
                    </p>
                  ))}
              </>
            )}
            {decisions.map((decision) => (
              <div key={identity(decision.seed)} className={styles.stack}>
                <p>
                  Строка #{decision.seed.import_id} / {decision.seed.ordinal + 1}:{" "}
                  {stockSeed(decision.seed) ? "Комиссия покупки акции" : roleLabel(decision.role)}
                </p>
                {(decision.role === "coupon" || decision.role === "dividend") && (
                  <>
                    <label className={styles.field}>
                      {decision.role === "dividend"
                        ? "Подтверждённая акция для строки"
                        : "Подтверждённая облигация для строки"}{" "}
                      {decision.seed.ordinal + 1}
                      <select
                        disabled={busy}
                        value={decision.instrument_id ?? ""}
                        onChange={(e) =>
                          update({
                            ...decision,
                            instrument_id: Number(e.target.value) || undefined,
                          })
                        }
                      >
                        <option value="">
                          {decision.role === "dividend"
                            ? "Выбери точную акцию"
                            : "Выбери точную облигацию"}
                        </option>
                        {instruments.data
                          ?.filter(
                            (i) =>
                              i.currency === "RUB" &&
                              i.instrument_type ===
                                (decision.role === "dividend" ? "stock" : "bond"),
                          )
                          .map((i) => (
                            <option key={i.id} value={i.id}>
                              {i.short_name === undefined
                                ? i.name
                                : (i.short_name ?? "Без названия")}{" "}
                              · {i.isin}
                            </option>
                          ))}
                      </select>
                    </label>
                    {decision.role === "dividend" && (
                      <label className={styles.field}>
                        Независимое основание окончательной суммы после налога
                        <input
                          disabled={busy}
                          value={dividendReferences[identity(decision.seed)] ?? ""}
                          onChange={(e) => {
                            setDividendReferences({
                              ...dividendReferences,
                              [identity(decision.seed)]: e.target.value,
                            });
                            invalidate();
                          }}
                        />
                      </label>
                    )}
                    <label className={styles.field}>
                      ID уже принятой той же выплаты, если она существует
                      <input
                        type="number"
                        min="1"
                        disabled={busy}
                        value={decision.investment_cash_flow_id ?? ""}
                        onChange={(e) =>
                          update({
                            ...decision,
                            investment_cash_flow_id: Number(e.target.value) || undefined,
                          })
                        }
                      />
                    </label>
                  </>
                )}
                {decision.role === "trade" && (
                  <>
                    <label className={styles.field}>
                      {stockSeed(decision.seed)
                        ? "Точное исполнение покупки акции для строки"
                        : "Точное исполнение покупки для НКД строки"}{" "}
                      {decision.seed.ordinal + 1}
                      <select
                        disabled={busy}
                        value={decision.trade_id ?? ""}
                        onChange={(e) => {
                          const trade = preview?.trade_choices?.find(
                            (t) => t.trade_id === Number(e.target.value),
                          );
                          update({
                            ...decision,
                            trade_id: trade?.trade_id,
                            expected_trade_revision: Number(trade?.revision?.revision) || undefined,
                          });
                        }}
                      >
                        <option value="">Выбери подтверждённое исполнение</option>
                        {preview?.trade_choices?.map((t) => (
                          <option key={t.trade_id} value={t.trade_id}>
                            #{t.trade_id} · исходные строки {t.ids.join(" / ")} · {t.core.isin} ·{" "}
                            {t.core.trade_time} · T {t.core.trade_amount} · ревизия{" "}
                            {t.revision?.revision}
                          </option>
                        ))}
                      </select>
                    </label>
                    {stockSeed(decision.seed) ? (
                      <>
                        <label className={styles.field}>
                          Независимое основание суммы без комиссии
                          <input
                            disabled={busy}
                            value={stockBasisReferences[identity(decision.seed)] ?? ""}
                            onChange={(e) => {
                              setStockBasisReferences({
                                ...stockBasisReferences,
                                [identity(decision.seed)]: e.target.value,
                              });
                              invalidate();
                            }}
                          />
                        </label>
                        <p>
                          Укажи идентификатор независимо проверенного подтверждения (латиница,
                          цифры, _ или -). Источник должен доказывать, что сумма T в выписке
                          исключает эту комиссию, а F — отдельное списание B, не включённое в S.
                          Равенство −S = T и −F = B само этого не доказывает. Подтверди исполненную
                          покупку акции в рублях и полный набор исходных строк.
                        </p>
                      </>
                    ) : (
                      <>
                        <label className={styles.field}>
                          Независимо доказанное включение НКД в сумму сделки по выписке
                          <select
                            disabled={busy}
                            value={tradeBases[identity(decision.seed)] ?? ""}
                            onChange={(e) => {
                              setTradeBases({
                                ...tradeBases,
                                [identity(decision.seed)]: e.target.value as
                                  | "includes_paid_nkd"
                                  | "excludes_paid_nkd"
                                  | "",
                              });
                              invalidate();
                            }}
                          >
                            <option value="">Основание не подтверждено</option>
                            <option value="includes_paid_nkd">
                              Источник доказывает: T включает НКД
                            </option>
                            <option value="excludes_paid_nkd">
                              Источник доказывает: T не включает НКД
                            </option>
                          </select>
                        </label>
                        <p>
                          Равенство сумм не доказывает основание. Подтверди исходную строку НКД →
                          это исполненная покупка облигации в рублях, полный набор наблюдений одной
                          проводки, отдельно списанные НКД и ненулевую комиссию по ID исходного
                          документа. S + N + F учитываются один раз; EOD НКД и себестоимость
                          неизвестны.
                        </p>
                      </>
                    )}
                  </>
                )}
                <label className={styles.field}>
                  Действие для строки {decision.seed.ordinal + 1}
                  <select
                    disabled={busy}
                    value={decision.operation ?? "accept"}
                    onChange={(e) =>
                      update({
                        ...decision,
                        operation: e.target.value as MoneyDecision["operation"],
                      })
                    }
                  >
                    <option value="accept">Принять / переиспользовать</option>
                    <option value="corroborate">Дополнить доказательства той же выплаты</option>
                    <option value="reaffirm">Повторно подтвердить отозванные доказательства</option>
                  </select>
                </label>
              </div>
            ))}
            {preview && preview.decisions.length > 0 && (
              <>
                {preview.expected_effects && (
                  <p>
                    При успешном сохранении: новых купонов —{" "}
                    {preview.expected_effects.new_coupon_facts}, новых пополнений счёта —{" "}
                    {preview.expected_effects.new_account_flow_facts}. Чистая сумма выбранных
                    купонов:{" "}
                    {formatMoney(minor(preview.expected_effects.selected_coupon_net_minor), {
                      empty: "Неизвестно",
                    })}
                    . Внешний денежный поток и дополнительное изменение остатка — 0.
                    {preview.contract_version === "broker_money_v2" && (
                      <>
                        {" "}
                        Новых дивидендов — {preview.expected_effects.new_dividend_facts}; после
                        налога:{" "}
                        {formatMoney(minor(preview.expected_effects.selected_dividend_net_minor), {
                          empty: "Неизвестно",
                        })}
                        . Сумма до налога и комиссия неизвестны.
                      </>
                    )}
                  </p>
                )}
                {preview.decisions.map((proposed) => (
                  <div key={identity(proposed.decision.seed)}>
                    <p>
                      Решение строки {proposed.decision.seed.ordinal + 1}: {proposed.action}; цель{" "}
                      {proposed.target_id ?? "новое событие"}. Все наблюдения одной выплаты:{" "}
                      {proposed.occurrences
                        .map((o) => `#${o.import_id}/${o.ordinal + 1}`)
                        .join(", ")}
                      .
                    </p>
                    {proposed.decision.operation === "reaffirm" && proposed.target_id != null && (
                      <p>
                        Повторная сверка прежней операции. Проверь оригинал и убедись, что новых
                        денежных операций в предпросмотре нет.
                      </p>
                    )}
                    {proposed.decision.role === "coupon" ? (
                      <p>
                        Подтверждаю фактический купон, точную связь этой строки с выбранной
                        облигацией и что полный набор наблюдений — одна выплата. При выборе
                        существующей цели это именно та же выплата.
                      </p>
                    ) : proposed.decision.role === "dividend" ? (
                      <p>
                        Подтверждаю обычный дивиденд по точной акции; полный набор наблюдений
                        представляет одно событие. Сумма — окончательное зачисление после налога с
                        уже удержанным налогом; отдельного налогового списания, возврата, сторно или
                        частичного зачисления нет. Число налога в тексте остаётся примечанием и не
                        заполняет налог денежного факта.
                      </p>
                    ) : proposed.decision.role === "trade" ? (
                      <div>
                        {stockSeed(proposed.decision.seed) ? (
                          <p>
                            Покупка акции по исходному документу {proposed.native_ids?.join(" / ")}.
                            Подтверждаю независимое основание суммы без комиссии и две денежные роли
                            одного исполнения.
                          </p>
                        ) : (
                          <p>
                            Покупка по исходному документу {proposed.native_ids?.join(" / ")}.
                            Подтверждаю связь 1:1 и независимое доказательство основания, отдельно
                            зачисленные НКД и комиссию. Все три денежных списания принадлежат одному
                            исполнению.
                          </p>
                        )}
                        {proposed.cash_review && (
                          <p>
                            Расчёт по выписке {formatMoney(proposed.cash_review.settlement)},{" "}
                            {!stockSeed(proposed.decision.seed) && (
                              <>НКД {formatMoney(proposed.cash_review.paid_nkd)}, </>
                            )}
                            комиссия по выписке {formatMoney(proposed.cash_review.commission)}.
                            Сумма сделки в отчёте {formatMoney(proposed.cash_review.native_total)},{" "}
                            {!stockSeed(proposed.decision.seed) && (
                              <>НКД {formatMoney(proposed.cash_review.native_nkd)}, </>
                            )}
                            комиссия в отчёте {formatMoney(proposed.cash_review.native_fee)}.
                            Денежный расчёт {formatDate(proposed.cash_review.settlement_date ?? "")}
                            , поставка {formatDate(proposed.cash_review.depo_settlement_date ?? "")}
                            .
                          </p>
                        )}
                      </div>
                    ) : proposed.funding_source_automatic ? (
                      <p>
                        Распознано пополнение с ранее подтверждённого счёта ••••{" "}
                        {proposed.funding_source?.last_four}.
                      </p>
                    ) : (
                      <p>
                        Сверь счёт списания с банковской выпиской. Подтверди, что все показанные
                        строки описывают одно денежное пополнение с твоего счёта вне учёта Hermes.
                        Если это перевод между счетами в Hermes, сверяй его как внутренний перевод.
                      </p>
                    )}
                  </div>
                ))}
                <label className={styles.review}>
                  <input
                    type="checkbox"
                    checked={reviewed}
                    disabled={busy || !currentPlan || basisMissing}
                    onChange={(e) => setReviewed(e.target.checked)}
                  />
                  Я подтверждаю перечисленные решения по денежным операциям и полный набор
                  наблюдений.
                </label>
                <Button
                  type="button"
                  disabled={busy || !reviewed || !currentPlan || pending != null || basisMissing}
                  onClick={() => void apply()}
                >
                  Принять выбранные денежные операции
                </Button>
              </>
            )}
            {preview && preview.blockers.length > 0 && (
              <details>
                <summary>Недостающие подтверждения и конфликты</summary>
                <ul>
                  {preview.blockers.map((code) => (
                    <li key={code}>{code}</li>
                  ))}
                </ul>
              </details>
            )}
            {error && <p role="alert">{error}</p>}
          </div>
        </details>
      )}
    </div>
  );
}
