"""AWS Lambda entry point for the AI service (SAM path, not yet deployed).

Kept dependency-free: parses the API Gateway HTTP API event and calls the
same extraction chain as the FastAPI service. Also tolerates the shapes a
direct Lambda invoke / REST API event produces (dict body, ``path`` instead
of ``rawPath``, base64-encoded body) so the handler never crashes the
gateway: bad input is a 400, an unknown route a 404.
"""
import base64
import json

from .main import CHAIN


def _response(status: int, payload: dict) -> dict:
    return {"statusCode": status,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps(payload)}


def _event_path(event: dict) -> str:
    path = event.get("rawPath") or event.get("path") or ""
    if not path:
        http = (event.get("requestContext") or {}).get("http") or {}
        path = http.get("path") or ""
    return path


def _event_method(event: dict) -> str:
    http = (event.get("requestContext") or {}).get("http") or {}
    return (http.get("method") or event.get("httpMethod") or "").upper()


def _event_body(event: dict) -> dict:
    """Return the request body as a dict, or raise ValueError."""
    body = event.get("body")
    if body is None:
        return {}
    if isinstance(body, dict):  # direct invoke, not via API Gateway
        return body
    if not isinstance(body, (str, bytes)):
        raise ValueError("request body must be a JSON object")
    if event.get("isBase64Encoded"):
        try:
            body = base64.b64decode(body)
        except Exception as exc:
            raise ValueError("request body is not valid base64") from exc
    if not body:
        return {}
    try:
        parsed = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("request body is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError("request body must be a JSON object")
    return parsed


def handler(event, context=None):
    event = event if isinstance(event, dict) else {}
    path = _event_path(event)
    if path.endswith("/health"):
        return _response(200, {"status": "ok",
                               "service": "ai-service-lambda"})
    # An empty path is a direct invoke; anything else must be /extract.
    if path and not path.endswith("/extract"):
        return _response(404, {"error": f"unknown route: {path}"})
    method = _event_method(event)
    if method and method != "POST":
        return _response(405, {"error": "method not allowed"})
    try:
        body = _event_body(event)
        text = body.get("text")
        if not isinstance(text, str):
            # Mirrors the FastAPI ExtractRequest contract (text required);
            # an empty string is allowed and extracts to needs_review.
            return _response(400, {"error": "text is required"})
        result = CHAIN.invoke({"text": text})
        return {"statusCode": 200,
                "headers": {"Content-Type": "application/json"},
                "body": result.model_dump_json()}
    except ValueError as exc:
        return _response(400, {"error": str(exc)})
    except Exception as exc:  # surface as 400, never crash the gateway
        return _response(400, {"error": str(exc)})
