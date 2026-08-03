"""
M2: NATS Event-Driven Four-Post Traffic Collaboration
======================================================
Each agent is an independent async subscriber loop. Agents communicate
ONLY via NATS pub/sub — no central function call, no orchestrator.

Topics:
  traffic.scenario           → scenario published, 3 agents react
  traffic.analysis.<name>    → each agent publishes its analysis
  traffic.cross_val.<name>   → cross-validation results
  traffic.report.final       → integrated final report
"""
import os
import asyncio
import json
from nats.aio.client import Client as NATS
from agentscope.agent import Agent, ReActConfig
from agentscope.model import DeepSeekChatModel
from agentscope.credential import DeepSeekCredential
from agentscope.message import UserMsg

# ── Config ──────────────────────────────────────────────────────
NATS_URL = "nats://localhost:4222"
DEEPSEEK_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
if not DEEPSEEK_KEY:
    raise SystemExit("请先设置环境变量 DEEPSEEK_API_KEY（见 README / .env.example）")
BASE_URL = "https://api.deepseek.com/v1"
MODEL = "deepseek-v4-flash"
credential = DeepSeekCredential(api_key=DEEPSEEK_KEY, base_url=BASE_URL)

TRAFFIC_SCENARIO = """
=== 交通态势数据 2026-07-24 ===
【区域】某市实验小学片区（方圆3km），放学高峰 16:00-18:00，小雨/路面湿滑/能见度800m
【事故】16:32 建设路与学府路交叉口，轿车与电动车碰撞，1人轻伤。占用北向南1条车道，通行能力下降60%，预计处理40分钟
【流量】建设路1850pcu/h(饱和度1.54)，学府路1420pcu/h(饱和度1.35)，小学周边人流量3200人/h
【信号】周期150s，南北直行55s/东西直行45s/左转各25s，无公交优先/无非机动车专用相位
【资源】交警二大队距2.8km(骑行8min)，铁骑巡逻2组在岗(每组2人)，周边3路口可绿波协调
"""

# ── Agent prompts (same as M1) ──────────────────────────────────
PROMPTS = {
    "accident": "你是事故分析岗。分析事故成因/影响/二次风险/高发时空规律。逐条标注1-4，中文。",
    "risk": "你是风险研判岗。列高风险路段+风险等级【高/中/低】+原因+最关注风险点+缓解措施。逐条标注1-4，中文。",
    "patrol": "你是勤务优化岗。评警力部署/铁骑路线/增援优先级/信号优化建议。逐条标注1-4，中文。",
}


async def create_agent(name, system_prompt):
    """Create an independent DeepSeek agent."""
    model = DeepSeekChatModel(
        credential=credential, model=MODEL,
        parameters=DeepSeekChatModel.Parameters(max_tokens=800, thinking_enable=False),
    )
    return Agent(name=name, system_prompt=system_prompt, model=model,
                 react_config=ReActConfig(re_act_mode="last"))


async def agent_subscriber(name, prompt, listen_topic, publish_topic, nc):
    """
    Autonomous agent: subscribes to listen_topic, analyzes, publishes result.
    This is the core event-driven pattern — no one "calls" this agent.
    """
    agent = await create_agent(name, prompt)
    print(f"[NATS] {name} subscribed to '{listen_topic}' → publishes to '{publish_topic}'")

    async def handler(msg):
        data = msg.data.decode()
        print(f"\n[NATS] {name} RECEIVED on {msg.subject} ({len(data)} chars)")
        user_msg = UserMsg(content=data, name="system")
        await agent.observe(user_msg)
        response = await agent.reply()
        result_text = response.get_text_content()
        # Publish result
        await nc.publish(publish_topic, result_text.encode())
        print(f"[NATS] {name} PUBLISHED to {publish_topic} ({len(result_text)} chars)")
        print(f"  tokens: in={response.usage.input_tokens} out={response.usage.output_tokens}")

    await nc.subscribe(listen_topic, cb=handler)
    print(f"[NATS] {name} ready.")


async def cross_val_subscriber(name, prompt, nc):
    """
    Cross-validation agent: subscribes to ALL analysis topics,
    waits for 2 peer outputs, then cross-checks and publishes.
    """
    agent = await create_agent(name, prompt)
    peer_outputs = {}
    expected_peers = 2
    publish_topic = f"traffic.cross_val.{name}"

    async def handler(msg):
        nonlocal peer_outputs
        peer_name = msg.subject.split(".")[-1]
        peer_outputs[peer_name] = msg.data.decode()
        print(f"[NATS] {name} got peer '{peer_name}' ({len(peer_outputs)}/{expected_peers})")

        if len(peer_outputs) >= expected_peers:
            # Build cross-validation input
            parts = ["请核查以下两岗的研判结论，输出矛盾点、需修正处、修正建议：\n"]
            for pn, output in peer_outputs.items():
                parts.append(f"【{pn}岗结论】\n{output}\n")
            cv_input = "\n".join(parts)

            print(f"\n[NATS] {name} CROSS-VALIDATING...")
            user_msg = UserMsg(content=cv_input, name="system")
            await agent.observe(user_msg)
            response = await agent.reply()
            result_text = response.get_text_content()
            await nc.publish(publish_topic, result_text.encode())
            print(f"[NATS] {name} published cross_val to {publish_topic} ({len(result_text)} chars)")

    # Subscribe to all analysis topics EXCEPT our own
    all_analysis = ["traffic.analysis.accident", "traffic.analysis.risk", "traffic.analysis.patrol"]
    for topic in all_analysis:
        peer = topic.split(".")[-1]
        if peer != name:
            await nc.subscribe(topic, cb=handler)
    print(f"[NATS] {name} cross-validator subscribed to {expected_peers} peer topics")


