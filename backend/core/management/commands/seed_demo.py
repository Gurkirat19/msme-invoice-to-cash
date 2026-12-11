"""Seed a realistic fictional MSME demo dataset.

All companies are fictional. Demo login: owner@demo.in / demo12345
(owner), accountant@demo.in / demo12345, viewer@demo.in / demo12345.
"""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.models import (AuditLog, BankTransaction, Buyer, FollowUp, Invoice,
                         Membership, Organization, Payment)
from core.services import draft_followup

BUYERS = [
    ("Pune Auto Components Ltd", "27AAECP5678G1Z2", "Pune", 45),
    ("Surat Garment House", "24AAHCS3456J1Z1", "Surat", 30),
    ("Indore Cold Storage Pvt Ltd", "", "Indore", 45),
    ("Bengaluru Finserve Ltd", "29AAKCB9012H1Z6", "Bengaluru", 45),
    ("Ahmednagar Dairy Cooperative", "", "Ahmednagar", 60),
    ("Nagpur Infra Projects Ltd", "27AAFCN3456J1Z3", "Nagpur", 90),
    ("Mumbai Retail Chain", "27AAHCM7890K1Z8", "Mumbai", 30),
    ("Delhi Apparel Distributors", "07AAECD2345L1Z4", "Delhi", 45),
]

# (buyer_idx, invoice_no, days_ago_issued, credit_days, subtotal, tax_rate,
#  paid_fraction)
INVOICES = [
    (0, "SGP/2026/1018", 118, 45, "100000", "0.18", 1.0),
    (0, "SGP/2026/1031", 76, 45, "145000", "0.18", 1.0),
    (0, "SGP/2026/1042", 38, 45, "100000", "0.18", 0.0),
    (1, "SGP/2026/1024", 95, 30, "250000", "0.05", 0.4),
    (1, "SGP/2026/1047", 22, 30, "180000", "0.05", 0.0),
    (2, "SGP/2026/1036", 64, 45, "125000", "0.18", 0.0),
    (3, "SGP/2026/1040", 41, 45, "80000", "0.18", 0.5),
    (4, "SGP/2026/1029", 82, 60, "45500", "0.12", 0.0),
    (5, "SGP/2026/1011", 132, 90, "640000", "0.18", 0.6),
    (5, "SGP/2026/1044", 30, 90, "320000", "0.18", 0.0),
    (6, "SGP/2026/1033", 58, 30, "96000", "0.18", 0.0),
    (7, "SGP/2026/1049", 12, 45, "60000", "0.05", 0.0),
    (6, "SGP/2026/1052", 6, 30, "54000", "0.18", 0.0),
    (3, "SGP/2026/1055", 3, 45, "112000", "0.18", 0.0),
]


