"""MCP tool implementations (transport-agnostic, unit-tested directly).

The stdio JSON-RPC server in mcp_server.py exposes these to MCP clients
(Claude Code, Cursor, custom agents) so an agent can ask "who owes us
money?" against live product data — with the same approval guardrail:
draft_followup creates a DRAFT, never sends.

Tool arguments come from an LLM client, so every input is treated as
untrusted: garbage types/ids return {"error": ...} instead of raising.
"""
from django.utils import timezone

from .models import (BankTransaction, Buyer, FollowUp, Invoice, Organization,
                     Payment)
from .services import ageing_buckets, buyer_risk, draft_followup


def _org(organization_id=None):
    """Organization or None for unknown/garbage ids (never raises)."""
    if organization_id is None:
        return Organization.objects.first()
    if isinstance(organization_id, bool):
        return None
    if isinstance(organization_id, str) and \
            organization_id.strip().lstrip("-").isdigit():
        organization_id = int(organization_id.strip())
    if not isinstance(organization_id, int):
        return None
    return Organization.objects.filter(id=organization_id).first()


def list_overdue_invoices(organization_id=None, min_days=0):
    if isinstance(min_days, bool) or not isinstance(min_days, int):
        if isinstance(min_days, str) and \
                min_days.strip().lstrip("-").isdigit():
            min_days = int(min_days.strip())
        else:
            return {"error": "min_days must be an integer"}
    min_days = max(0, min_days)
    org = _org(organization_id)
    if org is None:
        return {"error": f"organization not found: {organization_id}"}
    today = timezone.localdate()
    rows = []
    for inv in Invoice.objects.filter(organization=org).select_related("buyer"):
        if inv.balance > 0 and inv.days_overdue >= min_days and inv.due_date \
                and inv.due_date < today:
            rows.append({
                "invoice_number": inv.invoice_number,
                "buyer": inv.buyer.name if inv.buyer else inv.buyer_name_raw,
                "balance": str(inv.balance),
                "due_date": str(inv.due_date),
                "days_overdue": inv.days_overdue})
    return sorted(rows, key=lambda r: -r["days_overdue"])


def get_buyer_risk(buyer_name, organization_id=None):
    if not isinstance(buyer_name, str) or not buyer_name.strip():
        return {"error": "buyer_name must be a non-empty string"}
    org = _org(organization_id)
    if org is None:
        return {"error": f"organization not found: {organization_id}"}
    buyer = Buyer.objects.filter(organization=org,
                                 name__icontains=buyer_name.strip()).first()
    if not buyer:
        return {"error": f"buyer not found: {buyer_name}"}
    invoices = list(Invoice.objects.filter(organization=org)
                    .select_related("buyer"))
    payments = list(Payment.objects.filter(organization=org))
    return buyer_risk(buyer, invoices, payments)


def draft_followup_tool(invoice_number, organization_id=None, level=0):
    if not isinstance(invoice_number, str) or not invoice_number.strip():
        return {"error": "invoice_number must be a non-empty string"}
    org = _org(organization_id)
    if org is None:
        return {"error": f"organization not found: {organization_id}"}
    invoice = Invoice.objects.filter(
        organization=org, invoice_number=invoice_number.strip()) \
        .select_related("buyer", "organization").first()
    if not invoice:
        return {"error": f"invoice not found: {invoice_number}"}
    try:
        draft = draft_followup(invoice, level)
    except ValueError:
        return {"error": "level must be an integer 0-4"}
    followup = FollowUp.objects.create(
        organization=org, invoice=invoice, level=draft["level"],
        subject=draft["subject"], body=draft["body"])
    return {"followup_id": followup.id, "status": followup.status,
            "requires_approval": True, "subject": draft["subject"],
            "body": draft["body"]}


def reconciliation_status(organization_id=None):
    org = _org(organization_id)
    if org is None:
        return {"error": f"organization not found: {organization_id}"}
    txns = BankTransaction.objects.filter(organization=org)
    invoices = list(Invoice.objects.filter(organization=org))
    buckets = ageing_buckets(invoices)
    return {
        "unmatched": txns.filter(status="unmatched").count(),
        "suggested": txns.filter(status="suggested").count(),
        "matched": txns.filter(status="matched").count(),
        "ageing": {k: {"amount": str(v["amount"]), "count": v["count"]}
                   for k, v in buckets.items()},
    }


TOOLS = {
    "list_overdue_invoices": {
        "description": "List overdue invoices with balance and days overdue",
        "inputSchema": {"type": "object", "properties": {
            "min_days": {"type": "integer", "default": 0}}},
        "fn": lambda args: list_overdue_invoices(
            min_days=args.get("min_days", 0))},
    "buyer_risk": {
        "description": "Explainable payment-risk score for a buyer by name",
        "inputSchema": {"type": "object", "properties": {
            "buyer_name": {"type": "string"}}, "required": ["buyer_name"]},
        "fn": lambda args: get_buyer_risk(args["buyer_name"])},
    "draft_followup": {
        "description": "Create an escalating payment-reminder DRAFT for an "
                       "invoice (human approval required, never auto-sent)",
        "inputSchema": {"type": "object", "properties": {
            "invoice_number": {"type": "string"},
            "level": {"type": "integer", "default": 0}},
            "required": ["invoice_number"]},
        "fn": lambda args: draft_followup_tool(
            args["invoice_number"], level=args.get("level", 0))},
    "reconciliation_status": {
        "description": "Bank-transaction matching counts + ageing buckets",
        "inputSchema": {"type": "object", "properties": {}},
        "fn": lambda args: reconciliation_status()},
}
