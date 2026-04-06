from flask import Flask, render_template, jsonify, request
import requests
import time
import hashlib
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from rule_engine import analyze_financials
from ai_analysis import AIGovernanceAuditor
from stabilization import (
    determine_runway_tier, gate_action, get_or_create_window,
    record_category_trim, TIER_1, TIER_2, TIER_3
)
from governance_policy import GOVERNANCE_POLICY

app = Flask(__name__)
http_session = requests.Session()

# ─── v2.0.5: IN-MEMORY AUDIT LOG ───────────────────────────────────────
SESSION_AUDIT_LOG = []

# ─── v2.0.1: AUTHORITY SCORING CONSTANTS ────────────────────────────────
AUTHORITY_THRESHOLD = 0.75
AUTONOMOUS_CAP_PCT = 15

# ─── v2.1: POLICY & MEMORY LAYER ───────────────────────────────────────
GOVERNANCE_STATE = {}      # {company: {last_action_ts, last_action_signature, last_real_execution_ts, ...}}
COOL_DOWN_PERIOD = 60      # seconds (demo: 60s)

AI_CACHE = {}              # {cache_key: {timestamp: float, result: dict}}
AI_CACHE_TTL = 300         # seconds (5 minutes)

# ─── v1.0 STABILIZATION: Behavioral State ──────────────────────────────
WINDOW_TRACKER = {}        # {company: {window_start, actions: set, categories_trimmed}}
DIMINISHING_STATE = {}     # {company: {category: {last_trim_ts, burn_at_trim}}}

# ─── v3.0: LIVE AUTONOMOUS CONTROLLER ──────────────────────────────────
STABILITY_BACKOFF_PERIOD = 120  # seconds (demo: 120s, production: 3600)
EXECUTION_HEADER = "AutoWealth-AI"

# Portfolio configuration — includes base URL for POST
COMPANIES = {
    "Company X": "http://localhost:5001",
    "Company Y": "http://localhost:5002"
}


# ═══════════════════════════════════════════════════════════════════════
#  AUTHORITY SCORING (v2.1 — Continuous Stability)
# ═══════════════════════════════════════════════════════════════════════

def _generate_state_hash(audit_data):
    """
    Content-Addressed Cache Key (v2.1 integrity patch).
    Hashes budget, total_expense, burn_rate, runway into a short hex digest.
    """
    fingerprint = f"{audit_data.get('budget', 0)}:{audit_data.get('total_expense', 0)}:{audit_data.get('burn_rate', 0)}:{audit_data.get('runway', 0)}"
    return hashlib.md5(fingerprint.encode()).hexdigest()[:8]


def compute_authority_score(confidence, runway, utilization_pct):
    """
    Mathematical Authority Scoring (v2.1 — Continuous Stability).
    Formula: Authority_Score = (AI_Confidence × Stability_Factor) - Utilization_Penalty
    """
    if runway < 1.0:
        stability_factor = 0.0
    else:
        stability_factor = min(runway / 12.0, 1.0)

    if utilization_pct > 80:
        utilization_penalty = (utilization_pct - 80) / 100
    else:
        utilization_penalty = 0.0

    authority_score = (confidence * stability_factor) - utilization_penalty
    authority_score = round(max(0.0, min(1.0, authority_score)), 4)

    print(f"[AUTHORITY] conf={confidence:.2f} × stab={stability_factor:.4f} - util_pen={utilization_penalty:.4f} = {authority_score:.4f}")
    return authority_score, round(stability_factor, 4), utilization_penalty


def determine_governance_mode(runway, confidence, utilization_pct):
    """
    Conditional Autonomy Engine (v2.1 — Continuous Stability).
    Decision hierarchy: CRITICAL (runway<1) → AUTONOMOUS (score>0.75) → HUMAN_REVIEW
    """
    authority_score, stability_factor, utilization_penalty = compute_authority_score(
        confidence, runway, utilization_pct
    )

    base = {
        "authority_score": authority_score,
        "stability_factor": stability_factor,
        "utilization_penalty": round(utilization_penalty, 4)
    }

    if runway < 1.0:
        return {
            **base,
            "mode": "CRITICAL_ESCALATION",
            "icon": "🔴",
            "label": "CRITICAL ESCALATION",
            "message": f"Solvency crisis — runway < 1 month. Authority Score: {authority_score:.2f}. Auto-execution BLOCKED.",
            "auto_execute": False
        }
    elif authority_score > AUTHORITY_THRESHOLD:
        return {
            **base,
            "mode": "AUTONOMOUS_EXECUTION",
            "icon": "🟢",
            "label": "AUTONOMOUS EXECUTION",
            "message": f"Authority Score: {authority_score:.2f} (threshold: {AUTHORITY_THRESHOLD}). Sufficient for autonomous action.",
            "auto_execute": True
        }
    else:
        return {
            **base,
            "mode": "HUMAN_REVIEW",
            "icon": "🟡",
            "label": "HUMAN REVIEW REQUIRED",
            "message": f"Authority Score: {authority_score:.2f} (below {AUTHORITY_THRESHOLD}). Stability: {stability_factor:.2f}, Confidence: {confidence:.0%}. Human approval required.",
            "auto_execute": False
        }


