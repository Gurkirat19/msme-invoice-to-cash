import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from ai_service.main import CHAIN, PROMPT, app  # noqa: E402
from eval.run_eval import run  # noqa: E402

client = TestClient(app)
SAMPLE = """Invoice No: AI-1
Invoice Date: 01/12/2026
Due Date: 15/01/2027
Seller: Test Seller
Bill To: Test Buyer Ltd
Taxable Value: Rs. 50,000
CGST: Rs. 4,500
SGST: Rs. 4,500
Grand Total: Rs. 59,000"""


def test_ai_health():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_ai_extract():
    resp = client.post("/extract", json={"text": SAMPLE})
    assert resp.status_code == 200
    body = resp.json()
    assert body["invoice_number"] == "AI-1"
    assert body["total"] == "59000.00"
    assert body["engine"] == "rules-fallback"


def test_ai_extract_flags_mismatch():
    resp = client.post("/extract",
                       json={"text": SAMPLE.replace("59,000", "65,000")})
    assert resp.json()["needs_review"] is True


def test_ai_metrics_count():
    client.post("/extract", json={"text": SAMPLE})
    body = client.get("/metrics").json()
    assert body["extractions"] >= 1
    assert body["avg_ms"] > 0


def test_langchain_prompt_has_schema():
    rendered = PROMPT.format(text=SAMPLE)
    assert "invoice_number" in rendered
    assert "AI-1" in rendered


def test_langchain_chain_invoke():
    result = CHAIN.invoke({"text": SAMPLE})
    assert result.total == "59000.00"
    assert result.confidence["total"] >= 0.9


def test_eval_gate_accuracy():
    report = run()
    assert report["cases"] >= 12
    assert report["overall_accuracy"] >= 0.90


def test_eval_per_field_reported():
    report = run()
    assert "total" in report["per_field"]
    assert report["per_field"]["total"]["accuracy"] >= 0.9
