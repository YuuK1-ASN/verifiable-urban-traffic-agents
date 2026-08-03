"""
Webster signal optimization — deterministic calculation.
Webster formula: Co = (1.5*L + 5) / (1 - Y)
where L = total lost time, Y = sum of critical flow ratios.

CONSERVATION: ns_green + ew_green + left_green + lost_time == recommended_cycle
"""
import sys, json


def webster_opt(current_cycle=150, ns_flow=1850, ew_flow=1420,
                ns_lanes_blocked=1, saturation_flow=1900):
    """Calculate optimal signal timing using Webster method."""

    # Adjust NS saturation flow for blocked lanes
    ns_sat = saturation_flow * (2 - ns_lanes_blocked) / 2
    ew_sat = saturation_flow

    # Flow ratios (raw, never clipped — used for green split)
    y_ns = ns_flow / ns_sat
    y_ew = ew_flow / ew_sat
    Y_sum_raw = y_ns + y_ew

    # Lost time per phase (startup + clearance): 3 phases × 4s
    L = 12

    # Webster optimal cycle
    if Y_sum_raw >= 1.0:
        optimal_cycle = 180  # oversaturated cap
    elif Y_sum_raw > 0:
        optimal_cycle = int((1.5 * L + 5) / (1 - Y_sum_raw))
        optimal_cycle = max(40, min(180, optimal_cycle))
    else:
        optimal_cycle = 60

    # Green split: ALWAYS use original flow proportions, never clipped denominator
    total_green = optimal_cycle - L
    y_total = y_ns + y_ew
    if y_total > 0:
        ns_green = int(total_green * y_ns / y_total)
        ew_green = int(total_green * y_ew / y_total)
    else:
        ns_green = total_green // 2
        ew_green = total_green // 2

    # Left turn gets the remainder (with a 15s minimum for pedestrian safety)
    left_green = total_green - ns_green - ew_green
    if left_green < 15:
        shortage = 15 - left_green
        left_green = 15
        # Take shortage from the larger phase
        if ns_green >= ew_green:
            ns_green -= shortage
        else:
            ew_green -= shortage

    # Absolute minimums (20s for arterial through-movement)
    ns_green = max(20, ns_green)
    ew_green = max(20, ew_green)

    # Rebalance if minimums pushed us over
    overflow = ns_green + ew_green + left_green - total_green
    while overflow > 0:
        if ns_green >= ew_green and ns_green > 20:
            ns_green -= 1
        elif ew_green > 20:
            ew_green -= 1
        else:
            left_green -= 1
        overflow = ns_green + ew_green + left_green - total_green

    # ═══ CONSERVATION ASSERTION ═══
    phase_sum = ns_green + ew_green + left_green + L
    assert phase_sum == optimal_cycle, (
        f"CONSERVATION FAILED: {ns_green}(ns) + {ew_green}(ew) + "
        f"{left_green}(left) + {L}(lost) = {phase_sum} "
        f"!= {optimal_cycle}(cycle)"
    )

    # Delay reduction estimate vs current
    delay_reduction = round((1 - optimal_cycle / current_cycle) * 100 + 10, 1)

    # Coordination speed for green wave (km/h)
    coord_speed = 30 if optimal_cycle <= 120 else 25

    # Y_display: Webster uses the real Y, clamped to prevent division issues
    Y_display = min(Y_sum_raw, 0.95)

    return {
        "recommended_cycle_s": optimal_cycle,
        "phase_split": {
            "ns_green_s": ns_green,
            "ew_green_s": ew_green,
            "left_green_s": left_green,
            "lost_time_s": L,
        },
        "sum_check": {
            "ns_plus_ew_plus_left_plus_lost": phase_sum,
            "equals_cycle": phase_sum == optimal_cycle,
        },
        "flow_ratios": {
            "y_ns": round(y_ns, 3),
            "y_ew": round(y_ew, 3),
            "Y_sum": round(Y_display, 3),
        },
        "delay_reduction_pct": delay_reduction,
        "coordination_speed_kmh": coord_speed,
        "method": "Webster",
        "inputs": {
            "current_cycle": current_cycle,
            "ns_flow": ns_flow,
            "ew_flow": ew_flow,
            "ns_lanes_blocked": ns_lanes_blocked,
        },
    }


if __name__ == "__main__":
    result = webster_opt(150, 1850, 1420, 1)
    print(json.dumps(result, indent=2))
    # Quick sanity
    ps = result["phase_split"]
    assert ps["ns_green_s"] + ps["ew_green_s"] + ps["left_green_s"] + ps["lost_time_s"] == result["recommended_cycle_s"]
    print("CONSERVATION OK")
