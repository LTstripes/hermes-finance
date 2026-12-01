import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  refreshInstrumentReferenceBatch,
  type InstrumentReferenceBatchResult,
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
  const [results, setResults] = useState<InstrumentReferenceBatchResult[] | null>(null);
  const uniqueIsins = [...new Set(isins)].filter(Boolean);
  const refresh = useMutation({
    mutationFn: refreshChunks,
    onSuccess: async (nextResults) => {
      setResults(nextResults);
      await queryClient.invalidateQueries({ queryKey: ["instrument-reference"] });
    },
  });
  const failed =
    results?.filter((item) => item.status === "failed" || item.status === "partial") ?? [];
  const completed = results?.filter((item) => item.status !== "failed").length ?? 0;

  return (
    <div className={styles.batch}>
      <button
        type="button"
        onClick={() => {
          setResults(null);
          refresh.mutate(uniqueIsins);
        }}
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
          Обработано {completed} из {results.length}; ошибок: {failed.length}.
          {failed.length > 0 && (
            <>
              {" "}
              <button
                type="button"
                onClick={() => refresh.mutate(failed.map((item) => item.isin))}
                disabled={refresh.isPending}
              >
                Повторить только ошибки
              </button>
            </>
          )}
        </p>
      )}
    </div>
  );
}