class Command(BaseCommand):
    help = "Seed fictional demo data (non-destructive: skips if demo org or demo users already exist; never resets passwords or deletes data)"

    def handle(self, *args, **options):
        if Organization.objects.filter(name="Shree Ganesh Polymers").exists():
            self.stdout.write("Demo data already present, skipping.")
            return
        User = get_user_model()
        demo_emails = ["owner@demo.in", "accountant@demo.in",
                       "viewer@demo.in"]
        if User.objects.filter(username__in=demo_emails).exists():
            # Never reset an existing account's password or hijack it into
            # the demo org (e.g. a real user registered that email).
            self.stdout.write(
                "Demo username already exists without demo org; "
                "skipping seed to avoid touching existing accounts.")
            return
        with transaction.atomic():
            self._seed()
        self.stdout.write(self.style.SUCCESS(
            "Seeded Shree Ganesh Polymers demo. Login owner@demo.in / "
            "demo12345"))

    def _seed(self):
        org = Organization.objects.create(
            name="Shree Ganesh Polymers", gstin="27AAKCS1234F1Z5",
            city="Pune")
        User = get_user_model()
        for email, role in [("owner@demo.in", "owner"),
                            ("accountant@demo.in", "accountant"),
                            ("viewer@demo.in", "viewer")]:
            user = User.objects.create_user(
                username=email, email=email, password="demo12345",
                is_staff=False, is_superuser=False)
            Membership.objects.create(user=user, organization=org, role=role)

        buyers = [Buyer.objects.create(
            organization=org, name=name, gstin=gstin, city=city,
            credit_days=credit, email=f"accounts@{name.split()[0].lower()}"
            ".example.in") for name, gstin, city, credit in BUYERS]

        today = timezone.localdate()
        invoices = []
        for idx, number, ago, credit, subtotal, rate, paid_frac in INVOICES:
            subtotal_d, rate_d = Decimal(subtotal), Decimal(rate)
            tax = (subtotal_d * rate_d).quantize(Decimal("0.01"))
            total = subtotal_d + tax
            issued = today - timedelta(days=ago)
            invoice = Invoice.objects.create(
                organization=org, buyer=buyers[idx],
                buyer_name_raw=buyers[idx].name, invoice_number=number,
                invoice_date=issued, due_date=issued + timedelta(days=credit),
                subtotal=subtotal_d, cgst=tax / 2, sgst=tax / 2,
                total=total,
                amount_paid=(total * Decimal(str(paid_frac)))
                .quantize(Decimal("0.01")),
                source_text=f"Invoice No: {number}\nBill To: "
                            f"{buyers[idx].name}\nGrand Total: Rs. {total}",
                extraction={"overall_confidence": 0.96,
                            "engine": "rules-fallback",
                            "confidence": {"invoice_number": 0.97,
                                           "total": 0.95, "buyer_name": 0.9}})
            invoice.refresh_status()
            invoice.save()
            invoices.append(invoice)
            if paid_frac:
                Payment.objects.create(
                    organization=org, invoice=invoice,
                    amount=invoice.amount_paid,
                    paid_on=min(today, invoice.due_date + timedelta(days=9)),
                    method="bank_transfer",
                    reference=f"UTR{100000000 + invoice.id}",
                    payer_name=buyers[idx].name)

        # One low-confidence extraction waiting in the review queue.
        Invoice.objects.create(
            organization=org, buyer=buyers[6],
            buyer_name_raw="Mumbai Retail Chain",
            invoice_number="SGP/2026/1058",
            invoice_date=today - timedelta(days=2),
            due_date=today + timedelta(days=43),
            subtotal=Decimal("10000"), cgst=Decimal("900"),
            sgst=Decimal("900"), total=Decimal("15000"),
            status=Invoice.Status.REVIEW,
            source_text="Invoice No: SGP/2026/1058\nBill To: Mumbai Retail "
                        "Chain\nTaxable Value: Rs. 10,000\nCGST: Rs. 900\n"
                        "SGST: Rs. 900\nGrand Total: Rs. 15,000",
            extraction={"overall_confidence": 0.61,
                        "engine": "rules-fallback",
                        "warnings": ["total 15000.00 != subtotal 10000.00 "
                                     "+ taxes 1800.00"],
                        "confidence": {"invoice_number": 0.97,
                                       "buyer_name": 0.9, "total": 0.55,
                                       "subtotal": 0.95}})

        # Bank credits: one exact match, one part-payment, one unmatched.
        exact = invoices[2]
        BankTransaction.objects.create(
            organization=org, txn_date=today - timedelta(days=1),
            amount=exact.balance,
            narration=f"NEFT PUNE AUTO COMPONENTS {exact.invoice_number}",
            reference="UTR8829104756")

        BankTransaction.objects.create(
            organization=org, txn_date=today - timedelta(days=3),
            amount=Decimal("50000"),
            narration="UPI SURAT GARMENT HOUSE part payment",
            reference="UPI6192837465")
        BankTransaction.objects.create(
            organization=org, txn_date=today - timedelta(days=2),
            amount=Decimal("12500"),
            narration="IMPS UNKNOWN TRADERS advance", reference="IMPS77812")

        from core.tasks import reconcile_organization_task
        reconcile_organization_task.delay(org.id)

        for invoice in invoices:
            if invoice.days_overdue >= 20:
                draft = draft_followup(invoice, 0)
                FollowUp.objects.create(
                    organization=org, invoice=invoice, level=draft["level"],
                    subject=draft["subject"], body=draft["body"])

        AuditLog.objects.create(
            organization=org, actor="system", action="demo.seeded",
            detail={"invoices": len(invoices) + 1, "buyers": len(buyers)})
