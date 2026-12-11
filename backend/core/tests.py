from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.conf import settings as dj_settings
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from extraction.parser import extract_invoice, parse_amount, parse_date

from .mcp_tools import (draft_followup_tool, get_buyer_risk,
                        list_overdue_invoices, reconciliation_status)
from .models import (BankTransaction, Buyer, FollowUp, Invoice, Membership,
                     Organization, Payment)
from .services import (ageing_buckets, buyer_risk, compact_inr,
                       draft_followup, dso_days, indian_format,
                       match_transaction)
from .views import apply_payment, ingest_invoice_text

TODAY = timezone.localdate()
SAMPLE = """TAX INVOICE
Seller: Shree Ganesh Polymers
Seller GSTIN: 27AAKCS1234F1Z5
Bill To: Pune Auto Components Ltd
Buyer GSTIN: 27AAECP5678G1Z2
Invoice No: SGP/2026/2001
Invoice Date: 03/11/2026
Due Date: 18/12/2026
HSN: 392690
Taxable Value: Rs. 1,00,000.00
CGST @9%: Rs. 9,000.00
SGST @9%: Rs. 9,000.00
Grand Total: Rs. 1,18,000.00"""


class ParserTests(TestCase):
    def test_extracts_core_fields(self):
        r = extract_invoice(SAMPLE)
        self.assertEqual(r["invoice_number"], "SGP/2026/2001")
        self.assertEqual(r["total"], "118000.00")
        self.assertFalse(r["needs_review"])

    def test_gstin_pair(self):
        r = extract_invoice(SAMPLE)
        self.assertEqual(r["seller_gstin"], "27AAKCS1234F1Z5")
        self.assertEqual(r["buyer_gstin"], "27AAECP5678G1Z2")

    def test_igst_not_cgst(self):
        r = extract_invoice("Invoice No: X1\nBill To: A\nTaxable Value: "
                            "Rs. 1000\nIGST: Rs. 180\nGrand Total: Rs. 1180")
        self.assertEqual(r["igst"], "180.00")
        self.assertIsNone(r["cgst"])

    def test_total_mismatch_flags_review(self):
        r = extract_invoice(SAMPLE.replace("1,18,000", "1,25,000"))
        self.assertTrue(r["needs_review"])
        self.assertTrue(any("!=" in w for w in r["warnings"]))

    def test_missing_total_flags_review(self):
        r = extract_invoice("Invoice No: X2\nBill To: Some Buyer")
        self.assertTrue(r["needs_review"])

    def test_lakh_amount(self):
        self.assertEqual(parse_amount("Rs. 1.25 lakh"), Decimal("125000.00"))

    def test_crore_amount(self):
        self.assertEqual(parse_amount("1.2 crore"), Decimal("12000000.00"))

    def test_indian_grouping_amount(self):
        self.assertEqual(parse_amount("Rs. 1,41,60,000"),
                         Decimal("14160000.00"))

    def test_date_formats(self):
        self.assertEqual(parse_date("03/11/2026"), date(2026, 11, 3))
        self.assertEqual(parse_date("2026-11-03"), date(2026, 11, 3))
        self.assertEqual(parse_date("3-Nov-2026"), date(2026, 11, 3))

    def test_hsn_codes(self):
        self.assertEqual(extract_invoice(SAMPLE)["hsn_codes"], ["392690"])

    def test_confidence_present(self):
        r = extract_invoice(SAMPLE)
        self.assertGreaterEqual(r["confidence"]["total"], 0.9)
        self.assertGreater(r["overall_confidence"], 0.7)

    def test_empty_text(self):
        r = extract_invoice("")
        self.assertTrue(r["needs_review"])
        self.assertIsNone(r["total"])


class FormatTests(TestCase):
    def test_indian_format(self):
        self.assertEqual(indian_format(12345678), "1,23,45,678")
        self.assertEqual(indian_format(118000), "1,18,000")
        self.assertEqual(indian_format(999), "999")

    def test_compact_inr(self):
        self.assertEqual(compact_inr(14200000), "₹1.42 Cr")
        self.assertEqual(compact_inr(385000), "₹3.9 L")
        self.assertEqual(compact_inr(72400), "₹72,400")


@override_settings(PASSWORD_HASHERS=[
    'django.contrib.auth.hashers.MD5PasswordHasher'])
