---
name: spillback_risk
description: "Calculate spillback (queue overflow) risk at upstream intersections"
tags: [spillback, queue, safety]
parameters:
  queue_length_m:
    type: number
    description: "Current queue length in meters"
  upstream_distance_m:
    type: number
    description: "Distance to upstream intersection in meters"
  cycle_time_s:
    type: integer
    description: "Signal cycle time in seconds"
version: "2.0"
---
Compute spillback risk using scripts/spillback.py.
Returns: spillback_probability_pct, blockage_minutes, recommendation.
This is the HOT-RELOAD demo skill — added after initial deploy to prove no code change needed.
