from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone


class Organization(models.Model):
    name = models.CharField(max_length=200)
    gstin = models.CharField(max_length=15, blank=True)
    city = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class Membership(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ACCOUNTANT = "accountant", "Accountant"
        VIEWER = "viewer", "Viewer"

    user = models.ForeignKey(settings.AUTH_USER_MODEL,
                             on_delete=models.CASCADE,
                             related_name="memberships")
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE,
                                     related_name="memberships")
    role = models.CharField(max_length=20, choices=Role.choices,
                            default=Role.VIEWER)

    class Meta:
        unique_together = ("user", "organization")

    @property
    def can_write(self):
        return self.role in (self.Role.OWNER, self.Role.ACCOUNTANT)


class Buyer(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE,
                                     related_name="buyers")
    name = models.CharField(max_length=200)
    gstin = models.CharField(max_length=15, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=20, blank=True)
    city = models.CharField(max_length=100, blank=True)
    credit_days = models.PositiveIntegerField(default=45)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        unique_together = ("organization", "name")

    def __str__(self):
        return self.name


class Invoice(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        REVIEW = "review", "Needs review"
        ISSUED = "issued", "Issued"
        PART_PAID = "part_paid", "Part paid"
        PAID = "paid", "Paid"
        OVERDUE = "overdue", "Overdue"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE,
                                     related_name="invoices")
    buyer = models.ForeignKey(Buyer, on_delete=models.PROTECT,
                              related_name="invoices", null=True, blank=True)
    buyer_name_raw = models.CharField(max_length=200, blank=True)
    invoice_number = models.CharField(max_length=64)
    invoice_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2,
                                   default=Decimal("0"))
    cgst = models.DecimalField(max_digits=14, decimal_places=2,
                               default=Decimal("0"))
    sgst = models.DecimalField(max_digits=14, decimal_places=2,
                               default=Decimal("0"))
    igst = models.DecimalField(max_digits=14, decimal_places=2,
                               default=Decimal("0"))
    total = models.DecimalField(max_digits=14, decimal_places=2,
                                default=Decimal("0"))
    amount_paid = models.DecimalField(max_digits=14, decimal_places=2,
                                      default=Decimal("0"))
    status = models.CharField(max_length=20, choices=Status.choices,
                              default=Status.ISSUED)
    source_text = models.TextField(blank=True)
    extraction = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-due_date", "-id"]
        unique_together = ("organization", "invoice_number")
        indexes = [models.Index(fields=["organization", "status", "due_date"])]

    @property
    def balance(self):
        return self.total - self.amount_paid

    @property
    def days_overdue(self):
        if not self.due_date or self.balance <= 0:
            return 0
        return max(0, (timezone.localdate() - self.due_date).days)

    def refresh_status(self):
        if self.status == self.Status.REVIEW:
            return
        if self.balance <= 0 and self.total > 0:
            self.status = self.Status.PAID
        elif self.amount_paid > 0:
            self.status = (self.Status.OVERDUE if self.days_overdue
                           else self.Status.PART_PAID)
        elif self.days_overdue:
            self.status = self.Status.OVERDUE
        else:
            self.status = self.Status.ISSUED

    def __str__(self):
        return f"{self.invoice_number} ({self.balance} due)"


class Payment(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE,
                                     related_name="payments")
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE,
                                related_name="payments", null=True, blank=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    paid_on = models.DateField()
    method = models.CharField(max_length=30, default="bank_transfer")
    reference = models.CharField(max_length=100, blank=True)  # UTR / UPI ref
    payer_name = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class BankTransaction(models.Model):
    class MatchStatus(models.TextChoices):
        UNMATCHED = "unmatched", "Unmatched"
        SUGGESTED = "suggested", "Suggested match"
        MATCHED = "matched", "Matched"
        IGNORED = "ignored", "Ignored"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE,
                                     related_name="bank_transactions")
    txn_date = models.DateField()
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    narration = models.CharField(max_length=300)
    reference = models.CharField(max_length=100, blank=True)
    matched_invoice = models.ForeignKey(Invoice, on_delete=models.SET_NULL,
                                        null=True, blank=True,
                                        related_name="bank_transactions")
    match_confidence = models.FloatField(default=0.0)
    match_reasons = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=20, choices=MatchStatus.choices,
                              default=MatchStatus.UNMATCHED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-txn_date", "-id"]


class PaymentEvent(models.Model):
    """Idempotent webhook inbox: same idempotency_key never applies twice."""
    idempotency_key = models.CharField(max_length=200, unique=True)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE,
                                     related_name="payment_events")
    payload = models.JSONField(default=dict)
    processed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)


class FollowUp(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft — awaiting approval"
        APPROVED = "approved", "Approved"
        SENT = "sent", "Sent"
        DISMISSED = "dismissed", "Dismissed"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE,
                                     related_name="followups")
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE,
                                related_name="followups")
    level = models.PositiveIntegerField(default=1)  # escalation 1..4
    channel = models.CharField(max_length=20, default="email")
    subject = models.CharField(max_length=300)
    body = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices,
                              default=Status.DRAFT)
    created_at = models.DateTimeField(auto_now_add=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True,
                                    blank=True, on_delete=models.SET_NULL)


class AuditLog(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE,
                                     related_name="audit_logs", null=True)
    actor = models.CharField(max_length=150, default="system")
    action = models.CharField(max_length=100)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
