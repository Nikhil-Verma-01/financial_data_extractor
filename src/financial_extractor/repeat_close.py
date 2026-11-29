"""Summarize paid-repeat evidence for the offline pilot."""

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

from .model import parse_date
from .pilot_evidence import is_pseudonym, read_document

PILOT_CHECKS = (
    "extraction_integrity",
    "automatic_match_accuracy",
    "active_time_target",
    "pilot_sample_minimum",
)
CHECK_STATES = ("pass", "fail", "insufficient_evidence")


@dataclass(frozen=True, slots=True)
class Close:
    period: str
    completed_on: str
    accounts_used: int
    account_allowance: int | None
    quoted_paise: int | None
    paid_paise: int
    paid_on: str | None
    support_minutes: int
    support_cost_paise: int | None


def _count(value: object, field: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field} must be an integer of at least {minimum}.")
    return value


def _optional_count(value: object, field: str, *, minimum: int = 0) -> int | None:
    return None if value is None else _count(value, field, minimum=minimum)


def _read_closes(records: object) -> dict[str, list[Close]]:
    if not isinstance(records, list):
        raise ValueError("Record completed closes in a list.")
    firms = defaultdict(list)
    seen = set()
    for data in records:
        firm = data["firm"]
        if not is_pseudonym(firm):
            raise ValueError("Use short, pseudonymous firm IDs.")
        period = data["period"]
        start = parse_date(f"{period}-01")
        completed = parse_date(data["completed_on"])
        if completed < start:
            raise ValueError(
                "A close completion date must be within or after its accounting period."
            )
        if (firm, period) in seen:
            raise ValueError("Record a firm and accounting period only once.")
        seen.add((firm, period))
        paid = _count(data["paid_paise"], "Paid paise")
        paid_on = data["paid_on"]
        if (paid > 0) != (paid_on is not None):
            raise ValueError(
                "Supply a payment date exactly when the paid amount is positive."
            )
        if paid_on is not None:
            parse_date(paid_on)
        firms[firm].append(
            Close(
                period,
                completed.isoformat(),
                _count(data["accounts_used"], "Accounts used", minimum=1),
                _optional_count(
                    data["account_allowance"], "Account allowance", minimum=1
                ),
                _optional_count(data["quoted_paise"], "Quoted paise"),
                paid,
                paid_on,
                _count(data["support_minutes"], "Support minutes"),
                _optional_count(data["support_cost_paise"], "Support cost paise"),
            )
        )
    for closes in firms.values():
        closes.sort(key=lambda close: close.period)
    return firms


def _repeat_status(closes: list[Close]) -> str:
    if len(closes) < 2:
        return "only_one_close"
    first, second = closes[:2]
    if second.completed_on <= first.completed_on:
        return "repeat_usage_unconfirmed"
    if not second.quoted_paise:
        return "no_positive_quote"
    if not second.paid_paise:
        return "unpaid"
    if second.paid_paise != second.quoted_paise:
        return "payment_differs_from_quote"
    return "paid_at_quote"


def _support(closes: list[Close]) -> dict:
    costs = [
        close.support_cost_paise
        for close in closes
        if close.support_cost_paise is not None
    ]
    return {
        "closes": len(closes),
        "support_minutes": sum(close.support_minutes for close in closes),
        "closes_with_recorded_support_cost": len(costs),
        "recorded_support_cost_paise": sum(costs) if costs else None,
    }


def _m4_report(path: Path | None, dataset: str) -> tuple[dict, str | None]:
    if path is None:
        return {}, None
    report, digest = read_document(path)
    if report["dataset"] != dataset:
        raise ValueError(f"Expected an M4 report with the {dataset} dataset.")
    for field in ("statement_adapter", "match_rule"):
        if not isinstance(report[field], str) or not report[field]:
            raise ValueError("The M4 report must identify the adapter and match rule.")
    checks = report["checks"]
    if any(
        checks[check] not in CHECK_STATES
        for check in (*PILOT_CHECKS, "known_diagnostics")
    ):
        raise ValueError("Use an M4 report with valid check results.")
    return report, digest


