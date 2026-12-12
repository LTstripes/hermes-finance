import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { Link } from "react-router";

import { formatApiError } from "../api/client";
import { listAllSourceIntakes, readSourceIntake } from "../api/sourceIntake";
import { BrokerProvisionalEstimate } from "../components/month-close/BrokerProvisionalEstimate";
import { formatDate } from "../lib/format";
import { UiV2DataFrame } from "./UiV2DataShell";
import { UiV2Loading, UiV2Notice } from "./UiV2StateBlocks";

/** Read-only browser for saved source records; new originals are uploaded in their month. */
export default function UiV2SourceIntakePage() {
  const list = useQuery({
    queryKey: ["source-intakes", "all"],
    queryFn: ({ signal }) => listAllSourceIntakes(signal),
  });
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const detail = useQuery({
    queryKey: ["source-intake", "detail", selectedId],
    queryFn: ({ signal }) => readSourceIntake(selectedId as number, signal),
    enabled: selectedId !== null,
  });
  const selected = selectedId !== null ? (detail.data ?? null) : null;
  const intakes = list.data ?? [];

  let content: ReactNode;
  if (list.isPending) {
    content = <UiV2Loading label="Читаем сохранённые разборы источника…" />;
  } else if (list.isError) {
    content = (
      <UiV2Notice
        title="Не удалось прочитать сохранённые разборы"
        retry={() => void list.refetch()}
      >
        {formatApiError(list.error)}
      </UiV2Notice>
    );
  } else if (intakes.length === 0) {
    content = (
      <UiV2Notice title="Сохранённых разборов пока нет">
        Загрузи выписку в выбранном финансовом месяце. В этом журнале можно будет посмотреть её
        сохранённый разбор.
      </UiV2Notice>
    );
  } else {
    content = (
      <>
        <label>
          Сохранённый разбор
          <select
            aria-label="Сохранённый разбор"
            value={selectedId ?? ""}
            onChange={(event) =>
              setSelectedId(event.target.value ? Number(event.target.value) : null)
            }
          >
            <option value="">Выбери разбор</option>
            {intakes.map((intake) => (
              <option key={intake.id} value={intake.id}>
                #{intake.id} · {formatDate(intake.covered_from)} — {formatDate(intake.covered_to)} ·{" "}
                {intake.state.reporting_month_id === null ? "без привязки" : "привязан к месяцу"} ·{" "}
                {intake.observations.length} наблюдений
              </option>
            ))}
          </select>
        </label>
        {selectedId !== null && detail.isPending && (
          <UiV2Loading label="Читаем выбранный разбор…" />
        )}
        {detail.isError && (
          <UiV2Notice
            title="Не удалось прочитать выбранный разбор"
            retry={() => void detail.refetch()}
          >
            {formatApiError(detail.error)}
          </UiV2Notice>
        )}
        {selected && (
          <>
            <p role="status">
              #{selected.id} · {formatDate(selected.covered_from)} —{" "}
              {formatDate(selected.covered_to)} ·{" "}
              {selected.state.reporting_month_id === null
                ? "без привязки к счёту или месяцу"
                : `привязан к месяцу #${selected.state.reporting_month_id}`}{" "}
              · наблюдений: {selected.observations.length} · исключений:{" "}
              {selected.exceptions.length}
            </p>
            <p>
              Для новой выписки перейди к брокерским выпискам выбранного месяца:{" "}
              <Link to="/v2/close?panel=brokers">Загрузить в месяце…</Link>
            </p>
            <BrokerProvisionalEstimate
              key={`${selected.id}:${selected.head_seq}:${selected.manifest_digest}`}
              intake={selected}
              file={null}
            />
          </>
        )}
      </>
    );
  }

  return (
    <UiV2DataFrame
      active="source-intake"
      subtitle={
        intakes.length > 0
          ? "Здесь можно прочитать сохранённые разборы источников. Новые выписки загружай в разделе брокерских выписок месяца."
          : undefined
      }
      title="Разбор источника"
    >
      {content}
    </UiV2DataFrame>
  );
}
