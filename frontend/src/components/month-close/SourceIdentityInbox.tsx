import { useEffect, useRef, useState } from "react";
import {
  type BrokerMonthPreview,
  type InstrumentDecision,
  lookupPublicIdentities,
} from "../../api/brokerMonths";
import { formatApiError } from "../../api/client";
import type { SourceIntake } from "../../api/sourceIntake";
import { brokerSourceTitle, currencyProvenanceTitle } from "../../lib/ownerCopy";
import { Button, Table, Td, Th } from "../ui";
import styles from "./BrokerMonthReview.module.css";
import { useBrokerOriginalSession } from "./brokerOriginalSession";

export function SourceIdentityInbox({
  preview,
  disabled,
  onReview,
  onDirtyChange,
  assessments,
  overrides,
  onCurrency,
}: {
  preview: Pick<BrokerMonthPreview, "identity" | "exceptions" | "instrument_decisions">;
  disabled: boolean;
  onReview: (decisions: InstrumentDecision[]) => void;
  onDirtyChange?: (dirty: boolean) => void;
  assessments?: SourceIntake["proposals"];
  overrides?: Record<string, string>;
  onCurrency?: (isin: string, currency: string) => void;
}) {
  const { session, original } = useBrokerOriginalSession();
  const [choices, setChoices] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      (preview.instrument_decisions ?? []).map((d) => [
        d.isin,
        d.hermes_id ? `card:${d.hermes_id}` : `official:${d.proof_id}`,
      ]),
    ),
  );
  const [error, setError] = useState<string | null>(null);
  const initialChoices = useRef(choices);
  const dirty =
    JSON.stringify(Object.entries(choices).sort()) !==
    JSON.stringify(Object.entries(initialChoices.current).sort());
  useEffect(() => {
    onDirtyChange?.(dirty);
    return () => onDirtyChange?.(false);
  }, [dirty, onDirtyChange]);
  const [looking, setLooking] = useState(false);
  const request = useRef(0);
  const instruments = preview.identity?.instruments ?? [];
  const pending = instruments.filter((i) => i.intake_status === "pending_review");
  const matched = instruments.filter((i) => i.intake_status === "matched");
  const needed = [
    ...new Set(
      pending
        .filter((i) => i.hermes_id == null && /^[A-Z]{2}[A-Z0-9]{9}[0-9]$/.test(i.isin))
        .map((i) => i.isin),
    ),
  ].filter((isin) => !original.publicResults.some((r) => r.isin === isin));
  const lookupKey = needed.join(",");
  useEffect(() => {
    if (!original.lookupConsent || !lookupKey || disabled) return;
    const epoch = original.epoch;
    const version = ++request.current;
    const abort = new AbortController();
    setLooking(true);
    setError(null);
    void (async () => {
      try {
        const results = [];
        const isins = lookupKey.split(",");
        for (let index = 0; index < isins.length; index += 32) {
          const batch = await lookupPublicIdentities(isins.slice(index, index + 32), abort.signal);
          if (abort.signal.aborted || session.snapshot().epoch !== epoch) return;
          results.push(...batch);
        }
        if (version === request.current && !abort.signal.aborted) session.publicMetadata(results);
      } catch (e) {
        if (!abort.signal.aborted && version === request.current) setError(formatApiError(e));
      } finally {
        if (!abort.signal.aborted && version === request.current) setLooking(false);
      }
    })();
    return () => {
      abort.abort();
      setLooking(false);
    };
  }, [lookupKey, original.lookupConsent, original.epoch, disabled, session]);
  if (!preview.identity) return null;
  function review() {
    const decisions = new Map((preview.instrument_decisions ?? []).map((d) => [d.isin, d]));
    for (const [isin, choice] of Object.entries(choices)) {
      if (choice.startsWith("official:")) decisions.set(isin, { isin, proof_id: choice.slice(9) });
      else if (choice.startsWith("card:"))
        decisions.set(isin, { isin, hermes_id: Number(choice.slice(5)) });
      else decisions.delete(isin);
    }
    onReview([...decisions.values()]);
  }
  return (
    <section aria-label="Очередь идентификации источника" className={styles.stack}>
      <p>
        Результаты сопоставления: совпало — {matched.length}; нужна проверка — {pending.length}.
        Разобраны все строки оригинала. Это ещё не принятый финансовый черновик.
      </p>
      <p>
        Нераспознанных финансовых данных: {preview.exceptions.length}. Денежные операции и закрытие
        проверяются отдельно.
      </p>
      {pending.length > 0 || original.lookupConsent ? (
        <label className={styles.review}>
          <input
            type="checkbox"
            checked={original.lookupConsent}
            disabled={disabled}
            onChange={(e) => session.consent(e.target.checked)}
          />{" "}
          Разрешаю поиск бумаг в публичном каталоге Московской биржи для этой сессии
        </label>
      ) : null}
      <p>
        Наружу уходят только ISIN/SECID. Оригинал, имя файла, счета, суммы и количества не
        передаются. Разрешение можно отозвать; новые запросы прекратятся.
      </p>
      {looking ? <p role="status">Ищем публичные варианты до ручного разбора…</p> : null}
      {error ? <p role="alert">{error}</p> : null}
      {pending.length && original.lookupConsent && !looking ? (
        <Button
          type="button"
          disabled={disabled}
          onClick={() => {
            session.refreshPublic();
            onReview([]);
          }}
        >
          Обновить публичные варианты и проверить
        </Button>
      ) : null}
      <details className={styles.sourceName}>
        <summary>Все сопоставленные бумаги ({matched.length})</summary>
        <ul>
          {matched.map((i) => (
            <li key={i.isin}>
              {i.source_name} · {i.isin} · {i.instrument_type} · {i.currency ?? "валюта неизвестна"}{" "}
              · совпало
              {i.hermes_id == null
                ? " — подтверждённое предложение создания"
                : ` · #${i.hermes_id}`}
              {assessments?.find((a) => a.isin === i.isin)?.currency_assessment.basis ===
              "existing_catalogue"
                ? " · Валюта из каталога; это не новое подтверждение источника"
                : ""}
            </li>
          ))}
        </ul>
      </details>
      {pending.length ? (
        <>
          <p>
            Остались строки без решения. Отложенные строки остаются видимыми и блокируют сохранение
            всего исходного черновика.
          </p>
          <Table aria-label="Очередь ручной идентификации">
            <thead>
              <tr>
                <Th>Бумага источника</Th>
                <Th>Причины</Th>
                {onCurrency && <Th>Валюта предложения</Th>}
                <Th>Варианты с доказательствами</Th>
              </tr>
            </thead>
            <tbody>
              {pending.map((item) => {
                const official = original.publicResults.find((r) => r.isin === item.isin);
                return (
                  <tr key={item.isin}>
                    <Td>
                      {item.source_name ?? "Имя неизвестно"}
                      <br />
                      {item.isin} · {item.instrument_type ?? "тип неизвестен"}
                      <br />
                      Строки:{" "}
                      {item.observations?.map((r) => `${r.section} #${r.ordinal + 1}`).join(", ")}
                    </Td>
                    <Td>
                      <span className={styles.sourceName}>
                        {item.review_reasons?.map((c) => brokerSourceTitle(c) ?? c).join(", ")}
                      </span>
                      {official?.reasons.length ? <p>{official.reasons.join(", ")}</p> : null}
                    </Td>
                    {onCurrency && (
                      <Td>
                        <label className={styles.field}>
                          Явная валюта для {item.isin}
                          <input
                            aria-label={`Валюта предложения ${item.isin}`}
                            maxLength={3}
                            pattern="[A-Z]{3}"
                            disabled={disabled}
                            value={overrides?.[item.isin] ?? ""}
                            onChange={(e) => onCurrency(item.isin, e.target.value.toUpperCase())}
                          />
                        </label>
                        <p>
                          {assessments?.find((a) => a.isin === item.isin)?.currency_assessment
                            .effective_currency ?? "валюта неизвестна"}
                          {" · "}
                          {currencyProvenanceTitle(
                            assessments?.find((a) => a.isin === item.isin)?.currency_assessment
                              .basis ?? "unknown",
                          )}
                        </p>
                        <p>Изменение сохраняется в разборе; финансовую проверку оно не отменяет.</p>
                      </Td>
                    )}
                    <Td>
                      <label className={styles.field}>
                        Решение для {item.isin}
                        <select
                          value={choices[item.isin] ?? ""}
                          disabled={disabled || looking}
                          onChange={(e) =>
                            setChoices((prior) => ({ ...prior, [item.isin]: e.target.value }))
                          }
                        >
                          <option value="">Отложить — оставить на проверку</option>
                          {item.candidates?.map((c) => (
                            <option
                              key={c.hermes_id}
                              value={`card:${c.hermes_id}`}
                              disabled={c.reasons.length > 0}
                            >
                              #{c.hermes_id} {c.name} · {c.isin ?? "NULL-ISIN"} ·{" "}
                              {c.currency ?? "валюта неизвестна"} {c.reasons.join(", ")}
                            </option>
                          ))}
                          {official?.candidates.map((c) => (
                            <option
                              key={c.secid}
                              value={`official:${official.proof_id}`}
                              disabled={
                                official.reasons.length > 0 ||
                                c.reasons.length > 0 ||
                                c.instrument_type !== item.instrument_type ||
                                c.currency !== "RUB" ||
                                new Date(official.expires_at).getTime() <= Date.now()
                              }
                            >
                              Создать: {c.name} · {c.secid} · {c.currency ?? "валюта неизвестна"}{" "}
                              {c.reasons.join(", ")}{" "}
                              {c.currency && c.currency !== "RUB"
                                ? "instrument_currency_unsupported"
                                : ""}
                            </option>
                          ))}
                        </select>
                      </label>
                      {official?.candidates.map((c) => (
                        <p key={c.secid}>
                          <a href={c.url} target="_blank" rel="noreferrer">
                            MOEX: {c.secid}
                          </a>{" "}
                          · {official.retrieved_at} · {c.reasons.join(", ")}
                        </p>
                      ))}
                    </Td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
          <Button
            type="button"
            disabled={disabled || looking || !Object.values(choices).some(Boolean)}
            onClick={review}
          >
            Подтвердить решения и заново проверить весь оригинал
          </Button>
        </>
      ) : null}
    </section>
  );
}
