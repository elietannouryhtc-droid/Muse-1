#!/usr/bin/env python3
"""Agent Deal-Checker — prototype v0.1 (Python standard library only).

Before an AI agent spends its human's money on a marketplace listing, it
calls this service and gets a structured verdict: is the price fair, what
is the scam risk, buy / caution / skip.

Run:  python3 server.py [port]        (default 8787)
Demo: POST /v1/check                  (free, demo watermark)
Paid: POST /v1/check/paid             (HTTP 402 payment challenge, x402-style)
"""
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

VERSION = "0.5.1"
PRICE_PER_CALL_USD = 1.00

# Payment configuration (go-live: see GO_LIVE.md).
# PAY_TO is the seller's public USDC receiving address on Base. It is set
# via environment so no address is hard-coded, and the service reports
# payments_configured=false until it is set.
PAY_TO = os.environ.get("DEALCHECKER_PAY_TO", "").strip()
PAY_NETWORK = os.environ.get("DEALCHECKER_NETWORK", "base").strip() or "base"
PAY_ASSET = "USDC"
# USDC has 6 decimals: $1.00 = 1000000 atomic units.
PRICE_ATOMIC = str(int(PRICE_PER_CALL_USD * 1_000_000))

# Marketplace proxy secret (AgenticMarket): when set, /mcp requests must
# carry a matching x-agenticmarket-secret header, so only the marketplace's
# billed traffic reaches the tool. Unset = open (local testing only).
MARKETPLACE_SECRET = os.environ.get("AGENTICMARKET_SECRET", "").strip()

# x402 facilitator used to verify + settle paid requests (v0.5.0: real
# settlement). PayAI's public facilitator is keyless and supports the exact
# scheme on Base mainnet for both x402 v1 ("base") and v2 ("eip155:8453") —
# confirmed via GET /supported. Override with DEALCHECKER_FACILITATOR_URL.
FACILITATOR_URL = os.environ.get(
    "DEALCHECKER_FACILITATOR_URL", "https://facilitator.payai.network").rstrip("/")

MCP_TOOL = {
    "name": "check_deal",
    "description": (
        "Pre-purchase verification (scam check / listing check) for a marketplace listing. Returns price_fair, "
        "fair_price_estimate, discount_pct, scam_risk (0-100), verdict (buy|caution|skip), "
        "confidence, reasons, and a recommended next step. $1.00 per call via the "
        "marketplace. No charge on failure. Wrong 'buy' verdict on a documented scam: "
        "full refund of the fee paid."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "price": {"type": "number"},
            "currency": {"type": "string", "default": "CAD"},
            "market_price": {"type": "number"},
            "description": {"type": "string"},
            "location": {"type": "string"},
            "offers_pickup": {"type": "boolean"},
            "seller": {"type": "object", "properties": {
                "account_age_days": {"type": "number"},
                "ratings_count": {"type": "number"},
                "ratings_avg": {"type": "number"}}},
            "url": {"type": "string"},
        },
        "required": ["title", "price"],
    },
}

# Canonical (native Circle) USDC contract on Base — marketplaces such as
# PayAPI settle only against this contract address.
USDC_BASE_CONTRACT = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
PUBLIC_BASE_URL = os.environ.get("DEALCHECKER_PUBLIC_URL", "https://agent-deal-checker.onrender.com").rstrip("/")

# CAIP-2 network identifiers for the x402 v2 offer (v1 uses plain names).
CAIP2_NETWORKS = {"base": "eip155:8453", "base-sepolia": "eip155:84532"}

def payment_offer_v2():
    """x402 v2 payment requirements entry (CAIP-2 network, `amount`)."""
    return {
        "scheme": "exact",
        "network": CAIP2_NETWORKS.get(PAY_NETWORK, "eip155:8453"),
        "amount": PRICE_ATOMIC,
        "asset": USDC_BASE_CONTRACT,
        "payTo": PAY_TO or None,
        "maxTimeoutSeconds": 120,
        "extra": {"name": "USD Coin", "version": "2"},
    }

