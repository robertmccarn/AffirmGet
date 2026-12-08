"""Transparent discounted-cash-flow estimate for visible future Affirm AutoPay events.

This is an estimate, not an Affirm payoff quote. It uses nominal APR divided by
365 as a daily discount rate and does not assume access to principal or payoff
adjustments that the UI does not expose.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any


METHOD = "daily_apr_discount_nominal_365"


def _parse_apr(value: str | None) -> Decimal | None:
    match = re.search(r"(\d+(?:\.\d+)?)\s*%", value or "")
    if not match:
        return None
    try:
        rate = Decimal(match.group(1)) / Decimal("100")
    except InvalidOperation:
        return None
    return rate if Decimal("0") <= rate < Decimal("2") else None


def _parse_valuation_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _parse_payment_date(value: str, valuation_date: date) -> date | None:
    normalized = re.sub(r"\\s+", " ", (value or "").strip().replace(",", " "))
    for fmt in ("%b %d %Y", "%B %d %Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            parsed = datetime.strptime(normalized, fmt).date()
            return parsed
        except ValueError:
            pass
    for fmt in ("%b %d", "%B %d"):
        try:
            partial = datetime.strptime(normalized, fmt)
            candidate = date(valuation_date.year, partial.month, partial.day)
            if candidate < valuation_date:
                candidate = date(valuation_date.year + 1, partial.month, partial.day)
            return candidate
        except ValueError:
            pass
    return None


def _parse_money(value: str | None) -> Decimal | None:
    match = re.search(r"\\$([\\d,]+(?:\\.\\d{1,2})?)", value or "")
    if not match:
        return None
    try:
        return Decimal(match.group(1).replace(",", ""))
    except InvalidOperation:
        return None


def estimate_payoff(
    apr_text: str | None,
    payments: list[dict[str, Any]],
    valuation_date: str | None,
) -> dict[str, str]:
    """Discount future positive AutoPay amounts to the valuation date.

    Only explicitly classified AutoPay events are included. Paid, Processed,
    Adjustment, and other historical ledger events are excluded.
    """
    as_of = _parse_valuation_date(valuation_date)
    rate = _parse_apr(apr_text)
    result = {
        "amount": "",
        "valuation_date": as_of.isoformat() if as_of else "",
        "method": METHOD,
        "confidence": "unavailable",
        "future_payment_count": "0",
    }
    if as_of is None or rate is None:
        return result

    cashflows: list[tuple[date, Decimal]] = []
    for row in payments:
        if (row.get("PaymentType") or "").casefold() != "autopay":
            continue
        payment_date = _parse_payment_date(str(row.get("PaymentDate") or ""), as_of)
        payment_amount = _parse_money(str(row.get("Amount") or ""))
        if payment_date is None or payment_amount is None or payment_amount <= 0:
            continue
        if payment_date < as_of:
            continue
        cashflows.append((payment_date, payment_amount))

    cashflows.sort(key=lambda item: item[0])
    result["future_payment_count"] = str(len(cashflows))
    if not cashflows:
        return result

    daily_rate = rate / Decimal("365")
    present_value = Decimal("0")
    for payment_date, payment_amount in cashflows:
        days = Decimal((payment_date - as_of).days)
        # Decimal exponentiation keeps calculations reproducible and avoids
        # binary floating-point drift before cent rounding.
        discount_factor = (Decimal("1") + daily_rate) ** days
        present_value += payment_amount / discount_factor

    result["amount"] = str(
        present_value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    )
    # The schedule may omit hidden adjustments or other payoff mechanics.
    # "Indicative" is deliberately conservative, even with complete inputs.
    result["confidence"] = "indicative"
    return result
