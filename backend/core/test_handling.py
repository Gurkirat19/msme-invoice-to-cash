"""Robustness / handling-rate tests: bad input must never 500.

Covers reconciliation matching edges, risk/ageing/DSO boundaries, money
formatting, follow-up escalation, API error shapes, pagination caps,
webhook idempotency, CSV import hygiene, admin limits and eager tasks.
"""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from .mcp_tools import (draft_followup_tool, get_buyer_risk,
                        list_overdue_invoices, reconciliation_status)
from .models import (AuditLog, BankTransaction, Buyer, FollowUp, Invoice,
                     Membership, Organization, Payment, PaymentEvent)
from .services import (ageing_buckets, buyer_risk, compact_inr,
                       draft_followup, dso_days, indian_format,
                       match_transaction)
from .tasks import (draft_overdue_followups_task, extract_invoice_task,
                    reconcile_organization_task)
from .views import apply_payment, dec

TODAY = timezone.localdate()


@override_settings(PASSWORD_HASHERS=[
    "django.contrib.auth.hashers.MD5PasswordHasher"])
class HandlingBase(TestCase):
    def setUp(self):
        cache.clear()  # reset DRF throttle counters between tests
        User = get_user_model()
        self.org = Organization.objects.create(name="Seller Co", city="Pune")
        self.other_org = Organization.objects.create(name="Other Co")
        self.owner = User.objects.create_user("owner@x.in",
                                              password="pw123456")
        self.viewer = User.objects.create_user("viewer@x.in",
                                               password="pw123456")
        Membership.objects.create(user=self.owner, organization=self.org,
                                  role="owner")
        Membership.objects.create(user=self.viewer, organization=self.org,
                                  role="viewer")
        self.buyer = Buyer.objects.create(
            organization=self.org, name="Pune Auto Components Ltd")
        self.client = APIClient()

    def auth(self, user=None):
        self.client.force_authenticate(user or self.owner)

    def make_invoice(self, number="INV-1", total="118000", due_days_ago=10,
                     paid="0", buyer=None, org=None, status=None,
                     invoice_days_ago=None, due_date="default"):
        due = (TODAY - timedelta(days=due_days_ago)
               if due_date == "default" else due_date)
        inv = Invoice.objects.create(
            organization=org or self.org, buyer=buyer or self.buyer,
            buyer_name_raw=(buyer or self.buyer).name,
            invoice_number=number,
            invoice_date=TODAY - timedelta(
                days=invoice_days_ago if invoice_days_ago is not None
                else due_days_ago + 45),
            due_date=due, subtotal=Decimal("100000"),
            total=Decimal(total), amount_paid=Decimal(paid))
        if status:
            inv.status = status
        else:
            inv.refresh_status()
        inv.save()
        return inv

    def make_txn(self, amount="118000", narration="", reference="",
                 txn_date=None, status="unmatched", matched=None, save=True):
        txn = BankTransaction(
            organization=self.org, txn_date=txn_date or TODAY,
            amount=Decimal(amount), narration=narration,
            reference=reference, status=status, matched_invoice=matched)
        if save:
            txn.save()
        return txn


# --------------------------------------------------------------- formatting
class MoneyFormatTests(TestCase):
    def test_indian_format_boundaries(self):
        cases = [(0, "0"), (None, "0"), (999, "999"), (1000, "1,000"),
                 (100000, "1,00,000"), (10000000, "1,00,00,000"),
                 (123456789, "12,34,56,789"), ("118000.50", "1,18,000.50"),
                 (Decimal("0.05"), "0.05"), (Decimal("10.10"), "10.10")]
        for amount, expected in cases:
            self.assertEqual(indian_format(amount), expected, repr(amount))

    def test_indian_format_paise_rounding(self):
        self.assertEqual(indian_format("1234.5"), "1,234.50")
        self.assertEqual(indian_format("1.999"), "2")
        self.assertEqual(indian_format("1.994"), "1.99")
        self.assertEqual(indian_format("0.005"), "0.01")

    def test_indian_format_negatives(self):
        self.assertEqual(indian_format(-999), "-999")
        self.assertEqual(indian_format("-123456.78"), "-1,23,456.78")
        self.assertEqual(indian_format("-0.00"), "0")

    def test_indian_format_garbage_never_crashes(self):
        for bad in ("abc", [1], {"a": 1}, float("nan"), float("inf"), True):
            self.assertEqual(indian_format(bad), "0", repr(bad))

    def test_compact_inr_boundaries(self):
        self.assertEqual(compact_inr(0), "₹0")
        self.assertEqual(compact_inr(None), "₹0")
        self.assertEqual(compact_inr(99999), "₹99,999")
        self.assertEqual(compact_inr(100000), "₹1.0 L")
        self.assertEqual(compact_inr(9999999), "₹100.0 L")
        self.assertEqual(compact_inr(10000000), "₹1.00 Cr")
        self.assertEqual(compact_inr("25000000"), "₹2.50 Cr")
        self.assertEqual(compact_inr(Decimal("385000")), "₹3.9 L")

    def test_compact_inr_negatives_and_garbage(self):
        self.assertEqual(compact_inr(-72400), "-₹72,400")
        self.assertEqual(compact_inr(-385000), "-₹3.9 L")
        self.assertEqual(compact_inr(-14200000), "-₹1.42 Cr")
        for bad in ("abc", [1], {"a": 1}, float("nan")):
            self.assertEqual(compact_inr(bad), "₹0", repr(bad))

    def test_dec_guards_weird_types(self):
        self.assertEqual(dec(None), Decimal("0"))
        self.assertEqual(dec(""), Decimal("0"))
        self.assertEqual(dec([1, 2]), Decimal("0"))
        self.assertEqual(dec({"a": 1}), Decimal("0"))
        self.assertEqual(dec(True), Decimal("0"))
        self.assertEqual(dec("NaN"), Decimal("0"))
        self.assertEqual(dec("Infinity"), Decimal("0"))
        self.assertEqual(dec(float("nan")), Decimal("0"))
        self.assertEqual(dec("abc"), Decimal("0"))
        self.assertEqual(dec("1,18,000"), Decimal("118000"))
        self.assertEqual(dec(" 12.50 "), Decimal("12.50"))
        self.assertEqual(dec(7), Decimal("7"))