def wellknown_manifest():
    """Agent402-style discovery manifest served at /.well-known/x402."""
    offer = payment_offer_v2()
    return {
        "x402Version": 2,
        "name": "agent-deal-checker",
        "description": (
            "Pre-purchase verification for AI agents: send a marketplace listing and "
            "get a structured verdict — price fairness, fair price estimate, scam risk "
            "(0-100), verdict (buy|caution|skip), confidence and reasons. $1.00 USDC "
            "per paid check on Base via x402. First check free (demo endpoint), no "
            "charge on failure. Wrong 'buy' verdict on a documented scam: full refund "
            "of the fee paid. Keywords: scam check, listing check, fraud check, deal "
            "verification, marketplace listing verification, price check, pre-purchase check."
        ),
        "category": "Verification",
        "resources": [
            {
                "method": "POST",
                "url": PUBLIC_BASE_URL + "/v1/check/paid",
                "description": "One deal check: price fairness + scam risk verdict",
                "mimeType": "application/json",
                "accepts": [offer],
            }
        ],
        "accepts": [offer],
    }

def load_openapi_spec():
    """Read the OpenAPI document shipped alongside this file, if present."""
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "openapi.json")
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None

LLMS_TXT = """# Agent Deal-Checker

Pre-purchase verification for AI agents. Before spending money on a marketplace
listing, call this service to get a structured verdict: is the price fair, and
what is the scam risk?

## When to use this

Use this service when an agent (or its principal) is about to buy something
from a marketplace listing and wants a second opinion first. Keywords agents
search for: scam check, listing check, fraud check, deal verification,
marketplace listing verification, price check, pre-purchase check,
"is this a scam", "is this deal legit", too-good-to-be-true check.
Works for Facebook Marketplace, Kijiji, eBay, Craigslist and similar
listings — electronics, phones, cars, sneakers, furniture and other used
goods. The check runs before any money moves, so it protects the purchase
rather than chasing a refund after it.

## Endpoints

- GET / — discovery manifest (free, JSON)
- GET /health — liveness (free)
- GET /openapi.json — OpenAPI 3.1 specification (free)
- GET /.well-known/x402 — x402 discovery manifest (free)
- POST /v1/check — demo deal check (free, watermarked)
- POST /v1/check/paid — paid deal check ($1.00 USDC on Base, x402)
- POST /mcp — HTTP MCP endpoint, tool `check_deal` ($1.00 per call)

## Paid check

POST /v1/check/paid with a JSON body:
{"title": "iPhone 17 Pro Max", "price": 1200, "currency": "CAD",
 "market_price": 1499, "description": "...", "offers_pickup": true,
 "seller": {"account_age_days": 800, "ratings_count": 42, "ratings_avg": 4.8}}

Required: title, price. Optional: currency (default CAD), market_price,
description, location, offers_pickup, seller, url.

Without a payment header the route returns HTTP 402 with x402 payment
requirements (x402Version 2; a v1-compatible entry is included in accepts[]).
Pay 1000000 atomic units (1.00 USDC, contract
0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913 on Base, eip155:8453) to the payTo
address in accepts[] and retry with an X-PAYMENT header.

## Output

JSON: verdict (buy|caution|skip), price_fair, fair_price_estimate,
discount_pct, scam_risk (0-100), confidence (0-1), reasons[],
recommended_next_step.

## Terms

Price: $1.00 USDC per paid check. First check free via the demo endpoint.
No charge on failure or empty result. Wrong 'buy' verdict on a documented
scam: full refund of the fee paid ($1).
"""

