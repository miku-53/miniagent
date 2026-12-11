# miniagent —— 代码重构与 Code Review Agent

> 课程作业：构建一个自己的 Agent。
> 场景：接手一段遗留烂代码，让 Agent 自己读懂它、改对它、验证它、提交它。

**一句话原理**：`while 还没结束: 让模型想 → 它要工具就跑工具 → 把结果喂回去`。
测试跑不过就再改一轮，改到 10/10 为止。

**规模**：约 1800 行 Python（非空行）+ 260 行前端，**零第三方依赖**（连 `openai` 库都不用，模型调用是手写的 HTTP 请求）。

**实测效果**：一次真实运行把 `legacy/shop.py` 从 **4 个测试通过 / 6 个失败** 改到 **10/10 全过**，
中途 Reviewer 还挑出 2 个连原作者都没意识到的安全漏洞（`NaN` 绕过负数校验、`Decimal` 精度泄漏），
Refactorer 修完才提交。全程 49 步、68 次工具调用、0 次失败，花费约 0.3 元。

![网页版界面](docs/ui-preview.png)

*左边是实时 diff，右边是四个 Agent 的对话流，底部是测试通过率和 token 成本。*

---

## 一、30 秒跑起来

```bash
python run.py demo     # 完整演示：基线测试 -> Agent 重构 -> 验收 -> git 记录
python run.py web      # 网页版：左边 diff，右边 Agent 对话流
python run.py          # 交互模式
python run.py eval     # 跑评测集，输出通过率
```

Windows 上也可以双击 `run.bat`。支持任意 Python 3.9+，不需要 `pip install` 任何东西。
没有配 API Key 时会自动进入离线模拟模式，循环照样能走完。

---

## 二、对照板书：要求 → 实现 → 位置

| 板书要求 | 本项目的实现 | 代码位置 |
|---|---|---|
| 1. 构建一个自己的 Agent（有源码） | 全部核心逻辑自己写，没有任何框架 | `miniagent/` |
| 2① 工作流 loop（Plan-and-Solve） | Tech Lead 先出计划，再循环执行、验、回退 | `loop.py` 的 `run()`；`agents.py` 的提示词 |
| 2 tool use | 函数签名自动转 JSON Schema，8 个工具 | `tools.py` |
| 2 MCP | **手写的 Git MCP Server**（status/diff/log/commit） | `mcp_client.py`、`mcp_git.py` |
| 2 skills | 3 份操作手册：重构流程 / 安全清单 / 失败定位 | `skills/`、`load_skill` |
| 2④ Super Agent | Tech Lead + Refactorer + Reviewer + Tester | `agents.py` |
| 3. 独立的不同的功能 | ①trace 轨迹与成本统计 ②9 题自动评测 ③网页版可视化 | `trace.py`、`eval.py`、`webui.py` |
| 要求：源码 + 工作过程 | 每次运行生成 JSONL 轨迹；每次改代码进 git | `runs/`、`workspace/repo` |
| 要求：对源码很了解 | 25 道答辩必答题 | `docs/答辩必答.md` |

---

## 三、核心就是这一个循环

```python
while step < max_steps:
    resp = llm.chat(messages, tools)          # ① 想：下一步干什么
    messages.append(resp.raw)                 #    把模型回复接回历史
    if not resp.tool_calls:                   # ② 模型说完了 -> 结束
        return resp.content
    for call in resp.tool_calls:              # ③ 做：执行工具
        result = tools[call.name](**call.args)
        messages.append({"role": "tool",      # ④ 看：结果回填
                         "tool_call_id": call.id,
                         "content": result})
```

**为什么必须是循环？** 因为"下一步做什么"取决于工具返回什么。
测试跑出 `test_no_float_error` 失败之前，模型不可能知道要去改 `cart_total` 的累加方式。
这不是设计上的选择，是任务本身的性质决定的。

---

## 四、四个 Agent 怎么分工

