from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .ledger import Ledger, read_ledger
from .model import Issue, Scope, Transaction, format_inr
from .statement import Statement, read_statement

RULE_VERSION = "exact-reference-date-amount-v1"


@dataclass(frozen=True, slots=True)
class Pair:
    bank: Transaction
    ledger: Transaction


@dataclass(frozen=True, slots=True)
class OpenItem:
    row: Transaction
    status: str
    candidate_group: str | None
    review_flag: str | None


@dataclass(frozen=True, slots=True)
class Reconciliation:
    pairs: tuple[Pair, ...]
    open_items: tuple[OpenItem, ...]


@dataclass(frozen=True, slots=True)
class Job:
    scope: Scope
    statement: Statement
    ledger: Ledger
    reconciliation: Reconciliation | None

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
) -> Job:
    statement = read_statement(statement_path, scope)
    ledger = read_ledger(
        ledger_path,
        scope,
        debit_increases=debit_increases,
        scope_confirmed=ledger_scope_confirmed,
    )
    reconciliation = None
    if not any(issue.blocking for issue in statement.issues + ledger.issues):
        reconciliation = match_rows(statement.rows, ledger.rows)
    return Job(scope, statement, ledger, reconciliation)


def match_rows(
    bank: tuple[Transaction, ...], ledger: tuple[Transaction, ...]
) -> Reconciliation:
    bank_refs = Counter(row.reference for row in bank if row.reference)
    ledger_refs = Counter(row.reference for row in ledger if row.reference)
    unique_ledger_refs = {
        row.reference: row for row in ledger if ledger_refs[row.reference] == 1
    }
    pairs = []
    used_ledger = set()
    bank_open = []
    for row in bank:
        candidate = unique_ledger_refs.get(row.reference)
        if (
            bank_refs[row.reference] == 1
            and candidate is not None
            and row.day == candidate.day
            and row.paise == candidate.paise
        ):
            pairs.append(Pair(row, candidate))
            used_ledger.add(candidate.source.row_id)
        else:
            bank_open.append(row)
    ledger_open = [row for row in ledger if row.source.row_id not in used_ledger]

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
            open_items.append(OpenItem(row, status, group, flag))
    return Reconciliation(tuple(pairs), tuple(open_items))


def _duplicate_key(row: Transaction) -> tuple:
    return row.day, row.paise, row.reference, row.narration
