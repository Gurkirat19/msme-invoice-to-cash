"""Edge tests for the deterministic GST invoice parser.

Covers Indian amount/date formats, GST tax-split rules, label variants,
missing/invalid fields, and hostile input (empty, huge, unicode, noise).
Several tests pin bugs found while writing them: units matching word
prefixes ("500 credit" -> 500 crore), bare "Total" matching inside
"Subtotal"/"Total Tax", "CGST @9% - 900" reading the 9, GSTINs on the
Seller/Bill-To line being attributed by document order, and label
variants ("Seller Name:", "Tax Invoice No:", "Invoice #") being missed.
"""
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from extraction.parser import extract_invoice, parse_amount, parse_date  # noqa: E402

FULL = """TAX INVOICE
Seller: Shree Ganesh Polymers
Seller GSTIN: 27AAKCS1234F1Z5
Bill To: Pune Auto Components Ltd
Buyer GSTIN: 27AAECP5678G1Z2
Invoice No: SGP/2026/1042
Invoice Date: 03/11/2026
Due Date: 18/12/2026
HSN: 392690
Taxable Value: Rs. 1,00,000.00
CGST @9%: Rs. 9,000.00
SGST @9%: Rs. 9,000.00
Grand Total: Rs. 1,18,000.00"""


def inv(body: str) -> dict:
    return extract_invoice("Invoice No: T-1\nBill To: Buyer Co\n" + body)


# ---------------------------------------------------------------- amounts
@pytest.mark.parametrize("raw,expected", [
    ("1,23,456.78", "123456.78"),          # Indian digit grouping
    ("Rs. 1,23,456.78", "123456.78"),
    ("Rs 1,00,00,000", "10000000.00"),     # one crore, grouped
    ("INR 2,50,000", "250000.00"),
    ("₹4,00,000", "400000.00"),
    ("₹ 500.50", "500.50"),
    ("1.5 lakh", "150000.00"),
    ("2 lac", "200000.00"),
    ("Rs.2.5 Lakh", "250000.00"),
    ("5 lakhs", "500000.00"),              # plural units
    ("1.2 crore", "12000000.00"),
    ("3 cr", "30000000.00"),
    ("2 crores", "20000000.00"),
    ("1.5cr", "15000000.00"),              # unit glued to the number
    ("0", "0.00"),
    ("0.00", "0.00"),
    (".50", "0.50"),                       # paise-only, not 50 rupees
    ("1,000.999", "1001.00"),              # >2 decimals round, not truncate
    ("33,333.33", "33333.33"),
    ("-1,800", "-1800.00"),                # credit-note amounts
    ("(1,000)", "-1000.00"),               # accounting negative
    ("Rs. (500)", "-500.00"),
    ("500 credit adjusted", "500.00"),     # unit must not match "cr" prefix
    ("5 lacquer boxes", "5.00"),           # ... nor "lac" in lacquer
    ("Rs.1,000/-", "1000.00"),
])
def test_parse_amount_formats(raw, expected):
    assert parse_amount(raw) == Decimal(expected)


@pytest.mark.parametrize("raw", [None, "", "   ", "abc", "Rupees Five Thousand",
                                 123, 12.5, "9" * 40])
def test_parse_amount_unparseable(raw):
    assert parse_amount(raw) is None


# ------------------------------------------------------------------- dates
@pytest.mark.parametrize("raw,expected", [
    ("2026-01-05", date(2026, 1, 5)),      # ISO
    ("05/01/2026", date(2026, 1, 5)),      # dd/mm/yyyy (Indian order)
    ("03/11/2026", date(2026, 11, 3)),     # 3 Nov, never Mar 11
    ("5/1/2026", date(2026, 1, 5)),
    ("05-01-2026", date(2026, 1, 5)),
    ("05.01.2026", date(2026, 1, 5)),      # dotted
    ("5-Jan-2026", date(2026, 1, 5)),
    ("5 January 2026", date(2026, 1, 5)),
    ("05 Jan 2026", date(2026, 1, 5)),
    ("5th January 2026", date(2026, 1, 5)),
    ("January 5, 2026", date(2026, 1, 5)),  # month-first
    ("Jan. 5, 2026", date(2026, 1, 5)),
    ("29/02/2028", date(2028, 2, 29)),     # leap day
])
def test_parse_date_formats(raw, expected):
    assert parse_date(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "garbage", "32/13/2026",
                                 "31/02/2026", "2026-13-01", "29/02/2026",
                                 20260105])
def test_parse_date_invalid(raw):
    assert parse_date(raw) is None


