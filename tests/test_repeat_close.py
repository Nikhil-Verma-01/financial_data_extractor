import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from financial_extractor.repeat_close import summarize_repeat_closes

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "repeat_closes.json"


class RepeatCloseTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.log = self.root / "close-log.json"
        self.sample = json.loads(EXAMPLE.read_text(encoding="utf-8"))

    def save_log(self, dataset="pilot"):
        self.sample["dataset"] = dataset
        self.log.write_text(json.dumps(self.sample), encoding="utf-8")

    def write_report(self, dataset: str, **overrides) -> Path:
        report = {
            "dataset": dataset,
            "statement_adapter": "pilot-demo-pdf-v1",
            "match_rule": "exact-reference-date-amount-v1",
            "checks": {
                "extraction_integrity": "pass",
                "automatic_match_accuracy": "pass",
                "known_diagnostics": "insufficient_evidence"
                if dataset == "pilot"
                else "pass",
                "active_time_target": "pass",
                "pilot_sample_minimum": "pass"
                if dataset == "pilot"
                else "insufficient_evidence",
            },
        }
        report.update(overrides)
        path = self.root / f"{dataset}-report.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        return path

    def test_synthetic_cli_rolls_up_realistic_examples_without_crediting_pilot_evidence(
        self,
    ):
        diagnostic = self.write_report("synthetic")
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "financial_extractor.repeat_close",
                str(EXAMPLE),
                "--diagnostic-report",
                str(diagnostic),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["dataset"], "synthetic")
        self.assertEqual(report["checks"]["paid_repeat_close"], "insufficient_evidence")
        self.assertEqual(report["checks"]["known_diagnostics"], "pass")
        self.assertEqual(report["review_readiness"], "evidence_pending")
        self.assertEqual(
            report["totals"],
            {
                "firms": 2,
                "firms_with_completed_repeat_usage": 2,
                "firms_with_second_close_paid_at_quote": 1,
                "closes": 4,
                "support_minutes": 87,
                "closes_with_recorded_support_cost": 3,
                "recorded_support_cost_paise": 62000,
            },
        )
        first, second = report["firms"]
        self.assertEqual(
            [close["period"] for close in first["closes"]], ["2026-09", "2026-10"]
        )
        self.assertEqual(first["second_close_status"], "paid_at_quote")
        self.assertEqual(second["second_close_status"], "payment_differs_from_quote")
        self.assertTrue(second["closes"][1]["over_allowance"])

    def test_paid_repeat_at_quote_and_benchmark_evidence_are_required_for_review(self):
        self.save_log()
        pilot, diagnostic = self.write_report("pilot"), self.write_report("synthetic")
        waiting = summarize_repeat_closes(self.log, pilot_report=pilot)
        self.assertEqual(waiting["checks"]["paid_repeat_close"], "pass")
        self.assertEqual(
            waiting["checks"]["known_diagnostics"], "insufficient_evidence"
        )
        self.assertEqual(waiting["review_readiness"], "evidence_pending")

        ready = summarize_repeat_closes(
            self.log, pilot_report=pilot, diagnostic_report=diagnostic
        )
        self.assertEqual(set(ready["checks"].values()), {"pass"})
        self.assertEqual(ready["review_readiness"], "ready_for_human_review")

        self.sample["closes"][0]["support_cost_paise"] = None
        self.save_log()
        unknown_cost = summarize_repeat_closes(
            self.log, pilot_report=pilot, diagnostic_report=diagnostic
        )
        self.assertEqual(
            unknown_cost["checks"]["paid_repeat_support_cost_recorded"],
            "insufficient_evidence",
        )
        self.assertEqual(unknown_cost["review_readiness"], "evidence_pending")

    def test_failed_controls_and_synthetic_regressions_hold_review(self):
        self.save_log()
        pilot = self.write_report("pilot")
        diagnostic = self.write_report("synthetic")
        report = json.loads(diagnostic.read_text(encoding="utf-8"))
        report["checks"]["known_diagnostics"] = "fail"
        report["checks"]["automatic_match_accuracy"] = "fail"
        diagnostic.write_text(json.dumps(report), encoding="utf-8")
        outcome = summarize_repeat_closes(
            self.log, pilot_report=pilot, diagnostic_report=diagnostic
        )
        self.assertEqual(outcome["checks"]["known_diagnostics"], "fail")
        self.assertEqual(outcome["checks"]["automatic_match_accuracy"], "fail")
        self.assertEqual(outcome["review_readiness"], "evidence_pending")

        mismatched = self.write_report("synthetic", match_rule="different-rule")
        with self.assertRaisesRegex(ValueError, "same adapter and match rule"):
            summarize_repeat_closes(
                self.log, pilot_report=pilot, diagnostic_report=mismatched
            )
        with self.assertRaisesRegex(ValueError, "pilot dataset"):
            summarize_repeat_closes(self.log, pilot_report=diagnostic)

    def test_paid_first_or_third_close_and_same_day_batch_do_not_prove_paid_second_close(
        self,
    ):
        second, first, *_ = self.sample["closes"]
        third = dict(
            second, period="2026-11", completed_on="2026-12-03", paid_on="2026-12-06"
        )
        first.update(quoted_paise=149900, paid_paise=149900, paid_on="2026-10-04")
        second.update(paid_paise=0, paid_on=None)
        self.sample["closes"] = [first]
        self.save_log()
        self.assertEqual(
            summarize_repeat_closes(self.log)["checks"]["paid_repeat_close"],
            "insufficient_evidence",
        )

        self.sample["closes"].extend((third, second))
        self.save_log()
        unpaid = summarize_repeat_closes(self.log)
        self.assertEqual(unpaid["checks"]["paid_repeat_close"], "fail")
        self.assertEqual(unpaid["firms"][0]["second_close_status"], "unpaid")

        first["completed_on"] = second["completed_on"]
        second.update(paid_paise=149900, paid_on="2026-11-04")
        self.save_log()
        batched = summarize_repeat_closes(self.log)
        self.assertEqual(
            batched["checks"]["paid_repeat_close"], "insufficient_evidence"
        )
        self.assertEqual(
            batched["firms"][0]["second_close_status"], "repeat_usage_unconfirmed"
        )

    def test_invalid_payments_and_duplicate_firm_period_are_rejected(self):
        second = self.sample["closes"][0]
        second["paid_on"] = None
        self.save_log()
        with self.assertRaisesRegex(ValueError, "payment date"):
            summarize_repeat_closes(self.log)

        second["paid_on"] = "2026-11-04"
        self.sample["closes"].append(dict(second))
        self.save_log()
        with self.assertRaisesRegex(ValueError, "only once"):
            summarize_repeat_closes(self.log)
