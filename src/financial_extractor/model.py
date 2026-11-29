from dataclasses import dataclass
from datetime import date
from re import fullmatch, search


@dataclass(frozen=True, slots=True)
class InputLimits:
    max_input_bytes: int = 10 * 1024 * 1024
    max_pdf_pages: int = 100
    max_ledger_rows: int = 50_000
    max_xlsx_unpacked_bytes: int = 100 * 1024 * 1024

    def __post_init__(self):
        if (
            min(
                self.max_input_bytes,
                self.max_pdf_pages,
                self.max_ledger_rows,
                self.max_xlsx_unpacked_bytes,
            )
            < 1
        ):
            raise ValueError("Input limits must be positive.")


@dataclass(frozen=True, slots=True)
class Scope:
    account: str
    start: date
    end: date

    def __post_init__(self):
        if not fullmatch(r"[A-Za-z0-9._-]{1,40}", self.account):
            raise ValueError(
                "Enter an account label of 1–40 letters, digits, dots, dashes or underscores."
            )
        if self.start > self.end:
            raise ValueError("The period start must be on or before the end.")

    def includes(self, day: date) -> bool:
        return self.start <= day <= self.end


@dataclass(frozen=True, slots=True)
class Source:
    row: int
    page: int | None = None
    bounds: tuple[float, float, float, float] | None = None
    last_row: int | None = None
    sheet: str | None = None

    @property
    def row_id(self) -> str:
        if self.sheet is not None:
            return f"L:XLSX:{self.sheet}:{self.row}"
        if self.page is None:
            return f"L:CSV:{self.row}"
        return f"B:{self.page}:{self.row}"

    @property
    def locator(self) -> str:
        if self.sheet is not None:
            return f"Sheet {self.sheet}, row {self.row}"
        if self.page is None:
            return f"CSV line {self.row}"
        if self.last_row is not None:
            return f"PDF page {self.page}, lines {self.row}–{self.last_row}"
        return f"PDF page {self.page}, line {self.row}"


@dataclass(frozen=True, slots=True)
class Issue:
    code: str
    message: str
    remedy: str
    source: str
    blocking: bool = True


@dataclass(frozen=True, slots=True)
class Transaction:
    source: Source
    day: date
    narration: str
    raw_reference: str
    debit: str
    credit: str
    paise: int
    balance: int | None = None

    @property
    def reference(self) -> str:
        return self.raw_reference.strip()


def parse_date(value: str) -> date:
    if not fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Use an ISO date (YYYY-MM-DD).")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("Use a valid calendar date.") from None


def parse_paise(value: str) -> int:
    if not fullmatch(r"-?[0-9]{1,13}(?:\.[0-9]{1,2})?", value):
        raise ValueError("Use an ungrouped amount with at most two decimal places.")
    whole, _, fraction = value.removeprefix("-").partition(".")
    amount = int(whole) * 100 + int(fraction.ljust(2, "0"))
    return -amount if value.startswith("-") else amount


def signed_movement(debit: str, credit: str, *, debit_increases: bool = False) -> int:
    if bool(debit) == bool(credit):
        raise ValueError("Fill exactly one of the debit and credit columns.")
    amount = parse_paise(debit or credit)
    if amount <= 0:
        raise ValueError("Enter a positive amount in the populated column.")
    return amount if bool(debit) == debit_increases else -amount


def format_inr(paise: int) -> str:
    rupees, remainder = divmod(abs(paise), 100)
    sign = "-" if paise < 0 else ""
    return f"{sign}{rupees}.{remainder:02d}"


def validate_workbook_text(value: str) -> None:
    if len(value) > 32767 or search(
        r"[\x00-\x08\x0B\x0C\x0E-\x1F\uD800-\uDFFF\uFFFE\uFFFF]", value
    ):
        raise ValueError(
            "Remove unsupported characters or use fewer than 32,768 characters."
        )
