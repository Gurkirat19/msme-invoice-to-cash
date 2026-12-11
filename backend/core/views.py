import csv
import hmac
import io
import logging
from datetime import date
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.db.models import Count, F, Sum
from django.db.models.functions import Coalesce
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.response import Response

from extraction.parser import extract_invoice

from .models import (AuditLog, BankTransaction, Buyer, FollowUp, Invoice,
                     Membership, Organization, Payment, PaymentEvent)
from .serializers import (BankTransactionSerializer, BuyerSerializer,
                          FollowUpSerializer, InvoiceSerializer,
                          PaymentSerializer)
from .services import (ageing_buckets, buyer_risk, compact_inr,
                       draft_followup, dso_days)

log = logging.getLogger(__name__)
MAX_EXTRACT_CHARS = 50_000
MAX_CSV_CHARS = 256_000
MAX_CSV_ROWS = 1000
# DecimalField(max_digits=14, decimal_places=2) ceiling for money fields.
MAX_MONEY = Decimal("999999999999.99")


class CappedPagination(PageNumberPagination):
    """page_size is client-controllable (frontend asks for 100) but hard
    capped at 200; garbage/zero/negative values fall back to PAGE_SIZE
    (DRF's _positive_int strict parsing) instead of erroring."""

    page_size_query_param = "page_size"
    max_page_size = 200


class IngestConflict(Exception):
    """Re-extraction would overwrite an invoice that already has payments."""


def audit(org, actor, action, detail=None):
    AuditLog.objects.create(organization=org, actor=actor,
                            action=action, detail=detail or {})


