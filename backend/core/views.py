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
from django.db.models import Count, Sum
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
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


class IngestConflict(Exception):
    """Re-extraction would overwrite an invoice that already has payments."""


def audit(org, actor, action, detail=None):
    AuditLog.objects.create(organization=org, actor=actor,
                            action=action, detail=detail or {})


# ---------------------------------------------------------------- helpers
def membership_for(user, organization_id=None):
    qs = Membership.objects.filter(user=user).select_related("organization")
    if organization_id:
        return qs.filter(organization_id=organization_id).first()
    return qs.first()


def org_or_403(request):
    membership = membership_for(
        request.user,
        request.query_params.get("org") if hasattr(request, "query_params")
        else request.GET.get("org"))
    return membership


def dec(value):
    try:
        return Decimal(str(value)) if value not in (None, "") else Decimal("0")
    except InvalidOperation:
        return Decimal("0")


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


def ingest_invoice_text(organization_id: int, text: str, actor: str) -> Invoice:
    org = Organization.objects.get(id=organization_id)
    data = run_extraction(text)
    buyer = None
    if data.get("buyer_name"):
        buyer, _ = Buyer.objects.get_or_create(
            organization=org, name=data["buyer_name"],
            defaults={"gstin": data.get("buyer_gstin") or ""})
    number = data.get("invoice_number") or \
        f"UNKNOWN-{timezone.now():%Y%m%d%H%M%S%f}"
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
            "buyer": buyer, "buyer_name_raw": data.get("buyer_name") or "",
            "invoice_date": date.fromisoformat(data["invoice_date"]) if data.get("invoice_date") else None,
            "due_date": date.fromisoformat(data["due_date"]) if data.get("due_date") else None,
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
    if amount is None or amount <= 0:
        raise ValueError("payment amount must be > 0")
    with transaction.atomic():
        locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if amount > locked.balance:
            raise ValueError("payment exceeds outstanding balance")
        payment = Payment.objects.create(
            organization=locked.organization, invoice=locked,
            amount=amount, paid_on=paid_on, reference=reference[:100],
            payer_name=payer_name[:200], method=method[:30])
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

    def get_membership(self):
        return membership_for(self.request.user,
                              self.request.query_params.get("org"))

    def get_queryset(self):
        membership = self.get_membership()
        if not membership:
            return self.queryset.none()
        return self.queryset.filter(organization=membership.organization)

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

    @action(detail=False, methods=["post"])
    def extract(self, request):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            return Response({"detail": "write role required"},
                            status=status.HTTP_403_FORBIDDEN)
        text = request.data.get("text", "")
        if not isinstance(text, str) or not text.strip():
            return Response({"detail": "text is required"}, status=400)
        if len(text) > MAX_EXTRACT_CHARS:
            return Response({"detail": "text too large"}, status=413)
        try:
            invoice = ingest_invoice_text(membership.organization_id, text,
                                          request.user.username)
        except IngestConflict as exc:
            return Response({"detail": str(exc)}, status=409)
        return Response(InvoiceSerializer(invoice).data, status=201)

    @action(detail=True, methods=["post"])
    def approve_review(self, request, pk=None):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            return Response({"detail": "write role required"}, status=403)
        invoice = self.get_object()
        if invoice.status != Invoice.Status.REVIEW:
            return Response({"detail": "invoice is not in review queue"},
                            status=409)
        for field in ("invoice_number", "due_date", "total", "subtotal"):
            if field not in request.data:
                continue
            value = request.data[field]
            if field in ("total", "subtotal"):
                value = dec(value)
                if value < 0:
                    return Response({"detail": f"{field} must be >= 0"},
                                    status=400)
            elif field == "due_date":
                try:
                    value = date.fromisoformat(str(value))
                except ValueError:
                    return Response({"detail": "due_date must be YYYY-MM-DD"},
                                    status=400)
            else:
                value = str(value).strip()
                if not value or len(value) > 64:
                    return Response({"detail": "invalid invoice_number"},
                                    status=400)
                clash = Invoice.objects.filter(
                    organization=invoice.organization,
                    invoice_number=value).exclude(pk=invoice.pk).exists()
                if clash:
                    return Response(
                        {"detail": "invoice_number already exists"},
                        status=409)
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
        try:
            level = int(request.data.get("level", 0))
        except (TypeError, ValueError):
            return Response({"detail": "level must be an integer"},
                            status=400)
        if not 0 <= level <= 4:
            return Response({"detail": "level must be 0-4"}, status=400)
        draft = draft_followup(invoice, level)
        followup = FollowUp.objects.create(
            organization=invoice.organization, invoice=invoice,
            level=draft["level"], subject=draft["subject"], body=draft["body"])
        return Response(FollowUpSerializer(followup).data, status=201)