# ═══════════════════════════════════════════════════════════════════════
#  GOVERNANCE MEMORY (v2.1 — Signature-Based Cooldown + v3.0 Backoff)
# ═══════════════════════════════════════════════════════════════════════

def _action_signature(action):
    """Generate a signature string for an action."""
    if not action:
        return "none"
    return f"{action.get('type', 'unknown')}:{action.get('target_category', 'none')}"


def _check_stability_backoff(company, governance):
    """
    Stability Backoff — Death Spiral Prevention (v3.0).

    After a REAL execution (POST to company API), the system enters
    monitor-only mode for STABILITY_BACKOFF_PERIOD. This prevents
    the AI from cutting → re-analyzing → cutting again in a loop.

    Returns:
        tuple: (modified_governance, is_backed_off)
    """
    if governance["mode"] != "AUTONOMOUS_EXECUTION":
        return governance, False

    state = GOVERNANCE_STATE.get(company)
    if not state:
        return governance, False

    last_real_ts = state.get("last_real_execution_ts", 0)
    if last_real_ts == 0:
        return governance, False

    elapsed = time.time() - last_real_ts

    if elapsed < STABILITY_BACKOFF_PERIOD:
        remaining = int(STABILITY_BACKOFF_PERIOD - elapsed)
        remaining_mins = remaining // 60
        remaining_secs = remaining % 60
        time_str = f"{remaining_mins}m {remaining_secs}s" if remaining_mins > 0 else f"{remaining_secs}s"

        print(f"[BACKOFF] {company}: Real execution {int(elapsed)}s ago. Stability backoff active ({time_str} remaining).")
        governance = dict(governance)
        governance["mode"] = "MONITOR_ONLY"
        governance["icon"] = "🛡️"
        governance["label"] = "STABILITY BACKOFF"
        governance["message"] = f"Monitor-only mode — real execution occurred {int(elapsed)}s ago. Next action allowed in {time_str}."
        governance["auto_execute"] = False
        governance["backoff_active"] = True
        governance["backoff_remaining"] = remaining
        return governance, True

    return governance, False


def _check_cooldown(company, governance, current_action=None):
    """
    Governance Memory — Signature-Based Loop Protection (v2.1 integrity patch).
    Only blocks if within COOL_DOWN_PERIOD AND same action signature.
    """
    if governance["mode"] != "AUTONOMOUS_EXECUTION":
        return governance, False

    state = GOVERNANCE_STATE.get(company)
    if not state:
        return governance, False

    last_ts = state.get("last_action_ts", 0)
    elapsed = time.time() - last_ts

    if elapsed < COOL_DOWN_PERIOD:
        current_sig = _action_signature(current_action) if current_action else "unknown"
        last_sig = state.get("last_action_signature", "")

        if current_sig == last_sig:
            remaining = int(COOL_DOWN_PERIOD - elapsed)
            print(f"[COOLDOWN] {company}: Identical action '{current_sig}' blocked ({elapsed:.0f}s ago, {remaining}s remaining).")
            governance = dict(governance)
            governance["mode"] = "HUMAN_REVIEW"
            governance["icon"] = "🟡"
            governance["label"] = "COOLDOWN ACTIVE"
            governance["message"] = f"Identical action blocked (Cooldown: '{current_sig}' executed {int(elapsed)}s ago). {remaining}s remaining."
            governance["auto_execute"] = False
            governance["cooldown_active"] = True
            governance["cooldown_remaining"] = remaining
            return governance, True
        else:
            print(f"[COOLDOWN] {company}: Different action '{current_sig}' vs last '{last_sig}' — ALLOWED within cooldown.")

    return governance, False


