from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfplumber.page import Page
from pdfplumber.utils import cluster_objects
from pdfplumber.utils.exceptions import MalformedPDFException, PdfminerException

from .model import (
    InputLimits,
    Issue,
    Scope,
    Source,
    Transaction,
    parse_date,
    parse_paise,
    signed_movement,
    validate_workbook_text,
)

STATEMENT_FORMAT = "pilot-demo-pdf-v1"
TITLE = "PILOT DEMO STATEMENT V1"
HEADERS = ("Date", "Narration", "Reference", "Debit", "Credit", "Balance")
COLUMN_EDGES = (0, 119, 259, 339, 409, 479, 612)


@dataclass(frozen=True, slots=True)
class Control:
    paise: int
    source: Source


@dataclass(frozen=True, slots=True)
class PrintedTotals:
    debit: int
    credit: int
    source: Source


@dataclass(frozen=True, slots=True)
class StatementPage:
    number: int
    text_lines: int
    rows: tuple[Transaction, ...] = ()
    start: Control | None = None
    closing: Control | None = None
    issues: tuple[Issue, ...] = ()
    unprocessed_lines: int = 0
    printed_totals: PrintedTotals | None = None


@dataclass(frozen=True, slots=True)
class Statement:
    pages: tuple[StatementPage, ...]
    issues: tuple[Issue, ...]

    @property
    def rows(self) -> tuple[Transaction, ...]:
        return tuple(row for page in self.pages for row in page.rows)


def read_statement(
    path: Path, scope: Scope, *, limits: InputLimits = InputLimits()
) -> Statement:
    pages = []
    if path.suffix.lower() != ".pdf":
        return _unreadable("PDF_FORMAT", "The statement file type is unsupported.")
    try:
        if not path.is_file():
            raise OSError("Expected a regular file")
        if path.stat().st_size > limits.max_input_bytes:
            return _unreadable(
                "PDF_SIZE", f"The statement exceeds {limits.max_input_bytes:,} bytes."
            )
        with pdfplumber.open(path) as pdf:
            if getattr(pdf.doc, "encryption", None) is not None:
                return _unreadable("PDF_ENCRYPTED", "The statement is encrypted.")
            total = len(pdf.pages)
            if not 1 <= total <= limits.max_pdf_pages:
                return _unreadable(
                    "PDF_SIZE",
                    f"A statement must contain between 1 and {limits.max_pdf_pages:,} pages.",
                )
            for page in pdf.pages:
                pages.append(_read_page(page, total, scope))
                page.close()
    except (PDFPasswordIncorrect, MalformedPDFException, PdfminerException) as error:
        if isinstance(error, PDFPasswordIncorrect) or isinstance(
            error.__context__, PDFPasswordIncorrect
        ):
            return _unreadable(
                "PDF_ENCRYPTED", "The statement is password-protected.", pages
            )
        return _unreadable("PDF_MALFORMED", "The PDF could not be decoded.", pages)
    except OSError:
        return _unreadable("PDF_READ", "The statement could not be read.", pages)

    issues = tuple(issue for page in pages for issue in page.issues)
    if not issues:
        issues = _check_balances(pages)
    return Statement(tuple(pages), issues)


def _unreadable(
    code: str, message: str, pages: Sequence[StatementPage] = ()
) -> Statement:
    return Statement(
        tuple(pages),
        (
            Issue(
                code,
                message,
                "Select a readable, unencrypted PDF for the supported layout.",
                "Statement",
            ),
        ),
    )


def _read_page(page: Page, total: int, scope: Scope) -> StatementPage:
    number = page.page_number
    page_source = f"PDF page {number}"
    if page.rotation or page.images or any(not char["upright"] for char in page.chars):
        issue = Issue(
            "PDF_LAYOUT",
            "The page contains images or rotated content.",
            "Use the digital demo layout.",
            page_source,
        )
        return StatementPage(number, 0, issues=(issue,))
    words = page.extract_words(x_tolerance=2, y_tolerance=2)
    lines = [
        sorted(line, key=lambda word: word["x0"])
        for line in cluster_objects(words, "top", tolerance=2)
    ]

    def page_issue(code: str, message: str, remedy: str) -> StatementPage:
        return StatementPage(
            number,
            len(lines),
            issues=(Issue(code, message, remedy, page_source),),
            unprocessed_lines=len(lines),
        )

    if not lines:
        return page_issue(
            "PDF_TEXT",
            "The page has no readable text.",
            "Use the original digital PDF.",
        )
    top = [" ".join(word["text"] for word in line) for line in lines[:4]]
    if len(lines) < 6 or top[0] != TITLE or _columns(lines[4]) != HEADERS:
        return page_issue(
            "PDF_LAYOUT",
            "The page headers or column positions are unsupported.",
            "Use the digital demo layout.",
        )
    if (
        top[1] != f"Account {scope.account} Currency INR"
        or top[2] != f"Period {scope.start} to {scope.end}"
    ):
        return page_issue(
            "PDF_SCOPE",
            "The statement account, currency or period disagrees with the job.",
            "Check the selected statement and scope.",
        )
    if top[3] != f"Page {number} of {total}":
        return page_issue(
            "PDF_PAGINATION",
            "The printed page count or order disagrees with the PDF.",
            "Obtain the original statement with all pages in order.",
        )

    rows = []
    issues = []
    start = closing = printed_totals = None
    for ordinal, line in enumerate(lines[5:], start=6):
        source = Source(
            ordinal,
            number,
            (
                min(word["x0"] for word in line),
                min(word["top"] for word in line),
                max(word["x1"] for word in line),
                max(word["bottom"] for word in line),
            ),
        )
        fields = _columns(line)
        try:
            if fields is None:
                raise ValueError(
                    "Check for text crossing the expected column boundaries."
                )
            day, narration, reference, debit, credit, balance = fields
            if ordinal == 6:
                start = _read_control(
                    fields, "Opening" if number == 1 else "Carry", source
                )
            elif number == total and ordinal == len(lines):
                closing = _read_control(fields, "Closing", source)
            elif number == total and ordinal == len(lines) - 1 and day == "Totals":
                printed_totals = _read_printed_totals(fields, source)
            elif not day and narration.startswith("> "):
                if any((reference, debit, credit, balance)):
                    raise ValueError(
                        "Keep amounts and references on the transaction line."
                    )
                if not rows:
                    raise ValueError(
                        "A narration continuation needs a transaction on the same page."
                    )
                rows[-1] = _append_narration(rows[-1], narration[2:], source)
            else:
                transaction_day = parse_date(day)
                if not scope.includes(transaction_day):
                    raise ValueError("Obtain the statement for the selected period.")
                validate_workbook_text(narration)
                validate_workbook_text(reference)
                rows.append(
                    Transaction(
                        source,
                        transaction_day,
                        narration,
                        reference,
                        debit,
                        credit,
                        signed_movement(debit, credit),
                        parse_paise(balance),
                    )
                )
        except ValueError as error:
            issues.append(
                Issue(
                    "PDF_LINE",
                    "The statement line could not be classified.",
                    str(error),
                    source.locator,
                )
            )
    unprocessed_lines = len(issues)
    if number == total and closing is None:
        issues.append(
            Issue(
                "PDF_CLOSING",
                "The closing balance could not be read.",
                "Obtain the complete statement.",
                page_source,
            )
        )
    return StatementPage(
        number,
        len(lines),
        tuple(rows),
        start,
        closing,
        tuple(issues),
        unprocessed_lines,
        printed_totals,
    )


