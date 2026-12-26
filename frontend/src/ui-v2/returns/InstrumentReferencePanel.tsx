import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiClientError } from "../../api/client";
import {
  confirmInstrumentReferenceMapping,
  discoverInstrumentReference,
  getInstrumentReference,
  type InstrumentReferenceCard,
  type InstrumentReferenceEvent,
  refreshInstrumentReference,
} from "../../api/instrumentReference";
import styles from "./InstrumentReferencePanel.module.css";

const labels: Record<string, string> = {
  ticker: "Тикер",
  provider_name: "Название у источника",
  provider_instrument_type: "Тип бумаги у источника",
  class_code: "Класс бумаги",
  exchange: "Площадка",
  currency: "Валюта торгов",
  lot: "Лот",
  issue_date: "Начало выпуска",
  registration_date: "Регистрация",
  registration_number: "Регистрационный номер",
  registration_link: "Ссылка на регистрацию",
  placement_date: "Размещение",
  placement_price: "Цена размещения",
  maturity_date: "Погашение",
  issue_form: "Форма выпуска",
  perpetual: "Бессрочный выпуск",
  nominal_current: "Текущий номинал",
  nominal_current_currency: "Валюта текущего номинала",
  nominal_initial: "Первоначальный номинал",
  nominal_initial_currency: "Валюта первоначального номинала",
  coupon_type: "Тип купона",
  coupon_quantity_per_year: "Купонов в год",
  coupon_period_days: "Период купона, дней",
  floating_coupon: "Плавающий купон",
  floating_coupon_formula: "Формула плавающего купона",
  floating_coupon_index: "Индекс купона",
  floating_coupon_spread: "Надбавка к индексу",
  amortization: "Амортизация",
  subordinated: "Субординированная",
  indexed_nominal: "Индексируемый номинал",
  secured: "Обеспечение",
  additional_income: "Дополнительный доход",
  issuer_name: "Эмитент",
  borrower_name: "Заёмщик",
  sector: "Сектор",
  country_of_risk: "Страна риска",
  risk_level: "Уровень риска брокера",
  liquidity_level: "Ликвидность по оценке брокера",
  api_trade_available: "Торговля через API",
  buy_available: "Покупка доступна",
  sell_available: "Продажа доступна",
  for_iis: "Доступна для ИИС",
  for_qual_investor: "Только квалифицированным",
  state: "Статус инструмента",
  aci: "НКД на дату источника",
  issue_size_units: "Количество бумаг в выпуске",
  issue_size_plan_units: "Плановый объём выпуска, бумаг",
  issue_size_value: "Объём выпуска",
  description: "Описание",
  observed_at: "Наблюдение источника",
};

