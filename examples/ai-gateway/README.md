# 一条回答里为什么会出现两次 Blue？

[English](README_en.md) · [AI 网关架构模板](https://github.com/study8677/awesome-architecture/blob/main/templates/ai-gateway/README.md) · [决策记录](adr-001.md)

用户先看到主模型发出的 `Blue `，随后连接超时。网关改用备用模型，后者从头生成 `Blue sky`。客户端拼出 `Blue Blue sky`，监控却记了一次成功。

下面用同一组事件回放两种策略。所有请求和响应都在本地模拟，无需密钥、联网或安装依赖。**这里展示的是一份人工编写、可复核的体检样例。** 只想先试着独立评审时，给助手看 [main.py](main.py) 和题目即可。

## 1. 在仓库根目录运行

```sh
python3 skills/architecture-copilot/scripts/repo_inventory.py examples/ai-gateway
python3 examples/ai-gateway/main.py
python3 -m unittest discover -s tests -p 'test_gateway_example.py' -v
```

第一条命令根据文件名识别入口 `main.py`。第二条打印场景、策略、调用顺序、结束状态和用户看到的文本。第三条验证[五项测试](../../tests/test_gateway_example.py)。重点看这四行。

```text
no-reply     legacy  A>B complete    'Blue sky'
no-reply     guarded A   unknown     ''
partial      legacy  A>B complete    'Blue Blue sky'
partial      guarded A   interrupted 'Blue '
```

## 2. 把这道题交给架构副驾

> 用 architecture-copilot 只读检查 examples/ai-gateway/main.py。谁决定本次回答完成了？首段输出前超时和输出后超时各有什么后果？沿两条路径追踪调用次数和用户看到的文本。请给出带行号的证据、三项按优先级排序的改进和一份可回滚的架构决策。把未验证的生产行为标成未知。

如果想练习从零设计，可以先问「主模型超时后，产品能接受把半句话标为中断吗？」再问「服务商如何证明请求没有被受理？」这两个答案决定了切换条件。

## 3. 核对体检结果

**范围**　单进程 Python 回放。`legacy` 是练习的现状，`guarded` 是同一个文件里的候选方案。查看 [main.py](main.py) 的 `CASES`、`replay` 和 `main` 即可核对，线上实现不在范围内。

```text
main -> CASES -> replay -> A -> [B] -> Trace -> terminal
                   |                    |
                   +---- visible -------+
```

| 判断 | 依据 | 影响 |
|---|---|---|
| 已观察 | `main.py:15-21` 定义输入，`28-34` 在同一字符串上追加内容，任一供应方返回 `done` 都会结束 | `partial` 下旧策略拼接了两份回答，仍然返回完成 |
| 已观察 | `main.py:37-44` 先查已输出文本，再查超时。仅明确未受理且尚无输出时会切换一次 | `rejected` 仍会得到完整回答，两家都拒绝则返回不可用 |
| 推断 | `no-reply` 下旧策略尝试 A 和 B，A 可能已开始处理 | 可能产生额外成本。核对请求 ID、供应商受理状态及用量明细后再判断 |
| 未知 | 示例不含真实客户端、传输层、上游账单或部署配置 | 无法确定断流频率、实际扣费或客户端会不会自动重试 |

### 先做哪三件事

| 优先级 | 改动与代价 | 最小验证 | 回滚 |
|---|---|---|---|
| 1 | 将已输出的回答标为中断。用户需要主动重试 | `partial` 只调用 A，保留前缀，不显示完成 | 禁用自动切换，保留中断提示 |
| 2 | 将未确认受理的超时单列为未知。部分请求需要等待核对 | `no-reply` 不调 B，`rejected` 可以调 B，`both-reject` 停在两次 | 关闭备用路由，保留未知状态 |
| 3 | 为每次尝试记录关联 ID 和结束原因。增加少量记录和存储成本 | 在测试环境核对每条尝试和终态，无正文或密钥 | 停用新增记录，保留基础计数 |

第一项直接解决用户可见的错误。第二项限制重复尝试。第三项用于验证成本假设。第三项尚未在回放里实现。

## 4. 用在自己的仓库

将题目中的文件换成真实请求入口。让助手找出「已经发送给客户端」的判断位置，确认是否包含工具调用或结构化事件，再追踪应用、SDK 和代理各层重试。用脱敏测试事件重放中断，核对客户端的真实行为。未经批准不要向线上服务注入故障。

对照[体检模板](../../skills/architecture-copilot/assets/architecture-review-template.md)整理证据，再用[这份 ADR](adr-001.md)和[空白模板](../../skills/architecture-copilot/assets/adr-template.md)记录决定。
