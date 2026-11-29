"""Offline comparison of reconciliation runs against frozen shadow-pilot labels."""

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from math import isfinite
from multiprocessing import freeze_support
from pathlib import Path
from re import fullmatch
from statistics import median

from .ledger import HEADERS
from .model import Scope, Transaction, parse_date
from .pilot_evidence import is_pseudonym, read_document
from .reconcile import RULE_VERSION, Job
from .statement import STATEMENT_FORMAT
from .worker import DEFAULT_TIMEOUT_SECONDS, RunTimedOut, WorkerFailed, run_isolated_job

TIMING_FIELDS = (
    "baseline_active_seconds",
    "assisted_active_seconds",
    "review_seconds",
    "rework_seconds",
    "support_seconds",
    "interventions",
)
ROW_FIELDS = ("date", "reference", "paise")
UNSUPPORTED_PDF = {"PDF_FORMAT", "PDF_LAYOUT", "PDF_TEXT", "PDF_ENCRYPTED"}


@dataclass(frozen=True, slots=True)
class BenchmarkCase:
    id: str
    firm: str
    scope: Scope
    statement: Path
    statement_sha256: str
    ledger: Path
    debit_increases: bool
    ledger_scope_confirmed: bool
    ledger_sheet: str | None
    ledger_columns: tuple[str, ...] | None
    expected_issue: str | None
    bank_labels: dict
    ledger_labels: dict
    pair_labels: frozenset[tuple[str, str]]


def _location(row_id: str) -> dict:
    bank = fullmatch(r"B:([1-9][0-9]*):([1-9][0-9]*)", row_id)
    if bank:
        return {"page": int(bank[1]), "row": int(bank[2])}
    ledger = fullmatch(r"L:(?:CSV|XLSX:[\s\S]+):([1-9][0-9]*)", row_id)
    if ledger:
        return {"row": int(ledger[1])}
    raise ValueError("Expected a valid statement or ledger row ID in the labels.")


def _labels(rows: object, scope: Scope, *, bank: bool) -> dict:
    if not isinstance(rows, dict):
        raise ValueError("Expected row labels keyed by source row ID.")
    fields = {*ROW_FIELDS, "balance_paise"} if bank else set(ROW_FIELDS)
    for row_id, label in rows.items():
        if (
            ("page" in _location(row_id)) != bank
            or not isinstance(label, dict)
            or set(label) != fields
        ):
            raise ValueError("A row label has the wrong source or critical fields.")
        if not isinstance(label["date"], str) or not scope.includes(
            parse_date(label["date"])
        ):
            raise ValueError("Label only transactions within the case period.")
        if not isinstance(label["reference"], str) or type(label["paise"]) is not int:
            raise ValueError("Row labels require a text reference and integer paise.")
        if bank and type(label["balance_paise"]) is not int:
            raise ValueError(
                "Statement labels require the running balance in integer paise."
            )
    return rows


def _pairs(pairs: object, bank: dict, ledger: dict) -> frozenset[tuple[str, str]]:
    if not isinstance(pairs, list):
        raise ValueError(
            "Pair labels must be a list of statement and ledger row ID pairs."
        )
    result = set()
    used_bank = set()
    used_ledger = set()
    for pair in pairs:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not all(isinstance(item, str) for item in pair)
        ):
            raise ValueError("Each pair label must contain two row IDs.")
        bank_id, ledger_id = pair
        if (
            bank_id not in bank
            or ledger_id not in ledger
            or bank_id in used_bank
            or ledger_id in used_ledger
        ):
            raise ValueError(
                "Pair labels must use in-scope labelled rows once per side."
            )
        if bank[bank_id]["paise"] != ledger[ledger_id]["paise"]:
            raise ValueError("Eligible pair labels require equal signed amounts.")
        used_bank.add(bank_id)
        used_ledger.add(ledger_id)
        result.add((bank_id, ledger_id))
    return frozenset(result)


def _input(root: Path, source: dict) -> Path:
    raw_path, digest = source["path"], source["sha256"]
    if (
        not isinstance(raw_path, str)
        or not raw_path
        or not isinstance(digest, str)
        or not fullmatch(r"[0-9a-f]{64}", digest)
    ):
        raise ValueError("Each input requires a path and its lowercase SHA-256 digest.")
    path = root / raw_path
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError(
                "An input differs from the frozen manifest. Restore it or create a new manifest."
            )
    return path


