"""Celery tasks. With REDIS_URL set these run on the worker; without it,
Celery eager mode runs them inline so the demo/tests need no broker.

Bad task arguments never crash the worker loop with ORM ValueErrors:
unknown/garbage organization ids are a logged no-op (return 0) for the
sweep tasks, and a clear ValueError for extraction (caller asked for a
specific invoice to be created).
"""
import logging

from celery import shared_task

log = logging.getLogger(__name__)


def _org_id(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


@shared_task(bind=True, max_retries=3, default_retry_delay=30)
def extract_invoice_task(self, organization_id: int, text: str, actor: str):
    from .views import ingest_invoice_text
    if _org_id(organization_id) is None:
        raise ValueError("organization_id must be an integer")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text is required")
    invoice = ingest_invoice_text(organization_id, text, actor)
    log.info("extracted invoice %s status=%s", invoice.invoice_number,
             invoice.status)
    return invoice.id


@shared_task
def reconcile_organization_task(organization_id: int):
    from django.db.models import F

    from .models import BankTransaction, Invoice
    from .services import match_transaction

    org_id = _org_id(organization_id)
    if org_id is None:
        log.warning("reconcile: bad organization_id %r", organization_id)
        return 0
    # Only invoices with money still owed can match (paid ones were
    # loaded and skipped in Python before).
    open_invoices = list(Invoice.objects.filter(
        organization_id=org_id, total__gt=F("amount_paid"))
        .select_related("buyer"))
    suggested = []
    for txn in BankTransaction.objects.filter(
            organization_id=org_id, status="unmatched"):
        best = match_transaction(txn, open_invoices)
        if best["invoice"] and best["confidence"] >= 0.5:
            txn.matched_invoice = best["invoice"]
            txn.match_confidence = best["confidence"]
            txn.match_reasons = best["reasons"]
            txn.status = "suggested"
            suggested.append(txn)
    if suggested:
        BankTransaction.objects.bulk_update(
            suggested, ["matched_invoice", "match_confidence",
                        "match_reasons", "status"])
    return len(suggested)


@shared_task
def draft_overdue_followups_task(organization_id: int):
    from django.db.models import Exists, F, OuterRef
    from django.utils import timezone

    from .models import FollowUp, Invoice
    from .services import draft_followup

    org_id = _org_id(organization_id)
    if org_id is None:
        log.warning("draft followups: bad organization_id %r",
                    organization_id)
        return 0
    # One query: overdue + balance owed + no pending draft (was an
    # exists() query per invoice).
    overdue = Invoice.objects.filter(
        organization_id=org_id, due_date__lt=timezone.localdate(),
        total__gt=F("amount_paid"),
    ).exclude(Exists(FollowUp.objects.filter(
        invoice=OuterRef("pk"), status="draft"))
    ).select_related("buyer", "organization")
    followups = []
    for invoice in overdue:
        draft = draft_followup(invoice, level=0)
        followups.append(FollowUp(
            organization_id=org_id, invoice=invoice,
            **{k: draft[k] for k in ("level", "subject", "body")}))
    if followups:
        FollowUp.objects.bulk_create(followups)
    return len(followups)
