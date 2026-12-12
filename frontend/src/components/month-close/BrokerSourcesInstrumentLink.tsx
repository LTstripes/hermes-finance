import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { listInstruments } from "../../api/instruments";
import { listPositions } from "../../api/positions";
import type { BrokerSourceOperation } from "../../api/brokerSources";
import { Button } from "../ui";
import styles from "./SourceIntakeUpload.module.css";

function validIsin(value: string | null | undefined): value is string {
  return typeof value === "string" && /^[A-Z]{2}[A-Z0-9]{9}[0-9]$/.test(value);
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
  const [selectedId, setSelectedId] = useState("");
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
  const selected = choices.find((instrument) => String(instrument.id) === selectedId);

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
              onChange={(event) => setSelectedId(event.target.value)}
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
