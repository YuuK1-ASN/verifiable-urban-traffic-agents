"""
M1: Traffic Four-Post Agent Collaboration Demo
===============================================
4 independent DeepSeek agents (Accident Analysis, Risk Assessment,
Patrol Optimization, Report Integration) collaborate via message passing
on a simulated traffic scenario. No central orchestrator.
"""
import asyncio
import json
import os

from agentscope.agent import Agent, ReActConfig, ModelConfig
from agentscope.model import DeepSeekChatModel
from agentscope.credential import DeepSeekCredential
from agentscope.message import Msg, TextBlock, UserMsg

# ── DeepSeek config ──────────────────────────────────────────────
DEEPSEEK_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
if not DEEPSEEK_KEY:
    raise SystemExit("请先设置环境变量 DEEPSEEK_API_KEY（见 README / .env.example）")
BASE_URL = "https://api.deepseek.com/v1"
MODEL = "deepseek-v4-flash"

credential = DeepSeekCredential(api_key=DEEPSEEK_KEY, base_url=BASE_URL)

# ── Sample traffic scenario (fake data) ──────────────────────────
TRAFFIC_SCENARIO = """
=== 交通态势数据 2026-07-24 ===

【区域概况】
- 区域：某市实验小学片区（方圆3km）
- 时段：放学高峰 16:00-18:00
- 天气：小雨，路面湿滑，能见度800m

【事故报告】
- 16:32 建设路与学府路交叉口，一辆轿车与电动车碰撞，1人轻伤
- 事故占用北向南2条车道中的1条，通行能力下降60%
- 事故处理预计需40分钟

【交通流量】
- 建设路（北向南）：流量 1850 pcu/h（常态 1200），饱和度1.54
- 学府路（东向西）：流量 1420 pcu/h（常态 1050），饱和度1.35
- 实验小学周边500m范围人流量约 3200 人/h（家长接送+学生放学）

【信号配时现状】
- 建设路-学府路口：周期150s，南北直行55s，东西直行45s，左转各25s
- 无公交优先，无非机动车专用相位

【周边资源】
- 交警二大队距事故点 2.8km（骑行8min）
- 铁骑巡逻组2组在岗（每组2人）
- 周边3个路口可绿波协调
"""

# ── Agent definitions ────────────────────────────────────────────

ACCIDENT_PROMPT = """你是"事故分析岗"。职责：分析交通事故的规律、成因、高发时空特征。
针对给定交通态势数据，请输出：

1. 事故类型与成因分析
2. 事故对周边交通的影响评估
3. 是否有二次事故风险
4. 事故高发时空规律（如果数据不足以判断，请说明"数据不足"）

输出格式：用中文，逐条标注 1-4，每条约100-200字。"""

RISK_PROMPT = """你是"风险研判岗"。职责：识别高风险点位并给出风险等级。
针对给定交通态势数据，请输出：

1. 高风险路段/路口列表及其风险等级（高/中/低）
2. 风险原因分析（流量、天气、道路条件等）
3. 最需要关注的风险点（给出坐标/描述）
4. 建议的风险缓解措施

输出格式：用中文，逐条标注 1-4。风险等级统一用【高】【中】【低】标注。"""

PATROL_PROMPT = """你是"勤务优化岗"。职责：评价警力投放有效性，给出部署优化建议。
针对给定交通态势数据，请输出：

1. 当前警力部署评估（是否充足、是否在关键位置）
2. 铁骑巡逻组最优派遣路线建议
3. 是否需要增援及增援优先级
4. 信号配时临时优化建议（如有必要）

输出格式：用中文，逐条标注 1-4，每条约100-200字。"""

REPORT_PROMPT = """你是"报告整合岗"。职责：汇总事故分析岗、风险研判岗、勤务优化岗的结论，
检查冲突，产出综合研判报告。

注意：
- 你只负责整合，不替代各岗重新分析
- 如果各岗结论有矛盾，必须明确指出冲突
- 如果某岗结论不充分，必须标注"信息不足"

请输出：
1. 综合研判摘要（200字以内）
2. 各岗核心结论汇总（每个1-2句）
3. 跨岗位交叉核验结果（一致性检查，标出冲突）
4. 综合行动建议（按优先级排序）
"""


async def run_agent(name, system_prompt, user_message):
    """Run a single agent with its own LLM instance."""
    model = DeepSeekChatModel(
        credential=credential,
        model=MODEL,
        parameters=DeepSeekChatModel.Parameters(
            max_tokens=1024,
            thinking_enable=False,
        ),
    )
    agent = Agent(
        name=name,
        system_prompt=system_prompt,
        model=model,
        react_config=ReActConfig(re_act_mode="last"),
    )
    msg = UserMsg(content=user_message, name="system")
    await agent.observe(msg)
    response = await agent.reply()
    return response


