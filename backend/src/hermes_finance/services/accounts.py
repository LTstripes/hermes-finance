from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from hermes_finance.domain import LINKED_DEBT_ACCOUNT_TYPES, AccountStatus, AccountType
from hermes_finance.persistence import Account, Debt


class AccountNotFoundError(LookupError):
    pass


def _coerce_account_type(account_type: AccountType | str) -> AccountType:
    try:
        return AccountType(account_type)
    except ValueError as error:
        raise ValueError(f"unsupported account type: {account_type!r}") from error


def _coerce_account_status(status: AccountStatus | str) -> AccountStatus:
    try:
        return AccountStatus(status)
    except ValueError as error:
        raise ValueError(f"unsupported account status: {status!r}") from error


def _normalize_name(name: str) -> str:
    normalized = name.strip()
    if not normalized:
        raise ValueError("account name must not be empty")
    return normalized


def _normalize_external_code(external_code: str | None) -> str | None:
    if external_code is None:
        return None
    normalized = external_code.strip()
    return normalized or None


def _has_linked_debt(session: Session, account_id: int) -> bool:
    return (
        session.scalar(select(Debt.id).where(Debt.linked_account_id == account_id).limit(1))
        is not None
    )


def list_accounts(session: Session) -> list[Account]:
    return list(session.scalars(select(Account).order_by(Account.name, Account.id)))


def get_account(session: Session, account_id: int) -> Account:
    account = session.get(Account, account_id)
    if account is None:
        raise AccountNotFoundError(f"account {account_id} was not found")
    return account


def get_account_by_external_code(session: Session, external_code: str) -> Account | None:
    return session.scalar(select(Account).where(Account.external_code == external_code.strip()))


def create_account(
    session: Session,
    *,
    name: str,
    account_type: AccountType | str,
    external_code: str | None = None,
    status: AccountStatus | str = AccountStatus.ACTIVE,
    include_in_capital: bool = True,
    include_in_returns: bool = True,
    notes: str | None = None,
) -> Account:
    account = Account(
        name=_normalize_name(name),
        account_type=_coerce_account_type(account_type).value,
        external_code=_normalize_external_code(external_code),
        status=_coerce_account_status(status).value,
        include_in_capital=include_in_capital,
        include_in_returns=include_in_returns,
        notes=notes,
    )
    session.add(account)
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise ValueError("external_code must be unique when provided") from error
    session.refresh(account)
    return account


def update_account(
    session: Session,
    account_id: int,
    *,
    name: str | None = None,
    account_type: AccountType | str | None = None,
    external_code: str | None = None,
    status: AccountStatus | str | None = None,
    include_in_capital: bool | None = None,
    include_in_returns: bool | None = None,
    notes: str | None = None,
) -> Account:
    account = get_account(session, account_id)
    normalized_name = _normalize_name(name) if name is not None else None
    normalized_account_type = (
        _coerce_account_type(account_type) if account_type is not None else None
    )
    normalized_external_code = (
        _normalize_external_code(external_code) if external_code is not None else None
    )
    normalized_status = _coerce_account_status(status) if status is not None else None
    has_linked_debt = _has_linked_debt(session, account.id)
    if (
        normalized_account_type
        and normalized_account_type.value != account.account_type
        and account.account_type in {"brokerage", "iis"}
    ):
        from hermes_finance.services.tax_documents import has_active_uploads

        if has_active_uploads(session, account_id):
            raise ValueError("withdraw annual tax uploads before changing account type")

    if (
        has_linked_debt
        and normalized_account_type is not None
        and normalized_account_type.value not in LINKED_DEBT_ACCOUNT_TYPES
    ):
        raise ValueError("account type cannot change while the account is linked to a debt")
    if has_linked_debt and include_in_capital is False:
        raise ValueError("linked account must remain included in capital")
    if normalized_external_code is not None:
        duplicate = session.scalar(
            select(Account.id).where(
                Account.external_code == normalized_external_code,
                Account.id != account.id,
            )
        )
        if duplicate is not None:
            raise ValueError("external_code must be unique when provided")

    from hermes_finance.services.payout_scope import preserve_closed_scope

    preserve_closed_scope(session, account, include_in_capital, include_in_returns)
    if normalized_name is not None:
        account.name = normalized_name
    if (
        normalized_account_type is not None
        and normalized_account_type.value != account.account_type
    ):
        # A later switch back must not restore consent for a different kind of account.
        from hermes_finance.persistence_flows import RuleAccountBinding

        binding = session.scalar(
            select(RuleAccountBinding).where(RuleAccountBinding.account_id == account_id)
        )
        if binding is not None:
            session.delete(binding)
        account.account_type = normalized_account_type.value
    if external_code is not None:
        account.external_code = normalized_external_code
    if normalized_status is not None:
        account.status = normalized_status.value
    if include_in_capital is not None:
        account.include_in_capital = include_in_capital
    if include_in_returns is not None:
        account.include_in_returns = include_in_returns
    if notes is not None:
        account.notes = notes

    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise ValueError("external_code must be unique when provided") from error
    session.refresh(account)
    return account


def delete_account(session: Session, account_id: int) -> None:
    account = get_account(session, account_id)
    if _has_linked_debt(session, account.id):
        raise ValueError("account cannot be deleted while it is linked to a debt")
    session.delete(account)
    session.commit()
