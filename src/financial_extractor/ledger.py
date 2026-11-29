import csv
from dataclasses import dataclass
from pathlib import Path
from re import search

from .model import Issue, Scope, Source, Transaction, parse_date, signed_movement

HEADERS = ("Date", "Narration", "Reference", "Debit", "Credit")
LEDGER_FORMAT = "csv-v1"
MAX_LEDGER_BYTES = 10 * 1024 * 1024
MAX_LEDGER_ROWS = 50_000


@dataclass(frozen=True, slots=True)
class Ledger:
    rows: tuple[Transaction, ...]
    excluded: tuple[Transaction, ...]
    issues: tuple[Issue, ...]
    debit_increases: bool
    scope_confirmed: bool


def read_ledger(
    path: Path, scope: Scope, *, debit_increases: bool, scope_confirmed: bool
) -> Ledger:
    rows: list[Transaction] = []
    excluded: list[Transaction] = []
    issues: list[Issue] = []
    if not scope_confirmed:
        issues.append(
            Issue(
                "LEDGER_SCOPE",
                "The CSV has no account, currency or period metadata.",
                "Confirm the ledger belongs to this INR account and period, then rerun.",
                "Ledger",
            )
        )

    try:
        _read_csv(path, scope, debit_increases, rows, excluded, issues)
    except (UnicodeError, csv.Error):
        issues.append(
            Issue(
                "LEDGER_FORMAT",
                "The CSV could not be decoded.",
                "Export a UTF-8 CSV.",
                "Ledger",
            )
        )
    except OSError:
        issues.append(
            Issue(
                "LEDGER_READ",
                "The ledger could not be read.",
                "Check access to the CSV.",
                "Ledger",
            )
        )
    return Ledger(
        tuple(rows), tuple(excluded), tuple(issues), debit_increases, scope_confirmed
    )


def _read_csv(
    path: Path,
    scope: Scope,
    debit_increases: bool,
    rows: list[Transaction],
    excluded: list[Transaction],
    issues: list[Issue],
) -> None:
    if path.suffix.lower() != ".csv":
        issues.append(
            Issue(
                "LEDGER_FORMAT",
                "This ledger format is unsupported.",
                "Export a UTF-8 CSV.",
                "Ledger",
            )
        )
        return
    if not path.is_file():
        raise OSError("Expected a regular file")
    if path.stat().st_size > MAX_LEDGER_BYTES:
        issues.append(
            Issue(
                "LEDGER_SIZE",
                "The CSV exceeds 10 MiB.",
                "Select a period-specific export.",
                "Ledger",
            )
        )
        return

    with path.open(encoding="utf-8-sig", newline="") as stream:
        records = csv.reader(stream, strict=True)
        header = next(records, ())
        if tuple(header) != HEADERS:
            issues.append(
                Issue(
                    "LEDGER_HEADER",
                    "The required CSV columns were missing or in a different order.",
                    "Use these headers in order: Date, Narration, Reference, Debit, Credit.",
                    "CSV line 1",
                )
            )
            return

        row_number = records.line_num + 1
        for count, values in enumerate(records, start=1):
            source = Source(row_number)
            row_number = records.line_num + 1
            if count > MAX_LEDGER_ROWS:
                issues.append(
                    Issue(
                        "LEDGER_SIZE",
                        "The CSV exceeds 50,000 records.",
                        "Select a period-specific export.",
                        source.locator,
                    )
                )
                break
            if not values:
                continue
            try:
                day, narration, reference, debit, credit = values
                if any(
                    len(value) > 32767 or search(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", value)
                    for value in values
                ):
                    raise ValueError(
                        "Remove control characters or fields longer than 32,767 characters."
                    )
                transaction = Transaction(
                    source,
                    parse_date(day.strip()),
                    narration,
                    reference,
                    debit,
                    credit,
                    signed_movement(
                        debit.strip(), credit.strip(), debit_increases=debit_increases
                    ),
                )
            except ValueError as error:
                remedy = (
                    str(error)
                    if len(values) == len(HEADERS)
                    else "Use exactly five CSV fields."
                )
                issues.append(
                    Issue(
                        "LEDGER_ROW",
                        "The ledger row is invalid.",
                        remedy,
                        source.locator,
                    )
                )
                continue
            (rows if scope.includes(transaction.day) else excluded).append(transaction)