# ---------------------------------------------------------------- helpers
def parse_org_id(value):
    """Strict int org id or None. 'abc'/1.5/True/list -> None (never a
    ValueError 500 from the ORM, never a silent fallback to another org).
    Returns the sentinel False for present-but-invalid so callers can
    distinguish 'no org requested' from 'garbage org requested'."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return False


def membership_for(user, organization_id=None):
    qs = Membership.objects.filter(user=user).select_related("organization")
    org_id = parse_org_id(organization_id)
    if org_id is False:
        return None  # garbage ?org= -> no membership, not own-org fallback
    if org_id is not None:
        return qs.filter(organization_id=org_id).first()
    return qs.first()


def body_dict(request):
    """Request body as a dict, or None for JSON arrays/scalars.

    Every custom action assumes an object body; a JSON list/string/number
    body used to crash with AttributeError/TypeError (500)."""
    data = request.data
    return data if isinstance(data, dict) else None


def bad_body():
    return Response({"detail": "JSON object body required"}, status=400)


def org_or_403(request):
    membership = membership_for(
        request.user,
        request.query_params.get("org") if hasattr(request, "query_params")
        else request.GET.get("org"))
    return membership


def parse_decimal(value):
    """Strict money parse -> Decimal, or None when invalid.

    Rejects bool/list/dict/None/''/'abc'/NaN/Infinity and magnitudes
    beyond the DecimalField ceiling (which would overflow Postgres).
    Accepts Indian-grouped strings ('1,18,000') and a ₹/Rs. prefix.
    """
    if value is None or isinstance(value, bool) or \
            isinstance(value, (list, tuple, dict, set)):
        return None
    text = str(value).strip().replace(",", "")
    for prefix in ("₹", "Rs.", "Rs", "INR"):
        if text.lower().startswith(prefix.lower()):
            text = text[len(prefix):].strip()
            break
    if not text:
        return None
    try:
        parsed = Decimal(text)
    except InvalidOperation:
        return None
    if not parsed.is_finite() or abs(parsed) > MAX_MONEY:
        return None
    return parsed


def dec(value):
    """Lenient parse for extraction output: invalid -> 0, never crashes
    (list/dict/NaN/Infinity/bool included)."""
    parsed = parse_decimal(value)
    return parsed if parsed is not None else Decimal("0")


def run_extraction(text: str) -> dict:
    """AI service when configured, shared local parser otherwise."""
    if settings.AI_SERVICE_URL:
        try:
            import httpx
            resp = httpx.post(f"{settings.AI_SERVICE_URL}/extract",
                              json={"text": text}, timeout=10)
            resp.raise_for_status()
            return resp.json()
        except Exception:
            log.exception("AI service unavailable, using local parser")
    return extract_invoice(text)


def _safe_date(value):
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None  # bad date from extraction/AI service -> review, no 500


def ingest_invoice_text(organization_id: int, text: str, actor: str) -> Invoice:
    org_id = parse_org_id(organization_id)
    if not org_id:
        raise ValueError("organization_id must be a positive integer")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text is required")
    org = Organization.objects.filter(id=org_id).first()
    if org is None:
        raise ValueError(f"organization not found: {org_id}")
    data = run_extraction(text)
    if not isinstance(data, dict):
        data = {}
    buyer_name = data.get("buyer_name")
    buyer_name = buyer_name.strip()[:200] \
        if isinstance(buyer_name, str) else ""
    buyer = None
    if buyer_name:
        gstin = data.get("buyer_gstin")
        buyer, _ = Buyer.objects.get_or_create(
            organization=org, name=buyer_name,
            defaults={"gstin": gstin[:15] if isinstance(gstin, str) else ""})
    raw_number = data.get("invoice_number")
    number = (raw_number.strip()[:64] if isinstance(raw_number, str)
              and raw_number.strip()
              else f"UNKNOWN-{timezone.now():%Y%m%d%H%M%S%f}")
    existing = Invoice.objects.filter(
        organization=org, invoice_number=number).first()
    if existing and (existing.amount_paid > 0
                     or existing.payments.exists()):
        raise IngestConflict(
            f"{number} already exists with payments recorded; "
            "refusing to overwrite it")
    invoice, created = Invoice.objects.update_or_create(
        organization=org,
        invoice_number=number,
        defaults={
            "buyer": buyer, "buyer_name_raw": buyer_name,
            "invoice_date": _safe_date(data.get("invoice_date")),
            "due_date": _safe_date(data.get("due_date")),
            "subtotal": dec(data.get("subtotal")), "cgst": dec(data.get("cgst")),
            "sgst": dec(data.get("sgst")), "igst": dec(data.get("igst")),
            "total": dec(data.get("total")), "source_text": text,
            "extraction": data,
            "status": Invoice.Status.REVIEW if data.get("needs_review")
            else Invoice.Status.ISSUED,
        })
    if invoice.status != Invoice.Status.REVIEW:
        invoice.refresh_status()
        invoice.save()
    AuditLog.objects.create(
        organization=org, actor=actor, action="invoice.ingested",
        detail={"invoice": invoice.invoice_number, "created": created,
                "needs_review": bool(data.get("needs_review")),
                "confidence": data.get("overall_confidence")})
    return invoice


def apply_payment(invoice: Invoice, amount: Decimal, paid_on, reference="",
                  payer_name="", method="bank_transfer") -> Payment:
    amount = parse_decimal(amount)
    if amount is None or amount <= 0:
        raise ValueError("payment amount must be > 0")
    if paid_on is None:
        raise ValueError("paid_on is required")
    with transaction.atomic():
        locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if amount > locked.balance:
            raise ValueError("payment exceeds outstanding balance")
        payment = Payment.objects.create(
            organization=locked.organization, invoice=locked,
            amount=amount, paid_on=paid_on,
            reference=str(reference or "")[:100],
            payer_name=str(payer_name or "")[:200],
            method=str(method or "bank_transfer")[:30])
        locked.amount_paid = (locked.payments.aggregate(s=Sum("amount"))["s"]
                              or Decimal("0"))
        locked.refresh_status()
        locked.save()
        invoice.amount_paid = locked.amount_paid
        invoice.status = locked.status
    return payment


# ------------------------------------------------------------------- API
class OrgScopedViewSet(viewsets.ModelViewSet):
    # No DELETE anywhere: financial records are never hard-deleted via API.
    http_method_names = ["get", "post", "put", "patch", "head", "options"]
    pagination_class = CappedPagination
    # Subclasses with a status field set this to enable ?status= filtering
    # (invalid values -> 400, not silently unfiltered results).
    status_choices = None

    def get_membership(self):
        return membership_for(self.request.user,
                              self.request.query_params.get("org"))

    def get_queryset(self):
        membership = self.get_membership()
        if not membership:
            return self.queryset.none()
        qs = self.queryset.filter(organization=membership.organization)
        status_value = self.request.query_params.get("status")
        if status_value and self.status_choices is not None:
            if status_value not in self.status_choices:
                raise ValidationError(
                    {"status": f"must be one of "
                               f"{', '.join(self.status_choices)}"})
            qs = qs.filter(status=status_value)
        return qs

    def get_object(self):
        # Malformed pks ('abc', '1.5', huge ints) must 404, not 500.
        try:
            return super().get_object()
        except (ValueError, OverflowError):
            raise Http404("not found") from None

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        membership = self.get_membership()
        ctx["organization"] = membership.organization if membership else None
        return ctx

    def _require_write(self):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Write access requires owner/accountant role.")
        return membership

    def perform_create(self, serializer):
        membership = self._require_write()
        obj = serializer.save(organization=membership.organization)
        audit(membership.organization, self.request.user.username,
              f"{obj.__class__.__name__.lower()}.created", {"id": obj.pk})

    def perform_update(self, serializer):
        membership = self._require_write()
        obj = serializer.save()
        audit(membership.organization, self.request.user.username,
              f"{obj.__class__.__name__.lower()}.updated", {"id": obj.pk})


class BuyerViewSet(OrgScopedViewSet):
    queryset = Buyer.objects.all()
    serializer_class = BuyerSerializer


class InvoiceViewSet(OrgScopedViewSet):
    queryset = Invoice.objects.select_related("buyer").all()
    serializer_class = InvoiceSerializer
    status_choices = Invoice.Status.values

    @action(detail=False, methods=["post"])
    def extract(self, request):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            return Response({"detail": "write role required"},
                            status=status.HTTP_403_FORBIDDEN)
        data = body_dict(request)
        if data is None:
            return bad_body()
        text = data.get("text", "")
        if not isinstance(text, str) or not text.strip():
            return Response({"detail": "text is required"}, status=400)
        if len(text) > MAX_EXTRACT_CHARS:
            return Response({"detail": "text too large"}, status=413)
        try:
            invoice = ingest_invoice_text(membership.organization_id, text,
                                          request.user.username)
        except IngestConflict as exc:
            return Response({"detail": str(exc)}, status=409)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response(InvoiceSerializer(invoice).data, status=201)

    @action(detail=True, methods=["post"])
    def approve_review(self, request, pk=None):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            return Response({"detail": "write role required"}, status=403)
        invoice = self.get_object()
        data = body_dict(request)
        if data is None:
            return bad_body()
        if invoice.status != Invoice.Status.REVIEW:
            return Response({"detail": "invoice is not in review queue"},
                            status=409)
        # Validate everything before mutating: garbage totals used to be
        # silently coerced to 0 by dec() and approved as zero invoices.
        updates = {}
        for field in ("invoice_number", "due_date", "total", "subtotal"):
            if field not in data:
                continue
            value = data[field]
            if field in ("total", "subtotal"):
                value = parse_decimal(value)
                if value is None or value < 0 or \
                        (field == "total" and value == 0):
                    return Response(
                        {"detail": f"{field} must be a number "
                                   f"{'> 0' if field == 'total' else '>= 0'}"},
                        status=400)
            elif field == "due_date":
                if value is None:
                    value = None  # explicit null clears the due date
                elif not isinstance(value, str):
                    return Response(
                        {"detail": "due_date must be YYYY-MM-DD"}, status=400)
                else:
                    try:
                        value = date.fromisoformat(value.strip())
                    except ValueError:
                        return Response(
                            {"detail": "due_date must be YYYY-MM-DD"},
                            status=400)
            else:
                if not isinstance(value, str) or not value.strip() \
                        or len(value.strip()) > 64:
                    return Response({"detail": "invalid invoice_number"},
                                    status=400)
                value = value.strip()
                clash = Invoice.objects.filter(
                    organization=invoice.organization,
                    invoice_number=value).exclude(pk=invoice.pk).exists()
                if clash:
                    return Response(
                        {"detail": "invoice_number already exists"},
                        status=409)
            updates[field] = value
        if updates.get("total", invoice.total) <= 0:
            return Response(
                {"detail": "total must be > 0 before approval; "
                           "correct it first"}, status=400)
        for field, value in updates.items():
            setattr(invoice, field, value)
        invoice.status = Invoice.Status.ISSUED
        invoice.refresh_status()
        invoice.save()
        audit(invoice.organization, request.user.username,
              "invoice.review_approved",
              {"invoice": invoice.invoice_number})
        return Response(InvoiceSerializer(invoice).data)

    @action(detail=True, methods=["post"])
    def draft_followup(self, request, pk=None):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            return Response({"detail": "write role required"}, status=403)
        invoice = self.get_object()
        data = body_dict(request)
        if data is None:
            return bad_body()
        try:
            draft = draft_followup(invoice, data.get("level", 0))
        except ValueError:
            return Response({"detail": "level must be an integer 0-4"},
                            status=400)
        followup = FollowUp.objects.create(
            organization=invoice.organization, invoice=invoice,
            level=draft["level"], subject=draft["subject"], body=draft["body"])
        return Response(FollowUpSerializer(followup).data, status=201)


class PaymentViewSet(OrgScopedViewSet):
    queryset = Payment.objects.select_related("invoice").all()
    serializer_class = PaymentSerializer


class BankTransactionViewSet(OrgScopedViewSet):
    queryset = BankTransaction.objects.select_related("matched_invoice").all()
    serializer_class = BankTransactionSerializer
    status_choices = BankTransaction.MatchStatus.values

    @action(detail=False, methods=["post"])
    def import_csv(self, request):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            return Response({"detail": "write role required"}, status=403)
        data = body_dict(request)
        if data is None:
            return bad_body()
        raw = data.get("csv", "")
        if not isinstance(raw, str) or not raw.strip():
            return Response({"detail": "csv is required"}, status=400)
        if len(raw) > MAX_CSV_CHARS:
            return Response({"detail": "csv too large"}, status=413)
        # Tolerate BOM (Excel), header case and padding: 'Date, Amount'.
        reader = csv.DictReader(io.StringIO(raw.lstrip("\ufeff")))
        if reader.fieldnames:
            reader.fieldnames = [(name or "").strip().lower()
                                 for name in reader.fieldnames]
        if not reader.fieldnames or not {"date", "amount"} <= set(
                reader.fieldnames):
            return Response({"detail": "csv needs date,amount columns"},
                            status=400)
        rows = list(reader)
        if len(rows) > MAX_CSV_ROWS:
            # Checked before creating anything: the old code returned 413
            # from inside the transaction, committing the partial import.
            return Response({"detail": "too many rows"}, status=413)

        def clean(value, limit):
            value = (value or "").strip()[:limit]
            # Neutralise spreadsheet formula injection on later export.
            if value[:1] in ("=", "+", "-", "@", "\t", "\r"):
                value = "'" + value
            return value

        org = membership.organization
        # Dedupe: same non-empty reference (UTR) in this org, or an exact
        # (date, amount, narration, reference) repeat, is a re-import —
        # importing the same statement twice must not double-count money.
        existing_refs = set(BankTransaction.objects.filter(
            organization=org).exclude(reference="")
            .values_list("reference", flat=True))
        existing_rows = {
            (t.txn_date, t.amount, t.narration, t.reference)
            for t in BankTransaction.objects.filter(
                organization=org, reference="")}
        pending, skipped, duplicates = [], 0, 0
        for row in rows:
            try:
                txn_date = date.fromisoformat((row.get("date") or "").strip())
            except ValueError:
                skipped += 1
                continue
            amount = parse_decimal(row.get("amount"))
            if amount is None or amount <= 0:
                skipped += 1
                continue
            narration = clean(row.get("narration"), 300)
            reference = clean(row.get("reference"), 100)
            key = (txn_date, amount, narration, reference)
            if (reference and reference in existing_refs) \
                    or key in existing_rows:
                duplicates += 1
                skipped += 1
                continue
            existing_rows.add(key)
            if reference:
                existing_refs.add(reference)
            pending.append(BankTransaction(
                organization=org, txn_date=txn_date, amount=amount,
                narration=narration, reference=reference))
        with transaction.atomic():
            BankTransaction.objects.bulk_create(pending)
        audit(org, request.user.username,
              "bank_transactions.imported",
              {"imported": len(pending), "skipped": skipped,
               "duplicates": duplicates})
        from .tasks import reconcile_organization_task
        suggested = reconcile_organization_task.delay(
            membership.organization_id)
        return Response({"imported": len(pending), "skipped": skipped,
                         "duplicates": duplicates,
                         "suggested_matches": suggested.get()
                         if hasattr(suggested, "get") else suggested},
                        status=201)

    @action(detail=True, methods=["post"])
    def confirm_match(self, request, pk=None):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            return Response({"detail": "write role required"}, status=403)
        with transaction.atomic():
            txn = BankTransaction.objects.select_for_update().get(
                pk=self.get_object().pk)
            if txn.status == BankTransaction.MatchStatus.MATCHED:
                return Response({"detail": "already matched"}, status=409)
            if txn.status != BankTransaction.MatchStatus.SUGGESTED \
                    or not txn.matched_invoice:
                return Response({"detail": "no suggested invoice"},
                                status=400)
            if txn.matched_invoice.organization_id != \
                    membership.organization_id:
                return Response({"detail": "invoice in another org"},
                                status=400)
            try:
                apply_payment(txn.matched_invoice, txn.amount, txn.txn_date,
                              reference=txn.reference,
                              payer_name=txn.narration)
            except ValueError as exc:
                return Response({"detail": str(exc)}, status=400)
            txn.status = BankTransaction.MatchStatus.MATCHED
            txn.save()
            audit(membership.organization, request.user.username,
                  "bank_transaction.confirmed",
                  {"txn": txn.pk,
                   "invoice": txn.matched_invoice.invoice_number})
        return Response(BankTransactionSerializer(txn).data)


class FollowUpViewSet(OrgScopedViewSet):
    queryset = FollowUp.objects.select_related("invoice").all()
    serializer_class = FollowUpSerializer
    status_choices = FollowUp.Status.values

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            return Response({"detail": "write role required"}, status=403)
        followup = self.get_object()
        if followup.status != FollowUp.Status.DRAFT:
            return Response({"detail": "only drafts can be approved"},
                            status=409)
        followup.status = FollowUp.Status.APPROVED
        followup.approved_by = request.user
        followup.save()
        audit(followup.organization, request.user.username,
              "followup.approved", {"followup": followup.pk})
        return Response(FollowUpSerializer(followup).data)


@api_view(["GET"])
@permission_classes([AllowAny])
def health(request):
    return Response({"status": "ok", "service": "invoice-to-cash",
                     "time": timezone.now().isoformat()})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def dashboard_api(request):
    membership = org_or_403(request)
    if not membership:
        return Response({"detail": "no organization"}, status=403)
    org = membership.organization
    invoices = list(Invoice.objects.filter(organization=org)
                    .select_related("buyer"))
    payments = list(Payment.objects.filter(organization=org))
    buckets = ageing_buckets(invoices)
    return Response({
        "organization": org.name,
        "organization_id": org.id,
        "current_user": {
            "username": request.user.username,
            "email": request.user.email or request.user.username,
            "role": membership.role,
            "is_owner": membership.role == Membership.Role.OWNER,
        },
        "outstanding": str(sum(i.balance for i in invoices if i.balance > 0)),
        "overdue": str(sum(i.balance for i in invoices
                           if i.balance > 0 and i.days_overdue)),
        "ageing": {k: {"amount": str(v["amount"]), "count": v["count"]}
                   for k, v in buckets.items()},
        "dso_days": dso_days(invoices, payments),
        "review_queue": sum(1 for i in invoices
                            if i.status == Invoice.Status.REVIEW),
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def buyer_risk_api(request):
    membership = org_or_403(request)
    if not membership:
        return Response({"detail": "no organization"}, status=403)
    org = membership.organization
    invoices = list(Invoice.objects.filter(organization=org)
                    .select_related("buyer"))
    payments = list(Payment.objects.filter(organization=org))
    risks = [buyer_risk(b, invoices, payments)
             for b in Buyer.objects.filter(organization=org)]
    return Response(sorted(risks, key=lambda r: -r["score"]))


@csrf_exempt
@api_view(["POST"])
@permission_classes([AllowAny])
def payment_webhook(request):
    """Idempotent payment webhook (UPI/bank gateway style).

    Fail-closed: a shared secret (X-Webhook-Secret) is mandatory; without
    WEBHOOK_SECRET configured the endpoint refuses traffic. Same
    idempotency_key replayed -> 200 {duplicate: true}, never double
    applied (row-locked, single transaction).
    """
    throttle = ScopedRateThrottle()
    throttle.scope = "webhook"
    if not throttle.allow_request(request, None):
        return Response({"detail": "rate limited"}, status=429)
    if not settings.WEBHOOK_SECRET:
        return Response({"detail": "webhook not configured"}, status=503)
    provided = request.headers.get("X-Webhook-Secret", "")
    if not hmac.compare_digest(provided, settings.WEBHOOK_SECRET):
        return Response({"detail": "bad secret"}, status=401)
    data = body_dict(request)
    if data is None:
        return bad_body()
    key = data.get("idempotency_key")
    org_id = parse_org_id(data.get("organization_id"))
    if not isinstance(key, str) or not key.strip() or len(key) > 200 \
            or not org_id:
        return Response({"detail": "idempotency_key (string) and "
                                   "organization_id (integer) required"},
                        status=400)
    amount = parse_decimal(data.get("amount"))
    if amount is None or amount <= 0:
        return Response({"detail": "amount must be a number > 0"},
                        status=400)
    invoice_number = data.get("invoice_number")
    if invoice_number is not None and not isinstance(invoice_number, str):
        return Response({"detail": "invoice_number must be a string"},
                        status=400)
    raw_paid_on = data.get("paid_on")
    if raw_paid_on in (None, ""):
        paid_on = date.today()
    elif not isinstance(raw_paid_on, str):
        return Response({"detail": "paid_on must be YYYY-MM-DD"}, status=400)
    else:
        try:
            paid_on = date.fromisoformat(raw_paid_on.strip())
        except ValueError:
            return Response({"detail": "paid_on must be YYYY-MM-DD"},
                            status=400)

    def _text(field, limit, default=""):
        value = data.get(field, default)
        return value[:limit] if isinstance(value, str) else default

    method = _text("method", 30, "upi") or "upi"
    org = get_object_or_404(Organization, id=org_id)
    with transaction.atomic():
        event, created = PaymentEvent.objects.get_or_create(
            idempotency_key=key, defaults={"organization": org,
                                           "payload": dict(data)})
        event = PaymentEvent.objects.select_for_update().get(pk=event.pk)
        if event.organization_id != org.id:
            return Response({"detail": "idempotency_key belongs to "
                                       "another organization"}, status=409)
        if event.processed:
            return Response({"duplicate": True, "processed": True})
        invoice = Invoice.objects.filter(
            organization=org, invoice_number=invoice_number).first() \
            if invoice_number else None
        if invoice:
            try:
                apply_payment(invoice, amount, paid_on,
                              reference=_text("reference", 100),
                              payer_name=_text("payer_name", 200),
                              method=method)
            except ValueError as exc:
                return Response({"detail": str(exc)}, status=400)
        event.processed = True
        event.save()
        audit(org, "webhook", "payment.webhook",
              {"key": key, "matched": bool(invoice)})
    return Response({"duplicate": False, "processed": True,
                     "matched_invoice": invoice.invoice_number if invoice
                     else None})


# ------------------------------------------------------------- Admin API
def owner_or_403(request):
    membership = org_or_403(request)
    if not membership or membership.role != Membership.Role.OWNER:
        return None
    return membership


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def admin_overview(request):
    membership = owner_or_403(request)
    if not membership:
        return Response({"detail": "owner role required"}, status=403)
    org = membership.organization
    invoices = Invoice.objects.filter(organization=org)
    return Response({
        "organization": org.name, "organization_id": org.id,
        "members": Membership.objects.filter(organization=org).count(),
        "members_by_role": {
            row["role"]: row["n"] for row in Membership.objects.filter(
                organization=org).values("role").annotate(n=Count("id"))},
        "buyers": Buyer.objects.filter(organization=org).count(),
        "invoices": invoices.count(),
        "invoices_by_status": {
            row["status"]: row["n"] for row in invoices.values(
                "status").annotate(n=Count("id"))},
        "payments": Payment.objects.filter(organization=org).count(),
        "collected": str(Payment.objects.filter(organization=org)
                         .aggregate(s=Sum("amount"))["s"] or Decimal("0")),
        # DB aggregate over open balances only (was a Python loop loading
        # every invoice row).
        "outstanding": str(invoices.filter(
            total__gt=F("amount_paid")).aggregate(
            s=Coalesce(Sum(F("total") - F("amount_paid")),
                       Decimal("0")))["s"]),
        "review_queue": invoices.filter(
            status=Invoice.Status.REVIEW).count(),
        "unmatched_transactions": BankTransaction.objects.filter(
            organization=org,
            status=BankTransaction.MatchStatus.UNMATCHED).count(),
        "followup_drafts": FollowUp.objects.filter(
            organization=org, status=FollowUp.Status.DRAFT).count(),
        "audit_events": AuditLog.objects.filter(organization=org).count(),
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def admin_members(request):
    membership = owner_or_403(request)
    if not membership:
        return Response({"detail": "owner role required"}, status=403)
    rows = Membership.objects.filter(
        organization=membership.organization).select_related("user") \
        .order_by("role", "user__username")
    return Response([{
        "id": m.id, "username": m.user.username,
        "email": m.user.email or m.user.username, "role": m.role,
        "is_self": m.user_id == request.user.id,
        "is_staff": m.user.is_staff, "is_active": m.user.is_active,
        "last_login": m.user.last_login.isoformat()
        if m.user.last_login else None,
    } for m in rows])


@api_view(["PATCH"])
@permission_classes([IsAuthenticated])
def admin_member_role(request, pk):
    membership = owner_or_403(request)
    if not membership:
        return Response({"detail": "owner role required"}, status=403)
    data = body_dict(request)
    if data is None:
        return bad_body()
    new_role = data.get("role")
    if new_role not in Membership.Role.values:
        return Response({"detail": "invalid role"}, status=400)
    with transaction.atomic():
        target = get_object_or_404(
            Membership.objects.select_for_update().select_related("user"),
            pk=pk, organization=membership.organization)
        if target.user_id == request.user.id and \
                new_role != Membership.Role.OWNER:
            return Response(
                {"detail": "you cannot demote yourself (lockout guard)"},
                status=400)
        if target.role == Membership.Role.OWNER and \
                new_role != Membership.Role.OWNER:
            owners = Membership.objects.filter(
                organization=membership.organization,
                role=Membership.Role.OWNER).count()
            if owners <= 1:
                return Response(
                    {"detail": "cannot demote the last owner"}, status=400)
        old_role = target.role
        target.role = new_role
        target.save(update_fields=["role"])
        audit(membership.organization, request.user.username,
              "membership.role_changed",
              {"member": target.user.username, "from": old_role,
               "to": new_role})
    return Response({"id": target.id, "username": target.user.username,
                     "role": target.role})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def admin_audit_logs(request):
    membership = owner_or_403(request)
    if not membership:
        return Response({"detail": "owner role required"}, status=403)
    try:
        limit = min(max(int(request.query_params.get("limit", 100)), 1), 500)
    except ValueError:
        limit = 100
    rows = AuditLog.objects.filter(
        organization=membership.organization)[:limit]
    return Response([{
        "id": row.id, "actor": row.actor, "action": row.action,
        "detail": row.detail,
        "created_at": row.created_at.isoformat(),
    } for row in rows])


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def admin_system(request):
    membership = owner_or_403(request)
    if not membership:
        return Response({"detail": "owner role required"}, status=403)
    engine = connection.settings_dict.get("ENGINE", "")
    is_sqlite = "sqlite" in engine
    return Response({
        "database_engine": "sqlite" if is_sqlite else "postgresql",
        "persistent_storage": not is_sqlite,
        "storage_warning": (
            "SQLite on an ephemeral disk: data resets on redeploy/restart. "
            "Set DATABASE_URL to Postgres for persistence."
            if is_sqlite else None),
        "debug": settings.DEBUG,
        "celery_eager": bool(getattr(settings, "CELERY_TASK_ALWAYS_EAGER",
                                     False)),
        "redis_configured": bool(settings.REDIS_URL),
        "ai_service_configured": bool(settings.AI_SERVICE_URL),
        "webhook_configured": bool(settings.WEBHOOK_SECRET),
        "allowed_hosts": settings.ALLOWED_HOSTS,
        "time": timezone.now().isoformat(),
    })


# ------------------------------------------------------------------- Web UI
def landing(request):
    return render(request, "core/landing.html")


def _ctx(request):
    membership = membership_for(request.user)
    return membership


@login_required
def dashboard(request):
    membership = _ctx(request)
    if not membership:
        return render(request, "core/no_org.html")
    org = membership.organization
    invoices = list(Invoice.objects.filter(organization=org)
                    .select_related("buyer"))
    payments = list(Payment.objects.filter(organization=org)
                    .order_by("-paid_on"))
    buyers = list(Buyer.objects.filter(organization=org))
    buckets = ageing_buckets(invoices)
    max_bucket = max((float(v["amount"]) for v in buckets.values()),
                     default=1) or 1
    bucket_rows = [{"name": k, "amount": compact_inr(v["amount"]),
                    "count": v["count"],
                    "pct": round(float(v["amount"]) / max_bucket * 100)}
                   for k, v in buckets.items()]
    today = timezone.localdate()
    collected_month = sum(p.amount for p in payments
                          if p.paid_on.year == today.year
                          and p.paid_on.month == today.month)
    risks = sorted((buyer_risk(b, invoices, payments) for b in buyers),
                   key=lambda r: -r["score"])[:5]
    for r in risks:
        r["outstanding_fmt"] = compact_inr(r["outstanding"])
    # 6-month collections trend (real payment rows, zero-filled)
    trend = []
    for offset in range(5, -1, -1):
        month = (today.replace(day=1) - timezone.timedelta(days=offset * 30))
        total = sum(p.amount for p in payments
                    if p.paid_on.year == month.year
                    and p.paid_on.month == month.month)
        trend.append({"label": month.strftime("%b"), "amount": float(total),
                      "fmt": compact_inr(total)})
    max_trend = max((t["amount"] for t in trend), default=1) or 1
    for t in trend:
        t["pct"] = round(t["amount"] / max_trend * 100)
    outstanding = sum(i.balance for i in invoices if i.balance > 0)
    overdue = sum(i.balance for i in invoices
                  if i.balance > 0 and i.days_overdue)
    return render(request, "core/dashboard.html", {
        "org": org, "membership": membership,
        "kpis": {
            "outstanding": compact_inr(outstanding),
            "overdue": compact_inr(overdue),
            "collected_month": compact_inr(collected_month),
            "dso": dso_days(invoices, payments),
            "review": sum(1 for i in invoices
                          if i.status == Invoice.Status.REVIEW),
            "open_count": sum(1 for i in invoices if i.balance > 0),
        },
        "buckets": bucket_rows, "risks": risks, "trend": trend,
        "recent": AuditLog.objects.filter(organization=org)[:8],
        "top_overdue": sorted([i for i in invoices if i.days_overdue],
                              key=lambda i: -i.days_overdue)[:5],
    })


@login_required
def invoice_list(request):
    membership = _ctx(request)
    if not membership:
        return render(request, "core/no_org.html")
    invoices = Invoice.objects.filter(
        organization=membership.organization).select_related("buyer")
    status_filter = request.GET.get("status")
    if status_filter:
        invoices = invoices.filter(status=status_filter)
    return render(request, "core/invoices.html",
                  {"org": membership.organization, "invoices": invoices,
                   "status_filter": status_filter or "all"})


@login_required
def invoice_detail(request, pk):
    membership = _ctx(request)
    if not membership:
        return render(request, "core/no_org.html")
    invoice = get_object_or_404(Invoice, pk=pk,
                                organization=membership.organization)
    if request.method == "POST" and membership.can_write:
        if request.POST.get("action") == "draft_followup":
            draft = draft_followup(invoice, 0)
            FollowUp.objects.create(
                organization=invoice.organization, invoice=invoice,
                level=draft["level"], subject=draft["subject"],
                body=draft["body"])
            messages.success(request, "Follow-up draft created for approval.")
        elif request.POST.get("action") == "approve_review" and \
                invoice.status == Invoice.Status.REVIEW:
            invoice.status = Invoice.Status.ISSUED
            invoice.refresh_status()
            invoice.save()
            messages.success(request, "Invoice approved out of review.")
        return redirect("invoice_detail", pk=pk)
    confidence = (invoice.extraction or {}).get("confidence", {})
    return render(request, "core/invoice_detail.html", {
        "org": membership.organization, "invoice": invoice,
        "confidence": sorted(confidence.items()),
        "followups": invoice.followups.all(),
        "payments": invoice.payments.all()})


@login_required
def extract_page(request):
    membership = _ctx(request)
    if not membership:
        return render(request, "core/no_org.html")
    if request.method == "POST" and membership.can_write:
        text = request.POST.get("text", "")
        if text.strip():
            from .tasks import extract_invoice_task
            invoice_id = extract_invoice_task.delay(
                membership.organization_id, text, request.user.username)
            invoice_id = invoice_id.get() if hasattr(invoice_id, "get") \
                else invoice_id
            messages.success(request, "Invoice extracted.")
            return redirect("invoice_detail", pk=invoice_id)
    return render(request, "core/extract.html",
                  {"org": membership.organization})


@login_required
def review_queue(request):
    membership = _ctx(request)
    if not membership:
        return render(request, "core/no_org.html")
    invoices = Invoice.objects.filter(
        organization=membership.organization, status=Invoice.Status.REVIEW
    ).select_related("buyer")
    return render(request, "core/review.html",
                  {"org": membership.organization, "invoices": invoices})


@login_required
def reconciliation(request):
    membership = _ctx(request)
    if not membership:
        return render(request, "core/no_org.html")
    org = membership.organization
    if request.method == "POST" and membership.can_write:
        if request.POST.get("action") == "import":
            reader = csv.DictReader(io.StringIO(
                request.POST.get("csv", "").lstrip("\ufeff")))
            if reader.fieldnames:
                reader.fieldnames = [(name or "").strip().lower()
                                     for name in reader.fieldnames]
            n = 0
            for row in list(reader)[:MAX_CSV_ROWS]:
                txn_date = _safe_date((row.get("date") or "").strip())
                amount = parse_decimal(row.get("amount"))
                if not txn_date or amount is None or amount <= 0:
                    continue  # bad row skipped, never a 500
                BankTransaction.objects.create(
                    organization=org, txn_date=txn_date, amount=amount,
                    narration=(row.get("narration") or "")[:300],
                    reference=(row.get("reference") or "")[:100])
                n += 1
            from .tasks import reconcile_organization_task
            reconcile_organization_task.delay(org.id)
            messages.success(request, f"Imported {n} transactions.")
        elif request.POST.get("action") == "confirm":
            txn = get_object_or_404(
                BankTransaction,
                pk=parse_org_id(request.POST.get("txn")) or 0,
                organization=org)
            if txn.matched_invoice and txn.status == \
                    BankTransaction.MatchStatus.SUGGESTED:
                try:
                    apply_payment(txn.matched_invoice, txn.amount,
                                  txn.txn_date, reference=txn.reference,
                                  payer_name=txn.narration)
                except ValueError as exc:
                    messages.error(request, str(exc))
                else:
                    txn.status = BankTransaction.MatchStatus.MATCHED
                    txn.save()
                    messages.success(request, "Payment applied.")
        return redirect("reconciliation")
    txns = BankTransaction.objects.filter(organization=org) \
        .select_related("matched_invoice")
    return render(request, "core/reconciliation.html",
                  {"org": org, "txns": txns})


@login_required
def followups(request):
    membership = _ctx(request)
    if not membership:
        return render(request, "core/no_org.html")
    org = membership.organization
    if request.method == "POST" and membership.can_write:
        followup = get_object_or_404(
            FollowUp, pk=parse_org_id(request.POST.get("id")) or 0,
            organization=org)
        if request.POST.get("action") == "approve":
            followup.status = FollowUp.Status.APPROVED
            followup.approved_by = request.user
        elif request.POST.get("action") == "dismiss":
            followup.status = FollowUp.Status.DISMISSED
        followup.save()
        return redirect("followups")
    return render(request, "core/followups.html", {
        "org": org,
        "followups": FollowUp.objects.filter(organization=org)
        .select_related("invoice", "invoice__buyer")})


@login_required
def buyers_page(request):
    membership = _ctx(request)
    if not membership:
        return render(request, "core/no_org.html")
    org = membership.organization
    invoices = list(Invoice.objects.filter(organization=org)
                    .select_related("buyer"))
    payments = list(Payment.objects.filter(organization=org))
    rows = []
    for buyer in Buyer.objects.filter(organization=org):
        risk = buyer_risk(buyer, invoices, payments)
        risk["buyer_obj"] = buyer
        risk["outstanding_fmt"] = compact_inr(risk["outstanding"])
        rows.append(risk)
    rows.sort(key=lambda r: -r["score"])
    return render(request, "core/buyers.html", {"org": org, "rows": rows})


def spa_index(request, *args, **kwargs):
    """Serve the built React app; React Router owns /, /login, /app/*."""
    index = settings.FRONTEND_DIST_DIR / "index.html"
    if not index.exists():
        raise Http404("frontend not built")
    resp = FileResponse(open(index, "rb"), content_type="text/html")
    resp["Cache-Control"] = "no-cache"
    return resp
