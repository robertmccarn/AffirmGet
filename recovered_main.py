"""Read-only exporter for loan information displayed in Affirm's web UI.

This program does not open payment dialogs, submit payments, change AutoPay,
or modify account settings. It reads visible loan tiles and loan-detail text.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
AFFIRM_URL = "https://www.affirm.com/u/loans"
DEBUG_HOST = "127.0.0.1"
DEBUG_PORT = int(os.environ.get("AFFIRM_DEBUG_PORT", "9222"))
PROFILE_DIR = Path(os.environ.get(
    "AFFIRM_CHROME_PROFILE", str(Path.home() / "AffirmScraperChrome")
)).expanduser()
CHROME_EXE = Path(os.environ.get(
    "AFFIRM_CHROME_EXE",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe"
)).expanduser()

# Historical selector contract. Do not broaden automatically: changed markup
# should produce diagnostics, not false matches.
LOAN_TILE_SELECTOR = 'button[id^="loan-"][data-testid^="loan-tile__"]'
DETAIL_SELECTOR = "#loan-details"
DIAGNOSTICS_DIR = ROOT / "diagnostics"

LOAN_FIELDS = [
    "LoanID", "Merchant", "LoanType", "PurchasePrice", "APR",
    "TotalScheduledPayments", "PaymentsRemaining", "PaidToDate",
    "RemainingBalance", "PayoffAmount", "OutstandingPrincipal",
    "AccruedInterest", "PayoffFees", "PartialPaymentTreatment",
    "MinimumPaymentRecalculation", "LoanStatus", "PayoffQuoteStatus",
    "NextPaymentAmount", "NextPaymentDate", "ExtractionTimestamp",
]
PAYMENT_FIELDS = [
    "PaymentID", "LoanID", "PaymentDate", "Amount", "Status",
    "PaymentType", "ExtractionTimestamp",
]
PAYOFF_QUOTE_FIELDS = [
    "QuoteSnapshotID", "RunID", "LoanID", "PayoffAmount",
    "QuoteRetrievedAt", "QuoteStatus", "OutstandingPrincipal",
    "AccruedInterest", "PayoffFees",
]

REQUIRED_LOAN_FIELDS = ("Merchant", "RemainingBalance")


@dataclass
class RunState:
    run_id: str
    started_at: str
    discovered_ids: list[str] = field(default_factory=list)
    loans: list[dict[str, Any]] = field(default_factory=list)
    payments: list[dict[str, Any]] = field(default_factory=list)
    failures: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    discovery: dict[str, Any] = field(default_factory=dict)


def stamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def clean(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def amount(value: str | None) -> str:
    match = re.search(r"-?\$[\d,]+(?:\.\d{2})?", value or "")
    return match.group(0) if match else ""


def configure_log() -> logging.Logger:
    logger = logging.getLogger("affirm_scraper")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    file_handler = logging.FileHandler(ROOT / "affirm_run.log", encoding="utf-8")
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    return logger


def cdp_version() -> dict[str, Any] | None:
    """Return CDP metadata if something is listening; do not attach here."""
    try:
        with urllib.request.urlopen(
            f"http://{DEBUG_HOST}:{DEBUG_PORT}/json/version", timeout=1
        ) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError):
        return None


def start_dedicated_chrome(logger: logging.Logger) -> None:
    """Start our own profile; refuse ambiguous attachment to an existing CDP."""
    existing = cdp_version()
    if existing:
        raise RuntimeError(
            f"Something is already listening on CDP port {DEBUG_PORT} "
            f"({existing.get('Browser', 'unknown browser')}). For safety this "
            "script will not attach to an unverified browser session. Close "
            "that debugging session, or set AFFIRM_DEBUG_PORT to an unused port."
        )
    if not CHROME_EXE.is_file():
        raise RuntimeError(
            f"Chrome executable not found at {CHROME_EXE}. Set AFFIRM_CHROME_EXE "
            "to your Chrome executable path."
        )
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    logger.info("Launching dedicated Chrome profile: %s", PROFILE_DIR)
    subprocess.Popen(
        [
            str(CHROME_EXE),
            f"--remote-debugging-port={DEBUG_PORT}",
            f"--user-data-dir={PROFILE_DIR}",
            "--no-first-run",
            "--no-default-browser-check",
            "--start-maximized",
            AFFIRM_URL,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(30):
        if cdp_version():
            return
        time.sleep(1)
    raise RuntimeError(
        f"Chrome did not expose CDP on {DEBUG_HOST}:{DEBUG_PORT}. "
        "Check Chrome startup and the configured executable/profile."
    )


def write_diagnostics(page, reason: str, logger: logging.Logger) -> Path:
    """Save local troubleshooting artifacts; these may contain financial data."""
    DIAGNOSTICS_DIR.mkdir(parents=True, exist_ok=True)
    tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    folder = DIAGNOSTICS_DIR / f"{tag}_{re.sub(r'[^a-zA-Z0-9_-]', '_', reason)[:32]}"
    folder.mkdir(parents=True, exist_ok=True)

    metadata = {"captured_at": stamp(), "reason": reason, "url": page.url}
    try:
        metadata["title"] = page.title()
    except Exception as exc:
        metadata["title_error"] = str(exc)
    try:
        metadata["visible_text_sample"] = clean(page.locator("body").inner_text())[:1200]
    except Exception as exc:
        metadata["visible_text_error"] = str(exc)
    try:
        page.screenshot(path=str(folder / "page.png"), full_page=True, timeout=10000)
    except Exception as exc:
        metadata["screenshot_error"] = str(exc)
    try:
        (folder / "page.html").write_text(page.content(), encoding="utf-8")
    except Exception as exc:
        metadata["html_error"] = str(exc)
    try:
        elements = page.locator("button").evaluate_all(
            """els => els.slice(0, 150).map(e => ({
                id: e.id || "",
                testid: e.getAttribute("data-testid") || "",
                aria: e.getAttribute("aria-label") || "",
                text: (e.innerText || "").trim().slice(0, 160),
                disabled: !!e.disabled
            }))"""
        )
        (folder / "buttons.json").write_text(json.dumps(elements, indent=2), encoding="utf-8")
    except Exception as exc:
        metadata["button_inventory_error"] = str(exc)
    (folder / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    logger.error(
        "Diagnostics saved to %s. These files may contain private financial "
        "information; do not commit or share them without reviewing/redacting.",
        folder,
    )
    return folder


def _scroll_loan_list(page, direction: str = "down") -> dict[str, Any]:
    """Scroll the loan list's nearest scrollable ancestor, or the document."""
    return page.evaluate(
        """({selector, direction}) => {
            const tile = document.querySelector(selector);
            if (!tile) return {found: false, at_end: true, top: 0, height: 0, client: 0};
            let node = tile.parentElement;
            let scroller = null;
            while (node && node !== document.body && node !== document.documentElement) {
                const style = getComputedStyle(node);
                if (node.scrollHeight > node.clientHeight + 8 &&
                    /(auto|scroll|overlay)/.test(style.overflowY)) {
                    scroller = node;
                    break;
                }
                node = node.parentElement;
            }
            const target = scroller || document.scrollingElement || document.documentElement;
            const client = target.clientHeight || window.innerHeight;
            const height = target.scrollHeight || document.documentElement.scrollHeight;
            const maxTop = Math.max(0, height - client);
            const top = target.scrollTop || 0;
            const next = direction === 'top' ? 0 :
                Math.min(maxTop, top + Math.max(200, Math.floor(client * 0.72)));
            target.scrollTo({top: next, behavior: 'instant'});
            const actualTop = target.scrollTop || 0;
            return {
                found: true,
                kind: scroller ? 'nested' : 'document',
                top: actualTop,
                height,
                client,
                at_end: actualTop >= maxTop - 4
            };
        }""",
        {"selector": LOAN_TILE_SELECTOR, "direction": direction},
    )


