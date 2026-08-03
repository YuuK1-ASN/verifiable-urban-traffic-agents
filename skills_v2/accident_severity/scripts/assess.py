"""
Accident severity assessment — deterministic calculation.
Run: python assess.py <collision_type> <injuries> <road_condition> <visibility> <traffic_density>
"""
import sys, json


def severity_level(collision_type, injuries, road_condition, visibility, traffic_density):
    """Returns deterministic severity assessment. ALL values are CALCULATED."""
    # Base severity by collision type
    type_scores = {
        "vehicle_pedestrian": 9,
        "vehicle_bicycle": 7,
        "vehicle_vehicle": 5,
        "single_vehicle": 3,
    }
    base = type_scores.get(collision_type, 5)

    # Injury modifier: +1 per injury, max +4
    injury_mod = min(injuries, 4)

    # Road condition modifier
    road_mod = {"icy": 3, "wet": 2, "dry": 0}.get(road_condition, 0)

    # Visibility modifier
    if visibility < 200:
        vis_mod = 3
    elif visibility < 500:
        vis_mod = 2
    elif visibility < 1000:
        vis_mod = 1
    else:
        vis_mod = 0

    # Traffic density modifier
    density_mod = {"high": 3, "medium": 2, "low": 0}.get(traffic_density, 0)

    total = base + injury_mod + road_mod + vis_mod + density_mod

    # Severity classification
    if total >= 14:
        level = "Critical"
    elif total >= 10:
        level = "Serious"
    elif total >= 6:
        level = "Moderate"
    else:
        level = "Minor"

    # Secondary risk (higher road+density+visibility = higher secondary risk)
    secondary = road_mod + density_mod + vis_mod
    if secondary >= 6:
        secondary_risk = "High"
    elif secondary >= 3:
        secondary_risk = "Medium"
    else:
        secondary_risk = "Low"

    # Evacuation priority
    if level in ("Critical", "Serious"):
        priority = "Immediate"
    elif level == "Moderate" and secondary_risk == "High":
        priority = "Urgent"
    else:
        priority = "Routine"

    # Clearance estimate (minutes)
    clearance = 20 + (injuries * 10) + (10 if road_condition == "icy" else 5 if road_condition == "wet" else 0)

    # Safety perimeter (meters)
    perimeter = 50 + (visibility // 10) + (50 if traffic_density == "high" else 0)

    # ── SANITY ASSERTIONS ──
    assert collision_type in ("vehicle_vehicle", "vehicle_pedestrian", "vehicle_bicycle", "single_vehicle"), \
        f"Invalid collision_type: {collision_type}"
    assert injuries >= 0, f"injuries must be >= 0, got {injuries}"
    assert road_condition in ("dry", "wet", "icy"), f"Invalid road_condition: {road_condition}"
    assert visibility > 0, f"visibility must be > 0, got {visibility}"
    assert traffic_density in ("low", "medium", "high"), f"Invalid traffic_density: {traffic_density}"
    assert level in ("Minor", "Moderate", "Serious", "Critical"), f"Invalid level: {level}"
    assert secondary_risk in ("Low", "Medium", "High"), f"Invalid secondary_risk: {secondary_risk}"

    return {
        "severity_level": level,
        "severity_score": total,
        "secondary_risk": secondary_risk,
        "secondary_score": secondary,
        "evacuation_priority": priority,
        "clearance_minutes": clearance,
        "safety_perimeter_m": perimeter,
        "inputs": {
            "collision_type": collision_type,
            "injuries": injuries,
            "road_condition": road_condition,
            "visibility": visibility,
            "traffic_density": traffic_density,
        },
    }


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) == 5:
        result = severity_level(args[0], int(args[1]), args[2], int(args[3]), args[4])
        print(json.dumps(result, indent=2))
    else:
        # Default demo
        result = severity_level("vehicle_bicycle", 1, "wet", 800, "high")
        print(json.dumps(result, indent=2))
