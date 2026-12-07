"""Import Koinohrista spreadsheets (unified 14-sheet export & legacy formats) into SQLite.

Supported formats: .ods (odfpy), .xlsx (openpyxl), .xls (xlrd).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Sequence

from app import database as db_module
from app.importer.legacy import (
    _import_legacy_workbook,
    _seed_legacy_profiles_and_supplies,
)
from app.importer.readers import (
    IGNORED_SHEETS,
    _bool,
    _cell,
    _clear_transactional_data,
    _decimal,
    _get_or_create_meter_type,
    _get_or_create_supply_type,
    _month,
    _normalise,
    _opt_decimal,
    _parse_date,
    _read_workbook,
    _sheet_rows_ods,
    _sheet_rows_xls,
    _sheet_rows_xlsx,
    _str,
    backup_database,
)
from app.importer.unified import (
    _import_unified_export,
    _is_unified_export_format,
)

logger = logging.getLogger(__name__)


def import_file(path: str | Path, dry_run: bool = False) -> dict[str, int]:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)

    names, sheets = _read_workbook(path)
    db_module.init_database()
    if not dry_run:
        backup_database(db_module.DATABASE_PATH)

    session = db_module.SessionLocal()
    try:
        _clear_transactional_data(session)
        sheet_key = {_normalise(name): name for name in names}

        if _is_unified_export_format(sheet_key):
            counts = _import_unified_export(session, sheet_key, sheets)
            if dry_run:
                session.rollback()
            else:
                session.commit()
                logger.info("Unified Excel import completed: %s", counts)
            return counts

        counts = _import_legacy_workbook(session, sheet_key, sheets)
        if dry_run:
            session.rollback()
        else:
            session.commit()
            logger.info("Excel import completed: %s", counts)
        return counts
    except Exception:
        session.rollback()
        logger.exception("Excel import failed")
        raise
    finally:
        session.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Εισαγωγή Excel/ODS αρχείου στη βάση Koinohrista")
    parser.add_argument("file", help="Διαδρομή .ods, .xlsx ή .xls αρχείου")
    parser.add_argument("--dry-run", action="store_true", help="Προεπισκόπηση χωρίς εγγραφή")
    args = parser.parse_args(argv)
    try:
        counts = import_file(args.file, dry_run=args.dry_run)
    except Exception as exc:
        print(f"Σφάλμα εισαγωγής: {exc}", file=sys.stderr)
        return 1
    print("Πλήθη εγγραφών:")
    for table, count in counts.items():
        print(f"  {table}: {count}")
    return 0


__all__ = [
    "IGNORED_SHEETS",
    "backup_database",
    "import_file",
    "main",
    "_bool",
    "_cell",
    "_clear_transactional_data",
    "_decimal",
    "_get_or_create_meter_type",
    "_get_or_create_supply_type",
    "_import_legacy_workbook",
    "_import_unified_export",
    "_is_unified_export_format",
    "_month",
    "_normalise",
    "_opt_decimal",
    "_parse_date",
    "_read_workbook",
    "_seed_legacy_profiles_and_supplies",
    "_sheet_rows_ods",
    "_sheet_rows_xls",
    "_sheet_rows_xlsx",
    "_str",
]
