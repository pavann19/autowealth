"""
AutoWealth v1 — Stabilization Engine
═══════════════════════════════════════════════════
Deterministic gating layer that prevents unstable trimming behavior.
Runs BEFORE AI arbitration — the AI cannot bypass these checks.

Phase 1: Behavioral Stabilization

Functions:
    determine_runway_tier     → TIER_1 / TIER_2 / TIER_3
    check_category_floor      → Is category at/below operational minimum?
    check_diminishing_returns → Has financial delta exceeded threshold?
    check_no_repeat_action    → Was this exact action already taken this window?
    gate_action               → Master gate combining all checks
"""

import time
from governance_policy import GOVERNANCE_POLICY

# ═══════════════════════════════════════════════════════════════════════
#  RUNWAY TIER CLASSIFICATION
# ═══════════════════════════════════════════════════════════════════════

TIER_1 = "TIER_1"  # Runway > 18mo — Monitor only
TIER_2 = "TIER_2"  # Runway 12–18mo — Soft optimization
TIER_3 = "TIER_3"  # Runway < 12mo — Active discipline


def determine_runway_tier(runway):
    """
    Classify the company's financial state into a deterministic tier.

    Args:
        runway: Current runway in months.

    Returns:
        str: TIER_1, TIER_2, or TIER_3
    """
    thresholds = GOVERNANCE_POLICY["runway_tier_thresholds"]
    if runway >= thresholds["tier1_min"]:
        return TIER_1
    elif runway >= thresholds["tier2_min"]:
        return TIER_2
    else:
        return TIER_3


# ═══════════════════════════════════════════════════════════════════════
#  CATEGORY FLOOR PROTECTION
# ═══════════════════════════════════════════════════════════════════════

def check_category_floor(category, current_value, budget):
    """
    Check if a category is at or below its operational floor.

    A trim is blocked if the category's current value is at or below:
      - min_category_floor_pct % of the total budget, OR
      - min_category_floor_abs absolute amount

    Also blocks if the category is in the protected list.

    Args:
        category: Category name string.
        current_value: Current dollar amount allocated to the category.
        budget: Total company budget.

    Returns:
        tuple: (is_blocked: bool, reason: str or None)
    """
    policy = GOVERNANCE_POLICY

    # Hard-protected categories
    if category in policy["protected_categories"]:
        return True, f"Category '{category}' is protected (Payroll/Legal/Compliance)"

    # Floor checks
    floor_pct_value = budget * (policy["min_category_floor_pct"] / 100)
    floor_abs = policy["min_category_floor_abs"]
    effective_floor = max(floor_pct_value, floor_abs)

    if current_value <= effective_floor:
        return True, f"Category '{category}' at operational floor (${current_value:,.0f} <= floor ${effective_floor:,.0f})"

    return False, None


# ═══════════════════════════════════════════════════════════════════════
#  DIMINISHING RETURN PROTECTION
# ═══════════════════════════════════════════════════════════════════════

def check_diminishing_returns(category, company_state, current_burn_rate):
    """
    Prevent repeated trimming of the same category unless financial delta
    exceeds the configured threshold.

    Tracks per-category: last trim timestamp and burn_rate at time of trim.

    Args:
        category: Category name string.
        company_state: Dict tracking per-category adjustment history.
                       Format: {category: {"last_trim_ts": float, "burn_at_trim": float}}
        current_burn_rate: Current burn rate.

    Returns:
        tuple: (is_blocked: bool, reason: str or None)
    """
    policy = GOVERNANCE_POLICY
    cat_history = company_state.get(category)

    if not cat_history:
        return False, None  # Never trimmed — allow

    last_burn = cat_history.get("burn_at_trim", 0)
    if last_burn <= 0:
        return False, None

    # Calculate burn deviation since last trim
    delta = abs(current_burn_rate - last_burn) / last_burn

    if delta < policy["delta_trigger_threshold"]:
        return True, (
            f"Diminishing return: '{category}' burn delta {delta:.1%} "
            f"< threshold {policy['delta_trigger_threshold']:.0%} "
            f"(last trim burn: ${last_burn:,.0f}, current: ${current_burn_rate:,.0f})"
        )

    return False, None


