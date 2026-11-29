import argparse
import sys
from datetime import date
from pathlib import Path

from .model import Scope, parse_date
from .reconcile import run_job
from .workbook import save_workbook


def _argument_date(value: str) -> date:
    try:
        return parse_date(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reconcile a supported digital statement and CSV ledger offline."
    )
    parser.add_argument("statement", type=Path, help="Digital statement PDF")
    parser.add_argument("ledger", type=Path, help="UTF-8 ledger CSV")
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
        help="Confirm the CSV belongs to this INR account and period",
    )
    parser.add_argument(
        "--overwrite", action="store_true", help="Allow replacing an existing workbook"
    )
    args = parser.parse_args(argv)
    try:
        scope = Scope(args.account, args.start, args.end)
        if args.output.suffix.lower() != ".xlsx":
            raise ValueError("Choose an output path ending in .xlsx.")
        for source in (args.statement, args.ledger):
            if args.output.resolve() == source.resolve() or (
                args.output.exists()
                and source.exists()
                and args.output.samefile(source)
            ):
                raise ValueError("Choose a separate path for the output workbook.")
    except ValueError as error:
        parser.error(str(error))
    except OSError:
        parser.error("Check access to the input paths and output directory.")

    job = run_job(
        args.statement,
        args.ledger,
        scope,
        debit_increases=args.ledger_debit == "increases-cash",
        ledger_scope_confirmed=args.confirm_ledger_scope,
    )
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
    raise SystemExit(main())
