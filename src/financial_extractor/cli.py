import argparse
import sys
from datetime import date
from multiprocessing import freeze_support
from pathlib import Path

from .model import Scope, parse_date
from .workbook import save_workbook
from .worker import (
    DEFAULT_TIMEOUT_SECONDS,
    RunCancelled,
    RunTimedOut,
    WorkerFailed,
    run_isolated_job,
)


def _argument_date(value: str) -> date:
    try:
        return parse_date(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reconcile a supported digital statement and ledger offline."
    )
    parser.add_argument("statement", type=Path, help="Digital statement PDF")
    parser.add_argument(
        "ledger", type=Path, help="UTF-8 CSV or values-only XLSX ledger"
    )
    parser.add_argument("output", type=Path, help="Destination XLSX workbook")
    parser.add_argument(
        "--account", required=True, help="Account label printed in the statement"
    )
    parser.add_argument(
        "--start", required=True, type=_argument_date, help="Period start (YYYY-MM-DD)"
    )
    parser.add_argument(
        "--end", required=True, type=_argument_date, help="Period end (YYYY-MM-DD)"
    )
    parser.add_argument(
        "--ledger-debit", required=True, choices=("increases-cash", "decreases-cash")
    )
    parser.add_argument(
        "--confirm-ledger-scope",
        action="store_true",
        help="Confirm the ledger belongs to this INR account and period",
    )
    parser.add_argument("--ledger-sheet", help="Worksheet name for XLSX ledgers")
    parser.add_argument(
        "--ledger-columns",
        nargs=5,
        metavar=("DATE", "NARRATION", "REFERENCE", "DEBIT", "CREDIT"),
        help="Map those five fields to exact ledger column headers",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Maximum processing time",
    )
    parser.add_argument(
        "--overwrite", action="store_true", help="Allow replacing an existing workbook"
    )
    args = parser.parse_args(argv)
    try:
        scope = Scope(args.account, args.start, args.end)
        if args.output.suffix.lower() != ".xlsx":
            raise ValueError("Choose an output path ending in .xlsx.")
    except ValueError as error:
        parser.error(str(error))

    try:
        job = run_isolated_job(
            args.statement,
            args.ledger,
            scope,
            debit_increases=args.ledger_debit == "increases-cash",
            ledger_scope_confirmed=args.confirm_ledger_scope,
            ledger_sheet=args.ledger_sheet,
            ledger_columns=tuple(args.ledger_columns)
            if args.ledger_columns is not None
            else None,
            timeout_seconds=args.timeout_seconds,
        )
    except (RunCancelled, KeyboardInterrupt):
        print("Processing cancelled.", file=sys.stderr)
        return 130
    except RunTimedOut as error:
        print(str(error), file=sys.stderr)
        return 3
    except WorkerFailed as error:
        print(str(error), file=sys.stderr)
        return 1
    except ValueError as error:
        parser.error(str(error))
    try:
        save_workbook(job, args.output, overwrite=args.overwrite)
    except FileExistsError:
        print(
            "The workbook already exists. Choose another location or specify --overwrite.",
            file=sys.stderr,
        )
        return 1
    except (OSError, ValueError) as error:
        message = (
            str(error)
            if isinstance(error, ValueError)
            else "The workbook could not be saved. Check the destination and available space."
        )
        print(message, file=sys.stderr)
        return 1

    if job.reconciliation is None:
        issue = next(issue for issue in job.issues if issue.blocking)
        print(
            f"INCOMPLETE [{issue.code}] {issue.source}. {issue.message} {issue.remedy}",
            file=sys.stderr,
        )
        print(f"Saved diagnostic workbook to {args.output}")
        return 2
    pairs = len(job.reconciliation.pairs)
    open_count = len(job.reconciliation.open_items)
    print(f"Verified extraction. {pairs} automatic pairs and {open_count} open rows.")
    print(f"Saved workbook to {args.output}")
    return 0


if __name__ == "__main__":
    freeze_support()
    raise SystemExit(main())