```
                    ┌─────────────────────────┐
     用户需求 ────▶ │  Tech Lead（技术负责人） │
                    │  只规划/分派/验收/提交   │
                    └───────────┬─────────────┘
                 ┌──────────────┼──────────────┐
                 ▼              ▼              ▼
        ┌──────────────┐ ┌────────────┐ ┌────────────┐
        │ Refactorer   │ │ Reviewer   │ │ Tester     │
        │ 真正改代码    │ │ 挑安全漏洞  │ │ 跑测试定位  │
        └──────────────┘ └────────────┘ └────────────┘
                 └──────────────┴──────────────┘
                     共享 Git MCP（diff / log / commit）
```

关键设计：**Tech Lead 没有 `write_file` 和 `replace_in_file`**。
不是提示词求它别自己动手，而是它根本没这个能力——想改代码只能委派。
这是用工具集约束来保证"多 Agent 不是摆设"。

---

## 五、目录结构

```
agent/
├─ run.py                     命令行入口
├─ webui.py                   网页版后端（标准库 http.server + SSE）
├─ web/index.html             网页版前端（单文件，无构建）
├─ miniagent/
│  ├─ loop.py                 ★ Agent 主循环、上下文裁剪、防死循环
│  ├─ tools.py                工具注册表 + 8 个内置工具
│  ├─ agents.py               四个 Agent 的提示词与编排
│  ├─ mcp_client.py           MCP 客户端（JSON-RPC over stdio）
│  ├─ mcp_git.py              Git MCP Server
│  ├─ repoutil.py             工作仓库：复制、git、跑测试
│  ├─ trace.py                轨迹记录与统计
│  ├─ eval.py                 自动评测
│  ├─ llm.py                  模型调用（手写 HTTP）+ 离线 Mock
│  └─ skills/                 3 份操作手册
├─ demo/
│  ├─ legacy/shop.py          故意写烂的遗留代码（6 处问题）
│  └─ tests/test_shop.py      10 个测试，其中 6 个失败
├─ eval/cases.json            9 道评测题
├─ workspace/repo/            Agent 真正动手改的那份仓库（每次 demo 重置）
└─ runs/                      轨迹与评测报告
```

---

## 六、三个关键设计决策

**1. 为什么不用 LangChain / AutoGen？**
用框架三小时能跑出 demo，但老师问"工具结果是怎么回填的""上下文超了怎么办"就答不上来。
自己写 1800 行，每一行都在脑子里，而且**没有黑盒**。

**2. 为什么连 `openai` 库都不用？**
`/chat/completions` 就是一个 POST 请求。用 `urllib` 手写之后：老师电脑上不需要任何安装，
`python run.py` 直接跑；而且"模型的输入输出到底长什么样"可以指着代码回答。

**3. 为什么禁止改测试？**
测试是"甲方的验收标准"。改测试让测试变绿，等于把问题藏起来。
这条规则不靠提示词求模型遵守，而是**写死在工具层**：`write_file` 和 `replace_in_file` 一看到
`tests/` 开头的路径就直接返回错误。答辩时这个细节很好用。

---

## 七、证据：一次真实运行的轨迹

```
[01] 思考  1283ms  token 1445->44
     -> list_files()            11ms   OK
     -> list_skills()            0ms   OK
[02] 思考   856ms  token 1612->105
     -> read_file(legacy/shop.py)  1ms  OK
     -> load_skill(refactor_plan)  0ms  OK
...
[worker:reviewer] 审查发现 2 个严重问题（NaN 绕过校验、Decimal 精度泄漏）
...
[47] -> mcp__git__commit(...)   241ms  OK  已提交
[48] -> mcp__git__status()       65ms  OK  (工作区干净)
```

```
【2】验收：再跑一遍测试
测试结果：10 通过 / 0 失败（共 10）
全部通过。
```

轨迹文件在 `runs/*.jsonl`，用 `python run.py trace` 可以渲染成步骤树。

---

## 八、已知限制（主动说，比被问出来好）

1. **子 Agent 是串行执行的**，`delegate` 两次调用会一次一个，没做并行。
2. **上下文裁剪是"砍最老的消息"**，不是摘要压缩，超长对话会丢细节。
3. **评测题只有 9 道**，样本量小，通过率只能当趋势看。
4. **重构只覆盖单个文件**，没有做跨文件依赖分析。
5. **网页版是单用户单线程**的（`_LOCK` 串行），不支持并发访问。