def _record_action(company, action=None, is_real_execution=False):
    """Record an autonomous action with its signature and real-execution flag (v3.0)."""
    now = time.time()
    sig = _action_signature(action)
    state = GOVERNANCE_STATE.get(company, {"last_action_ts": 0, "action_count_24h": 0})
    state["last_action_ts"] = now
    state["last_action_signature"] = sig
    state["action_count_24h"] = state.get("action_count_24h", 0) + 1
    if is_real_execution:
        state["last_real_execution_ts"] = now
    GOVERNANCE_STATE[company] = state
    tag = "REAL" if is_real_execution else "SIM"
    print(f"[MEMORY] {company}: [{tag}] Action '{sig}' recorded. Total 24h: {state['action_count_24h']}")


# ═══════════════════════════════════════════════════════════════════════
#  v3.0: THE HAND — Real API Execution
# ═══════════════════════════════════════════════════════════════════════

def execute_real_action(company_name, company_base_url, action, audit_data, etag=None):
    """
    Execute a REAL action against the Company API (v3.0 — The Hand).

    Sends a POST request to /update with the computed reduction.
    Invalidates AI cache afterward to force fresh analysis on next heartbeat.

    Args:
        company_name: Display name for logging
        company_base_url: Base URL (e.g., http://localhost:5001)
        action: AI recommended action dict
        audit_data: Current audit data with categories
        etag: ETag from the GET request (v3.2 — Optimistic Concurrency Control)

    Returns:
        dict: execution result with success flag, old/new values, savings
    """
    action_type = action.get("type", "")
    target_cat = action.get("target_category")
    pct = action.get("percentage") or 0

    # Enforce autonomous cap
    if pct > AUTONOMOUS_CAP_PCT:
        print(f"[SAFETY] Capped autonomous action at {AUTONOMOUS_CAP_PCT}% (requested {pct}%).")
        pct = AUTONOMOUS_CAP_PCT

    if action_type != "reduce_category_expense" or not target_cat or pct <= 0:
        print(f"[EXEC] Skipping non-reduction action: {action_type}")
        return {"success": False, "reason": f"Action type '{action_type}' not executable"}

    categories = audit_data.get("categories", {})
    old_value = categories.get(target_cat, 0)
    savings = old_value * (pct / 100)
    change = -savings  # Negative = reduction

    if savings <= 0:
        return {"success": False, "reason": f"No savings to execute (category '{target_cat}' = {old_value})"}

    # ── THE POST REQUEST ──
    payload = {
        "category_update": {
            "name": target_cat,
            "change": round(change, 2)
        }
    }

    headers = {"X-Execution-Source": EXECUTION_HEADER}
    if etag:
        headers["If-Match"] = etag

    try:
        print(f"\n🚀 [EXEC] EXECUTING REAL ACTION (Source: {EXECUTION_HEADER})")
        print(f"   Company:  {company_name}")
        print(f"   Target:   {target_cat}")
        print(f"   Reduction: {pct}% (${savings:,.2f})")
        print(f"   Payload:  {payload}")
        print(f"   If-Match: {etag}")

        response = http_session.post(
            f"{company_base_url}/update",
            json=payload,
            headers=headers,
            timeout=10
        )
        
        # v3.2: Handle 412 Concurrency Conflict
        if response.status_code == 412:
            print(f"   Result:   ⚠️ CONCURRENCY CONFLICT (412) — Ledger changed by another user. Aborting.")
            return {"success": False, "reason": "Ledger mismatch (412) — data changed since read"}

        response.raise_for_status()
        result = response.json()

        new_value = round(old_value - savings, 2)
        print(f"   Result:   ✅ SUCCESS — {target_cat}: ${old_value:,.2f} → ${new_value:,.2f}")

        # ── INVALIDATE CACHE ──
        keys_to_remove = [k for k in AI_CACHE if k.startswith(company_name)]
        for k in keys_to_remove:
            del AI_CACHE[k]
        print(f"   Cache:    Invalidated {len(keys_to_remove)} entries for {company_name}")

        return {
            "success": True,
            "category": target_cat,
            "old_value": old_value,
            "new_value": new_value,
            "savings": round(savings, 2),
            "percentage": pct,
            "api_response": result.get("status", "unknown")
        }

    except Exception as e:
        print(f"   Result:   ❌ FAILED — {str(e)}")
        return {"success": False, "reason": str(e)}


