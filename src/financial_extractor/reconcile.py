from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from .ledger import Ledger, read_ledger
from .model import (
    InputLimits,
    Issue,
    Scope,
    Transaction,
    format_inr,
    validate_workbook_text,
)
from .statement import Statement, read_statement

RULE_VERSION = "exact-reference-date-amount-v1"


@dataclass(frozen=True, slots=True)
class Pair:
    bank: Transaction
    ledger: Transaction
    origin: Literal["Automatic", "Reviewer"] = "Automatic"
    note: str = ""

    @property
    def reason(self) -> str:
        if self.origin == "Automatic":
            return "Unique reference on each side, exact date and signed amount"
        date_evidence = (
            "exact date" if self.bank.day == self.ledger.day else "different dates"
        )
        reference_evidence = "reference unavailable"
        if self.bank.reference and self.ledger.reference:
            reference_evidence = (
                "same reference"
                if self.bank.reference == self.ledger.reference
                else "different references"
            )
        return f"Exact signed amount, {date_evidence}, {reference_evidence}"


@dataclass(frozen=True, slots=True)
class OpenItem:
    row: Transaction
    status: str
    candidate_group: str | None
    review_flag: str | None
    note: str = ""


@dataclass(frozen=True, slots=True)
class ReviewAction:
    action: Literal["accept", "unpair", "annotate"]
    row_id: str
    other_row_id: str | None = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class Reconciliation:
    pairs: tuple[Pair, ...]
    open_items: tuple[OpenItem, ...]
    automatic_pairs: tuple[Pair, ...]
    initial_open_items: tuple[OpenItem, ...]
    review_actions: tuple[ReviewAction, ...] = ()


@dataclass(frozen=True, slots=True)
class Job:
    scope: Scope
    statement: Statement
    ledger: Ledger
    reconciliation: Reconciliation | None
    input_paths: tuple[Path, ...] = ()

    @property
    def issues(self) -> tuple[Issue, ...]:
        return self.statement.issues + self.ledger.issues


def run_job(
    statement_path: Path,
    ledger_path: Path,
    scope: Scope,
    *,
    debit_increases: bool,
    ledger_scope_confirmed: bool,
    ledger_sheet: str | None = None,
    ledger_columns: tuple[str, ...] | None = None,
    limits: InputLimits = InputLimits(),
) -> Job:
    statement = read_statement(statement_path, scope, limits=limits)
    ledger = read_ledger(
        ledger_path,
        scope,
        debit_increases=debit_increases,
        scope_confirmed=ledger_scope_confirmed,
        sheet=ledger_sheet,
        columns=ledger_columns,
        limits=limits,
    )
    reconciliation = None
    if not any(issue.blocking for issue in statement.issues + ledger.issues):
        reconciliation = match_rows(statement.rows, ledger.rows)
    return Job(
        scope,
        statement,
        ledger,
        reconciliation,
        (statement_path.absolute(), ledger_path.absolute()),
    )


def match_rows(
    bank: tuple[Transaction, ...], ledger: tuple[Transaction, ...]
) -> Reconciliation:
    bank_refs = Counter(row.reference for row in bank if row.reference)
    ledger_refs = Counter(row.reference for row in ledger if row.reference)
    unique_ledger_refs = {
        row.reference: row for row in ledger if ledger_refs[row.reference] == 1
    }
    pairs = []
    for row in bank:
        candidate = unique_ledger_refs.get(row.reference)
        if (
            bank_refs[row.reference] == 1
            and candidate is not None
            and row.day == candidate.day
            and row.paise == candidate.paise
        ):
            pairs.append(Pair(row, candidate))
    automatic = tuple(pairs)
    open_items = _open_items(bank, ledger, automatic, {})
    return Reconciliation(automatic, open_items, automatic, open_items)


