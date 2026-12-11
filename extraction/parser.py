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
    (re.compile(r"\b(\d{1,2}\.\d{1,2}\.\d{4})\b"), None),  # dd.mm.yyyy
    (re.compile(r"\b(\d{1,2}(?:st|nd|rd|th)?[- ][A-Za-z]{3,9}\.?[- ]\d{4})\b"),
     None),  # 5-Jan-2026 / 5 January 2026 / 5th January 2026
    (re.compile(r"\b([A-Za-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})\b"),
     None),  # January 5, 2026
]
# Named groups so _money_field can read the amount it actually matched
# instead of re-searching the matched text (which would find e.g. the "9"
# in "CGST @9% - 900"). The trailing \b stops units matching word prefixes:
# "500 credit" is 500, not 500 crore; "5 lacquer" is 5, not 5 lakh.
AMOUNT = (r"(?:Rs\.?|INR|₹)?\s*(?P<paren_open>\()?\s*"
          r"(?P<value>-?(?:[\d,]+(?:\.\d+)?|\.\d+))\s*(?P<paren_close>\))?"
          r"(?:\s*(?P<unit>lakhs?|lacs?|crores?|cr)\b)?")


def _amount_from_match(m: re.Match) -> Decimal | None:
    try:
        value = Decimal(m.group("value").replace(",", ""))
    except InvalidOperation:
        return None
    if m.group("paren_open") and m.group("paren_close"):
        value = -abs(value)  # accounting-style negative: (1,000)
    unit = (m.group("unit") or "").lower()
    if unit.startswith(("lakh", "lac")):
        value *= Decimal("100000")
    elif unit.startswith(("crore", "cr")):
        value *= Decimal("10000000")
    try:
        return value.quantize(Decimal("0.01"))
    except InvalidOperation:  # absurd digit counts overflow the context
        return None


def parse_amount(raw: str | None) -> Decimal | None:
    if not raw or not isinstance(raw, str):
        return None
    m = re.search(AMOUNT, raw, re.I)
    return _amount_from_match(m) if m else None


def parse_date(raw: str | None) -> date | None:
    if not raw or not isinstance(raw, str):
        return None
    for pattern, fmt in DATE_PATTERNS:
        m = pattern.search(raw)
        if not m:
            continue
        text = m.group(1).replace("/", "-").replace(",", "")
        text = re.sub(r"(?i)(\d)(?:st|nd|rd|th)\b", r"\1", text)
        if re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{4}", text):
            text = text.replace(".", "-")  # dd.mm.yyyy
        else:
            text = text.replace(".", "")  # abbreviated month: "Jan. 5 2026"
        for candidate in (fmt, "%d-%m-%Y", "%d-%b-%Y", "%d %b %Y",
                          "%d-%B-%Y", "%d %B %Y", "%b %d %Y", "%B %d %Y"):
            if not candidate:
                continue
            try:
                return datetime.strptime(text, candidate).date()
            except ValueError:
                continue
    return None


def _labelled(text: str, labels: list[str]) -> str | None:
    for label in labels:
        m = re.search(rf"(?im)^\s*{label}\s*[:\-#]\s*(.+?)\s*$", text)
        if m:
            return m.group(1).strip()
    return None


def _money_field(text: str, labels: list[str]) -> Decimal | None:
    for label in labels:
        # \b so bare "Total" cannot match inside "Subtotal".
        m = re.search(rf"(?im)\b{label}[^\n:]*[:\-]\s*{AMOUNT}", text)
        if m:
            return _amount_from_match(m)
    # Tabular layout (typical of extracted PDF text): no colon, amount is
    # the last thing on the label's line, e.g. "CGST @9% 9,000".
    for label in labels:
        m = re.search(rf"(?im)^\s*{label}\b[^\n:]*?\s+{AMOUNT}\s*$",
                      text)
        if m:
            return _amount_from_match(m)
    return None


