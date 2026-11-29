import errno
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import load_workbook

from examples.demo import CSV_ROWS, write_ledger, write_pdf, write_statement
from financial_extractor.model import Scope, parse_paise, signed_movement
from financial_extractor.reconcile import run_job
from financial_extractor.workbook import save_workbook

SCOPE = Scope("DEMO-001", date(2026, 10, 1), date(2026, 10, 31))


class PipelineTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.statement = self.directory / "statement.pdf"
        self.ledger = self.directory / "ledger.csv"
        self.output = self.directory / "close.xlsx"
        write_statement(self.statement)
        write_ledger(self.ledger)

    def job(self, *, confirmed=True, debit_increases=True):
        return run_job(
            self.statement,
            self.ledger,
            SCOPE,
            debit_increases=debit_increases,
            ledger_scope_confirmed=confirmed,
        )

    def cli(self, *options):
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "financial_extractor.cli",
                str(self.statement),
                str(self.ledger),
                str(self.output),
                "--account",
                SCOPE.account,
                "--start",
                str(SCOPE.start),
                "--end",
                str(SCOPE.end),
                "--ledger-debit",
                "increases-cash",
                "--confirm-ledger-scope",
                *options,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def open_workbook(self):
        workbook = load_workbook(self.output)
        self.addCleanup(workbook.close)
        return workbook

    def test_cli_exports_totals_sources_and_ambiguous_candidates(self):
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        workbook = self.open_workbook()
        self.assertEqual(
            workbook.sheetnames,
            ["Control summary", "Statement", "Ledger", "Matches", "Exceptions"],
        )
        summary = {
            row[0]: row[1:]
            for row in workbook["Control summary"].values
            if row[0] is not None
        }
        self.assertIn("Verified extraction", summary)
        self.assertEqual(summary["Reconciliation"][0], "Open differences")
        self.assertEqual(
            summary["Statement in scope"][:5],
            (3, "25590.00", "30000.10", "4410.10", 441010),
        )
        self.assertEqual(
            summary["Ledger in scope"][:5],
            (3, "50000.00", "30000.10", "-19999.90", -1999990),
        )
        self.assertEqual(
            summary["Statement matched"][:5],
            (1, "0.00", "30000.10", "30000.10", 3000010),
        )
        self.assertEqual(
            summary["Statement open"][:5],
            (2, "25590.00", "0.00", "-25590.00", -2559000),
        )
        self.assertEqual(
            summary["Ledger open"][:5], (2, "50000.00", "0.00", "-50000.00", -5000000)
        )
        self.assertEqual(summary["Ledger rows excluded by period"][0], 1)
        self.assertEqual(
            summary["Printed statement debits (INR)"][:2],
            ("25590.00", "PDF page 2, line 8"),
        )
        self.assertEqual(
            summary["Printed statement credits (INR)"][:2],
            ("30000.10", "PDF page 2, line 8"),
        )
        self.assertEqual(summary[1][:3], (9, 2, 0))

        header, match = workbook["Matches"].values
        self.assertEqual(
            match[:7],
            (
                "B:1:7",
                "PDF page 1, line 7",
                "L:CSV:2",
                "CSV line 2",
                "2026-10-02",
                "00041",
                "30000.10",
            ),
        )
        self.assertEqual(header[:2], ("Bank row", "Bank source"))
        _, *statement = workbook["Statement"].values
        self.assertEqual(
            [(row[0], row[3], row[5], row[10], row[11]) for row in statement],
            [
                ("B:1:7", "2026-10-02", "00041", 3000010, "40000.10"),
                ("B:1:8", "2026-10-04", None, -2500000, "15000.10"),
                ("B:2:7", "2026-10-05", "00999", -59000, "14410.10"),
            ],
        )
        self.assertTrue(all(len(row[2].split(", ")) == 4 for row in statement))
        self.assertEqual(statement[1][1], "PDF page 1, lines 8–9")
        self.assertEqual(statement[1][4], "Supplier payment Invoice 103")
        _, top, _, bottom = map(float, statement[1][2].split(", "))
        self.assertGreater(bottom - top, 20)
        exceptions = {row[1]: row for row in workbook["Exceptions"].values if row[1]}
        for row_id in ("B:1:8", "L:CSV:3", "L:CSV:4"):
            self.assertEqual(exceptions[row_id][0], "Ambiguous")
            self.assertEqual(exceptions[row_id][5], "INR -25000.00")
        self.assertEqual(exceptions["B:2:7"][0], "Bank only")
        self.assertEqual(exceptions["L:CSV:5"][0], "Out of period")

    def test_bad_balance_produces_diagnostic_with_no_matches(self):
        write_statement(self.statement, bad_balance=True)
        result = self.cli()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("PDF_RUNNING", result.stderr)
        workbook = self.open_workbook()
        self.assertTrue(all(sheet["A1"].value == "INCOMPLETE" for sheet in workbook))
        self.assertEqual(workbook["Matches"].max_row, 2)
        self.assertEqual(workbook["Exceptions"]["A3"].value, "PDF_RUNNING")
        self.assertEqual(workbook["Exceptions"]["C3"].value, "PDF page 2, line 7")

    def test_missing_page_and_unknown_amount_block_reconciliation(self):
        for options, code in (
            ({"omit_page": True}, "PDF_PAGINATION"),
            ({"unknown_line": True}, "PDF_LINE"),
        ):
            with self.subTest(code=code):
                write_statement(self.statement, **options)
                job = self.job()
                self.assertIsNone(job.reconciliation)
                self.assertIn(code, {issue.code for issue in job.issues})

    def test_printed_totals_detect_offsetting_omissions(self):
        opening = ("Opening", "", "", "", "", "100.00")
        withdrawal = ("2026-10-02", "Withdrawal", "", "10.00", "", "90.00")
        reversal = ("2026-10-03", "Reversal", "", "", "10.00", "100.00")
        totals = ("Totals", "", "", "10.00", "10.00", "")
        closing = ("Closing", "", "", "", "", "100.00")
        write_pdf(self.statement, ((opening, withdrawal, reversal, totals, closing),))
        self.assertIsNotNone(self.job().reconciliation)

        write_pdf(self.statement, ((opening, totals, closing),))
        result = self.cli()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("INCOMPLETE [PDF_PRINTED_TOTALS]", result.stderr)
        workbook = self.open_workbook()
        self.assertEqual(workbook["Matches"].max_row, 2)
        self.assertEqual(workbook["Exceptions"]["C3"].value, "PDF page 1, line 7")

    def test_repeated_debits_and_reversal_preserve_negative_balances(self):
        opening = ("Opening", "", "", "", "", "-1.00")
        first = ("2026-10-02", "Payment", "00041", "5.00", "", "-6.00")
        second = (*first[:-1], "-11.00")
        reversal = ("2026-10-03", "Reversal", "00042", "", "10.00", "-1.00")
        closing = ("Closing", "", "", "", "", "-1.00")
        write_pdf(self.statement, ((opening, first, second, reversal, closing),))
        write_ledger(
            self.ledger,
            (CSV_ROWS[0], ("2026-10-02", "Payment", "00041", "", "5.00")),
        )
        job = self.job()
        self.assertIsNotNone(job.reconciliation)
        self.assertEqual(
            [(row.paise, row.balance) for row in job.statement.rows],
            [(-500, -600), (-500, -1100), (1000, -100)],
        )
        self.assertEqual(job.reconciliation.pairs, ())
        self.assertEqual(
            [
                item.row.source.row_id
                for item in job.reconciliation.open_items
                if item.review_flag == "Same-side duplicate candidate"
            ],
            ["B:1:7", "B:1:8"],
        )

    def test_continuations_cannot_hide_monetary_lines_or_cross_pages(self):
        opening = ("Opening", "", "", "", "", "10.00")
        deposit = ("2026-10-01", "Deposit", "", "", "10.00", "20.00")
        carry = ("Carry", "", "", "", "", "20.00")
        closing = ("Closing", "", "", "", "", "20.00")
        for pages, source in (
            (
                ((opening, deposit, ("", "> Note", "", "1.00", "", ""), closing),),
                "PDF page 1, line 8",
            ),
            (
                (
                    (opening, deposit),
                    (carry, ("", "> Orphan", "", "", "", ""), closing),
                ),
                "PDF page 2, line 7",
            ),
        ):
            with self.subTest(source=source):
                write_pdf(self.statement, pages)
                job = self.job()
                self.assertIsNone(job.reconciliation)
                self.assertEqual(
                    [(issue.code, issue.source) for issue in job.issues],
                    [("PDF_LINE", source)],
                )
                self.assertEqual(
                    sum(page.unprocessed_lines for page in job.statement.pages), 1
                )
                self.assertEqual(job.statement.rows[0].narration, "Deposit")

    def test_page_headers_blank_pages_and_carry_are_checked(self):
        opening = ("Opening", "", "", "", "", "20.00")
        closing = ("Closing", "", "", "", "", "20.00")
        wrong_carry = ("Carry", "", "", "", "", "20.01")
        for pages, options, code in (
            (
                ((opening, closing),),
                {
                    "headers": (
                        "Date",
                        "Narration",
                        "Reference",
                        "Credit",
                        "Debit",
                        "Balance",
                    )
                },
                "PDF_LAYOUT",
            ),
            (((opening,), None), {}, "PDF_TEXT"),
            (((opening,), (wrong_carry, closing)), {}, "PDF_CARRY"),
        ):
            with self.subTest(code=code):
                write_pdf(self.statement, pages, **options)
                job = self.job()
                self.assertIsNone(job.reconciliation)
                self.assertEqual([issue.code for issue in job.issues], [code])

    def test_ledger_confirmation_and_debit_convention(self):
        job = self.job(confirmed=False)
        self.assertEqual(job.issues[0].code, "LEDGER_SCOPE")
        self.assertIsNone(job.reconciliation)
        reversed_columns = tuple((*row[:3], row[4], row[3]) for row in CSV_ROWS[1:])
        write_ledger(self.ledger, (CSV_ROWS[0], *reversed_columns))
        job = self.job(debit_increases=False)
        self.assertEqual(
            [row.paise for row in job.ledger.rows], [3000010, -2500000, -2500000]
        )
        self.assertEqual(len(job.reconciliation.pairs), 1)

    def test_shuffled_ledger_preserves_pair_and_duplicate_rows_stay_open(self):
        header, first, *rest = CSV_ROWS
        original = self.job().reconciliation.pairs[0]
        write_ledger(self.ledger, (header, *reversed(rest), first))
        shuffled = self.job().reconciliation.pairs[0]
        self.assertEqual(original.bank, shuffled.bank)
        self.assertEqual(original.ledger.raw_reference, shuffled.ledger.raw_reference)
        self.assertNotEqual(original.ledger.source.row, shuffled.ledger.source.row)

        write_ledger(self.ledger, (header, first, first, *rest))
        reconciliation = self.job().reconciliation
        self.assertEqual(reconciliation.pairs, ())
        duplicates = [
            item
            for item in reconciliation.open_items
            if item.review_flag == "Same-side duplicate candidate"
        ]
        self.assertEqual(
            [item.row.source.row_id for item in duplicates], ["L:CSV:2", "L:CSV:3"]
        )

    def test_literal_spreadsheet_text_and_physical_csv_lines(self):
        header, first, second, *rest = CSV_ROWS
        write_ledger(
            self.ledger,
            (
                header,
                (first[0], "=2+2", *first[2:]),
                (second[0], "Line one\nLine two", *second[2:]),
                *rest,
            ),
        )
        save_workbook(self.job(), self.output)
        sheet = self.open_workbook()["Ledger"]
        self.assertEqual(sheet["E2"].value, "=2+2")
        self.assertEqual(sheet["E2"].data_type, "s")
        self.assertEqual(sheet["F2"].value, "00041")
        self.assertEqual(sheet["B3"].value, "CSV line 3")
        self.assertEqual(sheet["B4"].value, "CSV line 5")

    def test_export_failure_preserves_workbook_and_allows_retry(self):
        self.output.write_bytes(b"existing file")
        no_overwrite = self.cli()
        self.assertEqual(no_overwrite.returncode, 1)
        self.assertEqual(self.output.read_bytes(), b"existing file")
        job = self.job()

        def fail_after_partial_write(path):
            path.write_bytes(b"partial file")
            raise OSError(errno.ENOSPC, "Disk full")

        with patch(
            "financial_extractor.workbook.Workbook.save",
            side_effect=fail_after_partial_write,
        ):
            with self.assertRaises(OSError):
                save_workbook(job, self.output, overwrite=True)
        self.assertEqual(self.output.read_bytes(), b"existing file")
        self.assertEqual(list(self.directory.glob("*.xlsx")), [self.output])
        save_workbook(job, self.output, overwrite=True)
        self.assertEqual(
            self.open_workbook()["Control summary"]["A1"].value, "Verified extraction"
        )

    def test_paise_is_exact_for_negative_amounts_and_reversals(self):
        self.assertEqual(parse_paise("-0.01"), -1)
        self.assertEqual(parse_paise("-9999999999999.99"), -999999999999999)
        self.assertEqual(
            signed_movement("590.01", "") + signed_movement("", "590.01"), 0
        )
        for value in ("0.001", "5e3", "", "1,000"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_paise(value)


if __name__ == "__main__":
    unittest.main()