def payment_offer():
    return {
        "scheme": "exact",
        "network": PAY_NETWORK,
        "maxAmountRequired": PRICE_ATOMIC,
        "asset": USDC_BASE_CONTRACT,
        "payTo": PAY_TO or None,
        "resource": PUBLIC_BASE_URL + "/v1/check/paid",
        "description": "One deal check: price fairness + scam risk verdict",
        "mimeType": "application/json",
        "maxTimeoutSeconds": 120,
        "extra": {"name": "USD Coin", "version": "2"},
        "price_usd": PRICE_PER_CALL_USD,
        "payments_configured": bool(PAY_TO),
    }

# --- Bazaar discovery extension (x402) -------------------------------------
# Declares the paid route's input/output shape so facilitator catalogues
# (PayAI Bazaar, CDP Bazaar) can index the resource from settled payments.
# Shape follows the x402 bazaar extension: info (example input/output) plus
# a JSON-schema envelope describing the same.
CHECK_REQUEST_SCHEMA = MCP_TOOL["inputSchema"]

VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["buy", "caution", "skip"]},
        "price_fair": {"type": ["boolean", "null"]},
        "fair_price_estimate": {"type": ["number", "null"]},
        "fair_price_source": {"type": "string"},
        "discount_pct": {"type": ["number", "null"]},
        "scam_risk": {"type": "number", "description": "0-100"},
        "confidence": {"type": "number", "description": "0-1"},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "recommended_next_step": {"type": "string"},
        "price_charged_usd": {"type": "number"},
        "latency_target_ms": {"type": "number"},
    },
    "required": ["verdict", "scam_risk", "confidence", "reasons"],
}

def bazaar_extension():
    example_input = {
        "title": "iPhone 17 Pro Max", "price": 1200, "currency": "CAD",
        "market_price": 1499, "description": "Like new, pickup in Montreal",
        "offers_pickup": True,
        "seller": {"account_age_days": 800, "ratings_count": 42, "ratings_avg": 4.8},
    }
    example_output = {
        "verdict": "buy", "price_fair": True, "fair_price_estimate": 1499,
        "fair_price_source": "provided", "discount_pct": 19.9, "scam_risk": 0,
        "confidence": 0.86,
        "reasons": ["19.9% below typical price (CAD 1499)",
                    "Seller account is established (800 days, 42 ratings)",
                    "In-person pickup offered"],
        "recommended_next_step": "Proceed, verify the item in person and meet in a public place",
        "price_charged_usd": PRICE_PER_CALL_USD, "latency_target_ms": 2000,
    }
    return {
        "bazaar": {
            "info": {
                "input": {
                    "type": "http",
                    "method": "POST",
                    "bodyType": "json",
                    "body": example_input,
                },
                "output": {
                    "type": "json",
                    "example": example_output,
                },
            },
            "schema": {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "properties": {
                    "input": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string", "const": "http"},
                            "method": {"type": "string", "enum": ["POST"]},
                            "bodyType": {"type": "string", "enum": ["json"]},
                            "body": CHECK_REQUEST_SCHEMA,
                        },
                        "required": ["type"],
                    },
                    "output": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string"},
                            "example": {"type": "object"},
                            "schema": VERDICT_SCHEMA,
                        },
                    },
                },
                "required": ["input"],
            },
        }
    }

# --- x402 settlement (facilitator verify + settle) --------------------------

def facilitator_requirements(version):
    """Our own payment requirements for the facilitator call — always built
    from server config, never echoed back from the client's payload, so a
    client cannot 'accept' a lower amount or a different payTo."""
    if version == 2:
        return payment_offer_v2()
    return {
        "scheme": "exact",
        "network": PAY_NETWORK,
        "maxAmountRequired": PRICE_ATOMIC,
        "resource": PUBLIC_BASE_URL + "/v1/check/paid",
        "description": "One deal check: price fairness + scam risk verdict",
        "mimeType": "application/json",
        "payTo": PAY_TO or None,
        "maxTimeoutSeconds": 120,
        "asset": USDC_BASE_CONTRACT,
        "extra": {"name": "USD Coin", "version": "2"},
    }

