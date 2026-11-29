import csv
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from .model import (
    InputLimits,
    Issue,
    Scope,
    Source,
    Transaction,
    parse_date,
    signed_movement,
    validate_workbook_text,
)

HEADERS = ("Date", "Narration", "Reference", "Debit", "Credit")
MAX_SHEET_COLUMNS = 256


@dataclass(frozen=True, slots=True)
class Ledger:
    rows: tuple[Transaction, ...]
    excluded: tuple[Transaction, ...]
    issues: tuple[Issue, ...]
    debit_increases: bool
    scope_confirmed: bool
    format: str = "csv-v1"
    columns: tuple[str, ...] = HEADERS
    sheet: str | None = None


class LedgerInputError(Exception):
    def __init__(self, code: str, message: str, remedy: str, source: str = "Ledger"):
        super().__init__(message)
        self.issue = Issue(code, message, remedy, source)


def read_ledger(
    path: Path,
    scope: Scope,
    *,
    debit_increases: bool,
    scope_confirmed: bool,
    sheet: str | None = None,
    columns: tuple[str, ...] | None = None,
    limits: InputLimits = InputLimits(),
) -> Ledger:
    rows = []
    excluded = []
    issues = []
    suffix = path.suffix.lower()
    selected_sheet = sheet
    mapping = HEADERS if columns is None else columns
    if not scope_confirmed:
        issues.append(
            Issue(
                "LEDGER_SCOPE",
                "The ledger account, currency and period have not been confirmed.",
                "Confirm the ledger belongs to this INR account and period, then rerun.",
                "Ledger",
            )
        )

    try:
        if suffix not in (".csv", ".xlsx"):
            raise LedgerInputError(
                "LEDGER_FORMAT",
                "This ledger format is unsupported.",
                "Export a UTF-8 CSV or XLSX.",
            )
        if not path.is_file():
            raise OSError("Expected a regular file")
        if path.stat().st_size > limits.max_input_bytes:
            raise LedgerInputError(
                "LEDGER_SIZE",
                f"The ledger exceeds {limits.max_input_bytes:,} bytes.",
                "Select a period-specific export.",
            )
        if (
            len(mapping) != len(HEADERS)
            or len(set(mapping)) != len(HEADERS)
            or not all(mapping)
        ):
            raise LedgerInputError(
                "LEDGER_HEADER",
                "The ledger mapping must identify five distinct columns.",
                "Map date, narration, reference, debit and credit.",
            )
        if suffix == ".csv" and sheet is not None:
            raise LedgerInputError(
                "LEDGER_SHEET",
                "A CSV has no worksheet.",
                "Remove the sheet selection or choose an XLSX.",
            )
        records = (
            _xlsx_records(path, sheet, limits.max_xlsx_unpacked_bytes)
            if suffix == ".xlsx"
            else _csv_records(path)
        )
        with closing(records):
            header_source, header, _ = next(records)
            selected_sheet = header_source.sheet
            if suffix == ".csv" and columns is None and tuple(header) != HEADERS:
                raise LedgerInputError(
                    "LEDGER_HEADER",
                    "The required CSV columns were missing or in a different order.",
                    "Use Date, Narration, Reference, Debit, Credit in order or supply a mapping.",
                    header_source.locator,
                )
            hints = tuple(
                name
                for name in ("Account", "Currency")
                if name in header and name not in mapping
            )
            positions = _column_positions(header, mapping + hints, header_source)
            for count, (source, values, types) in enumerate(records, start=1):
                if count > limits.max_ledger_rows:
                    raise LedgerInputError(
                        "LEDGER_SIZE",
                        f"The ledger exceeds {limits.max_ledger_rows:,} records.",
                        "Select a period-specific export.",
                        source.locator,
                    )
                if not values or (
                    suffix == ".xlsx" and all(value is None for value in values)
                ):
                    continue
                try:
                    if suffix == ".csv" and len(values) != len(header):
                        raise ValueError(
                            "Match the number of fields in the CSV header."
                        )
                    fields = tuple(
                        _cell_value(values, types, index) for index in positions
                    )
                    _check_scope_hints(scope, hints, fields[len(mapping) :], source)
                    values_for_row = fields[: len(mapping)]
                    if suffix == ".xlsx" and all(
                        value is None for value in values_for_row
                    ):
                        continue
                    transaction = _transaction(source, values_for_row, debit_increases)
                except LedgerInputError as error:
                    issues.append(error.issue)
                    continue
                except ValueError as error:
                    issues.append(
                        Issue(
                            "LEDGER_ROW",
                            "The ledger row is invalid.",
                            str(error),
                            source.locator,
                        )
                    )
                    continue
                (rows if scope.includes(transaction.day) else excluded).append(
                    transaction
                )
    except LedgerInputError as error:
        issues.append(error.issue)
    except (
        UnicodeError,
        csv.Error,
        BadZipFile,
        InvalidFileException,
        ParseError,
        KeyError,
        ValueError,
    ):
        issues.append(
            Issue(
                "LEDGER_FORMAT",
                "The ledger could not be decoded.",
                "Export a new UTF-8 CSV or values-only XLSX.",
                "Ledger",
            )
        )
    except OSError:
        issues.append(
            Issue(
                "LEDGER_READ",
                "The ledger could not be read.",
                "Check access to the ledger file.",
                "Ledger",
            )
        )
    ledger_format = {".csv": "csv-v1", ".xlsx": "xlsx-v1"}.get(suffix, "Unsupported")
    return Ledger(
        tuple(rows),
        tuple(excluded),
        tuple(issues),
        debit_increases,
        scope_confirmed,
        ledger_format,
        mapping,
        selected_sheet,
    )


