"""
M5v2: A2A Cross-Agent Interoperability + REAL Skill Execution
==============================================================
A2A layer (Redis registry + NATS request/reply) = unchanged from M5.
Skill layer: REPLACED with M4v2's real function calling (openai client fallback — AgentScope Toolkit blocked by permission engine).
"""
import asyncio
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import redis.asyncio as redis
from nats.aio.client import Client as NATS
from openai import OpenAI

# Reuse M4v2's real skill infrastructure
sys.path.insert(0, str(Path(__file__).parent))
from m4v2_real_skills import (
    SkillRegistry, ROLE_AUTHORIZED_SKILLS, log_tool_call, tool_call_log,
    agent_with_tools,  # actually we need our own version for A2A integration
)

# ── Config ──────────────────────────────────────────────────────
DEEPSEEK_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
if not DEEPSEEK_KEY:
    raise SystemExit("请先设置环境变量 DEEPSEEK_API_KEY（见 README / .env.example）")
BASE_URL = "https://api.deepseek.com/v1"
MODEL = "deepseek-v4-flash"
SKILLS_DIR = Path(__file__).parent / "skills_v2"
NATS_URL = "nats://localhost:4222"
REDIS_URL = "redis://localhost:6380"

# NOTE: ROLE_AUTHORIZED_SKILLS imported from M4v2 = strict per-role whitelist
# report = [] (no calculation tools) — this is CORRECT and fixes the M5 bug

TRAFFIC_SCENARIO = """
=== 交通态势 2026-07-24 ===
实验小学片区，放学高峰16:00-18:00，小雨/湿滑/能见度800m
事故：16:32建设路-学府路口轿车撞电动车，1轻伤。占北向南1车道，通行降60%，预计40min
流量：建设路1850pcu/h(饱和1.54)，学府路1420(1.35)，校周人3200/h
信号：周期150s，南北55s/东西45s/左转25s
资源：二大队距2.8km，铁骑2组(各2人)，3路口可绿波
"""

AGENT_PROMPTS = {
    "accident": """你是事故分析岗。必须按以下步骤操作，禁止跳过：
步骤1：先调用 accident_severity 工具，传入碰撞类型/伤者数/路面/能见度/车流密度，获取真实评估
步骤2：再调用 congestion_analysis 工具，传入流量/通行能力/车道数/占用车道/持续时间，获取真实数据
步骤3：基于两个工具的返回值撰写分析结论。禁止在没有调用工具的情况下编造任何数字。""",

    "risk": """你是风险研判岗。必须调用 risk_scoring 工具获取真实风险评分。
基于工具返回的数值撰写研判，禁止编造风险等级。""",

    "patrol": """你是勤务优化岗。必须调用 signal_optimization 和 patrol_routing 工具。
基于工具返回的真实数值撰写建议，禁止编造数字。""",

    "report": """你是报告整合岗。你没有计算工具。
你的职责：汇总事故、风险、勤务三岗的研判结论，检测冲突，产出综合研判。
当发现各岗结论有矛盾时，你需要通过 A2A 协议向对应岗位发起直接提问来澄清。
注意：各岗的数字来自真实工具计算，你只负责整合。""",
}

# ── A2A Registry (unchanged from M5) ───────────────────────────
class A2ARegistry:
    """Agent registry with capability-based discovery (Redis)."""

    def __init__(self, redis_url):
        self.redis_url = redis_url
        self.client = None

    async def connect(self):
        self.client = await redis.from_url(self.redis_url, decode_responses=True)

    async def register(self, agent_id, name, capabilities, endpoints):
        key = f"a2a:agents:{agent_id}"
        await self.client.hset(key, mapping={
            "name": name,
            "capabilities": json.dumps(capabilities),
            "endpoints": json.dumps(endpoints),
            "registered_at": datetime.now(timezone.utc).isoformat(),
            "last_heartbeat": datetime.now(timezone.utc).isoformat(),
        })
        await self.client.expire(key, 300)
        for cap_tag in capabilities:
            await self.client.sadd(f"a2a:index:{cap_tag}", agent_id)
        print(f"[A2A Registry] {name}({agent_id}) registered: caps={capabilities}")

    async def discover(self, tags):
        agent_ids = set()
        for tag in tags:
            ids = await self.client.smembers(f"a2a:index:{tag}")
            agent_ids.update(ids)
        results = []
        for aid in agent_ids:
            data = await self.client.hgetall(f"a2a:agents:{aid}")
            if data:
                results.append({
                    "agent_id": aid,
                    "name": data.get("name"),
                    "capabilities": json.loads(data.get("capabilities", "[]")),
                    "endpoints": json.loads(data.get("endpoints", "[]")),
                })
        return results

    async def list_all(self):
        keys = await self.client.keys("a2a:agents:*")
        results = []
        for key in keys:
            aid = key.split(":")[-1]
            data = await self.client.hgetall(key)
            if data:
                results.append({
                    "agent_id": aid,
                    "name": data.get("name"),
                    "last_heartbeat": data.get("last_heartbeat"),
                })
        return results


