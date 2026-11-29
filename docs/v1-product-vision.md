# Financial Data Extractor · V1 product vision

**Planning baseline · 29 November 2026 · Private pilot.** This document governs customer, scope, and acceptance decisions for the first release. The [technical plan](v1-technical-plan.md) governs implementation. Targets below are proposed pilot decisions, with no customer results yet.

## The job worth paying for

At month-end, a preparer in a small Indian chartered accountancy firm receives a client's bank statement and a bank-ledger export. A senior accountant needs to know which entries agree, which require investigation, and whether the preparer checked the whole statement. Our offer is a reviewable Excel workbook for one account and one period, produced on the firm's laptop. The buyer is the partner or practice manager paying for staff time. The primary user is the preparer. The reviewer signs off in the firm's existing process.

An ideal pilot firm already uses Excel or Tally exports, repeats this job across clients, and can show us a completed reconciliation. Finance teams with the same workflow are an adjacent audience. Lending and NBFC document verification is a separate buying decision and requires independent authenticity evidence. V1 makes claims about extraction, arithmetic consistency, and matching only.

## One close, from input to handoff

1. The preparer selects an original text-based bank PDF and a CSV or XLSX bank-ledger export. They confirm account, currency, period and the ledger's debit/credit convention against a preview.
2. The tool identifies the supported layout, records source locations, and checks page coverage, date and amount interpretation, running balances and period totals. A failed or unavailable required check explains exactly what prevents a verified extraction.
3. The preparer sees counts and amounts for matched and outstanding entries on each side. A definite match has a reason and two source locations. Ambiguous candidates remain visible.
4. The preparer can accept a suggested pair, undo a match, or leave an item open with a note. For example, when two ledger payments could explain a ₹25,000 withdrawal, both stay open until evidence identifies one. An unexplained ₹590 bank debit is shown as bank-only. The accountant decides whether it is a bank charge or a missing posting.
5. The reviewer receives one workbook with a control summary, extracted statement rows, normalized ledger, matches, and exceptions. They can trace any row back to the PDF page or ledger row. An outstanding item can be legitimate, such as a cheque clearing next month. The workbook records that distinction through reviewer notes.

## Scope contract

| Ship in the private pilot | Defer until customer evidence supports it |
|---|---|
| One INR bank account, one period, one pilot-selected digital statement layout with balances, one mapped ledger format | Additional layouts, scanned or mixed-image statements, encrypted PDFs, multiple accounts or currencies |
| Exact money arithmetic, extraction evidence, duplicate candidates, missing or ambiguous counterparts | Fraud verdicts, credit scoring, bank-issued authenticity verification |
| Explainable one-to-one matches and manual review | Automatic split or consolidated matches, journal posting, accounting-system writeback |
| Offline desktop use, local export, an explicit incomplete status | Accounts, hosted document storage, team collaboration, live bank feeds |
| Transaction-level bank statements | Balance sheets, P&Ls, investment statements and tax filings |

When the input is unsupported, give the reason and a remedy. When a check fails, offer a visibly incomplete diagnostic export and block verified status. Even a verified extraction can have outstanding ledger differences. Show both facts separately.

## What makes the pilot viable

Assume existing laptops, founder-led onboarding, local processing, open-source components and direct distribution to named pilot users. Budget ₹0 in incremental hosting, model API and per-page processing charges for this setup. Founder time, supervised installation, fixture preparation, support and reviewer time are real costs. Track them per firm and per close. Public distribution, signing, a domain and paid support are separate purchasing decisions. Test a per-firm monthly fee with an agreed account-volume allowance after measuring time saved. Record an actual quoted fee and whether the firm paid.

| Decision | Evidence and proposed threshold |
|---|---|
| Start implementation | Observe three firms doing a close. Record minutes by step, input types and recurring exceptions. Select a repeated layout and ledger export with access to accountant-reviewed examples. If most time goes into comparing already-clean rows, deliver the ledger comparison first. |
| Trust the supported layout | In the held-out set, all expected transaction rows and amounts agree with the accountant's labels for every job marked verified. Every known incomplete fixture must be blocked from verified status. Report the number of statements, pages and rows. |
| Trust automatic matches | Zero observed incorrect automatic pairs in the held-out and shadow-pilot samples. Publish the count of automatic pairs and the proportion of eligible rows they cover. Any wrong auto-match reopens the rule. |
| Demonstrate value | Target at least 50% lower median preparer-plus-reviewer active time on comparable supported jobs. Include correction, file setup and export. Report job count, unsupported jobs, exceptions and founder intervention. |
| Advance beyond pilot | At least one firm pays for a second close at the quoted price. Expand only where repeat use and the measured support burden justify the next format. |

## Decisions discovery must settle

The founder owns three walkthroughs and a baseline time log. The accountant selects a representative difficult job, confirms the reference reconciliation and explains timing differences. Before the first build milestone, record the actual bank layout/version, ledger column meanings, target desktop OS, frequency of usable references, and constraints on installing local software. Use synthetic or permissioned redacted development fixtures. Keep original client jobs on the firm's own machine during supervised pilots. If reliable matching covers too little of the work, investigate the most common exception before adding more banks.

For every proposed feature, identify which observed failure or measured cost it removes, the evidence required to ship it, and the existing scope item it would displace.
