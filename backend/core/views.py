import csv
import io
import logging
from datetime import date
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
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
    invoice, created = Invoice.objects.update_or_create(
        organization=org,
        invoice_number=data.get("invoice_number") or f"UNKNOWN-{timezone.now():%H%M%S}",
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
    with transaction.atomic():
        payment = Payment.objects.create(
            organization=invoice.organization, invoice=invoice,
            amount=amount, paid_on=paid_on, reference=reference,
            payer_name=payer_name, method=method)
        invoice.amount_paid += amount
        invoice.refresh_status()
        invoice.save()
    return payment


# ------------------------------------------------------------------- API
class OrgScopedViewSet(viewsets.ModelViewSet):
    def get_membership(self):
        return membership_for(self.request.user,
                              self.request.query_params.get("org"))

    def get_queryset(self):
        membership = self.get_membership()
        if not membership:
            return self.queryset.none()
        return self.queryset.filter(organization=membership.organization)

    def perform_create(self, serializer):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Write access requires owner/accountant role.")
        serializer.save(organization=membership.organization)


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
        if not text.strip():
            return Response({"detail": "text is required"}, status=400)
        invoice = ingest_invoice_text(membership.organization_id, text,
                                      request.user.username)
        return Response(InvoiceSerializer(invoice).data, status=201)

    @action(detail=True, methods=["post"])
    def approve_review(self, request, pk=None):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            return Response({"detail": "write role required"}, status=403)
        invoice = self.get_object()
        for field in ("invoice_number", "due_date", "total", "subtotal"):
            if field in request.data:
                setattr(invoice, field,
                        dec(request.data[field]) if field in ("total", "subtotal")
                        else request.data[field])
        invoice.status = Invoice.Status.ISSUED
        invoice.refresh_status()
        invoice.save()
        AuditLog.objects.create(organization=invoice.organization,
                                actor=request.user.username,
                                action="invoice.review_approved",
                                detail={"invoice": invoice.invoice_number})
        return Response(InvoiceSerializer(invoice).data)

    @action(detail=True, methods=["post"])
    def draft_followup(self, request, pk=None):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            return Response({"detail": "write role required"}, status=403)
        invoice = self.get_object()
        draft = draft_followup(invoice, int(request.data.get("level", 0)))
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
        reader = csv.DictReader(io.StringIO(raw))
        created = []
        for row in reader:
            try:
                txn = BankTransaction.objects.create(
                    organization=membership.organization,
                    txn_date=row["date"], amount=dec(row["amount"]),
                    narration=row.get("narration", ""),
                    reference=row.get("reference", ""))
                created.append(txn)
            except (KeyError, ValueError):
                continue
        from .tasks import reconcile_organization_task
        suggested = reconcile_organization_task.delay(
            membership.organization_id)
        return Response({"imported": len(created),
                         "suggested_matches": suggested.get()
                         if hasattr(suggested, "get") else suggested},
                        status=201)

    @action(detail=True, methods=["post"])
    def confirm_match(self, request, pk=None):
        membership = self.get_membership()
        if not membership or not membership.can_write:
            return Response({"detail": "write role required"}, status=403)
        txn = self.get_object()
        if not txn.matched_invoice:
            return Response({"detail": "no suggested invoice"}, status=400)
        apply_payment(txn.matched_invoice, txn.amount, txn.txn_date,
                      reference=txn.reference, payer_name=txn.narration)
        txn.status = BankTransaction.MatchStatus.MATCHED
        txn.save()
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
        followup.status = FollowUp.Status.APPROVED
        followup.approved_by = request.user
        followup.save()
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

    Same idempotency_key replayed -> 200 {duplicate: true}, never double
    applied. Optional shared secret via X-Webhook-Secret when configured.
    """
    if settings.WEBHOOK_SECRET and request.headers.get(
            "X-Webhook-Secret") != settings.WEBHOOK_SECRET:
        return Response({"detail": "bad secret"}, status=401)
    key = request.data.get("idempotency_key")
    org_id = request.data.get("organization_id")
    if not key or not org_id:
        return Response({"detail": "idempotency_key and organization_id "
                                   "required"}, status=400)
    org = get_object_or_404(Organization, id=org_id)
    event, created = PaymentEvent.objects.get_or_create(
        idempotency_key=key, defaults={"organization": org,
                                       "payload": request.data})
    if not created and event.processed:
        return Response({"duplicate": True, "processed": True})
    invoice = Invoice.objects.filter(
        organization=org,
        invoice_number=request.data.get("invoice_number")).first()
    if invoice:
        apply_payment(invoice, dec(request.data.get("amount")),
                      request.data.get("paid_on") or date.today(),
                      reference=request.data.get("reference", ""),
                      payer_name=request.data.get("payer_name", ""),
                      method=request.data.get("method", "upi"))
    event.processed = True
    event.save()
    AuditLog.objects.create(organization=org, actor="webhook",
                            action="payment.webhook",
                            detail={"key": key, "matched": bool(invoice)})
    return Response({"duplicate": False, "processed": True,
                     "matched_invoice": invoice.invoice_number if invoice
                     else None})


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
        elif request.POST.get("action") == "approve_review":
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
    invoices = Invoice.objects.filter(
        organization=membership.organization, status=Invoice.Status.REVIEW
    ).select_related("buyer")
    return render(request, "core/review.html",
                  {"org": membership.organization, "invoices": invoices})


@login_required
def reconciliation(request):
    membership = _ctx(request)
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
            if txn.matched_invoice:
                apply_payment(txn.matched_invoice, txn.amount, txn.txn_date,
                              reference=txn.reference,
                              payer_name=txn.narration)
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
