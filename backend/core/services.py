"""Domain services: ageing, buyer risk, reconciliation, follow-up agent.

Kept framework-light and unit-testable: pure functions over model instances
or plain dicts, no HTTP anywhere in this module.
"""

import difflib
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from typing import TypedDict

from django.utils import timezone


class FollowUpState(TypedDict, total=False):
    level: int
    days_overdue: int
    subject: str
    body: str
    requires_approval: bool

BUCKETS = ["current", "1-30", "31-60", "61-90", "90+"]


def _safe_decimal(amount) -> Decimal:
    """Display-safe Decimal: garbage/NaN/Inf/bool/list/dict -> 0."""
    if amount is None or isinstance(amount, bool) or \
            isinstance(amount, (list, tuple, dict, set)):
        return Decimal("0")
    try:
        value = Decimal(str(amount).replace(",", "").strip() or "0")
    except (InvalidOperation, ValueError):
        return Decimal("0")
    return value if value.is_finite() else Decimal("0")


def indian_format(amount) -> str:
    """12345678 -> '1,23,45,678' (Indian digit grouping).

    Paise are rounded half-up to 2dp; unparseable input formats as '0'
    rather than crashing a dashboard/KPI render.
    """
    value = _safe_decimal(amount).quantize(Decimal("0.01"),
                                           rounding=ROUND_HALF_UP)
    sign = "-" if value < 0 else ""
    whole = int(abs(value))
    paise = int((abs(value) - whole) * 100)
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts + [tail])
    return f"{sign}{s}" + (f".{paise:02d}" if paise else "")


def compact_inr(amount) -> str:
    """₹ formatting for KPI cards: ₹1.24 Cr / ₹38.5 L / ₹72,400.

    Negatives render as -₹1.42 Cr (sign before the symbol); garbage -> ₹0.
    """
    value = float(_safe_decimal(amount))
    sign = "-" if value < 0 else ""
    magnitude = abs(value)
    if magnitude >= 1e7:
        return f"{sign}₹{magnitude / 1e7:.2f} Cr"
    if magnitude >= 1e5:
        return f"{sign}₹{magnitude / 1e5:.1f} L"
    return f"{sign}₹{indian_format(magnitude)}"


def ageing_buckets(invoices, today: date | None = None) -> dict:
    today = today or timezone.localdate()
    out = {b: {"amount": Decimal("0"), "count": 0} for b in BUCKETS}
    for inv in invoices:
        balance = inv.balance
        if balance <= 0 or not inv.due_date:
            continue
        overdue = (today - inv.due_date).days
        bucket = ("current" if overdue <= 0 else "1-30" if overdue <= 30
                  else "31-60" if overdue <= 60 else "61-90" if overdue <= 90
                  else "90+")
        out[bucket]["amount"] += balance
        out[bucket]["count"] += 1
    return out


def dso_days(invoices, payments, today: date | None = None) -> float | None:
    """Days sales outstanding over the trailing 90 days."""
    today = today or timezone.localdate()
    window_start = today - timedelta(days=90)
    credit_sales = sum(inv.total for inv in invoices
                       if inv.invoice_date and inv.invoice_date >= window_start)
    receivable = sum(inv.balance for inv in invoices if inv.balance > 0)
    if credit_sales <= 0:
        return None
    return round(float(receivable) / float(credit_sales) * 90, 1)


