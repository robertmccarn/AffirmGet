# AffirmGet

A local, read-only exporter for loan and payment-history information visible in
the signed-in Affirm loans page.

## Safety and scope

- Reads loan tiles and their visible detail panels.
- Does **not** open payment dialogs or interact with payment, AutoPay, or
  account-setting controls.
- Does not submit, schedule, authorize, or modify any transaction.
- Runs locally against a dedicated Chrome profile.
- CSV, checkpoint, log, and diagnostic output can contain financial information.
  Keep those files private and do not commit them.

This project depends on Affirm's current website structure. The selector
currently in the code is a historical selector and has **not been verified
against the live page**. If it no longer matches, the program stops and writes
local diagnostics rather than guessing at alternative controls.

## Requirements

- Windows
- Python 3.10+
- Google Chrome
- Playwright Python package

Install dependencies:

```powershell
py -m pip install -r requirements.txt
```

## Run

From the project directory:

```powershell
py main.py
```

The first run launches Chrome with a dedicated profile at:

`%USERPROFILE%\AffirmScraperChrome`

If authentication is required, sign in manually in the dedicated Chrome
window. Then close that Chrome window completely and rerun the script; the
profile retains the sign-in session. The exporter deliberately refuses to
attach to an already-running debugging browser. Do not use the dedicated
profile for ordinary browsing.

If you need a different Chrome executable or profile location, configure:

```powershell
$env:AFFIRM_CHROME_EXE = "C:\Program Files\Google\Chrome\Application\chrome.exe"
$env:AFFIRM_CHROME_PROFILE = "$HOME\AffirmScraperChrome"
$env:AFFIRM_DEBUG_PORT = "9222"
py main.py
```

The program refuses to attach if the configured CDP port is already occupied.
Close the other debugging session or choose an unused port.

Resume a partially completed run:

```powershell
py main.py --resume
```

## Loan detail identity

Affirm's current loan detail page uses a URL of the form
`/u/loans/{loan_id}`. The exporter now accepts an exact match of the final
two URL path segments (`loans` and the selected loan ID) as identity evidence,
in addition to the existing detail-panel metadata/text checks. It does not
accept a partial ID match or a different route.

## Live-page diagnostics

If the detail-panel identity check fails, do not disable it. Run the
structure-only diagnostic instead:

```powershell
py main.py --diagnose
```

This launches the dedicated Chrome profile, progressively scrolls the loan
list to its end, and opens the first discovered loan tile. The report includes
the initially rendered tile count, unique loan count found across the traversal,
number of scroll steps, scroll-container type, and whether a stable list end was
reached. It also records a limited DOM structure report under `diagnostics/`.
Structural values are allow-listed; loan-ID-shaped values are redacted. It does
not save page text, merchant names, balances, payment details, screenshots, or
full HTML, and it does not create or overwrite loan/payment exports. The
diagnostic interacts only with the read-only loan detail view; it does not open
payment or account-setting controls.

The normal exporter uses the same full-list discovery pass. It refuses to claim
a successful run if the scroll traversal cannot establish a stable end.

Use `--resume` only for the checkpoint you intend to continue. To start a fresh
run, remove the local `affirm_checkpoint.json` first.

## Outputs

- `affirm_loans.csv`
- `affirm_payments.csv`
- `affirm_summary.json`
- `affirm_checkpoint.json`
- `affirm_run.log`
- `diagnostics/` when a page-state or selector failure occurs

Diagnostic screenshots and HTML may contain account details. Review and redact
them before sharing. The diagnostics directory and generated data are excluded
from Git by `.gitignore`.

## Tests

Run parser and validation tests without opening Chrome:

```powershell
py -m unittest -v
```

A passing unit test validates local parsing logic only. It does not establish
that Affirm's live page selectors still work.