def discover_cards(
    page, report: dict[str, Any] | None = None, max_scroll_steps: int = 250
) -> list[dict[str, str]]:
    """Discover loan tiles while progressively traversing the list to its end."""
    records_by_id: dict[str, dict[str, str]] = {}
    scroll_steps = 0
    stable_bottom_passes = 0
    initial_count = 0

    def collect_visible_dom_tiles() -> int:
        nonlocal initial_count
        cards = page.locator(LOAN_TILE_SELECTOR)
        count = cards.count()
        if scroll_steps == 0:
            initial_count = count
        for index in range(count):
            card = cards.nth(index)
            if not card.is_visible():
                continue
            element_id = card.get_attribute("id") or ""
            loan_id = element_id.removeprefix("loan-")
            if not loan_id or loan_id in records_by_id:
                continue
            text = card.inner_text()
            normalized = clean(text)
            due = re.search(
                r"(\$[\d,]+\.\d{2})\s+due\s*[·•]\s*([^\n]+)",
                normalized, re.I,
            )
            lines = [clean(line) for line in text.splitlines() if clean(line)]
            records_by_id[loan_id] = {
                "loan_id": loan_id,
                "card_text": text,
                "merchant": lines[0] if lines else "",
                "next_amount": due.group(1) if due else "",
                "next_date": due.group(2) if due else "",
            }
        return len(records_by_id)

    collect_visible_dom_tiles()
    last_scroll: dict[str, Any] = {}
    reached_end = False
    for _ in range(max_scroll_steps):
        before = len(records_by_id)
        last_scroll = _scroll_loan_list(page, "down")
        scroll_steps += 1
        page.wait_for_timeout(180)
        after = collect_visible_dom_tiles()
        if last_scroll.get("at_end") and after == before:
            stable_bottom_passes += 1
        else:
            stable_bottom_passes = 0
        if stable_bottom_passes >= 3:
            reached_end = True
            break

    # Restore the list to its initial position before tile-by-tile extraction.
    _scroll_loan_list(page, "top")
    page.wait_for_timeout(150)
    if report is not None:
        report.update({
            "initial_dom_tile_count": initial_count,
            "unique_loan_count": len(records_by_id),
            "scroll_steps": scroll_steps,
            "reached_list_end": reached_end,
            "scroll_container": last_scroll.get("kind", "unknown"),
            "discovery_complete": reached_end,
        })
    if not reached_end:
        raise RuntimeError(
            "Loan-list discovery did not reach a stable end within the scroll "
            f"limit ({max_scroll_steps} steps); found {len(records_by_id)} unique tiles. "
            "Refusing to export a potentially incomplete account inventory."
        )
    return list(records_by_id.values())


