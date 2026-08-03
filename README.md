# verifiable-urban-traffic-agents

**A multi-agent prototype for urban traffic management in which the language model never
invents a number — every quantitative result is computed by a deterministic skill and
independently verified.**

[中文说明 / Chinese version](README.zh-CN.md)

A working prototype in which four **peer** LLM agents — accident analysis, risk
assessment, patrol optimisation and report integration — collaborate on urban traffic
incidents with **no supervisor agent anywhere**. Each post runs its own DeepSeek model
instance and reaches other posts only through a message bus.

The design constraint that shaped everything here: **the language model must not invent
numbers.** Quantitative results are produced by deterministic Python scripts that the
model invokes through function calling; the model decides *which* computation to run and
how to interpret it, never what the answer is.

---

## Why this is not just another agent demo

Most LLM "tool use" demos paste the tool description into the prompt and let the model
answer in natural language. That looks identical in the transcript — and is completely
fake, because the model is still guessing the arithmetic.

This repository contains the failed version of exactly that mistake (made, detected, and
fixed during development), and the corrected design:

| | Approach | Result |
|---|---|---|
| ✗ first attempt | skill text injected into the prompt | model **invented** plausible-looking numbers |
| ✓ current design | `SKILL.md` + real `scripts/*.py`, executed via `importlib.exec_module` after a function call | numbers are **computed**, reproducible and auditable |

Correctness was then established three independent ways:

1. **Hand recomputation** — outputs recalculated manually from the same inputs.
2. **Counterfactual test** — a constant inside a skill script was changed; the agent's
   output moved accordingly, proving the script (not the prompt) drives the result.
3. **Hot-swap test** — a new skill directory was added with **zero code changes**; the
   registry picked it up at runtime.

---

## Milestones

Each script is self-contained and runnable on its own.

| File | What it demonstrates | Notes |
|---|---|---|
| `m1_traffic_demo.py` | AgentScope 2.0.5 + DeepSeek. Parallel assessment → cross-verification → integration. 7 real API calls per run. | Baseline; carries the AgentScope integration. |
| `m2_nats_demo.py` | NATS publish/subscribe. `main` publishes `traffic.scenario` **once**; everything else cascades through subscriptions. | The four subscribers are async tasks in one process, not four OS processes. |
| `m3_dapr_agents.py` | Resident agents with persisted state (`agent:state:*`) and kill-and-restart recovery. | Dapr itself could not be installed in the build environment; Redis + NATS reproduce the pattern. Substitution is deliberate and documented. |
| `m4v2_real_skills.py` + `skills_v2/` | The pluggable skill layer: six skills, each `SKILL.md` + `scripts/*.py`, invoked by DeepSeek function calling and really executed. Per-post capability whitelist. | The core contribution of this repo. |
| `m5v2_a2a_real_skills.py` | Genuine agent-to-agent messaging: Redis capability index + per-agent NATS subject `a2a.<id>.request` + one-shot reply inbox. Audit confirms each post answered exactly the requests addressed to it. | Falls back to the raw `openai` client — AgentScope's Toolkit did not work here, so **M1**, not this file, is the AgentScope demonstration. |

## Skills

Six deterministic skills under `skills_v2/`, each a `SKILL.md` (description, parameter
schema, units) plus the script that implements it:

`signal_optimization` (Webster cycle & split) · `congestion_analysis` (saturation) ·
`risk_scoring` · `patrol_routing` · `accident_severity` · `spillback_risk`

Two real bugs were found by the verification process above and fixed:

- **`signal_optimization/scripts/webster.py`** — in the oversaturated branch the total
  flow ratio `Y` was clamped to 0.95 while the per-phase ratio was left unclamped, so
  numerator and denominator disagreed and the split produced a 344 s green inside a
  180 s cycle. Now split by the original ratio: 107 + 46 + 15 + 12 = 180.
- **`risk_scoring/scripts/score.py`** — factors are a 1–10 rating scale, but the model
  passed raw pcu/h and pedestrian counts, yielding `total_score = 1035.85` labelled
  "Critical" on a 10-point scale. Now raises `ValueError` outside `[0, 10]`, and the
  scale is documented in `SKILL.md`.

---

## Running it

```bash
pip install -r requirements.txt -i https://pypi.org/simple
```

Set your DeepSeek key (never commit it — see `.env.example`):

```bash
export DEEPSEEK_API_KEY="sk-your-key-here"
```

M2 onwards need a message bus; M3 onwards also need Redis:

```bash
docker run -d --name nats-server -p 4222:4222 nats:latest
```

```bash
docker run -d --name traffic-redis -p 6380:6379 redis:latest
```

Then run any milestone directly:

```bash
python m4v2_real_skills.py
```

`*.log` files are real captured runs, kept as evidence of the verification described
above (API keys redacted).

---

## Known limitations

Stated plainly rather than hidden:

- **The tool-execution loop has no `try/except`** around `func(**parsed_args)`
  (`m4v2_real_skills.py`). If the model omits a required parameter, the `TypeError`
  escapes to the NATS error handler and that post's analysis dies silently. This
  actually happened to the accident post during an M5v2 run. The fix is to catch it and
  return the error text to the model as the tool result so it can retry.
- **M2's four subscribers share one process**, so it demonstrates the pub/sub pattern
  rather than true process isolation.
- **M3 substitutes Redis for Dapr.** The resident-agent, persisted-state and recovery
  behaviours are reproduced; the specific runtime is not.
- Scenarios are synthetic. No proprietary or production traffic data is included in this
  repository.

## Environment notes

- DeepSeek base URL `https://api.deepseek.com/v1`, model `deepseek-v4-flash`
  (`deepseek-chat` is retired).
- Verified on Python 3.12.
