from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from hermes_finance.database import create_database
from hermes_finance.domain import GoalType, RubleAmount
from hermes_finance.domain.goal_achievement import (
    GOAL_ACHIEVEMENT_METHOD_VERSION,
    calculate_goal_achievement_forecast,
)
from hermes_finance.domain.goal_plan import calculate_goal_plan, contribution_date
from hermes_finance.persistence import Base
from hermes_finance.services.cash import create_cash_balance
from hermes_finance.services.goal_achievement import build_goal_achievement_summary
from hermes_finance.services.goals import create_goal
from hermes_finance.services.reporting_months import create_reporting_month

REPORTING_DATE = date(2030, 5, 12)


def test_supported_forecast_below_target_is_not_projectable_with_exact_gap_and_progress() -> None:
    result = calculate_goal_achievement_forecast(
        goal_id=7,
        reporting_month_id=11,
        as_of_date=REPORTING_DATE,
        current_value=RubleAmount(12_345_67),
        target_value=RubleAmount(100_000_00),
        source_forecast_version="v2",
        is_approximate=True,
        warnings=("upstream warning",),
    )

    assert result.method_version == GOAL_ACHIEVEMENT_METHOD_VERSION == "goal_achievement_v1"
    assert result.status == "not_projectable"
    assert result.reason_code == "no_trajectory_model"
    assert result.current_value == RubleAmount(12_345_67)
    assert result.remaining_amount == RubleAmount(87_654_33)
    assert result.progress_pct == Decimal("12.35")
    assert result.estimated_achievement_date is None
    assert result.source_forecast_version == "v2"
    assert result.is_approximate is True
    assert result.warnings == ("upstream warning",)


def test_supported_forecast_at_or_above_target_is_achieved_at_snapshot() -> None:
    result = calculate_goal_achievement_forecast(
        goal_id=7,
        reporting_month_id=11,
        as_of_date=REPORTING_DATE,
        current_value=RubleAmount(100_000_01),
        target_value=RubleAmount(100_000_00),
        source_forecast_version=None,
    )

    assert result.status == "achieved"
    assert result.reason_code is None
    assert result.remaining_amount == RubleAmount(0)
    assert result.progress_pct == Decimal("100.00")
    assert result.estimated_achievement_date == REPORTING_DATE


def test_zero_target_is_achieved_without_percentage() -> None:
    result = calculate_goal_achievement_forecast(
        goal_id=7,
        reporting_month_id=11,
        as_of_date=REPORTING_DATE,
        current_value=RubleAmount(0),
        target_value=RubleAmount(0),
        source_forecast_version=None,
    )

    assert result.status == "achieved"
    assert result.progress_pct is None
    assert result.remaining_amount == RubleAmount(0)


def test_percentage_uses_decimal_round_half_up_to_two_places() -> None:
    result = calculate_goal_achievement_forecast(
        goal_id=7,
        reporting_month_id=11,
        as_of_date=REPORTING_DATE,
        current_value=RubleAmount(3),
        target_value=RubleAmount(20_000),
        source_forecast_version=None,
    )

    assert result.progress_pct == Decimal("0.02")
    assert str(result.progress_pct) == "0.02"


