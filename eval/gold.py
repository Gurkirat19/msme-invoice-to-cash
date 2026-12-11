"""Gold set: fictional Indian GST invoices in varied formats.

Expected values were written by hand from the invoice text, independently of
the parser. Field-level scoring in run_eval.py compares extraction output
against these. Add a case here whenever a real extraction failure is found —
that is how the eval set grows in production.
"""

GOLD = [
    {
        "id": "std-cgst-sgst",
        "text": """TAX INVOICE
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
Grand Total: Rs. 1,18,000.00""",
        "expected": {
            "invoice_number": "SGP/2026/1042", "invoice_date": "2026-11-03",
            "due_date": "2026-12-18", "buyer_name": "Pune Auto Components Ltd",
            "seller_gstin": "27AAKCS1234F1Z5",
            "buyer_gstin": "27AAECP5678G1Z2", "subtotal": "100000.00",
            "cgst": "9000.00", "sgst": "9000.00", "igst": None,
            "total": "118000.00", "hsn_codes": ["392690"],
        },
    },
    {
        "id": "igst-interstate",
        "text": """Invoice Number: INV-2026-7781
Date: 2026-10-15
Payment Due: 2026-11-29
From: Kaveri Textiles
GSTIN: 33AAQCK9012H1Z8
Customer: Surat Garment House
Customer GSTIN: 24AAHCS3456J1Z1
HSN/SAC: 520852
Subtotal: INR 2,50,000
IGST @5%: INR 12,500
Total Amount: INR 2,62,500""",
        "expected": {
            "invoice_number": "INV-2026-7781", "invoice_date": "2026-10-15",
            "due_date": "2026-11-29", "buyer_name": "Surat Garment House",
            "seller_gstin": "33AAQCK9012H1Z8",
            "buyer_gstin": "24AAHCS3456J1Z1", "subtotal": "250000.00",
            "igst": "12500.00", "cgst": None, "total": "262500.00",
            "hsn_codes": ["520852"],
        },
    },
    {
        "id": "lakh-formatting",
        "text": """Bill No: 441
Invoice Date: 1-Nov-2026
Due Date: 16-Dec-2026
Seller: Malwa Agro Equipments
Bill To: Indore Cold Storage Pvt Ltd
Taxable Value: Rs. 1.25 lakh
CGST: Rs. 11,250
SGST: Rs. 11,250
Amount Payable: Rs. 1,47,500""",
        "expected": {
            "invoice_number": "441", "invoice_date": "2026-11-01",
            "due_date": "2026-12-16",
            "buyer_name": "Indore Cold Storage Pvt Ltd",
            "subtotal": "125000.00", "cgst": "11250.00",
            "sgst": "11250.00", "total": "147500.00",
        },
    },
    {
        "id": "services-sac",
        "text": """TAX INVOICE
Invoice No: ZEN/26-27/009
Invoice Date: 05 Nov 2026
Due Date: 20 Dec 2026
Supplier: Zenith IT Services
Supplier GSTIN: 29AAYCZ6789K1Z4
Billed To: Bengaluru Finserve Ltd
HSN/SAC: 998314
Taxable Value: 80,000.00
CGST @9%: 7,200.00
SGST @9%: 7,200.00
Invoice Value: 94,400.00""",
        "expected": {
            "invoice_number": "ZEN/26-27/009", "invoice_date": "2026-11-05",
            "due_date": "2026-12-20", "buyer_name": "Bengaluru Finserve Ltd",
            "seller_gstin": "29AAYCZ6789K1Z4", "subtotal": "80000.00",
            "cgst": "7200.00", "sgst": "7200.00", "total": "94400.00",
            "hsn_codes": ["998314"],
        },
    },
    {
        "id": "no-buyer-gstin",
        "text": """Invoice No: KIR-5521
Date: 12/10/2026
Due Date: 26/11/2026
Seller: Nashik Packaging Industries
Seller GSTIN: 27AAJCN2345L1Z9
Buyer: Ahmednagar Dairy Cooperative
HSN: 481910
Subtotal: Rs. 45,500
CGST: Rs. 2,730
SGST: Rs. 2,730
Grand Total: Rs. 50,960""",
        "expected": {
            "invoice_number": "KIR-5521", "invoice_date": "2026-10-12",
            "due_date": "2026-11-26",
            "buyer_name": "Ahmednagar Dairy Cooperative",
            "buyer_gstin": None, "subtotal": "45500.00",
            "cgst": "2730.00", "total": "50960.00",
        },
    },
    {
        "id": "crore-scale",
        "text": """Invoice Number: STEEL/118
Invoice Date: 2026-09-01
Due Date: 2026-10-16
From: Vidarbha Steel Traders
Bill To: Nagpur Infra Projects Ltd
Taxable Value: Rs. 1.2 crore
IGST @18%: Rs. 21,60,000
Grand Total: Rs. 1,41,60,000""",
        "expected": {
            "invoice_number": "STEEL/118", "invoice_date": "2026-09-01",
            "due_date": "2026-10-16",
            "buyer_name": "Nagpur Infra Projects Ltd",
            "subtotal": "12000000.00", "igst": "2160000.00",
            "total": "14160000.00",
        },
    },
    {
        "id": "multiple-hsn",
        "text": """Invoice No: ELEC-90
Invoice Date: 20-10-2026
Due Date: 04-12-2026
Seller: Coimbatore Motor Works
Bill To: Madurai Textile Mills
HSN: 850110
HSN: 854442
Taxable Value: Rs. 3,10,000
CGST: Rs. 27,900
SGST: Rs. 27,900
Total Amount: Rs. 3,65,800""",
        "expected": {
            "invoice_number": "ELEC-90", "invoice_date": "2026-10-20",
            "due_date": "2026-12-04", "buyer_name": "Madurai Textile Mills",
            "subtotal": "310000.00", "total": "365800.00",
            "hsn_codes": ["850110", "854442"],
        },
    },
    {
        "id": "total-mismatch-flagged",
        "text": """Invoice No: BAD-1
Invoice Date: 02/11/2026
Due Date: 17/12/2026
Seller: Careless Traders
Bill To: Mumbai Retail Chain
Taxable Value: Rs. 10,000
CGST: Rs. 900
SGST: Rs. 900
Grand Total: Rs. 15,000""",
        "expected": {
            "invoice_number": "BAD-1", "subtotal": "10000.00",
            "total": "15000.00", "needs_review": True,
        },
    },
    {
        "id": "missing-due-date",
        "text": """Invoice No: ND-77
Invoice Date: 08/11/2026
Seller: Ludhiana Hosiery Exports
Bill To: Delhi Apparel Distributors
Taxable Value: Rs. 60,000
IGST: Rs. 3,000
Grand Total: Rs. 63,000""",
        "expected": {
            "invoice_number": "ND-77", "invoice_date": "2026-11-08",
            "due_date": None, "buyer_name": "Delhi Apparel Distributors",
            "igst": "3000.00", "total": "63000.00",
        },
    },
    {
        "id": "utgst",
        "text": """Invoice No: JAM-31
Date: 2026-11-10
Due Date: 2026-12-25
Seller: Jammu Dry Fruits Co
Bill To: Chandigarh Super Mart
Taxable Value: Rs. 25,000
CGST: Rs. 625
UTGST: Rs. 625
Grand Total: Rs. 26,250""",
        "expected": {
            "invoice_number": "JAM-31", "subtotal": "25000.00",
            "cgst": "625.00", "sgst": "625.00", "total": "26250.00",
        },
    },
    {
        "id": "rupee-symbol",
        "text": """Invoice No: RS-2026-5
Invoice Date: 15 Nov 2026
Due Date: 30 Dec 2026
Seller: Hyderabad Pharma Labs
Bill To: Secunderabad Hospitals Group
HSN: 300490
Taxable Value: ₹4,00,000
CGST: ₹24,000
SGST: ₹24,000
Amount Payable: ₹4,48,000""",
        "expected": {
            "invoice_number": "RS-2026-5", "invoice_date": "2026-11-15",
            "due_date": "2026-12-30",
            "buyer_name": "Secunderabad Hospitals Group",
            "subtotal": "400000.00", "cgst": "24000.00",
            "total": "448000.00", "hsn_codes": ["300490"],
        },
    },
    {
        "id": "zero-tax-export",
        "text": """Invoice No: EXP-2026-12
Invoice Date: 2026-10-20
Due Date: 2026-12-19
Seller: Tiruppur Knitwear Exports
Bill To: Dubai Trading LLC
Taxable Value: Rs. 5,00,000
IGST: Rs. 0
Grand Total: Rs. 5,00,000""",
        "expected": {
            "invoice_number": "EXP-2026-12", "invoice_date": "2026-10-20",
            "due_date": "2026-12-19", "buyer_name": "Dubai Trading LLC",
            "subtotal": "500000.00", "igst": "0.00", "total": "500000.00",
        },
    },
]

