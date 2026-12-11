from django.contrib import admin

from .models import (AuditLog, BankTransaction, Buyer, FollowUp, Invoice,
                     Membership, Organization, Payment, PaymentEvent)

for model in (Organization, Membership, Buyer, Invoice, Payment,
              BankTransaction, FollowUp, PaymentEvent):
    admin.site.register(model)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    """Audit trail is append-only, even for staff."""

    list_display = ("created_at", "organization", "actor", "action")
    readonly_fields = ("organization", "actor", "action", "detail",
                       "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
