def analyze_financials(data):
    """
    Deterministic Financial Engine:
    Calculates: Total Expense, Burn Rate, Runway, Utilization %.
    Categorizes: CRITICAL (< 3mo), MODERATE (< 6mo), STABLE (>= 6mo).
    """
    budget = data.get('budget', 0)
    expenses = data.get('expenses', [])
    total_expense = sum(abs(e) for e in expenses)
    burn_rate = total_expense  # Per user request (usually per period, but following prompt)
    
    # Runway Calculation (Budget / Burn)
    runway = (budget / burn_rate) if burn_rate > 0 else 99.9
    
    # Utilization Calculation
    utilization_pct = (total_expense / budget * 100) if budget > 0 else 0
    
    # Deterministic Risk Flag
    if runway < 3:
        risk_flag = "CRITICAL"
    elif runway < 6:
        risk_flag = "MODERATE"
    else:
        risk_flag = "STABLE"
        
    return {
        "budget": budget,
        "total_expense": total_expense,
        "burn_rate": burn_rate,
        "runway": round(runway, 2),
        "utilization_percent": f"{int(utilization_pct)}%",
        "risk_flag": risk_flag,
        "categories": data.get('categories', {})  # Pass through granular data
    }

if __name__ == "__main__":
    # Internal Verification with Sample Data
    test_data = {"budget": 50000, "expenses": [45000, 3500, 8000, 2000]}
    results = analyze_financials(test_data)
    print(f"Audit Results: {results}")
