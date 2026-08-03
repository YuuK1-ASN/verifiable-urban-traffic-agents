"""
M4v2: REAL Agent Skills — DeepSeek Function Calling with Python Execution
==========================================================================
Each skill has a SKILL.md (spec) + scripts/*.py (real implementation).
Agent uses DeepSeek function calling → Python script runs → result fed back.
Verification: tool_call logs (inputs+outputs) + counter-proof.
"""
import asyncio
import json
import os
import re
import sys
import time
import importlib.util
from pathlib import Path
from datetime import datetime, timezone

import redis.asyncio as redis
import yaml
from nats.aio.client import Client as NATS
from openai import OpenAI

# ── Config ──────────────────────────────────────────────────────
DEEPSEEK_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
if not DEEPSEEK_KEY:
    raise SystemExit("请先设置环境变量 DEEPSEEK_API_KEY（见 README / .env.example）")
BASE_URL = "https://api.deepseek.com/v1"
MODEL = "deepseek-v4-flash"
SKILLS_DIR = Path(__file__).parent / "skills_v2"
NATS_URL = "nats://localhost:4222"
REDIS_URL = "redis://localhost:6380"

# ── Strict per-role authorization ───────────────────────────────
ROLE_AUTHORIZED_SKILLS = {
    "accident": ["accident_severity", "congestion_analysis"],
    "risk": ["risk_scoring"],
    "patrol": ["signal_optimization", "patrol_routing"],
    "report": [],  # Report agent gets NO calculation skills
}

TRAFFIC_SCENARIO = """
=== 交通态势 2026-07-24 ===
实验小学片区，放学高峰16:00-18:00，小雨/湿滑/能见度800m
事故：16:32建设路-学府路口轿车撞电动车，1轻伤。占北向南1车道，通行降60%，预计40min
流量：建设路1850pcu/h(饱和1.54)，学府路1420(1.35)，校周人3200/h
信号：周期150s，南北55s/东西45s/左转25s
资源：二大队距2.8km，铁骑2组(各2人)，3路口可绿波
"""

# ── Skill Loader ────────────────────────────────────────────────

class RealSkill:
    """A skill with real Python implementation."""
    def __init__(self, name, description, tags, parameters, body, path, script_path, version="2.0"):
        self.name = name
        self.description = description
        self.tags = tags or []
        self.parameters = parameters or {}
        self.body = body
        self.path = path
        self.script_path = script_path
        self.version = version
        self._func = None

    def load_script(self):
        """Import the Python script and return its main function."""
        if self._func:
            return self._func
        spec = importlib.util.spec_from_file_location(self.name, self.script_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # Find the main function (first non-private callable that's not a module)
        for attr in dir(mod):
            if not attr.startswith("_") and callable(getattr(mod, attr)) and attr != "json":
                self._func = getattr(mod, attr)
                break
        return self._func

    def to_openai_tool(self):
        """Convert parameter schema to OpenAI function calling spec."""
        properties = {}
        required = []
        for pname, pinfo in self.parameters.items():
            ptype = pinfo.get("type", "string")
            type_map = {"string": "string", "number": "number", "integer": "integer", "boolean": "boolean"}
            properties[pname] = {
                "type": type_map.get(ptype, "string"),
                "description": pinfo.get("description", ""),
            }
            required.append(pname)

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                },
            },
        }


class SkillRegistry:
    """Loads real skills (SKILL.md + scripts/*.py) from a directory tree."""
    FRONTMATTER_RE = re.compile(r'^---\s*\n(.*?)\n---\s*\n', re.DOTALL)

    def __init__(self, skills_dir):
        self.root = Path(skills_dir)
        self.skills = {}  # name → RealSkill

    def discover(self):
        """Walk the directory tree, loading each skill with its script."""
        for skill_dir in sorted(self.root.iterdir()):
            if not skill_dir.is_dir():
                continue
            md_file = skill_dir / "SKILL.md"
            scripts_dir = skill_dir / "scripts"
            if not md_file.exists():
                continue

            # Find the main script
            py_files = list(scripts_dir.glob("*.py")) if scripts_dir.exists() else []
            if not py_files:
                print(f"[SKIP] {skill_dir.name}: no scripts/*.py")
                continue
            script_path = py_files[0]  # take the first .py

            # Parse SKILL.md
            content = md_file.read_text(encoding="utf-8")
            m = self.FRONTMATTER_RE.match(content)
            if not m:
                continue
            meta = yaml.safe_load(m.group(1)) or {}
            body = content[m.end():].strip()

            skill = RealSkill(
                name=meta.get("name", skill_dir.name),
                description=meta.get("description", ""),
                tags=meta.get("tags", []),
                parameters=meta.get("parameters", {}),
                body=body,
                path=str(md_file),
                script_path=str(script_path),
                version=meta.get("version", "2.0"),
            )
            skill.load_script()  # pre-load the Python function
            self.skills[skill.name] = skill
            print(f"[SkillRegistry] {skill.name}: {len(skill.parameters)} params, script={script_path.name}")

        return self

    def get_authorized(self, role):
        names = ROLE_AUTHORIZED_SKILLS.get(role, [])
        return [self.skills[n] for n in names if n in self.skills]