# -------------------------------------------------------------- happy paths
def test_full_invoice_needs_no_review():
    r = extract_invoice(FULL)
    assert r["total"] == "118000.00"
    assert r["warnings"] == []
    assert r["needs_review"] is False
    assert r["overall_confidence"] >= 0.75
    assert r["currency"] == "INR"
    assert r["engine"] == "rules-fallback"


def test_igst_only_has_no_cgst_sgst():
    r = inv("Taxable Value: 10000\nIGST @18%: 1800\nGrand Total: 11800")
    assert (r["igst"], r["cgst"], r["sgst"]) == ("1800.00", None, None)
    assert not any("both" in w for w in r["warnings"])


def test_utgst_counts_as_sgst():
    r = inv("Taxable Value: 25000\nCGST: 625\nUTGST: 625\nGrand Total: 26250")
    assert r["sgst"] == "625.00"
    assert r["warnings"] == []


# ------------------------------------------------------------ tax-split rules
def test_both_igst_and_cgst_sgst_warns_and_drops_confidence():
    r = inv("Taxable Value: 10000\nCGST: 900\nSGST: 900\nIGST: 1800\n"
            "Grand Total: 13600")
    assert any("both IGST and CGST/SGST" in w for w in r["warnings"])
    assert r["needs_review"] is True
    for field in ("cgst", "sgst", "igst"):
        assert r["confidence"][field] <= 0.6


def test_total_mismatch_warns_and_drops_total_confidence():
    r = inv("Taxable Value: 10000\nCGST: 900\nSGST: 900\nGrand Total: 15000")
    assert any("!=" in w for w in r["warnings"])
    assert r["confidence"]["total"] == 0.55
    assert r["needs_review"] is True


def test_total_within_one_rupee_is_not_a_mismatch():
    r = inv("Taxable Value: 10000\nCGST: 900\nSGST: 900\n"
            "Grand Total: 11800.50")
    assert not any("!=" in w for w in r["warnings"])


@pytest.mark.parametrize("body", [
    # Discount is taxed after deduction; round-off explains the paise;
    # a lone Total Tax line explains the split. None may false-warn.
    "Subtotal: 10000\nDiscount: 1000\nCGST: 810\nSGST: 810\nGrand Total: 10620",
    "Taxable Value: 10000.40\nCGST: 900.04\nSGST: 900.04\n"
    "Round Off: -0.48\nGrand Total: 11800",
    "Subtotal: 10000\nTotal Tax: 1800\nTotal: 11800",
])
def test_reconciliation_lines_do_not_false_warn(body):
    assert not any("!=" in w for w in inv(body)["warnings"])


def test_discount_does_not_excuse_a_real_mismatch():
    r = inv("Subtotal: 10000\nDiscount: 1000\nCGST: 810\nSGST: 810\n"
            "Grand Total: 99999")
    assert any("!=" in w for w in r["warnings"])


def test_credit_note_negative_amounts_reconcile():
    r = inv("Taxable Value: -10000\nIGST: -1800\nGrand Total: -11800")
    assert r["total"] == "-11800.00"
    assert r["warnings"] == []


# ------------------------------------------------------------- missing fields
@pytest.mark.parametrize("text,missing", [
    ("Bill To: B\nGrand Total: 100", "invoice_number"),
    ("Invoice No: X\nGrand Total: 100", "buyer_name"),
    ("Invoice No: X\nBill To: B", "total"),
])
def test_missing_required_field_warns(text, missing):
    r = extract_invoice(text)
    assert f"missing required field: {missing}" in r["warnings"]
    assert r["confidence"][missing] == 0.0
    assert r["needs_review"] is True


def test_missing_due_date_is_none_without_required_warning():
    r = inv("Invoice Date: 05/01/2026\nGrand Total: 100")
    assert r["due_date"] is None
    assert not any("due_date" in w for w in r["warnings"])


def test_invalid_invoice_date_is_none_not_a_guess():
    r = inv("Invoice Date: 32/13/2026\nGrand Total: 100")
    assert r["invoice_date"] is None
    assert r["confidence"]["invoice_date"] == 0.0


def test_due_date_before_invoice_date_warns():
    r = inv("Invoice Date: 10/01/2026\nDue Date: 01/01/2026\nGrand Total: 100")
    assert "due date before invoice date" in r["warnings"]
    assert r["confidence"]["due_date"] == 0.5
    assert r["needs_review"] is True


def test_due_date_same_day_is_fine():
    r = inv("Invoice Date: 10/01/2026\nDue Date: 10/01/2026\nGrand Total: 100")
    assert "due date before invoice date" not in r["warnings"]


# --------------------------------------------------------------- hostile input
@pytest.mark.parametrize("text", ["", "   \n\t  ", None, 12345,
                                  "lorem ipsum dolor sit amet " * 50,
                                  "🎉🎉🎉 no invoice here 🎉",
                                  "!!!! #### $$$$ %%%%"])
