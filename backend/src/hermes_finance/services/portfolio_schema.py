"""Self-contained schema fragment for the paired statement evidence."""

from hermes_finance.services.portfolio_statements import PARTS


def _object(**fields):
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": fields,
        "required": list(fields),
    }


def _array(item):
    return {"type": "array", "items": item}


def _enum(*options):
    return {"enum": list(options)}


_TEXT = {"type": "string"}
_REF = {"type": ["string", "null"]}
_DAY = {"type": "string", "format": "date"}
_DATE = {"type": ["string", "null"], "format": "date"}
_RUB = {"type": ["string", "null"], "pattern": r"^-?[0-9]+\.[0-9]{2}$"}
_BOOL = {"type": "boolean"}
_CODES = _array(_TEXT)
_AMOUNT = _object(known_rub=_RUB, coverage=_enum("complete", "partial", "unknown"))
_METRIC = _object(
    known_rub=_RUB, status=_enum("supported", "provisional", "partial", "unavailable")
)
_MONTH = _object(
    known_rub=_RUB,
    coverage=_enum("complete", "partial", "unavailable", "not_applicable"),
    estimated=_BOOL,
)
_CLOSING = _enum("sale", "redemption", "sale_and_redemption", "unknown", None)
_BASIS = _enum("included", "separate", "unknown", "not_applicable")

PORTFOLIO_SCHEMA = _object(
    guide=_TEXT,
    accounts=_array(
        _object(
            account_ref=_TEXT,
            kind=_enum("year", "month"),
            start=_DAY,
            end=_DAY,
            opening_rub=_RUB,
            closing_rub=_RUB,
            result_rub=_RUB,
            net_funding_rub=_RUB,
            gifts_rub=_RUB,
            confirmed_deposits=_array(_object(day=_DAY, amount_rub=_RUB)),
            tax_year_review_indices=_array({"type": "integer", "minimum": 0}),
            warnings=_CODES,
            incomplete_months=_array({"type": "string", "pattern": r"^\d{4}-\d{2}$"}),
            components=_object(**dict.fromkeys(PARTS, _AMOUNT)),
            adjustments=_array(
                _object(
                    reason=_enum("broker_fee_excluded", "broker_promo_gift_excluded"),
                    amount_rub=_RUB,
                )
            ),
        )
    ),
    positions=_array(
        _object(
            account_ref=_TEXT,
            portfolio_account_ref=_REF,
            instrument_ref=_REF,
            isin=_TEXT,
            start=_DAY,
            end=_DAY,
            price=_METRIC,
            result=_METRIC,
            coupons=_METRIC,
            dividends=_METRIC,
            payouts=_METRIC,
            buy_fee=_AMOUNT,
            sell_fee=_AMOUNT,
            after_fees_rub=_RUB,
            closed_this_month=_CLOSING,
        )
    ),
    month_positions=_array(
        _object(
            account_ref=_REF,
            instrument_ref=_REF,
            isin=_REF,
            start=_DAY,
            end=_DAY,
            price=_MONTH,
            result=_MONTH,
            payouts=_MONTH,
            archived=_BOOL,
        )
    ),
    monthly_activity=_object(
        period_start=_DAY,
        as_of=_DAY,
        reason_codes=_CODES,
        items=_array(
            _object(
                account_ref=_TEXT,
                instrument_ref=_TEXT,
                closing_status=_enum("proved_closed", "held", "unknown"),
                closing_event=_CLOSING,
                reason_codes=_CODES,
                legs=_array(
                    _object(
                        leg=_enum("execution", "delivery", "settlement"),
                        side=_enum("buy", "sell"),
                        quantity={"type": "string", "pattern": r"^[0-9]+(?:\.[0-9]+)?$"},
                        count={"type": "integer", "minimum": 1},
                        amount=_AMOUNT,
                        commission=_BASIS,
                        commission_amount=_AMOUNT,
                        nkd=_BASIS,
                        nkd_amount=_AMOUNT,
                    )
                ),
            )
        ),
    ),
    valuations=_object(
        as_of=_DAY,
        gold=_array(
            _object(
                account_ref=_TEXT,
                instrument_ref=_TEXT,
                value_rub=_RUB,
                price_date=_DATE,
                confirmed_through=_DATE,
                gap_from=_DATE,
                gap_to=_DATE,
                can_preview_extension=_BOOL,
                history_result_rub=_RUB,
                history_result_date=_DATE,
                estimated=_BOOL,
                gaps=_CODES,
            )
        ),
        bonds=_array(
            _object(
                account_ref=_REF,
                instrument_ref=_REF,
                isin=_REF,
                value_rub=_RUB,
                price_date=_DATE,
                quote_date=_DATE,
                price_source=_enum(
                    "manual",
                    "moex",
                    "alfa_pdf",
                    "t_invest",
                    "broker_statement_native",
                    "broker_statement_with_confirmed_quote",
                    "confirmed_quote",
                    None,
                ),
                quote_basis=_enum("clean", "dirty", "unknown"),
                statement_nkd=_enum("included", "excluded", "not_applicable", None),
                clean_unit_rub=_RUB,
                dirty_unit_rub=_RUB,
                accrued_unit_rub=_RUB,
                maturity_percent=_REF,
                offer_percent=_REF,
                checks=_CODES,
                gaps=_CODES,
            )
        ),
    ),
)
