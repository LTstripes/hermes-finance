import { Link } from "react-router";

import type { MyBrokerImport, MyBrokerPreview } from "../api/mybrokerImport";

function stable(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stable).join(",")}]`;
  if (value !== null && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return `{${Object.keys(record)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${stable(record[key])}`)
      .join(",")}}`;
  }
  return JSON.stringify(value);
}

export function verifyMyBrokerReadback(
  preview: MyBrokerPreview,
  applied: MyBrokerImport,
  reread: MyBrokerImport,
) {
  if (
    applied.import_id !== reread.import_id ||
    applied.confirmation_digest !== reread.confirmation_digest ||
    stable(preview.document) !== stable(reread.document) ||
    stable(preview.mappings) !== stable(reread.mappings) ||
    stable(preview.instrument_choices ?? []) !== stable(reread.instrument_choices ?? []) ||
    stable(preview.counts ?? null) !== stable(reread.counts ?? null) ||
    stable(applied.instrument_dispositions ?? []) !==
      stable(reread.instrument_dispositions ?? []) ||
    (reread.instrument_dispositions ?? []).some((item) => item.effective_state !== "accepted") ||
    stable(
      (preview.instrument_dispositions ?? []).map((item) => [
        item.isin,
        item.source_set_fingerprint,
      ]),
    ) !==
      stable(
        (reread.instrument_dispositions ?? []).map((item) => [
          item.isin,
          item.source_set_fingerprint,
        ]),
      ) ||
    reread.coverage_state !== "unknown"
  ) {
    throw new Error("Сохранённые данные не совпали с предпросмотром. Проверь выписку повторно.");
  }
}

/** New originals are always added from the selected month's broker statements panel. */
export function MyBrokerImportPanel() {
  return (
    <section aria-label="Импорт выписки">
      <h3>Брокерские выписки</h3>
      <p>Загрузи XML-выписку в финансовом месяце, к которому она относится.</p>
      <Link to="/v2/close?panel=brokers">Загрузить в месяце…</Link>
    </section>
  );
}