def _capture_first(text: str, patterns: tuple[str, ...]) -> str:
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return match.group(1).strip()
    return ""


def field_label_evidence(text: str) -> list[dict[str, Any]]:
    """Return field labels and token-presence flags only, never account values."""
    labels = {
        "PurchasePrice": r"purchase\s+(?:price|amount)",
        "APR": r"(?:apr|annual percentage rate|interest rate)",
        "TotalScheduledPayments": r"total\s+(?:of\s+)?payments|total payment amount",
        "PaidToDate": r"paid\s+to\s+date",
        "RemainingBalance": r"remaining(?:\s+balance)?",
        "PayoffAmount": r"(?:payoff|pay\s*off)(?:\s+(?:amount|quote|balance))?|amount\s+to\s+pay\s*off",
    }
    lines = [clean(part) for part in text.splitlines()]
    evidence = []
    for index, line in enumerate(lines):
        if not line:
            continue
        for field_name, label_pattern in labels.items():
            if not re.search(label_pattern, line, re.I):
                continue
            # Values may be rendered on the line immediately following a label.
            nearby = " ".join(lines[index:index + 2])
            evidence.append({
                "field": field_name,
                "has_currency_token": bool(re.search(r"-?\$[\d,]+(?:\.\d{2})?", nearby)),
                "has_percent_token": bool(re.search(r"\d+(?:\.\d+)?\s*%", nearby)),
                "has_numeric_token": bool(re.search(r"\d", nearby)),
            })
    return evidence