const eventLabels: Record<InstrumentReferenceEvent["kind"], string> = {
  CPN: "Купон",
  CALL: "Оферта / досрочный выкуп",
  MTY: "Погашение",
  CONV: "Конвертация",
};
const groupLabels: Record<string, string> = {
  identity: "идентификация",
  bond_terms: "условия выпуска",
  asset_details: "эмитент и описание",
  events: "события",
};
const groupStatus: Record<string, string> = {
  current: "обновлено",
  partial: "частично",
  failed: "ошибка, сохранены прежние данные",
  coverage_unverified: "получено, полнота не подтверждена",
  not_applicable: "не применяется",
};
const cardStatus: Record<string, string> = {
  current: "актуально",
  partial: "обновлено частично",
  failed: "ошибка, прежние сведения сохранены",
  refreshing: "обновляется",
  unavailable: "сведения ещё не получены",
};
const reasonLabels: Record<string, string> = {
  ambiguous_event_identity: "неоднозначные события сохранены без автоматического объединения",
  asset_details_unavailable: "дополнительные сведения актива недоступны",
  asset_uid_unavailable: "источник не передал идентификатор актива",
  bond_terms_unavailable: "условия выпуска временно недоступны",
  coverage_unverified: "полнота истории событий источником не подтверждена",
  cpn_event_unmatched_or_ambiguous: "часть событий CPN нельзя однозначно связать с купонами",
  event_range_partial: "часть интервалов событий не проверена; сохранены прежние данные",
  future_range_bounded: "для выпуска без даты погашения использован конечный диапазон",
  history_range_truncated: "начало истории ограничено максимальным диапазоном запроса",
  issue_date_unknown_range_bounded: "дата выпуска неизвестна; использован конечный диапазон",
  provider_identity_mismatch: "ответ справочного метода не совпал с подтверждённой бумагой",
  saved_reference_identity_mismatch:
    "сохранённые сведения относятся к другой привязке или идентичности бумаги; они скрыты до успешного обновления",
};
const eventFields: Record<string, string> = {
  event_date: "Дата события",
  payment_date: "Дата выплаты по графику",
  real_pay_date: "Фактическая дата исполнения по источнику",
  coupon_start_date: "Начало купонного периода",
  coupon_end_date: "Конец купонного периода",
  fix_date: "Дата фиксации",
  rate_date: "Дата ставки",
  default_date: "Дата дефолта по источнику",
  event_number: "Номер события",
  coupon_type: "Вид купона",
  coupon_interest_rate: "Ставка купона из источника",
  rate: "Ставка из источника",
  coupon_period_days: "Период купона, дней",
  amount: "Сумма на одну бумагу",
  nominal: "Номинал по событию",
  money_flow_total: "Денежный поток по событию источника",
  event_total_volume: "Объём события в бумагах",
  operation_value: "Значение операции (смысл задаёт её тип)",
  operation_type_code: "Код операции источника",
  execution_code: "Код исполнения источника",
  provider_event_type: "Код типа события источника",
  status: "Статус по источнику",
  source_status: "Исходный статус источника",
  executed: "Исполнено по источнику",
  delayed: "Задержано по источнику",
  defaulted: "Дефолт по источнику",
  event_note: "Пояснение источника",
  event_note_truncated: "Пояснение сокращено до безопасного размера",
};
const statusLabels: Record<string, string> = {
  ANNOUNCED: "объявлено",
  EXECUTED: "исполнено по источнику",
  CANCELLED: "отменено по источнику",
  DELAYED: "задержано по источнику",
  DEFAULTED: "дефолт по источнику",
};

function pretty(value: unknown): string {
  if (typeof value === "boolean") return value ? "Да" : "Нет";
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    if ("amount" in record && "currency" in record)
      return String(record.amount) + " " + String(record.currency);
    return Object.values(record).map(pretty).filter(Boolean).join(" · ");
  }
  return "";
}

function ratingKey(value: unknown): string {
  return JSON.stringify(value) ?? String(value);
}

function dateText(value: unknown): string {
  return typeof value === "string" ? value.slice(0, 10) : "не указана";
}

function valueText(key: string, value: unknown): string {
  if (key === "event_note_truncated") return value === true ? "Да" : "Нет";
  if ((key === "status" || key === "source_status") && typeof value === "string")
    return statusLabels[value] ?? value;
  return pretty(value);
}

function ratingText(value: unknown): string {
  if (!value || typeof value !== "object") return pretty(value);
  const rating = value as Record<string, unknown>;
  if (!rating.rating)
    return "Нет значения рейтинга" + (rating.date ? " · " + dateText(rating.date) : "");
  const parts = [rating.agency, rating.rating, rating.date, rating.outlook, rating.outlook_date]
    .filter((item) => item !== undefined && item !== null && item !== "")
    .map(String);
  if (rating.observed_at) parts.push("наблюдение " + dateText(rating.observed_at));
  return parts.join(" · ");
}

function sortedEvents(events?: InstrumentReferenceEvent[] | null) {
  return [...(Array.isArray(events) ? events : [])].sort((left, right) => {
    const leftDate = String(left.data.event_date ?? left.data.payment_date ?? "9999-12-31");
    const rightDate = String(right.data.event_date ?? right.data.payment_date ?? "9999-12-31");
    return leftDate.localeCompare(rightDate) || left.kind.localeCompare(right.kind);
  });
}