# ------------------------------------------------------------------ ageing
class AgeingBoundaryTests(HandlingBase):
    def test_bucket_boundaries(self):
        # overdue days -> bucket, incl. both sides of every edge
        expected = {-30: "current", -1: "current", 0: "current",
                    1: "1-30", 30: "1-30", 31: "31-60", 60: "31-60",
                    61: "61-90", 90: "61-90", 91: "90+", 400: "90+"}
        invoices = [self.make_invoice(f"B{days}", due_days_ago=days)
                    for days in expected]
        buckets = ageing_buckets(invoices, today=TODAY)
        for days, bucket in expected.items():
            inv = next(i for i in invoices
                       if i.invoice_number == f"B{days}")
            single = ageing_buckets([inv], today=TODAY)
            self.assertEqual(single[bucket]["count"], 1, days)
            self.assertEqual(single[bucket]["amount"], inv.balance, days)
        self.assertEqual(sum(b["count"] for b in buckets.values()),
                         len(expected))

    def test_paid_overpaid_and_no_due_date_skipped(self):
        paid = self.make_invoice("P", paid="118000")
        overpaid = self.make_invoice("O", total="1000", paid="1500")
        no_due = self.make_invoice("N", due_date=None)
        zero = self.make_invoice("Z", total="0")
        buckets = ageing_buckets([paid, overpaid, no_due, zero], today=TODAY)
        self.assertEqual(sum(b["count"] for b in buckets.values()), 0)

    def test_partial_balance_counts_not_total(self):
        inv = self.make_invoice(paid="18000", due_days_ago=45)
        buckets = ageing_buckets([inv], today=TODAY)
        self.assertEqual(buckets["31-60"]["amount"], Decimal("100000"))

    def test_empty_input(self):
        buckets = ageing_buckets([], today=TODAY)
        self.assertTrue(all(b["count"] == 0 for b in buckets.values()))


class DsoTests(HandlingBase):
    def test_none_when_no_invoices(self):
        self.assertIsNone(dso_days([], [], today=TODAY))

    def test_none_when_zero_credit_sales(self):
        inv = self.make_invoice(total="0", invoice_days_ago=5)
        self.assertIsNone(dso_days([inv], [], today=TODAY))

    def test_none_when_sales_outside_window(self):
        inv = self.make_invoice(invoice_days_ago=91, due_days_ago=46)
        self.assertIsNone(dso_days([inv], [], today=TODAY))

    def test_none_when_invoice_date_missing(self):
        inv = self.make_invoice()
        inv.invoice_date = None
        self.assertIsNone(dso_days([inv], [], today=TODAY))

    def test_zero_when_all_collected(self):
        inv = self.make_invoice(paid="118000", invoice_days_ago=10)
        self.assertEqual(dso_days([inv], [], today=TODAY), 0.0)

    def test_window_edge_day_90_included(self):
        inv = self.make_invoice(invoice_days_ago=90, due_days_ago=45)
        # receivable == credit sales -> DSO is the full 90-day window
        self.assertEqual(dso_days([inv], [], today=TODAY), 90.0)

    def test_half_collected(self):
        inv = self.make_invoice(paid="59000", invoice_days_ago=10)
        self.assertEqual(dso_days([inv], [], today=TODAY), 45.0)


# --------------------------------------------------------------- buyer risk
class BuyerRiskBoundaryTests(HandlingBase):
    def _settled(self, number, late, total="10000"):
        inv = self.make_invoice(number, total=total, due_days_ago=20,
                                paid=total)
        Payment.objects.create(
            organization=self.org, invoice=inv, amount=Decimal(total),
            paid_on=inv.due_date + timedelta(days=5 if late else -5))
        return inv

    def _risk(self, invoices):
        payments = list(Payment.objects.filter(organization=self.org))
        return buyer_risk(self.buyer, invoices, payments, today=TODAY)

    def test_no_history_no_invoices(self):
        risk = self._risk([])
        self.assertEqual((risk["score"], risk["band"]), (0, "low"))
        self.assertEqual(risk["outstanding"], "0")
        self.assertEqual(risk["factors"], [])

    def test_no_settled_history_factor(self):
        inv = self.make_invoice(due_days_ago=-10, total="50000")
        risk = self._risk([inv])
        self.assertEqual(risk["score"], 10)
        self.assertEqual(risk["band"], "low")
        self.assertIn("no settled", risk["factors"][0]["factor"])

    def test_low_medium_boundary_29_30(self):
        settled = self._settled("S1", late=False)
        inv29 = self.make_invoice("A29", due_days_ago=33)  # 21 + 8 = 29
        risk = self._risk([inv29, settled])
        self.assertEqual((risk["score"], risk["band"]), (29, "low"))
        inv30 = self.make_invoice("A30", due_days_ago=36)  # 22 + 8 = 30
        risk = self._risk([inv30, settled])
        self.assertEqual((risk["score"], risk["band"]), (30, "medium"))

    def test_medium_high_boundary_59_60(self):
        overdue = self.make_invoice("BIG", total="900000",
                                    due_days_ago=120)  # 40 + 15 = 55
        settled = [self._settled(f"S{i}", late=(i == 0)) for i in range(6)]
        risk = self._risk([overdue, *settled])  # + round(25/6)=4 -> 59
        self.assertEqual((risk["score"], risk["band"]), (59, "medium"))
        settled5 = settled[:5]  # 1/5 late -> +5 -> 60
        risk = self._risk([overdue, *settled5])
        self.assertEqual((risk["score"], risk["band"]), (60, "high"))

    def test_score_capped_and_factors_sum(self):
        overdue = self.make_invoice("BIG", total="900000", due_days_ago=365)
        settled = [self._settled(f"L{i}", late=True) for i in range(3)]
        risk = self._risk([overdue, *settled])  # 40+15+25 = 80 (max real)
        self.assertLessEqual(risk["score"], 100)
        self.assertEqual(risk["score"], 80)
        self.assertEqual(sum(f["points"] for f in risk["factors"]),
                         risk["score"])

    def test_outstanding_thresholds(self):
        settled = self._settled("S1", late=False)
        for total, points in (("100000", 0), ("100001", 8),
                              ("500000", 8), ("500001", 15)):
            inv = self.make_invoice(f"T{total}", total=total,
                                    due_days_ago=-5)
            risk = self._risk([inv, settled])
            self.assertEqual(risk["score"], points, total)

    def test_other_buyers_invoices_ignored(self):
        other = Buyer.objects.create(organization=self.org, name="Other")
        inv = self.make_invoice("X", total="900000", due_days_ago=200,
                                buyer=other)
        self.assertEqual(self._risk([inv])["score"], 0)

    def test_paid_invoice_without_payment_row_not_late(self):
        settled = self.make_invoice("S", total="10000", paid="10000",
                                    due_days_ago=20)
        inv = self.make_invoice(due_days_ago=-5, total="50000")
        self.assertEqual(self._risk([inv, settled])["score"], 0)


