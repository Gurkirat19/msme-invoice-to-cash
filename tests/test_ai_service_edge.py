"""Edge tests for the AI service surfaces: Lambda handler event shapes,
FastAPI endpoint errors, and the eval harness CLI/gate.

Pins Lambda bugs found while writing these: a dict body (direct invoke)
400'd, a REST-API ``path`` event was treated as an extract call, a
missing/non-string ``text`` silently extracted an empty invoice, and a
None event crashed the handler outright.
"""
import base64
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ai_service.lambda_handler import handler  # noqa: E402
from ai_service.main import app  # noqa: E402
from eval import run_eval  # noqa: E402

client = TestClient(app, raise_server_exceptions=False)
SAMPLE = """Invoice No: AI-1
Invoice Date: 01/12/2026
Due Date: 15/01/2027
Seller: Test Seller
Bill To: Test Buyer Ltd
Taxable Value: Rs. 50,000
CGST: Rs. 4,500
SGST: Rs. 4,500
Grand Total: Rs. 59,000"""


def body_of(resp: dict) -> dict:
    assert resp["headers"]["Content-Type"] == "application/json"
    return json.loads(resp["body"])


# ------------------------------------------------------------------- Lambda
@pytest.mark.parametrize("event", [
    {"rawPath": "/health"},                                  # HTTP API
    {"path": "/health"},                                     # REST API
    {"rawPath": "/prod/health"},                             # stage prefix
    {"requestContext": {"http": {"path": "/health",
                                 "method": "GET"}}},
])
def test_lambda_health_event_shapes(event):
    resp = handler(event)
    assert resp["statusCode"] == 200
    assert body_of(resp) == {"status": "ok", "service": "ai-service-lambda"}


@pytest.mark.parametrize("event", [
    # API Gateway HTTP API: body is a JSON string.
    {"rawPath": "/extract", "body": json.dumps({"text": SAMPLE})},
    # Direct invoke: body already a dict.
    {"rawPath": "/extract", "body": {"text": SAMPLE}},
    # Direct invoke with no path at all.
    {"body": {"text": SAMPLE}},
    # REST API event shape.
    {"path": "/extract", "httpMethod": "POST",
     "body": json.dumps({"text": SAMPLE})},
    # Base64-encoded body.
    {"rawPath": "/extract", "isBase64Encoded": True,
     "body": base64.b64encode(
         json.dumps({"text": SAMPLE}).encode()).decode()},
])
def test_lambda_extract_event_shapes(event):
    resp = handler(event)
    assert resp["statusCode"] == 200
    result = body_of(resp)
    assert result["invoice_number"] == "AI-1"
    assert result["total"] == "59000.00"
    assert result["engine"] == "rules-fallback"


@pytest.mark.parametrize("event", [
    {"rawPath": "/extract", "body": "{not json"},            # invalid JSON
    {"rawPath": "/extract", "body": json.dumps(["text"])},  # JSON, not object
    {"rawPath": "/extract", "body": json.dumps("hello")},
    {"rawPath": "/extract", "body": 123},                    # body wrong type
    {"rawPath": "/extract", "body": "{}"},                   # text missing
    {"rawPath": "/extract"},                                 # body missing
    {"rawPath": "/extract", "body": None},
    {"rawPath": "/extract", "body": ""},
    {"rawPath": "/extract", "body": json.dumps({"text": 123})},
    {"rawPath": "/extract", "body": json.dumps({"text": None})},
    {"rawPath": "/extract", "body": json.dumps({"text": ["x"]})},
    {"rawPath": "/extract", "isBase64Encoded": True, "body": "!!!"},
])
def test_lambda_bad_requests_are_400_not_crashes(event):
    resp = handler(event)
    assert resp["statusCode"] == 400
    assert "error" in body_of(resp)


def test_lambda_empty_text_extracts_to_needs_review():
    # Mirrors FastAPI: text is required but may be empty.
    resp = handler({"rawPath": "/extract", "body": {"text": ""}})
    assert resp["statusCode"] == 200
    result = body_of(resp)
    assert result["total"] is None
    assert result["needs_review"] is True


def test_lambda_unknown_route_404_and_wrong_method_405():
    resp = handler({"rawPath": "/nope", "body": {"text": SAMPLE}})
    assert resp["statusCode"] == 404
    resp = handler({"rawPath": "/extract", "httpMethod": "GET",
                    "body": {"text": SAMPLE}})
    assert resp["statusCode"] == 405


@pytest.mark.parametrize("event", [None, "junk", 42, []])
def test_lambda_non_dict_event_does_not_crash(event):
    resp = handler(event)
    assert resp["statusCode"] == 400
    assert "error" in body_of(resp)


def test_lambda_mismatch_invoice_flagged_for_review():
    resp = handler({"rawPath": "/extract",
                    "body": {"text": SAMPLE.replace("59,000", "65,000")}})
    assert resp["statusCode"] == 200
    assert body_of(resp)["needs_review"] is True


# ------------------------------------------------------------------ FastAPI
@pytest.mark.parametrize("payload", [{}, {"wrong": "x"}, {"text": 123},
                                     {"text": None}, {"text": ["x"]}])
def test_extract_rejects_bad_payloads(payload):
    assert client.post("/extract", json=payload).status_code == 422


def test_extract_rejects_invalid_json():
    resp = client.post("/extract", content="{bad json",
                       headers={"Content-Type": "application/json"})
    assert resp.status_code == 422


def test_extract_empty_and_noise_text_flagged_not_error():
    for text in ("", "   ", "no invoice here at all"):
        resp = client.post("/extract", json={"text": text})
        assert resp.status_code == 200
        assert resp.json()["needs_review"] is True
        assert resp.json()["total"] is None


def test_extract_huge_text():
    resp = client.post("/extract",
                       json={"text": "noise 12345\n" * 8000 + SAMPLE})
    assert resp.status_code == 200
    assert resp.json()["total"] == "59000.00"


def test_wrong_method_and_unknown_route():
    assert client.get("/extract").status_code == 405
    assert client.post("/health").status_code == 405
    assert client.get("/nope").status_code == 404


def test_metrics_shape():
    client.post("/extract", json={"text": SAMPLE})
    body = client.get("/metrics").json()
    assert body["extractions"] >= 1
    assert body["avg_ms"] > 0
    assert "reviews_flagged" in body


# ---------------------------------------------------------------- eval gate
def test_eval_report_shape_and_gate():
    report = run_eval.run()
    assert report["cases"] >= 28
    assert report["fields_scored"] >= 200
    assert report["fields_correct"] <= report["fields_scored"]
    assert report["overall_accuracy"] >= 0.90
    # Every failure is itemised so a regression is diagnosable from CI logs.
    for failure in report["failures"]:
        assert {"case", "field", "expected", "got"} <= failure.keys()


def test_eval_run_with_custom_extractor_scores_failures():
    report = run_eval.run(extract_fn=lambda text: {})
    assert report["fields_correct"] < report["fields_scored"]
    assert report["overall_accuracy"] < 0.90
    assert report["failures"]


def test_eval_main_passes_and_writes_json(tmp_path, monkeypatch, capsys):
    out = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv",
                        ["run_eval", "--json", str(out)])
    assert run_eval.main() == 0
    assert "EVAL GATE PASSED" in capsys.readouterr().out
    report = json.loads(out.read_text())
    assert report["overall_accuracy"] >= 0.90


def test_eval_main_fails_below_threshold(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["run_eval", "--threshold", "1.01"])
    assert run_eval.main() == 1
    assert "EVAL GATE FAILED" in capsys.readouterr().out
