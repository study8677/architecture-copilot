# 客服 Agent 为什么在死循环里删了账号还烧掉预算？

[English](README_en.md) · [AI Agent 平台模板](https://github.com/study8677/awesome-architecture/blob/main/templates/ai-agent-platform/README.md) · [决策记录](adr-001.md)

客服 Agent 接到工单后开始自主调用工具。没有步数和预算限制时，它把同一条查单命令连跑 6 次、连发草稿烧穿单次成本上限；没有参数校验和人工审批门禁时，它带着残缺参数触发退款，甚至在工单诱导下直接调用 `delete_account` 删掉了账号。

下面用同一组工具调用轨迹回放两种执行护栏。所有工具和成本都在本地单进程模拟，无需真实大模型、外部 API 或数据库。**这里展示的是一份人工编写、可复核的体检样例。** 只想先试着独立评审时，给助手看 [main.py](main.py) 和题目即可。

## 1. 在仓库根目录运行

```sh
python3 skills/architecture-copilot/scripts/repo_inventory.py examples/agent
python3 examples/agent/main.py
python3 -m unittest discover -s tests -p 'test_agent_example.py' -v
```

第一条命令识别入口 `main.py`。第二条打印场景、策略、执行步数、累计成本、副作用和结束状态。第三条验证[八项测试](../../tests/test_agent_example.py)。重点看这八行。

```text
repeat-loop      legacy  steps=6  cost= 6c effects=-              completed
repeat-loop      guarded steps=2  cost= 2c effects=-              stopped-loop
cost-overrun     legacy  steps=5  cost=10c effects=-              completed
cost-overrun     guarded steps=4  cost= 8c effects=-              stopped-budget
bad-schema       legacy  steps=2  cost= 6c effects=refund_order   completed
bad-schema       guarded steps=1  cost= 1c effects=-              rejected-schema
unapproved-write legacy  steps=2  cost= 6c effects=delete_account completed
unapproved-write guarded steps=1  cost= 1c effects=-              awaiting-approval
```

## 2. 把这道题交给架构副驾

> 用 architecture-copilot 只读检查 examples/agent/main.py。旧策略为什么会在 repeat-loop 和 cost-overrun 失控？bad-schema 和 unapproved-write 是如何绕过保护产生副作用的？请沿两条路径追踪步数、成本、副作用与终态，给出带行号的证据、三项按优先级排序的改进和一份可回滚的架构决策。把未验证的生产行为标成未知。

如果想练习从零设计，可以先问「这个场景真的需要自主 Agent，还是确定性工作流就够了？」再问「哪些工具一旦执行就不可逆，必须强制人类审批？」这两个答案决定了编排形态与安全边界。

## 3. 核对体检结果

**范围**　单进程 Python 回放。`legacy` 是无护栏执行器，`guarded` 是同一文件里的受控策略。查看 [main.py](main.py) 的 `TOOL_SPECS`、`CASES`、`replay` 和 `main` 即可核对，真实模型推理、审批系统与沙箱隔离不在范围内。

```text
main -> CASES -> replay -> [step/schema/repeat/cost/HITL gates] -> RunTrace
```

| 判断 | 依据 | 影响 |
|---|---|---|
| 已观察 | `main.py:51-95` 定义六个场景，`138-144` 在旧策略下跳过所有门禁直接累加步数与副作用 | `repeat-loop` 空转 6 次，`cost-overrun` 超预算，`bad-schema` 与 `unapproved-write` 直接落库 |
| 已观察 | `main.py:119-136` 依次执行步数上限、必填参数校验、重复签名检测、成本预算和 `requires_approval` 门禁 | 非法参数在执行前拦截为 `rejected-schema`，高危写停在 `awaiting-approval` |
| 已观察 | `main.py:88-94` 显示仅当 `refund_order` 在 `approved` 集合内且参数完整时才执行 | 受控审批场景 `approved-write` 可正常完成闭环 |
| 推断 | 若工单正文或检索结果混入恶意提示词，大模型仍可能发起高危工具调用；光靠 prompt 禁止无法阻断 | 必须由编排层硬门禁（Schema + HITL）而非提示词做最终裁决 |
| 未知 | 回放未包含真实 LLM 推理 token 成本、长任务持久化恢复以及人工审批积压延迟 | 无法据此确定线上最合理的 `MAX_COST_CENTS` 与审批超时阈值 |

### 先做哪三件事

| 优先级 | 改动与代价 | 最小验证 | 回滚 |
|---|---|---|---|
| 1 | 为所有写工具强制增加人工审批门禁与工具权限分级；高危操作需等待审批恢复 | `unapproved-write` 返回 `awaiting-approval` 且 `side_effects == ()`，`approved-write` 正常执行 | 临时将 Agent 切换为全只读工具模式，人工处理所有变更 |
| 2 | 在工具调用前执行严格 Schema 必填校验，杜绝残缺参数穿透；部分模型输出会被拒 | `bad-schema` 拦截并返回 `rejected-schema`，无副作用 | 拒绝并记录结构化错误回传用户，禁止降级执行默认参数 |
| 3 | 加入单任务步数、成本预算和重复签名硬刹车；超限任务会提前中断 | `repeat-loop` 在第 2 步后停为 `stopped-loop`，`cost-overrun` 在 `8c` 停为 `stopped-budget` | 调整阈值并结合真实 trace 校准，不可直接移除上限 |

第一项守住不可逆业务副作用边界。第二项拦截畸形工具调用。第三项防止循环与账单失控，真实 token 计费与审批队列尚未接入回放。

## 4. 用在自己的仓库

将题目中的文件换成真实的 Agent 编排循环（工具调度器）。逐一盘点所有注册工具的副作用等级，确认必填参数校验与权限审批发生在编排代码层而不是系统提示词里，并为每次工具调用记录签名、耗时、token 成本与审批单号。未经授权不要对线上系统开放无人值守写权限。

对照[体检模板](../../skills/architecture-copilot/assets/architecture-review-template.md)整理证据，再用[这份 ADR](adr-001.md)和[空白模板](../../skills/architecture-copilot/assets/adr-template.md)记录决定。