# ------------------------------------------------------------ reconciliation
class MatchTransactionTests(HandlingBase):
    def txn(self, amount, narration="", reference="", txn_date=None):
        return self.make_txn(amount, narration, reference,
                             txn_date=txn_date, save=False)

    def test_exact_amount_only(self):
        inv = self.make_invoice()
        best = match_transaction(self.txn("118000", "IMPS UNKNOWN"), [inv])
        self.assertEqual(best["invoice"], inv)
        self.assertIn("amount equals outstanding balance", best["reasons"])

    def test_partial_payment_against_remaining_balance(self):
        inv = self.make_invoice(paid="68000")  # balance 50000
        best = match_transaction(
            self.txn("50000", "NEFT PUNE AUTO COMPONENTS LTD"), [inv])
        self.assertIn("amount equals outstanding balance", best["reasons"])
        part = match_transaction(
            self.txn("20000", "NEFT PUNE AUTO COMPONENTS LTD"), [inv])
        self.assertIn("amount is a plausible part-payment", part["reasons"])
        self.assertGreaterEqual(part["confidence"], 0.5)

    def test_overpay_never_suggested(self):
        # Even with invoice number + payer name, an overpayment cannot be
        # applied as-is, so it must stay below the 0.5 suggestion floor
        # and say why (manual review), not become a dead-end suggestion.
        inv = self.make_invoice("INV-9")
        best = match_transaction(
            self.txn("200000", "NEFT PUNE AUTO COMPONENTS LTD INV-9"), [inv])
        self.assertLess(best["confidence"], 0.5)
        self.assertTrue(any("exceeds" in r for r in best["reasons"]))

    def test_overpay_by_one_paisa(self):
        inv = self.make_invoice()
        best = match_transaction(self.txn("118000.01", "PUNE AUTO"), [inv])
        self.assertLess(best["confidence"], 0.5)

    def test_paid_and_zero_balance_skipped(self):
        paid = self.make_invoice("P", paid="118000")
        zero = self.make_invoice("Z", total="0")
        best = match_transaction(
            self.txn("118000", "PUNE AUTO COMPONENTS LTD"), [paid, zero])
        self.assertIsNone(best["invoice"])
        self.assertEqual(best["confidence"], 0.0)

    def test_empty_candidate_list(self):
        best = match_transaction(self.txn("100", "x"), [])
        self.assertIsNone(best["invoice"])

    def test_zero_and_negative_txn_no_match(self):
        inv = self.make_invoice()
        for amount in ("0", "-500"):
            best = match_transaction(
                self.txn(amount, "PUNE AUTO COMPONENTS LTD INV-1"), [inv])
            self.assertIsNone(best["invoice"], amount)

    def test_reference_contains_invoice_number_case_insensitive(self):
        inv = self.make_invoice("SGP/2026/1042")
        best = match_transaction(
            self.txn("118000", "neft", reference="utr sgp/2026/1042 paid"),
            [inv])
        self.assertTrue(any("invoice number" in r for r in best["reasons"]))

    def test_invoice_number_substring_of_longer_number_no_match(self):
        inv = self.make_invoice("INV-1")
        best = match_transaction(
            self.txn("999", "NEFT SOMEONE INV-10 payment"), [inv])
        self.assertFalse(any("invoice number" in r for r in best["reasons"]))

    def test_duplicate_utr_reference_still_scores_same(self):
        # match_transaction is stateless; duplicate-UTR protection lives in
        # CSV import dedupe + confirm_match balance checks (tested below).
        inv = self.make_invoice("INV-7")
        first = match_transaction(
            self.txn("118000", "PUNE AUTO INV-7", reference="UTR123"), [inv])
        second = match_transaction(
            self.txn("118000", "PUNE AUTO INV-7", reference="UTR123"), [inv])
        self.assertEqual(first["confidence"], second["confidence"])
        self.assertEqual(first["invoice"], second["invoice"])

    def test_payer_name_variants(self):
        inv = self.make_invoice()
        for narration in (
                "NEFT PUNE AUTO COMPONENTS LTD",
                "neft pune auto components ltd.",
                "UPI/Pune Auto-Components, Ltd./pay",
                "IMPS PUNE AUTO COMPONENTS LIMITED",
                "Pune Auto Components Pvt Ltd"):
            best = match_transaction(self.txn("50000", narration), [inv])
            self.assertTrue(
                any("payer name" in r for r in best["reasons"]), narration)

    def test_payer_name_unrelated_no_points(self):
        inv = self.make_invoice()
        best = match_transaction(self.txn("50000", "IMPS ZZZ QQQ XXX"), [inv])
        self.assertFalse(any("payer name" in r for r in best["reasons"]))

    def test_date_window_edges(self):
        inv = self.make_invoice(due_days_ago=10)
        edge = match_transaction(
            self.txn("118000", "x", txn_date=inv.due_date - timedelta(60)),
            [inv])
        self.assertTrue(any("date" in r for r in edge["reasons"]))
        early = match_transaction(
            self.txn("118000", "x", txn_date=inv.due_date - timedelta(61)),
            [inv])
        self.assertFalse(any("date" in r for r in early["reasons"]))
        late = match_transaction(
            self.txn("118000", "x", txn_date=inv.due_date + timedelta(400)),
            [inv])
        self.assertTrue(any("date" in r for r in late["reasons"]))

    def test_no_due_date_no_date_points_no_crash(self):
        inv = self.make_invoice(due_date=None)
        best = match_transaction(self.txn("118000", "PUNE AUTO"), [inv])
        self.assertEqual(best["invoice"], inv)
        self.assertFalse(any("date" in r for r in best["reasons"]))

    def test_tie_break_earliest_due_then_lowest_id(self):
        later = self.make_invoice("LATER", due_days_ago=5)
        earlier = self.make_invoice("EARLIER", due_days_ago=50)
        best = match_transaction(
            self.txn("118000", "NEFT PUNE AUTO COMPONENTS LTD"),
            [later, earlier])
        self.assertEqual(best["invoice"], earlier)
        # Same due date + same score: lowest id wins, order-independent.
        a = self.make_invoice("A", due_days_ago=20)
        b = self.make_invoice("B", due_days_ago=20)
        for order in ([a, b], [b, a]):
            best = match_transaction(
                self.txn("118000", "NEFT PUNE AUTO COMPONENTS LTD"), order)
            self.assertEqual(best["invoice"], a)

    def test_higher_score_beats_earlier_due(self):
        earlier = self.make_invoice("EARLY", due_days_ago=90)
        exact = self.make_invoice("EXACT", total="50000", due_days_ago=1)
        best = match_transaction(
            self.txn("50000", "NEFT PUNE AUTO COMPONENTS LTD EXACT"),
            [earlier, exact])
        self.assertEqual(best["invoice"], exact)

    def test_missing_fields_never_crash(self):
        inv = self.make_invoice()
        inv.invoice_number = ""
        txn = self.txn("118000")
        txn.narration = None
        txn.reference = None
        txn.txn_date = None
        best = match_transaction(txn, [inv])
        self.assertEqual(best["invoice"], inv)
        txn.amount = None
        self.assertIsNone(match_transaction(txn, [inv])["invoice"])