def _case(data: dict, root: Path) -> BenchmarkCase:
    case_id, firm = data["id"], data["firm"]
    if not is_pseudonym(case_id) or not is_pseudonym(firm):
        raise ValueError("Use short, pseudonymous case and firm IDs.")
    scope = Scope(data["account"], parse_date(data["start"]), parse_date(data["end"]))
    if data["ledger_debit"] not in ("increases-cash", "decreases-cash"):
        raise ValueError("Specify the confirmed debit convention for every case.")
    if type(data["ledger_scope_confirmed"]) is not bool:
        raise ValueError("Record whether the ledger scope was confirmed.")
    sheet, columns = data.get("ledger_sheet"), data.get("ledger_columns")
    if sheet is not None and (not isinstance(sheet, str) or not sheet):
        raise ValueError("The ledger sheet must be a worksheet name.")
    if columns is not None and (
        not isinstance(columns, list)
        or len(columns) != len(HEADERS)
        or not all(isinstance(column, str) and column for column in columns)
        or len(set(columns)) != len(HEADERS)
    ):
        raise ValueError("Specify five distinct ledger headers in mapping order.")
    expected = data["expected"]
    if set(expected) == {"issue"}:
        issue = expected["issue"]
        if not isinstance(issue, str) or not fullmatch(r"[A-Z][A-Z_]+", issue):
            raise ValueError("Use the blocking issue code for a diagnostic case.")
        bank, ledger, pairs = {}, {}, frozenset()
    elif set(expected) == {"statement", "ledger", "pairs"}:
        issue = None
        bank = _labels(expected["statement"], scope, bank=True)
        ledger = _labels(expected["ledger"], scope, bank=False)
        pairs = _pairs(expected["pairs"], bank, ledger)
    else:
        raise ValueError(
            "Provide statement rows, ledger rows and eligible pairs, or a blocking issue."
        )
    return BenchmarkCase(
        case_id,
        firm,
        scope,
        _input(root, data["statement"]),
        data["statement"]["sha256"],
        _input(root, data["ledger"]),
        data["ledger_debit"] == "increases-cash",
        data["ledger_scope_confirmed"],
        sheet,
        tuple(columns) if columns else None,
        issue,
        bank,
        ledger,
        pairs,
    )


def _observations(document: dict, case_ids: set[str]) -> dict:
    if document.keys() - case_ids:
        raise ValueError("Observations must refer to cases in the manifest.")
    for values in document.values():
        if (
            not isinstance(values, dict)
            or set(values) != set(TIMING_FIELDS)
            or any(type(value) is not int or value < 0 for value in values.values())
        ):
            raise ValueError(
                "Record the five durations in whole seconds and a nonnegative intervention count."
            )
    return document


def _rate(count: int, total: int) -> dict:
    return {"count": count, "total": total, "rate": count / total if total else None}


def _row_results(
    expected: dict, actual_rows: tuple[Transaction, ...], *, bank: bool
) -> dict:
    fields = (*ROW_FIELDS, "balance_paise") if bank else ROW_FIELDS
    actual = {}
    duplicates = set()
    for row in actual_rows:
        label = {
            "date": row.day.isoformat(),
            "reference": row.reference,
            "paise": row.paise,
        }
        if bank:
            label["balance_paise"] = row.balance
        row_id = row.source.row_id
        if row_id in actual:
            duplicates.add(row_id)
        actual[row_id] = label
    shared = expected.keys() & actual.keys()
    mismatches = []
    for row_id in sorted(shared):
        differences = [
            field
            for field in fields
            if actual[row_id][field] != expected[row_id][field]
        ]
        if differences:
            mismatches.append({"location": _location(row_id), "fields": differences})
    return {
        "expected": len(expected),
        "extracted": len(actual_rows),
        "exact": len(shared) - len(mismatches),
        "mismatches": mismatches,
        "missing": [
            _location(row_id) for row_id in sorted(expected.keys() - actual.keys())
        ],
        "unexpected": [
            _location(row_id) for row_id in sorted(actual.keys() - expected.keys())
        ],
        "duplicate_sources": [_location(row_id) for row_id in sorted(duplicates)],
        "fields_exact": {
            field: sum(
                actual[row_id][field] == expected[row_id][field] for row_id in shared
            )
            for field in fields
        },
    }


def _pair_location(pair: tuple[str, str]) -> dict:
    return {"statement": _location(pair[0]), "ledger": _location(pair[1])}


