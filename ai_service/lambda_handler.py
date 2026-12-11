"""AWS Lambda entry point for the AI service (SAM path, not yet deployed).

Kept dependency-free: parses the API Gateway HTTP API event and calls the
same extraction chain as the FastAPI service.
"""
import json

from .main import CHAIN


def handler(event, context=None):
    path = event.get("rawPath", "")
    if path.endswith("/health"):
        return {"statusCode": 200,
                "headers": {"Content-Type": "application/json"},
                "body": json.dumps({"status": "ok",
                                    "service": "ai-service-lambda"})}
    try:
        body = json.loads(event.get("body") or "{}")
        result = CHAIN.invoke({"text": body.get("text", "")})
        return {"statusCode": 200,
                "headers": {"Content-Type": "application/json"},
                "body": result.model_dump_json()}
    except Exception as exc:  # surface as 400, never crash the gateway
        return {"statusCode": 400,
                "headers": {"Content-Type": "application/json"},
                "body": json.dumps({"error": str(exc)})}
