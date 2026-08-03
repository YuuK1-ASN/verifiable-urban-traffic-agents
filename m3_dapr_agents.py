"""
M3: Dapr-Style Resident Agents with State Persistence
======================================================
Architecture (VOLTTRON-mapped):
  Redis  → Historian (state store, restart recovery)
  NATS   → Message Bus (pub/sub, event-driven)
  Agents → Analysis/Control (resident, autonomous)

Each agent is a LONG-RUNNING process that:
  1. Subscribes to NATS topics (event-driven)
  2. Persists state to Redis after every operation
  3. On restart, recovers last state from Redis
  4. Operates continuously — no one-shot scripts
"""
import asyncio
import json
import os
import signal
import sys
import time
import uuid
from datetime import datetime, timezone

import redis.asyncio as redis
from nats.aio.client import Client as NATS
from agentscope.agent import Agent, ReActConfig
from agentscope.model import DeepSeekChatModel
from agentscope.credential import DeepSeekCredential
from agentscope.message import UserMsg

# ── Infrastructure config ───────────────────────────────────────
NATS_URL = "nats://localhost:4222"
REDIS_URL = "redis://localhost:6380"
DEEPSEEK_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
if not DEEPSEEK_KEY:
    raise SystemExit("请先设置环境变量 DEEPSEEK_API_KEY（见 README / .env.example）")
BASE_URL = "https://api.deepseek.com/v1"
MODEL = "deepseek-v4-flash"
credential = DeepSeekCredential(api_key=DEEPSEEK_KEY, base_url=BASE_URL)

TRAFFIC_SCENARIO = """
=== 交通态势 2026-07-24 ===
实验小学片区，放学高峰16:00-18:00，小雨/湿滑/能见度800m
事故：16:32建设路-学府路口轿车撞电动车，1轻伤。占北向南1车道，通行降60%，预计40min
流量：建设路1850pcu/h(饱和1.54)，学府路1420(1.35)，校周人3200/h
信号：周期150s，南北55s/东西45s/左转25s，无公交优先/无非机专用相位
资源：二大队距2.8km(骑行8min)，铁骑2组(各2人)，3路口可绿波
"""

PROMPTS = {
    "accident": "事故分析岗：分析事故成因/影响/二次风险/高发规律。条目标注1-4，中文。",
    "risk": "风险研判岗：列高风险点+等级【高/中/低】+原因+措施。条目标注1-4，中文。",
    "patrol": "勤务优化岗：评警力部署/铁骑路线/增援/信号优化。条目标注1-4，中文。",
    "report": "报告整合岗：汇总三岗+交叉核验+冲突检测+优先级行动建议。中文。",
}


