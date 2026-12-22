"""Reduce an already validated read snapshot. No alternate financial calculations."""

# Include the current snapshot and the coverage behind the numbers. Never project
# the full dated security catalogue, the trade ledger or private notes.
OVERVIEW_SECTIONS = (
    "current_capital",
    "historical_dynamics",
    "current_portfolio",
    "allocation_and_concentration",
    "passive_income",
    "goals",
    "debts_and_real_estate",
    "data_quality",
    "monthly_capital_bridge",
    "capital_flow_twrr",
    "returns_summary",
    "clean_returns",
)
OVERVIEW_RETURNS = (
    "currency",
    "units",
    "basis",
    "authority",
    "annual_return",
    "payout_reconciliation",
    "gold",
    "gold_snapshots",
)


def reduce_pair(finance, spending):
    # The scope and IDs were constructed from the exact same full pair.
    for month in spending["months"]:
        month["ledger"] = None
        month["analysis"]["life"]["detail"] = "threshold"
    spending["notes"].insert(
        0,
        "Краткая пара. В ней ledger пропущен по выбору пользователя. Список крупных "
        "расходов и разбивки относятся к уже учтённым операциям. Ссылки на строки "
        "доступны в полной паре. Не переносите номера строк из другого архива.",
    )
    sections = finance["sections"]
    finance["sections"] = {k: sections[k] for k in OVERVIEW_SECTIONS}
    # These notes are free-form owner text. They belong to the detailed
    # report only. Retain the fields for the nullable snapshot contract.
    for section, sources in (
        ("current_portfolio", ("positions", "deposits", "cash_balances")),
        ("debts_and_real_estate", ("debts", "real_estate")),
    ):
        data = sections[section]["data"] or {}
        for source in sources:
            for entry in data.get(source, []):
                entry["notes"] = None
    clean = sections["clean_returns"]
    if clean["data"] is not None:
        clean["data"] = {k: clean["data"][k] for k in OVERVIEW_RETURNS if k in clean["data"]}
    flow = finance["flow_review"]
    del flow["months"]
    del flow["income_routes"]["payments"]
    finance["reading_notes"] = {
        "detail": "overview",
        "guide": (
            "В обзоре сохранены снимок, помесячные итоги, качество данных и сверки. "
            "Сравнивайте месяцы с одинаковым охватом. Сверяйте выплаты по payout_reconciliation. "
            "Реинвестирование по правилу не доказывает покупку. Не складывайте XIRR и TWRR. "
            "Для TWRR нужны границы потоков и состав портфеля. "
            "Различайте дату оценки золота и конец истории доходности, рейтинг выпуска и эмитента. "
            "Для полной сверки операций, бумаг и выплат используйте детальную пару."
        ),
    }