def parse_detail(
    loan_id: str, card: dict[str, str], text: str, extracted_at: str,
    schedule_text: str | None = None,
) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Parse loan attributes from detail text and events from the schedule tab."""
    schedule_source = schedule_text if schedule_text is not None else text
    attribute_source = text + "\n" + schedule_source
    lines = [clean(line) for line in attribute_source.splitlines() if clean(line)]
    compact = clean(attribute_source)
    schedule_lines = [clean(line) for line in schedule_source.splitlines() if clean(line)]

    def capture(pattern: str) -> str:
        match = re.search(pattern, compact, re.I)
        return match.group(1) if match else ""

    purchase_price = _capture_first(compact, (
        r"(?:purchase\s+(?:price|amount))\s*:?\s*(\$[\d,]+\.\d{2})",
        r"(\$[\d,]+\.\d{2})\s*(?:purchase\s+(?:price|amount))",
    ))
    apr = _capture_first(compact, (
        r"([\d]+(?:\.[\d]+)?\s*%\s*(?:APR|annual percentage rate))",
        r"(?:APR|annual percentage rate|interest rate)\s*:?\s*([\d]+(?:\.[\d]+)?\s*%)",
    ))
    total_payments = _capture_first(compact, (
        r"(?:total\s+(?:of\s+)?payments|total payment amount)\s*:?\s*(\$[\d,]+\.\d{2})",
        r"(\$[\d,]+\.\d{2})\s*(?:total\s+(?:of\s+)?payments|total payment amount)",
    ))
    payoff_amount = _capture_first(compact, (
        r"(?:payoff|pay\s*off)(?:\s+(?:amount|quote|balance))?\s*:?\s*(\$[\d,]+\.\d{2})",
        r"amount\s+to\s+pay\s*off\s*:?\s*(\$[\d,]+\.\d{2})",
    ))
    principal = _capture_first(compact, (
        r"(?:outstanding|remaining)\s+principal(?:\s+balance)?\s*:?\s*(\$[\d,]+\.\d{2})",
        r"principal\s+balance\s*:?\s*(\$[\d,]+\.\d{2})",
    ))
    accrued_interest = _capture_first(compact, (
        r"accrued\s+interest\s*:?\s*(\$[\d,]+\.\d{2})",
    ))
    payoff_fees = _capture_first(compact, (
        r"(?:payoff|pay\s*off)\s+fees?\s*:?\s*(\$[\d,]+\.\d{2})",
    ))
    partial_treatment = _capture_first(compact, (
        r"(?:additional|extra|partial)\s+payments?\s+(?:will|would|only)?\s*([^.!?]{5,120})",
        r"(?:payment|installment)\s+recalculation\s*:?\s*([^.!?]{5,120})",
    ))
    minimum_recalculation = _capture_first(compact, (
        r"(?:minimum|monthly)\s+payment\s+(?:will\s+)?(?:be\s+)?recalculated\s*:?\s*([^.!?]{3,120})",
    ))
    loan_status = _capture_first(compact, (
        r"(?:loan\s+)?status\s*:?\s*(Active|Processing|Paid|Completed|Past due|Delinquent|Pending)",
    ))
    payments_left = capture(r"(\d+)\s+payments?\s+left")
    merchant = lines[0] if lines else card.get("merchant", "")
    loan_type = next(
        (line for line in lines[1:8]
         if re.search(r"Virtual Card|General merchandise", line, re.I)),
        "",
    )
    loan = {
        "LoanID": loan_id,
        "Merchant": merchant or card.get("merchant", ""),
        "LoanType": loan_type,
        "PurchasePrice": amount(purchase_price),
        "APR": apr,
        "TotalScheduledPayments": amount(total_payments),
        "PaymentsRemaining": payments_left,
        "PaidToDate": amount(capture(r"Paid to date\s+(\$[\d,]+\.\d{2})")),
        "RemainingBalance": amount(capture(r"Remaining(?:\s+balance)?\s*:?[ \t]*(\$[\d,]+\.\d{2})")),
        "PayoffAmount": amount(payoff_amount),
        "OutstandingPrincipal": amount(principal),
        "AccruedInterest": amount(accrued_interest),
        "PayoffFees": amount(payoff_fees),
        "PartialPaymentTreatment": partial_treatment,
        "MinimumPaymentRecalculation": minimum_recalculation,
        "LoanStatus": loan_status,
        "PayoffQuoteStatus": "captured" if amount(payoff_amount) else "not_exposed",
        "NextPaymentAmount": card.get("next_amount", ""),
        "NextPaymentDate": card.get("next_date", ""),
        "ExtractionTimestamp": extracted_at,
    }

    payment_rows: list[dict[str, str]] = []
    for pos, line in enumerate(schedule_lines):
        match = re.match(r"^(Paid|Adjustment|Processed|AutoPay):\s*(.+)$", line, re.I)
        if not match:
            continue
        payment_type, payment_date = match.group(1), match.group(2)
        payment_amount = ""
        for candidate in schedule_lines[pos + 1:pos + 4]:
            if re.match(r"^(Paid|Adjustment|Processed|AutoPay):", candidate, re.I):
                break
            payment_amount = amount(candidate)
            if payment_amount:
                break
        # Preserve the displayed event classification; do not infer scheduled status.
        payment_id = f"{loan_id}|{payment_type}|{payment_date}|{payment_amount}"
        payment_rows.append({
            "PaymentID": payment_id,
            "LoanID": loan_id,
            "PaymentDate": payment_date,
            "Amount": payment_amount,
            "Status": payment_type,
            "PaymentType": payment_type,
            "ExtractionTimestamp": extracted_at,
        })
    return loan, payment_rows


def loan_is_complete(row: dict[str, Any]) -> bool:
    """A checkpoint row is complete only when key identity/balance data exists."""
    return bool(row.get("LoanID") and all(clean(str(row.get(key, ""))) for key in REQUIRED_LOAN_FIELDS))


def save_state(path: Path, state: RunState) -> None:
    path.write_text(json.dumps(asdict(state), indent=2), encoding="utf-8")


def validate(state: RunState) -> dict[str, Any]:
    loan_ids = [row.get("LoanID", "") for row in state.loans]
    payment_ids = [row.get("PaymentID", "") for row in state.payments]
    incomplete = [
        row.get("LoanID", "")
        for row in state.loans
        if not loan_is_complete(row)
    ]
    field_coverage = {
        field_name: {
            "populated": sum(bool(clean(str(row.get(field_name, "")))) for row in state.loans),
            "missing": sum(not clean(str(row.get(field_name, ""))) for row in state.loans),
        }
        for field_name in LOAN_FIELDS
        if field_name not in {"LoanID", "ExtractionTimestamp"}
    }
    return {
        "field_coverage": field_coverage,
        "duplicate_loan_ids": sorted({x for x in loan_ids if x and loan_ids.count(x) > 1}),
        "duplicate_payment_ids": sorted({x for x in payment_ids if x and payment_ids.count(x) > 1}),
        "missing_detail_extractions": sorted(set(state.discovered_ids) - set(loan_ids)),
        "incomplete_loan_records": sorted(x for x in incomplete if x),
        "loans_without_ids": sum(not x for x in loan_ids),
        "payments_without_amount": sum(not row.get("Amount") for row in state.payments),
    }


def append_payoff_quote_snapshots(state: RunState) -> int:
    """Append one immutable quote-observation row per loan and run."""
    path = ROOT / "affirm_payoff_quotes.csv"
    existing_ids: set[str] = set()
    if path.exists():
        with path.open("r", newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                existing_ids.add(row.get("QuoteSnapshotID", ""))
    new_rows = []
    for loan in state.loans:
        snapshot_id = f"{state.run_id}|{loan.get('LoanID', '')}"
        if not loan.get("LoanID") or snapshot_id in existing_ids:
            continue
        new_rows.append({
            "QuoteSnapshotID": snapshot_id,
            "RunID": state.run_id,
            "LoanID": loan.get("LoanID", ""),
            "PayoffAmount": loan.get("PayoffAmount", ""),
            "QuoteRetrievedAt": loan.get("ExtractionTimestamp", ""),
            "QuoteStatus": loan.get("PayoffQuoteStatus", "not_exposed"),
            "OutstandingPrincipal": loan.get("OutstandingPrincipal", ""),
            "AccruedInterest": loan.get("AccruedInterest", ""),
            "PayoffFees": loan.get("PayoffFees", ""),
        })
    if new_rows:
        write_header = not path.exists() or path.stat().st_size == 0
        with path.open("a", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=PAYOFF_QUOTE_FIELDS)
            if write_header:
                writer.writeheader()
            writer.writerows(new_rows)
    return len(new_rows)


def export(state: RunState, validation: dict[str, Any]) -> None:
    exports = [
        ("affirm_loans.csv", LOAN_FIELDS, state.loans),
        ("affirm_payments.csv", PAYMENT_FIELDS, state.payments),
    ]
    for filename, fields, rows in exports:
        destination = ROOT / filename
        temporary = destination.with_name(f".{destination.name}.{os.getpid()}.tmp")
        try:
            with temporary.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.DictWriter(handle, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
            os.replace(temporary, destination)
        except PermissionError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise PermissionError(
                f"Cannot replace {destination.name}. Close the CSV in Excel or "
                "another application, then rerun with --resume. The existing "
                "export was not opened for truncation."
            ) from exc
        finally:
            if temporary.exists():
                temporary.unlink(missing_ok=True)
    history = [row for row in state.payments if row.get("PaymentType", "").lower() in {"paid", "adjustment", "processed"}]
    scheduled = [row for row in state.payments if row.get("PaymentType", "").lower() == "autopay"]
    for filename, rows in (("affirm_payment_history.csv", history), ("affirm_scheduled_payments.csv", scheduled)):
        destination = ROOT / filename
        temporary = destination.with_name(f".{destination.name}.{os.getpid()}.tmp")
        try:
            with temporary.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.DictWriter(handle, fieldnames=PAYMENT_FIELDS)
                writer.writeheader()
                writer.writerows(rows)
            os.replace(temporary, destination)
        except PermissionError as exc:
            temporary.unlink(missing_ok=True)
            raise PermissionError(f"Cannot replace {filename}. Close it in Excel and rerun with --resume.") from exc
        finally:
            temporary.unlink(missing_ok=True)
    quote_snapshots_added = append_payoff_quote_snapshots(state)
    summary = {
        "run_id": state.run_id,
        "payoff_quote_snapshots_added": quote_snapshots_added,
        "extraction_timestamp": stamp(),
        "loans_discovered": len(state.discovered_ids),
        "discovery": state.discovery,
        "loans_extracted": len(state.loans),
        "payment_records": len(state.payments),
        "failures": len(state.failures),
        "warnings": state.warnings,
        "validation": validation,
    }
    (ROOT / "affirm_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")


def load_state(path: Path) -> RunState:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return RunState(**raw)


def locate_affirm_page(context):
    """Avoid eager context.new_page() evaluation when an Affirm page already exists."""
    page = next((candidate for candidate in context.pages if "affirm.com" in candidate.url), None)
    return page if page is not None else context.new_page()


def _route_identifies_loan(url: str, loan_id: str) -> bool:
    """Affirm's current loan-detail route ends in the selected loan identifier."""
    try:
        segments = [
            unquote(segment) for segment in urlsplit(url).path.rstrip("/").split("/")
            if segment
        ]
    except ValueError:
        return False
    return len(segments) >= 2 and segments[-2:] == ["loans", loan_id]