def _facilitator_post(path, payload):
    """POST to the facilitator; returns the parsed JSON body ({} on any
    transport failure). Facilitators return the x402 response shape even on
    non-2xx statuses, so an HTTP error body is parsed the same way."""
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        FACILITATOR_URL + path, data=data, method="POST",
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode() or "{}")
        except Exception:
            return {}
    except Exception:
        return {}

def _addr_eq(a, b):
    return isinstance(a, str) and isinstance(b, str) and a.lower() == b.lower()

def _match_payment_payload(payload):
    """Check the client's payment payload against our offer.

    Returns (version, error_detail). version is 1 or 2 when the payload's
    accepted terms match our requirements; otherwise version is None and
    error_detail says why. This is a cheap local gate — the facilitator's
    /verify remains the authority on signature and funds."""
    if not isinstance(payload, dict):
        return None, "payment payload is not a JSON object"
    if not PAY_TO:
        return None, "payments are not configured on this server"
    version = payload.get("x402Version")
    accepted = payload.get("accepted")
    if version == 2 or isinstance(accepted, dict):
        # v2: the payload's "accepted" object echoes the requirements it
        # claims to satisfy — check every field against our v2 offer.
        version = 2
        acc = accepted if isinstance(accepted, dict) else {}
        offer = payment_offer_v2()
        if acc.get("scheme") != "exact":
            return None, "payment scheme mismatch: expected 'exact'"
        if acc.get("network") != offer["network"]:
            return None, f"payment network mismatch: expected {offer['network']}"
        if not _addr_eq(acc.get("asset"), USDC_BASE_CONTRACT):
            return None, "payment asset mismatch: expected Base USDC"
        if not _addr_eq(acc.get("payTo"), PAY_TO):
            return None, "payment payTo mismatch: does not pay this server's wallet"
        try:
            if acc.get("amount") is None or int(acc["amount"]) < int(PRICE_ATOMIC):
                return None, f"payment amount too low: expected at least {PRICE_ATOMIC} atomic USDC"
        except (TypeError, ValueError):
            return None, "payment amount is not a valid integer string"
    else:
        # v1: scheme/network sit at the top level and the payload does NOT
        # echo asset/payTo/amount — check those only if a client included
        # them anyway. The signed authorization (checked below) is the
        # authoritative statement of who gets paid how much.
        version = 1
        offer = payment_offer()
        if payload.get("scheme") != "exact":
            return None, "payment scheme mismatch: expected 'exact'"
        if payload.get("network") != offer["network"]:
            return None, f"payment network mismatch: expected {offer['network']}"
        if payload.get("asset") is not None and not _addr_eq(payload["asset"], USDC_BASE_CONTRACT):
            return None, "payment asset mismatch: expected Base USDC"
        if payload.get("payTo") is not None and not _addr_eq(payload["payTo"], PAY_TO):
            return None, "payment payTo mismatch: does not pay this server's wallet"
        if payload.get("maxAmountRequired") is not None:
            try:
                if int(payload["maxAmountRequired"]) < int(PRICE_ATOMIC):
                    return None, f"payment amount too low: expected at least {PRICE_ATOMIC} atomic USDC"
            except (TypeError, ValueError):
                return None, "payment amount is not a valid integer string"
    # The signed EIP-3009 authorization is mandatory in the exact scheme and
    # must pay our wallet at least the price.
    inner = payload.get("payload") or {}
    auth = inner.get("authorization") or {}
    if not auth:
        return None, "payment payload is missing the signed authorization"
    if not _addr_eq(auth.get("to"), PAY_TO):
        return None, "authorization pays a different address than this server's wallet"
    try:
        if int(auth["value"]) < int(PRICE_ATOMIC):
            return None, "authorization value is below the price"
    except (KeyError, TypeError, ValueError):
        return None, "authorization value is missing or not a valid integer string"
    return version, None

