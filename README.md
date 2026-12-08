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
reached. It also records a limited DOM structure report and an allow-listed
field-label inventory under `diagnostics/`. Structural values are allow-listed;
loan-ID-shaped values are redacted. Field evidence contains only field names and
currency/percentage/numeric-presence flags—not the actual values or raw detail
text. It does not save merchant names, balances, payment details, screenshots,
or full HTML, and it does not create or overwrite loan/payment exports. The
diagnostic interacts only with the read-only loan detail view; it does not open
payment or account-setting controls.

The normal exporter uses the same full-list discovery pass. It refuses to claim
a successful run if the scroll traversal cannot establish a stable end.

Use `--resume` only for the checkpoint you intend to continue. To start a fresh
run, remove the local `affirm_checkpoint.json` first.

## Loan field coverage and payoff distinction

The loan export includes `PayoffAmount` as a separate field. It is populated
only when the visible detail panel explicitly labels a payoff/early-payoff
amount. The exporter never derives it from `RemainingBalance`, because a
displayed balance is not necessarily an early-payoff quote.

The parser recognizes common label variants for purchase price, APR, total
scheduled payments, remaining balance, and explicit payoff amounts. Actual
coverage depends on the text Affirm exposes in the signed-in detail panel.
`affirm_summary.json` includes populated/missing counts for each loan field.

The diagnostic mode also reports an allow-listed field-label inventory.
It records field names and whether a matching line contains a currency,
percentage, or numeric token; it does not save merchant names, loan values,
payment values, or raw detail text. Run it to determine whether Affirm's
current labels differ from the parser's supported variants:

```powershell
py main.py --diagnose
```


## Estimated payoff model (v3)

The exporter calculates an **indicative estimate**, not an Affirm payoff quote,
from future AutoPay events visible in the Schedule tab. The calculation discounts
each positive, future AutoPay amount to the extraction date using the loan APR
as a nominal annual rate divided by 365:

`PV = sum(payment / (1 + APR / 365) ^ days_until_payment)`

Only events explicitly classified as `AutoPay` are included. Historical
`Paid`, `Processed`, and `Adjustment` events are excluded from the cash-flow
sum. The model uses actual displayed payment dates, handles yearless dates by
assigning the next future occurrence, and rounds the result to cents.

The CSV distinguishes:
- `PayoffAmount`: actual payoff amount only if explicitly exposed in the
  read-only detail text; otherwise blank. The scraper does not open payment
  dialogs.
- `EstimatedPayoffAmount`: model-derived present value; never substituted into
  `PayoffAmount`.
- `EstimatedPayoffValuationDate`, `EstimatedPayoffMethod`, and
  `EstimatedPayoffConfidence`: valuation date, formula identifier, and the
  conservative `indicative` label.
- `OutstandingPrincipal`, `AccruedInterest`, and `PayoffAdjustments`:
  reserved fields that remain blank unless Affirm exposes those values in the
  read-only detail view. They are not inferred.

Each run also appends estimates to `affirm_payoff_estimates.csv`. This history
file is append-only and keyed by `RunID` + `LoanID`; earlier run snapshots are
not overwritten. Keep it private with the other financial exports.

**Limitations:** this is not a reverse-engineered Affirm payoff formula.
APR conventions, daily accrual, payment allocation, adjustments, fees, and
other loan-specific rules may differ. A visible schedule may also omit
information used by Affirm's payment quote. Treat estimates as ranking inputs
for scenario analysis, not guaranteed settlement amounts. Actual payoff
amounts remain blank unless directly observed from a supported read-only
source. No payment dialog, payment method, AutoPay control, or transaction
workflow is opened.

## Safer CSV replacement

CSV exports are written to temporary files first and then replaced into place.
If Excel or another application locks an existing CSV, the exporter reports
which file must be closed and preserves the previous export instead of opening
it for truncation. Close both CSVs and rerun with `--resume`.

## Outputs

- `affirm_loans.csv`
- `affirm_payments.csv`
- `affirm_payoff_estimates.csv` (append-only dated estimate history)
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
