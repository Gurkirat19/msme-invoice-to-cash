"""Security / data-loss regression tests + admin panel tests."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .models import (AuditLog, BankTransaction, Buyer, FollowUp, Invoice,
                     Membership, Organization, Payment)
from .views import IngestConflict, ingest_invoice_text

TODAY = timezone.localdate()
SAMPLE = """TAX INVOICE
Bill To: Pune Auto Components Ltd
Invoice No: SGP/2026/2001
Invoice Date: 03/11/2026
Due Date: 18/12/2026
Taxable Value: Rs. 1,00,000.00
CGST @9%: Rs. 9,000.00
SGST @9%: Rs. 9,000.00
Grand Total: Rs. 1,18,000.00"""


@override_settings(PASSWORD_HASHERS=[
    "django.contrib.auth.hashers.MD5PasswordHasher"])
class SecurityBase(TestCase):
    def setUp(self):
        User = get_user_model()
        self.org = Organization.objects.create(name="Seller Co")
        self.other_org = Organization.objects.create(name="Other Co")
        self.owner = User.objects.create_user("owner@x.in",
                                              password="pw123456")
        self.accountant = User.objects.create_user("acc@x.in",
                                                   password="pw123456")
        self.viewer = User.objects.create_user("viewer@x.in",
                                               password="pw123456")
        self.outsider = User.objects.create_user("out@x.in",
                                                 password="pw123456")
        Membership.objects.create(user=self.owner, organization=self.org,
                                  role="owner")
        Membership.objects.create(user=self.accountant,
                                  organization=self.org, role="accountant")
        Membership.objects.create(user=self.viewer, organization=self.org,
                                  role="viewer")
        Membership.objects.create(user=self.outsider,
                                  organization=self.other_org, role="owner")
        self.buyer = Buyer.objects.create(organization=self.org,
                                          name="Buyer One")
        self.client = APIClient()

    def auth(self, user):
        resp = self.client.post("/api/auth/token/",
                                {"username": user.username,
                                 "password": "pw123456"}, format="json")
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {resp.data['access']}")

    def make_invoice(self, number="INV-1", total="118000", paid="0",
                     org=None, buyer=None, status=None):
        inv = Invoice.objects.create(
            organization=org or self.org, buyer=buyer or self.buyer,
            buyer_name_raw=(buyer or self.buyer).name,
            invoice_number=number, invoice_date=TODAY - timedelta(days=50),
            due_date=TODAY - timedelta(days=5), subtotal=Decimal("100000"),
            total=Decimal(total), amount_paid=Decimal(paid))
        if status:
            inv.status = status
        else:
            inv.refresh_status()
        inv.save()
        return inv


class RbacAndIdorTests(SecurityBase):
    def test_viewer_cannot_patch_or_delete(self):
        inv = self.make_invoice()
        self.auth(self.viewer)
        self.assertEqual(
            self.client.patch(f"/api/invoices/{inv.id}/",
                              {"total": "1"}, format="json").status_code, 403)
        self.assertEqual(
            self.client.delete(f"/api/invoices/{inv.id}/").status_code, 405)
        self.assertEqual(
            self.client.patch(f"/api/buyers/{self.buyer.id}/",
                              {"name": "Hacked"}, format="json").status_code,
            403)

    def test_owner_cannot_delete_financial_records(self):
        inv = self.make_invoice()
        self.auth(self.owner)
        self.assertEqual(
            self.client.delete(f"/api/invoices/{inv.id}/").status_code, 405)
        self.assertTrue(Invoice.objects.filter(pk=inv.pk).exists())

    def test_cross_org_invoice_404_on_actions(self):
        other_buyer = Buyer.objects.create(organization=self.other_org,
                                           name="Other Buyer")
        inv = self.make_invoice("THEIRS", org=self.other_org,
                                buyer=other_buyer, status="review")
        self.auth(self.owner)
        self.assertEqual(self.client.post(
            f"/api/invoices/{inv.id}/approve_review/", {},
            format="json").status_code, 404)
        self.assertEqual(self.client.post(
            f"/api/invoices/{inv.id}/draft_followup/", {},
            format="json").status_code, 404)

    def test_cross_org_fk_rejected(self):
        other_buyer = Buyer.objects.create(organization=self.other_org,
                                           name="Other Buyer")
        self.auth(self.owner)
        resp = self.client.post("/api/invoices/", {
            "buyer": other_buyer.id, "invoice_number": "X-1",
            "total": "100"}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_status_mass_assignment_blocked(self):
        self.auth(self.owner)
        resp = self.client.post("/api/invoices/", {
            "buyer": self.buyer.id, "invoice_number": "X-2",
            "total": "100", "status": "paid", "amount_paid": "100"},
            format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertNotEqual(resp.data["status"], "paid")
        self.assertEqual(resp.data["amount_paid"], "0.00")

    def test_dashboard_exposes_current_user_role(self):
        self.auth(self.viewer)
        resp = self.client.get("/api/dashboard/")
        self.assertEqual(resp.data["current_user"]["role"], "viewer")
        self.assertFalse(resp.data["current_user"]["is_owner"])


class AdminPanelTests(SecurityBase):
    def test_owner_can_access_admin(self):
        self.auth(self.owner)
        for url in ("/api/admin/overview/", "/api/admin/members/",
                    "/api/admin/audit-logs/", "/api/admin/system/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        members = self.client.get("/api/admin/members/").data
        self.assertEqual(len(members), 3)

    def test_accountant_and_viewer_get_403(self):
        for user in (self.accountant, self.viewer, self.outsider):
            self.auth(user)
            # outsider is owner of a *different* org: sees only own org,
            # never Seller Co members.
            resp = self.client.get("/api/admin/members/")
            if user is self.outsider:
                usernames = [m["username"] for m in resp.data]
                self.assertNotIn("owner@x.in", usernames)
            else:
                self.assertEqual(resp.status_code, 403)
                self.assertEqual(
                    self.client.get("/api/admin/overview/").status_code, 403)

    def test_role_change_audited(self):
        self.auth(self.owner)
        member = Membership.objects.get(user=self.viewer)
        resp = self.client.patch(f"/api/admin/members/{member.id}/role/",
                                 {"role": "accountant"}, format="json")
        self.assertEqual(resp.status_code, 200)
        member.refresh_from_db()
        self.assertEqual(member.role, "accountant")
        self.assertTrue(AuditLog.objects.filter(
            action="membership.role_changed").exists())

    def test_last_owner_and_self_demotion_blocked(self):
        self.auth(self.owner)
        member = Membership.objects.get(user=self.owner)
        resp = self.client.patch(f"/api/admin/members/{member.id}/role/",
                                 {"role": "viewer"}, format="json")
        self.assertEqual(resp.status_code, 400)
        member.refresh_from_db()
        self.assertEqual(member.role, "owner")

    def test_invalid_role_rejected(self):
        self.auth(self.owner)
        member = Membership.objects.get(user=self.viewer)
        resp = self.client.patch(f"/api/admin/members/{member.id}/role/",
                                 {"role": "superuser"}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_system_info_no_secrets(self):
        self.auth(self.owner)
        resp = self.client.get("/api/admin/system/")
        self.assertIn("database_engine", resp.data)
        self.assertNotIn("secret", str(resp.data).lower())


class DataLossTests(SecurityBase):
    def test_confirm_match_twice_never_double_applies(self):
        inv = self.make_invoice("SGP/2026/1042")
        txn = BankTransaction.objects.create(
            organization=self.org, txn_date=TODAY, amount=Decimal("118000"),
            narration="NEFT SGP/2026/1042", reference="UTR1",
            matched_invoice=inv, status="suggested", match_confidence=1.0)
        self.auth(self.owner)
        first = self.client.post(
            f"/api/bank-transactions/{txn.id}/confirm_match/", {},
            format="json")
        second = self.client.post(
            f"/api/bank-transactions/{txn.id}/confirm_match/", {},
            format="json")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 409)
        inv.refresh_from_db()
        self.assertEqual(inv.amount_paid, Decimal("118000"))
        self.assertEqual(Payment.objects.count(), 1)

    def test_reingest_paid_invoice_refused(self):
        inv = ingest_invoice_text(self.org.id, SAMPLE, "tester")
        Payment.objects.create(organization=self.org, invoice=inv,
                               amount=Decimal("118000"), paid_on=TODAY)
        inv.amount_paid = Decimal("118000")
        inv.refresh_status()
        inv.save()
        with self.assertRaises(IngestConflict):
            ingest_invoice_text(self.org.id,
                                SAMPLE.replace("1,18,000", "9,99,999"),
                                "tester")
        inv.refresh_from_db()
        self.assertEqual(inv.total, Decimal("118000"))

    def test_extract_oversize_rejected(self):
        self.auth(self.owner)
        resp = self.client.post("/api/invoices/extract/",
                                {"text": "x" * 50001}, format="json")
        self.assertEqual(resp.status_code, 413)

    def test_approve_review_only_from_review(self):
        inv = self.make_invoice(status="issued")
        self.auth(self.owner)
        resp = self.client.post(f"/api/invoices/{inv.id}/approve_review/",
                                {"total": "1"}, format="json")
        self.assertEqual(resp.status_code, 409)
        inv.refresh_from_db()
        self.assertEqual(inv.total, Decimal("118000"))

    def test_followup_approve_only_draft(self):
        inv = self.make_invoice()
        fu = FollowUp.objects.create(organization=self.org, invoice=inv,
                                     subject="s", body="b",
                                     status="dismissed")
        self.auth(self.owner)
        resp = self.client.post(f"/api/followups/{fu.id}/approve/", {},
                                format="json")
        self.assertEqual(resp.status_code, 409)

    def test_csv_limits_and_formula_injection(self):
        self.auth(self.owner)
        csv_text = ("date,amount,narration,reference\n"
                    f"{TODAY},1000,=cmd|calc,UTR9\n"
                    "not-a-date,1000,bad,UTR10\n"
                    f"{TODAY},-500,negative,UTR11\n")
        resp = self.client.post("/api/bank-transactions/import_csv/",
                                {"csv": csv_text}, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["imported"], 1)
        self.assertEqual(resp.data["skipped"], 2)
        txn = BankTransaction.objects.get()
        self.assertTrue(txn.narration.startswith("'="))

    def test_seed_never_resets_existing_user(self):
        User = get_user_model()
        existing = User.objects.create_user("owner@demo.in",
                                            password="real-password-123")
        call_command("seed_demo")
        existing.refresh_from_db()
        self.assertTrue(existing.check_password("real-password-123"))
        self.assertFalse(Organization.objects.filter(
            name="Shree Ganesh Polymers").exists())

    def test_seed_idempotent_and_demo_users_not_staff(self):
        call_command("seed_demo")
        call_command("seed_demo")
        self.assertEqual(Organization.objects.filter(
            name="Shree Ganesh Polymers").count(), 1)
        User = get_user_model()
        for email in ("owner@demo.in", "accountant@demo.in",
                      "viewer@demo.in"):
            user = User.objects.get(username=email)
            self.assertFalse(user.is_staff)
            self.assertFalse(user.is_superuser)


@override_settings(WEBHOOK_SECRET="test-secret")
class WebhookSecurityTests(SecurityBase):
    def payload(self, **kw):
        base = {"idempotency_key": "evt-9",
                "organization_id": self.org.id,
                "invoice_number": "WH-1", "amount": "118000",
                "method": "upi"}
        base.update(kw)
        return base

    def test_webhook_requires_secret(self):
        self.make_invoice("WH-1")
        resp = self.client.post("/api/webhooks/payment/", self.payload(),
                                format="json")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(Payment.objects.count(), 0)

    def test_webhook_with_secret_idempotent(self):
        inv = self.make_invoice("WH-1")
        headers = {"HTTP_X_WEBHOOK_SECRET": "test-secret"}
        first = self.client.post("/api/webhooks/payment/", self.payload(),
                                 format="json", **headers)
        second = self.client.post("/api/webhooks/payment/", self.payload(),
                                  format="json", **headers)
        self.assertEqual(first.status_code, 200)
        self.assertTrue(second.data["duplicate"])
        inv.refresh_from_db()
        self.assertEqual(inv.amount_paid, Decimal("118000"))
        self.assertEqual(Payment.objects.count(), 1)

    def test_webhook_negative_amount_rejected(self):
        self.make_invoice("WH-1")
        resp = self.client.post(
            "/api/webhooks/payment/", self.payload(amount="-5"),
            format="json", HTTP_X_WEBHOOK_SECRET="test-secret")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Payment.objects.count(), 0)


class WebhookUnconfiguredTests(SecurityBase):
    @override_settings(WEBHOOK_SECRET="")
    def test_webhook_fail_closed_without_secret(self):
        resp = self.client.post("/api/webhooks/payment/", {
            "idempotency_key": "e1", "organization_id": self.org.id,
            "invoice_number": "WH-1", "amount": "100"}, format="json")
        self.assertEqual(resp.status_code, 503)