def buyer_risk(buyer, invoices, payments, today: date | None = None) -> dict:
    """Explainable rule-based risk score 0 (safe) .. 100 (dangerous).

    Every point is attributable to a named factor so an accountant can see
    *why* — a black-box ML score would not be trusted with credit decisions
    at this data scale, and we say so in the README.
    """
    today = today or timezone.localdate()
    factors = []
    score = 0
    own = [i for i in invoices if i.buyer_id == buyer.id]
    open_invoices = [i for i in own if i.balance > 0]
    overdue = [i for i in open_invoices if i.due_date and i.due_date < today]
    if overdue:
        worst = max((today - i.due_date).days for i in overdue)
        points = min(40, 10 + worst // 3)
        score += points
        factors.append({"factor": f"{len(overdue)} overdue invoice(s), "
                                  f"worst {worst} days", "points": points})
    outstanding = sum((i.balance for i in open_invoices), Decimal("0"))
    if outstanding > Decimal("500000"):
        score += 15
        factors.append({"factor": "outstanding above ₹5 lakh", "points": 15})
    elif outstanding > Decimal("100000"):
        score += 8
        factors.append({"factor": "outstanding above ₹1 lakh", "points": 8})
    paid = [i for i in own if i.balance <= 0 and i.total > 0]
    late_paid = 0
    for inv in paid:
        last = max((p.paid_on for p in payments if p.invoice_id == inv.id),
                   default=None)
        if last and inv.due_date and last > inv.due_date:
            late_paid += 1
    if paid and late_paid:
        points = round(25 * late_paid / len(paid))
        score += points
        factors.append({"factor": f"paid late on {late_paid}/{len(paid)} "
                                  f"settled invoices", "points": points})
    if not paid and open_invoices:
        score += 10
        factors.append({"factor": "no settled-invoice history yet",
                        "points": 10})
    score = min(100, score)
    band = "low" if score < 30 else "medium" if score < 60 else "high"
    return {"buyer": buyer.name, "score": score, "band": band,
            "outstanding": str(outstanding), "factors": factors}


_COMPANY_SUFFIXES = {"ltd", "limited", "pvt", "private", "llp", "inc",
                     "co", "company", "corp", "corporation"}


def _norm_name(s) -> str:
    """Lowercase, punctuation -> space, drop company suffixes.

    'Pune Auto-Components, Ltd.' and 'PUNE AUTO COMPONENTS LIMITED'
    both normalise to 'pune auto components'.
    """
    tokens = re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).split()
    kept = [t for t in tokens if t not in _COMPANY_SUFFIXES]
    return " ".join(kept or tokens)


def _name_similarity(a: str, b: str) -> float:
    a_n, b_n = _norm_name(a), _norm_name(b)
    if not a_n or not b_n:
        return 0.0
    if a_n in b_n or b_n in a_n:
        return 0.95
    return difflib.SequenceMatcher(None, a_n, b_n).ratio()


def match_transaction(txn, open_invoices) -> dict:
    """Score a bank/UPI credit against open invoices.

    Signals: exact balance amount, UTR/reference containing the invoice
    number, payer-name similarity to buyer, date plausibility. Returns the
    best candidate with reasons — never auto-applies below 0.85 confidence.

    Overpayments (amount > balance) are capped below the 0.5 suggestion
    floor: they cannot be applied as-is, so suggesting them only creates
    a dead-end confirm that fails. They stay unmatched for manual review
    with the reason recorded. Ties break deterministically: earliest due
    date first (oldest debt), then lowest invoice id.
    """
    best = {"invoice": None, "confidence": 0.0, "reasons": []}
    amount = getattr(txn, "amount", None)
    if amount is None or not _safe_decimal(amount) > 0:
        return best
    amount = _safe_decimal(amount)
    ref_blob = f"{getattr(txn, 'reference', '') or ''} " \
               f"{getattr(txn, 'narration', '') or ''}".lower()
    best_key = None
    for inv in open_invoices:
        if inv.balance <= 0:
            continue
        score, reasons = 0.0, []
        overpay = amount > inv.balance
        if amount == inv.balance:
            score += 0.45
            reasons.append("amount equals outstanding balance")
        elif amount < inv.balance:
            score += 0.2
            reasons.append("amount is a plausible part-payment")
        else:
            reasons.append("amount exceeds outstanding balance "
                           "(overpayment — manual review)")
        inv_no = (inv.invoice_number or "").lower()
        if inv_no and re.search(
                r"(?<![a-z0-9])" + re.escape(inv_no) + r"(?![a-z0-9])",
                ref_blob):
            score += 0.35
            reasons.append("reference/narration contains invoice number")
        buyer_name = inv.buyer.name if inv.buyer else inv.buyer_name_raw
        sim = max(_name_similarity(txn.narration, buyer_name),
                  _name_similarity(getattr(txn, "payer_name", ""), buyer_name))
        if sim >= 0.6:
            score += 0.3 * sim
            reasons.append(f"payer name similarity {sim:.0%}")
        txn_date = getattr(txn, "txn_date", None)
        if inv.due_date and txn_date and \
                txn_date >= inv.due_date - timedelta(days=60):
            score += 0.05
            reasons.append("date within plausible payment window")
        score = min(1.0, round(score, 3))
        if overpay:
            score = min(score, 0.49)
        due_ordinal = inv.due_date.toordinal() if inv.due_date else 10 ** 9
        key = (score, -due_ordinal, -(inv.id or 0))
        if best_key is None or key > best_key:
            best_key = key
            best = {"invoice": inv, "confidence": score, "reasons": reasons}
    return best