def test_summary_reuses_each_supported_source_metric_once_and_skips_inactive_and_unsupported(
    tmp_path, monkeypatch
) -> None:
    database = create_database(tmp_path / "goal-achievement.db")
    Base.metadata.create_all(database.engine)
    session = database.session_factory()
    try:
        month = create_reporting_month(session, year=2030, month=5, snapshot_date=REPORTING_DATE)
        passive = create_goal(
            session,
            name="Passive A",
            goal_type=GoalType.PASSIVE_INCOME,
            target_value=RubleAmount(100_000_00),
            calculation_mode="monthly_net_passive_income",
        )
        passive_b = create_goal(
            session,
            name="Passive B",
            goal_type=GoalType.PASSIVE_INCOME,
            target_value=RubleAmount(200_000_00),
            calculation_mode="monthly_net_passive_income",
        )
        capital = create_goal(
            session,
            name="Capital",
            goal_type=GoalType.CAPITAL,
            target_value=RubleAmount(50_000_00),
            calculation_mode="liquid_capital_net",
        )
        capital_below = create_goal(
            session,
            name="Capital below",
            goal_type=GoalType.CAPITAL,
            target_value=RubleAmount(100_000_00),
            target_date=date(2099, 1, 1),
            calculation_mode="liquid_capital_net",
        )
        inactive = create_goal(
            session,
            name="Inactive",
            goal_type=GoalType.CAPITAL,
            target_value=RubleAmount(1),
            calculation_mode="liquid_capital_net",
            is_active=False,
        )
        unsupported = create_goal(
            session,
            name="Coverage",
            goal_type=GoalType.EXPENSE_COVERAGE,
            target_value=RubleAmount(1),
            calculation_mode="anything",
        )
        create_cash_balance(
            session, reporting_month_id=month.id, name="Observed capital", amount="60000.00"
        )
        passive_calls = 0
        capital_calls = 0

        def fake_passive(*args):
            nonlocal passive_calls
            passive_calls += 1
            return SimpleNamespace(
                average=RubleAmount(120_000_00),
                count_months=7,
                is_complete_12m=False,
            )

        def fake_capital(*args):
            nonlocal capital_calls
            capital_calls += 1
            return SimpleNamespace(liquid_capital_net=RubleAmount(60_000_00))

        monkeypatch.setattr(
            "hermes_finance.services.goal_achievement.passive_income_average", fake_passive
        )
        monkeypatch.setattr(
            "hermes_finance.services.goal_achievement.liquid_capital_for_month", fake_capital
        )

        items = build_goal_achievement_summary(
            session, month.id, include_inactive=True, forecast_version="custom-v2"
        )
        by_id = {item.goal.id: item for item in items}

        assert passive_calls == 1
        assert capital_calls == 1
        assert by_id[passive.id].achievement_forecast.current_value == RubleAmount(120_000_00)
        assert by_id[passive_b.id].achievement_forecast.current_value == RubleAmount(120_000_00)
        assert by_id[passive.id].achievement_forecast.source_forecast_version is None
        assert by_id[passive.id].achievement_forecast.warnings == (
            "Среднее за доступный период. Учтено 7 месяцев из 12.",
        )
        assert by_id[passive.id].achievement_forecast.is_approximate is False
        assert by_id[passive.id].achievement_forecast.progress_pct == Decimal("120.00")
        assert by_id[passive.id].achievement_forecast.remaining_amount == RubleAmount(0)
        assert by_id[passive.id].achievement_forecast.status == "achieved"
        assert by_id[passive_b.id].achievement_forecast.progress_pct == Decimal("60.00")
        assert by_id[passive_b.id].achievement_forecast.remaining_amount == RubleAmount(80_000_00)
        assert by_id[passive_b.id].achievement_forecast.estimated_achievement_date is None
        assert by_id[capital.id].achievement_forecast.current_value == RubleAmount(60_000_00)
        assert by_id[capital.id].achievement_forecast.source_forecast_version is None
        assert by_id[capital.id].achievement_forecast.status == "achieved"
        assert by_id[capital_below.id].achievement_forecast.status == "not_projectable"
        assert by_id[capital_below.id].achievement_forecast.reason_code == "no_trajectory_model"
        assert by_id[capital_below.id].achievement_forecast.estimated_achievement_date is None
        assert by_id[inactive.id].achievement_forecast.status == "inactive"
        assert by_id[inactive.id].achievement_forecast.current_value is None
        assert by_id[unsupported.id].achievement_forecast.reason_code == "unsupported_goal_type"
    finally:
        session.close()
        database.engine.dispose()


def test_passive_goal_without_closed_history_uses_zero_actual_average_and_explains_source(
    monkeypatch, tmp_path
) -> None:
    database = create_database(tmp_path / "no-passive-history.db")
    Base.metadata.create_all(database.engine)
    session = database.session_factory()
    try:
        month = create_reporting_month(session, year=2030, month=5, snapshot_date=REPORTING_DATE)
        create_goal(
            session,
            name="Passive",
            goal_type=GoalType.PASSIVE_INCOME,
            target_value=RubleAmount(100_000_00),
            calculation_mode="monthly_net_passive_income",
        )
        monkeypatch.setattr(
            "hermes_finance.services.goal_achievement.passive_income_average",
            lambda *_: SimpleNamespace(
                average=RubleAmount(0), count_months=0, is_complete_12m=False
            ),
        )

        result = build_goal_achievement_summary(session, month.id)[0].achievement_forecast
        assert result.current_value == RubleAmount(0)
        assert result.source_forecast_version is None
        assert result.warnings == ("Нет закрытых месяцев для расчёта текущего пассивного дохода",)
    finally:
        session.close()
        database.engine.dispose()


def test_wrong_mode_is_unsupported_without_calculator(monkeypatch, tmp_path) -> None:
    database = create_database(tmp_path / "wrong-mode.db")
    Base.metadata.create_all(database.engine)
    session = database.session_factory()
    try:
        month = create_reporting_month(session, year=2030, month=5, snapshot_date=REPORTING_DATE)
        goal = create_goal(
            session,
            name="Wrong mode",
            goal_type=GoalType.CAPITAL,
            target_value=RubleAmount(1),
            calculation_mode="capital_total",
        )
        monkeypatch.setattr(
            "hermes_finance.services.goal_achievement.liquid_capital_for_month",
            lambda *_: pytest.fail("calculator must not run for unsupported mode"),
        )
        item = build_goal_achievement_summary(session, month.id)[0]
        assert item.goal.id == goal.id
        assert item.achievement_forecast.reason_code == "unsupported_calculation_mode"
    finally:
        session.close()
        database.engine.dispose()


