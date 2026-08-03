---
name: signal_optimization
description: "Optimize traffic signal timing using Webster method with real computation"
tags: [signal, optimization, control]
parameters:
  current_cycle:
    type: integer
    description: "Current signal cycle length in seconds"
  ns_flow:
    type: integer
    description: "North-South flow rate in PCU/hour"
  ew_flow:
    type: integer
    description: "East-West flow rate in PCU/hour"
  ns_lanes_blocked:
    type: integer
    description: "Number of lanes blocked on NS approach (0 if none)"
version: "2.0"
---
Optimize signal timing using scripts/webster.py with Webster formula.
Script returns: optimal_cycle, ns_green, ew_green, delay_reduction_pct, coordination_speed_kmh.
Use computed values. Do NOT invent your own signal timing numbers.
