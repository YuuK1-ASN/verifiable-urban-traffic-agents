---
name: risk_scoring
description: "Score and rank traffic risk points using computed multi-factor weighted scoring (1-10 scale)"
tags: [risk, scoring, safety]
parameters:
  locations:
    type: string
    description: "JSON array of locations to score. Each location needs 1-10 RATINGS (not raw numbers): volume_rating (1-10, convert PCU via rating=min(10,max(1,round(pcu/200)))), geometry_rating (1-10, 10=most complex), history_rating (1-10, 10=30d incidents>10), pedestrian_rating (1-10, convert via rating=min(10,max(1,round(count/500)))), environment_rating (1-10, 10=icy/fog<200m). ALL must be numbers in 0-10 range."
version: "2.1"
---
Score risk using scripts/score.py which computes real weighted composite scores on 0-10 scale.
CRITICAL: All input factors must be 1-10 RATINGS, not raw measurements.
Volume: convert pcu/h → rating (e.g. 1850pcu → rating=9 or 10)
Pedestrians: convert headcount → rating (e.g. 3200 → rating=6 or 7)
The script RAISES ValueError if inputs are out of range. Do NOT pass raw PCU or headcount values.
