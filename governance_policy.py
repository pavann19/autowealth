"""
AutoWealth v1 — Governance Policy Configuration
═══════════════════════════════════════════════════
All behavioral thresholds in one place.
Change values here to adjust system behavior without code edits.

Phase 1: Behavioral Stabilization
"""

GOVERNANCE_POLICY = {

    # ── RUNWAY TIER THRESHOLDS (months) ────────────────────────────────
    # TIER 1: runway >= tier1_min  → No trimming allowed (monitor only)
    # TIER 2: tier2_min <= runway < tier1_min → Soft optimization
    # TIER 3: runway < tier2_min  → Active cost discipline
    "runway_tier_thresholds": {
        "tier1_min": 18,
        "tier2_min": 12,
    },

    # ── TRIM CAPS (% per category) ─────────────────────────────────────
    "soft_trim_cap": 5,       # Max % reduction per category in TIER 2
    "hard_trim_cap": 15,      # Max % reduction per category in TIER 3

    # ── CATEGORY FLOOR PROTECTION ──────────────────────────────────────
    # Prevents trimming below a minimum operational threshold.
    # A category is protected if trimming would bring it below EITHER:
    #   - min_category_floor_pct % of the total budget, OR
    #   - min_category_floor_abs absolute dollar amount
    "min_category_floor_pct": 10,    # % of total budget
    "min_category_floor_abs": 500,   # Hard floor ($)

    # ── PROTECTED CATEGORIES ────────────────────────────────────────────
    # These categories are NEVER trimmed regardless of tier or AI advice.
    "protected_categories": [
        "Payroll",
        "Legal",
        "Compliance",
    ],

    # ── DIMINISHING RETURN PROTECTION ──────────────────────────────────
    # After trimming a category, it cannot be trimmed again unless:
    #   - The financial delta (burn_rate change %) exceeds this threshold
    #   - OR a new governance window begins with worsened metrics
    "delta_trigger_threshold": 0.05,   # 5% burn deviation required

    # ── GOVERNANCE WINDOW ──────────────────────────────────────────────
    "governance_window_duration": 300,  # seconds (5 minutes)

    # ── PER-WINDOW CATEGORY LIMITS ──────────────────────────────────────
    "max_categories_per_window_tier2": 1,  # TIER 2: max 1 category per window
    "max_categories_per_window_tier3": 3,  # TIER 3: up to 3 categories per window
}