# --------------------------------------------------------------- follow-ups
class DraftFollowupTests(HandlingBase):
    def test_auto_level_by_overdue_boundaries(self):
        cases = {0: 1, 7: 1, 8: 2, 30: 2, 31: 3, 60: 3, 61: 4, 200: 4}
        for days, level in cases.items():
            inv = self.make_invoice(f"D{days}", due_days_ago=days)
            self.assertEqual(draft_followup(inv, 0)["level"], level, days)

    def test_not_yet_due_is_level_1(self):
        inv = self.make_invoice(due_days_ago=-20)
        draft = draft_followup(inv, 0)
        self.assertEqual(draft["level"], 1)
        self.assertIn("0 days overdue", draft["body"])

    def test_explicit_levels_content_escalates(self):
        inv = self.make_invoice(due_days_ago=10)
        drafts = {lvl: draft_followup(inv, lvl) for lvl in (1, 2, 3, 4)}
        self.assertIn("Friendly reminder", drafts[1]["subject"])
        self.assertIn("Payment reminder", drafts[2]["subject"])
        self.assertIn("Overdue notice", drafts[3]["subject"])
        self.assertIn("Final notice", drafts[4]["subject"])
        self.assertNotIn("MSMED", drafts[1]["body"])
        self.assertNotIn("MSMED", drafts[2]["body"])
        self.assertIn("MSMED Act", drafts[3]["body"])
        self.assertNotIn("Samadhaan", drafts[3]["body"])
        self.assertIn("MSMED Act", drafts[4]["body"])
        self.assertIn("Samadhaan", drafts[4]["body"])
        for draft in drafts.values():
            self.assertTrue(draft["requires_approval"])
            self.assertIn("INV-1", draft["subject"])
            self.assertIn("Pune Auto Components Ltd", draft["body"])
            self.assertIn("Seller Co", draft["body"])

    def test_invalid_levels_raise_value_error_not_key_error(self):
        inv = self.make_invoice()
        for bad in (5, -1, 99, "x", "2.5", 2.5, None, [1], {"a": 1}, True):
            with self.assertRaises(ValueError, msg=repr(bad)):
                draft_followup(inv, bad)

    def test_string_digit_level_accepted(self):
        inv = self.make_invoice()
        self.assertEqual(draft_followup(inv, "3")["level"], 3)


class ApplyPaymentGuardTests(HandlingBase):
    def test_bad_amounts_raise_value_error(self):
        inv = self.make_invoice()
        for bad in (None, Decimal("0"), Decimal("-5"), Decimal("NaN"),
                    Decimal("Infinity"), Decimal("118000.01")):
            with self.assertRaises(ValueError, msg=repr(bad)):
                apply_payment(inv, bad, TODAY)
        self.assertEqual(Payment.objects.count(), 0)

    def test_none_reference_fields_coerced(self):
        inv = self.make_invoice()
        payment = apply_payment(inv, Decimal("100"), TODAY, reference=None,
                                payer_name=None, method=None)
        self.assertEqual(payment.reference, "")
        inv.refresh_from_db()
        self.assertEqual(inv.amount_paid, Decimal("100"))


# ------------------------------------------------------------------ API auth
class ApiAuthErrorTests(HandlingBase):
    def test_unauthenticated_401_with_detail(self):
        for url in ("/api/invoices/", "/api/dashboard/", "/api/buyer-risk/",
                    "/api/admin/overview/", "/api/buyers/"):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 401, url)
            self.assertIn("detail", resp.data, url)

    def test_invalid_jwt_401(self):
        for token in ("not-a-token", "a.b.c", ""):
            self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            resp = self.client.get("/api/invoices/")
            self.assertEqual(resp.status_code, 401, token)

    def test_expired_jwt_401(self):
        token = AccessToken.for_user(self.owner)
        token.set_exp(lifetime=-timedelta(minutes=5))
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        resp = self.client.get("/api/invoices/")
        self.assertEqual(resp.status_code, 401)
        self.assertIn("detail", resp.data)

    def test_tampered_jwt_401(self):
        token = str(AccessToken.for_user(self.owner))
        head, payload, sig = token.split(".")
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {head}.{payload}.{sig[:-2]}xx")
        self.assertEqual(self.client.get("/api/invoices/").status_code, 401)

    def test_wrong_password_401_not_500(self):
        resp = self.client.post(
            "/api/auth/token/",
            {"username": "owner@x.in", "password": "wrong"},
            format="json")
        self.assertEqual(resp.status_code, 401)

    def test_login_wrong_types_400(self):
        for body in ({"username": ["x"], "password": "y"},
                     {"username": 123, "password": None}, {}, []):
            resp = self.client.post("/api/auth/token/", body, format="json")
            self.assertIn(resp.status_code, (400, 401), body)