class DomainBase(TestCase):
    def setUp(self):
        User = get_user_model()
        self.org = Organization.objects.create(name="Seller Co", city="Pune")
        self.other_org = Organization.objects.create(name="Other Co")
        self.owner = User.objects.create_user("owner@x.in", password="pw123456")
        self.viewer = User.objects.create_user("viewer@x.in",
                                               password="pw123456")
        self.outsider = User.objects.create_user("out@x.in",
                                                 password="pw123456")
        Membership.objects.create(user=self.owner, organization=self.org,
                                  role="owner")
        Membership.objects.create(user=self.viewer, organization=self.org,
                                  role="viewer")
        Membership.objects.create(user=self.outsider,
                                  organization=self.other_org, role="owner")
        self.buyer = Buyer.objects.create(organization=self.org,
                                          name="Pune Auto Components Ltd",
                                          city="Pune")

    def make_invoice(self, number="INV-1", total="118000", due_days_ago=10,
                     paid="0", org=None, buyer=None):
        inv = Invoice.objects.create(
            organization=org or self.org, buyer=buyer or self.buyer,
            buyer_name_raw=(buyer or self.buyer).name,
            invoice_number=number,
            invoice_date=TODAY - timedelta(days=due_days_ago + 45),
            due_date=TODAY - timedelta(days=due_days_ago),
            subtotal=Decimal("100000"), total=Decimal(total),
            amount_paid=Decimal(paid))
        inv.refresh_status()
        inv.save()
        return inv


class AgeingRiskTests(DomainBase):
    def test_ageing_buckets(self):
        invoices = [self.make_invoice("A", due_days_ago=-5),
                    self.make_invoice("B", due_days_ago=10),
                    self.make_invoice("C", due_days_ago=45),
                    self.make_invoice("D", due_days_ago=75),
                    self.make_invoice("E", due_days_ago=120)]
        buckets = ageing_buckets(invoices, today=TODAY)
        self.assertEqual(buckets["current"]["count"], 1)
        self.assertEqual(buckets["1-30"]["count"], 1)
        self.assertEqual(buckets["31-60"]["count"], 1)
        self.assertEqual(buckets["61-90"]["count"], 1)
        self.assertEqual(buckets["90+"]["count"], 1)

    def test_paid_invoice_excluded_from_ageing(self):
        inv = self.make_invoice(paid="118000")
        self.assertEqual(ageing_buckets([inv], today=TODAY)["1-30"]["count"], 0)

    def test_risk_high_for_old_overdue(self):
        inv = self.make_invoice(due_days_ago=100, total="900000")
        risk = buyer_risk(self.buyer, [inv], [], today=TODAY)
        self.assertEqual(risk["band"], "high")
        self.assertTrue(risk["factors"])

    def test_risk_low_for_clean_buyer(self):
        inv = self.make_invoice(due_days_ago=-10)
        paid = self.make_invoice("P", due_days_ago=20, paid="118000")
        payment = Payment.objects.create(
            organization=self.org, invoice=paid, amount=Decimal("118000"),
            paid_on=paid.due_date - timedelta(days=2))
        risk = buyer_risk(self.buyer, [inv, paid], [payment], today=TODAY)
        self.assertEqual(risk["band"], "low")

    def test_risk_factors_explain_points(self):
        inv = self.make_invoice(due_days_ago=50)
        risk = buyer_risk(self.buyer, [inv], [], today=TODAY)
        self.assertEqual(sum(f["points"] for f in risk["factors"]),
                         risk["score"])

    def test_dso(self):
        inv = self.make_invoice(due_days_ago=-10)
        self.assertIsNotNone(dso_days([inv], [], today=TODAY))

    def test_invoice_status_transitions(self):
        inv = self.make_invoice(due_days_ago=-5)
        self.assertEqual(inv.status, "issued")
        apply_payment(inv, Decimal("50000"), TODAY)
        inv.refresh_from_db()
        self.assertEqual(inv.status, "part_paid")
        apply_payment(inv, inv.balance, TODAY)
        inv.refresh_from_db()
        self.assertEqual(inv.status, "paid")

    def test_overdue_status(self):
        self.assertEqual(self.make_invoice(due_days_ago=3).status, "overdue")


class ReconciliationTests(DomainBase):
    def txn(self, amount, narration="", reference=""):
        return BankTransaction(organization=self.org, txn_date=TODAY,
                               amount=Decimal(amount), narration=narration,
                               reference=reference)

    def test_exact_amount_and_reference_match(self):
        inv = self.make_invoice("SGP/2026/1042")
        best = match_transaction(
            self.txn("118000", "NEFT PUNE AUTO COMPONENTS SGP/2026/1042"),
            [inv])
        self.assertEqual(best["invoice"], inv)
        self.assertGreaterEqual(best["confidence"], 0.85)
        self.assertTrue(best["reasons"])

    def test_part_payment_suggested(self):
        inv = self.make_invoice()
        best = match_transaction(
            self.txn("50000", "UPI PUNE AUTO COMPONENTS LTD part"), [inv])
        self.assertGreaterEqual(best["confidence"], 0.5)

    def test_unrelated_txn_low_confidence(self):
        inv = self.make_invoice()
        best = match_transaction(self.txn("12345", "IMPS UNKNOWN TRADERS"),
                                 [inv])
        self.assertLess(best["confidence"], 0.5)

    def test_paid_invoice_not_matched(self):
        inv = self.make_invoice(paid="118000")
        best = match_transaction(self.txn("118000", "PUNE AUTO"), [inv])
        self.assertIsNone(best["invoice"])


