import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { BrokerSourceOperation } from "../../api/brokerSources";
import { listInstruments } from "../../api/instruments";
import { listPositions } from "../../api/positions";
import { Button } from "../ui";
import styles from "./SourceIntakeUpload.module.css";

function validIsin(value: string | null | undefined): value is string {
  return typeof value === "string" && /^[A-Z]{2}[A-Z0-9]{9}[0-9]$/.test(value);
}

function normalizeIssuer(value: string | null | undefined): string {
  return (value ?? "")
    .toLocaleLowerCase("ru-RU")
    .replace(/[«»“”„"'`]/g, "")
    .replace(/^(?:ооо|ао|пао|оао)\s+/u, "")
    .replace(/\s*\((?:ооо|ао|пао|оао)\)\s*$/u, "")
    .replace(/\s+/g, " ")
    .trim();
}

function matchesIssuer(
  instrumentName: string,
  issuer: string | null | undefined,
  instrumentType: string,
): boolean {
  const expected = normalizeIssuer(issuer);
  const actual = normalizeIssuer(instrumentName);
  if (!expected || actual === expected) return Boolean(expected);
  if (instrumentType !== "bond") return false;
  const withoutSeries = actual.replace(
    /\s+(?:[0-9]{3}[A-ZА-ЯЁ]-[0-9]{2}|(?:БО|BO)-[A-ZА-ЯЁ][0-9]{2})$/iu,
    "",
  );
  return withoutSeries === expected;
}

export function BrokerSourcesInstrumentLink({
  monthId,
  operation,
  busy,
  hasOriginal,
  onLink,
}: {
  monthId: number;
  operation: BrokerSourceOperation;
  busy: boolean;
  hasOriginal: boolean;
  onLink: (instrumentId: number) => void;
}) {
  const accountId = operation.account_id;
  const catalog = useQuery({
    queryKey: ["broker-source-instrument-link-catalog"],
    queryFn: ({ signal }) => listInstruments({ active: true }, signal),
    networkMode: "always",
    retry: 1,
  });
  const positions = useQuery({
    queryKey: ["broker-source-instrument-link-positions", monthId, accountId],
    queryFn: ({ signal }) => listPositions(monthId, accountId ?? undefined, signal),
    enabled: accountId !== null,
    networkMode: "always",
    retry: 1,
  });
  const [manualSelection, setManualSelection] = useState<{ key: string; id: string } | null>(null);
  const validCatalog = (catalog.data ?? []).filter(
    (instrument) =>
      instrument.is_active &&
      validIsin(instrument.isin) &&
      (instrument.currency ?? "").trim().toUpperCase() === "RUB",
  );
  const expectedType = operation.classification === "coupon" ? "bond" : "stock";
  const choices = validCatalog.filter((instrument) => instrument.instrument_type === expectedType);
  const holdingsLabel = expectedType === "bond" ? "Облигации этого счёта" : "Акции этого счёта";
  const heldIds = new Set((positions.data ?? []).map((position) => position.instrument_id));
  const holdings = choices.filter((instrument) => heldIds.has(instrument.id));
  const others = choices.filter((instrument) => !heldIds.has(instrument.id));
  const issuerMatches = holdings.filter((instrument) =>
    matchesIssuer(instrument.name, operation.security_issuer, expectedType),
  );
  const accountSuggestion = issuerMatches.length === 1 ? issuerMatches[0] : null;
  const referenceSuggestion = choices.find(
    (instrument) => instrument.id === operation.instrument_id,
  );
  const suggestion = referenceSuggestion ?? accountSuggestion;
  const selectionKey = [
    monthId,
    accountId ?? "",
    operation.occurrence.import_id,
    operation.occurrence.ordinal,
    operation.security_reg_number ?? "",
    operation.instrument_id ?? "",
  ].join(":");
  const selectedId =
    manualSelection?.key === selectionKey
      ? manualSelection.id
      : suggestion
        ? String(suggestion.id)
        : "";
  const selected = choices.find((instrument) => String(instrument.id) === selectedId);
  const showSuggestion = Boolean(suggestion) && manualSelection?.key !== selectionKey;

  return (
    <div className={styles.instrumentLink}>
      {catalog.isError ? (
        <p>Не удалось загрузить каталог бумаг.</p>
      ) : catalog.isPending ? (
        <p>Загружаем каталог бумаг…</p>
      ) : choices.length === 0 ? (
        <p>
          {expectedType === "bond"
            ? "Нет активных облигаций с корректным ISIN."
            : "Нет активных акций с корректным ISIN."}
        </p>
      ) : (
        <>
          <label>
            Бумага
            <select
              aria-label="Бумага для сопоставления"
              value={selectedId}
              onChange={(event) =>
                setManualSelection({ key: selectionKey, id: event.target.value })
              }
              disabled={busy || catalog.isPending}
            >
              <option value="">Выбери бумагу</option>
              {holdings.length > 0 && (
                <optgroup label={holdingsLabel}>
                  {holdings.map((instrument) => (
                    <option key={instrument.id} value={instrument.id}>
                      {instrument.name} · {instrument.isin}
                    </option>
                  ))}
                </optgroup>
              )}
              {others.length > 0 && (
                <optgroup label="Остальные бумаги каталога">
                  {others.map((instrument) => (
                    <option key={instrument.id} value={instrument.id}>
                      {instrument.name} · {instrument.isin}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </label>
          {showSuggestion && suggestion && (
            <p>
              {referenceSuggestion
                ? "Предложено по госномеру — подтверди"
                : "Предложено по счёту — подтверди"}
            </p>
          )}
          <Button
            type="button"
            variant="primary"
            size="sm"
            disabled={busy || !selected}
            onClick={() => selected && onLink(selected.id)}
          >
            {hasOriginal ? "Привязать и записать" : "Привязать бумагу"}
          </Button>
        </>
      )}
    </div>
  );
}
