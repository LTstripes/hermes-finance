import type { CapitalCoverage, InvestmentWindow } from "../../api/investmentResults";
import { formatQuantity } from "../../lib/format";
import { dateLabel } from "../returns/model";
import { kopecks } from "./investmentPresentation";
import styles from "./Portfolio.module.css";

const reasons = {
  no_positions: "На эту дату нет позиций",
  zero_base: "Стоимость вложений равна нулю",
  incomplete_scope: "Не подтверждён состав вложений",
  missing_value: "Не хватает стоимости на эту дату",
  conflict: "Нужно сверить состав и оценки позиций",
  valuation_mismatch: "Оценки в отчёте и выписке различаются",
  date_mismatch: "Даты оценок не совпадают",
  bond_basis: "Не подтверждена стоимость облигаций с НКД",
};

const statuses = {
  ...reasons,
  closed: "Закрыта к концу периода",
  included: "Полный результат",
  partial: "Известна часть результата",
  estimate: "Результат с допущениями",
  missing_result: "Нет результата за период",
};

function share(coverage: CapitalCoverage) {
  if (coverage.reason) return reasons[coverage.reason];
  if (coverage.share_percent === null) return "Нет данных";
  const bound = coverage.bound === "gt" ? "> " : coverage.bound === "lt" ? "< " : "";
  return `${bound}${formatQuantity(coverage.share_percent)} %`;
}

export function CoverageLabel({ coverage }: { coverage: CapitalCoverage }) {
  return (
    <>
      Доля вложений с полным результатом на {dateLabel(coverage.valuation_date)} ·{" "}
      <strong>{share(coverage)}</strong> ›
    </>
  );
}

export function CoverageDetails({
  coverage,
  window,
}: {
  coverage: CapitalCoverage;
  window: InvestmentWindow;
}) {
  const positions = new Map(window.positions?.map((p) => [p.id, p]));
  const accounts = new Map(window.accounts?.map((a) => [a.id, a.label]));
  return (
    <>
      <strong>
        На {dateLabel(coverage.valuation_date)} · {share(coverage)}
      </strong>
      {!!coverage.missing_accounts?.length && (
        <p>Без подтверждённой стоимости на эту дату — {coverage.missing_accounts.join(", ")}.</p>
      )}
      {coverage.total_kopecks !== null && (
        <dl className={styles.facts}>
          <div>
            <dt>С полным результатом</dt>
            <dd>{kopecks(coverage.covered_kopecks, false, true)}</dd>
          </div>
          <div>
            <dt>Все выбранные вложения</dt>
            <dd>{kopecks(coverage.total_kopecks, false, true)}</dd>
          </div>
        </dl>
      )}
      <p>
        Доля по стоимости бумаг, вкладов и золота на конец периода. Свободные деньги и долги
        исключены. Для одной бумаги на разных счетах учитывается стоимость каждой позиции.
      </p>
      <p>
        Полный результат может быть нулевым. Вложения с частичным, оценочным или неизвестным
        результатом входят только в общую стоимость. Закрытые позиции сохраняют денежный результат и
        не добавляют стоимости.
      </p>
      {window.positions?.some((p) => p.asset_class === "deposit") && (
        <p>
          По вкладам берём только конечные остатки. Проверяем проценты по счёту за каждый месяц.
          Если счёт появился со второго месяца или позже, история неполная. Несколько вкладов за
          один месяц не заполняют пропуск.
        </p>
      )}
      {coverage.parts.length > 0 && (
        <dl className={styles.facts}>
          {coverage.parts.map((part) => {
            const row = positions.get(part.position_id);
            if (!row) return null;
            return (
              <div key={row.id}>
                <dt>
                  {row.label} · {accounts.get(row.account)}
                  {(coverage.parts.length > 1 || part.status !== coverage.reason) && (
                    <small>{statuses[part.status]}</small>
                  )}
                </dt>
                <dd>
                  {part.basis && (
                    <small>
                      {part.basis === "statement"
                        ? "По выписке"
                        : row.asset_class === "bond"
                          ? "В отчёте с НКД"
                          : "В закрытом отчёте"}
                    </small>
                  )}
                  {kopecks(part.value_kopecks, false, true)}
                  {part.return_value_kopecks != null && (
                    <>
                      <small>В выписке для результата</small>
                      {kopecks(part.return_value_kopecks, false, true)}
                    </>
                  )}
                </dd>
              </div>
            );
          })}
        </dl>
      )}
    </>
  );
}