def _csv_records(path: Path) -> Iterator[tuple[Source, tuple, tuple]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        records = csv.reader(stream, strict=True)
        yield Source(1), tuple(next(records, ())), ()
        row_number = records.line_num + 1
        for values in records:
            yield Source(row_number), tuple(values), ()
            row_number = records.line_num + 1


def _xlsx_records(
    path: Path, sheet: str | None, max_unpacked_bytes: int
) -> Iterator[tuple[Source, tuple, tuple]]:
    with ZipFile(path) as archive:
        if sum(item.file_size for item in archive.infolist()) > max_unpacked_bytes:
            raise LedgerInputError(
                "LEDGER_SIZE",
                "The expanded XLSX exceeds the input limit.",
                "Select a period-specific export.",
            )
    workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    with closing(workbook):
        names = [worksheet.title for worksheet in workbook.worksheets]
        if sheet is None and len(names) == 1:
            sheet = names[0]
        if sheet not in names:
            raise LedgerInputError(
                "LEDGER_SHEET",
                "Choose a worksheet in the XLSX.",
                "Specify the name of the ledger worksheet.",
            )
        worksheet = workbook[sheet]
        worksheet.reset_dimensions()
        cells_by_row = iter(worksheet.iter_rows(max_col=MAX_SHEET_COLUMNS))
        header = next(cells_by_row, ())
        yield Source(1, sheet=sheet), tuple(cell.value for cell in header), ()
        yield from (
            (
                Source(row, sheet=sheet),
                tuple(cell.value for cell in cells),
                tuple(cell.data_type for cell in cells),
            )
            for row, cells in enumerate(cells_by_row, start=2)
        )


def _column_positions(
    header: tuple, mapping: tuple[str, ...], source: Source
) -> tuple[int, ...]:
    if any(header.count(name) != 1 for name in mapping):
        raise LedgerInputError(
            "LEDGER_HEADER",
            "One or more ledger columns are missing or duplicated.",
            "Use the expected headers or provide five unique column names.",
            source.locator,
        )
    return tuple(header.index(name) for name in mapping)


def _cell_value(values: tuple, types: tuple, index: int):
    if types and types[index] in ("f", "e"):
        raise ValueError(
            f"Export a values-only copy. Column {index + 1} contains a formula or spreadsheet error."
        )
    return values[index]


def _check_scope_hints(
    scope: Scope, hints: tuple[str, ...], values: tuple, source: Source
) -> None:
    expected = {"Account": scope.account, "Currency": "INR"}
    if any(
        value not in (None, "") and str(value).strip() != expected[name]
        for name, value in zip(hints, values, strict=True)
    ):
        raise LedgerInputError(
            "LEDGER_SCOPE_CONFLICT",
            "Ledger account or currency disagrees with the job.",
            "Select the ledger for this INR account.",
            source.locator,
        )


def _text(value, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"Store {field} as text.")
    validate_workbook_text(value)
    return value


def _transaction(source: Source, values: tuple, debit_increases: bool) -> Transaction:
    raw_date, narration, reference, debit, credit = values
    if isinstance(raw_date, datetime) and raw_date.time() == time():
        day = raw_date.date()
    else:
        day = parse_date(_text(raw_date, "the date").strip())
    if type(debit) in (int, float):
        debit = str(debit)
    if type(credit) in (int, float):
        credit = str(credit)
    debit, credit = _text(debit, "the debit"), _text(credit, "the credit")
    return Transaction(
        source,
        day,
        _text(narration, "the narration"),
        _text(reference, "the reference"),
        debit,
        credit,
        signed_movement(debit.strip(), credit.strip(), debit_increases=debit_increases),
    )