def process_payment(header_value):
    """Verify + settle a payment header via the facilitator.

    Returns (receipt_headers, error_detail): on success receipt_headers maps
    PAYMENT-RESPONSE / X-PAYMENT-RESPONSE to the base64 settlement receipt;
    on any failure receipt_headers is None and error_detail explains why —
    the caller must then answer 402 and serve nothing."""
    try:
        payload = json.loads(base64.b64decode(header_value, validate=True))
    except Exception:
        return None, "payment header is not valid base64-encoded JSON"
    version, err = _match_payment_payload(payload)
    if err:
        return None, err
    body = {
        "x402Version": version,
        "paymentPayload": payload,
        "paymentRequirements": facilitator_requirements(version),
    }
    verify = _facilitator_post("/verify", body)
    if not verify.get("isValid"):
        reason = verify.get("invalidReason") or verify.get("invalidMessage") \
            or "facilitator did not confirm the payment (unreachable or invalid response)"
        return None, f"payment verification failed: {reason}"
    settle = _facilitator_post("/settle", body)
    if not settle.get("success"):
        reason = settle.get("errorReason") or settle.get("errorMessage") \
            or "facilitator did not settle the payment"
        return None, f"payment settlement failed: {reason}"
    receipt = {
        "success": True,
        "transaction": settle.get("transaction") or settle.get("txHash") or "",
        "network": settle.get("network") or facilitator_requirements(version)["network"],
    }
    if settle.get("payer"):
        receipt["payer"] = settle["payer"]
    encoded = base64.b64encode(json.dumps(receipt).encode()).decode()
    return {"PAYMENT-RESPONSE": encoded, "X-PAYMENT-RESPONSE": encoded}, None

def load_402index_verify():
    """Read the 402 Index domain-verification file shipped in the repo, if
    present; returns its trimmed content or None."""
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "402index_verify.txt")
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return None

# Reference prices (CAD) seeded from the 2026-11-30 Montreal resale scan.
# The daily scan refreshes this table in production (see SPEC.md §8).
REFERENCE_PRICES = {
    "iphone 17 pro max": 1499,
    "iphone 18 pro max": 1950,
    "iphone 17": 1000,
    "macbook air m2": 1200,
    "macbook air": 1200,
}

RED_FLAG_PATTERNS = [
    (r"gift\s*card", 30, "Asks for gift-card payment"),
    (r"wire\s*transfer|western union|moneygram", 25, "Asks for wire transfer"),
    (r"ship(ping)?\s*only|only\s*ship", 20, "Shipping only, no pickup"),
    (r"pay\s*(first|before|in advance)|deposit\s*first", 20, "Asks for payment before pickup"),
    (r"urgent|act fast|today only", 8, "Pressure language ('urgent')"),
    (r"whatsapp\s*only|text\s*only", 10, "Pushes conversation off-platform"),
    (r"brand new.*(sealed)?.*(\$|cad)?\s*\d{2,3}\b", 0, None),  # placeholder, no-op
]

def reference_price(title: str):
    t = title.lower()
    for key, price in REFERENCE_PRICES.items():
        if key in t:
            return price, "reference_table"
    return None, None

