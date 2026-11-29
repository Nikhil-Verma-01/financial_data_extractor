import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.benchmark_demo import write_benchmark_demo
from financial_extractor.benchmark import run_benchmark


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        write_benchmark_demo(self.root)
        self.manifest = self.root / "manifest.json"
        self.observations = self.root / "observations.json"
        self.labels = json.loads(self.manifest.read_text(encoding="utf-8"))

    def save_labels(self):
        self.manifest.write_text(json.dumps(self.labels), encoding="utf-8")

    def cli(self, *options):
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "financial_extractor.benchmark",
                str(self.manifest),
                *options,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_synthetic_cli_reports_accuracy_coverage_time_and_separate_controls(self):
        process = self.cli("--observations", str(self.observations))
        self.assertEqual(process.returncode, 0, process.stderr)
        report = json.loads(process.stdout)
        self.assertEqual(report["dataset"], "synthetic")
        self.assertEqual(report["population"]["statement_pages_seen"], 2)
        self.assertEqual(report["population"]["blocked_cases"], 1)
        self.assertEqual(
            report["verified_statement_rows"]["exact_agreement"],
            {"count": 3, "total": 3, "rate": 1},
        )
        self.assertEqual(report["verified_ledger_rows"]["extracted"], 3)
        self.assertEqual(
            report["incorrect_automatic_pairs"], {"count": 0, "total": 1, "rate": 0}
        )
        self.assertEqual(
            report["eligible_pair_coverage"], {"count": 1, "total": 2, "rate": 0.5}
        )
        self.assertEqual(report["timing"]["median_review_seconds"], 120)
        self.assertEqual(report["timing"]["total_rework_seconds"], 30)
        self.assertEqual(report["timing"]["total_support_seconds"], 60)
        self.assertEqual(report["timing"]["total_interventions"], 1)
        self.assertAlmostEqual(report["timing"]["active_time_reduction"], 0.6)
        self.assertEqual(
            report["checks"]["pilot_sample_minimum"], "insufficient_evidence"
        )

        case = report["labelled_cases"][0]
        self.assertEqual(case["excluded_ledger_rows"], 1)
        self.assertEqual(
            case["automatic_pairs"],
            [
                {
                    "statement": {"page": 1, "row": 7},
                    "ledger": {"row": 2},
                    "labelled": True,
                }
            ],
        )
        self.assertEqual(
            case["missed_pairs"],
            [{"statement": {"page": 1, "row": 8}, "ledger": {"row": 3}}],
        )
        negative = report["diagnostic_cases"][0]
        self.assertTrue(negative["control_passed"])
        self.assertEqual(negative["status"], "blocked")
        for sensitive in (
            "DEMO-001",
            "00041",
            "statement.pdf",
            "ledger.csv",
            "2026-10-02",
            "3000010",
        ):
            self.assertNotIn(sensitive, process.stdout)

    def test_incorrect_matches_missing_rows_and_field_mismatches_fail_checks(self):
        labels = self.labels["cases"][0]["expected"]
        labels["pairs"].pop(0)
        labels["statement"]["B:1:7"]["balance_paise"] += 1
        labels["statement"]["B:2:12"] = labels["statement"].pop("B:2:7")
        self.save_labels()
        process = self.cli()
        self.assertEqual(process.returncode, 2, process.stderr)
        report = json.loads(process.stdout)
        self.assertEqual(report["checks"]["extraction_integrity"], "fail")
        self.assertEqual(report["checks"]["automatic_match_accuracy"], "fail")
        self.assertEqual(
            report["incorrect_automatic_pairs"], {"count": 1, "total": 1, "rate": 1}
        )
        rows = report["labelled_cases"][0]["statement_rows"]
        self.assertEqual(rows["missing"], [{"page": 2, "row": 12}])
        self.assertEqual(rows["unexpected"], [{"page": 2, "row": 7}])
        self.assertEqual(
            rows["mismatches"],
            [{"location": {"page": 1, "row": 7}, "fields": ["balance_paise"]}],
        )
        self.assertEqual(
            report["verified_statement_rows"]["field_agreement"]["balance_paise"][
                "count"
            ],
            1,
        )

    def test_bad_control_marked_verified_is_a_regression(self):
        good, bad = self.labels["cases"]
        bad["statement"] = good["statement"]
        self.save_labels()
        process = self.cli()
        self.assertEqual(process.returncode, 2)
        report = json.loads(process.stdout)
        control = report["diagnostic_cases"][0]
        self.assertFalse(control["control_passed"])
        self.assertEqual(control["unexpected_automatic_pair_count"], 1)
        self.assertEqual(report["incorrect_automatic_pairs"]["total"], 1)
        self.assertEqual(report["checks"]["known_diagnostics"], "fail")

    def test_changed_input_refuses_to_run_against_stale_labels(self):
        with (self.root / "ledger.csv").open("a", encoding="utf-8") as stream:
            stream.write("\n")
        process = self.cli()
        self.assertEqual(process.returncode, 1)
        self.assertIn("frozen manifest", process.stderr)
        self.assertEqual(process.stdout, "")

    def test_unsupported_labelled_job_counts_as_missed_coverage(self):
        original = self.root / "statement.pdf"
        original.rename(self.root / "statement.txt")
        self.labels["cases"][0]["statement"]["path"] = "statement.txt"
        self.save_labels()

        report = run_benchmark(self.manifest)
        self.assertEqual(report["population"]["unsupported_cases"], 1)
        self.assertEqual(report["verified_statement_rows"]["expected"], 0)
        self.assertEqual(
            report["eligible_pair_coverage"], {"count": 0, "total": 2, "rate": 0}
        )
        self.assertEqual(report["checks"]["extraction_integrity"], "fail")

    def test_zero_denominators_and_processing_failures_are_not_successes(self):
        self.labels["cases"].pop(0)
        self.save_labels()
        report = run_benchmark(self.manifest)
        self.assertIsNone(report["incorrect_automatic_pairs"]["rate"])
        self.assertIsNone(report["eligible_pair_coverage"]["rate"])
        self.assertIsNone(report["timing"]["active_time_reduction"])
        self.assertEqual(
            report["checks"]["extraction_integrity"], "insufficient_evidence"
        )
        self.assertEqual(
            report["checks"]["automatic_match_accuracy"], "insufficient_evidence"
        )

        timed_out = run_benchmark(self.manifest, timeout_seconds=0.001)
        self.assertEqual(timed_out["diagnostic_cases"][0]["status"], "worker_error")
        self.assertEqual(
            timed_out["diagnostic_cases"][0]["issue_codes"], ["WORKER_TIMEOUT"]
        )
        self.assertEqual(timed_out["checks"]["known_diagnostics"], "fail")

    def test_manifest_rejects_reused_labelled_rows_and_duplicate_pilot_statements(self):
        pairs = self.labels["cases"][0]["expected"]["pairs"]
        pairs.append(pairs[0])
        self.save_labels()
        with self.assertRaisesRegex(ValueError, "once per side"):
            run_benchmark(self.manifest)

        pairs.pop()
        self.labels["dataset"] = "pilot"
        self.labels["cases"].append(
            dict(self.labels["cases"][0], id="another-close", firm="firm-b")
        )
        self.save_labels()
        with self.assertRaisesRegex(ValueError, "distinct statements"):
            run_benchmark(self.manifest)

    def test_timing_uses_medians_of_comparable_jobs(self):
        self.labels["cases"].append(dict(self.labels["cases"][0], id="another-close"))
        self.save_labels()
        observations = json.loads(self.observations.read_text(encoding="utf-8"))
        observations["another-close"] = dict(
            observations["close-example"],
            baseline_active_seconds=2000,
            assisted_active_seconds=1120,
        )
        observations["bad-balance"] = dict(
            observations["close-example"], assisted_active_seconds=1200
        )
        self.observations.write_text(json.dumps(observations), encoding="utf-8")

        report = run_benchmark(self.manifest, observations=self.observations)
        timing = report["timing"]
        self.assertEqual(timing["observed_cases"], 3)
        self.assertEqual(timing["comparable_cases"], 2)
        self.assertEqual(timing["median_baseline_active_seconds"], 1600)
        self.assertEqual(timing["median_assisted_active_seconds"], 800)
        self.assertEqual(timing["active_time_reduction"], 0.5)
        self.assertEqual(report["checks"]["active_time_target"], "pass")