def wait_for_matching_detail(page, loan_id: str, timeout_ms: int = 15000):
    """Wait until URL or panel metadata identifies the selected loan."""
    detail = page.locator(DETAIL_SELECTOR)
    detail.wait_for(state="visible", timeout=timeout_ms)
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        panel_text = detail.inner_text()
        current_url = getattr(page, "url", "")
        if _route_identifies_loan(current_url, loan_id):
            return detail, panel_text
        panel_id = detail.get_attribute("data-loan-id") or ""
        panel_label = detail.get_attribute("aria-label") or ""
        if panel_id == loan_id or loan_id in panel_label or loan_id in panel_text:
            return detail, panel_text
        time.sleep(0.25)
    raise RuntimeError(
        "The visible detail panel and current URL did not identify the selected loan. "
        "Refusing to associate potentially stale detail content with this loan."
    )


def read_detail_tabs(page, detail) -> tuple[str, str]:
    """Read the Details and Schedule tabs only; never open payment controls."""
    details_tab = page.locator("#details-tab")
    schedule_tab = page.locator("#schedule-tab")
    details_tab.wait_for(state="visible", timeout=10000)
    details_tab.click()
    page.wait_for_function(
        "() => document.querySelector('#details-tab')?.getAttribute('aria-selected') === 'true'",
        timeout=10000,
    )
    details_text = detail.inner_text()
    schedule_tab.click()
    page.wait_for_function(
        "() => document.querySelector('#schedule-tab')?.getAttribute('aria-selected') === 'true'",
        timeout=10000,
    )
    schedule_text = detail.inner_text()
    return details_text, schedule_text


