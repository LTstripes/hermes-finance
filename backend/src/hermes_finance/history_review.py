"""Локальная сверка истории Finance без изменений данных и статуса месяцев."""

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import select

from hermes_finance.persistence import ReportingMonth
from hermes_finance.services.cash_diagnostics import cash_diagnostics
from hermes_finance.services.payment_diagnostics import payment_diagnostics
from hermes_finance.services.portfolio_diagnostics import portfolio_diagnostics
from hermes_finance.services.section_diagnostics import section_diagnostics
from hermes_finance.services.source_monthly_returns import source_read_snapshot
from hermes_finance.statement_snapshot import statement_snapshot


def _originals(folder):
    if folder is None:
        return []
    if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
        raise ValueError("invalid_xml_folder")
    return sorted(
        path
        for path in folder.iterdir()
        if path.suffix.lower() == ".xml"
        and not path.is_symlink()
        and not path.is_junction()
        and path.is_file()
    )


def history_review(database: Path, xml_folder: Path | None = None) -> dict:
    """Run all six checks on one database snapshot. Never a Close prerequisite."""
    files = _originals(xml_folder)
    with statement_snapshot(database) as session, source_read_snapshot(session):
        months = list(session.scalars(select(ReportingMonth).order_by(ReportingMonth.period_start)))
        return {
            "scope": {
                "months": {m.period_start.strftime("%Y-%m"): m.status for m in months},
                "xml_count": len(files),
                "mode": "diagnostic_only",
            },
            "portfolio": portfolio_diagnostics(session),
            "sections": section_diagnostics(session, files),
            "payments": payment_diagnostics(session, files),
            "cash": cash_diagnostics(session),
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", type=Path, required=True, help="Существующая база Finance, только чтение"
    )
    parser.add_argument(
        "--xml-folder", type=Path, help="Папка с оригиналами XML Альфы, без вложенных папок"
    )
    args = parser.parse_args(argv)
    try:
        result = history_review(args.database, args.xml_folder)
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    except Exception:
        # Database errors and parser details may contain private source material.
        print("Сверка недоступна. Проверьте базу Finance и папку XML.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
