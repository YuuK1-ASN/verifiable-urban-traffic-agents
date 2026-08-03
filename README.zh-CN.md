# verifiable-urban-traffic-agents

**面向城市交通管理的多智能体原型——大模型全程不编一个数字，
所有定量结果由确定性技能算出，并经独立验证。**

[English version](README.md)

四个**对等**的大模型智能体——事故分析、风险研判、勤务优化、报告整合——协同处理城市交通事件，
**全程没有任何调度／主管智能体**。每个岗位是独立的 DeepSeek 模型实例，彼此只通过消息总线通信。

贯穿整个设计的约束是：**大模型不许自己编数字。** 所有定量结果由确定性的 Python 脚本计算，
模型通过 function calling 调用它们——模型决定*调用哪个计算*、结果*怎么解读*，但答案本身从不由它给出。

---

## 这和普通的 agent demo 有什么不同

多数所谓「工具调用」的演示，是把工具说明塞进 prompt，让模型用自然语言把结果说出来。
对话记录看起来一模一样，但那是假的——算术仍然是模型猜的。

本仓库保留了这个错误做法（开发中犯过、发现、并修正），以及修正后的设计：

| | 做法 | 结果 |
|---|---|---|
| ✗ 第一版 | 技能文本注入 prompt | 模型**编造**了看似合理的数字 |
| ✓ 现设计 | `SKILL.md` + 真实 `scripts/*.py`，函数调用后经 `importlib.exec_module` 实际执行 | 数字是**算出来的**，可复算、可追溯 |

之后用三种互相独立的方式验证正确性：

1. **手工复算**——用相同输入手算一遍，比对输出。
2. **反事实验证**——改掉技能脚本里的一个常数，智能体输出随之改变，
   证明驱动结果的是脚本而不是 prompt。
3. **热插拔验证**——**不改一行代码**新增一个技能目录，注册表在运行时自动识别。

---

## 里程碑

每个脚本都可独立运行。

| 文件 | 验证了什么 | 说明 |
|---|---|---|
| `m1_traffic_demo.py` | AgentScope 2.0.5 + DeepSeek，并行研判 → 交叉验证 → 整合，单次运行 7 次真实 API 调用 | 基线；AgentScope 的集成由这个文件承载 |
| `m2_nats_demo.py` | NATS 发布／订阅。`main` 只发一次 `traffic.scenario`，其余全部由订阅级联触发 | 四个订阅者是同一进程内的异步任务，不是四个操作系统进程 |
| `m3_dapr_agents.py` | 常驻智能体、状态持久化（`agent:state:*`）、杀掉重启后的状态恢复 | 构建环境装不上真正的 Dapr，改用 Redis + NATS 复现同一模式。这是有意的替代，已如实标注 |
| `m4v2_real_skills.py` + `skills_v2/` | 可插拔技能层：六个技能，各自 `SKILL.md` + `scripts/*.py`，由 DeepSeek 函数调用真实执行；按岗位设能力白名单 | 本仓库的核心 |
| `m5v2_a2a_real_skills.py` | 真正的点对点智能体通信：Redis 能力索引 + 每个智能体独立的 NATS 主题 `a2a.<id>.request` + 一次性回复信箱。审计确认每个岗位只应答了发给自己的请求 | 回退到了原生 `openai` 客户端——AgentScope 的 Toolkit 在此不可用，所以**演示 AgentScope 的是 M1，不是这个文件** |

## 技能层

`skills_v2/` 下六个确定性技能，每个由 `SKILL.md`（功能说明、参数结构、量纲）加实现脚本组成：

`signal_optimization`（Webster 周期与绿信比）、`congestion_analysis`（饱和度）、
`risk_scoring`、`patrol_routing`、`accident_severity`、`spillback_risk`

上述验证过程查出并修复了两个真实缺陷：

- **`signal_optimization/scripts/webster.py`**——过饱和分支把总流量比 `Y` 截断到 0.95，
  却没有同步处理单相位流量比，导致分子分母口径不一致，在 180 秒周期里算出 344 秒绿灯。
  改为按原始比例分配后：107 + 46 + 15 + 12 = 180。
- **`risk_scoring/scripts/score.py`**——各因子本是 1–10 的评分量表，模型却传入了原始的
  pcu/h 和行人数量，算出 `total_score = 1035.85`，还在 10 分制下标注为「Critical」。
  现在超出 `[0, 10]` 直接抛 `ValueError`，量纲也写进了 `SKILL.md`。

---

## 运行方法

```bash
pip install -r requirements.txt -i https://pypi.org/simple
```

设置 DeepSeek 密钥（绝不要提交，见 `.env.example`）：

```bash
export DEEPSEEK_API_KEY="sk-你的密钥"
```

M2 起需要消息总线，M3 起还需要 Redis：

```bash
docker run -d --name nats-server -p 4222:4222 nats:latest
```

```bash
docker run -d --name traffic-redis -p 6380:6379 redis:latest
```

然后直接运行任一里程碑：

```bash
python m4v2_real_skills.py
```

`*.log` 是真实运行记录，作为上述验证的证据保留（密钥已打码）。

---

## 已知局限

如实列出，不藏着：

- **工具执行环节没有 `try/except`** 包住 `func(**parsed_args)`（`m4v2_real_skills.py`）。
  模型漏传必填参数时，`TypeError` 会抛到 NATS 的错误处理里，那个岗位的分析就无声地死掉。
  M5v2 的一次运行中事故岗位真的这样掉了。修法是捕获后把错误文本作为工具结果回给模型让它重试。
- **M2 的四个订阅者共用一个进程**，因此它演示的是发布／订阅模式，不是真正的进程隔离。
- **M3 用 Redis 替代了 Dapr**。常驻、状态持久化、故障恢复三项行为都复现了，但运行时组件本身不是 Dapr。
- 场景数据均为合成数据，本仓库不含任何生产或受保护的交通数据。

## 环境说明

- DeepSeek base URL `https://api.deepseek.com/v1`，模型 `deepseek-v4-flash`（`deepseek-chat` 已下线）。
- 在 Python 3.12 上验证通过。