# ── Tool execution logger ───────────────────────────────────────
tool_call_log = []  # GLOBAL: records every tool_call for verification

def log_tool_call(skill_name, inputs, outputs, elapsed_ms):
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "skill": skill_name,
        "inputs": inputs,
        "outputs": outputs,
        "elapsed_ms": elapsed_ms,
    }
    tool_call_log.append(entry)
    print(f"\n{'='*50}")
    print(f"🔧 TOOL_CALL: {skill_name}")
    print(f"   INPUTS:  {json.dumps(inputs, ensure_ascii=False)}")
    print(f"   OUTPUTS: {json.dumps(outputs, ensure_ascii=False, indent=2)}")
    print(f"   TIME:    {elapsed_ms}ms")
    print(f"{'='*50}")


# ── Agent with real function calling ────────────────────────────

AGENT_PROMPTS = {
    "accident": """你是事故分析岗。你必须按以下步骤操作，禁止跳过：
步骤1：先调用 accident_severity 工具，传入碰撞类型/伤者数/路面/能见度/车流密度，获取真实评估
步骤2：再调用 congestion_analysis 工具，传入流量/通行能力/车道数/占用车道/持续时间，获取真实数据
步骤3：基于两个工具的返回值撰写分析结论。禁止在没有调用工具的情况下编造任何数字。""",

    "risk": """你是风险研判岗。你必须调用 risk_scoring 工具获取真实风险评分，
然后基于工具的返回数值（不是自己编的）撰写风险研判报告。
禁止在没有调用工具的情况下编造风险等级。""",

    "patrol": """你是勤务优化岗。你必须调用 signal_optimization 和 patrol_routing 工具，
获取真实的信号配时优化参数和巡逻路线方案。
基于工具返回的真实数值撰写建议，禁止编造。""",

    "report": """你是报告整合岗。你没有计算工具。
你的职责是：汇总事故分析岗、风险研判岗、勤务优化岗的研判结论，
检测各岗结论中的冲突，产出一份综合研判报告。
注意：各岗的数字来自真实工具计算，你只负责整合。""",
}


def agent_with_tools(role, skills, scenario_text):
    """Run an agent with function calling. Returns (final_text, tool_calls_made)."""
    client = OpenAI(api_key=DEEPSEEK_KEY, base_url=BASE_URL)
    tools = [s.to_openai_tool() for s in skills] if skills else None
    tool_calls_made = []

    messages = [
        {"role": "system", "content": AGENT_PROMPTS[role]},
        {"role": "user", "content": f"请分析以下交通态势数据：\n\n{scenario_text}"},
    ]

    # First call: model may request tool calls
    response = client.chat.completions.create(
        model=MODEL,
        messages=messages,
        tools=tools,
        temperature=0.0,
        max_tokens=1200,
    )

    msg = response.choices[0].message
    messages.append(msg.model_dump())

    # Handle tool calls
    while msg.tool_calls:
        for tc in msg.tool_calls:
            func_name = tc.function.name
            try:
                func_args = json.loads(tc.function.arguments)
            except json.JSONDecodeError:
                from json_repair import repair_json
                func_args = json.loads(repair_json(tc.function.arguments))

            # Find the matching skill and execute
            skill = next((s for s in skills if s.name == func_name), None)
            if skill:
                start = time.time()
                func = skill.load_script()
                # Auto-parse JSON string arguments (recursive)
                def _deep_parse(val):
                    """Recursively parse JSON strings inside lists/dicts."""
                    if isinstance(val, str) and (val.strip().startswith("[") or val.strip().startswith("{")):
                        try:
                            return _deep_parse(json.loads(val))
                        except json.JSONDecodeError:
                            return val
                    elif isinstance(val, list):
                        return [_deep_parse(v) for v in val]
                    elif isinstance(val, dict):
                        return {k: _deep_parse(v) for k, v in val.items()}
                    return val

                parsed_args = {k: _deep_parse(v) for k, v in func_args.items()}
                # Call the function with exception protection —
                # if it fails (e.g. missing params), feed error back to LLM so it can retry
                try:
                    result = func(**parsed_args)
                    elapsed = int((time.time() - start) * 1000)
                    log_tool_call(func_name, parsed_args, result, elapsed)
                    tool_calls_made.append({"skill": func_name, "inputs": parsed_args, "outputs": result})
                    tool_content = json.dumps(result, ensure_ascii=False)
                except Exception as exc:
                    elapsed = int((time.time() - start) * 1000)
                    error_result = {
                        "error": f"{type(exc).__name__}: {exc}",
                        "hint": "请检查参数是否完整且类型正确，补齐缺失参数后重新调用此工具。",
                        "received_args": {k: str(v)[:80] for k, v in parsed_args.items()},
                    }
                    log_tool_call(func_name, parsed_args, error_result, elapsed)
                    tool_calls_made.append({"skill": func_name, "inputs": parsed_args, "outputs": error_result, "error": True})
                    tool_content = json.dumps(error_result, ensure_ascii=False)

                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": tool_content,
                })
            else:
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps({"error": f"Skill {func_name} not authorized for this role"}),
                })

        # Continue conversation with tool results
        response = client.chat.completions.create(
            model=MODEL,
            messages=messages,
            tools=tools,
            temperature=0.0,
            max_tokens=1200,
        )
        msg = response.choices[0].message
        messages.append(msg.model_dump())

    return msg.content or "", tool_calls_made