def _score(
    case: BenchmarkCase, job: Job | None, worker_issue: str | None, timing: dict | None
) -> dict:
    reconciliation = job.reconciliation if job else None
    verified = reconciliation is not None
    issue_codes = (
        sorted({issue.code for issue in job.issues if issue.blocking})
        if job
        else [worker_issue]
    )
    actual_pairs = (
        tuple(
            (pair.bank.source.row_id, pair.ledger.source.row_id)
            for pair in reconciliation.automatic_pairs
        )
        if verified
        else ()
    )
    result = {
        "id": case.id,
        "firm": case.firm,
        "status": "verified" if verified else ("blocked" if job else "worker_error"),
        "issue_codes": issue_codes,
        "pages_seen": len(job.statement.pages) if job else 0,
        "unsupported": bool(
            job
            and (
                UNSUPPORTED_PDF.intersection(issue_codes)
                or job.ledger.format == "Unsupported"
            )
        ),
        "open_rows": len(reconciliation.open_items) if verified else None,
        "excluded_ledger_rows": len(job.ledger.excluded) if job else 0,
        "timing": timing,
    }
    if case.expected_issue is not None:
        result.update(
            {
                "expected_issue": case.expected_issue,
                "control_passed": job is not None
                and not verified
                and case.expected_issue in issue_codes,
                "unexpected_automatic_pair_count": len(actual_pairs),
            }
        )
        return result
    matched = set()
    pair_audit = []
    for pair in sorted(actual_pairs):
        labelled = pair in case.pair_labels and pair not in matched
        if labelled:
            matched.add(pair)
        pair_audit.append({**_pair_location(pair), "labelled": labelled})
    result.update(
        {
            "statement_rows": _row_results(
                case.bank_labels, job.statement.rows if job else (), bank=True
            ),
            "ledger_rows": _row_results(
                case.ledger_labels, job.ledger.rows if job else (), bank=False
            ),
            "eligible_pairs": len(case.pair_labels),
            "matched_eligible_pairs": len(matched),
            "incorrect_pairs": len(actual_pairs) - len(matched),
            "automatic_pairs": pair_audit,
            "missed_pairs": [
                _pair_location(pair) for pair in sorted(case.pair_labels - matched)
            ],
        }
    )
    return result


def _row_summary(runs: list[dict], key: str) -> dict:
    sides = [run[key] for run in runs]
    expected = sum(side["expected"] for side in sides)
    exact = sum(side["exact"] for side in sides)
    fields = (*ROW_FIELDS, "balance_paise") if key == "statement_rows" else ROW_FIELDS
    return {
        "expected": expected,
        "extracted": sum(side["extracted"] for side in sides),
        "missing": sum(len(side["missing"]) for side in sides),
        "unexpected": sum(len(side["unexpected"]) for side in sides),
        "mismatched": sum(len(side["mismatches"]) for side in sides),
        "duplicate_sources": sum(len(side["duplicate_sources"]) for side in sides),
        "exact_agreement": _rate(exact, expected),
        "field_agreement": {
            field: _rate(sum(side["fields_exact"][field] for side in sides), expected)
            for field in fields
        },
    }


def _timing_summary(runs: list[dict], verified: list[dict]) -> dict:
    observed = [run["timing"] for run in runs if run["timing"] is not None]
    comparable = [
        run["timing"]
        for run in verified
        if run["timing"] is not None and run["timing"]["baseline_active_seconds"] > 0
    ]
    baseline = (
        median([record["baseline_active_seconds"] for record in comparable])
        if comparable
        else None
    )
    assisted = (
        median([record["assisted_active_seconds"] for record in comparable])
        if comparable
        else None
    )
    return {
        "observed_cases": len(observed),
        "comparable_cases": len(comparable),
        "median_baseline_active_seconds": baseline,
        "median_assisted_active_seconds": assisted,
        "median_review_seconds": median(
            [record["review_seconds"] for record in observed]
        )
        if observed
        else None,
        "active_time_reduction": 1 - assisted / baseline if baseline else None,
        "total_rework_seconds": sum(record["rework_seconds"] for record in observed),
        "total_support_seconds": sum(record["support_seconds"] for record in observed),
        "total_interventions": sum(record["interventions"] for record in observed),
    }


def _status(failed: bool, evidence: int) -> str:
    if failed:
        return "fail"
    return "pass" if evidence else "insufficient_evidence"


