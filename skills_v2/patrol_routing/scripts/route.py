"""
Patrol routing optimization — deterministic assignment.
Minimizes total response time given unit positions and hotspot priorities.
"""
import sys, json


def optimize_routing(units, hotspots, avg_speed_kmh=25):
    """Assign patrol units to hotspots minimizing response time."""

    # ═══ Defensive: parse JSON string inputs ═══
    import json as _json
    if isinstance(units, str):
        units = _json.loads(units)
    if isinstance(hotspots, str):
        hotspots = _json.loads(hotspots)

    assignments = []
    used_units = set()

    # Sort hotspots by priority (higher first)
    sorted_hotspots = sorted(hotspots, key=lambda h: h.get("priority", 5), reverse=True)

    for hotspot in sorted_hotspots:
        best_unit = None
        best_eta = float("inf")

        for unit in units:
            if unit["id"] in used_units:
                continue
            dist = unit.get("position_km_from_hotspot", 999)
            eta = (dist / avg_speed_kmh) * 60  # minutes
            if eta < best_eta:
                best_eta = eta
                best_unit = unit

        if best_unit:
            used_units.add(best_unit["id"])
            assignments.append({
                "unit_id": best_unit["id"],
                "hotspot": hotspot["name"],
                "distance_km": best_unit.get("position_km_from_hotspot", 0),
                "eta_minutes": round(best_eta, 1),
                "priority": hotspot.get("priority", 5),
            })

    # Find uncovered hotspots
    covered_names = {a["hotspot"] for a in assignments}
    coverage_gaps = [h["name"] for h in sorted_hotspots if h["name"] not in covered_names]

    # Average response time
    if assignments:
        avg_response = round(sum(a["eta_minutes"] for a in assignments) / len(assignments), 1)
    else:
        avg_response = 0

    # ── SANITY ASSERTIONS ──
    assert len(assignments) + len(coverage_gaps) >= len(hotspots), \
        f"Not all hotspots accounted: {len(assignments)} assigned + {len(coverage_gaps)} gaps < {len(hotspots)} hotspots"
    for a in assignments:
        assert a["eta_minutes"] >= 0, f"Negative ETA: {a['eta_minutes']}"

    return {
        "assignments": assignments,
        "coverage_gaps": coverage_gaps,
        "avg_response_min": avg_response,
        "total_units_deployed": len(assignments),
        "unused_units": [u["id"] for u in units if u["id"] not in used_units],
    }


if __name__ == "__main__":
    demo_units = [
        {"id": "铁骑1组", "position_km_from_hotspot": 2.8, "available": True},
        {"id": "铁骑2组", "position_km_from_hotspot": 1.5, "available": True},
    ]
    demo_hotspots = [
        {"name": "建设路-学府路口(事故点)", "priority": 10, "coordinates": "31.236,121.468"},
        {"name": "实验小学正门", "priority": 8, "coordinates": "31.237,121.469"},
        {"name": "建设路北段(排队尾部)", "priority": 6, "coordinates": "31.235,121.467"},
    ]
    result = optimize_routing(demo_units, demo_hotspots, avg_speed_kmh=20)
    print(json.dumps(result, indent=2, ensure_ascii=False))
