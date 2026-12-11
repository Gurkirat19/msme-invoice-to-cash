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
        if not 0 <= value <= 365:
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
        return attrs


class PaymentSerializer(OrgScopedSerializer):
    fk_fields = ("invoice",)

    class Meta:
        model = Payment
        fields = "__all__"
        read_only_fields = ["organization", "created_at"]

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("must be > 0")
        return value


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