class FollowUpTests(DomainBase):
    def test_escalation_levels(self):
        mild = draft_followup(self.make_invoice("M", due_days_ago=3), 0)
        severe = draft_followup(self.make_invoice("S", due_days_ago=80), 0)
        self.assertEqual(mild["level"], 1)
        self.assertEqual(severe["level"], 4)
        self.assertIn("Samadhaan", severe["body"])

    def test_draft_requires_approval(self):
        draft = draft_followup(self.make_invoice(), 0)
        self.assertTrue(draft["requires_approval"])
        self.assertIn("INV-1", draft["subject"])


class ApiTests(DomainBase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()

    def auth(self, user):
        resp = self.client.post("/api/auth/token/",
                                {"username": user.username,
                                 "password": "pw123456"}, format="json")
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {resp.data['access']}")

    def test_health_public(self):
        self.assertEqual(self.client.get("/api/health/").status_code, 200)

    def test_jwt_login(self):
        resp = self.client.post("/api/auth/token/",
                                {"username": "owner@x.in",
                                 "password": "pw123456"}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("access", resp.data)

    def test_unauthenticated_rejected(self):
        self.assertIn(self.client.get("/api/invoices/").status_code,
                      (401, 403))

    def test_tenant_isolation(self):
        self.make_invoice("MINE-1")
        other_buyer = Buyer.objects.create(organization=self.other_org,
                                           name="Other Buyer")
        self.make_invoice("THEIRS-1", org=self.other_org, buyer=other_buyer)
        self.auth(self.owner)
        numbers = [i["invoice_number"]
                   for i in self.client.get("/api/invoices/").data["results"]]
        self.assertIn("MINE-1", numbers)
        self.assertNotIn("THEIRS-1", numbers)

    def test_viewer_cannot_write(self):
        self.auth(self.viewer)
        resp = self.client.post("/api/buyers/", {"name": "Nope"}, format="json")
        self.assertEqual(resp.status_code, 403)

    def test_owner_can_create_buyer(self):
        self.auth(self.owner)
        resp = self.client.post("/api/buyers/", {"name": "New Buyer"},
                                format="json")
        self.assertEqual(resp.status_code, 201)

    def test_extract_endpoint(self):
        self.auth(self.owner)
        resp = self.client.post("/api/invoices/extract/", {"text": SAMPLE},
                                format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["invoice_number"], "SGP/2026/2001")
        self.assertEqual(resp.data["total"], "118000.00")

    def test_extract_mismatch_goes_to_review(self):
        self.auth(self.owner)
        resp = self.client.post(
            "/api/invoices/extract/",
            {"text": SAMPLE.replace("1,18,000", "1,25,000")}, format="json")
        self.assertEqual(resp.data["status"], "review")

    def test_dashboard_api(self):
        self.make_invoice()
        self.auth(self.owner)
        resp = self.client.get("/api/dashboard/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("ageing", resp.data)

    def test_buyer_risk_api(self):
        self.make_invoice(due_days_ago=90)
        self.auth(self.owner)
        resp = self.client.get("/api/buyer-risk/")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data[0]["factors"])

    def test_csv_import_and_suggestion(self):
        self.make_invoice("SGP/2026/1042")
        self.auth(self.owner)
        csv_text = ("date,amount,narration,reference\n"
                    f"{TODAY},118000,NEFT PUNE AUTO COMPONENTS "
                    "SGP/2026/1042,UTR123\n")
        resp = self.client.post("/api/bank-transactions/import_csv/",
                                {"csv": csv_text}, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["imported"], 1)
        txn = BankTransaction.objects.get()
        self.assertEqual(txn.status, "suggested")

    @override_settings(WEBHOOK_SECRET="test-secret")
    def test_webhook_idempotent(self):
        inv = self.make_invoice("WH-1")
        payload = {"idempotency_key": "evt-1",
                   "organization_id": self.org.id,
                   "invoice_number": "WH-1", "amount": "118000",
                   "reference": "UPI123", "method": "upi"}
        headers = {"HTTP_X_WEBHOOK_SECRET": "test-secret"}
        first = self.client.post("/api/webhooks/payment/", payload,
                                 format="json", **headers)
        second = self.client.post("/api/webhooks/payment/", payload,
                                  format="json", **headers)
        self.assertFalse(first.data["duplicate"])
        self.assertTrue(second.data["duplicate"])
        inv.refresh_from_db()
        self.assertEqual(inv.amount_paid, Decimal("118000"))
        self.assertEqual(Payment.objects.count(), 1)

    def test_followup_approve_flow(self):
        inv = self.make_invoice()
        self.auth(self.owner)
        resp = self.client.post(f"/api/invoices/{inv.id}/draft_followup/",
                                {}, format="json")
        self.assertEqual(resp.status_code, 201)
        fid = resp.data["id"]
        resp = self.client.post(f"/api/followups/{fid}/approve/", {},
                                format="json")
        self.assertEqual(resp.data["status"], "approved")


class IngestTests(DomainBase):
    def test_ingest_creates_buyer_and_invoice(self):
        invoice = ingest_invoice_text(self.org.id, SAMPLE, "tester")
        self.assertEqual(invoice.buyer.name, "Pune Auto Components Ltd")
        self.assertEqual(invoice.status, "issued")

    def test_ingest_is_upsert(self):
        ingest_invoice_text(self.org.id, SAMPLE, "tester")
        ingest_invoice_text(self.org.id, SAMPLE, "tester")
        self.assertEqual(Invoice.objects.count(), 1)


class McpToolTests(DomainBase):
    def test_list_overdue(self):
        self.make_invoice(due_days_ago=20)
        rows = list_overdue_invoices(self.org.id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["days_overdue"], 20)

    def test_buyer_risk_tool(self):
        self.make_invoice(due_days_ago=20)
        result = get_buyer_risk("Pune Auto", self.org.id)
        self.assertIn("score", result)

    def test_draft_followup_tool_never_sends(self):
        self.make_invoice("MCP-1", due_days_ago=20)
        result = draft_followup_tool("MCP-1", self.org.id)
        self.assertTrue(result["requires_approval"])
        self.assertEqual(FollowUp.objects.get().status, "draft")

    def test_reconciliation_status_tool(self):
        result = reconciliation_status(self.org.id)
        self.assertIn("ageing", result)


class WebUiTests(DomainBase):
    """Web routes serve the built React SPA when frontend/dist exists
    (production), else the legacy Django-template UI (dev/CI)."""

    spa = dj_settings.SERVE_SPA

    def test_landing_dark_and_problem_led(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        if self.spa:
            self.assertContains(resp, 'id="root"')
        else:
            self.assertContains(resp, "73 days")
            self.assertContains(resp, "app.css")

    def test_login_page(self):
        resp = self.client.get("/login" if self.spa else "/login/")
        self.assertEqual(resp.status_code, 200)
        if not self.spa:
            self.assertContains(resp, "demo12345")

    def test_dashboard_requires_login(self):
        if self.spa:
            # React shell is public; data APIs enforce JWT auth.
            self.assertEqual(self.client.get("/app/").status_code, 200)
            self.assertEqual(
                self.client.get("/api/dashboard/").status_code, 401)
        else:
            self.assertEqual(self.client.get("/app/").status_code, 302)

    def test_dashboard_renders_kpis(self):
        self.make_invoice()
        self.client.force_login(self.owner)
        resp = self.client.get("/app/")
        self.assertEqual(resp.status_code, 200)
        if not self.spa:
            self.assertContains(resp, "Receivables overview")
            self.assertContains(resp, "Ageing")

    def test_invoice_pages_render(self):
        inv = self.make_invoice()
        self.client.force_login(self.owner)
        if self.spa:
            resp = self.client.get(f"/app/invoices/{inv.id}")
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'id="root"')
        else:
            self.assertContains(self.client.get("/app/invoices/"), "INV-1")
            self.assertContains(
                self.client.get(f"/app/invoices/{inv.id}/"),
                "Source document")

    def test_other_org_invoice_404(self):
        other_buyer = Buyer.objects.create(organization=self.other_org,
                                           name="Other Buyer")
        inv = self.make_invoice("THEIRS", org=self.other_org,
                                buyer=other_buyer)
        self.client.force_login(self.owner)
        if self.spa:
            # SPA shell loads; org isolation is enforced by the API.
            api = APIClient()
            token = api.post(
                "/api/auth/token/",
                {"username": "owner@x.in", "password": "pw123456"},
                format="json").data["access"]
            api.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            self.assertEqual(
                api.get(f"/api/invoices/{inv.id}/").status_code, 404)
        else:
            self.assertEqual(
                self.client.get(f"/app/invoices/{inv.id}/").status_code, 404)
