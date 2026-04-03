# Built to Break Limits — API Gateway

Single entry point for all clients. Scout talks to the gateway. The gateway talks to whatever is behind it.

## Architecture

```
Scout (Chrome extension)
    │
    ▼
Gateway  :5001          ← this file
    │
    ├── /enrich/batch   → Agentic System :5002  POST /jobs/enrich
    ├── /status/{id}    → Agentic System :5002  GET  /jobs/{id}
    ├── /leads/*        → (stub, wire when centralising lead store)
    ├── /interact       → (stub, wire to interaction store)
    ├── /funnel         → (stub, derive from lead store)
    └── /activity       → in-memory log (vCFO/vCEO foundation)
```

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env
# Edit .env — set AGENTIC_BASE to your agentic system's port
python gateway.py
```

## Contract translation

| Scout expects | Gateway does | Agentic system gets |
|---|---|---|
| `POST /enrich/batch` `{profiles:[...]}` | fans out one job per profile | `POST /jobs/enrich` `{profiles:[profile]}` |
| `GET /status/{jobId}` | passes through, normalises status field | `GET /jobs/{jobId}` |
| status values: `processing\|complete\|failed` | maps any agentic status to Scout's three values | whatever your system returns |

## Adding a new backend system

1. Add a new route in gateway.py
2. Add a new `agentic()` call pointing to the new system's base URL
3. Scout (and any other client) never changes

## vCFO/vCEO monitoring foundation

Every request through the gateway writes to `activity_log`. 
Check `GET /activity` to see what's been happening.

When you're ready to add pattern detection:
- No Scout activity in 48h → trigger vCFO alert
- Batch submitted but no pipeline actions → flag for vCEO
- Wire `/activity` into your agentic system as a periodic context feed

## Ports

| Service | Port |
|---|---|
| Gateway | 5001 |
| Agentic system | 5002 (configure via AGENTIC_BASE) |

Scout's `ApiClient.BASE` stays pointed at `localhost:5001`. No changes needed in Scout.