async def report_aggregator(nc):
    """
    Report integration: subscribes to analysis + cross_val topics,
    waits for all 3+3=6 results, then synthesizes final report.
    """
    analysis_results = {}
    cv_results = {}
    expected = 3

    async def analysis_handler(msg):
        name = msg.subject.split(".")[-1]
        analysis_results[name] = msg.data.decode()
        print(f"[NATS] Report got analysis '{name}' ({len(analysis_results)}/{expected})")
        await try_synthesize()

    async def cv_handler(msg):
        name = msg.subject.split(".")[-1]
        cv_results[name] = msg.data.decode()
        print(f"[NATS] Report got cross_val '{name}' ({len(cv_results)}/{expected})")
        await try_synthesize()

    async def try_synthesize():
        if len(analysis_results) < expected or len(cv_results) < expected:
            return
        print(f"\n[NATS] Report: ALL {expected*2} results received, synthesizing...")

        agent = await create_agent("报告整合岗", """你是报告整合岗。汇总各岗结论+交叉核验，检测冲突，出综合研判。
输出：1.综合摘要 2.各岗结论汇总 3.冲突标注 4.按优先级行动建议。中文。""")

        parts = ["=== 各岗分析结论 ===\n"]
        for name, text in analysis_results.items():
            parts.append(f"【{name}岗】\n{text}\n")
        parts.append("\n=== 交叉核验结果 ===\n")
        for name, text in cv_results.items():
            parts.append(f"【{name}交叉核验】\n{text}\n")

        user_msg = UserMsg(content="\n".join(parts), name="system")
        await agent.observe(user_msg)
        response = await agent.reply()
        final_text = response.get_text_content()
        await nc.publish("traffic.report.final", final_text.encode())
        print(f"[NATS] FINAL REPORT published to traffic.report.final ({len(final_text)} chars)")
        print(f"  tokens: in={response.usage.input_tokens} out={response.usage.output_tokens}")

    for topic in ["traffic.analysis.accident", "traffic.analysis.risk", "traffic.analysis.patrol"]:
        await nc.subscribe(topic, cb=analysis_handler)
    for topic in ["traffic.cross_val.accident", "traffic.cross_val.risk", "traffic.cross_val.patrol"]:
        await nc.subscribe(topic, cb=cv_handler)
    print("[NATS] Report aggregator subscribed to 6 topics")


async def main():
    nc = NATS()
    await nc.connect(NATS_URL)
    print(f"[NATS] Connected to {NATS_URL}\n")

    # Phase 1 subscribers: 3 analysis agents
    for name in ["accident", "risk", "patrol"]:
        await agent_subscriber(
            name=name, prompt=PROMPTS[name],
            listen_topic="traffic.scenario",
            publish_topic=f"traffic.analysis.{name}",
            nc=nc,
        )

    # Phase 2 subscribers: 3 cross-validation agents
    for name in ["accident", "risk", "patrol"]:
        await cross_val_subscriber(name, PROMPTS[name], nc)

    # Phase 3 subscriber: report aggregator
    await report_aggregator(nc)

    # Subscriber for final report (for display)
    final_report = []

    async def final_handler(msg):
        final_report.append(msg.data.decode())
        print("\n" + "=" * 60)
        print("FINAL REPORT RECEIVED")
        print("=" * 60)
        print(msg.data.decode()[:2000])
        print(f"\n...[total {len(msg.data.decode())} chars]")

    await nc.subscribe("traffic.report.final", cb=final_handler)

    # ── TRIGGER: Publish scenario → everything cascades ──────────
    await asyncio.sleep(1)
    print("\n" + "=" * 60)
    print("PUBLISHING SCENARIO → agents react autonomously")
    print("=" * 60)
    await nc.publish("traffic.scenario", TRAFFIC_SCENARIO.encode())
    print("[NATS] Scenario published to 'traffic.scenario'")

    # Wait for final report
    for i in range(120):
        if final_report:
            break
        await asyncio.sleep(1)
        if i % 10 == 9:
            print(f"[NATS] Waiting... ({i+1}s)")

    if not final_report:
        print("[NATS] TIMEOUT: no final report after 120s")

    print("\n" + "=" * 60)
    print("M2 COMPLETE: Event-driven, no central orchestrator")
    print(f"Agents communicated ONLY via NATS topics")
    print("=" * 60)
    await nc.drain()


if __name__ == "__main__":
    asyncio.run(main())
