"""Deterministic invoice extraction for Indian GST invoices.

This is the keyless fallback (and the eval baseline). When an LLM key is
configured, the LangChain chain in ``ai_service`` produces the same schema
and this parser's output is used as a cross-check: disagreements on money
fields force human review instead of silently trusting either side.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9]Z[A-Z0-9]\b")
DATE_PATTERNS = [
    (re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"), "%Y-%m-%d"),
    (re.compile(r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{4})\b"), None),  # dd/mm/yyyy
    (re.compile(r"\b(\d{1,2}[- ][A-Za-z]{3,9}[- ]\d{4})\b"), None),
]
AMOUNT = r"(?:Rs\.?|INR|₹)?\s*([\d,]+(?:\.\d{1,2})?)\s*(lakh|lac|crore|cr)?"


def parse_amount(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    m = re.search(AMOUNT, raw, re.I)
    if not m:
        return None
    try:
        value = Decimal(m.group(1).replace(",", ""))
    except InvalidOperation:
        return None
    unit = (m.group(2) or "").lower()
    if unit in ("lakh", "lac"):
        value *= Decimal("100000")
    elif unit in ("crore", "cr"):
        value *= Decimal("10000000")
    return value.quantize(Decimal("0.01"))


def parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    for pattern, fmt in DATE_PATTERNS:
        m = pattern.search(raw)
        if not m:
            continue
        text = m.group(1).replace("/", "-")
        for candidate in (fmt, "%d-%m-%Y", "%d-%b-%Y", "%d %b %Y",
                          "%d-%B-%Y", "%d %B %Y"):
            if not candidate:
                continue
            try:
                return datetime.strptime(text, candidate).date()
            except ValueError:
                continue
    return None


def _labelled(text: str, labels: list[str]) -> str | None:
    for label in labels:
        m = re.search(rf"(?im)^\s*{label}\s*[:\-]\s*(.+?)\s*$", text)
        if m:
            return m.group(1).strip()
    return None


def _money_field(text: str, labels: list[str]) -> Decimal | None:
    for label in labels:
        m = re.search(rf"(?im){label}[^\n:]*[:\-]\s*{AMOUNT}", text)
        if m:
            return parse_amount(m.group(0).split(":", 1)[-1])
    return None


def extract_invoice(text: str) -> dict:
    """Extract structured fields + per-field confidence from invoice text."""
    text = text or ""
    confidence: dict[str, float] = {}
    warnings: list[str] = []

    invoice_number = _labelled(text, [r"Invoice\s*(?:No\.?|Number|#)",
                                      r"Bill\s*(?:No\.?|Number)"])
    confidence["invoice_number"] = 0.97 if invoice_number else 0.0

    invoice_date = parse_date(_labelled(text, [r"Invoice\s*(?:Date|Dt\.?)", r"Date", r"Dt\.?"]))
    due_date = parse_date(_labelled(text, [r"Due\s*(?:Date|Dt\.?)", r"Payment\s*Due"]))
    confidence["invoice_date"] = 0.95 if invoice_date else 0.0
    confidence["due_date"] = 0.95 if due_date else 0.0

    seller_name = _labelled(text, [r"Seller", r"From", r"Supplier"])
    buyer_name = _labelled(text, [r"Bill\s*To", r"Buyer", r"Customer",
                                  r"Billed\s*To"])
    confidence["seller_name"] = 0.9 if seller_name else 0.0
    confidence["buyer_name"] = 0.9 if buyer_name else 0.0

    gstins = GSTIN_RE.findall(text.upper())
    seller_gstin = buyer_gstin = None
    seller_line = _labelled(text, [r"Seller\s*GSTIN", r"Supplier\s*GSTIN"])
    buyer_line = _labelled(text, [r"Buyer\s*GSTIN", r"Customer\s*GSTIN",
                                  r"GSTIN\s*\(Buyer\)"])
    if seller_line and GSTIN_RE.search(seller_line.upper()):
        seller_gstin = GSTIN_RE.search(seller_line.upper()).group(0)
    if buyer_line and GSTIN_RE.search(buyer_line.upper()):
        buyer_gstin = GSTIN_RE.search(buyer_line.upper()).group(0)
    remaining = [g for g in gstins if g not in (seller_gstin, buyer_gstin)]
    if seller_gstin is None and remaining:
        seller_gstin = remaining.pop(0)
    if buyer_gstin is None and remaining:
        buyer_gstin = remaining.pop(0)
    confidence["seller_gstin"] = 0.98 if seller_gstin else 0.0
    confidence["buyer_gstin"] = 0.9 if buyer_gstin else 0.0

    subtotal = _money_field(text, [r"Taxable\s*Value", r"Sub\s*-?\s*total",
                                   r"Subtotal"])
    cgst = _money_field(text, [r"CGST"])
    sgst = _money_field(text, [r"SGST", r"UTGST"])
    igst = _money_field(text, [r"IGST"])
    total = _money_field(text, [r"Grand\s*Total", r"Total\s*Amount",
                                r"Amount\s*Payable", r"Invoice\s*Value",
                                r"Total"])
    for name, value in [("subtotal", subtotal), ("cgst", cgst),
                        ("sgst", sgst), ("igst", igst), ("total", total)]:
        confidence[name] = 0.95 if value is not None else 0.0

    hsn_codes = sorted(set(re.findall(r"(?i)HSN(?:/SAC)?\s*[:\-]?\s*(\d{4,8})",
                                      text)))
    confidence["hsn_codes"] = 0.9 if hsn_codes else 0.0

    if subtotal is not None and total is not None:
        taxes = sum(v for v in (cgst, sgst, igst) if v is not None)
        if abs((subtotal + taxes) - total) > Decimal("1.00"):
            warnings.append(
                f"total {total} != subtotal {subtotal} + taxes {taxes}")
            confidence["total"] = min(confidence["total"], 0.55)
    if igst is not None and (cgst is not None or sgst is not None):
        warnings.append("both IGST and CGST/SGST present")
    if due_date and invoice_date and due_date < invoice_date:
        warnings.append("due date before invoice date")
        confidence["due_date"] = 0.5
    for required in ("invoice_number", "buyer_name", "total"):
        if confidence[required] == 0.0:
            warnings.append(f"missing required field: {required}")

    scored = [v for v in confidence.values() if v > 0]
    overall = round(sum(scored) / len(confidence), 3) if confidence else 0.0
    needs_review = bool(warnings) or overall < 0.75 or total is None

    def dec(v):
        return str(v) if v is not None else None

    return {
        "invoice_number": invoice_number,
        "invoice_date": invoice_date.isoformat() if invoice_date else None,
        "due_date": due_date.isoformat() if due_date else None,
        "seller_name": seller_name,
        "seller_gstin": seller_gstin,
        "buyer_name": buyer_name,
        "buyer_gstin": buyer_gstin,
        "subtotal": dec(subtotal), "cgst": dec(cgst), "sgst": dec(sgst),
        "igst": dec(igst), "total": dec(total),
        "currency": "INR",
        "hsn_codes": hsn_codes,
        "confidence": confidence,
        "overall_confidence": overall,
        "needs_review": needs_review,
        "warnings": warnings,
        "engine": "rules-fallback",
    }
