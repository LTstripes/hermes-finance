import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  type InstrumentReferenceBatchResult,
  refreshInstrumentReferenceBatch,
} from "../../api/instrumentReference";
import styles from "./InstrumentReferencePanel.module.css";

async function refreshChunks(isins: string[]): Promise<InstrumentReferenceBatchResult[]> {
  const results: InstrumentReferenceBatchResult[] = [];
  for (let index = 0; index < isins.length; index += 100) {
    const response = await refreshInstrumentReferenceBatch(isins.slice(index, index + 100));
    results.push(...response.results);
  }
  return results;
}

export function InstrumentReferenceBatchAction({ isins }: { isins: string[] }) {
  const queryClient = useQueryClient();
  const uniqueIsins = [...new Set(isins)].filter(Boolean);
  const refresh = useMutation({
    mutationFn: refreshChunks,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["instrument-reference"] }),
  });
  const results = refresh.data;
  const skipped = results?.filter((item) => item.reason_code === "mapping_required") ?? [];
  const failed =
    results?.filter(
      (item) =>
        item.reason_code !== "mapping_required" &&
        (item.status === "failed" || item.status === "partial"),
    ) ?? [];
  const failedIsins = new Set(failed.map((item) => item.isin));
  const retryIsins = uniqueIsins.filter((isin) => failedIsins.has(isin));
  const completed = results?.filter((item) => item.status === "current").length ?? 0;

  return (
    <div className={styles.batch}>
      <button
        type="button"
        onClick={() => refresh.mutate(uniqueIsins)}
        disabled={uniqueIsins.length === 0 || refresh.isPending}
      >
        {refresh.isPending ? "Обновляем сведения…" : "Обновить сведения по видимым бумагам"}
      </button>
      {refresh.isError && (
        <p role="alert" className={styles.error}>
          Пакет не завершён. Повторный запуск обновит весь видимый список.
        </p>
      )}
      {results && (
        <p role="status" className={styles.note}>
          Успешно обработано {completed} из {results.length}; пропущено без привязки:{" "}
          {skipped.length}; ошибок: {failed.length}.
          {retryIsins.length > 0 && (
            <>
              {" "}
              <button type="button" onClick={() => refresh.mutate(retryIsins)}>
                Повторить только ошибки
              </button>
            </>
          )}
        </p>
      )}
    </div>
  );
}
