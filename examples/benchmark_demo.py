import argparse
import hashlib
import json
from pathlib import Path

from examples.demo import write_ledger, write_statement


def _source(path: Path) -> dict:
    return {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def write_benchmark_demo(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    statement = directory / "statement.pdf"
    bad_statement = directory / "statement-bad-balance.pdf"
    ledger = directory / "ledger.csv"
    write_statement(statement)
    write_statement(bad_statement, bad_balance=True)
    write_ledger(ledger)

    scope = {
        "firm": "firm-example",
        "account": "DEMO-001",
        "start": "2026-10-01",
        "end": "2026-10-31",
        "ledger": _source(ledger),
        "ledger_debit": "increases-cash",
        "ledger_scope_confirmed": True,
    }
    labels = {
        "statement": {
            "B:1:7": {
                "date": "2026-10-02",
                "reference": "00041",
                "paise": 3000010,
                "balance_paise": 4000010,
            },
            "B:1:8": {
                "date": "2026-10-04",
                "reference": "",
                "paise": -2500000,
                "balance_paise": 1500010,
            },
            "B:2:7": {
                "date": "2026-10-05",
                "reference": "00999",
                "paise": -59000,
                "balance_paise": 1441010,
            },
        },
        "ledger": {
            "L:CSV:2": {"date": "2026-10-02", "reference": "00041", "paise": 3000010},
            "L:CSV:3": {"date": "2026-10-04", "reference": "07002", "paise": -2500000},
            "L:CSV:4": {"date": "2026-10-05", "reference": "07003", "paise": -2500000},
        },
        "pairs": [["B:1:7", "L:CSV:2"], ["B:1:8", "L:CSV:3"]],
    }
    cases = [
        dict(scope, id="close-example", statement=_source(statement), expected=labels),
        dict(
            scope,
            id="bad-balance",
            statement=_source(bad_statement),
            expected={"issue": "PDF_RUNNING"},
        ),
    ]
    observations = {
        "close-example": {
            "baseline_active_seconds": 1200,
            "assisted_active_seconds": 480,
            "review_seconds": 120,
            "rework_seconds": 30,
            "support_seconds": 60,
            "interventions": 1,
        }
    }
    (directory / "manifest.json").write_text(
        json.dumps({"dataset": "synthetic", "cases": cases}, indent=2) + "\n",
        encoding="utf-8",
    )
    (directory / "observations.json").write_text(
        json.dumps(observations, indent=2) + "\n", encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate synthetic benchmark inputs and expected labels."
    )
    parser.add_argument(
        "directory", type=Path, nargs="?", default=Path("demo-output/m4")
    )
    args = parser.parse_args()
    write_benchmark_demo(args.directory)


if __name__ == "__main__":
    main()