def run_benchmark(
    manifest: Path,
    *,
    observations: Path | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict:
    if not isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("The timeout must be a positive number of seconds.")
    document, digest = read_document(manifest)
    dataset, records = document["dataset"], document["cases"]
    if (
        dataset not in ("synthetic", "pilot")
        or not isinstance(records, list)
        or not records
    ):
        raise ValueError("Use a synthetic or pilot dataset with at least one case.")
    cases = [_case(record, manifest.parent) for record in records]
    case_ids = {case.id for case in cases}
    if len(case_ids) != len(cases):
        raise ValueError("Benchmark case IDs must be unique.")
    labelled_statements = [
        case.statement_sha256 for case in cases if case.expected_issue is None
    ]
    if dataset == "pilot" and len(labelled_statements) != len(set(labelled_statements)):
        raise ValueError("Use distinct statements for labelled pilot cases.")
    timing_document, timing_digest = (
        read_document(observations) if observations else ({}, None)
    )
    timing = _observations(timing_document, case_ids)

    runs, diagnostics = [], []
    for case in cases:
        worker_issue = None
        try:
            job = run_isolated_job(
                case.statement,
                case.ledger,
                case.scope,
                debit_increases=case.debit_increases,
                ledger_scope_confirmed=case.ledger_scope_confirmed,
                ledger_sheet=case.ledger_sheet,
                ledger_columns=case.ledger_columns,
                timeout_seconds=timeout_seconds,
            )
        except (RunTimedOut, WorkerFailed) as error:
            job = None
            worker_issue = (
                "WORKER_TIMEOUT" if isinstance(error, RunTimedOut) else "WORKER_FAILED"
            )
        result = _score(case, job, worker_issue, timing.get(case.id))
        (runs if case.expected_issue is None else diagnostics).append(result)

    verified = [run for run in runs if run["status"] == "verified"]
    statement = _row_summary(verified, "statement_rows")
    ledger = _row_summary(verified, "ledger_rows")
    recorded_time = _timing_summary(runs + diagnostics, verified)
    wrong_pairs = sum(run["incorrect_pairs"] for run in verified)
    pair_count = sum(len(run["automatic_pairs"]) for run in verified)
    eligible = sum(run["eligible_pairs"] for run in runs)
    correctly_matched = sum(run["matched_eligible_pairs"] for run in runs)
    firms = len({run["firm"] for run in verified})
    extraction_failure = len(verified) != len(runs) or any(
        item["missing"]
        or item["unexpected"]
        or item["mismatched"]
        or item["duplicate_sources"]
        for item in (statement, ledger)
    )
    reduction = recorded_time["active_time_reduction"]
    return {
        "dataset": dataset,
        "manifest_sha256": digest,
        "observations_sha256": timing_digest,
        "statement_adapter": STATEMENT_FORMAT,
        "match_rule": RULE_VERSION,
        "population": {
            "cases": len(cases),
            "labelled_cases": len(runs),
            "verified_cases": len(verified),
            "verified_firms": firms,
            "verified_layouts": [STATEMENT_FORMAT] if verified else [],
            "statement_pages_seen": sum(run["pages_seen"] for run in runs),
            "blocked_cases": sum(
                run["status"] == "blocked" for run in runs + diagnostics
            ),
            "unsupported_cases": sum(run["unsupported"] for run in runs + diagnostics),
        },
        "verified_statement_rows": statement,
        "verified_ledger_rows": ledger,
        "incorrect_automatic_pairs": _rate(wrong_pairs, pair_count),
        "eligible_pair_coverage": _rate(correctly_matched, eligible),
        "timing": recorded_time,
        "checks": {
            "extraction_integrity": _status(extraction_failure, statement["expected"]),
            "automatic_match_accuracy": _status(wrong_pairs > 0, pair_count),
            "known_diagnostics": _status(
                any(not run["control_passed"] for run in diagnostics), len(diagnostics)
            ),
            "active_time_target": _status(
                reduction is not None and reduction < 0.50,
                recorded_time["comparable_cases"],
            ),
            "pilot_sample_minimum": "pass"
            if dataset == "pilot" and len(verified) >= 10 and firms >= 2
            else "insufficient_evidence",
        },
        "labelled_cases": runs,
        "diagnostic_cases": diagnostics,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run an offline reconciliation benchmark against frozen labels."
    )
    parser.add_argument("manifest", type=Path, help="Local JSON case manifest")
    parser.add_argument(
        "--observations", type=Path, help="Local JSON timing observations"
    )
    parser.add_argument(
        "--timeout-seconds", type=float, default=DEFAULT_TIMEOUT_SECONDS
    )
    args = parser.parse_args(argv)
    try:
        report = run_benchmark(
            args.manifest,
            observations=args.observations,
            timeout_seconds=args.timeout_seconds,
        )
    except KeyboardInterrupt:
        print("Benchmark cancelled.", file=sys.stderr)
        return 130
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
        print(
            "Check that the manifest, observations, and frozen inputs are readable and contain the required fields.",
            file=sys.stderr,
        )
        return 1
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, allow_nan=False))
    technical_checks = (
        "extraction_integrity",
        "automatic_match_accuracy",
        "known_diagnostics",
    )
    return (
        2 if any(report["checks"][check] == "fail" for check in technical_checks) else 0
    )


if __name__ == "__main__":
    freeze_support()
    raise SystemExit(main())