def test_empty_or_noise_input(text):
    r = extract_invoice(text)
    assert r["total"] is None
    assert r["invoice_number"] is None
    assert r["needs_review"] is True
    assert r["overall_confidence"] == 0.0


def test_huge_input_still_extracts():
    noise = "noise line with numbers 12345 and words\n" * 4000  # ~160k chars
    r = extract_invoice(noise + FULL + "\n" + noise)
    assert r["invoice_number"] == "SGP/2026/1042"
    assert r["total"] == "118000.00"


def test_devanagari_names_and_rupee_amounts():
    r = extract_invoice(
        "Invoice No: DV-5\nSeller: श्री गणेश पॉलीमर्स\n"
        "Bill To: पुणे ऑटो कंपोनेंट्स\nTaxable Value: ₹1,00,000\n"
        "CGST: ₹9,000\nSGST: ₹9,000\nGrand Total: ₹1,18,000")
    assert r["seller_name"] == "श्री गणेश पॉलीमर्स"
    assert r["buyer_name"] == "पुणे ऑटो कंपोनेंट्स"
    assert r["total"] == "118000.00"
    assert r["warnings"] == []


def test_crlf_and_tabs_and_messy_spacing():
    r = extract_invoice("  Invoice   No  :   MS-1  \r\n\tSeller:\tMessy Co\r\n"
                        "Bill To:BuyerCo\r\nTaxable Value:Rs.10000\r\n"
                        "CGST:900\r\nSGST:900\r\nGrand Total:11800\r\n")
    assert r["invoice_number"] == "MS-1"
    assert r["buyer_name"] == "BuyerCo"
    assert r["total"] == "11800.00"


# -------------------------------------------------------------------- GSTIN
def test_gstin_labelled_lowercase_normalised():
    r = extract_invoice("Invoice No: G1\nSeller: S\n"
                        "seller gstin: 27aakcs1234f1z5\nBill To: B\n"
                        "buyer gstin: 27aaecp5678g1z2\nGrand Total: 100")
    assert r["seller_gstin"] == "27AAKCS1234F1Z5"
    assert r["buyer_gstin"] == "27AAECP5678G1Z2"


def test_gstin_parenthetical_labels_beat_document_order():
    r = extract_invoice("Invoice No: G9\nGSTIN (Buyer): 27AAECP5678G1Z2\n"
                        "GSTIN (Seller): 27AAKCS1234F1Z5\nBill To: B\n"
                        "Grand Total: 100")
    assert r["seller_gstin"] == "27AAKCS1234F1Z5"
    assert r["buyer_gstin"] == "27AAECP5678G1Z2"


def test_gstin_on_name_line_attributed_and_stripped_from_name():
    r = extract_invoice(
        "Invoice No: G10\nBill To: Beta Ltd GSTIN: 27AAECP5678G1Z2\n"
        "Seller: Acme Traders GSTIN: 27AAKCS1234F1Z5\nGrand Total: 100")
    assert r["seller_name"] == "Acme Traders"
    assert r["buyer_name"] == "Beta Ltd"
    assert r["seller_gstin"] == "27AAKCS1234F1Z5"
    assert r["buyer_gstin"] == "27AAECP5678G1Z2"


def test_unlabelled_gstins_assigned_in_document_order():
    r = extract_invoice("Invoice No: G2\n27AAKCS1234F1Z5\n27AAECP5678G1Z2\n"
                        "Bill To: B\nGrand Total: 100")
    assert r["seller_gstin"] == "27AAKCS1234F1Z5"
    assert r["buyer_gstin"] == "27AAECP5678G1Z2"


def test_single_generic_gstin_is_sellers():
    r = inv("GSTIN: 27AAKCS1234F1Z5\nGrand Total: 100")
    assert r["seller_gstin"] == "27AAKCS1234F1Z5"
    assert r["buyer_gstin"] is None


@pytest.mark.parametrize("bad", ["27AAKCS1234F1Z", "AAKCS1234F1Z5",
                                 "27AAKCS12345F1Z5"])
def test_malformed_gstin_not_captured(bad):
    r = inv(f"Seller GSTIN: {bad}\nGrand Total: 100")
    assert r["seller_gstin"] is None


def test_seller_gstin_line_is_not_the_seller_name():
    r = extract_invoice("Invoice No: G3\nSeller GSTIN: 27AAKCS1234F1Z5\n"
                        "Bill To: B\nGrand Total: 100")
    assert r["seller_name"] is None
    assert r["seller_gstin"] == "27AAKCS1234F1Z5"


