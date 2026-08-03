"""
Multi-factor risk scoring — deterministic weighted composite.
ALL inputs are 1-10 RATINGS (not raw measurements).
Weights: Volume×0.3 + Geometry×0.2 + History×0.2 + Pedestrian×0.15 + Environment×0.15
Scale: 1=best, 10=worst. Critical >= 8.0, High >= 6.0, Medium >= 4.0, Low < 4.0
"""
import sys, json

# Valid range for all factor ratings
MIN_RATING, MAX_RATING = 0, 10


def risk_score(locations):
    """Score each location using 1-10 factor ratings. All inputs validated."""
    weights = {
        "volume_rating": 0.30,
        "geometry_rating": 0.20,
        "history_rating": 0.20,
        "pedestrian_rating": 0.15,
        "environment_rating": 0.15,
    }
    factor_keys = list(weights.keys())

    results = []
    for i, loc in enumerate(locations):
        # ═══ Defensive: if loc is a JSON string, parse it ═══
        if isinstance(loc, str):
            try:
                import json as _json
                loc = _json.loads(loc)
            except Exception:
                raise ValueError(
                    f"Location[{i}] is a string but not valid JSON: {loc[:100]}. "
                    f"Expected a dict with keys: {factor_keys}"
                )
        if not isinstance(loc, dict):
            raise ValueError(
                f"Location[{i}] must be a dict, got {type(loc).__name__}: {str(loc)[:100]}. "
                f"Expected dict with keys like: {factor_keys}"
            )

        # Extract ratings — use the new key names, fall back to old keys
        ratings = {}
        for key in factor_keys:
            val = loc.get(key)
            if val is None:
                # Fallback: try old key names for backward compat
                old_map = {
                    "volume_rating": "volume_pcu",
                    "geometry_rating": "geometry_complexity",
                    "history_rating": "incident_history_30d",
                    "pedestrian_rating": "vulnerable_users",
                    "environment_rating": "env_factor",
                }
                val = loc.get(old_map[key], 5)

            # ── INPUT VALIDATION: no silent clamp ──
            if not isinstance(val, (int, float)):
                raise ValueError(
                    f"Location[{i}] '{loc.get('name', '?')}': "
                    f"factor '{key}' must be a number, got {type(val).__name__} = {val}. "
                    f"All factors must be 1-10 ratings (not raw measurements like PCU or headcount)."
                )
            if val < MIN_RATING or val > MAX_RATING:
                raise ValueError(
                    f"Location[{i}] '{loc.get('name', '?')}': "
                    f"factor '{key}' = {val} is outside valid range [{MIN_RATING}, {MAX_RATING}]. "
                    f"All factors must be 1-10 ratings. "
                    f"Hint: for volume, convert PCU via: rating = min(10, max(1, round(pcu / 200))). "
                    f"For pedestrians, use: rating = min(10, max(1, round(count / 500)))."
                )
            ratings[key] = val

        score = round(sum(ratings[k] * weights[k] for k in factor_keys), 2)

        # Find top contributing factor
        top_factor = max(ratings, key=ratings.get)

        # Risk level (thresholds are on the 0-10 composite)
        if score >= 8.0:
            level = "Critical"
        elif score >= 6.0:
            level = "High"
        elif score >= 4.0:
            level = "Medium"
        else:
            level = "Low"

        results.append({
            "name": loc.get("name", "unknown"),
            "total_score": score,
            "score_range": f"{MIN_RATING}-{MAX_RATING}",
            "risk_level": level,
            "top_factor": top_factor,
            "factor_ratings": ratings,
        })

    results.sort(key=lambda x: x["total_score"], reverse=True)

    # ── SANITY ASSERTION ──
    for r in results:
        assert MIN_RATING <= r["total_score"] <= MAX_RATING, (
            f"SCALE VIOLATION: {r['name']} scored {r['total_score']}, "
            f"expected {MIN_RATING}-{MAX_RATING}"
        )

    return results


if __name__ == "__main__":
    demo_locations = [
        {"name": "建设路-学府路交叉口", "volume_rating": 10, "geometry_rating": 8,
         "history_rating": 7, "pedestrian_rating": 9, "environment_rating": 7},
        {"name": "建设路北向南路段", "volume_rating": 10, "geometry_rating": 5,
         "history_rating": 5, "pedestrian_rating": 3, "environment_rating": 7},
        {"name": "学府路东向西路段", "volume_rating": 9, "geometry_rating": 4,
         "history_rating": 4, "pedestrian_rating": 9, "environment_rating": 7},
        {"name": "实验小学周边500m", "volume_rating": 7, "geometry_rating": 7,
         "history_rating": 6, "pedestrian_rating": 10, "environment_rating": 7},
    ]
    result = risk_score(demo_locations)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    # Verify scale
    for r in result:
        assert 0 <= r["total_score"] <= 10, f"SCALE VIOLATION: {r['name']} = {r['total_score']}"
    print("SCALE OK: all scores in [0, 10]")