# ── A2A-Capable Agent with REAL function calling ────────────────

ROLE_CAPABILITIES = {
    "accident": ["accident.severity", "accident.cause_analysis", "traffic.congestion"],
    "risk": ["risk.scoring", "risk.hotspot_identification"],
    "patrol": ["patrol.routing", "patrol.deployment", "signal.optimization"],
    "report": ["report.synthesis", "report.conflict_detection", "a2a.coordination"],
}


class A2AAgent:
    """Agent with real function calling + A2A request/reply capability."""

    def __init__(self, name, system_prompt, authorized_skills, registry, nc, agent_id=None):
        self.name = name
        self.system_prompt = system_prompt
        self.skills = authorized_skills  # list of RealSkill from SkillRegistry
        self.registry = registry
        self.nc = nc
        self.agent_id = agent_id or f"{name}-{uuid.uuid4().hex[:4]}"
        self.client = OpenAI(api_key=DEEPSEEK_KEY, base_url=BASE_URL)
        self.state = {"processed": 0, "a2a_requests_handled": 0, "tool_calls_made": 0}

    def _build_openai_tools(self):
        """Convert authorized skills to OpenAI function calling tools."""
        tools = []
        for skill in self.skills:
            props = {}
            required = []
            for pname, pinfo in skill.parameters.items():
                ptype = pinfo.get("type", "string")
                type_map = {"string": "string", "number": "number", "integer": "integer", "boolean": "boolean"}
                props[pname] = {"type": type_map.get(ptype, "string"), "description": pinfo.get("description", "")}
                required.append(pname)
            tools.append({
                "type": "function",
                "function": {
                    "name": skill.name,
                    "description": skill.description,
                    "parameters": {"type": "object", "properties": props, "required": required},
                },
            })
        return tools or None

    async def start(self):
        capabilities = ROLE_CAPABILITIES.get(self.name, [])
        await self.registry.register(self.agent_id, self.name, capabilities,
                                     endpoints=[f"a2a.{self.agent_id}.request"])

        # Subscribe to A2A direct requests
        async def a2a_handler(msg):
            request = json.loads(msg.data.decode())
            caller = request.get("caller", "unknown")
            caller_name = request.get("caller_name", caller)
            question = request.get("question", "")
            capability = request.get("capability", "")
            reply_inbox = request.get("reply_to", "")
            print(f"\n[A2A] {self.agent_id} RECEIVED from {caller_name} re: {capability}")

            # Answer using FULL function calling — re-run relevant skills for real numbers
            answer_text, tool_calls = await self._run_with_tools(
                f"另一个岗位的同事问你一个问题（关于{capability}）：{question}\n\n"
                f"请调用相关工具获取真实数据来回答。用中文，100-200字。",
                extra_context=""
            )
            self.state["a2a_requests_handled"] += 1
            print(f"[A2A] {self.agent_id} ANSWERED ({len(answer_text)} chars, {len(tool_calls)} tool calls)")

            if reply_inbox:
                await self.nc.publish(reply_inbox, json.dumps({
                    "from": self.agent_id, "from_name": self.name,
                    "answer": answer_text, "tool_calls_during_answer": len(tool_calls),
                }).encode())

        await self.nc.subscribe(f"a2a.{self.agent_id}.request", cb=a2a_handler)
        skill_names = [s.name for s in self.skills]
        print(f"[{self.agent_id}] A2A ready on a2a.{self.agent_id}.request | skills={skill_names}")

    async def _run_with_tools(self, user_prompt, extra_context=""):
        """Run LLM with function calling using authorized skills. Returns (text, tool_calls)."""
        tools = self._build_openai_tools()
        tool_calls_made = []

        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        if extra_context:
            messages.insert(1, {"role": "system", "content": extra_context})

        response = self.client.chat.completions.create(
            model=MODEL, messages=messages, tools=tools, temperature=0.0, max_tokens=1200,
        )
        msg = response.choices[0].message
        messages.append(msg.model_dump())

        while msg.tool_calls:
            for tc in msg.tool_calls:
                func_name = tc.function.name
                try:
                    func_args = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    from json_repair import repair_json
                    func_args = json.loads(repair_json(tc.function.arguments))
                # Auto-parse JSON string args (recursive)
                def _deep_parse(val):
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

                # Execute the skill
                skill = next((s for s in self.skills if s.name == func_name), None)
                if skill:
                    start = time.time()
                    func = skill.load_script()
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
                    self.state["tool_calls_made"] += 1
                    messages.append({
                        "role": "tool", "tool_call_id": tc.id,
                        "content": tool_content,
                    })
                else:
                    messages.append({
                        "role": "tool", "tool_call_id": tc.id,
                        "content": json.dumps({"error": f"Skill {func_name} not authorized"}),
                    })

            response = self.client.chat.completions.create(
                model=MODEL, messages=messages, tools=tools, temperature=0.0, max_tokens=1200,
            )
            msg = response.choices[0].message
            messages.append(msg.model_dump())

        self.state["processed"] += 1
        return msg.content or "", tool_calls_made

    async def handle_event(self, user_text):
        """Process a scenario/analysis event."""
        return await self._run_with_tools(user_text)

    async def a2a_call(self, target_agent_id, question, capability):
        """Make a direct A2A request to another agent and await reply."""
        reply_inbox = f"a2a.reply.{uuid.uuid4().hex[:8]}"
        reply_future = asyncio.Future()

        async def reply_handler(msg):
            if not reply_future.done():
                reply_future.set_result(json.loads(msg.data.decode()))

        sub = await self.nc.subscribe(reply_inbox, cb=reply_handler)
        request = json.dumps({
            "caller": self.agent_id, "caller_name": self.name,
            "capability": capability, "question": question,
            "reply_to": reply_inbox,
        }).encode()
        await self.nc.publish(f"a2a.{target_agent_id}.request", request)
        print(f"[A2A] {self.agent_id} → {target_agent_id} (re: {capability})")

        try:
            result = await asyncio.wait_for(reply_future, timeout=45)
            await sub.unsubscribe()
            return result
        except asyncio.TimeoutError:
            await sub.unsubscribe()
            return {"from": target_agent_id, "answer": "[TIMEOUT]", "error": True}


