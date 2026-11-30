# Agent Deal-Checker — prototype v0.1

Pre-purchase verification for AI agents. An agent sends a marketplace listing; the service returns a structured verdict (price fairness, scam risk, buy / caution / skip) it can act on programmatically.

Full product spec: [SPEC.md](SPEC.md) · Machine-readable API: [openapi.json](openapi.json)

## Run it

```bash
python3 server.py 8787   # no dependencies, Python 3 standard library only
```

## Try it

```bash
# Discovery (free) — what an agent reads before deciding to pay
curl http://127.0.0.1:8787/

# Demo check (free, watermarked)
curl -X POST http://127.0.0.1:8787/v1/check -H 'Content-Type: application/json' -d '{
  "title": "iPhone 17 Pro Max 256GB", "price": 1200, "currency": "CAD",
  "description": "Like new, pickup in Montreal", "offers_pickup": true,
  "seller": {"account_age_days": 900, "ratings_count": 42, "ratings_avg": 4.8}
}'

# Paid check without payment -> HTTP 402 + payment instructions (x402-style)
curl -X POST http://127.0.0.1:8787/v1/check/paid -H 'Content-Type: application/json' -d '{"title":"iPhone 17 Pro Max","price":1200}'

# Paid check with a (stub) payment header -> verdict, $1
curl -X POST http://127.0.0.1:8787/v1/check/paid -H 'Content-Type: application/json' -H 'X-PAYMENT: demo-proof' -d '{"title":"iPhone 17 Pro Max","price":1200}'
```

## Status

Prototype: heuristic verdicts, reference prices seeded from the 2026-11-30 Montreal resale scan, payment is a stub (402 flow, no real settlement). Roadmap in SPEC.md §8.
