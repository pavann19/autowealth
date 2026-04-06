"""
AutoWealth v1 — Behavioral Stabilization Test Suite
═══════════════════════════════════════════════════════
Tests the deterministic stabilization layer:
    - Runway tier classification
    - Category floor protection
    - Diminishing return prevention
    - No-repeat action rules
    - Master gate integration
    - AI cannot bypass deterministic caps

Does NOT require Ollama or Flask running.
"""

import sys
import os

# Ensure imports resolve from autowealth_app directory
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from rule_engine import analyze_financials
from stabilization import (
    determine_runway_tier, check_category_floor, check_diminishing_returns,
    check_no_repeat_action, gate_action, get_or_create_window,
    record_category_trim, make_action_signature,
    TIER_1, TIER_2, TIER_3,
)
from governance_policy import GOVERNANCE_POLICY


# ═══════════════════════════════════════════════════════════════════════
#  TEST HELPERS
# ═══════════════════════════════════════════════════════════════════════

passed = 0
failed = 0
total = 0


def assert_eq(test_name, actual, expected):
    global passed, failed, total
    total += 1
    if actual == expected:
        passed += 1
        print(f"   ✅ {test_name}")
    else:
        failed += 1
        print(f"   ❌ {test_name}: expected={expected}, got={actual}")


def assert_true(test_name, condition):
    assert_eq(test_name, condition, True)


def assert_false(test_name, condition):
    assert_eq(test_name, condition, False)


# ═══════════════════════════════════════════════════════════════════════
#  ORIGINAL STABILITY TESTS (preserved from v1)
# ═══════════════════════════════════════════════════════════════════════

def run_stability_check(name, data):
    print(f"\n🧪 TEST CASE: {name}")
    try:
        results = analyze_financials(data)
        print(f"   [RESULT] Risk: {results['risk_flag']} | Runway: {results['runway']} | Utilization: {results['utilization_percent']}")
        return True
    except Exception as e:
        print(f"   [FAILED] Error: {str(e)}")
        return False


def test_original_stability():
    """Original edge-case tests from v1 — must still pass."""
    print("\n════════════════════════════════════════════════════")
    print("      SECTION 1: ORIGINAL STABILITY TESTS          ")
    print("════════════════════════════════════════════════════")

    assert_true("Healthy Company", run_stability_check("HEALTHY COMPANY", {
        "budget": 100000, "expenses": [5000, 2000, 3000]
    }))
    assert_true("Moderate Burn", run_stability_check("MODERATE BURN", {
        "budget": 50000, "expenses": [12000]
    }))
    assert_true("Critical Runway", run_stability_check("CRITICAL RUNWAY", {
        "budget": 20000, "expenses": [18000]
    }))
    assert_true("Zero Expenses", run_stability_check("ZERO EXPENSES", {
        "budget": 50000, "expenses": []
    }))
    assert_true("Hyper-utilization", run_stability_check("HYPER-UTILIZATION", {
        "budget": 10000, "expenses": [50000]
    }))


# ═══════════════════════════════════════════════════════════════════════
#  TIER CLASSIFICATION TESTS
# ═══════════════════════════════════════════════════════════════════════

def test_runway_tiers():
    print("\n════════════════════════════════════════════════════")
    print("      SECTION 2: RUNWAY TIER CLASSIFICATION         ")
    print("════════════════════════════════════════════════════")

    assert_eq("Runway 24mo → TIER_1", determine_runway_tier(24), TIER_1)
    assert_eq("Runway 18mo → TIER_1", determine_runway_tier(18), TIER_1)
    assert_eq("Runway 17.9mo → TIER_2", determine_runway_tier(17.9), TIER_2)
    assert_eq("Runway 15mo → TIER_2", determine_runway_tier(15), TIER_2)
    assert_eq("Runway 12mo → TIER_2", determine_runway_tier(12), TIER_2)
    assert_eq("Runway 11.9mo → TIER_3", determine_runway_tier(11.9), TIER_3)
    assert_eq("Runway 6mo → TIER_3", determine_runway_tier(6), TIER_3)
    assert_eq("Runway 1mo → TIER_3", determine_runway_tier(1), TIER_3)


# ═══════════════════════════════════════════════════════════════════════
#  CATEGORY FLOOR TESTS
# ═══════════════════════════════════════════════════════════════════════

def test_category_floor():
    print("\n════════════════════════════════════════════════════")
    print("      SECTION 3: CATEGORY FLOOR PROTECTION          ")
    print("════════════════════════════════════════════════════")

    budget = 100000

    # Protected categories — always blocked
    blocked, reason = check_category_floor("Payroll", 50000, budget)
    assert_true("Payroll always protected", blocked)

    blocked, reason = check_category_floor("Legal", 20000, budget)
    assert_true("Legal always protected", blocked)

    blocked, reason = check_category_floor("Compliance", 15000, budget)
    assert_true("Compliance always protected", blocked)

    # Floor threshold: max(10% of 100k = 10000, $500) = $10000
    blocked, reason = check_category_floor("Cloud Infra", 10000, budget)
    assert_true("At floor (10000 <= 10000) → blocked", blocked)

    blocked, reason = check_category_floor("Cloud Infra", 9000, budget)
    assert_true("Below floor (9000 < 10000) → blocked", blocked)

    blocked, reason = check_category_floor("Cloud Infra", 15000, budget)
    assert_false("Above floor (15000 > 10000) → allowed", blocked)

    # Small budget: floor = max(10% of 1000 = 100, $500) = $500
    blocked, reason = check_category_floor("SaaS Tools", 400, 1000)
    assert_true("Small budget floor ($400 < $500) → blocked", blocked)

    blocked, reason = check_category_floor("SaaS Tools", 600, 1000)
    assert_false("Small budget above floor ($600 > $500) → allowed", blocked)


