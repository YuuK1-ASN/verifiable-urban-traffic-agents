---
name: congestion_analysis
description: "Analyze traffic congestion: compute saturation, LOS, queue length from flow data"
tags: [congestion, analysis, traffic]
parameters:
  flow_rate_pcu:
    type: number
    description: "Current traffic flow in PCU/hour"
  capacity_pcu:
    type: number
    description: "Road capacity in PCU/hour (default 1200 for urban arterial)"
  lanes_total:
    type: integer
    description: "Total number of lanes in this direction"
  lanes_blocked:
    type: integer
    description: "Number of lanes blocked by incident"
  incident_duration_min:
    type: integer
    description: "Estimated incident duration in minutes"
version: "2.0"
---
Analyze congestion using REAL computed values from scripts/saturation.py.
The script returns: saturation_ratio, los_level, queue_length_m, dissipation_minutes, bottleneck_type.
Use these computed values in your conclusion.
