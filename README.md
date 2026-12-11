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
python run.py check    # 先验一下模型配置能不能用（连通性 + 工具调用）
python run.py demo     # 完整演示：基线测试 -> Agent 重构 -> 验收 -> git 记录
python run.py web      # 网页版：左边 diff，右边 Agent 对话流
python run.py use "D:\code\myproj"   # 换成你自己的项目（复制副本，不动原目录）
```

Windows 上也可以直接双击 `run.bat`。支持任意 Python 3.9+（已在 3.11 和 3.14 上实测），
不需要 `pip install` 任何东西。没有配 API Key 时会自动进入离线模拟模式，循环照样能走完。

> **完整的打开、操作、排错步骤看 [使用手册.md](使用手册.md)**（也可以点网页右上角的「帮助」）。
> README 讲的是"为什么这么设计"，《使用手册》讲的是"怎么用"。

---

## 二、对照板书：要求 → 实现 → 位置

| 板书要求 | 本项目的实现 | 代码位置 |
|---|---|---|
| 1. 构建一个自己的 Agent（有源码） | 全部核心逻辑自己写，没有任何框架 | `miniagent/` |
| 2① 工作流 loop（Plan-and-Solve） | Tech Lead 先出计划，再循环执行、验、回退 | `loop.py` 的 `run()`；`agents.py` 的提示词 |
| 2 tool use | 函数签名自动转 JSON Schema，10 个内置工具 | `tools.py` |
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
├─ README.md                  项目首页：为什么这么设计
├─ 使用手册.md                ★ 怎么打开、怎么用、出问题怎么办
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
├─ docs/
│  ├─ 代码导读.md             讲解时按什么顺序打开哪个文件
│  ├─ 答辩必答.md             36 道答辩题
│  ├─ 汇报方案.md             8 分钟怎么讲（含 90 秒讲代码）
│  ├─ 演示脚本.md             逐句台词 + 应急方案
│  ├─ 对比与不足.md           和 SWE-agent/OpenHands 的差距
│  └─ 三天计划.md             复习排期
├─ workspace/repo/            Agent 真正动手改的那份仓库（每次 demo 重置）
└─ runs/                      轨迹与评测报告
```

---

## 六、三个关键设计决策（答辩必问）

### 1. 为什么不用 LangChain / AutoGen？

**① 这个作业考的是原理，不是产出。**
框架的价值是省掉胶水代码，代价是把关键逻辑藏进抽象层。老师问"工具结果怎么回填的""上下文超了怎么办"
"为什么不会死循环"——用框架只能答"框架处理的"；自己写可以指着一行
`messages.append({"role": "tool", "tool_call_id": ..., "content": ...})` 讲清楚。
**答辩考的是你能不能解释，不是能不能跑。**

**② 框架的抽象和真实协议之间隔了一层。**
LangChain 的 `AgentExecutor`、AutoGen 的 `ConversableAgent`、LangGraph 的 state graph，
每个都有自己的概念体系。你得先学它的概念，再把它映射回 OpenAI 的 `messages` / `tool_calls`。
直接写协议，学的是**所有大模型 API 通用的那一套**——今天 DeepSeek、通义、Kimi、本地 vLLM 全是这个形状。

**③ 调试成本反而更高。**
框架出错时（工具参数解析失败、循环不收敛、消息格式不对），你要么读框架源码，要么猜。
自己写的话，`loop.py` 的 `_execute()` 二十行 try/except 把所有失败路径都覆盖了，出错位置一眼看到行号。

**④ 答辩现场最怕装不上包。**
框架版 hello world 要 `pip install langchain langchain-openai ...`，几十个依赖，一次网络抖动就翻车。
本项目 0 依赖，`python run.py` 直接跑。这不是洁癖，是把**最可能的翻车点从根上消掉**。

**⑤ 这个作业要的多 Agent 形态，框架不一定更省事。**
需求是"一个主管 + 三个各带不同工具的子 Agent，主管不能写代码"。用 LangGraph 要建模成状态机，
用 AutoGen 要配 GroupChat，两个都得学新概念。而"把子 Agent 封装成一个普通工具 `delegate`"
只要 30 行，还复用了已有的循环、错误处理、轨迹。

> **要诚实说的反面**：如果是上线生产——需要持久化、可观测、多模型路由、人工审批——
> 那 LangGraph 这类平台是有价值的，不该重复造轮子。
> 我不是反对框架，是这个作业的场景下，自己写 1800 行的收益（讲得清 + 零依赖 + 完全可控）
> 明显高于成本。