def _date_field(text: str, labels: list[str]) -> date | None:
    parsed = parse_date(_labelled(text, labels))
    if parsed:
        return parsed
    for label in labels:  # tabular layout: "Invoice Date 05/01/2026"
        m = re.search(rf"(?im)^\s*{label}\s+(.+?)\s*$", text)
        if m:
            parsed = parse_date(m.group(1))
            if parsed:
                return parsed
    return None


def _clean_name(name: str | None) -> str | None:
    """Drop a GSTIN (and its label) sharing the name line, collapse spaces."""
    if not name:
        return name
    name = re.sub(GSTIN_RE.pattern, "", name, flags=re.I)
    name = re.sub(r"(?i)\bGSTIN\s*[:\-]?\s*$", "", name.strip())
    name = re.sub(r"\s+", " ", name).strip(" ,-")
    return name or None


def extract_invoice(text: str) -> dict:
    """Extract structured fields + per-field confidence from invoice text."""
    text = text if isinstance(text, str) else ""
    confidence: dict[str, float] = {}
    warnings: list[str] = []

    invoice_number = _labelled(
        text, [r"(?:Tax\s+|GST\s+)?Invoice\s*(?:No\.?|Number)",
               r"Bill\s*(?:No\.?|Number)", r"Invoice"])
    if not invoice_number:  # tabular layout: "Invoice No AB-123"
        m = re.search(r"(?im)^\s*(?:Tax\s+|GST\s+)?(?:Invoice|Bill)\s*"
                      r"(?:No\.?|Number)\s+(\S+)", text)
        invoice_number = m.group(1) if m else None
    confidence["invoice_number"] = 0.97 if invoice_number else 0.0

    invoice_date = _date_field(
        text, [r"Invoice\s*(?:Date|Dt\.?)", r"Bill\s*(?:Date|Dt\.?)",
               r"Dated", r"Date", r"Dt\.?"])
    due_date = _date_field(
        text, [r"Due\s*(?:Date|Dt\.?)", r"Payment\s*Due(?:\s*Date)?",
               r"Due\s*On", r"Pay\s*By"])
    confidence["invoice_date"] = 0.95 if invoice_date else 0.0
    confidence["due_date"] = 0.95 if due_date else 0.0

    seller_raw = _labelled(
        text, [r"Seller(?:\s*Name)?", r"Supplier(?:\s*Name)?",
               r"Vendor(?:\s*Name)?", r"Sold\s*By", r"From"])
    buyer_raw = _labelled(
        text, [r"Bill\s*To", r"Billed\s*To", r"Buyer(?:\s*Name)?",
               r"Customer(?:\s*Name)?", r"Purchaser(?:\s*Name)?",
               r"Consignee(?:\s*Name)?"])
    if not buyer_raw:  # tabular layout: "Bill To Pune Auto Components Ltd"
        m = re.search(r"(?im)^\s*(?:Bill\s*To|Billed\s*To)\s+"
                      r"(?=[A-Z0-9\u0900-\u097F])(.+?)\s*$", text)
        buyer_raw = m.group(1) if m else None
    seller_name = _clean_name(seller_raw)
    buyer_name = _clean_name(buyer_raw)
    confidence["seller_name"] = 0.9 if seller_name else 0.0
    confidence["buyer_name"] = 0.9 if buyer_name else 0.0

    gstins = GSTIN_RE.findall(text.upper())
    seller_gstin = buyer_gstin = None
    seller_line = _labelled(
        text, [r"Seller\s*(?:GSTIN|GST\s*No\.?)",
               r"Supplier\s*(?:GSTIN|GST\s*No\.?)",
               r"GSTIN\s*\(\s*(?:Seller|Supplier)\s*\)"])
    buyer_line = _labelled(
        text, [r"Buyer\s*(?:GSTIN|GST\s*No\.?)",
               r"Customer\s*(?:GSTIN|GST\s*No\.?)",
               r"GSTIN\s*\(\s*(?:Buyer|Customer)\s*\)"])
    if seller_line and GSTIN_RE.search(seller_line.upper()):
        seller_gstin = GSTIN_RE.search(seller_line.upper()).group(0)
    if buyer_line and GSTIN_RE.search(buyer_line.upper()):
        buyer_gstin = GSTIN_RE.search(buyer_line.upper()).group(0)
    # A GSTIN sharing the Seller/Bill-To line belongs to that party,
    # regardless of which line appears first in the document.
    for raw, attr in ((seller_raw, "seller"), (buyer_raw, "buyer")):
        if raw and GSTIN_RE.search(raw.upper()):
            found = GSTIN_RE.search(raw.upper()).group(0)
            if attr == "seller" and seller_gstin is None:
                seller_gstin = found
            elif attr == "buyer" and buyer_gstin is None:
                buyer_gstin = found
    remaining = [g for g in gstins if g not in (seller_gstin, buyer_gstin)]
    if seller_gstin is None and remaining:
        seller_gstin = remaining.pop(0)
    if buyer_gstin is None and remaining:
        buyer_gstin = remaining.pop(0)
    confidence["seller_gstin"] = 0.98 if seller_gstin else 0.0
    confidence["buyer_gstin"] = 0.9 if buyer_gstin else 0.0

    subtotal = _money_field(text, [r"Taxable\s*Value", r"Taxable\s*Amount",
                                   r"Sub\s*-?\s*total", r"Subtotal"])
    cgst = _money_field(text, [r"CGST"])
    sgst = _money_field(text, [r"SGST", r"UTGST"])
    igst = _money_field(text, [r"IGST"])
    total = _money_field(text, [
        r"Grand\s*Total", r"Invoice\s*Total", r"Total\s*Amount",
        r"Amount\s*Payable", r"Total\s*Payable", r"Net\s*Payable",
        r"Balance\s*Due", r"Amount\s*Due", r"Invoice\s*Value",
        # Bare "Total", but not "Total Tax/Discount/Qty/...".
        r"Total(?!\s*(?:Tax|Discount|Qty|Quantity|Items?|Weight|GST|"
        r"CGST|SGST|IGST)\b)"])
    for name, value in [("subtotal", subtotal), ("cgst", cgst),
                        ("sgst", sgst), ("igst", igst), ("total", total)]:
        confidence[name] = 0.95 if value is not None else 0.0

    # Reconciliation-only lines: not part of the output schema, but they
    # legitimately explain subtotal -> total, so they must not raise a
    # false mismatch warning.
    total_tax = _money_field(text, [r"Total\s*Tax", r"Total\s*GST"])
    discount = _money_field(text, [r"Discount"])
    round_off = _money_field(text, [r"Round\s*-?\s*Off", r"Rounding"])

    hsn_codes = sorted({code.replace(".", "") for code in re.findall(
        r"(?i)\b(?:HSN(?:\s*/\s*SAC)?|SAC)\s*(?:Code)?\s*[:\-]?\s*"
        r"(\d{4}(?:\.\d{2}){0,2}|\d{4,8})(?!\d)", text)})
    confidence["hsn_codes"] = 0.9 if hsn_codes else 0.0

    if subtotal is not None and total is not None:
        taxes = sum(v for v in (cgst, sgst, igst) if v is not None)
        if taxes == 0 and total_tax is not None:
            taxes = total_tax  # only when no CGST/SGST/IGST split is given
        expected = subtotal + taxes
        adjustments = []
        if discount is not None:
            expected -= abs(discount)
            adjustments.append(f"discount {abs(discount)}")
        if round_off is not None:
            expected += round_off
            adjustments.append(f"round-off {round_off}")
        if abs(expected - total) > Decimal("1.00"):
            suffix = (f" ({', '.join(adjustments)})" if adjustments else "")
            warnings.append(
                f"total {total} != subtotal {subtotal} + taxes {taxes}"
                f"{suffix}")
            confidence["total"] = min(confidence["total"], 0.55)
    if igst is not None and (cgst is not None or sgst is not None):
        # Intra-state (CGST+SGST) and inter-state (IGST) cannot both apply.
        warnings.append("both IGST and CGST/SGST present")
        for name in ("cgst", "sgst", "igst"):
            if confidence[name]:
                confidence[name] = min(confidence[name], 0.6)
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
