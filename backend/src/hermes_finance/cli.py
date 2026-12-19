import os
import re
import sys
from copy import deepcopy
from pathlib import Path

import uvicorn

from hermes_finance.database import create_database
from hermes_finance.services.database_admission import database_admission
from hermes_finance.services.recovery_process import file_identity_token
from hermes_finance.settings import Settings

_TOKEN_RE = re.compile(r"[0-9a-f]{64}")


def _market_data_log_config():
    """Send bounded provider summaries to the normal server log at INFO."""
    config = deepcopy(uvicorn.config.LOGGING_CONFIG)
    for name in (
        "hermes_finance.market_data.t_invest",
        "hermes_finance.market_data.t_invest_payout",
    ):
        config["loggers"][name] = {"handlers": ["default"], "level": "INFO", "propagate": False}
    return config


def upgrade_database(database_path: Path) -> None:
    # Keep migration-capable imports entirely outside the scratch entry point.
    from hermes_finance.services.migrations import upgrade_database as upgrade

    upgrade(database_path)


def _recovery_readiness(database_path: Path) -> dict[str, str] | None:
    values = {
        "token": os.environ.get("HERMES_FINANCE_RECOVERY_READINESS_TOKEN", ""),
        "database_identity": os.environ.get("HERMES_FINANCE_RECOVERY_DATABASE_IDENTITY", ""),
        "checkout_sha": os.environ.get("HERMES_FINANCE_RECOVERY_CHECKOUT_SHA", ""),
    }
    if not any(values.values()):
        return None
    if (
        not all(values.values())
        or _TOKEN_RE.fullmatch(values["token"]) is None
        or _TOKEN_RE.fullmatch(values["database_identity"]) is None
        or re.fullmatch(r"[0-9a-f]{40}", values["checkout_sha"]) is None
    ):
        raise RuntimeError("recovery readiness identity is invalid")
    if file_identity_token(database_path) != values["database_identity"]:
        raise RuntimeError("recovery database identity is invalid")
    return values


def _run_stable_server(launcher: str, config: uvicorn.Config) -> None:
    """Accept a session-local stop only for this launcher and listening process."""
    import _winapi

    name = rf"Local\HermesFinance.Stop.{launcher}.{os.getpid()}"
    event = _winapi.CreateEventW(0, True, False, name)
    try:
        if _winapi.GetLastError() == _winapi.ERROR_ALREADY_EXISTS:
            raise RuntimeError("Stable stop event already exists")
        server = uvicorn.Server(config)

        async def check_stop() -> None:
            if _winapi.WaitForSingleObject(event, 0) == _winapi.WAIT_OBJECT_0:
                server.should_exit = True

        config.callback_notify = check_stop
        config.timeout_notify = 1
        server.run()
        if not server.started:
            raise RuntimeError("Stable server did not start")
    finally:
        _winapi.CloseHandle(event)


def main(arguments: list[str] | None = None) -> None:
    arguments = sys.argv[1:] if arguments is None else arguments
    if arguments[:1] == ["reg-isin"]:
        from hermes_finance.reg_isin_cli import main as reg_isin_main

        reg_isin_main(arguments[1:])
        return
    if arguments[:1] == ["scratch-preflight"]:
        from hermes_finance.scratch_preflight import main as scratch_main

        scratch_main(arguments[1:])
        return
    if arguments[:1] == ["instrument-uat"]:
        from hermes_finance.instrument_uat import main as instrument_uat_main

        instrument_uat_main(arguments[1:])
        return
    if arguments:
        raise SystemExit("unsupported_start_mode")
    from hermes_finance.main import app as standard_app

    globals()["app"] = standard_app  # Preserve the standard CLI application identity.
    settings = Settings()
    with database_admission(settings.database_path):
        upgrade_database(settings.database_path)
        database = create_database(settings.database_path)
        try:
            standard_app.state.database = database
            recovery_readiness = _recovery_readiness(settings.database_path)
            if recovery_readiness is not None:
                standard_app.state.recovery_readiness = recovery_readiness
            elif hasattr(standard_app.state, "recovery_readiness"):
                del standard_app.state.recovery_readiness
            launcher = os.environ.get("HERMES_FINANCE_STABLE_LAUNCHER", "")
            if (
                sys.platform == "win32"
                and recovery_readiness is None
                and settings.port == 8000
                and not settings.reload
                and re.fullmatch(r"[1-9][0-9]*\.[1-9][0-9]*", launcher)
            ):
                config = uvicorn.Config(
                    standard_app,
                    host=settings.host,
                    port=settings.port,
                    workers=1,
                    log_config=_market_data_log_config(),
                )
                return _run_stable_server(launcher, config)
            uvicorn.run(
                "hermes_finance.main:app",
                host=settings.host,
                port=settings.port,
                reload=settings.reload,
                log_config=_market_data_log_config(),
            )
        finally:
            database.engine.dispose()