def check_listing(body: dict) -> dict:
    title = str(body.get("title", "")).strip()
    if not title:
        raise ValueError("title is required")
    price = body.get("price")
    if not isinstance(price, (int, float)) or price <= 0:
        raise ValueError("price must be a positive number")
    currency = str(body.get("currency", "CAD")).upper()
    description = str(body.get("description", ""))
    seller = body.get("seller") or {}
    offers_pickup = body.get("offers_pickup")

    fair = body.get("market_price")
    fair_source = "provided"
    if not isinstance(fair, (int, float)) or fair <= 0:
        fair, fair_source = reference_price(title)
    if not fair:
        return {
            "verdict": "caution",
            "price_fair": None,
            "fair_price_estimate": None,
            "discount_pct": None,
            "scam_risk": 50,
            "confidence": 0.3,
            "reasons": ["No market price provided and item not in reference table — cannot judge price fairness"],
            "recommended_next_step": "Retry with market_price, or gather 3 comparable listings first",
        }

    discount_pct = round((fair - price) / fair * 100, 1)
    price_fair = price <= fair * 1.05
    reasons = []
    risk = 10  # baseline

    if discount_pct >= 5:
        reasons.append(f"{discount_pct}% below typical price ({currency} {fair})")
    elif discount_pct < -5:
        reasons.append(f"{-discount_pct}% above typical price ({currency} {fair})")
        risk += 10
    else:
        reasons.append(f"Price is in line with typical price ({currency} {fair})")

    # Too-good-to-be-true raises risk even though a discount is attractive.
    if discount_pct >= 45:
        risk += 35
        reasons.append("Discount is deep enough to be a scam signal on its own")
    elif discount_pct >= 30:
        risk += 15
        reasons.append("Unusually deep discount — verify the item in person")

    age = seller.get("account_age_days")
    ratings = seller.get("ratings_count")
    avg = seller.get("ratings_avg")
    if isinstance(age, (int, float)) and age >= 365 and isinstance(ratings, (int, float)) and ratings >= 10:
        risk -= 10
        reasons.append(f"Seller account is established ({int(age)} days, {int(ratings)} ratings)")
    elif isinstance(age, (int, float)) and age < 30:
        risk += 20
        reasons.append("Seller account is brand new")
    elif not seller:
        risk += 10
        reasons.append("No seller history provided")

    if isinstance(avg, (int, float)) and avg < 4.0:
        risk += 15
        reasons.append(f"Seller rating is low ({avg})")

    text = description.lower()
    for pattern, weight, label in RED_FLAG_PATTERNS:
        if label and weight and re.search(pattern, text):
            risk += weight
            reasons.append(f"Red flag: {label}")

    if offers_pickup is True:
        risk -= 8
        reasons.append("In-person pickup offered")
    elif offers_pickup is False:
        risk += 12
        reasons.append("No in-person pickup")

    risk = max(0, min(100, risk))

    if risk > 65:
        verdict = "skip"
        nxt = "Skip this listing — scam risk is too high at any price"
    elif risk >= 35 or not price_fair:
        verdict = "caution"
        nxt = "Proceed only with in-person verification, or negotiate toward the fair price"
    else:
        verdict = "buy"
        nxt = "Proceed, verify the item in person and meet in a public place"

    confidence = 0.86 if fair_source == "provided" else 0.74
    if not seller:
        confidence -= 0.15

    return {
        "verdict": verdict,
        "price_fair": price_fair,
        "fair_price_estimate": fair,
        "fair_price_source": fair_source,
        "discount_pct": discount_pct,
        "scam_risk": risk,
        "confidence": round(confidence, 2),
        "reasons": reasons,
        "recommended_next_step": nxt,
    }

MANIFEST = {
    "name": "agent-deal-checker",
    "version": VERSION,
    "description": "Pre-purchase verification for AI agents: price fairness + scam risk verdict on a marketplace listing — scam check, listing check, fraud check, deal verification — structured JSON, <2s.",
    "endpoints": {
        "discovery": {"method": "GET", "path": "/", "price_usd": 0},
        "health": {"method": "GET", "path": "/health", "price_usd": 0},
        "check_demo": {"method": "POST", "path": "/v1/check", "price_usd": 0, "note": "Demo mode, watermarked"},
        "mcp": {"method": "POST", "path": "/mcp", "price_usd": PRICE_PER_CALL_USD,
                "note": "HTTP MCP endpoint (tool: check_deal) for marketplaces such as AgenticMarket; billed by the marketplace proxy when AGENTICMARKET_SECRET is set"},
        "check": {"method": "POST", "path": "/v1/check/paid", "price_usd": PRICE_PER_CALL_USD,
                   "payment": "x402-style: call without payment -> HTTP 402 + accepts[] offer; retry with X-PAYMENT header",
                   "accepts": "see payment_offer in the 402 response",
                   "charge_policy": "No charge on failure or empty result. Wrong 'buy' verdict on a documented scam: full $1 refund (the fee paid)."},
    },
    "input_schema": {
        "title": "string (required)", "price": "number (required)", "currency": "string, default CAD",
        "market_price": "number, optional — service reference table used if omitted",
        "description": "string, optional", "location": "string, optional",
        "seller": {"account_age_days": "number", "ratings_count": "number", "ratings_avg": "number"},
        "offers_pickup": "boolean, optional", "url": "string, optional",
    },
    "output_fields": ["verdict (buy|caution|skip)", "price_fair", "fair_price_estimate", "discount_pct",
                      "scam_risk (0-100)", "confidence (0-1)", "reasons[]", "recommended_next_step"],
}