def apply_review(job: Job, actions: Iterable[ReviewAction]) -> Job:
    """Apply a batch atomically to the current in-memory job."""
    current = job.reconciliation
    if current is None:
        raise ValueError("Resolve the blocking checks before reviewing this job.")
    actions = tuple(actions)
    if not actions:
        return job
    bank = {row.source.row_id: row for row in job.statement.rows}
    ledger = {row.source.row_id: row for row in job.ledger.rows}
    pairs = {pair.bank.source.row_id: pair for pair in current.pairs}
    used_ledger = {pair.ledger.source.row_id for pair in pairs.values()}
    notes = {
        action.row_id: action.note
        for action in current.review_actions
        if action.action == "annotate"
    }

    for action in actions:
        validate_workbook_text(action.note)
        row_id, other_id = action.row_id, action.other_row_id
        if action.action == "annotate":
            if other_id is not None or (row_id not in bank and row_id not in ledger):
                raise ValueError("Annotate one in-scope row.")
            if row_id in pairs or row_id in used_ledger:
                raise ValueError("Only open rows can receive an exception note.")
            notes[row_id] = action.note
            continue
        if row_id not in bank or other_id not in ledger:
            raise ValueError(
                "Choose an in-scope statement row and an in-scope ledger row."
            )
        if action.action == "accept":
            if row_id in pairs or other_id in used_ledger:
                raise ValueError(
                    "Unpair a matched row before using it in another match."
                )
            if bank[row_id].paise != ledger[other_id].paise:
                raise ValueError(
                    "Reviewer matches require the same signed amount on both sides."
                )
            pairs[row_id] = Pair(
                bank[row_id], ledger[other_id], "Reviewer", action.note
            )
            used_ledger.add(other_id)
        elif action.action == "unpair":
            pair = pairs.get(row_id)
            if pair is None or pair.ledger.source.row_id != other_id:
                raise ValueError("Choose a currently matched pair to unpair.")
            del pairs[row_id]
            used_ledger.remove(other_id)
        else:
            raise ValueError("Choose accept, unpair or annotate.")

    reviewed_pairs = tuple(pairs[row_id] for row_id in bank if row_id in pairs)
    return replace(
        job,
        reconciliation=Reconciliation(
            reviewed_pairs,
            _open_items(
                tuple(bank.values()), tuple(ledger.values()), reviewed_pairs, notes
            ),
            current.automatic_pairs,
            current.initial_open_items,
            current.review_actions + actions,
        ),
    )


def _open_items(
    bank: tuple[Transaction, ...],
    ledger: tuple[Transaction, ...],
    pairs: tuple[Pair, ...],
    notes: dict[str, str],
) -> tuple[OpenItem, ...]:
    used_bank = {pair.bank.source.row_id for pair in pairs}
    used_ledger = {pair.ledger.source.row_id for pair in pairs}
    bank_open = [row for row in bank if row.source.row_id not in used_bank]
    ledger_open = [row for row in ledger if row.source.row_id not in used_ledger]
    bank_refs = Counter(row.reference for row in bank if row.reference)
    ledger_refs = Counter(row.reference for row in ledger if row.reference)
    bank_amounts = Counter(row.paise for row in bank_open)
    ledger_amounts = Counter(row.paise for row in ledger_open)
    open_items = []
    for rows, own, other, unmatched in (
        (bank_open, bank_amounts, ledger_amounts, "Bank only"),
        (ledger_open, ledger_amounts, bank_amounts, "Ledger only"),
    ):
        appearances = Counter(_duplicate_key(row) for row in rows)
        for row in rows:
            status = unmatched
            group = None
            if other[row.paise]:
                status = (
                    "Ambiguous"
                    if max(own[row.paise], other[row.paise]) > 1
                    else "Possible match"
                )
                group = f"INR {format_inr(row.paise)}"
            repeated = max(bank_refs[row.reference], ledger_refs[row.reference]) > 1
            flag = None
            if appearances[_duplicate_key(row)] > 1:
                flag = "Same-side duplicate candidate"
            elif repeated:
                flag = "Repeated reference"
            open_items.append(
                OpenItem(row, status, group, flag, notes.get(row.source.row_id, ""))
            )
    return tuple(open_items)


def _duplicate_key(row: Transaction) -> tuple:
    return row.day, row.paise, row.reference, row.narration
