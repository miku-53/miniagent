# miniagent —— 从零手写的 Agent

> 课程作业：构建一个自己的 Agent，包含 Agent 循环、工具调用、MCP、技能、多 Agent 协作，
> 外加一个独立功能（轨迹追踪 + 自动评测）。

**规模**：约 1560 行 Python（非空行，含中文注释），**零第三方依赖**（连 `openai` 库都不用，模型调用是手写的 HTTP 请求）。
**一句话原理**：`while 还没结束: 让模型想 → 它要工具就跑工具 → 把结果喂回去`。

---

## 一、30 秒跑起来

```bash
# 1. 配置模型（把 .env.example 复制成 .env，填入 API Key）
#    没有 Key 也能跑：会自动进入离线模拟模式，整个循环照样能走完

# 2. 交互模式
python run.py

# 3. 一句话执行
python run.py ask "统计 data/sales.csv 的全年销售额，画出各月柱状图"

# 4. 完整演示（答辩录屏用这个）
python run.py demo

# 5. 跑评测集，输出通过率
python run.py eval

# 6. 看某次运行的轨迹
python run.py trace
```

Windows 上也可以直接双击 `run.bat`。

支持任意 Python 3.9+，不需要 `pip install` 任何东西。

---

## 二、对照板书：要求 → 实现 → 位置

| 板书要求 | 本项目的实现 | 代码位置 |
|---|---|---|
| 1. 构建一个自己的 Agent（要有源码） | 全部核心逻辑自己写，没有任何框架 | `miniagent/` 整个目录 |
| 2① 工作流 loop | `while` 循环：思考 → 调工具 → 观察 → 再思考 | `miniagent/loop.py` |
| 2 tool use | 一个函数 + 一行装饰器 = 一个工具，签名自动转 JSON Schema | `miniagent/tools.py` |
| 2 MCP | 手写的 MCP stdio 客户端 + 配套的 demo server | `miniagent/mcp_client.py`、`mcp_server.py` |
| 2 skills | `SKILL.md` 操作手册，按需加载进上下文 | `miniagent/skills/`、`load_skill` 工具 |
| 2④ 2 Agent + SuperAgent | 主管 + researcher + coder，用 `delegate` 工具编排 | `miniagent/agents.py` |
| 3. 有独立的不同的功能 | ①轨迹追踪与成本统计 ②9 题自动评测与通过率 | `miniagent/trace.py`、`eval.py` |
| 要求：源码 + 工作过程 | 每次运行自动生成 JSONL 轨迹，可渲染成步骤树 | `runs/*.jsonl` |
| 要求：对源码各功能很了解 | 答辩问答手册，20 个必答题 | `docs/答辩必答.md` |

---

## 三、核心就是这一个循环

```python
while step < max_steps:
    resp = llm.chat(messages, tools)          # ① 想：下一步干什么
    messages.append(resp.raw)                 #    把模型回复接回历史
    if not resp.tool_calls:                   # ② 模型说完了 → 结束
        return resp.content
    for call in resp.tool_calls:              # ③ 做：执行工具
        result = tools[call.name](**call.args)
        messages.append({"role": "tool",      # ④ 看：结果回填
                         "tool_call_id": call.id,
                         "content": result})
```

**为什么要循环，不能一次问完？**
因为模型不知道工具会返回什么。"先看看 CSV 有几列" —— 只有真读了文件才知道；
"下一步"必须等结果回来才能定。这是 Agent 和普通聊天机器人的本质区别。

---

## 四、目录结构

```
agent/
├─ run.py                    命令行入口（chat / ask / demo / eval / trace / tools / mcp）
├─ run.bat                   Windows 双击启动
├─ .env / .env.example       模型配置（.env 不进 git）
├─ miniagent/
│  ├─ config.py              配置：路径、模型、预算、价格
│  ├─ llm.py                 模型调用：RealLLM（手写 HTTP）+ MockLLM（离线）
│  ├─ loop.py                ★ Agent 主循环、上下文裁剪、防死循环
│  ├─ tools.py               工具注册表 + 9 个内置工具 + 技能加载
│  ├─ agents.py              多 Agent：主管 + researcher + coder
│  ├─ mcp_client.py          MCP 客户端（JSON-RPC over stdio）
│  ├─ mcp_server.py          自写的 demo MCP server（2 个远程工具）
│  ├─ trace.py               轨迹记录、统计、渲染
│  ├─ eval.py                评测：跑题库、算通过率、出报告
│  └─ skills/
│     ├─ data_analysis/SKILL.md    数据分析标准流程
│     └─ report_writing/SKILL.md   报告写作规范
├─ eval/cases.json           9 道评测题
├─ data/                     演示数据集（sales.csv、students.csv）
├─ workspace/                Agent 的产物（图、报告）
└─ runs/                     轨迹与评测报告
```

---

## 五、三个关键设计决策

**1. 为什么不用 LangChain / AutoGen？**
用框架三小时能跑出 demo，但老师问"工具结果是怎么回填的""上下文超了怎么办"就答不上来。
自己写 1500 多行，每一行都在脑子里，而且**没有黑盒**。这是"独立考核"最实际的保障。

**2. 为什么连 `openai` 库都不用？**
`/chat/completions` 就是一个 POST 请求。用 `urllib` 手写之后：
- 老师的电脑上不需要任何安装，`python run.py` 直接跑，答辩不会因为环境挂掉；
- "模型的输入输出到底长什么样"这个问题，可以直接指着代码回答。

**3. 为什么主管 Agent 拿不到 `run_python`？**
因为要逼出真正的多 Agent 分工。如果主管自己能写代码，它就会把所有活干完，
"2 个 Agent + SuperAgent" 就成了摆设。**不给它工具，是最有效的架构约束。**

---

## 六、Agent 每次运行留下什么

```
runs/20261211-022908-run.jsonl     一行一个事件的完整轨迹
runs/eval-report.md                评测通过率表格
workspace/sales_chart.svg          生成的图表
workspace/report.md                生成的报告
```

用 `python run.py trace` 可以把轨迹渲染成：

```
[开始] 2026-12-11 02:29:08
[01] supervisor   思考 step=1 461ms  tokens 1092→27
     OK   supervisor   调用 mcp__demo__dataset_catalog({})  0ms
          结果: 外部数据平台可用数据集：...
[02] supervisor   思考 step=2 507ms  tokens 1202→111
[完成] supervisor -> 外部数据平台目前有 2 个数据集...
思考 2 次 | 工具调用 1 次（失败 0） | tokens 1386 | 约 0.0016 元 | 总耗时 1.0s
```

---

## 七、已知限制（答辩时可以主动说，显得清楚边界）

1. **子 Agent 是串行执行的**，没有做并行（`delegate` 两次调用会一次一个）。
2. **上下文裁剪是"砍最老的消息"**，不是摘要压缩，极端长对话会丢细节。
3. **`run_python` 没有沙箱**，只做了"写文件必须在 workspace 下"的软约束，不适合跑不可信代码。
4. **MockLLM 只是关键词规则**，用来验证框架，不代表任何智能。
5. 评测题只有 9 道，样本量小，通过率只能当趋势看。