def navigate_to_loans(page, logger: logging.Logger) -> bool:
    """Best-effort return to the loan list without masking the original result."""
    try:
        page.goto(AFFIRM_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1000)
        return True
    except Exception:
        logger.exception("Could not return to the loan list after processing a tile.")
        return False


def _safe_dom_structure(page, loan_id: str) -> dict[str, Any]:
    """Return allow-listed structural tokens, never page text or arbitrary attributes."""
    return page.locator(DETAIL_SELECTOR).evaluate(
        """(panel, selectedId) => {
            const safe = (value) => String(value || '')
                .replaceAll(selectedId, '<SELECTED_LOAN_ID>')
                .replace(/[A-Z0-9]{4}-[A-Z0-9]{4}/gi, '<LOAN_ID>')
                .slice(0, 100);
            const structural = (node) => ({
                tag: node.tagName.toLowerCase(),
                id: safe(node.getAttribute('id')),
                testid: safe(node.getAttribute('data-testid')),
                role: safe(node.getAttribute('role')),
                class_tokens: Array.from(node.classList || []).slice(0, 8).map(safe),
                aria_selected: node.getAttribute('aria-selected'),
                aria_expanded: node.getAttribute('aria-expanded'),
                attribute_names: Array.from(node.attributes || []).map(a => a.name).sort()
            });
            const matchingAttributes = [];
            const nodes = [];
            const visit = (node, depth) => {
                if (!node || node.nodeType !== Node.ELEMENT_NODE || depth > 4) return;
                for (const attr of Array.from(node.attributes || [])) {
                    if (attr.value && selectedId && attr.value.includes(selectedId)) {
                        matchingAttributes.push(attr.name);
                    }
                }
                nodes.push({depth, ...structural(node)});
                for (const child of Array.from(node.children || []).slice(0, 30)) visit(child, depth + 1);
            };
            visit(panel, 0);
            return {
                panel: structural(panel),
                selected_id_matches_attribute_names: Array.from(new Set(matchingAttributes)).sort(),
                selected_id_appears_in_visible_text: (panel.innerText || '').includes(selectedId),
                subtree: nodes.slice(0, 120)
            };
        }""",
        loan_id,
    )


def _safe_tile_structure(page, loan_id: str) -> dict[str, Any]:
    """Capture only allow-listed structural attributes from the clicked tile."""
    return page.locator(
        f'button[id="loan-{loan_id}"][data-testid^="loan-tile__"]'
    ).evaluate(
        """(node, selectedId) => {
            const safe = (value) => String(value || '')
                .replaceAll(selectedId, '<SELECTED_LOAN_ID>')
                .replace(/[A-Z0-9]{4}-[A-Z0-9]{4}/gi, '<LOAN_ID>')
                .slice(0, 100);
            return {
                tag: node.tagName.toLowerCase(),
                id: safe(node.getAttribute('id')),
                testid: safe(node.getAttribute('data-testid')),
                role: safe(node.getAttribute('role')),
                aria_selected: node.getAttribute('aria-selected'),
                aria_expanded: node.getAttribute('aria-expanded'),
                class_tokens: Array.from(node.classList || []).slice(0, 8).map(safe)
            };
        }""",
        loan_id,
    )


