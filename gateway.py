"""
gateway.py
==========
Business-wide API gateway. Single entry point for all clients (Scout, future tools).
Routes requests to the appropriate backend system and translates contracts.

Runs on port 5001 (what Scout expects).
Agentic system runs on port 5002 (configure via AGENTIC_BASE env var).

Usage:
    python gateway.py

Environment variables:
    GATEWAY_PORT     Port to run on (default: 5001)
    AGENTIC_BASE     Agentic system base URL (default: http://localhost:5002)
    GATEWAY_API_KEY  Optional API key clients must send in X-API-Key header
"""

import os
import logging
import requests
from datetime import datetime, timezone
from flask import Flask, request, jsonify
from functools import wraps

# ── Config ────────────────────────────────────────────────────────────────────

GATEWAY_PORT  = int(os.environ.get('GATEWAY_PORT',  5001))
AGENTIC_BASE  = os.environ.get('AGENTIC_BASE',  'http://localhost:5002')
GATEWAY_KEY   = os.environ.get('GATEWAY_API_KEY', '')   # blank = no auth required

# ── Logging ───────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s  %(levelname)-8s  %(message)s',
    datefmt='%H:%M:%S',
)
log = logging.getLogger('gateway')

# ── App ───────────────────────────────────────────────────────────────────────

app = Flask(__name__)

# ── Auth middleware ───────────────────────────────────────────────────────────