# ═══════════════════════════════════════════════════════════════════════
#  DIMINISHING RETURN TESTS
# ═══════════════════════════════════════════════════════════════════════

def test_diminishing_returns():
    print("\n════════════════════════════════════════════════════")
    print("      SECTION 4: DIMINISHING RETURN PROTECTION      ")
    print("════════════════════════════════════════════════════")

    # Never trimmed — should allow
    company_state = {}
    blocked, _ = check_diminishing_returns("Cloud Infra", company_state, 50000)
    assert_false("Never trimmed → allowed", blocked)

    # Recently trimmed, negligible burn change (< 5%)
    company_state = {"Cloud Infra": {"last_trim_ts": 1000, "burn_at_trim": 50000}}
    blocked, _ = check_diminishing_returns("Cloud Infra", company_state, 51000)
    assert_true("2% burn delta (< 5% threshold) → blocked", blocked)

    # Recently trimmed, significant burn change (> 5%)
    blocked, _ = check_diminishing_returns("Cloud Infra", company_state, 55000)
    assert_false("10% burn delta (> 5% threshold) → allowed", blocked)

    # Different category, no history
    blocked, _ = check_diminishing_returns("SaaS Tools", company_state, 50000)
    assert_false("Different category, no history → allowed", blocked)


# ═══════════════════════════════════════════════════════════════════════
#  NO-REPEAT ACTION TESTS
# ═══════════════════════════════════════════════════════════════════════

def test_no_repeat_action():
    print("\n════════════════════════════════════════════════════")
    print("      SECTION 5: NO-REPEAT ACTION RULE              ")
    print("════════════════════════════════════════════════════")

    window_actions = set()

    # First action — should pass
    blocked, _ = check_no_repeat_action("Cloud Infra", 5, window_actions)
    assert_false("First action → allowed", blocked)

    # Record the action
    window_actions.add(make_action_signature("Cloud Infra", 5))

    # Exact repeat — should block
    blocked, _ = check_no_repeat_action("Cloud Infra", 5, window_actions)
    assert_true("Exact repeat (same cat + %) → blocked", blocked)

    # Same category, different %  — should also block
    blocked, _ = check_no_repeat_action("Cloud Infra", 10, window_actions)
    assert_true("Same category, different % → blocked", blocked)

    # Different category — should pass
    blocked, _ = check_no_repeat_action("SaaS Tools", 5, window_actions)
    assert_false("Different category → allowed", blocked)


# ═══════════════════════════════════════════════════════════════════════
#  MASTER GATE INTEGRATION TESTS
# ═══════════════════════════════════════════════════════════════════════

