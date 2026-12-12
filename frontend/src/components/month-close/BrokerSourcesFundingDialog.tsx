import { ConfirmDialog } from "../ui";
import styles from "./SourceIntakeUpload.module.css";

export type BrokerSourcesFundingFacts = {
  date: string;
  account: string;
  amount: string;
  narrative: string;
};

export function BrokerSourcesFundingDialog({
  open,
  busy,
  confirmDisabled,
  attested,
  facts,
  messages,
  onAttestedChange,
  onCancel,
  onConfirm,
}: {
  open: boolean;
  busy: boolean;
  confirmDisabled: boolean;
  attested: boolean;
  facts: BrokerSourcesFundingFacts | null;
  messages: string[];
  onAttestedChange: (checked: boolean) => void;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  return (
    <ConfirmDialog
      open={open}
      title="Подтвердить внешнее пополнение?"
      description="Подтверди, что перевод пришёл с твоего собственного внешнего счёта за пределами Hermes. Это не должен быть перевод между твоими счетами в Hermes, выплата или возврат."
      confirmLabel="Подтвердить и записать"
      busy={busy}
      onCancel={onCancel}
      confirmDisabled={confirmDisabled}
      onConfirm={onConfirm}
    >
      {facts && (
        <dl className={styles.fundingFacts}>
          <div>
            <dt>Дата зачисления по выписке</dt>
            <dd>{facts.date}</dd>
          </div>
          <div>
            <dt>Счёт</dt>
            <dd>{facts.account}</dd>
          </div>
          <div>
            <dt>Сумма</dt>
            <dd>{facts.amount}</dd>
          </div>
          <div>
            <dt>Из выписки</dt>
            <dd>{facts.narrative}</dd>
          </div>
        </dl>
      )}
      <div className={styles.fundingAttestations}>
        <label>
          <input
            type="checkbox"
            checked={attested}
            onChange={(event) => onAttestedChange(event.target.checked)}
          />
          Я сверил(а) банковскую выписку: счёт списания — мой внешний счёт вне Hermes; фактическую
          дату зачисления, сумму и направление подтверждаю по выписке.
        </label>
      </div>
      {messages.length > 0 && <p role="alert">{messages.join(" ")}</p>}
    </ConfirmDialog>
  );
}