def _m4_checks(pilot: dict, diagnostic: dict) -> dict:
    if (
        pilot
        and diagnostic
        and any(
            pilot[field] != diagnostic[field]
            for field in ("statement_adapter", "match_rule")
        )
    ):
        raise ValueError(
            "Pilot and diagnostic M4 reports must use the same adapter and match rule."
        )
    pilot_checks = pilot.get("checks", {})
    control_checks = diagnostic.get("checks", {})
    checks = {
        check: pilot_checks.get(check, "insufficient_evidence")
        for check in PILOT_CHECKS
    }
    for check in ("extraction_integrity", "automatic_match_accuracy"):
        if control_checks.get(check) == "fail":
            checks[check] = "fail"
    controls = control_checks.get("known_diagnostics", "insufficient_evidence")
    checks["known_diagnostics"] = (
        "fail" if pilot_checks.get("known_diagnostics") == "fail" else controls
    )
    return checks


def summarize_repeat_closes(
    close_log: Path,
    *,
    pilot_report: Path | None = None,
    diagnostic_report: Path | None = None,
) -> dict:
    document, digest = read_document(close_log)
    dataset = document["dataset"]
    if dataset not in ("synthetic", "pilot"):
        raise ValueError("Use a synthetic or pilot close log.")
    firms = _read_closes(document["closes"])
    pilot, pilot_digest = _m4_report(pilot_report, "pilot")
    diagnostic, diagnostic_digest = _m4_report(diagnostic_report, "synthetic")
    checks = _m4_checks(pilot, diagnostic)

    firm_results = []
    paid_firms = support_evidence = repeat_firms = 0
    for firm, closes in sorted(firms.items()):
        status = _repeat_status(closes)
        if status not in ("only_one_close", "repeat_usage_unconfirmed"):
            repeat_firms += 1
        if status == "paid_at_quote":
            paid_firms += 1
            if all(close.support_cost_paise is not None for close in closes[:2]):
                support_evidence += 1
        firm_results.append(
            {
                "firm": firm,
                "second_close_status": status,
                "support": _support(closes),
                "closes": [
                    {
                        **asdict(close),
                        "over_allowance": close.accounts_used > close.account_allowance
                        if close.account_allowance is not None
                        else None,
                    }
                    for close in closes
                ],
            }
        )

    checks["paid_repeat_close"] = "insufficient_evidence"
    checks["paid_repeat_support_cost_recorded"] = "insufficient_evidence"
    if dataset == "pilot":
        if repeat_firms:
            checks["paid_repeat_close"] = "pass" if paid_firms else "fail"
        if support_evidence:
            checks["paid_repeat_support_cost_recorded"] = "pass"

    return {
        "dataset": dataset,
        "currency": "INR",
        "close_log_sha256": digest,
        "pilot_report_sha256": pilot_digest,
        "diagnostic_report_sha256": diagnostic_digest,
        "checks": checks,
        "review_readiness": "ready_for_human_review"
        if all(status == "pass" for status in checks.values())
        else "evidence_pending",
        "totals": {
            "firms": len(firms),
            "firms_with_completed_repeat_usage": repeat_firms,
            "firms_with_second_close_paid_at_quote": paid_firms,
            **_support([close for closes in firms.values() for close in closes]),
        },
        "firms": firm_results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Summarize paid repeat closes and pilot evidence offline."
    )
    parser.add_argument(
        "close_log", type=Path, help="Local JSON log of completed firm closes"
    )
    parser.add_argument("--pilot-report", type=Path, help="M4 pilot benchmark report")
    parser.add_argument(
        "--diagnostic-report",
        type=Path,
        help="M4 synthetic diagnostic benchmark report",
    )
    args = parser.parse_args(argv)
    try:
        report = summarize_repeat_closes(
            args.close_log,
            pilot_report=args.pilot_report,
            diagnostic_report=args.diagnostic_report,
        )
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
        print(
            "Check that the close log and M4 reports are readable and contain the required fields.",
            file=sys.stderr,
        )
        return 1
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