def run_diagnostics() -> int:
    """Inspect one opened detail panel without exporting or logging account data."""
    logger = configure_log()
    start_dedicated_chrome(logger)
    report: dict[str, Any] = {
        "captured_at": stamp(),
        "mode": "structure-only",
        "sensitive_values_recorded": False,
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(f"http://{DEBUG_HOST}:{DEBUG_PORT}")
        if not browser.contexts:
            raise RuntimeError("Dedicated Chrome started, but no browser context exists.")
        page = locate_affirm_page(browser.contexts[0])
        try:
            page.goto(AFFIRM_URL, wait_until="domcontentloaded", timeout=60000)
            page.locator(LOAN_TILE_SELECTOR).first.wait_for(timeout=30000)
            discovery = {}
            cards = discover_cards(page, report=discovery)
            report["discovery"] = discovery
            if not cards:
                raise RuntimeError("No visible loan tiles matched the historical selector.")
            # Clicking a loan tile only opens its read-only detail panel.
            tile = page.locator(
                f'button[id="loan-{cards[0]["loan_id"]}"][data-testid^="loan-tile__"]'
            )
            tile.click()
            panel = page.locator(DETAIL_SELECTOR)
            panel.wait_for(state="visible", timeout=20000)
            report["tile_count"] = len(cards)
            report["selected_tile"] = _safe_tile_structure(page, cards[0]["loan_id"])
            details_tab = page.locator("#details-tab")
            schedule_tab = page.locator("#schedule-tab")
            details_tab.click()
            page.wait_for_function(
                "() => document.querySelector('#details-tab')?.getAttribute('aria-selected') === 'true'",
                timeout=10000,
            )
            details_text = panel.inner_text()
            report["details_tab_label_evidence"] = field_label_evidence(details_text)
            report["details_tab_structure"] = _safe_dom_structure(page, cards[0]["loan_id"])
            schedule_tab.click()
            page.wait_for_function(
                "() => document.querySelector('#schedule-tab')?.getAttribute('aria-selected') === 'true'",
                timeout=10000,
            )
            report["schedule_tab_label_evidence"] = field_label_evidence(panel.inner_text())
            report["schedule_tab_structure"] = _safe_dom_structure(page, cards[0]["loan_id"])
            # The page may contain more than one selected tab widget. Read the
            # specific Schedule tab we just waited on instead of using a
            # page-wide locator that can trigger Playwright strict-mode errors.
            report["active_tab_after_capture"] = {
                "id": schedule_tab.get_attribute("id"),
                "aria_selected": schedule_tab.get_attribute("aria-selected"),
            }
            if report["active_tab_after_capture"]["aria_selected"] != "true":
                raise RuntimeError("Schedule tab was not selected after capture.")
            report["mode"] = "structure-and-field-labels-only"
            report["result"] = "panel-opened"
        except Exception as exc:
            # Error class only: exception messages can contain URLs or page data.
            report["result"] = "diagnostic-failed"
            report["error_type"] = type(exc).__name__
    DIAGNOSTICS_DIR.mkdir(parents=True, exist_ok=True)
    output = DIAGNOSTICS_DIR / f"structure_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Structure-only diagnostic saved to: {output}")
    print(json.dumps({k: v for k, v in report.items() if k != "detail_panel"}, indent=2))
    if "detail_panel" in report:
        print(json.dumps(report["detail_panel"], indent=2))
    return 0 if report.get("result") == "panel-opened" else 2


