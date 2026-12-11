#!/usr/bin/env python3
"""MCP server (stdio, JSON-RPC 2.0) for Invoice-to-Cash.

Implements the MCP initialize / tools/list / tools/call surface directly —
no extra dependency, and the protocol handling is visible for interviews.
Run:  .venv/bin/python mcp_server.py
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from core.mcp_tools import TOOLS  # noqa: E402


def handle(request: dict) -> dict | None:
    method, req_id = request.get("method"), request.get("id")
    params = request.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05",
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "invoice-to-cash", "version": "1.0.0"}}
    elif method == "notifications/initialized":
        return None
    elif method == "tools/list":
        result = {"tools": [{"name": name,
                             "description": spec["description"],
                             "inputSchema": spec["inputSchema"]}
                            for name, spec in TOOLS.items()]}
    elif method == "tools/call":
        name = params.get("name")
        if name not in TOOLS:
            return {"jsonrpc": "2.0", "id": req_id,
                    "error": {"code": -32602, "message": f"unknown tool {name}"}}
        try:
            output = TOOLS[name]["fn"](params.get("arguments") or {})
            result = {"content": [{"type": "text",
                                   "text": json.dumps(output, default=str)}],
                      "isError": False}
        except Exception as exc:  # tool errors are reported, not fatal
            result = {"content": [{"type": "text", "text": str(exc)}],
                      "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": req_id,
                "error": {"code": -32601, "message": f"unknown method {method}"}}
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        response = handle(json.loads(line))
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