def test_master_gate():
    print("\n════════════════════════════════════════════════════")
    print("      SECTION 6: MASTER GATE INTEGRATION            ")
    print("════════════════════════════════════════════════════")

    base_audit = {
        "budget": 100000,
        "burn_rate": 5000,
        "total_expense": 5000,
        "categories": {"Cloud Infra": 40000, "SaaS Tools": 8000, "Operations": 5000},
    }

    # ── TEST: TIER_1 blocks all trims ────────────────────────────────
    print("\n🧪 TEST: TIER_1 blocks all trims")
    wt = {}
    action = {"type": "reduce_category_expense", "target_category": "Cloud Infra", "percentage": 10, "reason": "test"}
    window_id, wa, ct, _ = get_or_create_window("TestCo", wt)
    gated, result = gate_action(action, base_audit, "TestCo", TIER_1, window_id, wa, ct, {}, wt)
    assert_true("TIER_1 blocks trim", result["blocked"])
    assert_eq("TIER_1 action type → no_action", gated["type"], "no_action")

    # ── TEST: TIER_2 caps at soft_trim_cap ───────────────────────────
    print("\n🧪 TEST: TIER_2 caps at soft_trim_cap")
    wt = {}
    action = {"type": "reduce_category_expense", "target_category": "Cloud Infra", "percentage": 15, "reason": "test"}
    window_id, wa, ct, _ = get_or_create_window("TestCo2", wt)
    gated, result = gate_action(action, base_audit, "TestCo2", TIER_2, window_id, wa, ct, {}, wt)
    assert_false("TIER_2 allows trim", result["blocked"])
    assert_eq("TIER_2 caps at 5%", gated["percentage"], GOVERNANCE_POLICY["soft_trim_cap"])

    # ── TEST: TIER_3 allows higher trims within hard_trim_cap ────────
    print("\n🧪 TEST: TIER_3 allows higher trims")
    wt = {}
    action = {"type": "reduce_category_expense", "target_category": "Cloud Infra", "percentage": 12, "reason": "test"}
    window_id, wa, ct, _ = get_or_create_window("TestCo3", wt)
    gated, result = gate_action(action, base_audit, "TestCo3", TIER_3, window_id, wa, ct, {}, wt)
    assert_false("TIER_3 allows 12% trim", result["blocked"])
    assert_eq("TIER_3 keeps 12% (under hard cap)", gated["percentage"], 12)

    # ── TEST: TIER_3 caps at hard_trim_cap ───────────────────────────
    print("\n🧪 TEST: TIER_3 hard cap")
    wt = {}
    action = {"type": "reduce_category_expense", "target_category": "Cloud Infra", "percentage": 25, "reason": "test"}
    window_id, wa, ct, _ = get_or_create_window("TestCo4", wt)
    gated, result = gate_action(action, base_audit, "TestCo4", TIER_3, window_id, wa, ct, {}, wt)
    assert_false("TIER_3 allows (capped) trim", result["blocked"])
    assert_eq("TIER_3 caps at 15%", gated["percentage"], GOVERNANCE_POLICY["hard_trim_cap"])

    # ── TEST: Protected category blocked regardless of tier ──────────
    print("\n🧪 TEST: Protected category blocked")
    wt = {}
    audit_with_payroll = dict(base_audit, categories={**base_audit["categories"], "Payroll": 30000})
    action = {"type": "reduce_category_expense", "target_category": "Payroll", "percentage": 5, "reason": "test"}
    window_id, wa, ct, _ = get_or_create_window("TestCo5", wt)
    gated, result = gate_action(action, audit_with_payroll, "TestCo5", TIER_3, window_id, wa, ct, {}, wt)
    assert_true("Payroll blocked even in TIER_3", result["blocked"])

    # ── TEST: No repeat within same window ───────────────────────────
    print("\n🧪 TEST: No repeat within window")
    wt = {}
    # Use Operations ($15k) — above the floor ($10k = 10% of $100k)
    action = {"type": "reduce_category_expense", "target_category": "Operations", "percentage": 5, "reason": "test"}
    window_id, wa, ct, _ = get_or_create_window("TestCo6", wt)

    # Adjust base_audit so Operations is above floor
    audit_for_repeat = dict(base_audit, categories={"Cloud Infra": 40000, "SaaS Tools": 15000, "Operations": 15000})

    # First trim — should succeed
    gated1, result1 = gate_action(action, audit_for_repeat, "TestCo6", TIER_3, window_id, wa, ct, {}, wt)
    assert_false("First window trim → allowed", result1["blocked"])

    # Second trim on same category — should be blocked
    ct_updated = wt["TestCo6"]["categories_trimmed"]
    gated2, result2 = gate_action(action, audit_for_repeat, "TestCo6", TIER_3, window_id, wa, ct_updated, {}, wt)
    assert_true("Repeat trim same category → blocked", result2["blocked"])

    # ── TEST: AI cannot bypass deterministic caps ────────────────────
    print("\n🧪 TEST: AI cannot bypass caps")
    wt = {}
    # AI suggests 30% on a valid category in TIER_2
    action = {"type": "reduce_category_expense", "target_category": "Cloud Infra", "percentage": 30, "reason": "AI says cut hard"}
    window_id, wa, ct, _ = get_or_create_window("TestCo7", wt)
    gated, result = gate_action(action, base_audit, "TestCo7", TIER_2, window_id, wa, ct, {}, wt)
    assert_false("AI 30% not fully blocked (capped instead)", result["blocked"])
    assert_eq("AI 30% capped to 5% in TIER_2", gated["percentage"], GOVERNANCE_POLICY["soft_trim_cap"])

    # ── TEST: Non-trim actions pass through ──────────────────────────
    print("\n🧪 TEST: Non-trim actions pass through")
    wt = {}
    action = {"type": "freeze_hiring", "target_category": None, "percentage": None, "reason": "test"}
    window_id, wa, ct, _ = get_or_create_window("TestCo8", wt)
    gated, result = gate_action(action, base_audit, "TestCo8", TIER_1, window_id, wa, ct, {}, wt)
    assert_false("Non-trim action passes in TIER_1", result["blocked"])
    assert_eq("Action type preserved", gated["type"], "freeze_hiring")


# ═══════════════════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════════════════

def main():
    print("═" * 56)
    print("    AUTOWEALTH v1 — BEHAVIORAL STABILIZATION TESTS    ")
    print("═" * 56)

    test_original_stability()
    test_runway_tiers()
    test_category_floor()
    test_diminishing_returns()
    test_no_repeat_action()
    test_master_gate()

    print("\n" + "═" * 56)
    print(f"    RESULTS: {passed}/{total} passed, {failed} failed")
    print("═" * 56)

    if failed > 0:
        print("\n⚠️  SOME TESTS FAILED — review output above.")
        sys.exit(1)
    else:
        print("\n✅  ALL TESTS PASSED — stabilization layer verified.")
        sys.exit(0)


if __name__ == "__main__":
    main()