def test_passive_wrong_mode_is_unsupported_without_calculator(monkeypatch, tmp_path) -> None:
    database = create_database(tmp_path / "wrong-passive-mode.db")
    Base.metadata.create_all(database.engine)
    session = database.session_factory()
    try:
        month = create_reporting_month(session, year=2030, month=5, snapshot_date=REPORTING_DATE)
        create_goal(
            session,
            name="Wrong passive mode",
            goal_type=GoalType.PASSIVE_INCOME,
            target_value=RubleAmount(1),
            calculation_mode="passive_total",
        )
        monkeypatch.setattr(
            "hermes_finance.services.goal_achievement.passive_income_average",
            lambda *_: pytest.fail("calculator must not run for unsupported mode"),
        )
        result = build_goal_achievement_summary(session, month.id)[0].achievement_forecast
        assert result.reason_code == "unsupported_calculation_mode"
    finally:
        session.close()
        database.engine.dispose()


@pytest.mark.parametrize(
    "goal_type",
    [GoalType.EXPENSE_COVERAGE, GoalType.MORTGAGE_COVERAGE, GoalType.OTHER],
)
def test_unsupported_goal_types_are_reported_without_calculator(
    goal_type, monkeypatch, tmp_path
) -> None:
    database = create_database(tmp_path / f"unsupported-{goal_type}.db")
    Base.metadata.create_all(database.engine)
    session = database.session_factory()
    try:
        month = create_reporting_month(session, year=2030, month=5, snapshot_date=REPORTING_DATE)
        create_goal(
            session,
            name=f"Unsupported {goal_type}",
            goal_type=goal_type,
            target_value=RubleAmount(1),
            calculation_mode="anything",
        )
        monkeypatch.setattr(
            "hermes_finance.services.goal_achievement.passive_income_average",
            lambda *_: pytest.fail("passive calculator must not run for unsupported type"),
        )
        monkeypatch.setattr(
            "hermes_finance.services.goal_achievement.liquid_capital_for_month",
            lambda *_: pytest.fail("capital calculator must not run for unsupported type"),
        )
        result = build_goal_achievement_summary(session, month.id)[0].achievement_forecast
        assert result.status == "unsupported"
        assert result.reason_code == "unsupported_goal_type"
        assert result.current_value is None
        assert result.remaining_amount is None
        assert result.progress_pct is None
    finally:
        session.close()
        database.engine.dispose()


def plan(**kwargs):
    return calculate_goal_plan(
        capital=kwargs.pop("capital", 10000),
        target=kwargs.pop("target", 40000),
        snapshot=date(2032, 1, 15),
        contribution=kwargs.pop("contribution", 10000),
        **kwargs,
    )


def test_manual_and_determinism():
    result = plan()
    assert result == plan()
    assert result["achievement_date"] == "2032-04-01"
    assert [p["capital"] for p in result["trajectory"]] == ["200.00", "300.00", "400.00"]
    result = plan(annual_rate=Decimal("12.6825030131969720661201"), target=30201)
    assert result["achievement_date"] == "2032-03-01"
    assert [p["capital"] for p in result["trajectory"]] == ["201.00", "303.01"]


@pytest.mark.parametrize("rate", [Decimal(0), Decimal(15)])
def test_inverse_and_corrected_last(rate):
    result = plan(target=100001, annual_rate=rate, deadline=date(2032, 4, 1))
    payment = int(Decimal(result["required_contribution"]) * 100)
    last = int(Decimal(result["last_required_contribution"]) * 100)
    assert last <= payment
    assert (
        plan(target=100001, contribution=payment, annual_rate=rate)["achievement_date"]
        <= "2032-04-01"
    )
    assert (
        plan(target=100001, contribution=payment - 1, annual_rate=rate)["achievement_date"]
        > "2032-04-01"
    )
    if rate == 0:
        assert payment == 30001
        assert last == 29999


def test_calendar():
    assert contribution_date(date(2032, 1, 31), 1) == date(2032, 2, 29)
    assert contribution_date(date(2032, 1, 31), 2) == date(2032, 3, 31)
    assert contribution_date(date(2031, 1, 30), 1) == date(2031, 2, 28)
    assert contribution_date(date(2031, 1, 29), 2) == date(2031, 3, 29)


def test_states():
    assert plan(capital=40000)["status"] == "achieved"
    assert plan(contribution=None)["status"] == "contribution_missing"
    assert plan(contribution=0)["status"] == "not_reached"
    assert len(plan(contribution=0)["trajectory"]) == 1200
    assert plan(capital=-10000)["achievement_date"] == "2032-06-01"
    assert plan()["deadline_status"] == "absent"
    assert plan(deadline=date(2030, 1, 1))["deadline_status"] == "passed"
    assert plan(deadline=date(2032, 1, 20))["deadline_status"] == "no_contributions"
    with pytest.raises(ValueError):
        plan(first=date(2032, 1, 15))


def test_plan_horizon_counts_from_snapshot():
    result = plan(first=date(2133, 1, 1), contribution=10000)
    assert result["status"] == "not_reached"
    assert result["trajectory"] == []
