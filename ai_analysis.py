import requests
import json
import re
import time
import threading

# ─── v2.0.5 STABILITY CONSTANTS ────────────────────────────────────────
MAX_CONFIDENCE_CAP = 0.85  # gemma:2b is overconfident; cap unless corroborated
OLLAMA_TIMEOUT = 120       # seconds per attempt
MAX_RETRIES = 1            # retry once on failure
RETRY_BACKOFF = 1.0        # seconds between retries

# ─── v2.0.1 OPTIMIZATION CONSTANTS ─────────────────────────────────────
STABLE_TRIM_MAX_PCT = 10   # Max reduction % for Optimization Hunter mode
STABLE_TRIM_MIN_PCT = 5    # Min reduction % for Optimization Hunter mode


def _build_fallback(deterministic_risk, reason="Unknown error"):
    """
    Conservative fallback object (v2.0.5).
    Returns MANUAL_REVIEW action with 0.0 confidence.
    Guarantees a valid, structured response when AI is unreachable.
    """
    return {
        "risk_level": deterministic_risk if deterministic_risk not in ("STABLE", None) else "MODERATE",
        "confidence_score": 0.0,
        "recommended_action": {
            "type": "MANUAL_REVIEW",
            "target_category": None,
            "percentage": None,
            "reason": f"[FALLBACK] {reason}"
        },
        "financial_health_summary": "Autonomous agent returned a fallback. Manual review required."
    }