class ApiBodyErrorTests(HandlingBase):
    def setUp(self):
        super().setUp()
        self.auth()
        self.inv = self.make_invoice()

    def test_invalid_json_body_400_detail(self):
        resp = self.client.post("/api/invoices/extract/",
                                data='{"text": ', content_type="application/json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("detail", resp.data)

    def test_non_object_json_bodies_400(self):
        urls = ["/api/invoices/extract/",
                f"/api/invoices/{self.inv.id}/draft_followup/",
                f"/api/invoices/{self.inv.id}/approve_review/",
                "/api/bank-transactions/import_csv/"]
        for url in urls:
            for body in ('[1,2]', '"hello"', '123', 'true', 'null'):
                resp = self.client.post(url, data=body,
                                        content_type="application/json")
                self.assertEqual(resp.status_code, 400, (url, body))
                self.assertIn("detail", resp.data, (url, body))

    def test_extract_wrong_text_types_400(self):
        for text in (123, 12.5, None, True, ["x"], {"a": 1}, "", "   "):
            resp = self.client.post("/api/invoices/extract/",
                                    {"text": text}, format="json")
            self.assertEqual(resp.status_code, 400, repr(text))
            self.assertIn("detail", resp.data)

    def test_extract_huge_text_413_and_boundary_ok(self):
        resp = self.client.post("/api/invoices/extract/",
                                {"text": "x" * 50001}, format="json")
        self.assertEqual(resp.status_code, 413)
        resp = self.client.post("/api/invoices/extract/",
                                {"text": "x" * 50000}, format="json")
        self.assertNotEqual(resp.status_code, 413)
        self.assertIn(resp.status_code, (201, 400))

    def test_draft_followup_level_wrong_types_400(self):
        url = f"/api/invoices/{self.inv.id}/draft_followup/"
        for level in ("x", "2.5", 2.5, None, True, [1], {"a": 1}, -1, 5):
            resp = self.client.post(url, {"level": level}, format="json")
            self.assertEqual(resp.status_code, 400, repr(level))
            self.assertIn("detail", resp.data)
        self.assertEqual(FollowUp.objects.count(), 0)

    def test_draft_followup_level_string_digit_and_missing(self):
        url = f"/api/invoices/{self.inv.id}/draft_followup/"
        resp = self.client.post(url, {"level": "2"}, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["level"], 2)
        resp = self.client.post(url, {}, format="json")
        self.assertEqual(resp.status_code, 201)

    def test_unknown_and_malformed_ids_404(self):
        for pk in ("999999", "abc", "1.5", "-1",
                   "99999999999999999999999999"):
            for url in (f"/api/invoices/{pk}/",
                        f"/api/invoices/{pk}/approve_review/",
                        f"/api/invoices/{pk}/draft_followup/",
                        f"/api/bank-transactions/{pk}/confirm_match/",
                        f"/api/followups/{pk}/approve/"):
                method = (self.client.get if url.endswith(f"{pk}/")
                          and "invoices" in url else self.client.post)
                resp = method(url, {}, format="json") \
                    if method is self.client.post else method(url)
                self.assertEqual(resp.status_code, 404, url)
                # DRF-handled 404s carry {"detail": ...}; routing-level
                # 404s (pk with a dot matches no route) are Django HTML.
                if hasattr(resp, "data"):
                    self.assertIn("detail", resp.data, url)

    def test_org_param_garbage_never_500(self):
        for org in ("abc", "1.5", "-1", "999999", "", "1e3"):
            resp = self.client.get(f"/api/dashboard/?org={org}")
            self.assertIn(resp.status_code, (200, 403), org)
            resp = self.client.get(f"/api/invoices/?org={org}")
            self.assertEqual(resp.status_code, 200, org)
            if org not in ("",):
                # garbage/foreign org must not fall back to own org data
                self.assertEqual(resp.data["count"], 0, org)

    def test_payment_create_wrong_amount_types_400(self):
        for amount in ("abc", [1], {"a": 1}, None, True, "NaN",
                       "Infinity", "-5", "0"):
            resp = self.client.post(
                "/api/payments/",
                {"invoice": self.inv.id, "amount": amount,
                 "paid_on": str(TODAY)}, format="json")
            self.assertEqual(resp.status_code, 400, repr(amount))
        self.assertEqual(Payment.objects.count(), 0)

    def test_payment_create_syncs_invoice_and_blocks_overpay(self):
        resp = self.client.post(
            "/api/payments/",
            {"invoice": self.inv.id, "amount": "18000",
             "paid_on": str(TODAY), "reference": "UTR1"}, format="json")
        self.assertEqual(resp.status_code, 201)
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.amount_paid, Decimal("18000"))
        resp = self.client.post(
            "/api/payments/",
            {"invoice": self.inv.id, "amount": "100001",
             "paid_on": str(TODAY)}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.amount_paid, Decimal("18000"))
        self.assertEqual(Payment.objects.count(), 1)

    def test_invoice_create_negative_and_garbage_total_400(self):
        base = {"invoice_number": "NEW-1", "buyer": self.buyer.id}
        for total in ("-1", "abc", [1], "NaN", "999999999999999999"):
            resp = self.client.post("/api/invoices/",
                                    {**base, "total": total}, format="json")
            self.assertEqual(resp.status_code, 400, repr(total))

    def test_invoice_create_due_before_invoice_date_400(self):
        resp = self.client.post(
            "/api/invoices/",
            {"invoice_number": "NEW-2", "buyer": self.buyer.id,
             "total": "1000", "invoice_date": str(TODAY),
             "due_date": str(TODAY - timedelta(days=1))}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_followup_create_level_out_of_range_400(self):
        for level in (-1, 0, 5, 99, "x"):
            resp = self.client.post(
                "/api/followups/",
                {"invoice": self.inv.id, "level": level,
                 "subject": "s", "body": "b"}, format="json")
            self.assertEqual(resp.status_code, 400, repr(level))


class PaginationAndFilterTests(HandlingBase):
    def setUp(self):
        super().setUp()
        self.auth()

    def test_page_size_honoured_and_capped(self):
        Buyer.objects.bulk_create(
            Buyer(organization=self.org, name=f"Buyer {i:03d}")
            for i in range(210))
        resp = self.client.get("/api/buyers/?page_size=100")
        self.assertEqual(len(resp.data["results"]), 100)  # frontend asks 100
        resp = self.client.get("/api/buyers/?page_size=10000")
        self.assertEqual(len(resp.data["results"]), 200)  # hard cap
        self.assertEqual(resp.data["count"], 211)
        resp = self.client.get("/api/buyers/?page_size=5")
        self.assertEqual(len(resp.data["results"]), 5)

    def test_page_size_invalid_falls_back_to_default(self):
        Buyer.objects.bulk_create(
            Buyer(organization=self.org, name=f"B{i}") for i in range(60))
        for raw in ("abc", "0", "-5", "1.5", ""):
            resp = self.client.get(f"/api/buyers/?page_size={raw}")
            self.assertEqual(resp.status_code, 200, raw)
            self.assertEqual(len(resp.data["results"]), 50, raw)

    def test_page_param_invalid_404(self):
        self.make_invoice()
        for page in ("999", "abc", "0", "-1"):
            resp = self.client.get(f"/api/invoices/?page={page}")
            self.assertEqual(resp.status_code, 404, page)
            self.assertIn("detail", resp.data)
        resp = self.client.get("/api/invoices/?page=last")
        self.assertEqual(resp.status_code, 200)

    def test_invoice_status_filter(self):
        self.make_invoice("ISSUED", due_days_ago=-5)
        self.make_invoice("PAID", paid="118000")
        self.make_invoice("OVERDUE", due_days_ago=30)
        self.make_invoice("REVIEW", status="review")
        for status_value, number in (("issued", "ISSUED"), ("paid", "PAID"),
                                     ("overdue", "OVERDUE"),
                                     ("review", "REVIEW")):
            resp = self.client.get(f"/api/invoices/?status={status_value}")
            numbers = [r["invoice_number"] for r in resp.data["results"]]
            self.assertEqual(numbers, [number], status_value)
        resp = self.client.get("/api/invoices/")
        self.assertEqual(resp.data["count"], 4)

    def test_status_filter_invalid_400(self):
        for url in ("/api/invoices/?status=bogus",
                    "/api/invoices/?status=PAID",
                    "/api/bank-transactions/?status=bogus",
                    "/api/followups/?status=bogus"):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 400, url)

    def test_txn_and_followup_status_filter(self):
        inv = self.make_invoice()
        self.make_txn(reference="U1", status="unmatched")
        self.make_txn(reference="U2", status="suggested", matched=inv)
        resp = self.client.get("/api/bank-transactions/?status=suggested")
        self.assertEqual([r["reference"] for r in resp.data["results"]],
                         ["U2"])
        FollowUp.objects.create(organization=self.org, invoice=inv,
                                subject="s", body="b", status="draft")
        FollowUp.objects.create(organization=self.org, invoice=inv,
                                subject="s2", body="b", status="approved")
        resp = self.client.get("/api/followups/?status=approved")
        self.assertEqual(resp.data["count"], 1)