async def run_phase1(scenario):
    """Phase 1: Three agents independently analyze the scenario."""
    print("=" * 60)
    print("PHASE 1: 三岗并行研判")
    print("=" * 60)

    tasks = [
        run_agent("事故分析岗", ACCIDENT_PROMPT, scenario),
        run_agent("风险研判岗", RISK_PROMPT, scenario),
        run_agent("勤务优化岗", PATROL_PROMPT, scenario),
    ]

    results = await asyncio.gather(*tasks)

    for i, (name, result) in enumerate(zip(
        ["事故分析岗", "风险研判岗", "勤务优化岗"], results
    )):
        content = result.get_text_content()
        print(f"\n── {name} ──")
        print(content)
        print(f"[{name} tokens: in={result.usage.input_tokens}, out={result.usage.output_tokens}]")

    return dict(zip(["accident", "risk", "patrol"], results))


async def run_cross_validation(phase1_results, scenario):
    """Phase 2: Each agent reviews the other two's outputs for conflicts."""
    print("\n" + "=" * 60)
    print("PHASE 2: 交叉核验（各岗互查）")
    print("=" * 60)

    names = ["事故分析岗", "风险研判岗", "勤务优化岗"]
    cv_tasks = []

    for i, (name, prompt) in enumerate(zip(names, [ACCIDENT_PROMPT, RISK_PROMPT, PATROL_PROMPT])):
        other_outputs = []
        for j, other_name in enumerate(names):
            if i != j:
                other_outputs.append(
                    f"【{other_name}的结论】\n{phase1_results[['accident','risk','patrol'][j]].get_text_content()}"
                )
        cv_input = (
            f"请核查以下两岗的研判结论，输出你发现的问题、矛盾或不一致之处。\n\n"
            f"{chr(10).join(other_outputs)}\n\n"
            f"原始场景数据：\n{scenario}\n\n"
            f"请以核查报告格式输出："
            f"1. 你发现的具体矛盾点（逐条列出）\n"
            f"2. 你认为哪些结论需要修正\n"
            f"3. 你的修正建议"
        )
        cv_tasks.append(run_agent(name, prompt, cv_input))

    cv_results = await asyncio.gather(*cv_tasks)

    for name, result in zip(names, cv_results):
        content = result.get_text_content()
        print(f"\n── {name} 交叉核验 ──")
        print(content[:500] + ("..." if len(content) > 500 else ""))

    return cv_results


async def run_phase3(phase1_results, cv_results, scenario):
    """Phase 3: Report Integration agent synthesizes everything."""
    print("\n" + "=" * 60)
    print("PHASE 3: 报告整合岗综合研判")
    print("=" * 60)

    # Build the synthesis input
    names_map = {"accident": "事故分析岗", "risk": "风险研判岗", "patrol": "勤务优化岗"}
    parts = ["以下是各岗的研判结论：\n"]
    for key, name in names_map.items():
        parts.append(f"【{name}】\n{phase1_results[key].get_text_content()}\n")

    cv_names = ["事故分析岗", "风险研判岗", "勤务优化岗"]
    parts.append("\n以下是交叉核验结果：\n")
    for name, cv in zip(cv_names, cv_results):
        parts.append(f"【{name}的交叉核验】\n{cv.get_text_content()}\n")

    parts.append(f"\n原始场景（仅供参照）：\n{scenario}")

    synthesis_input = "\n".join(parts)

    result = await run_agent("报告整合岗", REPORT_PROMPT, synthesis_input)
    content = result.get_text_content()
    print(content)
    print(f"[报告整合岗 tokens: in={result.usage.input_tokens}, out={result.usage.output_tokens}]")

    return result


async def main():
    print("=" * 60)
    print("M1: 交通四岗协作研判 Demo")
    print("4 independent DeepSeek agents (no central orchestrator)")
    print(f"Model: {MODEL} @ {BASE_URL}")
    print("=" * 60)

    # Phase 1: Parallel analysis
    p1 = await run_phase1(TRAFFIC_SCENARIO)

    # Phase 2: Cross-validation
    cv = await run_cross_validation(p1, TRAFFIC_SCENARIO)

    # Phase 3: Integration
    final = await run_phase3(p1, cv, TRAFFIC_SCENARIO)

    print("\n" + "=" * 60)
    print("ALL PHASES COMPLETE")
    print("=" * 60)
    print(f"\nAgent calls: 3 (Phase1) + 3 (Phase2) + 1 (Phase3) = 7 total")
    print("All 7 calls = independent DeepSeek API invocations")
    print("No central orchestrator — flow was: broadcast → parallel → cross-review → synthesize")


if __name__ == "__main__":
    asyncio.run(main())