def record_category_trim(category, company_state, current_burn_rate):
    """
    Record that a category was trimmed, for diminishing-return tracking.

    Args:
        category: Category name string.
        company_state: Mutable dict to update.
        current_burn_rate: Burn rate at time of trim.
    """
    company_state[category] = {
        "last_trim_ts": time.time(),
        "burn_at_trim": current_burn_rate,
    }


# ═══════════════════════════════════════════════════════════════════════
#  NO-REPEAT ACTION RULE
# ═══════════════════════════════════════════════════════════════════════

def make_action_signature(category, percentage):
    """Generate a unique signature for a (category, %) pair."""
    return f"{category}:{percentage}"


def check_no_repeat_action(category, percentage, window_actions):
    """
    Within the same governance window, prevent:
      1. The same category from being trimmed twice
      2. The same (category, %) reduction from executing twice

    Args:
        category: Target category name.
        percentage: Reduction percentage.
        window_actions: Set of action signatures already taken this window.

    Returns:
        tuple: (is_blocked: bool, reason: str or None)
    """
    # Check if this exact signature was already used
    sig = make_action_signature(category, percentage)
    if sig in window_actions:
        return True, f"No-repeat rule: '{category}' @ {percentage}% already executed this window"

    # Check if category was trimmed at ANY percentage this window
    for existing_sig in window_actions:
        if existing_sig.startswith(f"{category}:"):
            return True, f"No-repeat rule: '{category}' already trimmed this window (different %)"

    return False, None


# ═══════════════════════════════════════════════════════════════════════
#  GOVERNANCE WINDOW MANAGEMENT
# ═══════════════════════════════════════════════════════════════════════

def get_or_create_window(company, window_tracker):
    """
    Get the current governance window for a company, or create a new one.

    Args:
        company: Company name.
        window_tracker: Mutable dict {company: {"window_start": float, "actions": set, "categories_trimmed": int}}

    Returns:
        tuple: (window_id: str, window_actions: set, categories_trimmed: int, is_new_window: bool)
    """
    policy = GOVERNANCE_POLICY
    now = time.time()

    state = window_tracker.get(company)
    if state and (now - state["window_start"]) < policy["governance_window_duration"]:
        window_id = f"{company}_{int(state['window_start'])}"
        return window_id, state["actions"], state["categories_trimmed"], False

    # New window
    window_tracker[company] = {
        "window_start": now,
        "actions": set(),
        "categories_trimmed": 0,
    }
    window_id = f"{company}_{int(now)}"
    return window_id, window_tracker[company]["actions"], 0, True


# ═══════════════════════════════════════════════════════════════════════
#  MASTER GATE
# ═══════════════════════════════════════════════════════════════════════

