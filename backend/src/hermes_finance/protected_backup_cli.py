"""Explicit owner-triggered managed recovery-point publisher CLI."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from hermes_finance.database import create_database
from hermes_finance.services.database_admission import AdmissionError
from hermes_finance.services.protected_backups import (
    PLAINTEXT_SYNCED_MODE,
    PLAINTEXT_SYNCED_STATE,
    PROTECTION_MODE,
    PROTECTION_STATE,
    RETENTION_NOT_RUN,
    ProtectedBackupError,
    protection_destination_alias,
    publish_recovery_point,
)
from hermes_finance.settings import Settings

_PROTECTED_PUBLICATION_ACTION = "protected recovery-point publication was not completed"
_PLAINTEXT_PUBLICATION_ACTION = "synced-filesystem recovery-point publication was not completed"
_UNSUPPORTED_PUBLICATION_ACTION = "recovery-point publication was not completed"

_FAILURE_GUIDANCE = {
    "database_admission_busy": (
        "database_admission",
        "busy",
        "An active or unknown operation holds database admission. Do not start another backup; "
        "verify process ownership first and use O4 if ownership remains ambiguous.",
    ),
    "database_recovery_fenced": (
        "database_admission",
        "fenced",
        "Recovery fence is active. Follow the existing O4 recovery procedure; do not clear it or retry publication.",
    ),
    "database_admission_unavailable": (
        "database_admission",
        "unavailable",
        "Database admission could not be acquired. Check the local runtime environment, then retry.",
    ),
}


class _PrivacySafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        del message
        raise _ArgumentFailure("protected recovery-point arguments are invalid")


class _ArgumentFailure(ProtectedBackupError):
    """Bounded parser refusal with no user argument echoed."""


def _build_parser() -> argparse.ArgumentParser:
    parser = _PrivacySafeArgumentParser(
        description="Publish one verified recovery point to an Owner-accepted filesystem destination."
    )
    parser.add_argument(
        "--destination",
        type=Path,
        required=True,
        help="Existing Owner-accepted destination directory",
    )
    parser.add_argument(
        "--database",
        type=Path,
        help="Database to snapshot; defaults to the configured local database",
    )
    parser.add_argument(
        "--checkout",
        type=Path,
        help="Optional guard that must resolve to the executing Hermes checkout",
    )
    parser.add_argument(
        "--protection-state",
        choices=(PROTECTION_STATE, PLAINTEXT_SYNCED_STATE),
        required=True,
        help="Explicit Owner-accepted destination state; must match the mode",
    )
    parser.add_argument(
        "--protection-mode",
        choices=(PROTECTION_MODE, PLAINTEXT_SYNCED_MODE),
        required=True,
        help="Explicit destination mode; must match the selected state",
    )
    return parser


def _require_regular_database(path: Path) -> Path:
    resolved = path.expanduser().absolute()
    try:
        attributes = getattr(resolved.lstat(), "st_file_attributes", 0)
    except OSError as error:
        raise ProtectedBackupError("source database is unavailable") from error
    if not resolved.is_file() or resolved.is_symlink() or bool(attributes & 0x400):
        raise ProtectedBackupError("source database is unavailable")
    return resolved


def _failure_payload(
    *,
    protection_state: str | None = None,
    protection_mode: str | None = None,
    destination_alias: str | None = None,
    action_required: str = _UNSUPPORTED_PUBLICATION_ACTION,
    failure_stage: str = "preflight",
    failure_code: str = "preflight_failed",
    next_step: str | None = None,
) -> dict[str, object]:
    return {
        "status": "action_required",
        "created": False,
        "verified": False,
        "published": False,
        "destination_alias": destination_alias,
        "protection_state": protection_state,
        "protection_mode": protection_mode,
        "format_version": 1,
        "created_at": None,
        "read_back": "not_verified",
        "retention": RETENTION_NOT_RUN,
        "size_bytes": None,
        "action_required": action_required,
        "failure_stage": failure_stage,
        "failure_code": failure_code,
        "next_step": next_step
        or "Inspect the local operation receipt and follow the existing O4 recovery procedure.",
    }


def _classify_failure(error: Exception) -> tuple[str, str, str]:
    """Return bounded owner guidance; never expose exception text or local paths."""
    causes: list[Exception] = []
    current: BaseException | None = error
    while isinstance(current, Exception) and len(causes) < 8:
        causes.append(current)
        current = current.__cause__ or current.__context__
    if any(isinstance(cause, _ArgumentFailure) for cause in causes):
        return (
            "preflight",
            "invalid_arguments",
            "Check the required explicit destination and protection pair, then retry.",
        )
    for cause in causes:
        if isinstance(cause, AdmissionError):
            code = str(cause)
            if code in _FAILURE_GUIDANCE:
                return _FAILURE_GUIDANCE[code]
    for cause in causes:
        message = str(cause)
        if "reparse path" in message or "reparse" in message:
            return (
                "destination_preflight",
                "destination_reparse",
                "Choose the already Owner-accepted non-reparse destination and retry.",
            )
        if "not readable and writable" in message or isinstance(cause, PermissionError):
            return (
                "destination_preflight",
                "destination_access",
                "Restore the current user's access to the existing accepted destination and retry.",
            )
        if "destination lock is contended or stale" in message:
            return (
                "destination_lock",
                "destination_busy",
                "Do not create a parallel recovery point. Verify no publisher owns the destination lock, then follow O4 if uncertain.",
            )
        if (
            "SQLite" in message
            or "schema" in message
            or "foreign key" in message
            or "integrity" in message
        ):
            return (
                "verification",
                "verification_failed",
                "Preserve prior verified points and evidence. Do not use the failed artifact; follow O4 before retrying.",
            )
        if (
            "read-back verification failed" in message
            or "full hash changed on read-back" in message
        ):
            return (
                "read_back",
                "verification_failed",
                "Preserve the prior verified point and evidence. Follow O4 before any retry.",
            )
    return (
        "publication",
        "publication_failed",
        "Preserve prior verified points and the local receipt. Follow O4 before retrying.",
    )


def main(argv: list[str] | None = None) -> int:
    database = None
    failure = _failure_payload()
    try:
        args = _build_parser().parse_args(argv)
        try:
            requested_alias = protection_destination_alias(
                args.protection_state, args.protection_mode
            )
        except ProtectedBackupError:
            requested_alias = None
        if requested_alias is None:
            failure = _failure_payload(
                protection_state=args.protection_state,
                protection_mode=args.protection_mode,
                destination_alias=None,
                action_required=_UNSUPPORTED_PUBLICATION_ACTION,
            )
        else:
            action_required = _PROTECTED_PUBLICATION_ACTION
            if args.protection_mode == PLAINTEXT_SYNCED_MODE:
                action_required = _PLAINTEXT_PUBLICATION_ACTION
            failure = _failure_payload(
                protection_state=args.protection_state,
                protection_mode=args.protection_mode,
                destination_alias=requested_alias,
                action_required=action_required,
            )
        settings = Settings()
        database_path = _require_regular_database(
            args.database if args.database else settings.database_path
        )
        database = create_database(database_path)
        result = publish_recovery_point(
            database,
            args.destination,
            protection_state=args.protection_state,
            protection_mode=args.protection_mode,
            source_checkout=args.checkout,
        )
        print(json.dumps(result.as_dict(), ensure_ascii=True, sort_keys=True))
        return 0
    except Exception as error:
        stage, code, next_step = _classify_failure(error)
        failure.update(
            failure_stage=stage,
            failure_code=code,
            next_step=next_step,
        )
        print(json.dumps(failure, ensure_ascii=True, sort_keys=True))
        return 2
    finally:
        if database is not None:
            database.engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