# ------------------------------------------------------------- approve review
class ApproveReviewTests(HandlingBase):
    def setUp(self):
        super().setUp()
        self.auth()
        self.inv = self.make_invoice("REV-1", status="review")
        self.url = f"/api/invoices/{self.inv.id}/approve_review/"

    def test_valid_corrections_approve(self):
        resp = self.client.post(
            self.url, {"total": "1,18,000", "subtotal": "100000",
                       "due_date": str(TODAY + timedelta(days=30)),
                       "invoice_number": "REV-1-FIXED"}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.invoice_number, "REV-1-FIXED")
        self.assertEqual(self.inv.total, Decimal("118000"))
        self.assertEqual(self.inv.status, "issued")

    def test_garbage_total_400_and_stays_in_review(self):
        for total in ("abc", [1], {"a": 1}, None, True, "NaN", "Infinity",
                      "-5", "0", "", "1e30"):
            resp = self.client.post(self.url, {"total": total},
                                    format="json")
            self.assertEqual(resp.status_code, 400, repr(total))
            self.assertIn("detail", resp.data)
            self.inv.refresh_from_db()
            self.assertEqual(self.inv.status, "review", repr(total))
            self.assertEqual(self.inv.total, Decimal("118000"), repr(total))

    def test_approve_zero_total_invoice_blocked_until_corrected(self):
        zero = self.make_invoice("REV-0", total="0", status="review")
        url = f"/api/invoices/{zero.id}/approve_review/"
        resp = self.client.post(url, {}, format="json")
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(url, {"total": "5000"}, format="json")
        self.assertEqual(resp.status_code, 200)

    def test_invalid_fields_400_no_partial_mutation(self):
        for body in ({"due_date": "31-12-2026"}, {"due_date": 123},
                     {"due_date": ["2026-01-01"]},
                     {"invoice_number": ""}, {"invoice_number": "   "},
                     {"invoice_number": 123}, {"invoice_number": ["X"]},
                     {"invoice_number": "x" * 65},
                     {"subtotal": "abc"}, {"subtotal": "-1"},
                     {"total": "5000", "due_date": "bogus"}):
            resp = self.client.post(self.url, body, format="json")
            self.assertEqual(resp.status_code, 400, body)
            self.inv.refresh_from_db()
            self.assertEqual(self.inv.status, "review", body)
            self.assertEqual(self.inv.total, Decimal("118000"), body)

    def test_due_date_null_clears(self):
        resp = self.client.post(self.url, {"due_date": None}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.inv.refresh_from_db()
        self.assertIsNone(self.inv.due_date)

    def test_invoice_number_clash_409(self):
        self.make_invoice("TAKEN")
        resp = self.client.post(self.url, {"invoice_number": "TAKEN"},
                                format="json")
        self.assertEqual(resp.status_code, 409)


# --------------------------------------------------------------------- CSV
class CsvImportTests(HandlingBase):
    def setUp(self):
        super().setUp()
        self.auth()

    def import_csv(self, text):
        return self.client.post("/api/bank-transactions/import_csv/",
                                {"csv": text}, format="json")

    def test_mixed_good_and_bad_rows(self):
        text = (
            "date,amount,narration,reference\n"
            f"{TODAY},1000,good one,UTR1\n"
            "not-a-date,1000,bad date,UTR2\n"
            f"{TODAY},abc,bad amount,UTR3\n"
            f"{TODAY},0,zero,UTR4\n"
            f"{TODAY},-500,negative,UTR5\n"
            f"{TODAY},NaN,nan,UTR6\n"
            f"{TODAY},Infinity,inf,UTR7\n"
            f"{TODAY},1e30,huge,UTR8\n"
            f"{TODAY},,missing amount,UTR9\n"
            f"{TODAY}\n"
            f'{TODAY},"1,18,000",quoted commas,UTR10\n'
            f"{TODAY},₹2500,rupee sign,UTR11\n"
            f"{TODAY},750,extra,UTR12,ignored,columns\n")
        resp = self.import_csv(text)
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["imported"], 4)
        self.assertEqual(resp.data["skipped"], 9)
        amounts = sorted(str(t.amount) for t in BankTransaction.objects.all())
        self.assertEqual(amounts, ["1000.00", "118000.00", "2500.00",
                                   "750.00"])

    def test_duplicate_import_is_idempotent(self):
        text = ("date,amount,narration,reference\n"
                f"{TODAY},1000,NEFT A,UTR1\n"
                f"{TODAY},2000,NEFT B,UTR2\n")
        first = self.import_csv(text)
        self.assertEqual(first.data["imported"], 2)
        second = self.import_csv(text)
        self.assertEqual(second.status_code, 201)
        self.assertEqual(second.data["imported"], 0)
        self.assertEqual(second.data["duplicates"], 2)
        self.assertEqual(BankTransaction.objects.count(), 2)

    def test_duplicate_reference_within_file_and_changed_amount(self):
        text = ("date,amount,narration,reference\n"
                f"{TODAY},1000,NEFT A,UTR1\n"
                f"{TODAY},1000,NEFT A again,UTR1\n"
                f"{TODAY},9999,NEFT A changed,UTR1\n")
        resp = self.import_csv(text)
        self.assertEqual(resp.data["imported"], 1)
        self.assertEqual(resp.data["duplicates"], 2)
        self.assertEqual(BankTransaction.objects.count(), 1)

    def test_no_reference_exact_duplicate_deduped_distinct_kept(self):
        text = ("date,amount,narration,reference\n"
                f"{TODAY},1000,NEFT A,\n"
                f"{TODAY},1000,NEFT A,\n"
                f"{TODAY},1000,NEFT B,\n")
        resp = self.import_csv(text)
        self.assertEqual(resp.data["imported"], 2)
        self.assertEqual(resp.data["duplicates"], 1)

    def test_header_bom_case_and_spaces(self):
        text = ("\ufeffDate, Amount ,Narration,Reference\n"
                f"{TODAY},1000,NEFT A,UTR1\n")
        resp = self.import_csv(text)
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["imported"], 1)

    def test_missing_columns_and_wrong_types_400(self):
        for body in ({"csv": "foo,bar\n1,2\n"}, {"csv": 123},
                     {"csv": ["date,amount"]}, {"csv": None}, {"csv": ""},
                     {}):
            resp = self.client.post("/api/bank-transactions/import_csv/",
                                    body, format="json")
            self.assertEqual(resp.status_code, 400, body)
            self.assertIn("detail", resp.data)

    def test_too_many_rows_413_creates_nothing(self):
        rows = "\n".join(f"{TODAY},100,N{i},UTR{i}" for i in range(1001))
        resp = self.import_csv("date,amount,narration,reference\n" + rows)
        self.assertEqual(resp.status_code, 413)
        self.assertEqual(BankTransaction.objects.count(), 0)

    def test_confirm_match_overpay_400_stays_suggested(self):
        inv = self.make_invoice()
        txn = self.make_txn("200000", "NEFT PUNE AUTO", "UTR9",
                            status="suggested", matched=inv)
        resp = self.client.post(
            f"/api/bank-transactions/{txn.id}/confirm_match/", {},
            format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("exceeds", resp.data["detail"])
        txn.refresh_from_db()
        self.assertEqual(txn.status, "suggested")
        self.assertEqual(Payment.objects.count(), 0)
        inv.refresh_from_db()
        self.assertEqual(inv.amount_paid, Decimal("0"))

    def test_confirm_match_partial_then_balance(self):
        inv = self.make_invoice()
        txn = self.make_txn("18000", "NEFT", "UTR1", status="suggested",
                            matched=inv)
        resp = self.client.post(
            f"/api/bank-transactions/{txn.id}/confirm_match/", {},
            format="json")
        self.assertEqual(resp.status_code, 200)
        inv.refresh_from_db()
        self.assertEqual(inv.balance, Decimal("100000"))
        self.assertEqual(inv.status, "overdue")  # part-paid but past due

    def test_confirm_unmatched_400(self):
        txn = self.make_txn("1000", "NEFT", "UTR1")
        resp = self.client.post(
            f"/api/bank-transactions/{txn.id}/confirm_match/", {},
            format="json")
        self.assertEqual(resp.status_code, 400)


# ------------------------------------------------------------------ webhook
@override_settings(WEBHOOK_SECRET="test-secret")
class WebhookHandlingTests(HandlingBase):
    headers = {"HTTP_X_WEBHOOK_SECRET": "test-secret"}

    def post(self, payload):
        return self.client.post("/api/webhooks/payment/", payload,
                                format="json", **self.headers)

    def payload(self, **kw):
        base = {"idempotency_key": "evt-1", "organization_id": self.org.id,
                "invoice_number": "WH-1", "amount": "118000",
                "reference": "UPI123", "method": "upi"}
        base.update(kw)
        return base

    def test_repeat_five_times_applies_once(self):
        inv = self.make_invoice("WH-1")
        responses = [self.post(self.payload()) for _ in range(5)]
        self.assertEqual([r.status_code for r in responses], [200] * 5)
        self.assertFalse(responses[0].data["duplicate"])
        self.assertTrue(all(r.data["duplicate"] for r in responses[1:]))
        inv.refresh_from_db()
        self.assertEqual(inv.amount_paid, Decimal("118000"))
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(PaymentEvent.objects.count(), 1)

    def test_missing_invoice_processed_unmatched(self):
        resp = self.post(self.payload(invoice_number="NOPE-404"))
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.data["matched_invoice"])
        self.assertEqual(Payment.objects.count(), 0)
        again = self.post(self.payload(invoice_number="NOPE-404"))
        self.assertTrue(again.data["duplicate"])

    def test_overpay_400_then_corrected_retry_same_key(self):
        inv = self.make_invoice("WH-1")
        resp = self.post(self.payload(amount="200000"))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Payment.objects.count(), 0)
        resp = self.post(self.payload(amount="118000"))
        self.assertEqual(resp.status_code, 200)
        inv.refresh_from_db()
        self.assertEqual(inv.amount_paid, Decimal("118000"))

    def test_partial_webhook_payment(self):
        inv = self.make_invoice("WH-1")
        resp = self.post(self.payload(amount="18000"))
        self.assertEqual(resp.status_code, 200)
        inv.refresh_from_db()
        self.assertEqual(inv.balance, Decimal("100000"))

    def test_garbage_org_id_400_not_500(self):
        self.make_invoice("WH-1")
        for org_id in ("abc", "1.5", [1], {"a": 1}, True, 1.5, None, ""):
            resp = self.post(self.payload(organization_id=org_id))
            self.assertEqual(resp.status_code, 400, repr(org_id))
            self.assertIn("detail", resp.data)
        self.assertEqual(Payment.objects.count(), 0)

    def test_unknown_org_404(self):
        resp = self.post(self.payload(organization_id=999999))
        self.assertEqual(resp.status_code, 404)

    def test_garbage_amounts_400(self):
        self.make_invoice("WH-1")
        for amount in ("abc", [1], {"a": 1}, None, True, "NaN",
                       "Infinity", "0", "-5", "", "1e30"):
            resp = self.post(self.payload(amount=amount))
            self.assertEqual(resp.status_code, 400, repr(amount))
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(PaymentEvent.objects.count(), 0)

    def test_garbage_key_and_invoice_number_400(self):
        self.make_invoice("WH-1")
        for kw in ({"idempotency_key": ["x"]},
                   {"idempotency_key": {"a": 1}},
                   {"idempotency_key": "x" * 201},
                   {"idempotency_key": ""},
                   {"invoice_number": ["WH-1"]},
                   {"invoice_number": {"a": 1}},
                   {"paid_on": "31-12-2026"},
                   {"paid_on": ["2026-01-01"]},
                   {"paid_on": 20260101}):
            resp = self.post(self.payload(**kw))
            self.assertEqual(resp.status_code, 400, kw)
        self.assertEqual(Payment.objects.count(), 0)

    def test_non_object_body_400(self):
        resp = self.client.post("/api/webhooks/payment/", data="[1,2]",
                                content_type="application/json",
                                **self.headers)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("detail", resp.data)

    def test_key_reused_for_other_org_409(self):
        self.make_invoice("WH-1")
        self.assertEqual(self.post(self.payload()).status_code, 200)
        resp = self.post(self.payload(organization_id=self.other_org.id))
        self.assertEqual(resp.status_code, 409)