def run(resume: bool = False) -> int:
    logger = configure_log()
    checkpoint = ROOT / "affirm_checkpoint.json"
    if resume and checkpoint.exists():
        state = load_state(checkpoint)
        logger.info("Resuming run %s", state.run_id)
    else:
        state = RunState(run_id=datetime.now().strftime("%Y%m%dT%H%M%S"), started_at=stamp())

    start_dedicated_chrome(logger)
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(f"http://{DEBUG_HOST}:{DEBUG_PORT}")
        if not browser.contexts:
            raise RuntimeError("Dedicated Chrome started, but no browser context exists.")
        context = browser.contexts[0]
        page = locate_affirm_page(context)
        page.goto(AFFIRM_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)

        current_url = page.url.lower()
        body_text = clean(page.locator("body").inner_text())[:5000].lower()
        auth_signals = (
            "/signin" in current_url,
            "/login" in current_url,
            "sign in to affirm" in body_text,
            "log in to affirm" in body_text,
        )
        if any(auth_signals):
            folder = write_diagnostics(page, "authentication_required", logger)
            raise RuntimeError(
                "Affirm authentication appears to be required. Sign in manually "
                f"in the dedicated Chrome window, then rerun. Diagnostics: {folder}"
            )

        try:
            page.locator(LOAN_TILE_SELECTOR).first.wait_for(timeout=20000)
        except Exception as exc:
            folder = write_diagnostics(page, "loan_tile_selector_timeout", logger)
            raise RuntimeError(
                "The expected historical loan-tile selector was not found. "
                "No selector fallback was attempted. Inspect diagnostics locally "
                f"at {folder}, then update the selector based on the captured DOM."
            ) from exc

        discovery = {}
        cards = discover_cards(page, report=discovery)
        state.discovery = discovery
        if not cards:
            folder = write_diagnostics(page, "zero_visible_loan_tiles", logger)
            raise RuntimeError(
                "The selector matched no visible loan tiles. No empty export was "
                f"written. Inspect diagnostics at {folder}."
            )

        state.discovered_ids = [card["loan_id"] for card in cards]
        complete_by_id = {
            row["LoanID"]: row for row in state.loans
            if loan_is_complete(row)
        }
        incomplete_ids = {
            row.get("LoanID") for row in state.loans
            if row.get("LoanID") and not loan_is_complete(row)
        }
        if incomplete_ids:
            state.loans = [
                row for row in state.loans
                if row.get("LoanID") not in incomplete_ids
            ]
            # Discard associated checkpoint payments too; otherwise a retry
            # can append duplicate or stale events for the same loan.
            state.payments = [
                row for row in state.payments
                if row.get("LoanID") not in incomplete_ids
            ]
            state.warnings.append(
                "Removed incomplete checkpoint loan rows for retry: "
                + ", ".join(sorted(incomplete_ids))
            )
        completed = set(complete_by_id)

        for number, card in enumerate(cards, 1):
            if page.is_closed():
                state.warnings.append(
                    "Browser page closed unexpectedly; stopped without attempting "
                    "further loan interactions."
                )
                break
            loan_id = card["loan_id"]
            if loan_id in completed:
                continue
            try:
                tile = page.locator(
                    f'button[id="loan-{loan_id}"][data-testid^="loan-tile__"]'
                )
                tile.scroll_into_view_if_needed()
                tile.click()
                detail, _initial_detail_text = wait_for_matching_detail(page, loan_id)
                details_text, schedule_text = read_detail_tabs(page, detail)
                loan, payments = parse_detail(
                    loan_id, card, details_text, stamp(), schedule_text=schedule_text
                )
                if not loan_is_complete(loan):
                    raise RuntimeError(
                        "Detail panel did not yield required Merchant and RemainingBalance "
                        "fields; record was not marked complete."
                    )
                state.loans.append(loan)
                state.payments.extend(payments)
                state.failures = [
                    failure for failure in state.failures
                    if failure.get("loan_id") != loan_id
                ]
                completed.add(loan_id)
                logger.info(
                    "[%s/%s] Extracted loan %s (%s events)",
                    number, len(cards), loan_id, len(payments),
                )
            except Exception as exc:
                state.failures.append({
                    "loan_id": loan_id,
                    "error": f"{type(exc).__name__}: {exc}",
                })
                logger.exception("Failed to extract loan %s.", loan_id)
            finally:
                save_state(checkpoint, state)
                if page.is_closed():
                    state.warnings.append(
                        "Browser page closed unexpectedly; stopped before returning "
                        "to the loan list."
                    )
                    save_state(checkpoint, state)
                    break
                if not navigate_to_loans(page, logger):
                    state.warnings.append(
                        "Could not return to the loan list after processing "
                        f"loan {loan_id}; stopped to avoid acting on an unknown page."
                    )
                    save_state(checkpoint, state)
                    break

        validation = validate(state)
        export(state, validation)
        save_state(checkpoint, state)
        logger.info(
            "Run finished: %s loans extracted, %s payment records, %s failures.",
            len(state.loans), len(state.payments), len(state.failures),
        )
        if (state.failures or validation["missing_detail_extractions"]
                or validation["incomplete_loan_records"]
                or not state.discovery.get("discovery_complete", False)):
            return 2
        return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only Affirm loan exporter")
    parser.add_argument("--resume", action="store_true", help="resume from affirm_checkpoint.json")
    parser.add_argument(
        "--diagnose", action="store_true",
        help="open the first loan detail and save a structure-only DOM report; no exports",
    )
    parser.add_argument(
        "--offline-parse", metavar="FILE",
        help="parse a saved plain-text detail fixture without opening Chrome",
    )
    args = parser.parse_args()
    if args.offline_parse:
        detail_text = Path(args.offline_parse).read_text(encoding="utf-8")
        loan, payments = parse_detail(
            "SYNTHETIC-LOAN", {"merchant": "", "next_amount": "", "next_date": ""},
            detail_text, stamp(),
        )
        print(json.dumps({"loan": loan, "payment_count": len(payments)}, indent=2))
        return
    if args.diagnose:
        raise SystemExit(run_diagnostics())
    raise SystemExit(run(resume=args.resume))


if __name__ == "__main__":
    main()
