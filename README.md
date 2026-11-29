# Financial Data Extractor

An offline reconciliation tool for one INR account and one period. The CLI checks a supported digital statement and a CSV or XLSX ledger, then produces a source-linked Excel workbook. See the [product vision](docs/v1-product-vision.md) and [technical plan](docs/v1-technical-plan.md) for pilot scope.

## Reproduce the demo

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and sync the pinned Python and dependencies. Setup downloads packages. The remaining commands run offline after setup.

```sh
uv sync --locked
uv run --locked --offline python -m examples.demo
uv run --locked --offline financial-extractor \
  demo-output/statement.pdf demo-output/ledger.csv demo-output/reconciliation.xlsx \
  --account DEMO-001 --start 2026-10-01 --end 2026-10-31 \
  --ledger-debit increases-cash --confirm-ledger-scope
```

Open `demo-output/reconciliation.xlsx`. The deposit matches automatically. The ₹25,000 withdrawal and both same-amount ledger candidates share an exception group and remain open. The withdrawal's source covers both lines of its wrapped narration. The ₹590 fee is bank-only. The control summary shows printed debit and credit totals and page coverage.

To reproduce an integrity failure, run the same command with `demo-output/statement-bad-balance.pdf` and a new output path. The CLI exits with status 2 and saves an `INCOMPLETE` workbook with the failed balance check and its PDF location. A successful run exits with status 0, even with open differences. A save failure exits with status 1. Use `--overwrite` to approve replacing an existing output workbook.

The CLI runs processing in a worker with a 60-second timeout. Use `--timeout-seconds` to change it. A timeout exits with status 3, and Ctrl-C during processing exits with status 130. Both discard the pending run.

## Input contracts

- The PDF adapter accepts the generated `PILOT DEMO STATEMENT V1` layout. Each page declares account, currency, dates and pagination. The statement includes opening, carry-forward, running and closing balances. A line beginning with `> ` can continue the previous transaction's narration on the same page when its other fields are empty.
- A `Totals` row directly before closing is optional. When present, the tool checks printed debits and credits separately against the extracted rows. The control summary records when this check is unavailable.
- By default, a UTF-8 CSV uses `Date,Narration,Reference,Debit,Credit` in that order. For other headings or column orders, pass five exact headers with `--ledger-columns` in date, narration, reference, debit, credit order.
- For XLSX, pass `--ledger-sheet "Bank movements"` when the workbook has multiple worksheets. The XLSX adapter reads values from mapped columns and blocks formulas or spreadsheet errors in those fields. Use ISO text dates or Excel date cells, store references as text to preserve leading zeros, and fill one positive debit or credit per transaction.
- Choose the debit convention from the ledger's perspective and confirm the account, INR currency and period. When `Account` or `Currency` columns are present outside the mapping, conflicting values block reconciliation.
- The workbook contains the source data. Keep it in a location approved for the firm's financial records.

## Development

```sh
uv run --locked --offline python -m unittest discover -s tests -v
uv run --locked --offline ruff check .
uv run --locked --offline ruff format --check .
```

The CLI calls `run_isolated_job` for input validation and matching. Desktop code can pass a cancellation callback and override the default `InputLimits`. New statement formats can implement the same source-linked row and page-control contracts. The fixture generator uses ReportLab, a development dependency.

## Review through the Python API

Run the demo generator first, then run the following with the project interpreter. Review actions apply in order to the current in-memory job. A fresh import starts a fresh review.

```python
from datetime import date
from pathlib import Path

from financial_extractor.model import Scope
from financial_extractor.reconcile import ReviewAction, apply_review, run_job
from financial_extractor.workbook import save_workbook

demo = Path("demo-output")
job = run_job(
    demo / "statement.pdf",
    demo / "ledger.csv",
    Scope("DEMO-001", date(2026, 10, 1), date(2026, 10, 31)),
    debit_increases=True,
    ledger_scope_confirmed=True,
)
reviewed = apply_review(
    job,
    (
        ReviewAction("accept", "B:1:8", "L:CSV:3", "Invoice 103 confirmed"),
        ReviewAction("annotate", "B:2:7", note="Investigate bank fee"),
    ),
)
save_workbook(reviewed, demo / "reviewed.xlsx")
```

Use `ReviewAction("unpair", bank_row_id, ledger_row_id)` to reopen a matched pair. The workbook records original matches and candidate groups, reviewer decisions and notes.

The pilot layout, target OS and accountant-reviewed examples are needed to validate real statements and package the desktop app. Shadow-pilot and paid-repeat milestones require observed firm results.