# ═══════════════════════════════════════════════════════════════════════
#  SIMULATION (v2.0.1 — kept for projections)
# ═══════════════════════════════════════════════════════════════════════

def simulate_action(audit_data, action, governance_mode):
    """Server-side simulation of a governance action. Does NOT persist changes."""
    before = {
        "budget": audit_data["budget"],
        "total_expense": audit_data["total_expense"],
        "burn_rate": audit_data["burn_rate"],
        "runway": audit_data["runway"],
        "utilization_percent": audit_data["utilization_percent"]
    }

    categories = dict(audit_data.get("categories", {}))
    budget = audit_data["budget"]

    action_type = action.get("type", "")
    target_cat = action.get("target_category")
    pct = action.get("percentage") or 0

    capped = False
    if governance_mode == "AUTONOMOUS_EXECUTION" and pct > AUTONOMOUS_CAP_PCT:
        pct = AUTONOMOUS_CAP_PCT
        capped = True

    savings = 0
    if action_type == "reduce_category_expense" and target_cat and pct > 0:
        cat_spend = categories.get(target_cat, 0)
        savings = cat_spend * (pct / 100)
        categories[target_cat] = cat_spend - savings
    elif action_type in ("freeze_hiring", "optimize_operational_cost", "increase_revenue_focus"):
        total = sum(categories.values())
        savings = total * 0.05

    new_total = sum(categories.values())
    new_burn = new_total
    new_runway = (budget / new_burn) if new_burn > 0 else 99.9
    new_util = (new_total / budget * 100) if budget > 0 else 0

    after = {
        "budget": budget,
        "total_expense": round(new_total, 2),
        "burn_rate": round(new_burn, 2),
        "runway": round(new_runway, 2),
        "utilization_percent": f"{int(new_util)}%",
        "savings": round(savings, 2),
        "capped": capped,
        "executed_percentage": pct
    }

    return {"before": before, "after": after}


# ═══════════════════════════════════════════════════════════════════════
#  AUDIT LOGGING
# ═══════════════════════════════════════════════════════════════════════

def _log_audit(company, governance, confidence, action_type, outcome, execution_result=None):
    """Append a governance decision to the in-memory audit log."""
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "company": company,
        "mode": governance.get("mode", "UNKNOWN"),
        "authority_score": governance.get("authority_score", 0.0),
        "confidence": confidence,
        "action": action_type,
        "outcome": outcome,
        "cached": governance.get("cached", False)
    }
    if execution_result:
        entry["execution"] = execution_result
    SESSION_AUDIT_LOG.append(entry)


# ═══════════════════════════════════════════════════════════════════════
#  ROUTES
# ═══════════════════════════════════════════════════════════════════════

@app.route('/')
def dashboard():
    return render_template('dashboard.html', results=None)