GOLD += [
    {
        "id": "abbreviated-labels",
        "text": """Invoice No. : AB-119
Invoice Dt. : 04/11/2026
Due Dt. : 19/12/2026
Seller : Rajkot Bearing House
Bill To : M/s Ahmedabad Machinery Mart
Taxable Value : Rs. 72,000
CGST @9% : Rs. 6,480
SGST @9% : Rs. 6,480
Grand Total : Rs. 84,960""",
        "expected": {
            "invoice_number": "AB-119", "invoice_date": "2026-11-04",
            "due_date": "2026-12-19",
            "buyer_name": "M/s Ahmedabad Machinery Mart",
            "subtotal": "72000.00", "total": "84960.00",
        },
    },
    {
        "id": "paise-rounding",
        "text": """Invoice No: PR-8
Invoice Date: 2026-11-02
Due Date: 2026-12-17
Seller: Kanpur Leather Goods
Bill To: Agra Footwear Distributors
Taxable Value: Rs. 33,333.33
CGST: Rs. 1,666.67
SGST: Rs. 1,666.67
Grand Total: Rs. 36,666.67""",
        "expected": {
            "invoice_number": "PR-8", "subtotal": "33333.33",
            "cgst": "1666.67", "total": "36666.67",
        },
    },
    {
        "id": "buyer-next-line-known-hard",
        "text": """Invoice No: NL-204
Invoice Date: 06/11/2026
Due Date: 21/12/2026
Seller: Surat Diamond Tools
Bill To:
Jaipur Jewellery Works
Taxable Value: Rs. 90,000
IGST: Rs. 16,200
Grand Total: Rs. 1,06,200""",
        "expected": {
            "invoice_number": "NL-204", "invoice_date": "2026-11-06",
            "buyer_name": "Jaipur Jewellery Works",
            "subtotal": "90000.00", "igst": "16200.00",
            "total": "106200.00",
        },
    },
    {
        "id": "amount-in-words-present",
        "text": """Invoice No: AW-66
Invoice Date: 2026-10-28
Due Date: 2026-12-12
Seller: Kochi Marine Exports
Bill To: Mangalore Seafood Processors
Taxable Value: Rs. 1,50,000
IGST: Rs. 7,500
Grand Total: Rs. 1,57,500
Amount in words: Rupees One Lakh Fifty Seven Thousand Five Hundred only""",
        "expected": {
            "invoice_number": "AW-66", "buyer_name": "Mangalore Seafood Processors",
            "subtotal": "150000.00", "total": "157500.00",
        },
    },
]
