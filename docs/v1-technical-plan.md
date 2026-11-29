# Financial Data Extractor · V1 technical implementation plan

**Planning baseline · 29 November 2026.** Implements the [V1 product vision](v1-product-vision.md). The first delivery is a supervised offline desktop pilot. Establish correctness through the same processing engine used by both the test runner and the desktop application.

## Architecture and delivery

Use Python with a small Tkinter desktop UI, pdfplumber for coordinate-based PDF text extraction, the standard csv module and openpyxl for ledger input and workbook output. Package for the first firm's confirmed OS using PyInstaller, with an offline installation test on a clean machine. These are proposed dependencies. At the first spike, check packaging, dependency licenses, font rendering and installation permissions on the target device. Bundle runtime assets. The initial plan requires no backend, database, network access or paid inference.

| Component | Responsibility and contract |
|---|---|
| Desktop UI | Select inputs, confirm scope and column mapping, show a preview, run checks, inspect matches, edit review decisions and save an export. Present actionable failures and allow cancellation. |
| Input adapters | Identify the supported PDF layout from headers, column geometry and balance convention. Return source-linked rows and a page coverage report. Read one user-selected ledger sheet and mapping. Unknown layouts produce a diagnostic. |
| Validation engine | Normalize signed cash flows from the account holder's perspective. Return structured issues with a rule ID, severity, source and remedy. Never discard an unclassified amount-bearing line silently. |
| Matching engine | Accept validated rows and explicit scope. Return deterministic pairs, candidates and unpaired rows, with evidence and a rule version. Manual decisions use the same one-to-one constraints. |
| Workbook writer | Build summary, statement, ledger, matches and exceptions sheets from one result snapshot. Verify row coverage and totals before atomically replacing the user-selected output after confirmation. |

## Data contracts and processing rules

- **Job** holds selected account label, period, INR currency, adapter and rules versions, ledger mapping, check results and run status. Use source role, page/sheet and row ordinal for stable row IDs within a job. Preserve repeated identical transactions as separate rows.
- **Transaction** holds row ID, transaction date, optional value date, raw narration, raw and normalized reference, signed integer paise, original debit/credit fields, optional running balance, and PDF page plus line coordinates or ledger sheet plus physical row. Parse decimal strings exactly. Reject ambiguous date formats or excess decimal precision. Never infer missing amounts as zero.
- **Decision** holds bank row ID, ledger row ID, automatic or reviewer origin, evidence and optional note. Preserve the original suggestion alongside overrides. Notes explain open items. Re-import starts a fresh review. Warn before discarding pending work. The workbook is the retained pilot record.
- **Statuses** track input integrity separately from reconciliation. A job can have verified extraction and open differences. A blocked job shows diagnostics and cannot produce a verified report. Cancellation discards the pending run. A failed export leaves the current review available for retry.

### Extraction and accounting controls

1. Preflight file type, configurable size/page limits, encryption, expected headers, account identity hints and period. Require explicit confirmation if a ledger lacks account metadata. Block a detected account or currency conflict. A missing PDF page can evade visual checks, so verify declared page numbering when present and require identifiable statement opening and closing controls.
2. Read by coordinates. Strip only recognized headers/footers, attach wrapped narration to its parent transaction, preserve printed order, and recognize carry-forward lines as controls. Record page-level counts and unconsumed lines. Block unclassified monetary content, unreadable pages, or unsupported ordering.
3. Convert ledger debit/credit into signed cash flow using the confirmed mapping. Show a known deposit and withdrawal where available. Open the export as data. Flag formula cells in required fields and request a values-only copy. Flag out-of-period rows separately and show how many were excluded.
4. In chronological statement order, require previous balance plus signed movement to equal printed balance in paise. Independently compare opening plus all movements to closing, as well as printed debit/credit totals when available. Opening or closing agreement alone can conceal offsetting missing rows. Retain source evidence and inspect fixture-level row completeness.
5. On a failed required check, show the first failure and its source, disable automatic reconciliation and label every diagnostic export incomplete. A corrected input is processed as a new job.

### Matching policy

Block candidates by account, currency, signed amount and confirmed period. Automatically pair only a unique nonblank normalized reference with exact signed amount and transaction date, unique on both sides within scope. Preserve leading zeros and use only adapter-approved normalization. Reserve both IDs in one operation. Repeated references or repeated candidates remain open. An exact amount with a different reference or date can appear as a suggestion with its evidence. The pilot may use a configurable date window for suggestions only. Never let a suggestion consume a row.