def require_key(f):
    """Optional API key check. Skipped if GATEWAY_API_KEY is not set."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if GATEWAY_KEY:
            supplied = request.headers.get('X-API-Key', '')
            if supplied != GATEWAY_KEY:
                return jsonify({'error': 'Unauthorised'}), 401
        return f(*args, **kwargs)
    return decorated

# ── Activity log (foundation for vCFO/vCEO monitoring) ───────────────────────

activity_log = []   # In-memory for now. Replace with DB write when ready.

def log_activity(source, action, detail=None):
    entry = {
        'ts':     datetime.now(timezone.utc).isoformat(),
        'source': source,
        'action': action,
        'detail': detail,
    }
    activity_log.append(entry)
    log.info(f"[{source}] {action}" + (f" — {detail}" if detail else ""))

# ── Helpers ───────────────────────────────────────────────────────────────────

def agentic(method, path, **kwargs):
    """Make a request to the agentic system. Returns (response_dict, status_code)."""
    url = f"{AGENTIC_BASE}{path}"
    try:
        r = requests.request(method, url, timeout=60, **kwargs)
        return r.json(), r.status_code
    except requests.exceptions.ConnectionError:
        log.error(f"Agentic system unreachable at {AGENTIC_BASE}")
        return {'error': 'Agentic system unavailable'}, 503
    except requests.exceptions.Timeout:
        log.error(f"Agentic system timed out: {path}")
        return {'error': 'Agentic system timed out'}, 504
    except Exception as e:
        log.error(f"Agentic system error: {e}")
        return {'error': str(e)}, 500


def _map_to_scout(final_output):
    """
    Translate pipeline final_output to Scout's expected flat field shape.

    Pipeline produces nested context keys:
      - profile_structured: { name, role, company, isFounder, isB2bService, ... }
      - signals: { structural: [...], immediate: [...] }
      - classification: { type, reason, leaderNiche }
      - enrichment: { rag, priority, icpScore, action, thoughtBait, lever, ... }

    Scout expects flat fields directly on result:
      rag, priority, icpScore, action, actionReason, type, painSignal,
      painUrgency, isFounder, isB2bService, leaderOfIcp, leaderNiche,
      lever, positioningProblem, keySignal, isCompetitor, thoughtBait, enrichedAt
    """
    if not isinstance(final_output, dict):
        return None

    now = datetime.now(timezone.utc).isoformat()

    # The enrichment key contains Scout-compatible fields directly
    enrichment = final_output.get('enrichment', {})

    # Fallback sources for when enrichment step partially failed
    classification = final_output.get('classification', {})
    if isinstance(classification, dict) and 'classification' in classification:
        classification = classification['classification']

    signals = final_output.get('signals', {})
    structural = signals.get('structural', [])
    immediate  = signals.get('immediate', [])

    profile_structured = final_output.get('profile_structured', {})

    # Build Scout result — enrichment fields take priority, fallbacks fill gaps
    result = {
        'type':               enrichment.get('type') or classification.get('type', 'UNKNOWN'),
        'rag':                enrichment.get('rag', 'RED'),
        'priority':           enrichment.get('priority', 0),
        'icpScore':           enrichment.get('icpScore'),
        'painSignal':         enrichment.get('painSignal') or (structural[0]['description'] if structural else None),
        'painUrgency':        enrichment.get('painUrgency', 'NONE'),
        'isFounder':          enrichment.get('isFounder') or profile_structured.get('isFounder', False),
        'isB2bService':       enrichment.get('isB2bService') or profile_structured.get('isB2bService', False),
        'leaderOfIcp':        enrichment.get('leaderOfIcp', False),
        'leaderNiche':        enrichment.get('leaderNiche') or classification.get('leaderNiche', ''),
        'lever':              enrichment.get('lever', ''),
        'positioningProblem': enrichment.get('positioningProblem', ''),
        'keySignal':          enrichment.get('keySignal') or (structural[0]['evidence'] if structural else ''),
        'action':             enrichment.get('action', 'WATCH'),
        'actionReason':       enrichment.get('actionReason', ''),
        'isCompetitor':       enrichment.get('isCompetitor', False),
        'thoughtBait':        enrichment.get('thoughtBait', ''),
        'enrichedAt':         enrichment.get('enrichedAt') or now,
    }

    log.info(f"Mapped result: type={result['type']} rag={result['rag']} action={result['action']}")
    return result


# ── Health ────────────────────────────────────────────────────────────────────

@app.route('/health', methods=['GET'])
def health():
    """Gateway health. Also checks agentic system reachability."""
    agentic_data, agentic_status = agentic('GET', '/health')
    return jsonify({
        'gateway': 'ok',
        'agentic': agentic_data.get('status', 'unknown') if agentic_status == 200 else 'unavailable',
    })

# ── Enrichment ────────────────────────────────────────────────────────────────

@app.route('/enrich/batch', methods=['POST'])
@require_key
def enrich_batch():
    data = request.json or {}
    profiles = data.get('profiles', [])

    if not profiles:
        return jsonify({'error': 'No profiles supplied'}), 400

    log_activity('scout', 'enrich_batch', f"{len(profiles)} profiles")

    jobs = []
    for profile in profiles:
        payload = {'profiles': [profile]}
        result, status = agentic('POST', '/jobs/enrich', json=payload)

        if status == 200 and 'job_id' in result:
            jobs.append({
                'url':    profile.get('url', ''),
                'job_id': result['job_id'],
            })
            log_activity('gateway', 'job_created', result['job_id'])
        else:
            log.warning(f"Failed to create job for {profile.get('url')}: {result}")

    return jsonify({'jobs': jobs})


@app.route('/enrich', methods=['POST'])
@require_key
def enrich_single():
    data = request.json or {}
    profile = data.get('profile', {})

    if not profile:
        return jsonify({'error': 'No profile supplied'}), 400

    log_activity('scout', 'enrich_single', profile.get('url'))

    payload  = {'profiles': [profile]}
    result, status = agentic('POST', '/jobs/enrich', json=payload)

    if status != 200:
        return jsonify(result), status

    return jsonify({
        'job_id': result.get('job_id'),
        'status': result.get('status'),
    })

# ── Job status ────────────────────────────────────────────────────────────────

@app.route('/status/<job_id>', methods=['GET'])
@require_key
def job_status(job_id):
    result, status = agentic('GET', f'/jobs/{job_id}')

    if status == 404:
        return jsonify({'error': 'Job not found'}), 404

    if status != 200:
        return jsonify(result), status

    scout_status = _normalise_status(result.get('status', ''))

    # Unwrap pipeline output and map to Scout's flat field shape
    raw_result  = result.get('result')
    flat_result = None

    if isinstance(raw_result, list) and raw_result:
        for item in raw_result:
            if item.get('status') == 'success' and item.get('data'):
                inner = item['data']
                # Reviewer wraps output in { complete, final_output }
                final_output = inner.get('final_output', inner) if isinstance(inner, dict) else inner
                flat_result  = _map_to_scout(final_output)
                break
    elif isinstance(raw_result, dict):
        final_output = raw_result.get('final_output', raw_result)
        flat_result  = _map_to_scout(final_output)

    response = {
        'status': scout_status,
        'result': flat_result,
        'error':  result.get('error'),
    }

    log_activity('gateway', 'status_poll', f"{job_id} → {scout_status}")
    return jsonify(response)


def _normalise_status(raw):
    """Map agentic system status values to Scout's expected values."""
    mapping = {
        'pending':    'processing',
        'queued':     'processing',
        'running':    'processing',
        'processing': 'processing',
        'complete':   'complete',
        'completed':  'complete',
        'done':       'complete',
        'failed':     'failed',
        'error':      'failed',
    }
    return mapping.get(raw.lower(), 'processing')