def gate_action(action, audit_data, company, tier, window_id, window_actions,
                categories_trimmed, company_dim_state, window_tracker):
    """
    Master deterministic gate — applies ALL stabilization checks.

    This function is called AFTER AI arbitration but BEFORE execution.
    It can modify the action (cap %, block, downgrade) but never escalate.

    Args:
        action: AI recommended action dict (type, target_category, percentage, reason).
        audit_data: Current audit data with budget, burn_rate, categories.
        company: Company name.
        tier: TIER_1, TIER_2, or TIER_3.
        window_id: Current governance window identifier.
        window_actions: Set of action signatures already taken this window.
        categories_trimmed: Number of distinct categories trimmed this window.
        company_dim_state: Diminishing-return state for this company.
        window_tracker: Reference to window tracker for updating categories_trimmed.

    Returns:
        tuple: (modified_action, gate_result)
            gate_result: dict with keys: blocked, tier, reasons[], caps_applied[]
    """
    policy = GOVERNANCE_POLICY
    action = dict(action)  # Don't mutate the original
    result = {
        "blocked": False,
        "tier": tier,
        "reasons": [],
        "caps_applied": [],
    }

    action_type = action.get("type", "")
    target_cat = action.get("target_category")
    pct = action.get("percentage") or 0

    # ── TIER 1: NO TRIMMING ALLOWED ──────────────────────────────────
    if tier == TIER_1:
        if action_type == "reduce_category_expense":
            result["blocked"] = True
            result["reasons"].append(
                f"TIER_1 (runway >= {policy['runway_tier_thresholds']['tier1_min']}mo): "
                f"No trimming allowed — monitor only"
            )
            action["type"] = "no_action"
            action["percentage"] = 0
            action["reason"] = (
                f"[STABILIZATION] Runway healthy (TIER 1). "
                f"No cost reduction needed. Monitoring only."
            )
            print(f"[STABILIZATION] {company}: TIER_1 — trim BLOCKED (monitor only)")
            return action, result

    # ── NON-TRIM ACTIONS: Pass through ──────────────────────────────
    if action_type != "reduce_category_expense":
        print(f"[STABILIZATION] {company}: Non-trim action '{action_type}' — pass through")
        return action, result

    # ── BELOW HERE: action is reduce_category_expense ────────────────

    if not target_cat or pct <= 0:
        print(f"[STABILIZATION] {company}: Invalid trim action (no target/pct) — pass through")
        return action, result

    budget = audit_data.get("budget", 0)
    burn_rate = audit_data.get("burn_rate", 0)
    categories = audit_data.get("categories", {})
    current_value = categories.get(target_cat, 0)

    # ── CHECK 1: Protected category / floor ──────────────────────────
    floor_blocked, floor_reason = check_category_floor(target_cat, current_value, budget)
    if floor_blocked:
        result["blocked"] = True
        result["reasons"].append(floor_reason)
        action["type"] = "no_action"
        action["percentage"] = 0
        action["reason"] = f"[STABILIZATION] {floor_reason}"
        print(f"[STABILIZATION] {company}: {floor_reason}")
        return action, result

    # ── CHECK 2: No-repeat action within window ─────────────────────
    repeat_blocked, repeat_reason = check_no_repeat_action(target_cat, pct, window_actions)
    if repeat_blocked:
        result["blocked"] = True
        result["reasons"].append(repeat_reason)
        action["type"] = "no_action"
        action["percentage"] = 0
        action["reason"] = f"[STABILIZATION] {repeat_reason}"
        print(f"[STABILIZATION] {company}: {repeat_reason}")
        return action, result

    # ── CHECK 3: Diminishing return ──────────────────────────────────
    dim_blocked, dim_reason = check_diminishing_returns(target_cat, company_dim_state, burn_rate)
    if dim_blocked:
        result["blocked"] = True
        result["reasons"].append(dim_reason)
        action["type"] = "no_action"
        action["percentage"] = 0
        action["reason"] = f"[STABILIZATION] {dim_reason}"
        print(f"[STABILIZATION] {company}: {dim_reason}")
        return action, result

    # ── CHECK 4: Per-window category limit ───────────────────────────
    if tier == TIER_2:
        max_cats = policy["max_categories_per_window_tier2"]
    else:
        max_cats = policy["max_categories_per_window_tier3"]

    if categories_trimmed >= max_cats:
        result["blocked"] = True
        reason = f"Window category limit reached ({categories_trimmed}/{max_cats} for {tier})"
        result["reasons"].append(reason)
        action["type"] = "no_action"
        action["percentage"] = 0
        action["reason"] = f"[STABILIZATION] {reason}"
        print(f"[STABILIZATION] {company}: {reason}")
        return action, result

    # ── CHECK 5: Tier-based cap ──────────────────────────────────────
    if tier == TIER_2:
        cap = policy["soft_trim_cap"]
        if pct > cap:
            result["caps_applied"].append(f"TIER_2 soft cap: {pct}% → {cap}%")
            action["percentage"] = cap
            print(f"[STABILIZATION] {company}: TIER_2 soft cap applied ({pct}% → {cap}%)")
    elif tier == TIER_3:
        cap = policy["hard_trim_cap"]
        if pct > cap:
            result["caps_applied"].append(f"TIER_3 hard cap: {pct}% → {cap}%")
            action["percentage"] = cap
            print(f"[STABILIZATION] {company}: TIER_3 hard cap applied ({pct}% → {cap}%)")

    # ── ACTION APPROVED — Record signatures ──────────────────────────
    final_pct = action.get("percentage", 0)
    sig = make_action_signature(target_cat, final_pct)
    window_actions.add(sig)

    # Update window category count
    if company in window_tracker:
        window_tracker[company]["categories_trimmed"] = categories_trimmed + 1

    print(f"[STABILIZATION] {company}: {tier} — trim APPROVED ({target_cat} @ {final_pct}%)")
    return action, result
