"""
Traffic congestion saturation analysis — deterministic calculation.
Computes V/C ratio, LOS (A-F), queue length, dissipation time.
"""
import sys, json


def analyze_saturation(flow_rate_pcu, capacity_pcu=1200, lanes_total=2, lanes_blocked=0, incident_duration_min=40):
    """Calculate congestion metrics. ALL values computed, not estimated by LLM."""
    # Effective capacity after lane blockage
    effective_lanes = max(1, lanes_total - lanes_blocked)
    effective_capacity = capacity_pcu * effective_lanes / lanes_total
    capacity_drop_pct = round((1 - effective_capacity / capacity_pcu) * 100, 1)

    # Saturation ratio (V/C)
    vc_ratio = round(flow_rate_pcu / effective_capacity, 3)

    # Level of Service (HCM-based)
    if vc_ratio < 0.35:
        los = "A"
    elif vc_ratio < 0.55:
        los = "B"
    elif vc_ratio < 0.75:
        los = "C"
    elif vc_ratio < 0.85:
        los = "D"
    elif vc_ratio < 1.0:
        los = "E"
    else:
        los = "F"

    # Congestion level classification
    if vc_ratio < 0.6:
        cong_level = "Free-flow"
    elif vc_ratio < 0.85:
        cong_level = "Moderate"
    elif vc_ratio < 1.0:
        cong_level = "Heavy"
    else:
        cong_level = "Gridlock"

    # Queue length estimation (m) — shockwave theory simplified
    # Q = (arrival_rate - departure_rate) * time * vehicle_spacing
    arrival = flow_rate_pcu / 60  # pcu/min
    departure = effective_capacity / 60  # pcu/min
    queue_vehicles = max(0, (arrival - departure) * incident_duration_min)
    queue_length_m = round(queue_vehicles * 6.5)  # 6.5m avg spacing

    # Dissipation time after incident cleared
    if departure > 0:
        dissipation_minutes = round(queue_length_m / (departure * 6.5 * 0.8), 1)
    else:
        dissipation_minutes = 999

    # Bottleneck type
    if lanes_blocked > 0:
        bottleneck = "incident"
    elif vc_ratio > 1.0:
        bottleneck = "demand"
    elif vc_ratio > 0.85:
        bottleneck = "signal"
    else:
        bottleneck = "geometry"

    # ── SANITY ASSERTIONS ──
    assert vc_ratio >= 0, f"vc_ratio must be >= 0, got {vc_ratio}"
    assert los in "ABCDEF", f"Invalid LOS: {los}"
    assert effective_lanes >= 1, f"effective_lanes must be >= 1, got {effective_lanes}"
    assert queue_length_m >= 0, f"queue_length must be >= 0, got {queue_length_m}"

    return {
        "saturation_ratio": vc_ratio,
        "los_level": los,
        "congestion_level": cong_level,
        "effective_capacity_pcu": round(effective_capacity, 1),
        "capacity_drop_pct": capacity_drop_pct,
        "queue_length_m": queue_length_m,
        "queue_vehicles": round(queue_vehicles, 1),
        "dissipation_minutes": dissipation_minutes,
        "bottleneck_type": bottleneck,
        "inputs": {
            "flow_rate_pcu": flow_rate_pcu,
            "capacity_pcu": capacity_pcu,
            "lanes_total": lanes_total,
            "lanes_blocked": lanes_blocked,
            "incident_duration_min": incident_duration_min,
        },
    }


if __name__ == "__main__":
    # Quick test
    result = analyze_saturation(1850, 1200, 2, 1, 40)
    print(json.dumps(result, indent=2))
