# 一次 5 秒慢查询为什么拖垮了整个订单链路？

[English](README_en.md) · [升级信号与服务边界参考](../../skills/architecture-copilot/references/signals.md) · [决策记录](adr-001.md)

库存服务因为锁竞争变慢、偶发超时，订单服务却对每次失败无条件重试 3 次，且既不带幂等键也没有熔断器。结果 3 笔正常下单放大成 9 次下游调用、总耗时 4500 ms，甚至在「扣减已生效但回包超时」时把同一笔订单的库存扣了两次。

下面用同一组请求脚本回放两种韧性策略。所有调用都在本地单进程模拟，无需启动服务、容器或数据库。**这里展示的是一份人工编写、可复核的体检样例。** 只想先试着独立评审时，给助手看 [main.py](main.py) 和题目即可。

## 1. 在仓库根目录运行

```sh
python3 skills/architecture-copilot/scripts/repo_inventory.py examples/microservice
python3 examples/microservice/main.py
python3 -m unittest discover -s tests -p 'test_microservice_example.py' -v
```

第一条命令识别入口 `main.py`。第二条打印场景、策略、下游调用次数、实际扣减次数、累计耗时和每笔请求结果。第三条运行[回归测试](../../tests/test_microservice_example.py)。重点看这六行。

```text
timeout-dup    legacy  calls=2  reserved=2   540ms ('ok',)
timeout-dup    guarded calls=1  reserved=1   500ms ('uncertain',)
retry-storm    legacy  calls=9  reserved=0  4500ms ('failed', 'failed', 'failed')
retry-storm    guarded calls=2  reserved=0  1000ms ('uncertain', 'uncertain', 'circuit-open')
recovery       legacy  calls=8  reserved=2  3080ms ('failed', 'failed', 'failed', 'ok', 'ok')
recovery       guarded calls=4  reserved=2  1080ms ('uncertain', 'uncertain', 'circuit-open', 'ok', 'ok')
```

默认每组尝试代表一笔独立订单。要模拟客户端重发，在同一次 `replay` 中传入 `Request("A", ("accepted-timeout",))` 和 `Request("A", ("ok",))`。受保护策略按键去重，两次调用只扣一次库存。

## 2. 把这道题交给架构副驾

> 用 architecture-copilot 只读检查 examples/microservice/main.py。旧策略为什么会在 timeout-dup 扣两次库存？retry-storm 下下游负载被放大了几倍，熔断器在哪一步介入？请沿两条路径追踪调用次数、扣减次数与耗时，给出带行号的证据、三项按优先级排序的改进和一份可回滚的架构决策。把未验证的生产行为标成未知。

如果想练习从零设计，可以先问「库存接口超时后，能证明扣减没有发生吗？」再问「业务更怕多扣库存，还是把超时单标为待核对？」这两个答案决定了重试边界和幂等设计。

## 3. 核对体检结果

**范围**　单进程 Python 回放。`legacy` 是无保护基线，`guarded` 是同一文件里的韧性策略。查看 [main.py](main.py) 的 `CASES`、`replay` 和 `main` 即可核对，真实网络池、线程调度与数据库锁不在范围内。

```text
main -> CASES -> replay -> [breaker check] -> attempt loop (budget + idempotency) -> Trace
```

| 判断 | 依据 | 影响 |
|---|---|---|
| 已观察 | `replay` 的旧策略在 `accepted-timeout` 后重试，跳过 `seen_keys` 去重 | `timeout-dup` 下只下了一单却扣了 2 次库存 |
| 已观察 | `replay` 的旧策略在 `timeout` 后继续尝试。受保护策略在每次调用前检查 `budget_ms`，超时即返回 `uncertain` | `retry-storm` 的下游调用从 9 次降到 2 次，耗时从 4500 ms 降到 1000 ms |
| 已观察 | `replay` 在连续失败达到 `BREAKER_THRESHOLD` 后打开熔断器，在 `cooldown_at` 放行一次探测 | `recovery` 中第 3 个请求快速失败，下游恢复后自动闭合 |
| 推断 | 若客户端或 API 网关外层也配了重试，真实系统的请求放大倍数还会与内层重试相乘 | 需核对网关、SDK 与服务端三层的超时与重试配置是否叠加 |
| 未知 | 回放未包含真实连接池上限、P99 耗时分布、数据库隔离级别与异步对账延迟 | 无法直接推导线上最优熔断阈值或冷却时间 |

### 先做哪三件事

| 优先级 | 改动与代价 | 最小验证 | 回滚 |
|---|---|---|---|
| 1 | 为所有写请求强制分配单请求幂等键，并在超时后停止自动重试；部分订单会进入 `uncertain` 待核对态 | `timeout-dup` 下 `reserved == 1` 且返回 `uncertain` | 关闭自动重试并维持 `uncertain` 上报，人工或对账任务确认 |
| 2 | 为每次请求设定单跳超时预算与连续失败熔断器；故障期间部分流量会被快速拒绝 | `retry-storm` 仅产生 2 次下游调用且第 3 次返回 `circuit-open` | 调高阈值或旁路熔断开关，保留预算上限 |
| 3 | 记录每次下游尝试的耗时、熔断状态与幂等键核对日志；增加少量埋点与存储成本 | 在预发环境核对 `uncertain` 订单与库存流水的对账结果 | 降级日志采样率，保留基础失败计数 |

第一项解决数据正确性问题（防超扣）。第二项阻断级联雪崩。第三项用于校准真实线上阈值，尚未在回放中落盘。

## 4. 用在自己的仓库

将题目中的文件换成真实的下游客户端或服务网关。找出「哪些错误能证明下游未开始执行」、核对数据库/接口是否对幂等键建了唯一约束，并检查客户端、API 网关与服务间三层重试是否产生乘数放大。用压测或脱敏流量验证熔断与半开恢复，未经授权不要对线上服务注入故障。

对照[体检模板](../../skills/architecture-copilot/assets/architecture-review-template.md)整理证据，再用[这份 ADR](adr-001.md)和[空白模板](../../skills/architecture-copilot/assets/adr-template.md)记录决定。