def _run_analysis():
    """Core analysis logic shared by /analyze (HTML) and /api/analyze (JSON)."""
    results = {}
    auditor = AIGovernanceAuditor()

    def process_company(name, base_url):
        """Process a single company — full pipeline (v3.0)."""
        try:
            # 1. Fetch Data
            response = http_session.get(f"{base_url}/financials", timeout=5)
            response.raise_for_status()
            data = response.json()
            etag = response.headers.get("ETag") # v3.2: Capture ETag for concurrency control

            # 2. Rule Engine (deterministic — always fresh)
            audit = analyze_financials(data)
            audit['company_name'] = data.get('company_name', name)

            # 3. AI Analysis — Content-Addressed Cache
            state_hash = _generate_state_hash(audit)
            cache_key = f"{name}_{state_hash}"
            cache_hit = False
            cache_age = 0
            cached_entry = AI_CACHE.get(cache_key)

            if cached_entry and (time.time() - cached_entry["timestamp"]) < AI_CACHE_TTL:
                ai_insight = cached_entry["result"]
                cache_age = int(time.time() - cached_entry["timestamp"])
                cache_hit = True
                print(f"[CACHE] HIT for {name} (hash={state_hash}, age={cache_age}s)")
            else:
                ai_insight = auditor.analyze_governance(audit)
                AI_CACHE[cache_key] = {
                    "timestamp": time.time(),
                    "result": ai_insight
                }
                print(f"[CACHE] MISS for {name} (hash={state_hash}) — fresh AI analysis stored")

            # 4. Authority Scoring (v2.1 continuous)
            runway = audit.get("runway", 99)
            confidence = ai_insight.get("confidence_score", 0.0)
            utilization_raw = audit.get("utilization_percent", "0%")
            try:
                util_value = float(str(utilization_raw).replace('%', ''))
            except (TypeError, ValueError):
                util_value = 0.0

            governance = determine_governance_mode(runway, confidence, util_value)

            # 4b. STABILIZATION GATE (v1.0 — deterministic tier-based gating)
            current_action = ai_insight.get("recommended_action", {})
            runway_tier = determine_runway_tier(runway)

            # Get or create governance window for this company
            window_id, window_actions, categories_trimmed, is_new_window = \
                get_or_create_window(name, WINDOW_TRACKER)

            # Ensure per-company diminishing-return state exists
            if name not in DIMINISHING_STATE:
                DIMINISHING_STATE[name] = {}

            # Run the master gate
            gated_action, gate_result = gate_action(
                action=current_action,
                audit_data=audit,
                company=name,
                tier=runway_tier,
                window_id=window_id,
                window_actions=window_actions,
                categories_trimmed=categories_trimmed,
                company_dim_state=DIMINISHING_STATE[name],
                window_tracker=WINDOW_TRACKER,
            )

            # Apply gated action back to AI insight
            ai_insight["recommended_action"] = gated_action

            # If gate blocked and tier is TIER_1, override governance to MONITOR_ONLY
            if gate_result["blocked"] and runway_tier == TIER_1:
                governance = dict(governance)
                governance["mode"] = "MONITOR_ONLY"
                governance["icon"] = "🟢"
                governance["label"] = "HEALTHY — MONITOR ONLY"
                governance["message"] = (
                    f"Runway {runway:.1f}mo (TIER 1 ≥ {GOVERNANCE_POLICY['runway_tier_thresholds']['tier1_min']}mo). "
                    f"No cost actions needed. Monitoring only."
                )
                governance["auto_execute"] = False
            elif gate_result["blocked"]:
                # Other blocked reasons — downgrade to HUMAN_REVIEW
                governance = dict(governance)
                governance["mode"] = "HUMAN_REVIEW"
                governance["icon"] = "🟡"
                governance["label"] = "STABILIZATION HOLD"
                governance["message"] = f"Action blocked: {'; '.join(gate_result['reasons'])}"
                governance["auto_execute"] = False

            # Tag tier and gate info for UI/audit
            governance["runway_tier"] = runway_tier
            governance["gate_blocked"] = gate_result["blocked"]
            governance["gate_reasons"] = gate_result["reasons"]
            governance["gate_caps"] = gate_result["caps_applied"]

            # 5. Stability Backoff Check (v3.0 — BEFORE cooldown)
            governance, is_backed_off = _check_stability_backoff(name, governance)

            # 6. Cooldown Check (v2.1 — signature-based)
            if not is_backed_off:
                governance, is_cooled = _check_cooldown(name, governance, gated_action)

            # 7. Tag cache status for UI
            governance["cached"] = cache_hit
            governance["cache_age"] = cache_age if cache_hit else 0

            # 8. Execute if autonomous
            projected = None
            execution_result = None

            if governance["auto_execute"]:
                action = ai_insight.get("recommended_action", {})

                # 8-GUARD: Skip execution for no_action (v1.0 stabilization safety)
                if action.get("type") == "no_action":
                    print(f"[EXECUTION GUARD] {name}: Monitoring Only – No execution required")
                    governance["execution_status"] = "🟢 MONITORING"
                    governance["execution_detail"] = "Monitoring Only – No execution required"
                else:
                    # 8a. Simulate (projections for UI)
                    projected = simulate_action(audit, action, governance["mode"])

                    # 8b. REAL EXECUTION (v3.0 — The Hand)
                    execution_result = execute_real_action(name, base_url, action, audit, etag=etag)

                    if execution_result.get("success"):
                        # 8c. Record with real-execution flag (triggers stability backoff)
                        _record_action(name, action, is_real_execution=True)
                        # 8d. Record category trim for diminishing-return tracking (v1.0)
                        if action.get("target_category") and name in DIMINISHING_STATE:
                            record_category_trim(
                                action["target_category"],
                                DIMINISHING_STATE[name],
                                audit.get("burn_rate", 0)
                            )
                        governance["execution_status"] = "✅ EXECUTED"
                        governance["execution_detail"] = f"POST /update → {execution_result['category']}: ${execution_result['old_value']:,.0f} → ${execution_result['new_value']:,.0f}"
                    else:
                        _record_action(name, action, is_real_execution=False)
                        governance["execution_status"] = "❌ FAILED"
                        governance["execution_detail"] = execution_result.get("reason", "Unknown error")
            else:
                # Not autonomous — no execution
                governance["execution_status"] = None

            # 9. Audit log
            action_type = ai_insight.get("recommended_action", {}).get("type", "none")
            if governance["auto_execute"]:
                outcome = "executed" if execution_result and execution_result.get("success") else "execution_failed"
            elif governance.get("backoff_active"):
                outcome = "backoff_blocked"
            elif governance.get("cooldown_active"):
                outcome = "cooldown_blocked"
            elif governance["mode"] == "CRITICAL_ESCALATION":
                outcome = "escalated"
            else:
                outcome = "review_required"

            _log_audit(name, governance, confidence, action_type, outcome, execution_result)

            return name, {
                "audit": audit,
                "ai": ai_insight,
                "governance": governance,
                "projected": projected,
                "execution": execution_result
            }

        except Exception as e:
            fallback_gov = {"mode": "CRITICAL_ESCALATION", "authority_score": 0.0, "stability_factor": 0.0,
                           "utilization_penalty": 0.0, "cached": False, "cache_age": 0, "execution_status": None}
            _log_audit(name, fallback_gov, 0.0, "none", f"error: {str(e)[:80]}")
            return name, {
                "audit": {"company_name": name, "risk_flag": "OFFLINE", "budget": 0, "total_expense": 0,
                         "burn_rate": 0, "runway": 0, "utilization_percent": "0%", "categories": {}},
                "ai": {"risk_level": "N/A", "confidence_score": 0.0,
                       "recommended_action": {"type": "MANUAL_REVIEW", "target_category": None,
                                             "percentage": None, "reason": f"Connection failed: {str(e)}"},
                       "financial_health_summary": "Check API status."},
                "governance": {"mode": "CRITICAL_ESCALATION", "icon": "🔴", "label": "OFFLINE",
                              "message": f"Cannot reach {name} API.", "auto_execute": False,
                              "authority_score": 0.0, "stability_factor": 0.0, "utilization_penalty": 0.0,
                              "cached": False, "cache_age": 0, "execution_status": None},
                "projected": None,
                "execution": None
            }

    with ThreadPoolExecutor(max_workers=len(COMPANIES)) as executor:
        futures = {executor.submit(process_company, name, url): name for name, url in COMPANIES.items()}
        for future in as_completed(futures):
            name, result = future.result()
            results[name] = result

    return results