ESCALATION = {
    1: ("Friendly reminder", "a gentle nudge"),
    2: ("Payment reminder", "a firm follow-up"),
    3: ("Overdue notice", "a formal overdue notice citing the MSMED Act "
        "45-day payment norm"),
    4: ("Final notice before escalation", "a final notice mentioning "
        "MSME Samadhaan / ODR dispute options"),
}


def draft_followup(invoice, level: int) -> dict:
    """Escalating reminder draft via a LangGraph state machine.

    Graph: assess -> tone -> compose -> guardrail. The guardrail node is
    the point: drafts are NEVER auto-sent; a human approves in the UI.
    Deterministic templates keep it keyless; an LLM can replace `compose`
    behind the same graph when a key is configured.

    ``level`` 0 = auto by days overdue; 1-4 explicit. Anything else
    (5, -1, "x", 2.5, None, bool, list...) raises ValueError — callers
    turn that into a 400/error dict instead of a KeyError 500.
    """
    if isinstance(level, bool):
        raise ValueError("level must be an integer 0-4")
    if isinstance(level, str) and level.strip().isdigit():
        level = int(level.strip())
    if not isinstance(level, int) or not 0 <= level <= 4:
        raise ValueError("level must be an integer 0-4")
    from langgraph.graph import END, StateGraph

    def assess(state: FollowUpState) -> FollowUpState:
        days = invoice.days_overdue
        auto = 1 if days <= 7 else 2 if days <= 30 else 3 if days <= 60 else 4
        return {"level": level or auto, "days_overdue": days}

    def compose(state: FollowUpState) -> FollowUpState:
        lvl = state["level"]
        title, _tone = ESCALATION[lvl]
        buyer = invoice.buyer.name if invoice.buyer else invoice.buyer_name_raw
        subject = (f"{title}: Invoice {invoice.invoice_number} — "
                   f"₹{indian_format(invoice.balance)} outstanding")
        lines = [
            f"Dear {buyer},",
            "",
            f"This is regarding invoice {invoice.invoice_number} dated "
            f"{invoice.invoice_date}, due on {invoice.due_date}. "
            f"An amount of ₹{indian_format(invoice.balance)} remains "
            f"outstanding ({state['days_overdue']} days overdue).",
        ]
        if lvl >= 3:
            lines.append(
                "Under the MSMED Act, payments to micro and small "
                "enterprises are due within 45 days of acceptance. We "
                "request immediate settlement to avoid escalation.")
        if lvl >= 4:
            lines.append(
                "If payment is not received within 7 days, we will "
                "initiate a claim through the MSME Samadhaan / ODR portal "
                "with the invoice and delivery evidence on record.")
        lines += ["", "Please share the UTR/reference once paid so we can "
                      "reconcile promptly.", "", "Regards,",
                  invoice.organization.name]
        return {"subject": subject, "body": "\n".join(lines)}

    def guardrail(state: FollowUpState) -> FollowUpState:
        return {"requires_approval": True}

    graph = StateGraph(FollowUpState)
    graph.add_node("assess", assess)
    graph.add_node("compose", compose)
    graph.add_node("guardrail", guardrail)
    graph.set_entry_point("assess")
    graph.add_edge("assess", "compose")
    graph.add_edge("compose", "guardrail")
    graph.add_edge("guardrail", END)
    result = graph.compile().invoke({"level": level})
    return {"level": result["level"], "subject": result["subject"],
            "body": result["body"],
            "requires_approval": result["requires_approval"]}
