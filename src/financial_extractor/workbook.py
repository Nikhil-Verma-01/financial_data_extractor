import os
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from tempfile import NamedTemporaryFile

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from .ledger import HEADERS
from .model import Transaction, format_inr
from .reconcile import RULE_VERSION, Job
from .statement import STATEMENT_FORMAT


def save_workbook(job: Job, destination: Path, *, overwrite: bool = False) -> None:
    if destination.suffix.lower() != ".xlsx":
        raise ValueError("Choose an output path ending in .xlsx.")
    for source in job.input_paths:
        if destination.resolve() == source.resolve() or (
            destination.exists() and source.exists() and destination.samefile(source)
        ):
            raise ValueError("Choose a separate path for the output workbook.")
    workbook = _build_workbook(job)
    with NamedTemporaryFile(
        dir=destination.parent, suffix=".xlsx", delete=False
    ) as stream:
        temporary = Path(stream.name)
    try:
        workbook.save(temporary)
        if overwrite:
            os.replace(temporary, destination)
        else:
            os.link(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def _build_workbook(job: Job) -> Workbook:
    workbook = Workbook()
    summary = workbook.active
    summary.title = "Control summary"
    bank = job.statement.rows
    ledger = job.ledger.rows
    reconciliation = job.reconciliation
    blocked = reconciliation is None
    bank_matched = (
        tuple(pair.bank for pair in reconciliation.pairs) if reconciliation else ()
    )
    ledger_matched = (
        tuple(pair.ledger for pair in reconciliation.pairs) if reconciliation else ()
    )
    open_items = reconciliation.open_items if reconciliation else ()
    bank_open = tuple(
        item.row for item in open_items if item.row.source.page is not None
    )
    ledger_open = tuple(item.row for item in open_items if item.row.source.page is None)
    if reconciliation:
        if any(pair.bank.paise != pair.ledger.paise for pair in reconciliation.pairs):
            raise ValueError(
                "Workbook validation failed. A match contains different signed amounts."
            )
        _check_partition(bank, bank_matched, bank_open)
        _check_partition(ledger, ledger_matched, ledger_open)
    matched_ids = {row.source.row_id for row in bank_matched + ledger_matched}
    open_status = {item.row.source.row_id: item.status for item in open_items}

    def row_status(row: Transaction) -> str:
        if blocked:
            return "Unverified"
        if row.source.row_id in matched_ids:
            return "Matched"
        return open_status[row.source.row_id]

    close_status = (
        "Blocked"
        if blocked
        else ("Open differences" if open_items else "Fully matched")
    )
    summary_rows = [
        ("INCOMPLETE" if blocked else "Verified extraction",),
        ("Reconciliation", close_status),
        ("Account", job.scope.account),
        ("Currency", "INR"),
        ("Period start", job.scope.start.isoformat()),
        ("Period end", job.scope.end.isoformat()),
        ("Ledger scope confirmed", "Yes" if job.ledger.scope_confirmed else "No"),
        (
            "Ledger debit convention",
            "Increases cash" if job.ledger.debit_increases else "Decreases cash",
        ),
        ("Statement layout", STATEMENT_FORMAT),
        ("Ledger format", job.ledger.format),
        ("Ledger worksheet", job.ledger.sheet),
        (
            "Ledger mapping",
            *(
                f"{field} → {column}"
                for field, column in zip(HEADERS, job.ledger.columns)
            ),
        ),
        ("Match rule", RULE_VERSION),
        ("Ledger rows excluded by period", len(job.ledger.excluded)),
        (),
        (
            "Population",
            "Rows",
            "Debits (INR)",
            "Credits (INR)",
            "Net (INR)",
            "Net (paise)",
        ),
        _population("Statement extracted" if blocked else "Statement in scope", bank),
        _population("Ledger extracted" if blocked else "Ledger in scope", ledger),
    ]
    if reconciliation:
        summary_rows.extend(
            (
                _population("Statement matched", bank_matched),
                _population("Statement open", bank_open),
                _population("Ledger matched", ledger_matched),
                _population("Ledger open", ledger_open),
            )
        )
    if job.issues:
        first = job.issues[0]
        summary_rows.extend(
            (
                (),
                (
                    "First check failure",
                    first.code,
                    first.source,
                    first.message,
                    first.remedy,
                ),
            )
        )
    printed = job.statement.pages[-1].printed_totals if job.statement.pages else None
    if printed is not None:
        summary_rows.extend(
            (
                (
                    "Printed statement debits (INR)",
                    format_inr(printed.debit),
                    printed.source.locator,
                ),
                (
                    "Printed statement credits (INR)",
                    format_inr(printed.credit),
                    printed.source.locator,
                ),
            )
        )
    else:
        summary_rows.append(("Printed debit and credit totals", "Unavailable"))
    summary_rows.extend(
        (
            (),
            (
                "Page",
                "Text lines",
                "Transactions",
                "Unprocessed text lines",
                "Start balance (INR)",
                "Start source",
                "Closing balance (INR)",
                "Closing source",
            ),
        )
    )
    for page in job.statement.pages:
        summary_rows.append(
            (
                page.number,
                page.text_lines,
                len(page.rows),
                page.unprocessed_lines,
                format_inr(page.start.paise) if page.start else None,
                page.start.source.locator if page.start else None,
                format_inr(page.closing.paise) if page.closing else None,
                page.closing.source.locator if page.closing else None,
            )
        )
    _append_rows(summary, summary_rows)
    _style_header(summary, 1, "A42E2E" if blocked else "1C5B4F")

    row_headers = (
        "Row ID",
        "Source",
        "PDF bounds (x0, top, x1, bottom)",
        "Date",
        "Narration",
        "Raw reference",
        "Normalized reference",
        "Raw debit",
        "Raw credit",
        "Movement (INR)",
        "Movement (paise)",
        "Running balance (INR)",
        "Status",
    )
    _table(
        workbook,
        "Statement",
        row_headers,
        (_transaction(row, row_status(row)) for row in bank),
        blocked,
    )
    ledger_sheet_rows = (
        _transaction(
            row, "Out of period" if not job.scope.includes(row.day) else row_status(row)
        )
        for row in sorted(ledger + job.ledger.excluded, key=lambda row: row.source.row)
    )
    _table(workbook, "Ledger", row_headers, ledger_sheet_rows, blocked)

    _table(
        workbook,
        "Matches",
        (
            "Bank row",
            "Bank source",
            "Ledger row",
            "Ledger source",
            "Date",
            "Reference",
            "Movement (INR)",
            "Origin",
            "Reason",
            "Rule",
            "Reviewer note",
        ),
        (
            (
                pair.bank.source.row_id,
                pair.bank.source.locator,
                pair.ledger.source.row_id,
                pair.ledger.source.locator,
                pair.bank.day.isoformat(),
                pair.bank.reference,
                format_inr(pair.bank.paise),
                pair.origin,
                pair.reason,
                RULE_VERSION if pair.origin == "Automatic" else None,
                pair.note,
            )
            for pair in (reconciliation.pairs if reconciliation else ())
        ),
        blocked,
    )
    exceptions = [
        (
            issue.code,
            None,
            issue.source,
            None,
            None,
            None,
            issue.message,
            issue.remedy,
            None,
        )
        for issue in job.issues
    ]
    exceptions.extend(
        (
            item.status,
            item.row.source.row_id,
            item.row.source.locator,
            item.row.day.isoformat(),
            format_inr(item.row.paise),
            item.candidate_group,
            item.review_flag,
            None,
            item.note,
        )
        for item in open_items
    )
    exceptions.extend(
        (
            "Out of period",
            row.source.row_id,
            row.source.locator,
            row.day.isoformat(),
            format_inr(row.paise),
            None,
            "Excluded from in-scope totals",
            None,
            None,
        )
        for row in job.ledger.excluded
    )
    _table(
        workbook,
        "Exceptions",
        (
            "Status or check",
            "Row ID",
            "Source",
            "Date",
            "Movement (INR)",
            "Candidate group (same amount)",
            "Finding",
            "Remedy",
            "Reviewer note",
        ),
        exceptions,
        blocked,
    )
    if reconciliation and reconciliation.review_actions:
        sources = {row.source.row_id: row.source.locator for row in bank + ledger}
        history = [
            (
                "Original automatic match",
                pair.bank.source.row_id,
                pair.bank.source.locator,
                pair.ledger.source.row_id,
                pair.ledger.source.locator,
                pair.reason,
                None,
            )
            for pair in reconciliation.automatic_pairs
        ]
        history.extend(
            (
                "Original candidate",
                item.row.source.row_id,
                item.row.source.locator,
                None,
                None,
                f"{item.status}, {item.candidate_group}",
                None,
            )
            for item in reconciliation.initial_open_items
            if item.candidate_group is not None
        )
        history.extend(
            (
                action.action.capitalize(),
                action.row_id,
                sources[action.row_id],
                action.other_row_id,
                sources.get(action.other_row_id),
                None,
                action.note,
            )
            for action in reconciliation.review_actions
        )
        _table(
            workbook,
            "Review history",
            (
                "Action",
                "Row ID",
                "Source",
                "Counterpart row ID",
                "Counterpart source",
                "Evidence",
                "Reviewer note",
            ),
            history,
            False,
        )
    return workbook


def _totals(rows: tuple[Transaction, ...]) -> tuple[int, int, int]:
    debit = sum(-row.paise for row in rows if row.paise < 0)
    credit = sum(row.paise for row in rows if row.paise > 0)
    return debit, credit, credit - debit


def _population(label: str, rows: tuple[Transaction, ...]) -> tuple:
    debit, credit, net = _totals(rows)
    return label, len(rows), format_inr(debit), format_inr(credit), format_inr(net), net


def _check_partition(
    inputs: tuple[Transaction, ...],
    matched: tuple[Transaction, ...],
    opened: tuple[Transaction, ...],
) -> None:
    expected_ids = Counter(row.source.row_id for row in inputs)
    exported = matched + opened
    if (
        any(count != 1 for count in expected_ids.values())
        or expected_ids != Counter(row.source.row_id for row in exported)
        or _totals(inputs) != _totals(exported)
    ):
        raise ValueError(
            "Workbook validation failed. Reconciliation rows and totals do not cover the input."
        )


def _transaction(row: Transaction, status: str) -> tuple:
    return (
        row.source.row_id,
        row.source.locator,
        ", ".join(f"{value:.2f}" for value in row.source.bounds)
        if row.source.bounds
        else None,
        row.day.isoformat(),
        row.narration,
        row.raw_reference,
        row.reference,
        row.debit,
        row.credit,
        format_inr(row.paise),
        row.paise,
        format_inr(row.balance) if row.balance is not None else None,
        status,
    )


def _table(
    workbook: Workbook, name: str, headers: tuple, rows: Iterable[tuple], blocked: bool
) -> None:
    sheet = workbook.create_sheet(name)
    if blocked:
        sheet.append(("INCOMPLETE",))
        _style_header(sheet, 1, "A42E2E")
    _append_rows(sheet, [headers], minimum_row=int(blocked))
    header = sheet.max_row
    _append_rows(sheet, rows, minimum_row=header)
    _style_header(sheet, header, "1C5B4F")
    sheet.freeze_panes = f"A{header + 1}"
    sheet.auto_filter.ref = (
        f"A{header}:{get_column_letter(len(headers))}{sheet.max_row}"
    )


def _append_rows(
    sheet: Worksheet, rows: Iterable[tuple], *, minimum_row: int = 0
) -> None:
    for number, row in enumerate(rows, start=minimum_row + 1):
        for column, value in enumerate(row, start=1):
            # Excel preserves only 15 significant digits in numeric cells.
            if isinstance(value, int) and abs(value) >= 10**15:
                value = str(value)
            cell = sheet.cell(number, column, value)
            if isinstance(value, str):
                cell.data_type = "s"
            letter = cell.column_letter
            width = min(52, max(12, len(str(value)) + 2))
            sheet.column_dimensions[letter].width = max(
                sheet.column_dimensions[letter].width, width
            )


def _style_header(sheet: Worksheet, row: int, color: str) -> None:
    for cell in sheet[row]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill(fill_type="solid", fgColor=color)
