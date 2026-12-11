from django.contrib import admin

from .models import (AuditLog, BankTransaction, Buyer, FollowUp, Invoice,
                     Membership, Organization, Payment)

for model in (Organization, Membership, Buyer, Invoice, Payment,
              BankTransaction, FollowUp, AuditLog):
    admin.site.register(model)