class AIGovernanceAuditor:
    def __init__(self, model="gemma:2b", host="http://localhost:11434"):
        self.host = host
        self.model = model
        self.url = f"{host}/api/chat"
        self.session = requests.Session()
        self._ollama_lock = threading.Semaphore(1)  # v2.0.5: serialize Ollama calls

    def analyze_governance(self, financial_summary):
        """
        Single-pass AI Autonomous Governance Analysis (v2.0.1).

        If the company is STABLE (risk_flag), switches to "Optimization Hunter" mode —
        looking for efficiency trims and wasted spend rather than survival actions.
        Otherwise, runs standard governance analysis.

        v2.0.5 Hardening preserved:
        - Semaphore-gated Ollama access
        - Retry with backoff on timeout/connection errors
        - Confidence capped at MAX_CONFIDENCE_CAP unless corroborated
        - Conservative MANUAL_REVIEW fallback on any failure
        """
        budget = financial_summary.get('budget', 0)
        total_expense = financial_summary.get('total_expense', 0)
        runway = financial_summary.get('runway', 99)
        deterministic_risk = financial_summary.get('risk_flag', 'LOW')
        categories = financial_summary.get('categories', {})

        cash_flow_status = "SURPLUS" if budget >= total_expense else "DEFICIT"
        cat_breakdown = ", ".join([f"{k}: ${v:,.0f}" for k, v in categories.items()]) if categories else "No categories"

        # v2.0.1: Select prompt mode based on deterministic risk
        if deterministic_risk == "STABLE":
            prompt = self._build_optimization_prompt(financial_summary, cash_flow_status, cat_breakdown, runway)
        else:
            prompt = self._build_standard_prompt(financial_summary, deterministic_risk, cash_flow_status, cat_breakdown, runway)

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": "You are AutoWealth Autonomous Agent. Return STRICT JSON ONLY."},
                {"role": "user", "content": prompt},
                {"role": "system", "content": f"REMINDER: Your risk level must be at least {deterministic_risk}. Include confidence_score. Return STRICT JSON."}
            ],
            "stream": False,
            "format": "json"
        }

        try:
            raw_content = self._call_ollama_with_retry(payload)
            analysis = self._extract_json(raw_content)
            analysis = self._enforce_governance_rules(analysis, deterministic_risk, runway, categories)
            return analysis

        except Exception as e:
            print(f"[AI_ANALYSIS] FALLBACK triggered: {e}")
            return _build_fallback(deterministic_risk, reason=str(e))

    # ─── PROMPT BUILDERS ────────────────────────────────────────────────

    def _build_standard_prompt(self, financial_summary, deterministic_risk, cash_flow_status, cat_breakdown, runway):
        """Standard governance prompt for MODERATE/HIGH/CRITICAL companies."""
        return f"""
        ROLE:
        You are AutoWealth Autonomous Financial Governance Agent.

        INPUT DATA:
        {json.dumps(financial_summary, indent=2)}

        CRITICAL CONSTRAINTS:
        - Current Deterministic Risk: {deterministic_risk}
        - Cash Flow Status: {cash_flow_status} (You MUST mention this term)
        - Runway: {runway} months
        - Expense Categories: {cat_breakdown}

        TASK:
        1. Classify overall financial risk (MUST be equal to or higher than {deterministic_risk}).
        2. Provide a confidence_score (0.0 to 1.0) for your assessment.
        3. Generate ONE optimized governance action.
        4. If action type is "reduce_category_expense", you MUST set target_category to an EXISTING category name.

        ALLOWED ACTION TYPES:
        - "reduce_category_expense" (must include target_category and percentage 5-20)
        - "freeze_hiring"
        - "optimize_operational_cost"
        - "increase_revenue_focus"

        STRICT OUTPUT SCHEMA:
        {{
          "risk_level": "LOW | MODERATE | HIGH | CRITICAL",
          "confidence_score": number between 0.0 and 1.0,
          "recommended_action": {{
              "type": "reduce_category_expense | freeze_hiring | optimize_operational_cost | increase_revenue_focus",
              "target_category": "Name of the category (ONLY if type is reduce_category_expense, else null)",
              "percentage": number (ONLY if type is reduce_category_expense, range 5-20),
              "reason": "short explanation linking to runway and cash flow"
          }},
          "financial_health_summary": "2-3 sentence explanation. Explicitly state DEFICIT or SURPLUS."
        }}

        CONSTRAINTS:
        - STRICT JSON ONLY. No markdown. No explanation outside JSON.
        - Use ONLY provided data.
        """

    def _build_optimization_prompt(self, financial_summary, cash_flow_status, cat_breakdown, runway):
        """
        Optimization Hunter prompt for STABLE companies (v2.0.1).
        Focuses on efficiency trims and waste detection, not survival.
        """
        categories = financial_summary.get('categories', {})
        budget = financial_summary.get('budget', 0)

        # Calculate category budget share percentages
        cat_shares = ""
        if categories and budget > 0:
            cat_shares = ", ".join([f"{k}: {v/budget*100:.1f}% of budget" for k, v in categories.items()])

        return f"""
        ROLE:
        You are AutoWealth Optimization Hunter — an efficiency-focused AI auditor.
        The company is financially STABLE with strong runway ({runway:.1f} months).
        Your mission is to find WASTED SPEND, not to prevent failure.

        INPUT DATA:
        {json.dumps(financial_summary, indent=2)}

        FINANCIAL CONTEXT:
        - Cash Flow Status: {cash_flow_status}
        - Runway: {runway:.1f} months (STABLE — no survival risk)
        - Expense Categories: {cat_breakdown}
        - Category Budget Shares: {cat_shares}

        OPTIMIZATION TASK:
        1. Risk level should be "LOW" (company is stable).
        2. Provide a confidence_score (0.0 to 1.0) for your optimization suggestion.
        3. Find the LEAST efficient category — the one consuming the most budget relative to its value.
        4. Recommend a small efficiency trim ({STABLE_TRIM_MIN_PCT}-{STABLE_TRIM_MAX_PCT}%).
        5. Frame it as an OPTIMIZATION, not a cost cut. (e.g., "Runway is strong at {runway:.1f}mo, but Banking Infra consumes X% of budget — recommend a {STABLE_TRIM_MIN_PCT}% efficiency trim.")

        STRICT OUTPUT SCHEMA:
        {{
          "risk_level": "LOW",
          "confidence_score": number between 0.0 and 1.0,
          "recommended_action": {{
              "type": "reduce_category_expense",
              "target_category": "Name of the highest-spend category",
              "percentage": number between {STABLE_TRIM_MIN_PCT} and {STABLE_TRIM_MAX_PCT},
              "reason": "Optimization-focused explanation. Mention strong runway and efficiency opportunity."
          }},
          "financial_health_summary": "2-3 sentences. Acknowledge STABLE status. Frame as optimization opportunity, not risk mitigation."
        }}

        CONSTRAINTS:
        - STRICT JSON ONLY. No markdown.
        - Percentage MUST be between {STABLE_TRIM_MIN_PCT} and {STABLE_TRIM_MAX_PCT}. This is an efficiency trim, not an emergency cut.
        """

    # ─── RUNTIME GUARDS (v2.0.5) ────────────────────────────────────────

    def _call_ollama_with_retry(self, payload, max_retries=MAX_RETRIES, backoff=RETRY_BACKOFF):
        """
        Semaphore-gated Ollama call with retry logic (v2.0.5).
        Acquires semaphore before hitting Ollama (serializes concurrent calls).
        On timeout/connection error: retries once with backoff.
        """
        last_error = None

        for attempt in range(1 + max_retries):
            try:
                with self._ollama_lock:
                    response = self.session.post(self.url, json=payload, timeout=OLLAMA_TIMEOUT)
                    response.raise_for_status()

                raw_content = response.json().get('message', {}).get('content', '')
                return raw_content

            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
                last_error = e
                if attempt < max_retries:
                    print(f"[AI_ANALYSIS] Attempt {attempt + 1} failed ({type(e).__name__}), retrying in {backoff}s...")
                    time.sleep(backoff)
                else:
                    print(f"[AI_ANALYSIS] All {1 + max_retries} attempts exhausted.")

            except Exception as e:
                raise e

        raise last_error

    # ─── POST-PROCESSING ────────────────────────────────────────────────

    def _enforce_governance_rules(self, ai_output, deterministic_risk, runway, categories):
        """
        Hard Logic Override (v2.0.1):
        1. Final Risk = max(Deterministic, AI)
        2. Confidence capped at MAX_CONFIDENCE_CAP unless corroborated
        3. STABLE companies: clamp action % to STABLE_TRIM range
        4. Emergency proposals labeled for human approval only
        5. Validate target_category exists
        """
        risk_map = {"LOW": 0, "STABLE": 0, "MODERATE": 1, "HIGH": 2, "CRITICAL": 3}
        inv_risk_map = {0: "LOW", 1: "MODERATE", 2: "HIGH", 3: "CRITICAL"}

        # 1. Enforce Risk Hierarchy
        det_score = risk_map.get(deterministic_risk, 0)
        ai_score = risk_map.get(ai_output.get("risk_level", "LOW").upper(), 0)
        final_score = max(det_score, ai_score)
        ai_output["risk_level"] = inv_risk_map[final_score]

        # 2. Clamp and Cap confidence_score (v2.0.5)
        try:
            raw_conf = float(ai_output.get("confidence_score", 0.5))
        except (TypeError, ValueError):
            raw_conf = 0.5
        clamped = max(0.0, min(1.0, raw_conf))

        corroborated = (deterministic_risk in ("STABLE", "LOW") and runway > 6.0)
        if corroborated:
            final_conf = round(clamped, 2)
        else:
            final_conf = round(min(clamped, MAX_CONFIDENCE_CAP), 2)

        print(f"[CONFIDENCE] raw={raw_conf:.2f} → clamped={clamped:.2f} → final={final_conf:.2f} (cap={'bypassed' if corroborated else 'applied'})")
        ai_output["confidence_score"] = final_conf

        # 3. Enforce Runway/Risk Constraints on Actions
        action = ai_output.get("recommended_action", {})

        if runway < 1.0:
            # Emergency Protocol — PROPOSE only (ADR-1)
            action["type"] = "reduce_category_expense"
            current_pct = action.get("percentage", 0) or 0
            if current_pct < 20:
                action["percentage"] = 20
            action["reason"] = f"[PROPOSED FOR HUMAN APPROVAL] Runway < 1 month ({runway:.2f}mo). Recommending emergency 20% reduction. Requires human authorization."
            if categories:
                action["target_category"] = max(categories, key=categories.get)

        elif deterministic_risk == "STABLE":
            # v1.0 Stabilization: AI may suggest trims, but the stabilization
            # layer (gate_action) enforces tier-based limits upstream.
            # Only clamp percentage if AI suggests a trim — do NOT force trims.
            if action.get("type") == "reduce_category_expense":
                pct = action.get("percentage", STABLE_TRIM_MIN_PCT) or STABLE_TRIM_MIN_PCT
                action["percentage"] = max(STABLE_TRIM_MIN_PCT, min(STABLE_TRIM_MAX_PCT, pct))

        elif runway < 3.0:
            # Warning Protocol
            if action.get("type") not in ("reduce_category_expense", "reduce_expenses"):
                action["type"] = "reduce_category_expense"
                action["percentage"] = 15
                action["reason"] = f"[WARNING] Runway < 3 months ({runway:.2f}mo). Transitioned to expense reduction mode."
                if categories:
                    action["target_category"] = max(categories, key=categories.get)
            elif (action.get("percentage") or 0) < 10:
                action["percentage"] = 15

        # 4. Validate target_category exists
        if action.get("type") == "reduce_category_expense" and categories:
            target = action.get("target_category")
            if target not in categories:
                action["target_category"] = max(categories, key=categories.get)

        # 5. Normalize legacy action type
        if action.get("type") == "reduce_expenses":
            action["type"] = "reduce_category_expense"
            if categories and not action.get("target_category"):
                action["target_category"] = max(categories, key=categories.get)

        ai_output["recommended_action"] = action
        return ai_output

    def _extract_json(self, text):
        """
        Robust JSON extraction from LLM output (v2.0.5).
        Uses regex to find the outermost JSON object.
        """
        if not text or not text.strip():
            return _build_fallback("MODERATE", reason="Empty AI response")

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        match = re.search(r'\{.*\}', text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                pass

        print(f"[AI_ANALYSIS] JSON extraction failed. Raw response: {text[:200]}...")
        return _build_fallback("MODERATE", reason="AI response formatting error — could not extract valid JSON.")


if __name__ == "__main__":
    mock_summary = {
        "budget": 50000,
        "total_expense": 58500,
        "burn_rate": 58500,
        "runway": 0.85,
        "utilization_percent": "117%",
        "risk_flag": "CRITICAL",
        "categories": {"Cloud Infra": 40000, "SaaS Tools": 5000, "Operations": 3500}
    }
    auditor = AIGovernanceAuditor()
    results = auditor.analyze_governance(mock_summary)
    print(f"AI Audit Results:\n{json.dumps(results, indent=2)}")