class PaymentViewSet(OrgScopedViewSet):
    queryset = Payment.objects.all()
    serializer_class = PaymentSerializer


class BankTransactionViewSet(OrgScopedViewSet):
    queryset = BankTransaction.objects.select_related("matched_invoice").all()
    serializer_class = BankTransactionSerializer

    @action(detail=False, methods=["post"])
    def import_csv(self, request):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            return Response({"detail": "write role required"}, status=403)
        raw = request.data.get("csv", "")
        if not isinstance(raw, str) or not raw.strip():
            return Response({"detail": "csv is required"}, status=400)
        if len(raw) > MAX_CSV_CHARS:
            return Response({"detail": "csv too large"}, status=413)
        reader = csv.DictReader(io.StringIO(raw))
        if not reader.fieldnames or not {"date", "amount"} <= set(
                reader.fieldnames):
            return Response({"detail": "csv needs date,amount columns"},
                            status=400)

        def clean(value, limit):
            value = (value or "").strip()[:limit]
            # Neutralise spreadsheet formula injection on later export.
            if value[:1] in ("=", "+", "-", "@", "\t", "\r"):
                value = "'" + value
            return value

        created, skipped = [], 0
        with transaction.atomic():
            for row in reader:
                if len(created) + skipped >= MAX_CSV_ROWS:
                    return Response({"detail": "too many rows"}, status=413)
                try:
                    txn_date = date.fromisoformat((row["date"] or "").strip())
                    amount = Decimal(str(row["amount"]).replace(",", ""))
                    if amount <= 0:
                        raise ValueError
                except (KeyError, ValueError, InvalidOperation):
                    skipped += 1
                    continue
                created.append(BankTransaction.objects.create(
                    organization=membership.organization,
                    txn_date=txn_date, amount=amount,
                    narration=clean(row.get("narration"), 300),
                    reference=clean(row.get("reference"), 100)))
        audit(membership.organization, request.user.username,
              "bank_transactions.imported",
              {"imported": len(created), "skipped": skipped})
        from .tasks import reconcile_organization_task
        suggested = reconcile_organization_task.delay(
            membership.organization_id)
        return Response({"imported": len(created), "skipped": skipped,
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
    invoices = list(Invoice.objects.filter(organization=org))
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
    key = request.data.get("idempotency_key")
    org_id = request.data.get("organization_id")
    if not key or not org_id or len(str(key)) > 200:
        return Response({"detail": "idempotency_key and organization_id "
                                   "required"}, status=400)
    amount = dec(request.data.get("amount"))
    if amount <= 0:
        return Response({"detail": "amount must be > 0"}, status=400)
    try:
        paid_on = (date.fromisoformat(str(request.data["paid_on"]))
                   if request.data.get("paid_on") else date.today())
    except ValueError:
        return Response({"detail": "paid_on must be YYYY-MM-DD"}, status=400)
    method = str(request.data.get("method", "upi"))[:30]
    org = get_object_or_404(Organization, id=org_id)
    with transaction.atomic():
        event, created = PaymentEvent.objects.get_or_create(
            idempotency_key=key, defaults={"organization": org,
                                           "payload": request.data})
        event = PaymentEvent.objects.select_for_update().get(pk=event.pk)
        if event.organization_id != org.id:
            return Response({"detail": "idempotency_key belongs to "
                                       "another organization"}, status=409)
        if event.processed:
            return Response({"duplicate": True, "processed": True})
        invoice = Invoice.objects.filter(
            organization=org,
            invoice_number=request.data.get("invoice_number")).first()
        if invoice:
            try:
                apply_payment(invoice, amount, paid_on,
                              reference=str(request.data.get(
                                  "reference", ""))[:100],
                              payer_name=str(request.data.get(
                                  "payer_name", ""))[:200],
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
        "outstanding": str(sum(i.balance for i in invoices
                               if i.balance > 0)),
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
    new_role = request.data.get("role")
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
            reader = csv.DictReader(io.StringIO(request.POST.get("csv", "")))
            n = 0
            for row in reader:
                try:
                    BankTransaction.objects.create(
                        organization=org, txn_date=row["date"],
                        amount=dec(row["amount"]),
                        narration=row.get("narration", ""),
                        reference=row.get("reference", ""))
                    n += 1
                except (KeyError, ValueError):
                    continue
            from .tasks import reconcile_organization_task
            reconcile_organization_task.delay(org.id)
            messages.success(request, f"Imported {n} transactions.")
        elif request.POST.get("action") == "confirm":
            txn = get_object_or_404(BankTransaction,
                                    pk=request.POST.get("txn"),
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
        followup = get_object_or_404(FollowUp, pk=request.POST.get("id"),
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
    invoices = list(Invoice.objects.filter(organization=org))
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
