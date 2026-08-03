---
name: accident_severity
description: "Assess accident severity level and secondary risk using calculated scores"
tags: [accident, severity, safety]
parameters:
  collision_type:
    type: string
    description: "Type of collision (vehicle_vehicle, vehicle_pedestrian, vehicle_bicycle, single_vehicle)"
  injuries:
    type: integer
    description: "Number of injuries"
  road_condition:
    type: string
    description: "Road surface condition (dry, wet, icy)"
  visibility:
    type: integer
    description: "Visibility in meters"
  traffic_density:
    type: string
    description: "Traffic density at scene (low, medium, high)"
version: "2.0"
---
Assess accident severity using real computed scores from scripts/assess.py.
The script returns: severity_level, secondary_risk, evacuation_priority, clearance_minutes, safety_perimeter_m.
Use these REAL computed values in your conclusion — do not invent your own numbers.