# ── Leads ─────────────────────────────────────────────────────────────────────

@app.route('/leads', methods=['GET'])
@require_key
def get_leads():
    limit = request.args.get('limit', 50, type=int)
    log_activity('scout', 'get_leads', f"limit={limit}")
    return jsonify({'leads': [], 'total': 0, 'note': 'Lead store not yet wired'})


@app.route('/leads/<slug>/', methods=['GET'])
@require_key
def get_lead(slug):
    log_activity('scout', 'get_lead', slug)
    return jsonify({'found': False})


@app.route('/leads/<slug>/', methods=['PATCH'])
@require_key
def update_lead(slug):
    updates = request.json or {}
    log_activity('scout', 'update_lead', f"{slug} — {list(updates.keys())}")
    return jsonify({'updated': False, 'note': 'Lead store not yet wired'})

# ── Interactions ──────────────────────────────────────────────────────────────

@app.route('/interact', methods=['POST'])
@require_key
def log_interaction():
    data = request.json or {}
    log_activity('scout', 'interaction', f"{data.get('type')} on {data.get('url')}")
    return jsonify({'logged': True})

# ── Funnel ────────────────────────────────────────────────────────────────────

@app.route('/funnel', methods=['GET'])
def get_funnel():
    log_activity('scout', 'get_funnel')
    return jsonify({
        'CAPTURED':   0,
        'QUEUED':     0,
        'ENRICHED':   0,
        'ENGAGED':    0,
        'CONVERTING': 0,
    })

# ── Activity log (vCFO/vCEO foundation) ──────────────────────────────────────

@app.route('/activity', methods=['GET'])
def get_activity():
    limit  = request.args.get('limit', 100, type=int)
    source = request.args.get('source')
    entries = activity_log[-limit:]
    if source:
        entries = [e for e in entries if e['source'] == source]
    return jsonify({
        'entries': entries,
        'total':   len(activity_log),
    })

# ── Run ───────────────────────────────────────────────────────────────────────

if __name__ == '__main__':
    log.info(f"Gateway starting on port {GATEWAY_PORT}")
    log.info(f"Routing enrichment → {AGENTIC_BASE}")
    log.info(f"Auth: {'enabled' if GATEWAY_KEY else 'disabled (set GATEWAY_API_KEY to enable)'}")
    app.run(host='0.0.0.0', port=GATEWAY_PORT, debug=False)