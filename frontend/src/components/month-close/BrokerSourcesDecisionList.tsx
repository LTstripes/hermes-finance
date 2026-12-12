import type { BrokerSource, BrokerSourceOperation } from "../../api/brokerSources";
import { formatDate } from "../../lib/format";
import { moneyText } from "../../ui-v2/valueFormat";
import { Button } from "../ui";
import { BrokerSourcesInstrumentLink } from "./BrokerSourcesInstrumentLink";
import styles from "./SourceIntakeUpload.module.css";

export type BrokerSourcesDecisionRow = {
  key: string;
  source: BrokerSource;
  operation: BrokerSourceOperation;
  accountName: string;
  actionLabel: string;
  hasOriginal: boolean;
};

export function BrokerSourcesDecisionList({
  rows,
  monthId,
  monthStatus,
  blocked,
  reviewDisabled,
  acceptingOperation,
  decliningOperation,
  onAccept,
  onAcceptFunding,
  onManualReview,
  onDecline,
  onLinkInstrument,
}: {
  rows: BrokerSourcesDecisionRow[];
  monthId: number;
  monthStatus: "draft" | "closed";
  blocked: boolean;
  reviewDisabled: boolean;
  acceptingOperation: string | null;
  decliningOperation: string | null;
  onAccept: (source: BrokerSource, operation: BrokerSourceOperation) => void;
  onAcceptFunding: (source: BrokerSource, operation: BrokerSourceOperation) => void;
  onManualReview: (source: BrokerSource) => void;
  onDecline: (source: BrokerSource, operation: BrokerSourceOperation) => void;
  onLinkInstrument: (
    source: BrokerSource,
    operation: BrokerSourceOperation,
    instrumentId: number,
  ) => void;
}) {
  if (!rows.length) return null;
  return (
    <section aria-label="Требуется решение">
      <h4>Требуется решение</h4>
      <ul className={styles.decisionList}>
        {rows.map(({ key, source, operation, accountName, actionLabel, hasOriginal }) => (
          <li key={key}>
            <div>
              <strong>{operation.description || "Денежная операция"}</strong>
              <span> · {accountName}</span>
              {operation.date && <span> · {formatDate(operation.date)}</span>}
              <span>
                {" "}
                ·{" "}
                {operation.signed_amount === null
                  ? "сумма не определена"
                  : moneyText({
                      amount: operation.signed_amount,
                      currency: operation.currency ?? "валюта неизвестна",
                    })}
              </span>
            </div>
            {operation.narrative && (
              <p className={styles.narrative}>Из выписки: {operation.narrative}</p>
            )}
            <p>{operation.reason}</p>
            <div className={styles.decisionActions}>
              {operation.action === "accept" ? (
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  disabled={blocked || acceptingOperation !== null || monthStatus !== "draft"}
                  onClick={() => onAccept(source, operation)}
                >
                  {acceptingOperation === key ? "Записываем…" : "Записать из выписки"}
                </Button>
              ) : operation.action === "instrument" && operation.security_reg_number ? (
                <BrokerSourcesInstrumentLink
                  monthId={monthId}
                  operation={operation}
                  busy={blocked || acceptingOperation !== null || monthStatus !== "draft"}
                  hasOriginal={hasOriginal}
                  onLink={(instrumentId) => onLinkInstrument(source, operation, instrumentId)}
                />
              ) : operation.action === "review" &&
                operation.classification === "external_deposit" ? (
                <>
                  <Button
                    type="button"
                    variant="primary"
                    size="sm"
                    disabled={blocked || monthStatus !== "draft"}
                    onClick={() => onAcceptFunding(source, operation)}
                  >
                    {acceptingOperation === key ? "Записываем…" : "Записать как внешнее пополнение"}
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={blocked || reviewDisabled}
                    onClick={() => onManualReview(source)}
                  >
                    Разобрать вручную
                  </Button>
                </>
              ) : (
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  disabled={blocked || reviewDisabled}
                  onClick={() => onAccept(source, operation)}
                >
                  {actionLabel}
                </Button>
              )}
              <Button
                type="button"
                variant="secondary"
                size="sm"
                disabled={
                  blocked ||
                  acceptingOperation !== null ||
                  decliningOperation !== null ||
                  monthStatus !== "draft"
                }
                onClick={() => onDecline(source, operation)}
              >
                Не принимать
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