@app.route('/analyze')
def analyze():
    """HTML endpoint — full page render."""
    results = _run_analysis()
    return render_template('dashboard.html', results=results)


@app.route('/api/analyze')
def api_analyze():
    """JSON endpoint — for heartbeat polling (v3.0)."""
    results = _run_analysis()

    # Serialize for JSON (flatten Jinja-specific formatting)
    serialized = {}
    for company, data in results.items():
        audit = data["audit"]
        ai = data["ai"]
        gov = data["governance"]
        proj = data.get("projected")
        exe = data.get("execution")

        serialized[company] = {
            "audit": {
                "company_name": audit.get("company_name", company),
                "risk_flag": audit.get("risk_flag", "UNKNOWN"),
                "budget": audit.get("budget", 0),
                "total_expense": audit.get("total_expense", 0),
                "burn_rate": audit.get("burn_rate", 0),
                "utilization_percent": str(audit.get("utilization_percent", "0%")),
                "runway": audit.get("runway", 0),
            },
            "ai": {
                "risk_level": ai.get("risk_level", "N/A"),
                "confidence_score": ai.get("confidence_score", 0),
                "recommended_action": ai.get("recommended_action", {}),
                "financial_health_summary": ai.get("financial_health_summary", ""),
            },
            "governance": {
                "mode": gov.get("mode", "UNKNOWN"),
                "icon": gov.get("icon", "❓"),
                "label": gov.get("label", "UNKNOWN"),
                "message": gov.get("message", ""),
                "auto_execute": gov.get("auto_execute", False),
                "authority_score": gov.get("authority_score", 0),
                "stability_factor": gov.get("stability_factor", 0),
                "utilization_penalty": gov.get("utilization_penalty", 0),
                "cached": gov.get("cached", False),
                "cache_age": gov.get("cache_age", 0),
                "backoff_active": gov.get("backoff_active", False),
                "backoff_remaining": gov.get("backoff_remaining", 0),
                "cooldown_active": gov.get("cooldown_active", False),
                "cooldown_remaining": gov.get("cooldown_remaining", 0),
                "execution_status": gov.get("execution_status"),
                "execution_detail": gov.get("execution_detail", ""),
                "runway_tier": gov.get("runway_tier", ""),
                "gate_blocked": gov.get("gate_blocked", False),
                "gate_reasons": gov.get("gate_reasons", []),
                "gate_caps": gov.get("gate_caps", []),
            },
            "projected": proj,
            "execution": exe,
        }

    return jsonify({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "companies": serialized
    })


