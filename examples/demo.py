import argparse
import csv
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen.canvas import Canvas

CSV_ROWS = (
    ("Date", "Narration", "Reference", "Debit", "Credit"),
    ("2026-10-02", "Client deposit", "00041", "30000.10", ""),
    ("2026-10-04", "Supplier payment A", "07002", "", "25000.00"),
    ("2026-10-05", "Supplier payment B", "07003", "", "25000.00"),
    ("2026-11-01", "Next period deposit", "08000", "42.00", ""),
)


def write_statement(
    path: Path,
    *,
    bad_balance: bool = False,
    omit_page: bool = False,
    unknown_line: bool = False,
) -> None:
    pdf = Canvas(str(path), pagesize=letter, invariant=1)
    pages = (
        (
            ("Opening", "", "", "", "", "10000.00"),
            ("2026-10-02", "Client deposit", "00041", "", "30000.10", "40000.10"),
            ("2026-10-04", "Supplier payment", "", "25000.00", "", "15000.10"),
        ),
        (
            ("Carry", "", "", "", "", "15000.10"),
            (
                "2026-10-05",
                "Service fee",
                "00999",
                "590.00",
                "",
                "14410.11" if bad_balance else "14410.10",
            ),
            ("Closing", "", "", "", "", "14410.10"),
        ),
    )
    for number, rows in enumerate(pages[:1] if omit_page else pages, start=1):
        pdf.setFont("Helvetica", 10)
        for y, text in (
            (750, "PILOT DEMO STATEMENT V1"),
            (732, "Account DEMO-001 Currency INR"),
            (714, "Period 2026-10-01 to 2026-10-31"),
            (696, f"Page {number} of 2"),
        ):
            pdf.drawString(40, y, text)
        columns = ("Date", "Narration", "Reference", "Debit", "Credit", "Balance")
        for index, row in enumerate((columns, *rows)):
            for x, content in zip((40, 125, 270, 350, 420, 490), row, strict=True):
                pdf.drawString(x, 665 - 20 * index, content)
        if unknown_line and number == 1:
            pdf.drawString(350, 570, "10.00")
        pdf.showPage()
    pdf.save()


def write_ledger(path: Path, rows: tuple[tuple[str, ...], ...] = CSV_ROWS) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate synthetic PDF and CSV inputs."
    )
    parser.add_argument("directory", type=Path, nargs="?", default=Path("demo-output"))
    directory = parser.parse_args().directory
    directory.mkdir(parents=True, exist_ok=True)
    write_statement(directory / "statement.pdf")
    write_statement(directory / "statement-bad-balance.pdf", bad_balance=True)
    write_ledger(directory / "ledger.csv")


if __name__ == "__main__":
    main()