def _append_narration(
    row: Transaction, continuation: str, source: Source
) -> Transaction:
    previous = row.source
    if (previous.last_row or previous.row) != source.row - 1:
        raise ValueError(
            "A narration continuation must immediately follow its transaction."
        )
    assert previous.bounds is not None and source.bounds is not None
    left, top, right, bottom = previous.bounds
    narration = f"{row.narration} {continuation}".strip()
    validate_workbook_text(narration)
    return replace(
        row,
        source=replace(
            previous,
            last_row=source.row,
            bounds=(
                min(left, source.bounds[0]),
                top,
                max(right, source.bounds[2]),
                max(bottom, source.bounds[3]),
            ),
        ),
        narration=narration,
    )


def _columns(line: list[dict]) -> tuple[str, ...] | None:
    fields: list[list[str]] = [[] for _ in HEADERS]
    for word in line:
        for index, (left, right) in enumerate(zip(COLUMN_EDGES, COLUMN_EDGES[1:])):
            if left <= word["x0"] < word["x1"] <= right:
                fields[index].append(word["text"])
                break
        else:
            return None
    return tuple(" ".join(field) for field in fields)


def _read_control(fields: tuple[str, ...], label: str, source: Source) -> Control:
    if fields[:-1] != (label, "", "", "", ""):
        raise ValueError(f"Check for the required {label.lower()} balance line.")
    return Control(parse_paise(fields[-1]), source)


def _read_printed_totals(fields: tuple[str, ...], source: Source) -> PrintedTotals:
    _, narration, reference, debit, credit, balance = fields
    if narration or reference or balance:
        raise ValueError("The totals line must contain only debit and credit totals.")
    debit_paise, credit_paise = parse_paise(debit), parse_paise(credit)
    if min(debit_paise, credit_paise) < 0:
        raise ValueError("Printed debit and credit totals must be nonnegative.")
    return PrintedTotals(debit_paise, credit_paise, source)


def _check_balances(pages: list[StatementPage]) -> tuple[Issue, ...]:
    opening = pages[0].start
    closing = pages[-1].closing
    assert opening is not None and closing is not None
    balance = opening.paise
    debit = credit = 0
    last_day = None
    issues = []
    remedy = (
        "Compare the printed controls and transactions with the original statement."
    )
    for page in pages:
        assert page.start is not None
        if page.start.paise != balance:
            issues.append(
                Issue(
                    "PDF_CARRY",
                    "The carry-forward balance is inconsistent.",
                    remedy,
                    page.start.source.locator,
                )
            )
        for row in page.rows:
            assert row.balance is not None
            if last_day is not None and row.day < last_day:
                issues.append(
                    Issue(
                        "PDF_ORDER",
                        "Transactions are out of date order.",
                        remedy,
                        row.source.locator,
                    )
                )
            if balance + row.paise != row.balance:
                issues.append(
                    Issue(
                        "PDF_RUNNING",
                        "The running balance does not agree with the movement.",
                        remedy,
                        row.source.locator,
                    )
                )
            balance = row.balance
            debit += max(-row.paise, 0)
            credit += max(row.paise, 0)
            last_day = row.day
    if opening.paise + credit - debit != closing.paise or balance != closing.paise:
        issues.append(
            Issue(
                "PDF_TOTAL",
                "Whole-period movements do not reconcile to closing.",
                remedy,
                closing.source.locator,
            )
        )
    printed = pages[-1].printed_totals
    if printed is not None and (debit, credit) != (printed.debit, printed.credit):
        issues.append(
            Issue(
                "PDF_PRINTED_TOTALS",
                "Extracted debit and credit totals disagree with the printed totals.",
                remedy,
                printed.source.locator,
            )
        )
    return tuple(issues)