# -------------------------------------------------------------------- admin
class AdminHandlingTests(HandlingBase):
    def setUp(self):
        super().setUp()
        self.auth()

    def test_audit_limit_invalid_and_huge(self):
        AuditLog.objects.bulk_create(
            AuditLog(organization=self.org, actor="t", action=f"a{i}")
            for i in range(10))
        for raw, expected in (("abc", 10), ("", 10), ("1.5", 10),
                              ("-5", 1), ("0", 1), ("3", 3),
                              ("100000", 10), ("999999999999999999999", 10)):
            resp = self.client.get(f"/api/admin/audit-logs/?limit={raw}")
            self.assertEqual(resp.status_code, 200, raw)
            self.assertEqual(len(resp.data), expected, raw)

    def test_audit_limit_capped_at_500(self):
        AuditLog.objects.bulk_create(
            AuditLog(organization=self.org, actor="t", action=f"a{i}")
            for i in range(510))
        resp = self.client.get("/api/admin/audit-logs/?limit=100000")
        self.assertEqual(len(resp.data), 500)

    def test_overview_outstanding_excludes_paid_and_overpaid(self):
        self.make_invoice("OPEN", total="118000", paid="18000")
        self.make_invoice("PAID", paid="118000")
        self.make_invoice("OVER", total="1000", paid="1500")
        resp = self.client.get("/api/admin/overview/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Decimal(resp.data["outstanding"]),
                         Decimal("100000"))

    def test_admin_role_garbage_types_400(self):
        member = Membership.objects.get(user=self.viewer)
        for role in (["owner"], {"a": 1}, None, 123, "", "superuser"):
            resp = self.client.patch(
                f"/api/admin/members/{member.id}/role/", {"role": role},
                format="json")
            self.assertEqual(resp.status_code, 400, repr(role))
        resp = self.client.patch("/api/admin/members/abc/role/",
                                 {"role": "owner"}, format="json")
        self.assertEqual(resp.status_code, 404)
        resp = self.client.patch("/api/admin/members/999999/role/",
                                 {"role": "owner"}, format="json")
        self.assertEqual(resp.status_code, 404)

    def test_dashboard_and_risk_empty_org(self):
        resp = self.client.get("/api/dashboard/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Decimal(resp.data["outstanding"]), Decimal("0"))
        self.assertIsNone(resp.data["dso_days"])
        resp = self.client.get("/api/buyer-risk/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data[0]["score"], 0)


# -------------------------------------------------------------- eager tasks
class EagerTaskTests(HandlingBase):
    def test_reconcile_task_eager_suggests_and_is_idempotent(self):
        self.make_invoice("SGP/2026/1042")
        txn = self.make_txn("118000", "NEFT PUNE AUTO COMPONENTS "
                            "SGP/2026/1042", "UTR123")
        result = reconcile_organization_task.delay(self.org.id)
        self.assertEqual(result.get(), 1)
        txn.refresh_from_db()
        self.assertEqual(txn.status, "suggested")
        # second run: nothing left unmatched
        self.assertEqual(reconcile_organization_task.delay(self.org.id).get(),
                         0)

    def test_reconcile_task_overpay_not_suggested(self):
        self.make_invoice("INV-9")
        txn = self.make_txn("200000", "NEFT PUNE AUTO COMPONENTS LTD INV-9",
                            "UTR9")
        self.assertEqual(reconcile_organization_task.delay(self.org.id).get(),
                         0)
        txn.refresh_from_db()
        self.assertEqual(txn.status, "unmatched")

    def test_reconcile_task_unknown_or_garbage_org_noop(self):
        for org_id in (999999, "abc", None, [1]):
            self.assertEqual(
                reconcile_organization_task.delay(org_id).get(), 0,
                repr(org_id))

    def test_extract_task_eager(self):
        text = ("TAX INVOICE\nBill To: Pune Auto Components Ltd\n"
                "Invoice No: TASK-1\nInvoice Date: 03/11/2026\n"
                "Due Date: 18/12/2026\nTaxable Value: Rs. 1,00,000.00\n"
                "CGST @9%: Rs. 9,000.00\nSGST @9%: Rs. 9,000.00\n"
                "Grand Total: Rs. 1,18,000.00")
        invoice_id = extract_invoice_task.delay(
            self.org.id, text, "tester").get()
        inv = Invoice.objects.get(id=invoice_id)
        self.assertEqual(inv.invoice_number, "TASK-1")

    def test_extract_task_bad_input_raises_value_error(self):
        for org_id, text in ((999999, "x"), ("abc", "x"),
                             (self.org.id, ""), (self.org.id, None),
                             (self.org.id, 123)):
            with self.assertRaises(ValueError, msg=(org_id, text)):
                extract_invoice_task.delay(org_id, text, "tester").get()

    def test_draft_overdue_followups_task_eager(self):
        self.make_invoice("OLD", due_days_ago=40)
        self.make_invoice("PAID", paid="118000", due_days_ago=40)
        self.make_invoice("FUTURE", due_days_ago=-5)
        created = draft_overdue_followups_task.delay(self.org.id).get()
        self.assertEqual(created, 1)
        followup = FollowUp.objects.get()
        self.assertEqual(followup.invoice.invoice_number, "OLD")
        self.assertEqual(followup.status, "draft")
        # idempotent while a draft is pending
        self.assertEqual(
            draft_overdue_followups_task.delay(self.org.id).get(), 0)

    def test_draft_task_unknown_org_noop(self):
        self.assertEqual(
            draft_overdue_followups_task.delay(999999).get(), 0)
        self.assertEqual(draft_overdue_followups_task.delay("abc").get(), 0)


# ---------------------------------------------------------------- MCP tools
class McpHandlingTests(HandlingBase):
    def test_garbage_inputs_return_error_dicts(self):
        self.make_invoice("MCP-1", due_days_ago=20)
        self.assertIn("error", get_buyer_risk(None, self.org.id))
        self.assertIn("error", get_buyer_risk(["x"], self.org.id))
        self.assertIn("error", get_buyer_risk("", self.org.id))
        self.assertIn("error", get_buyer_risk("Pune", "abc"))
        self.assertIn("error", get_buyer_risk("Pune", 999999))
        self.assertIn("error", draft_followup_tool("MCP-1", self.org.id,
                                                   level="x"))
        self.assertIn("error", draft_followup_tool("MCP-1", self.org.id,
                                                   level=9))
        self.assertIn("error", draft_followup_tool(None, self.org.id))
        self.assertIn("error", list_overdue_invoices(self.org.id,
                                                     min_days="x"))
        self.assertIn("error", list_overdue_invoices("abc"))
        self.assertIn("error", reconciliation_status("abc"))
        self.assertEqual(FollowUp.objects.count(), 0)

    def test_min_days_filter(self):
        self.make_invoice("A", due_days_ago=5)
        self.make_invoice("B", due_days_ago=50)
        rows = list_overdue_invoices(self.org.id, min_days=10)
        self.assertEqual([r["invoice_number"] for r in rows], ["B"])
        rows = list_overdue_invoices(self.org.id, min_days=-3)
        self.assertEqual(len(rows), 2)


# --------------------------------------------------------------------- CORS
class CorsMiddlewareTests(HandlingBase):
    allowed = "http://localhost:5173"

    def test_allowed_origin_gets_cors_headers(self):
        resp = self.client.get("/api/health/", HTTP_ORIGIN=self.allowed)
        self.assertEqual(resp["Access-Control-Allow-Origin"], self.allowed)

    def test_disallowed_origin_gets_no_cors_headers(self):
        resp = self.client.get("/api/health/",
                               HTTP_ORIGIN="https://evil.example.com")
        self.assertNotIn("Access-Control-Allow-Origin", resp)

    def test_preflight_allowed_origin_204(self):
        resp = self.client.options(
            "/api/invoices/", HTTP_ORIGIN=self.allowed,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST")
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(resp["Access-Control-Allow-Origin"], self.allowed)

    def test_vercel_preview_origin_allowed(self):
        origin = "https://msme-invoice-to-cash-git-x.vercel.app"
        resp = self.client.get("/api/health/", HTTP_ORIGIN=origin)
        self.assertEqual(resp["Access-Control-Allow-Origin"], origin)

    def test_no_origin_no_cors_headers(self):
        resp = self.client.get("/api/health/")
        self.assertNotIn("Access-Control-Allow-Origin", resp)