# ---------------------------------------------------------------------- HSN
def test_hsn_variants_deduped_and_sorted():
    r = inv("HSN: 854442\nHSN Code: 3926\nSAC: 9983\nHSN/SAC Code: 998314\n"
            "HSN: 854442\nHSN: 3926.90\nGrand Total: 100")
    assert r["hsn_codes"] == ["3926", "392690", "854442", "9983", "998314"]


@pytest.mark.parametrize("line", ["HSN: 123", "HSN: 123456789", "HSN: ABCD"])
def test_hsn_invalid_codes_rejected(line):
    assert inv(line + "\nGrand Total: 100")["hsn_codes"] == []


# ------------------------------------------------------------- label variants
@pytest.mark.parametrize("label", ["Seller", "Supplier", "Vendor", "From",
                                   "Sold By", "Seller Name", "Supplier Name"])
def test_seller_label_variants(label):
    r = extract_invoice(f"Invoice No: X\n{label}: Acme Traders\n"
                        "Bill To: B\nGrand Total: 100")
    assert r["seller_name"] == "Acme Traders"


@pytest.mark.parametrize("label", ["Bill To", "Billed To", "Buyer", "Customer",
                                   "Purchaser", "Consignee", "Buyer Name",
                                   "Customer Name"])
def test_buyer_label_variants(label):
    r = extract_invoice(f"Invoice No: X\n{label}: Beta Ltd\nGrand Total: 100")
    assert r["buyer_name"] == "Beta Ltd"


@pytest.mark.parametrize("line,expected", [
    ("Invoice No: AB-1", "AB-1"),
    ("Invoice Number: AB-2", "AB-2"),
    ("Tax Invoice No: AB-3", "AB-3"),
    ("GST Invoice No: AB-4", "AB-4"),
    ("Invoice # AB-5", "AB-5"),
    ("Bill No: 441", "441"),
    ("Bill Number: BN-7", "BN-7"),
    ("Invoice: AB-8", "AB-8"),
    ("Invoice No AB-9", "AB-9"),       # tabular, no colon
    ("Invoice No. : AB-10", "AB-10"),
])
def test_invoice_number_label_variants(line, expected):
    r = extract_invoice(line + "\nBill To: B\nGrand Total: 100")
    assert r["invoice_number"] == expected


def test_invoice_date_line_is_not_an_invoice_number():
    r = extract_invoice("Invoice Date: 05/01/2026\nBill To: B\n"
                        "Grand Total: 100")
    assert r["invoice_number"] is None
    assert r["invoice_date"] == "2026-01-05"


@pytest.mark.parametrize("label", ["Grand Total", "Invoice Total",
                                   "Total Amount", "Amount Payable",
                                   "Total Payable", "Net Payable",
                                   "Balance Due", "Amount Due",
                                   "Invoice Value", "Total"])
def test_total_label_variants(label):
    r = inv(f"Subtotal: 10000\n{label}: 11800")
    assert r["total"] == "11800.00"


def test_bare_total_not_hijacked_by_subtotal_or_total_tax():
    r = inv("Subtotal: 10000\nTotal Tax: 1800\nTotal: 11800")
    assert r["total"] == "11800.00"
    r = inv("Total Discount: 500\nSubtotal: 10000\nTotal: 9500")
    assert r["total"] == "9500.00"


def test_tabular_money_lines_without_colons():
    r = inv("Taxable Value 100000\nCGST @9% 9000\nSGST @9% 9000\n"
            "Grand Total 118000")
    assert (r["subtotal"], r["cgst"], r["total"]) == \
        ("100000.00", "9000.00", "118000.00")
    assert r["warnings"] == []


def test_cgst_percent_with_dash_separator_reads_amount_not_percent():
    r = inv("Taxable Value: 10000\nCGST @9% - 900\nSGST @9% - 900\n"
            "Grand Total - 11800")
    assert (r["cgst"], r["sgst"], r["total"]) == \
        ("900.00", "900.00", "11800.00")


def test_first_total_wins_when_duplicated():
    assert inv("Grand Total: 100\nGrand Total: 200")["total"] == "100.00"


# -------------------------------------------------------------- amount words
def test_amount_in_words_does_not_override_numeric_total():
    r = inv("Taxable Value: 10000\nCGST: 900\nSGST: 900\n"
            "Grand Total: 11800\n"
            "Amount in words: Rupees Eleven Thousand Eight Hundred only")
    assert r["total"] == "11800.00"
    assert r["warnings"] == []


def test_words_only_total_is_flagged_not_invented():
    # Known limitation, by design: the rules parser does not parse number
    # words, so it must surface the invoice for review instead of guessing.
    r = inv("Taxable Value: 4237.29\nCGST: 381.36\nSGST: 381.36\n"
            "Grand Total: Rupees Five Thousand only")
    assert r["total"] is None
    assert r["needs_review"] is True
    assert "missing required field: total" in r["warnings"]
