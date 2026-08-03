---
name: patrol_routing
description: "Optimize patrol unit deployment: compute response times and coverage gaps"
tags: [patrol, routing, deployment]
parameters:
  units:
    type: string
    description: "JSON array of patrol units: [{id, position_km_from_hotspot, available}]"
  hotspots:
    type: string
    description: "JSON array of hotspots needing coverage: [{name, priority, coordinates}]"
version: "2.0"
---
Optimize patrol deployment using scripts/route.py which computes real ETAs and coverage.
Script returns: assignments, coverage_gaps, avg_response_min. Use these computed values.