@app.route('/simulate', methods=['POST'])
def simulate():
    """Manual simulation endpoint (backward compatibility)."""
    try:
        req = request.json
        current_runway = float(req.get('runway', 0))
        current_burn = float(req.get('burn_rate', 0))
        budget = float(req.get('budget', 0))
        action_type = req.get('action_type', '')
        pct = float(req.get('percentage', 0))
        category_spend = float(req.get('category_spend', 0))

        savings = 0
        if action_type in ('reduce_expenses', 'reduce_category_expense') and pct > 0:
            if category_spend > 0:
                savings = category_spend * (pct / 100)
            else:
                savings = current_burn * (pct / 100)
            new_burn = current_burn - savings
        else:
            new_burn = current_burn * 0.95
            savings = current_burn * 0.05

        new_runway = (budget / new_burn) if new_burn > 0 else 99.9

        return jsonify({
            "success": True,
            "old_runway": round(current_runway, 2),
            "new_runway": round(new_runway, 2),
            "savings": round(savings, 2),
            "new_burn": round(new_burn, 2)
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 400


# ─── AUDIT & CACHE ENDPOINTS ───────────────────────────────────────────

@app.route('/audit_dump')
def audit_dump():
    """Return the full in-memory audit log as JSON."""
    return jsonify({
        "total_entries": len(SESSION_AUDIT_LOG),
        "log": SESSION_AUDIT_LOG
    })

@app.route('/audit_clear')
def audit_clear():
    """Clear the in-memory audit log and caches."""
    SESSION_AUDIT_LOG.clear()
    AI_CACHE.clear()
    GOVERNANCE_STATE.clear()
    WINDOW_TRACKER.clear()
    DIMINISHING_STATE.clear()
    return jsonify({"status": "cleared", "audit": True, "cache": True, "memory": True, "stabilization": True})

@app.route('/cache_status')
def cache_status():
    """View the current AI cache state and governance memory."""
    now = time.time()
    cache_info = {}
    for cache_key, entry in AI_CACHE.items():
        age = int(now - entry["timestamp"])
        cache_info[cache_key] = {
            "age_seconds": age,
            "valid": age < AI_CACHE_TTL,
            "expires_in": max(0, AI_CACHE_TTL - age)
        }

    memory_info = {}
    for company, state in GOVERNANCE_STATE.items():
        elapsed = int(now - state.get("last_action_ts", 0))
        real_elapsed = int(now - state.get("last_real_execution_ts", 0)) if state.get("last_real_execution_ts") else None
        memory_info[company] = {
            "last_action_seconds_ago": elapsed,
            "last_action_signature": state.get("last_action_signature", "none"),
            "cooldown_active": elapsed < COOL_DOWN_PERIOD,
            "cooldown_remaining": max(0, COOL_DOWN_PERIOD - elapsed),
            "last_real_execution_seconds_ago": real_elapsed,
            "backoff_active": real_elapsed is not None and real_elapsed < STABILITY_BACKOFF_PERIOD,
            "backoff_remaining": max(0, STABILITY_BACKOFF_PERIOD - real_elapsed) if real_elapsed is not None else 0,
            "action_count_24h": state.get("action_count_24h", 0)
        }

    return jsonify({
        "ai_cache": cache_info,
        "governance_memory": memory_info,
        "config": {
            "cache_ttl_seconds": AI_CACHE_TTL,
            "cooldown_seconds": COOL_DOWN_PERIOD,
            "stability_backoff_seconds": STABILITY_BACKOFF_PERIOD
        }
    })


if __name__ == '__main__':
    app.run(port=5000, debug=True)
