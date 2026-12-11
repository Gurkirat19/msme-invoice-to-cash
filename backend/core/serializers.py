from rest_framework import serializers

from .models import BankTransaction, Buyer, FollowUp, Invoice, Payment


class BuyerSerializer(serializers.ModelSerializer):
    class Meta:
        model = Buyer
        fields = "__all__"
        read_only_fields = ["organization"]


class InvoiceSerializer(serializers.ModelSerializer):
    balance = serializers.DecimalField(max_digits=14, decimal_places=2,
                                       read_only=True)
    days_overdue = serializers.IntegerField(read_only=True)
    buyer_name = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = "__all__"
        read_only_fields = ["organization", "amount_paid", "extraction",
                            "created_at", "updated_at"]

    def get_buyer_name(self, obj):
        return obj.buyer.name if obj.buyer else obj.buyer_name_raw


class PaymentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Payment
        fields = "__all__"
        read_only_fields = ["organization"]


class BankTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = BankTransaction
        fields = "__all__"
        read_only_fields = ["organization"]


class FollowUpSerializer(serializers.ModelSerializer):
    class Meta:
        model = FollowUp
        fields = "__all__"
        read_only_fields = ["organization", "approved_by"]