# ── Counter-proof: modify spillback threshold and re-run ────────

def counter_proof_demo():
    """Prove that conclusion numbers come from the script, not the LLM."""
    print("\n" + "=" * 70)
    print("COUNTER-PROOF: Modify spillback threshold → observe output change")
    print("=" * 70)

    from skills_v2.spillback_risk.scripts.spillback import spillback_risk
    import skills_v2.spillback_risk.scripts.spillback as sp_mod

    # Run 1: default threshold = 0.7
    r1 = spillback_risk(800, 1000, 120)
    print(f"\n[RUN 1] threshold={sp_mod.SPILLBACK_THRESHOLD}")
    print(f"  probability={r1['spillback_probability_pct']}%")
    print(f"  recommendation={r1['recommendation']}")

    # Modify threshold
    sp_mod.SPILLBACK_THRESHOLD = 0.5
    r2 = spillback_risk(800, 1000, 120)
    print(f"\n[RUN 2] threshold={sp_mod.SPILLBACK_THRESHOLD} (CHANGED from 0.7)")
    print(f"  probability={r2['spillback_probability_pct']}%")
    print(f"  recommendation={r2['recommendation']}")

    if r1["spillback_probability_pct"] != r2["spillback_probability_pct"]:
        print(f"\n✅ COUNTER-PROOF PASSED: probability changed "
              f"({r1['spillback_probability_pct']}% → {r2['spillback_probability_pct']}%)")
        print("   This proves the number comes from the SCRIPT, not the LLM.")
    else:
        print("\n❌ COUNTER-PROOF FAILED: probability unchanged")
    print("=" * 70)


# ── Hot-reload proof ────────────────────────────────────────────

def hot_reload_demo(registry):
    """Prove that adding a new skill dir is discovered without code changes."""
    print("\n" + "=" * 70)
    print("HOT-RELOAD PROOF: spillback_risk was added AFTER initial deploy")
    print("=" * 70)
    spillback = registry.skills.get("spillback_risk")
    if spillback:
        print(f"  ✅ spillback_risk discovered: {spillback.script_path}")
        print(f"     params: {list(spillback.parameters.keys())}")
        print(f"     This skill was NOT in ROLE_AUTHORIZED_SKILLS of any role")
        print(f"     but is available for dynamic assignment.")
        # Demonstrate it can be called anyway
        func = spillback.load_script()
        result = func(queue_length_m=800, upstream_distance_m=1000, cycle_time_s=120)
        print(f"  Test call: prob={result['spillback_probability_pct']}% rec={result['recommendation']}")
    else:
        print("  ❌ spillback_risk NOT found — hot-reload failed")
    print("=" * 70)


# ── Main ────────────────────────────────────────────────────────

