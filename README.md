# Financial Data Extractor

An offline reconciliation tool for one INR account and one period. The first engineering milestone uses a synthetic digital statement and a fixed CSV ledger to produce a source-linked Excel workbook. See the [product vision](docs/v1-product-vision.md) and [technical plan](docs/v1-technical-plan.md) for pilot scope.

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

To reproduce an integrity failure, run the same command with `demo-output/statement-bad-balance.pdf` and a new output path. The CLI exits with status 2 and saves an `INCOMPLETE` workbook with the failed balance check and its PDF location. A successful run exits with status 0, even with open differences. A save failure exits with status 1. Use `--overwrite` to approve replacing an existing workbook.

## Input contracts

- The PDF adapter accepts the generated `PILOT DEMO STATEMENT V1` layout. Each page declares account, currency, dates and pagination. The statement includes opening, carry-forward, running and closing balances. A line beginning with `> ` can continue the previous transaction's narration on the same page when its other fields are empty.
- A `Totals` row directly before closing is optional. When present, the tool checks printed debits and credits separately against the extracted rows. The control summary records when this check is unavailable.
- The UTF-8 ledger uses `Date,Narration,Reference,Debit,Credit` in that order. Use `YYYY-MM-DD` dates and fill one positive amount per row. Choose the debit convention from the ledger's perspective and confirm that the ledger corresponds to the selected INR account and period.
- The workbook contains the source data. Keep it in a location approved for the firm's financial records.

## Development

```sh
uv run --locked --offline python -m unittest discover -s tests -v
uv run --locked --offline ruff check .
uv run --locked --offline ruff format --check .
```

The CLI calls `run_job` for input validation and matching, then passes the result to the workbook writer. New statement formats can implement the same source-linked row and page-control contracts. The fixture generator uses ReportLab, a development dependency. The pilot bank layout, target OS and accountant-reviewed examples are needed to validate real statements and build the offline desktop package.