Review actions accept, unpair or annotate. Reject reuse of either row. Surface bank-only, ledger-only, ambiguous and suspected duplicate entries, including identical-looking legitimate payments. Group and split cases remain open for external investigation. At export verify that each in-scope row is either in exactly one approved pair or in the open population. For each side, matched plus open signed amounts must reproduce the in-scope input total. Record counts and debit and credit totals separately so opposing movements remain visible.

## Data handling and failure recovery

Read originals without modification. Keep working rows in memory and exclude filenames, account numbers, references and narrations from diagnostics sent to support. Bundle dependencies locally and disable telemetry, remote fonts and automatic crash uploads. A workbook contains sensitive financial records. Show the save location before export and explain that local copies remain under the firm's retention policy. Write the temporary export beside the destination and clean it on failure. Export externally supplied text as literal spreadsheet strings, including formula-like narrations. Close inputs and release session state when the user exits. Local operation still depends on the firm's device access controls.

Run parsing in a cancellable worker process with input limits and a timeout. Surface unsupported, malformed, oversized and password-protected files as distinct errors. Exercise cancellation, disk-full or permission-denied export, and retry without generating a partial final workbook. Each release includes dependency review, a synthetic demo and an offline smoke test.

## Build sequence and exit evidence

Indicative effort for one engineer is 15–23 focused build days after specimen access. Customer recruitment, OS approval and a second monthly close add calendar time. Re-estimate after the extraction spike.

| Milestone | Effort | Deliverable and exit evidence |
|---|---:|---|
| M0 · Observe and label | 2–3 days | Observe three walkthroughs, confirm the OS and layout, time the current process, and obtain reviewed fixtures. Separate development and holdout by statement. Freeze the expected rows, pairs and open items before tuning. |
| M1 · Prove the full path | 3–5 days | A command-line run takes one supported PDF and ledger to an evidence-linked workbook. Check every date, amount, balance, reference and source locator against a reviewed example. Package a minimal offline build on the target OS. |
| M2 · Enforce integrity | 3–4 days | Cover wrapped lines, headers, page breaks, repeated transactions, debit/credit reversal, omitted lines and unsupported pages. A failed control reliably produces an incomplete diagnostic. |
| M3 · Reconcile and review | 4–6 days | Implement deterministic matching, UI review, undo, exception notes and export invariants. A preparer completes a synthetic close without developer assistance. |
| M4 · Shadow pilot | 3–5 days | Run untouched jobs with an accountant, compare blind results, measure active time, inspect every automatic match and log support minutes. Repeat the benchmark after fixes on fresh held-out jobs. |
| M5 · Paid repeat close | Next close | Record quoted price, payment, repeat usage and support cost. Apply the product vision's gates before expanding layouts or distribution. |

## Verification and release decision

Start with a proposed pilot minimum of ten held-out statement/ledger pairs across at least two firms using the selected layout. Record distinct layouts, jobs and rows actually seen. Track expected versus extracted rows, exact critical-field agreement, incorrect automatic pairs divided by all automatic pairs, automatic coverage of accountant-labelled one-to-one pairs, and review minutes per job. A zero denominator means insufficient evidence. Compare equivalent account-period jobs and record rework and interventions. Run deliberately malformed synthetic cases separately from field accuracy figures. Small pilot samples establish a release decision for the observed layout only.

For regression tests, assert that shuffled ledger order preserves pair identities after mapping back to source records, duplicate amounts never cause double consumption, and negative balances and reversals reconcile in integer paise. Reopen generated workbooks and verify totals, row IDs, source locators, literal text cells and status labels. Test the packaged app offline on a clean pilot device, including cancellation and safe output retry. Stop the pilot release for any silent omission, wrong automatic match, or sensitive content in outbound traffic. Reproduce on a permissioned or synthetic fixture, fix the underlying rule, and rerun the suite.

Use the project's [production release checklist](../launch_check.md) at the public release decision. During the private pilot, use local error codes, direct feedback and timed observations. Record applicability of public-site, indexing and mobile checks separately before a public launch. Keep the shipped format list, example workbook, limitations and price consistent with demonstrated behavior.

**First engineering ticket.** Once M0 identifies the layout, implement a single offline fixture-to-workbook path with one page break, one unambiguous pair and two plausible candidates for a second debit. Acceptance requires correct signed totals, both candidate rows left open, working source references and a visibly incomplete result when a balance is altered. This tests the product promise before building the rest of the interface.
