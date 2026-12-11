"""Celery tasks. With REDIS_URL set these run on the worker; without it,
Celery eager mode runs them inline so the demo/tests need no broker."""
import logging

from celery import shared_task

log = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3, default_retry_delay=30)
def extract_invoice_task(self, organization_id: int, text: str, actor: str):
    from .views import ingest_invoice_text
    invoice = ingest_invoice_text(organization_id, text, actor)
    log.info("extracted invoice %s status=%s", invoice.invoice_number,
             invoice.status)
    return invoice.id


@shared_task
def reconcile_organization_task(organization_id: int):
    from .models import BankTransaction, Invoice
    from .services import match_transaction

    open_invoices = list(Invoice.objects.filter(
        organization_id=organization_id).select_related("buyer"))
    updated = 0
    for txn in BankTransaction.objects.filter(
            organization_id=organization_id, status="unmatched"):
        best = match_transaction(txn, open_invoices)
        if best["invoice"] and best["confidence"] >= 0.5:
            txn.matched_invoice = best["invoice"]
            txn.match_confidence = best["confidence"]
            txn.match_reasons = best["reasons"]
            txn.status = "suggested"
            txn.save()
            updated += 1
    return updated


@shared_task
def draft_overdue_followups_task(organization_id: int):
    from django.utils import timezone

    from .models import FollowUp, Invoice
    from .services import draft_followup

    created = 0
    overdue = Invoice.objects.filter(
        organization_id=organization_id, due_date__lt=timezone.localdate()
    ).select_related("buyer", "organization")
    for invoice in overdue:
        if invoice.balance <= 0 or invoice.followups.filter(
                status="draft").exists():
            continue
        draft = draft_followup(invoice, level=0)
        FollowUp.objects.create(organization_id=organization_id,
                                invoice=invoice, **{
                                    k: draft[k] for k in
                                    ("level", "subject", "body")})
        created += 1
    return created