### 2. 为什么连 `openai` 库都不用？

**① 它真的不是必需品。** `/chat/completions` 就是一个 POST JSON，请求体四个关键字段：

```json
{"model": "...", "messages": [...], "tools": [...], "temperature": 0.2}
```

响应里要用的是 `choices[0].message`，里面有 `content` 和 `tool_calls`。
`urllib.request` 三十行写完，就是 `llm.py` 的 `RealLLM._post_with_retry`。

**② 依赖 = 失败风险。** 这台机器上 4 个 Python，只有 `E:\python3.11` 装了 `openai`。
老师的电脑上大概率没装。现场 `pip install` 卡住 = 演示失败。
零依赖之后任何 Python 3.9+ 都能跑——包括这台机器上那 4 个里的任意一个。

**③ 看得见的代码才讲得清。** "请求体长什么样、模型怎么告诉我要调工具、我怎么把结果接回去"，
这三个问题在 `llm.py` 里都能逐行指着回答。用 SDK 的话这一层是别人的代码。

**④ 顺带得到的最大好处：换供应商只改三行配置。** 见下一节。

### 3. 为什么禁止改测试？

测试是"甲方的验收标准"。改测试让测试变绿，等于把问题藏起来——在真实项目里这是事故。
这条规则**不靠提示词求模型遵守，而是写死在工具层**：`write_file` 和 `replace_in_file` 里
`_is_protected()` 检查路径，`tests/` 开头直接返回错误，根本写不进去。
答辩时这个细节很好用：老师问"你怎么保证它不作弊"，这就是答案。

---

## 七、换模型 / 换供应商：只改 `.env`，然后跑 `check`

因为代码是直接说协议的，**任何兼容 OpenAI 接口的服务都能直接接**。改三行：

```
AGENT_API_KEY=xxx
AGENT_BASE_URL=https://api.deepseek.com/v1
AGENT_MODEL=deepseek-chat
```

| 供应商 | `AGENT_BASE_URL` |
|---|---|
| DeepSeek | `https://api.deepseek.com/v1` |
| 阿里百炼（通义千问） | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| 智谱 GLM | `https://open.bigmodel.cn/api/paas/v4` |
| 月之暗面 Kimi | `https://api.moonshot.cn/v1` |
| 硅基流动 | `https://api.siliconflow.cn/v1` |
| 本地 Ollama | `http://localhost:11434/v1`（key 随便填） |
| 本地 vLLM / LM Studio / one-api 中转 | 同理 |

改完先跑这个，不用猜：

```bash
python run.py check
```

它做两件事：测连通性，再测**工具调用**。真实输出：

```
[1/2] 连通性测试…
      OK  模型返回：收到
[2/2] 工具调用（function calling）测试…
      支持  发起调用 ping({"msg": "hello"})
  结论：可以正常使用本项目的全部功能。
```

**兼容性边界**（这些必须知道，不然现场会翻车）：

1. 模型必须支持 **function calling**。不支持的话它不会返回 `tool_calls`，Agent 就退化成普通聊天，
   `check` 会直接告诉你"不支持"。
2. 返回结构要标准：`choices[0].message.tool_calls[].function.arguments` 是 **JSON 字符串**（不是对象）。
3. 上下文窗口和计费不同，必要时调 `AGENT_TOKEN_BUDGET`。
4. 实测 `deepseek-reasoner`（推理模型）也能正常跑工具调用，3 次调用 0 失败。

---

## 八、证据：一次真实运行的轨迹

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

## 九、已知限制（主动说，比被问出来好）

1. **同一轮里的多个工具调用是排队执行的**（`loop.py` 的 `for call in calls`），没有并发。
   这不影响"子 Agent 独立完成任务"——每个子 Agent 都是完整独立的 Agent（自己的提示词、工具集、
   上下文、循环、步数预算），只是**调度上**一个跑完再跑下一个。
   而且本项目主链路（改代码 → 跑测试 → 审查）本身有数据依赖，必须串行；
   真正能并行的只有"多个互不相关的子任务"，这部分没做。
2. **上下文裁剪是"砍最老的消息"**，不是摘要压缩，超长对话会丢细节。
3. **评测题只有 9 道**，样本量小，通过率只能当趋势看。
4. **重构只覆盖单个文件**，没有做跨文件依赖分析。
5. **网页版是单用户单线程**的（`_LOCK` 串行），不支持并发访问。