class DaprState:
    """Redis-backed state store — the 'Historian' in VOLTTRON terms."""

    def __init__(self, redis_url):
        self.redis_url = redis_url
        self.client = None

    async def connect(self):
        self.client = await redis.from_url(self.redis_url, decode_responses=True)

    async def save(self, agent_id, data):
        key = f"agent:state:{agent_id}"
        await self.client.hset(key, mapping={
            "data": json.dumps(data, ensure_ascii=False),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        await self.client.expire(key, 86400 * 7)  # TTL 7 days

    async def load(self, agent_id):
        key = f"agent:state:{agent_id}"
        raw = await self.client.hgetall(key)
        if not raw:
            return None
        return {
            "data": json.loads(raw.get("data", "{}")),
            "updated_at": raw.get("updated_at"),
        }

    async def log_event(self, agent_id, event_type, payload):
        """Audit log — persists every agent action."""
        entry = json.dumps({
            "agent": agent_id,
            "event": event_type,
            "payload": str(payload)[:500],
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }, ensure_ascii=False)
        await self.client.lpush(f"agent:log:{agent_id}", entry)
        await self.client.ltrim(f"agent:log:{agent_id}", 0, 99)  # keep last 100

    async def get_log(self, agent_id, count=10):
        entries = await self.client.lrange(f"agent:log:{agent_id}", 0, count - 1)
        return [json.loads(e) for e in entries]


class ResidentAgent:
    """
    A Dapr-style resident agent.
    - Subscribes to NATS topic(s) for input
    - Processes with its own DeepSeek LLM instance
    - Publishes results to NATS
    - Saves state + audit log to Redis (Historian)
    - On restart, recovers last state from Redis
    """

    def __init__(self, name, system_prompt, state_store, nc, agent_id=None):
        self.name = name
        self.system_prompt = system_prompt
        self.state_store = state_store
        self.nc = nc
        self.agent_id = agent_id or f"{name}-{uuid.uuid4().hex[:6]}"
        self.agent = None
        self.state = {"status": "initializing", "processed": 0, "last_result": None}
        self.running = False

    async def start(self):
        """Initialize agent and recover state from Redis."""
        print(f"[{self.agent_id}] Starting {self.name}...")

        # Build DeepSeek model
        model = DeepSeekChatModel(
            credential=credential, model=MODEL,
            parameters=DeepSeekChatModel.Parameters(max_tokens=800, thinking_enable=False),
        )
        self.agent = Agent(name=self.name, system_prompt=self.system_prompt, model=model,
                           react_config=ReActConfig(re_act_mode="last"))

        # Recover state from Redis (Historian)
        saved = await self.state_store.load(self.agent_id)
        if saved:
            self.state = saved["data"]
            print(f"[{self.agent_id}] STATE RECOVERED: processed={self.state['processed']}, "
                  f"saved_at={saved['updated_at']}")
        else:
            await self.state_store.save(self.agent_id, self.state)
            print(f"[{self.agent_id}] Fresh start — no prior state")

        self.running = True
        await self.state_store.log_event(self.agent_id, "agent_started", self.state)

    async def handle_event(self, msg):
        """Process an incoming NATS message — the agent's core loop."""
        if not self.running:
            return

        start = time.time()
        print(f"\n[{self.agent_id}] RECEIVED '{msg.subject}' ({len(msg.data)} bytes)")

        # Build context from state (carries memory across restarts)
        context = msg.data.decode()
        if self.state.get("last_result"):
            context = (f"[Note: you previously analyzed a similar scenario. "
                       f"Your last conclusion was: {self.state['last_result'][:200]}]\n\n"
                       + context)

        # Invoke LLM
        user_msg = UserMsg(content=context, name="system")
        await self.agent.observe(user_msg)
        response = await self.agent.reply()
        result_text = response.get_text_content()

        # Update and persist state
        self.state["processed"] += 1
        self.state["last_result"] = result_text[:500]
        self.state["last_topic"] = msg.subject
        self.state["last_tokens_in"] = response.usage.input_tokens
        self.state["last_tokens_out"] = response.usage.output_tokens
        await self.state_store.save(self.agent_id, self.state)
        await self.state_store.log_event(self.agent_id, "processed_event", {
            "topic": msg.subject, "elapsed_ms": int((time.time() - start) * 1000)
        })

        print(f"[{self.agent_id}] Processed in {time.time()-start:.1f}s "
              f"(#{self.state['processed']}) tokens={response.usage.input_tokens}/{response.usage.output_tokens}")
        return result_text

    async def stop(self):
        self.running = False
        await self.state_store.save(self.agent_id, self.state)
        await self.state_store.log_event(self.agent_id, "agent_stopped", self.state)
        print(f"[{self.agent_id}] Stopped. Final state saved.")


async def resident_worker(name, prompt, listen_topics, publish_topic, state_store, nc):
    """
    A resident agent worker — stays alive, processes events as they arrive.
    This is the Dapr 'app' pattern: subscribe → process → publish → persist.
    """
    agent = ResidentAgent(name, prompt, state_store, nc)
    await agent.start()

    async def handler(msg):
        result = await agent.handle_event(msg)
        if result and publish_topic:
            actual_topic = publish_topic
            if "{name}" in publish_topic:
                actual_topic = publish_topic.replace("{name}", name)
            await nc.publish(actual_topic, result.encode())
            print(f"[{agent.agent_id}] PUBLISHED → {actual_topic}")

    # Subscribe to all listen topics
    for topic in listen_topics:
        await nc.subscribe(topic, cb=handler)
        print(f"[{agent.agent_id}] SUBSCRIBED to '{topic}'")

    print(f"[{agent.agent_id}] Resident agent '{name}' RUNNING")
    return agent


# ── State audit: show agent history from Redis ──────────────────

async def show_agent_history(state_store, agent_ids):
    """Display each agent's audit log from the Historian."""
    print("\n" + "=" * 60)
    print("HISTORIAN AUDIT (Redis state store)")
    print("=" * 60)
    for aid in agent_ids:
        state = await state_store.load(aid)
        if state:
            print(f"\n[{aid}]")
            print(f"  State: processed={state['data'].get('processed',0)}, "
                  f"saved={state['updated_at']}")
        log = await state_store.get_log(aid, count=3)
        for entry in log:
            print(f"  [{entry['timestamp']}] {entry['event']}")


# ── Main ────────────────────────────────────────────────────────

async def main():
    # Connect to infrastructure (Dapr building blocks)
    nc = NATS()
    await nc.connect(NATS_URL)
    state_store = DaprState(REDIS_URL)
    await state_store.connect()
    print(f"[M3] Connected: NATS={NATS_URL}, Redis={REDIS_URL}")

    # Start 3 analysis agents as resident workers
    analyses = {}
    for name in ["accident", "risk", "patrol"]:
        agent = await resident_worker(
            name=name, prompt=PROMPTS[name],
            listen_topics=["traffic.scenario"],
            publish_topic=f"traffic.analysis.{{name}}",
            state_store=state_store, nc=nc,
        )
        analyses[name] = agent

    # Start report agent
    report_agent = await resident_worker(
        name="report", prompt=PROMPTS["report"],
        listen_topics=["traffic.analysis.accident", "traffic.analysis.risk",
                       "traffic.analysis.patrol"],
        publish_topic="traffic.report.final",
        state_store=state_store, nc=nc,
    )

    # Collector for final report
    analysis_buf = {}
    final_done = asyncio.Event()

    async def analysis_collector(msg):
        name = msg.subject.split(".")[-1]
        analysis_buf[name] = msg.data.decode()
        print(f"[Collector] {name} analysis received ({len(analysis_buf)}/3)")

    async def final_handler(msg):
        print("\n" + "=" * 60)
        print("FINAL REPORT (event-driven, Dapr-style)")
        print("=" * 60)
        print(msg.data.decode()[:2000])
        final_done.set()

    await nc.subscribe("traffic.analysis.*", cb=analysis_collector)
    await nc.subscribe("traffic.report.final", cb=final_handler)

    # Publish scenario → cascade starts
    await asyncio.sleep(1)
    print("\n>>> Publishing scenario to NATS...")
    await nc.publish("traffic.scenario", TRAFFIC_SCENARIO.encode())

    # Wait for completion
    try:
        await asyncio.wait_for(final_done.wait(), timeout=120)
    except asyncio.TimeoutError:
        print("\n[TIMEOUT] Some agents may still be processing")

    # Show Historian audit
    all_ids = [a.agent_id for a in analyses.values()] + [report_agent.agent_id]
    await show_agent_history(state_store, all_ids)

    # ── SIMULATE RESTART RECOVERY ──
    print("\n" + "=" * 60)
    print("RESTART RECOVERY TEST: kill & restart accident agent")
    print("=" * 60)
    accident = analyses["accident"]
    old_id = accident.agent_id
    old_state = dict(accident.state)
    print(f"[TEST] Stopping {old_id} (processed={old_state['processed']})...")
    await accident.stop()

    # Simulate restart — new agent with same ID recovers state
    print(f"[TEST] Restarting with same agent_id={old_id}...")
    restarted = ResidentAgent("accident", PROMPTS["accident"], state_store, nc, agent_id=old_id)
    await restarted.start()
    print(f"[TEST] Restored state: processed={restarted.state['processed']}, "
          f"last_result={'present' if restarted.state.get('last_result') else 'MISSING'}")

    # Verdict
    if restarted.state["processed"] == old_state["processed"]:
        print("\n✅ RESTART RECOVERY VERIFIED: state persisted & recovered correctly")
    else:
        print(f"\n❌ STATE MISMATCH: old={old_state['processed']} new={restarted.state['processed']}")

    print("\n" + "=" * 60)
    print("M3 COMPLETE: Resident agents + Redis Historian + NATS PubSub")
    print("Pattern: Dapr State Store + Dapr PubSub (no Dapr sidecar needed)")
    print("=" * 60)

    await nc.drain()


if __name__ == "__main__":
    asyncio.run(main())
