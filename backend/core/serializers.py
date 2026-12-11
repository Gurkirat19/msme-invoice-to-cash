from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from rest_framework import serializers

from .models import BankTransaction, Buyer, FollowUp, Invoice, Payment


class OrgScopedSerializer(serializers.ModelSerializer):
    """Reject FK references to another organization's rows (IDOR guard)."""

    fk_fields = ()

    def validate(self, attrs):
        org = self.context.get("organization")
        if org is not None:
            for field in self.fk_fields:
                obj = attrs.get(field)
                if obj is not None and obj.organization_id != org.id:
                    raise serializers.ValidationError(
                        {field: "belongs to another organization"})
        return attrs


class BuyerSerializer(OrgScopedSerializer):
    class Meta:
        model = Buyer
        fields = "__all__"
        read_only_fields = ["organization", "created_at"]

    def validate_credit_days(self, value):
        if isinstance(value, bool) or not 0 <= value <= 365:
            raise serializers.ValidationError("must be 0-365")
        return value


class InvoiceSerializer(OrgScopedSerializer):
    fk_fields = ("buyer",)
    balance = serializers.DecimalField(max_digits=14, decimal_places=2,
                                       read_only=True)
    days_overdue = serializers.IntegerField(read_only=True)
    buyer_name = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = "__all__"
        read_only_fields = ["organization", "amount_paid", "extraction",
                            "status", "created_at", "updated_at"]

    def get_buyer_name(self, obj):
        return obj.buyer.name if obj.buyer else obj.buyer_name_raw

    def validate(self, attrs):
        attrs = super().validate(attrs)
        for field in ("subtotal", "cgst", "sgst", "igst", "total"):
            if attrs.get(field) is not None and attrs[field] < 0:
                raise serializers.ValidationError({field: "must be >= 0"})
        invoice_date = attrs.get(
            "invoice_date",
            self.instance.invoice_date if self.instance else None)
        due_date = attrs.get(
            "due_date", self.instance.due_date if self.instance else None)
        if invoice_date and due_date and due_date < invoice_date:
            raise serializers.ValidationError(
                {"due_date": "must not be before invoice_date"})
        return attrs


def _sync_invoice_paid(invoice):
    """Recompute amount_paid/status from Payment rows (single source)."""
    locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
    locked.amount_paid = (locked.payments.aggregate(s=Sum("amount"))["s"]
                          or Decimal("0"))
    locked.refresh_status()
    locked.save()
    return locked


class PaymentSerializer(OrgScopedSerializer):
    """Direct API payments obey the same rules as apply_payment: amount
    must not exceed the invoice balance, and the invoice's amount_paid /
    status are kept in sync (previously a POST here created an orphan
    payment that never reduced the balance, and overpay was accepted).
    """

    fk_fields = ("invoice",)

    class Meta:
        model = Payment
        fields = "__all__"
        read_only_fields = ["organization", "created_at"]

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("must be > 0")
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        invoice = attrs.get("invoice") or (
            self.instance.invoice if self.instance else None)
        amount = attrs.get("amount", self.instance.amount
                           if self.instance else None)
        if invoice is not None and amount is not None:
            # On update, this payment's current amount is already counted
            # in amount_paid, so it is part of the available headroom.
            headroom = invoice.balance
            if self.instance is not None and \
                    self.instance.invoice_id == invoice.id:
                headroom += self.instance.amount
            if amount > headroom:
                raise serializers.ValidationError(
                    {"amount": "exceeds outstanding balance"})
        return attrs

    def create(self, validated_data):
        with transaction.atomic():
            invoice = validated_data.get("invoice")
            if invoice is not None:
                # Re-check under the row lock (validate() ran unlocked).
                locked = Invoice.objects.select_for_update().get(
                    pk=invoice.pk)
                if validated_data["amount"] > locked.balance:
                    raise serializers.ValidationError(
                        {"amount": "exceeds outstanding balance"})
            payment = super().create(validated_data)
            if payment.invoice_id:
                _sync_invoice_paid(payment.invoice)
            return payment

    def update(self, instance, validated_data):
        old_invoice_id = instance.invoice_id
        with transaction.atomic():
            payment = super().update(instance, validated_data)
            for invoice_id in {old_invoice_id, payment.invoice_id} - {None}:
                _sync_invoice_paid(Invoice(pk=invoice_id))
            return payment


class BankTransactionSerializer(OrgScopedSerializer):
    fk_fields = ("matched_invoice",)

    class Meta:
        model = BankTransaction
        fields = "__all__"
        read_only_fields = ["organization", "matched_invoice",
                            "match_confidence", "match_reasons", "status",
                            "created_at"]

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("must be > 0")
        return value


class FollowUpSerializer(OrgScopedSerializer):
    fk_fields = ("invoice",)

    class Meta:
        model = FollowUp
        fields = "__all__"
        read_only_fields = ["organization", "approved_by", "status",
                            "created_at"]

    def validate_level(self, value):
        if isinstance(value, bool) or not 1 <= value <= 4:
            raise serializers.ValidationError("must be 1-4")
        return value
