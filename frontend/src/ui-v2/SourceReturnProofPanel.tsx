import { Link } from "react-router";
import type { SourceReturnProof } from "../api/sourceReturns";
import { formatDateTime } from "../lib/format";
import { reasonCopy } from "../lib/reasonCopy";
import { UiV2Loading, UiV2Notice } from "./UiV2StateBlocks";

type Props = {
  account: string;
  expected: { intake_id: number; manifest_digest: string }[];
  proof?: SourceReturnProof | null;
  loading: boolean;
  unavailable?: boolean;
  refresh: () => Promise<unknown>;
};

export function SourceReturnProofPanel({
  account,
  expected,
  proof,
  loading,
  unavailable = false,
  refresh,
}: Props) {
  return (
    <section aria-label="Подтверждение источников доходности">
      <h2>Подтверждение источников доходности</h2>
      <p>Счёт источника: {account}</p>
      {loading ? (
        <UiV2Loading label="Проверяем сохранённые источники…" />
      ) : unavailable ? (
        <UiV2Notice
          headingLevel={3}
          retry={() => void refresh()}
          title="Не удалось прочитать источники"
        >
          Сохранённое подтверждение временно недоступно.
        </UiV2Notice>
      ) : proof?.status === "current" ? (
        <p role="status">
          Источник подтверждён: №{proof.proof_id} · версия {proof.version} ·{" "}
          {formatDateTime(proof.confirmed_at)}. Расчёт использует сохранённое подтверждение.
        </p>
      ) : proof?.status === "compatibility_unchecked" ? (
        <p role="status">
          Подтверждение сохранено, его совместимость с обновлением ещё не проверена. Повторно
          выбирать выписки не требуется.
        </p>
      ) : proof?.status === "stale" ? (
        <>
          <p role="status">
            Подтверждение устарело. Расчёт не использует его, пока выписки не будут проверены в
            месяце.
          </p>
          {!!proof.reason_codes.length ? (
            <ul>
              {proof.reason_codes.map((code) => (
                <li key={code}>{reasonCopy(code).message}</li>
              ))}
            </ul>
          ) : null}
        </>
      ) : (
        <p role="status">Для этого счёта пока нет сохранённого подтверждения источников.</p>
      )}
      <p>Сохранённые выписки для счёта: {expected.length}.</p>
      <Link to="/v2/close?panel=brokers">Загрузить в месяце…</Link>
      <p>
        Здесь можно просмотреть сохранённое подтверждение. Новые выписки добавляются в разделе
        «Закрытие месяца → Брокерские выписки».
      </p>
    </section>
  );
}
