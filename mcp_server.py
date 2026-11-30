#!/usr/bin/env python3
"""MCP wrapper for the Agent Deal-Checker (prototype v0.2).

Exposes one tool, `check_deal`, over MCP JSON-RPC on stdio, so MCP
marketplaces (AgenticMarket, Glama, PayGate, etc.) can list it and charge
per call. The verdict logic is shared with the HTTP service in server.py.

Run:  python3 mcp_server.py
"""
import json
import sys

sys.path.insert(0, ".")
from server import check_listing, PRICE_PER_CALL_USD, VERSION  # noqa: E402

TOOL = {
    "name": "check_deal",
    "description": (
        "Pre-purchase verification for a marketplace listing. Returns a structured verdict: "
        "price_fair, fair_price_estimate, discount_pct, scam_risk (0-100), verdict "
        "(buy|caution|skip), confidence, reasons, and a recommended next step. "
        f"${PRICE_PER_CALL_USD:.2f} per call. First check free. No charge on failure. "
        "Wrong 'buy' verdict on a documented scam: full refund of the fee paid."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "price": {"type": "number"},
            "currency": {"type": "string", "default": "CAD"},
            "market_price": {"type": "number", "description": "Optional; reference table used if omitted"},
            "description": {"type": "string"},
            "location": {"type": "string"},
            "offers_pickup": {"type": "boolean"},
            "seller": {
                "type": "object",
                "properties": {
                    "account_age_days": {"type": "number"},
                    "ratings_count": {"type": "number"},
                    "ratings_avg": {"type": "number"},
                },
            },
            "url": {"type": "string"},
        },
        "required": ["title", "price"],
    },
}

def handle(msg):
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "agent-deal-checker", "version": VERSION},
        }}
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [TOOL]}}
    if method == "tools/call":
        params = msg.get("params") or {}
        if params.get("name") != "check_deal":
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}}
        try:
            result = check_listing(params.get("arguments") or {})
        except ValueError as e:
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "isError": True,
                "content": [{"type": "text", "text": str(e)}],
            }}
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "content": [{"type": "text", "text": json.dumps(result, indent=2)}],
            "structuredContent": result,
        }}
    if mid is not None:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}
    return None

def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        out = handle(msg)
        if out is not None:
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()

if __name__ == "__main__":
    main()
