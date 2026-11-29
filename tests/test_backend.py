import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook, load_workbook

from examples.demo import write_ledger, write_pdf, write_statement
from financial_extractor.model import InputLimits, Scope
from financial_extractor.reconcile import ReviewAction, apply_review, run_job
from financial_extractor.workbook import save_workbook
from financial_extractor.worker import RunCancelled, RunTimedOut, run_isolated_job

SCOPE = Scope("DEMO-001", date(2026, 10, 1), date(2026, 10, 31))
JOB_OPTIONS = {"debit_increases": True, "ledger_scope_confirmed": True}
MAPPING = ("Posted", "Memo", "Txn", "Money in", "Money out")


class BackendTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.statement = self.root / "statement.pdf"
        self.ledger = self.root / "ledger.csv"
        self.output = self.root / "close.xlsx"
        write_statement(self.statement)
        write_ledger(self.ledger)

    def job(self, **options):
        return run_job(self.statement, self.ledger, SCOPE, **(JOB_OPTIONS | options))

    def workbook(self):
        workbook = load_workbook(self.output)
        self.addCleanup(workbook.close)
        return workbook

    def write_xlsx(self, *, debit=30000.10, account="DEMO-001", reference="00041"):
        self.ledger = self.root / "ledger.xlsx"
        workbook = Workbook()
        workbook.active.title = "Instructions"
        sheet = workbook.create_sheet("Bank movements")
        sheet.append(
            ("Account", "Money out", "Txn", "Posted", "Memo", "Money in", "Currency")
        )
        sheet.append(
            (account, None, reference, date(2026, 10, 2), "Deposit", debit, "INR")
        )
        sheet.append((None,))
        sheet.append(("DEMO-001", 25000, "07002", "2026-10-04", "Payment", None, "INR"))
        sheet.append(("DEMO-001", None, "08000", "2026-11-01", "Next month", 42, "INR"))
        workbook.save(self.ledger)
        workbook.close()

    def test_cli_maps_xlsx_sheet_and_preserves_source_row_and_reference(self):
        self.write_xlsx()
        result = subprocess.run(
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
                "--ledger-sheet",
                "Bank movements",
                "--ledger-columns",
                *MAPPING,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        workbook = self.workbook()
        self.assertEqual(workbook["Matches"]["C2"].value, "L:XLSX:Bank movements:2")
        self.assertEqual(workbook["Matches"]["D2"].value, "Sheet Bank movements, row 2")
        self.assertEqual(workbook["Matches"]["F2"].value, "00041")
        ledger = workbook["Ledger"]
        self.assertEqual(ledger["B3"].value, "Sheet Bank movements, row 4")
        self.assertEqual(ledger["K3"].value, -2500000)
        self.assertEqual(ledger["M4"].value, "Out of period")
        summary = {
            row[0]: row[1:] for row in workbook["Control summary"].values if row[0]
        }
        self.assertEqual(summary["Ledger worksheet"][0], "Bank movements")
        self.assertEqual(summary["Ledger mapping"][0], "Date → Posted")

    def test_xlsx_requires_sheet_and_blocks_formula_or_scope_conflict(self):
        self.write_xlsx()
        self.assertEqual(
            self.job(ledger_columns=MAPPING).issues[0].code, "LEDGER_SHEET"
        )
        options = {"ledger_sheet": "Bank movements", "ledger_columns": MAPPING}

        self.write_xlsx(debit="=30000.10")
        formula = self.job(**options)
        self.assertIsNone(formula.reconciliation)
        self.assertEqual(formula.issues[0].source, "Sheet Bank movements, row 2")
        self.assertIn("values-only", formula.issues[0].remedy)

        self.write_xlsx(account="OTHER-ACCOUNT")
        conflict = self.job(**options)
        self.assertIsNone(conflict.reconciliation)
        self.assertEqual(conflict.issues[0].code, "LEDGER_SCOPE_CONFLICT")

        self.write_xlsx(reference=41)
        numeric_reference = self.job(**options)
        self.assertIsNone(numeric_reference.reconciliation)
        self.assertIn("reference as text", numeric_reference.issues[0].remedy)

    def test_explicit_csv_mapping_reuses_scope_and_amount_checks(self):
        write_ledger(
            self.ledger,
            (
                ("Memo", "Out", "Ref", "Posted", "In", "Account", "Currency"),
                ("Deposit", "", "00041", "2026-10-02", "30000.10", "DEMO-001", "INR"),
                ("Payment", "25000.00", "A", "2026-10-04", "", "DEMO-001", "USD"),
            ),
        )
        self.assertEqual(self.job().issues[0].code, "LEDGER_HEADER")
        mapped = self.job(ledger_columns=("Posted", "Memo", "Ref", "In", "Out"))
        self.assertEqual(mapped.ledger.rows[0].source.locator, "CSV line 2")
        self.assertEqual(mapped.ledger.rows[0].paise, 3000010)
        self.assertEqual(mapped.issues[0].code, "LEDGER_SCOPE_CONFLICT")
        self.assertIsNone(mapped.reconciliation)

    def test_review_accepts_unpairs_and_annotates_with_audit_evidence(self):
        imported = self.job()
        reviewed = apply_review(
            imported,
            (
                ReviewAction("unpair", "B:1:7", "L:CSV:2", "Recheck the deposit"),
                ReviewAction("accept", "B:1:8", "L:CSV:3", "Invoice 103 confirmed"),
                ReviewAction("annotate", "B:2:7", note="=Check bank fee"),
            ),
        )
        self.assertEqual(imported.reconciliation.pairs[0].origin, "Automatic")
        self.assertEqual(reviewed.reconciliation.pairs[0].origin, "Reviewer")
        self.assertEqual(
            reviewed.reconciliation.automatic_pairs, imported.reconciliation.pairs
        )

        save_workbook(reviewed, self.output)
        workbook = self.workbook()
        self.assertEqual(workbook["Matches"]["A2"].value, "B:1:8")
        self.assertEqual(workbook["Matches"]["H2"].value, "Reviewer")
        self.assertEqual(workbook["Matches"]["K2"].value, "Invoice 103 confirmed")
        exceptions = {
            row[1].value: row[-1] for row in workbook["Exceptions"].iter_rows()
        }
        self.assertEqual(exceptions["B:2:7"].value, "=Check bank fee")
        self.assertEqual(exceptions["B:2:7"].data_type, "s")
        history = list(workbook["Review history"].values)
        self.assertEqual(
            [row[0] for row in history[1:]],
            [
                "Original automatic match",
                "Original candidate",
                "Original candidate",
                "Original candidate",
                "Unpair",
                "Accept",
                "Annotate",
            ],
        )
        self.assertEqual(
            {row[1] for row in history[2:5]}, {"B:1:8", "L:CSV:3", "L:CSV:4"}
        )
        self.assertEqual(
            history[1][1:5], ("B:1:7", "PDF page 1, line 7", "L:CSV:2", "CSV line 2")
        )

        reopened = apply_review(reviewed, (ReviewAction("unpair", "B:1:8", "L:CSV:3"),))
        self.assertEqual(reopened.reconciliation.pairs, ())
        prior_candidate = next(
            item
            for item in reopened.reconciliation.open_items
            if item.row.source.row_id == "B:1:8"
        )
        self.assertEqual(prior_candidate.status, "Ambiguous")
        self.assertEqual(len(reopened.reconciliation.review_actions), 4)
        self.assertEqual(self.job().reconciliation.review_actions, ())

    def test_invalid_review_batch_keeps_original_job_and_rejects_out_of_scope(self):
        job = self.job()
        for action, message in (
            (ReviewAction("accept", "B:1:8", "L:CSV:4"), "Unpair"),
            (ReviewAction("annotate", "L:CSV:5", note="Outside period"), "in-scope"),
            (ReviewAction("accept", "B:2:7", "L:CSV:4"), "same signed amount"),
        ):
            with self.subTest(action=action):
                with self.assertRaisesRegex(ValueError, message):
                    apply_review(
                        job, (ReviewAction("accept", "B:1:8", "L:CSV:3"), action)
                    )
                self.assertEqual(len(job.reconciliation.pairs), 1)
                self.assertEqual(job.reconciliation.review_actions, ())
        write_statement(self.statement, bad_balance=True)
        with self.assertRaisesRegex(ValueError, "blocking checks"):
            apply_review(
                self.job(), (ReviewAction("annotate", "B:2:7", note="Review"),)
            )

    def test_export_refuses_to_replace_original_xlsx_even_with_overwrite(self):
        self.write_xlsx()
        job = self.job(ledger_sheet="Bank movements", ledger_columns=MAPPING)
        original = self.ledger.read_bytes()
        with self.assertRaisesRegex(ValueError, "separate path"):
            save_workbook(job, self.ledger, overwrite=True)
        self.assertEqual(self.ledger.read_bytes(), original)

    def test_reviewer_cannot_reuse_ledger_row_for_two_statement_rows(self):
        write_pdf(
            self.statement,
            (
                (
                    ("Opening", "", "", "", "", "50000.00"),
                    ("2026-10-04", "Payment A", "", "25000.00", "", "25000.00"),
                    ("2026-10-05", "Payment B", "", "25000.00", "", "0.00"),
                    ("Closing", "", "", "", "", "0.00"),
                ),
            ),
        )
        job = self.job()
        reviewed = apply_review(job, (ReviewAction("accept", "B:1:7", "L:CSV:3"),))
        with self.assertRaisesRegex(ValueError, "Unpair"):
            apply_review(reviewed, (ReviewAction("accept", "B:1:8", "L:CSV:3"),))
        self.assertEqual(len(reviewed.reconciliation.pairs), 1)

    def test_worker_bounds_cancel_and_timeout_then_can_retry(self):
        options = (self.statement, self.ledger, SCOPE)
        issues = run_isolated_job(
            *options,
            limits=InputLimits(max_pdf_pages=1, max_ledger_rows=1),
            **JOB_OPTIONS,
        ).issues
        self.assertEqual([issue.code for issue in issues], ["PDF_SIZE", "LEDGER_SIZE"])
        with self.assertRaises(RunTimedOut):
            run_isolated_job(*options, timeout_seconds=0.001, **JOB_OPTIONS)

        polls = iter((False, True))
        with self.assertRaises(RunCancelled):
            run_isolated_job(*options, cancelled=lambda: next(polls), **JOB_OPTIONS)
        self.assertFalse(self.output.exists())
        self.assertEqual(
            len(run_isolated_job(*options, **JOB_OPTIONS).reconciliation.pairs), 1
        )

    def test_empty_and_malformed_xlsx_receive_diagnostics(self):
        self.ledger = self.root / "empty.xlsx"
        workbook = Workbook()
        workbook.save(self.ledger)
        workbook.close()
        self.assertEqual(self.job().issues[0].code, "LEDGER_HEADER")
        self.assertEqual(
            self.job(limits=InputLimits(max_xlsx_unpacked_bytes=1)).issues[0].code,
            "LEDGER_SIZE",
        )
        self.ledger.write_bytes(b"Invalid XLSX")
        self.assertEqual(self.job().issues[0].code, "LEDGER_FORMAT")
