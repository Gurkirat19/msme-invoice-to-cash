"""Minimal CORS for the React frontend (no extra dependency).

Origins in CORS_ALLOWED_ORIGINS (comma-separated env) or matching
CORS_ALLOWED_ORIGIN_REGEX (default: this project's Vercel production +
preview domains, msme-invoice-to-cash*.vercel.app) are
echoed back; default covers local Vite dev/preview. JWT bearer auth means
no cookies are involved, so credentials are never allowed.
"""
import os
import re

from django.http import HttpResponse

ALLOWED = {
    o.strip() for o in os.environ.get(
        "CORS_ALLOWED_ORIGINS",
        "http://127.0.0.1:5173,http://localhost:5173,"
        "http://127.0.0.1:4173,http://localhost:4173",
    ).split(",") if o.strip()
}


_REGEX = re.compile(os.environ.get(
    "CORS_ALLOWED_ORIGIN_REGEX",
    r"^https://msme-invoice-to-cash(-[a-z0-9-]+)?\.vercel\.app$"))


def _allowed(origin):
    return bool(origin) and (origin in ALLOWED or _REGEX.match(origin))


class CorsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        origin = request.headers.get("Origin", "")
        if request.method == "OPTIONS" and _allowed(origin):
            response = HttpResponse(status=204)
        else:
            response = self.get_response(request)
        if _allowed(origin):
            response["Access-Control-Allow-Origin"] = origin
            response["Access-Control-Allow-Headers"] = (
                "Authorization, Content-Type")
            response["Access-Control-Allow-Methods"] = (
                "GET, POST, PUT, PATCH, DELETE, OPTIONS")
            # Append, don't clobber an existing Vary (e.g. Authorization).
            vary = response.get("Vary", "")
            if "origin" not in vary.lower():
                response["Vary"] = f"{vary}, Origin" if vary else "Origin"
        return response