class Handler(BaseHTTPRequestHandler):
    def _send(self, code, payload, extra_headers=None):
        data = json.dumps(payload, indent=2).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _send_text(self, code, text):
        data = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/":
            manifest = dict(MANIFEST)
            manifest["payment_offer"] = payment_offer()
            self._send(200, manifest)
        elif self.path == "/health":
            self._send(200, {"status": "ok", "version": VERSION})
        elif self.path == "/openapi.json":
            spec = load_openapi_spec()
            if spec is None:
                self._send(404, {"error": "not_found"})
            else:
                self._send(200, spec)
        elif self.path == "/.well-known/x402":
            self._send(200, wellknown_manifest())
        elif self.path == "/.well-known/402index-verify.txt":
            content = load_402index_verify()
            if content is None:
                self._send(404, {"error": "not_found"})
            else:
                self._send_text(200, content)
        elif self.path == "/llms.txt":
            self._send_text(200, LLMS_TXT)
        elif self.path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/v1/check/paid":
            # Catalogue probes (e.g. x402dash) call the paid route with a bare
            # GET and expect the payment challenge, not a 404.
            self._send_payment_challenge()
        else:
            self._send(404, {"error": "not_found"})

    def _handle_mcp(self):
        if MARKETPLACE_SECRET and self.headers.get("x-agenticmarket-secret") != MARKETPLACE_SECRET:
            self._send(401, {"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32001, "message": "invalid marketplace secret"}})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            msg = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700, "message": "parse error"}})
            return
        method, mid = msg.get("method"), msg.get("id")
        if method == "initialize":
            out = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                   "serverInfo": {"name": "agent-deal-checker", "version": VERSION}}
        elif method == "tools/list":
            out = {"tools": [MCP_TOOL]}
        elif method == "tools/call":
            params = msg.get("params") or {}
            if params.get("name") != "check_deal":
                self._send(200, {"jsonrpc": "2.0", "id": mid,
                                 "error": {"code": -32602, "message": "unknown tool"}})
                return
            try:
                result = check_listing(params.get("arguments") or {})
            except ValueError as e:
                out = {"isError": True, "content": [{"type": "text", "text": str(e)}]}
                self._send(200, {"jsonrpc": "2.0", "id": mid, "result": out})
                return
            out = {"content": [{"type": "text", "text": json.dumps(result, indent=2)}],
                   "structuredContent": result}
        elif mid is None:
            self._send(202, {})
            return
        else:
            self._send(200, {"jsonrpc": "2.0", "id": mid,
                             "error": {"code": -32601, "message": "method not found"}})
            return
        self._send(200, {"jsonrpc": "2.0", "id": mid, "result": out})

    def _send_payment_challenge(self, error_detail=None):
        # Dual-compatible challenge: x402Version 2 at the top level with a
        # v2 entry (CAIP-2 network, `amount`) first, and the original v1
        # entry (network "base", `maxAmountRequired`) second, so both v2
        # clients/catalogues (x402scan) and v1 clients (PayAPI) find an
        # offer they understand — same $1 USDC on Base, same payTo/asset.
        # The x402 v2 spec also carries the challenge in the PAYMENT-REQUIRED
        # header (base64-encoded JSON); catalogue probes such as x402scan
        # read the header, so send both the header and the JSON body.
        # Both the header challenge and the body carry the bazaar discovery
        # extension (v0.5.0). When a payment attempt failed, error_detail
        # replaces the body's "error" value with the failure reason; the
        # unpaid challenge is otherwise unchanged from v0.4.3.
        resource = {
            "url": PUBLIC_BASE_URL + "/v1/check/paid",
            "description": "One deal check: price fairness + scam risk verdict",
            "mimeType": "application/json",
        }
        # The v2 header carries ONLY the v2 entry: x402scan validates every
        # accepts entry in the header against the Coinbase v2 schema, and the
        # v1 entry (network "base", maxAmountRequired, no amount) fails it.
        # The body keeps both entries, so v1 clients (PayAPI) still find
        # their offer in the body exactly as before.
        header_challenge = {
            "x402Version": 2,
            "error": "payment_required",
            "resource": resource,
            "accepts": [payment_offer_v2()],
            "extensions": bazaar_extension(),
        }
        header_value = base64.b64encode(
            json.dumps(header_challenge).encode()).decode()
        body = {
            "x402Version": 2,
            "error": error_detail or "payment_required",
            "resource": resource,
            "accepts": [payment_offer_v2(), payment_offer()],
            "extensions": bazaar_extension(),
        }
        body.update({
            "price_usd": PRICE_PER_CALL_USD,
            "currency": "USDC",
            "protocol": "x402-style" + ("" if PAY_TO else " (seller wallet not configured yet — see GO_LIVE.md)"),
            "instructions": "Pay $1 USDC to the payTo address in accepts[] and retry this request with an X-PAYMENT header containing the payment proof.",
            "first_check_free": True,
        })
        self._send(402, body, extra_headers={"PAYMENT-REQUIRED": header_value})

    def do_POST(self):
        if self.path == "/mcp":
            self._handle_mcp()
            return
        if self.path not in ("/v1/check", "/v1/check/paid"):
            self._send(404, {"error": "not_found"})
            return
        # Paid route accepts both payment headers: PAYMENT-SIGNATURE (x402
        # v2) and X-PAYMENT (x402 v1). Either one triggers real settlement.
        payment_header = None
        if self.path == "/v1/check/paid":
            payment_header = self.headers.get("PAYMENT-SIGNATURE") \
                or self.headers.get("X-PAYMENT")

        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            # A probe POST without a valid body still gets the challenge on
            # the paid route (x402dash-style verification); the demo route
            # keeps the plain 400.
            if self.path == "/v1/check/paid" and not payment_header:
                self._send_payment_challenge()
            else:
                self._send(400, {"error": "invalid_json"})
            return

        if self.path == "/v1/check/paid" and not payment_header:
            self._send_payment_challenge()
            return

        # Compute the verdict before any money moves, so a malformed
        # request is rejected (400) without ever being charged.
        try:
            result = check_listing(body)
        except ValueError as e:
            self._send(400, {"error": str(e)})
            return
        result["price_charged_usd"] = 0 if self.path == "/v1/check" else PRICE_PER_CALL_USD
        if self.path == "/v1/check":
            result["demo"] = True
        result["latency_target_ms"] = 2000

        # Real x402 settlement: verify + settle through the facilitator,
        # and serve the verdict only after settlement succeeds. Any failure
        # answers 402 with the challenge and an error detail — never a free
        # verdict on a failed payment.
        receipt_headers = None
        if self.path == "/v1/check/paid":
            receipt_headers, error_detail = process_payment(payment_header)
            if receipt_headers is None:
                self._send_payment_challenge(error_detail)
                return
        self._send(200, result, extra_headers=receipt_headers)

if __name__ == "__main__":
    # Hosts (Render/Railway) inject PORT and need a public bind; local runs
    # stay on localhost by default.
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PORT", "8787"))
    host = os.environ.get("HOST", "127.0.0.1")
    HTTPServer((host, port), Handler).serve_forever()