function eventAmount(event: InstrumentReferenceEvent): string {
  if (event.data.amount !== undefined) return pretty(event.data.amount);
  if (event.data.rate !== undefined) return "Ставка " + pretty(event.data.rate);
  return "Сумма источником не указана";
}

function eventValueFreshnessNote(event: InstrumentReferenceEvent): string | null {
  const field =
    event.data.amount !== undefined ? "amount" : event.data.rate !== undefined ? "rate" : null;
  if (!field || !event.preserved_omitted_fields.includes(field)) return null;
  return (
    "Сохранено раньше, в последнем ответе не подтверждено · " +
    dateText(event.field_freshness[field])
  );
}

function eventObservationNote(event: InstrumentReferenceEvent): string | null {
  return event.observed_in_latest_attempt
    ? null
    : "Событие не получено в последней попытке обновления; сохранённая запись не подтверждена";
}

function facts(card: InstrumentReferenceCard) {
  return Object.entries(labels)
    .filter(([key]) => key in card.data && card.data[key] !== null && card.data[key] !== "")
    .map(([key, label]) => [label, pretty(card.data[key])] as const);
}

function eventDate(event: InstrumentReferenceEvent) {
  return dateText(event.data.payment_date ?? event.data.event_date);
}

export function InstrumentReferencePanel({ isin }: { isin: string }) {
  const queryClient = useQueryClient();
  const [candidates, setCandidates] = useState<
    { provider_instrument_id: string; name?: string | null; ticker?: string | null }[]
  >([]);
  const cardQuery = useQuery({
    queryKey: ["instrument-reference", isin],
    queryFn: ({ signal }) => getInstrumentReference(isin, signal),
  });
  const readBack = () =>
    queryClient.invalidateQueries({ queryKey: ["instrument-reference", isin], exact: true });
  const refresh = useMutation({
    mutationFn: () => refreshInstrumentReference(isin),
    onSettled: readBack,
  });
  const discover = useMutation({
    mutationFn: () => discoverInstrumentReference(isin),
    onSuccess: (result) => setCandidates(result.candidates),
  });
  const confirm = useMutation({
    mutationFn: (uid: string) => confirmInstrumentReferenceMapping(isin, uid),
    onSuccess: () => setCandidates([]),
    onSettled: readBack,
  });
  const reading = cardQuery.isFetching || refresh.isPending || confirm.isPending;
  const card = cardQuery.isError ? undefined : cardQuery.data;
  const missing =
    cardQuery.error instanceof ApiClientError &&
    cardQuery.error.status === 404 &&
    cardQuery.error.code === "instrument_not_found";
  const orderedEvents = card ? sortedEvents(card.events) : [];
  const today = new Date().toISOString().slice(0, 10);
  const upcomingEvent = orderedEvents.find((event) => {
    const date = event.data.event_date ?? event.data.payment_date;
    return typeof date === "string" && date.slice(0, 10) >= today;
  });
  const sourceConflicts = Array.isArray(card?.data.source_conflicts)
    ? card.data.source_conflicts.filter((item): item is Record<string, unknown> =>
        Boolean(item && typeof item === "object"),
      )
    : [];

  return (
    <section className={styles.panel} aria-labelledby="instrument-reference-title">
      <div className={styles.heading}>
        <div>
          <h2 id="instrument-reference-title">Сведения об инструменте</h2>
          <p className={styles.note}>
            {missing
              ? "В справочнике нет этой бумаги. История по выпискам остаётся доступной."
              : "Сохранённые данные Т‑Инвест. Справочные события сами по себе не подтверждают выплату или изменение финансовых расчётов."}
          </p>
        </div>
        <div className={styles.actions}>
          {card &&
            (card.mapping.state === "mapped" ? (
              <button type="button" onClick={() => refresh.mutate()} disabled={reading}>
                {refresh.isPending ? "Обновляем…" : "Обновить сведения"}
              </button>
            ) : (
              <button
                type="button"
                onClick={() => discover.mutate()}
                disabled={reading || discover.isPending}
              >
                {discover.isPending ? "Ищем…" : "Найти точную привязку"}
              </button>
            ))}
        </div>
      </div>
      {cardQuery.isPending || reading ? (
        <p className={styles.note}>Загружаем сохранённую карточку…</p>
      ) : cardQuery.isError && !missing ? (
        <p role="alert" className={styles.error}>
          Не удалось прочитать сохранённые сведения.{" "}
          <button type="button" onClick={() => void cardQuery.refetch()}>
            Повторить
          </button>
        </p>
      ) : card ? (
        <>
          <p className={styles.meta}>
            Привязка:{" "}
            {card.mapping.state === "mapped"
              ? "подтверждена"
              : card.mapping.state === "excluded"
                ? "исключена"
                : "не подтверждена"}
            {card.last_success_at && " · последнее обновление " + dateText(card.last_success_at)}
            {card.source_as_of && " · данные источника на " + card.source_as_of}
            {" · состояние: " + (cardStatus[card.status] ?? card.status)}
          </p>
          {Object.keys(card.groups).length > 0 && (
            <p className={styles.meta}>
              Группы:{" "}
              {Object.entries(card.groups)
                .map(
                  ([key, value]) =>
                    (groupLabels[key] ?? key) +
                    " — " +
                    (groupStatus[String(value.status)] ?? String(value.status)),
                )
                .join(" · ")}
            </p>
          )}
          {card.mapping.state === "unmapped" && (
            <p className={styles.note}>
              Выбери бумагу только при точном совпадении ISIN и типа. Рыночная котировка для
              привязки не требуется.
            </p>
          )}
          {discover.isError && (
            <p role="alert" className={styles.error}>
              Поиск привязки не выполнен.
            </p>
          )}
          {card.mapping.state !== "mapped" && discover.data?.candidates.length === 0 && (
            <p className={styles.note}>Точная бумага с таким ISIN и типом не найдена.</p>
          )}
          {card.mapping.state !== "mapped" && candidates.length > 0 && (
            <ul className={styles.candidates} aria-label="Кандидаты точной привязки">
              {candidates.map((candidate) => (
                <li key={candidate.provider_instrument_id}>
                  <span>{candidate.name ?? candidate.ticker ?? isin}</span>
                  <button
                    type="button"
                    onClick={() => confirm.mutate(candidate.provider_instrument_id)}
                    disabled={confirm.isPending}
                  >
                    Подтвердить
                  </button>
                </li>
              ))}
            </ul>
          )}
          {(refresh.isError || confirm.isError) && (
            <p role="alert" className={styles.error}>
              Не удалось подтвердить обновление. Показаны сохранённые сведения.
            </p>
          )}
          {Object.keys(card.data).length > 0 && (
            <dl className={styles.facts}>
              {facts(card).map(([label, value]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>{value}</dd>
                </div>
              ))}
              {Array.isArray(card.data.ratings) &&
                card.data.ratings.length > 0 &&
                card.data.ratings.map((rating) => (
                  <div key={ratingKey(rating)}>
                    <dt>Рейтинг</dt>
                    <dd>{ratingText(rating)}</dd>
                  </div>
                ))}
            </dl>
          )}
          {sourceConflicts.length > 0 && (
            <details className={styles.previous}>
              <summary>Расхождения сведений у источников · {sourceConflicts.length}</summary>
              <ul>
                {sourceConflicts.map((conflict) => (
                  <li key={String(conflict.field)}>
                    <strong>{labels[String(conflict.field)] ?? String(conflict.field)}</strong>
                    {": выбрано " + String(conflict.chosen_source ?? "неизвестно")}
                    {Array.isArray(conflict.candidates) &&
                      conflict.candidates.map((candidate) => {
                        const fact = candidate as Record<string, unknown>;
                        return (
                          <div key={`${String(fact.source)}:${JSON.stringify(fact.value)}`}>
                            {String(fact.source)}: {pretty(fact.value)}
                          </div>
                        );
                      })}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {card.reason_codes.length > 0 && (
            <ul className={styles.reasons} aria-label="Ограничения справочных сведений">
              {card.reason_codes.map((reason) => (
                <li key={reason}>{reasonLabels[reason] ?? reason}</li>
              ))}
            </ul>
          )}
          {upcomingEvent && (
            <p className={styles.upcoming}>
              Ближайшее опубликованное событие: {eventLabels[upcomingEvent.kind]} ·{" "}
              {dateText(upcomingEvent.data.payment_date ?? upcomingEvent.data.event_date)} ·{" "}
              {eventAmount(upcomingEvent)}.
              {eventValueFreshnessNote(upcomingEvent) && (
                <small>{eventValueFreshnessNote(upcomingEvent)}.</small>
              )}{" "}
              {eventObservationNote(upcomingEvent) && (
                <small>{eventObservationNote(upcomingEvent)}.</small>
              )}{" "}
              Это сведения источника, а не подтверждение личного зачисления.
            </p>
          )}
          {orderedEvents.length > 0 && (
            <div className={styles.events}>
              <details>
                <summary>Полный график событий выпуска · {orderedEvents.length}</summary>
                <ul>
                  {orderedEvents.map((event) => (
                    <li key={event.kind + "/" + event.key}>
                      <strong>{eventLabels[event.kind]}</strong>
                      <span>{eventDate(event)}</span>
                      <span>{eventAmount(event)}</span>
                      <small>
                        {event.data.status
                          ? valueText("status", event.data.status)
                          : "Статус источником не указан"}
                        {typeof event.data.executed === "boolean"
                          ? event.data.executed
                            ? " · исполнено по источнику"
                            : " · не исполнено по источнику"
                          : ""}
                        {event.data.delayed === true ? " · задержано по источнику" : ""}
                        {event.data.defaulted === true ? " · дефолт по источнику" : ""}
                        {event.last_seen_at && " · замечено " + dateText(event.last_seen_at)}
                        {event.last_confirmed_at &&
                          " · подтверждено источником " + dateText(event.last_confirmed_at)}
                        {eventObservationNote(event) && " · " + eventObservationNote(event)}
                      </small>
                      <dl>
                        {Object.entries(eventFields)
                          .filter(([key]) => key in event.data && event.data[key] !== null)
                          .map(([key, label]) => (
                            <div key={key}>
                              <dt>{label}</dt>
                              <dd>
                                {valueText(key, event.data[key])}
                                {event.preserved_omitted_fields.includes(key) && (
                                  <small className={styles.note}>
                                    Сохранено раньше, в последнем ответе не подтверждено ·{" "}
                                    {dateText(event.field_freshness[key])}
                                  </small>
                                )}
                              </dd>
                            </div>
                          ))}
                      </dl>
                      {Object.keys(event.previous_changed_content).length > 0 && (
                        <details className={styles.previous}>
                          <summary>Изменившиеся значения с прошлого обновления</summary>
                          <pre>{JSON.stringify(event.previous_changed_content, null, 2)}</pre>
                        </details>
                      )}
                    </li>
                  ))}
                </ul>
              </details>
              <p className={styles.note}>
                Отсутствие события не означает отмену, исполнение или отсутствие будущих событий.
              </p>
            </div>
          )}
          {Object.keys(card.previous_changed_content).length > 0 && (
            <details className={styles.previous}>
              <summary>Предыдущие значения изменённых сведений</summary>
              <pre>{JSON.stringify(card.previous_changed_content, null, 2)}</pre>
            </details>
          )}
          {Object.keys(card.field_freshness).length > 0 && (
            <details className={styles.previous}>
              <summary>Даты обновления отдельных полей</summary>
              <ul>
                {Object.entries(card.field_freshness).map(([key, value]) => (
                  <li key={key}>
                    {labels[key] ?? key}: {dateText(value)}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {card.data.field_sources && typeof card.data.field_sources === "object" && (
            <details className={styles.previous}>
              <summary>Источник каждого поля</summary>
              <ul>
                {Object.entries(card.data.field_sources as Record<string, unknown>).map(
                  ([key, source]) => (
                    <li key={key}>
                      {labels[key] ?? key}: {pretty(source)}
                    </li>
                  ),
                )}
              </ul>
            </details>
          )}
        </>
      ) : null}
    </section>
  );
}