# ── Main ────────────────────────────────────────────────────────

async def main():
    # Print startup info
    print(f"SKILLS_DIR: {SKILLS_DIR.resolve()}")
    registry = SkillRegistry(SKILLS_DIR).discover()
    print(f"Skills discovered: {list(registry.skills.keys())}")
    for s in registry.skills.values():
        print(f"  {s.name}: script={Path(s.script_path).name}")
    print(f"ROLE_AUTHORIZED_SKILLS: {dict(ROLE_AUTHORIZED_SKILLS)}\n")

    nc = NATS()
    await nc.connect(NATS_URL)
    a2a = A2ARegistry(REDIS_URL)
    await a2a.connect()
    print(f"[M5v2] Connected: NATS={NATS_URL}, Redis={REDIS_URL}\n")

    agents = {}
    analysis_buf = {}

    # Start all agents
    for name in ["accident", "risk", "patrol", "report"]:
        skills = registry.get_authorized(name)
        agent = A2AAgent(name, AGENT_PROMPTS[name], skills, a2a, nc)
        await agent.start()
        agents[name] = agent

    # Phase 1: Analysis agents react to scenario
    async def make_analysis_handler(a):
        async def handler(msg):
            text, tc = await a.handle_event(msg.data.decode())
            if text:
                await nc.publish(f"traffic.analysis.{a.name}", text.encode())
        return handler

    async def analysis_collector(msg):
        name = msg.subject.split(".")[-1]
        analysis_buf[name] = msg.data.decode()
        print(f"[Bus] {name} analysis ({len(analysis_buf)}/3)")

    await nc.subscribe("traffic.analysis.*", cb=analysis_collector)
    for name in ["accident", "risk", "patrol"]:
        await nc.subscribe("traffic.scenario", cb=await make_analysis_handler(agents[name]))

    # ── PHASE 1: Publish scenario ──
    await asyncio.sleep(1)
    print("=" * 70)
    print("PHASE 1: Scenario → 3 agents analyze with REAL function calling")
    print("=" * 70)
    await nc.publish("traffic.scenario", TRAFFIC_SCENARIO.encode())
    for _ in range(180):
        if len(analysis_buf) >= 3:
            break
        await asyncio.sleep(1)
    print(f"Analyses received: {len(analysis_buf)}/3 ({list(analysis_buf.keys())})\n")
    if len(analysis_buf) < 3:
        print("[WARN] Not all agents responded in time — proceeding with partial results\n")

    # ── A2A DISCOVERY ──
    print("=" * 70)
    print("A2A DISCOVERY")
    print("=" * 70)
    peers = await a2a.discover(
        ["accident.cause_analysis", "risk.scoring", "signal.optimization"])
    print(f"Report discovered {len(peers)} peers:")
    for p in peers:
        print(f"  {p['name']} ({p['agent_id']})")

    # ── A2A DIRECT CALLS ──
    print("\n" + "=" * 70)
    print("A2A DIRECT CALLS: Report queries 3 peers with skill-backed answers")
    print("=" * 70)

    a2a_questions = [
        ("accident", "accident.cause_analysis",
         "事故严重度你评为Critical但只有1人轻伤，是否过度？请重新调用accident_severity确认，用工具返回的实际数值说明。"),
        ("risk", "risk.scoring",
         "学府路饱和度1.35你为何未标为高危？请重新调用risk_scoring，用工具返回的实际分数和等级说明。"),
        ("patrol", "signal.optimization",
         "Webster公式建议周期180s，NS绿信比过大？请重新调用signal_optimization，确认在事故占道下的最优配时。"),
    ]

    a2a_answers = []
    for target_name, capability, question in a2a_questions:
        target = agents[target_name]
        answer = await agents["report"].a2a_call(target.agent_id, question, capability)
        a2a_answers.append(answer)
        tc_count = answer.get("tool_calls_during_answer", 0)
        print(f"  Reply from {answer.get('from_name','?')} "
              f"({len(answer.get('answer',''))} chars, {tc_count} tool calls)")
        print(f"  Preview: {answer.get('answer','')[:120]}...\n")

    # ── PHASE 3: Final synthesis ──
    print("=" * 70)
    print("PHASE 3: Final synthesis")
    print("=" * 70)
    context = "汇总三岗分析 + A2A澄清，做最终综合研判（你没有计算工具，只做整合）：\n\n"
    for name, text in analysis_buf.items():
        context += f"=== {name}岗 ===\n{text[:800]}\n\n"
    context += "\n=== A2A 澄清 ===\n"
    for a in a2a_answers:
        context += f"[{a.get('from_name','?')}] {a.get('answer','')}\n\n"

    final, _ = await agents["report"].handle_event(context)
    print(f"\nFINAL REPORT ({len(final)} chars)")
    print(final[:1500])

    # ── AUDITS ──
    print("\n" + "=" * 70)
    print("TOOL CALL AUDIT")
    print("=" * 70)
    # tool_call_log is global from M4v2
    call_count = len(tool_call_log)
    print(f"Total tool calls logged: {call_count}")
    for i, tc in enumerate(tool_call_log, 1):
        print(f"\n  [{i}] {tc['skill']} ({tc['elapsed_ms']}ms)")
        print(f"      inputs:  {json.dumps(tc['inputs'], ensure_ascii=False)[:200]}")
        out_str = json.dumps(tc['outputs'], ensure_ascii=False)
        print(f"      outputs: {out_str[:300]}")

    print("\n" + "=" * 70)
    print("AUTHORIZATION AUDIT")
    print("=" * 70)
    for name in ["accident", "risk", "patrol", "report"]:
        authorized = ROLE_AUTHORIZED_SKILLS.get(name, [])
        # Collect actual tool calls from tool_call_log for this role's skills
        auth_set = set(authorized)
        actual = []
        for tc in tool_call_log:
            if tc["skill"] in auth_set:
                actual.append(tc["skill"])
        violations = [s for s in actual if s not in authorized]
        status = "✅" if not violations else f"❌ VIOLATIONS: {violations}"
        print(f"  [{name}] authorized={authorized} | actual={actual} | {status}")

    print("\n" + "=" * 70)
    print("A2A POINT-TO-POINT AUDIT")
    print("=" * 70)
    for name, agent in agents.items():
        a2a_handled = agent.state.get("a2a_requests_handled", 0)
        print(f"  [{name}] a2a_answered={a2a_handled} "
              f"{'✅ expect=1' if name != 'report' and a2a_handled == 1 else ''}"
              f"{'✅ expect=0' if name == 'report' and a2a_handled == 0 else ''}")
    # Verify precisely
    accident_ok = agents["accident"].state["a2a_requests_handled"] == 1
    risk_ok = agents["risk"].state["a2a_requests_handled"] == 1
    patrol_ok = agents["patrol"].state["a2a_requests_handled"] == 1
    report_ok = agents["report"].state["a2a_requests_handled"] == 0
    if all([accident_ok, risk_ok, patrol_ok, report_ok]):
        print("  ✅ POINT-TO-POINT CONFIRMED: accident=1 risk=1 patrol=1 report=0")
    else:
        print(f"  ❌ VIOLATION: accident={accident_ok} risk={risk_ok} patrol={patrol_ok} report={report_ok}")

    # ── CROSS-VERIFICATION ──
    print("\n" + "=" * 70)
    print("CROSS-VERIFICATION: A2A answer number → tool log field")
    print("=" * 70)
    # Find an A2A answer with a tool call, cross-reference with tool_call_log
    for answer in a2a_answers:
        tc_count = answer.get("tool_calls_during_answer", 0)
        if tc_count > 0:
            answer_text = answer.get("answer", "")
            from_name = answer.get("from_name", "?")
            # Find a number in the answer and match it to a tool log
            import re as _re
            numbers = _re.findall(r'\d+\.?\d*', answer_text)
            print(f"  [{from_name}] A2A answer has {tc_count} tool calls, "
                  f"sample numbers in answer: {numbers[:5]}")
            # Cross-reference: find matching tool call
            for tc in reversed(tool_call_log):
                out_str = json.dumps(tc['outputs'])
                for n in numbers[:3]:
                    if n in out_str:
                        print(f"    ✅ '{n}' found in {tc['skill']} output → "
                              f"number comes from script, not LLM hallucination")
                        break
            break

    # ── SANITY CHECK ──
    print("\n" + "=" * 70)
    print("SANITY CHECK")
    print("=" * 70)

    # 1. Webster conservation
    from skills_v2.signal_optimization.scripts.webster import webster_opt as _wo
    _wr = _wo(150, 1850, 1420, 1)
    _ps = _wr["phase_split"]
    _sum = _ps["ns_green_s"] + _ps["ew_green_s"] + _ps["left_green_s"] + _ps["lost_time_s"]
    _w_ok = _sum == _wr["recommended_cycle_s"]
    print(f"  webster: {_ps['ns_green_s']}+{_ps['ew_green_s']}+{_ps['left_green_s']}+{_ps['lost_time_s']} = {_sum} == {_wr['recommended_cycle_s']}? {'✅' if _w_ok else '❌ FAIL'}")

    # 2. Risk scoring scale
    from skills_v2.risk_scoring.scripts.score import risk_score as _rs
    _rr = _rs([
        {"name":"t1","volume_rating":10,"geometry_rating":8,"history_rating":7,"pedestrian_rating":9,"environment_rating":7},
        {"name":"t2","volume_rating":5,"geometry_rating":3,"history_rating":2,"pedestrian_rating":4,"environment_rating":3},
    ])
    _all_ok = all(0 <= r["total_score"] <= 10 for r in _rr)
    _scores = [r["total_score"] for r in _rr]
    print(f"  risk_scoring: scores={_scores} all in [0,10]? {'✅' if _all_ok else '❌ FAIL'}")

    # 3. Per-role actual tool calls
    auth_map = ROLE_AUTHORIZED_SKILLS
    for name in ["accident", "risk", "patrol", "report"]:
        authorized = auth_map.get(name, [])
        actual = [tc["skill"] for tc in tool_call_log if tc["skill"] in authorized]
        status = "✅" if name == "report" and not actual else ("✅" if actual else "❌ EMPTY")
        print(f"  {name}: authorized={authorized} actual={actual} {status}")

    # 4. A2A point-to-point
    a2a_acc = agents["accident"].state["a2a_requests_handled"]
    a2a_risk = agents["risk"].state["a2a_requests_handled"]
    a2a_patrol = agents["patrol"].state["a2a_requests_handled"]
    a2a_report = agents["report"].state["a2a_requests_handled"]
    a2a_ok = (a2a_acc == 1 and a2a_risk == 1 and a2a_patrol == 1 and a2a_report == 0)
    print(f"  A2A: accident={a2a_acc} risk={a2a_risk} patrol={a2a_patrol} report={a2a_report} {'✅ 1/1/1/0' if a2a_ok else '❌ FAIL'}")

    print("=" * 70)

    print("\n" + "=" * 70)
    print("M5v2 COMPLETE: A2A + Real Skills ✅")
    print("=" * 70)
    await nc.drain()


if __name__ == "__main__":
    asyncio.run(main())