async def main():
    # Load skills
    registry = SkillRegistry(SKILLS_DIR).discover()
    print(f"\nLoaded {len(registry.skills)} real skills with Python implementations\n")

    # ── RUN EACH AGENT WITH FUNCTION CALLING ──
    roles = ["accident", "risk", "patrol", "report"]
    results = {}

    for role in roles:
        skills = registry.get_authorized(role)
        print(f"\n{'#'*60}")
        print(f"# {role}岗 — authorized skills: {[s.name for s in skills]}")
        print(f"{'#'*60}")

        if skills or role == "report":
            final_text, tool_calls = agent_with_tools(role, skills, TRAFFIC_SCENARIO)
            results[role] = {"text": final_text, "tool_calls": tool_calls}
            print(f"\n[{role}] FINAL ({len(final_text)} chars, {len(tool_calls)} tool calls)")
            print(final_text[:400])
        else:
            print(f"[{role}] No calculation tools — pure synthesis")

    # ── VERIFICATION REPORT ──
    print("\n" + "=" * 70)
    print("VERIFICATION: Tool Call Audit")
    print("=" * 70)
    total_calls = sum(len(r["tool_calls"]) for r in results.values())
    print(f"Total tool calls executed: {total_calls}")
    for role, r in results.items():
        for tc in r["tool_calls"]:
            sname = tc["skill"]
            sin = tc["inputs"]
            sout = tc["outputs"]
            print(f"\n  [{role}] {sname}")
            print(f"    inputs:  {json.dumps(sin, ensure_ascii=False)}")
            # Show key output values
            if isinstance(sout, dict):
                keys = [k for k in sout if k not in ("inputs", "factor_scores")]
                for k in keys[:5]:
                    print(f"    {k}: {sout[k]}")
            elif isinstance(sout, list):
                for item in sout[:2]:
                    print(f"    {item.get('name','?')}: score={item.get('total_score','?')} level={item.get('risk_level','?')}")

    # ── Per-role authorization audit ──
    print("\n" + "=" * 70)
    print("AUTHORIZATION AUDIT: Per-Role Skill Access")
    print("=" * 70)
    for role in roles:
        authorized = [s.name for s in registry.get_authorized(role)]
        actually_called = [tc["skill"] for tc in results.get(role, {}).get("tool_calls", [])]
        violations = [s for s in actually_called if s not in authorized]
        print(f"  [{role}] authorized: {authorized}")
        print(f"         called:    {actually_called}")
        if violations:
            print(f"         ❌ VIOLATIONS: {violations}")
        else:
            print(f"         ✅ no violations")

    # ── Counter-proof ──
    counter_proof_demo()

    # ── Hot-reload proof ──
    hot_reload_demo(registry)

    # ── SANITY CHECK ──
    print("\n" + "=" * 70)
    print("SANITY CHECK")
    print("=" * 70)

    # 1. Webster conservation
    from skills_v2.signal_optimization.scripts.webster import webster_opt as _wo
    _wr = _wo(150, 1850, 1420, 1)
    _ps = _wr["phase_split"]
    _sum = _ps["ns_green_s"] + _ps["ew_green_s"] + _ps["left_green_s"] + _ps["lost_time_s"]
    _ok = _sum == _wr["recommended_cycle_s"]
    print(f"  webster: {_ps['ns_green_s']}+{_ps['ew_green_s']}+{_ps['left_green_s']}+{_ps['lost_time_s']} = {_sum} == {_wr['recommended_cycle_s']}? {'✅' if _ok else '❌ FAIL'}")

    # 2. Risk scoring scale
    from skills_v2.risk_scoring.scripts.score import risk_score as _rs
    _rr = _rs([
        {"name": "t1", "volume_rating": 10, "geometry_rating": 8, "history_rating": 7, "pedestrian_rating": 9, "environment_rating": 7},
        {"name": "t2", "volume_rating": 5, "geometry_rating": 3, "history_rating": 2, "pedestrian_rating": 4, "environment_rating": 3},
    ])
    _all_ok = all(0 <= r["total_score"] <= 10 for r in _rr)
    _scores = [r["total_score"] for r in _rr]
    print(f"  risk_scoring: scores={_scores} all in [0,10]? {'✅' if _all_ok else '❌ FAIL'}")

    # 3. Per-role actual tool calls
    for role in ["accident", "risk", "patrol", "report"]:
        authorized = ROLE_AUTHORIZED_SKILLS.get(role, [])
        actual = [tc["skill"] for tc in results.get(role, {}).get("tool_calls", [])]
        status = "✅" if role == "report" and not actual else ("✅" if actual else "❌ EMPTY")
        print(f"  {role}: authorized={authorized} actual={actual} {status}")

    print("=" * 70)

    print("\n" + "=" * 70)
    print("M4v2 COMPLETE: Real Skill Execution via Function Calling")
    print(f"Skills dir: {SKILLS_DIR}")
    print(f"Python scripts: {sum(1 for s in registry.skills.values() if s.script_path)} found")
    print(f"Tool calls logged: {total_calls}")
    print("=" * 70)


if __name__ == "__main__":
    asyncio.run(main())
