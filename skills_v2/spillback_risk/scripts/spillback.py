"""
Spillback risk calculation — deterministic.
Estimates probability that queue overflows to upstream intersection.
CONSTANT_OVERRIDE_TEST: Change SPILLBACK_THRESHOLD from 0.7 to 0.5 for counter-proof.
"""
import sys, json

# ── THIS CONSTANT IS THE COUNTER-PROOF TARGET ──
SPILLBACK_THRESHOLD = 0.7  # <-- Change to 0.5 for counter-proof test
# ─────────────────────────────────────────────────


def spillback_risk(queue_length_m, upstream_distance_m, cycle_time_s):
    """Calculate spillback probability and blockage estimate."""

    if upstream_distance_m <= 0:
        return {"error": "upstream_distance must be positive"}

    # Queue reach ratio: how close the queue is to the upstream intersection
    reach_ratio = round(queue_length_m / upstream_distance_m, 3)

    # Spillback probability
    if reach_ratio >= SPILLBACK_THRESHOLD:
        prob = round(min(100, (reach_ratio - SPILLBACK_THRESHOLD + 0.3) * 100), 1)
    else:
        prob = round(max(0, (reach_ratio / SPILLBACK_THRESHOLD) * 50), 1)

    # Estimated minutes until blockage (at current growth rate)
    if reach_ratio >= 1.0:
        blockage_min = 0  # already blocked
    elif reach_ratio > 0:
        growth_rate = queue_length_m / max(1, cycle_time_s)
        remaining_dist = upstream_distance_m - queue_length_m
        blockage_min = round(max(0, remaining_dist / max(1, growth_rate)), 1)
    else:
        blockage_min = 999

    # Recommendation
    if prob >= 70:
        rec = "IMMEDIATE: deploy officer upstream to prevent gridlock"
    elif prob >= 40:
        rec = "WARNING: monitor upstream, prepare diversion signage"
    elif prob >= 15:
        rec = "WATCH: notify upstream signal controller"
    else:
        rec = "OK: no immediate action needed"

    # ── SANITY ASSERTIONS ──
    assert 0 <= prob <= 100, f"probability must be 0-100, got {prob}"
    assert reach_ratio > 0, f"reach_ratio must be > 0, got {reach_ratio}"
    assert blockage_min >= 0, f"blockage_min must be >= 0, got {blockage_min}"

    return {
        "spillback_probability_pct": prob,
        "reach_ratio": reach_ratio,
        "estimated_blockage_minutes": blockage_min,
        "recommendation": rec,
        "threshold_used": SPILLBACK_THRESHOLD,
        "inputs": {
            "queue_length_m": queue_length_m,
            "upstream_distance_m": upstream_distance_m,
            "cycle_time_s": cycle_time_s,
        },
    }


if __name__ == "__main__":
    result = spillback_risk(800, 1000, 120)
    print(json.dumps(result, indent=2))
