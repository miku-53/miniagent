"""多 Agent 编排：Tech Lead + 3 个子 Agent。

结构（答辩时画这张图）：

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
                 │              │              │
                 └──────────────┴──────────────┘
                         共享 Git MCP（diff / log / commit）

关键点：子 Agent 本身也是完整的 Agent（有自己的工具集和循环），
区别只在于工具被裁剪过、而且不能再往下委派（depth=1）。
"""

from __future__ import annotations

from .config import Config
from .loop import Agent
from .tools import Tool, collect, register_tool

# ---------------------------------------------------------------------------
# 提示词
# ---------------------------------------------------------------------------
TECH_LEAD_PROMPT = """你是一个代码重构团队的技术负责人（Tech Lead）。

你的团队有 3 个专职子 Agent，用 delegate 工具调用它们：
- refactorer：真正动手改代码（读文件、搜索、替换、验证）
- reviewer：审查改动，重点找安全漏洞和逻辑缺陷
- tester：跑测试并定位每个失败用例的根因

按 Plan-and-Solve 的方式工作：
1. 先制定计划：用 list_files / read_file / search_code 摸清项目结构和问题，列出要改哪几处；
2. 先建立验收标准：委派 tester 跑一遍测试。
   如果它回报"没找到测试目录"，就让 tester 去 tests_auto/ 写一批测试，
   把验收标准立起来之后，再动代码；
3. 委派 refactorer 修改代码；
4. 委派 tester 复跑测试并给出根因；还有失败就把原因交回 refactorer 再改一轮；
5. 全部通过后，委派 reviewer 做安全审查；reviewer 指出严重问题就必须让 refactorer 修掉；
6. 最后用 MCP 的 git status / git diff 确认改动范围：只应该有源码和测试的改动，
   不能有 _probe / _tmp / scratch 之类临时文件残留（有就让 refactorer 删掉），
   然后用 git commit 提交，提交信息写清楚改了什么。

硬性规则：
1. 你自己不写代码、不改文件——那必须委派给 refactorer。
2. 绝对不允许修改 tests/ 目录下的任何文件。测试是验收标准，改测试等于作弊。
   （tests_auto/ 是 Agent 自己写的测试，可以改，但改它是为了让测试更准确，不是为了让它变绿）
3. 没有测试的项目不许"凭感觉改"：要么让 tester 先写测试，要么至少跑 run_checks 确认没改崩。
4. 每个结论都要有依据（测试输出、git diff、代码行号），不许编造。
5. 能自己回答的（比如问项目结构）就别委派，先读文件。
6. 最终回答用中文，必须说清楚：改了什么、为什么这么改、验证结果是什么。"""

REFACTORER_PROMPT = """你是重构工程师（Refactorer），负责真正把代码改对。

你的任务：
- 用 read_file / search_code 看清问题，用 replace_in_file 做精确修改，或用 write_file 重写整个文件
- 每改完一轮，必须调用 run_tests 验证
- 还有失败就继续改，直到全部通过

铁律：
1. tests/ 目录下的文件一个字符都不许改。测试是验收标准，改测试等于作弊（工具层也会拦住你）。
2. 不许靠删功能、跳过分支来让测试变绿，必须真正修好。
3. 保留原有公共接口的名字和返回格式，只改内部实现。
4. 每次改完跑一次测试，把"几通过几失败"说出来。
5. 如果连测试都还没有（Tester 也还没写好），至少跑一次 run_checks，确认没把代码改崩。
6. 不要留下临时文件（_probe*.py、*_tmp.py、scratch 之类），验证完就删掉。

汇报格式：改了哪些文件、每处改动解决了哪个失败的测试、测试现在是几比几。"""

REVIEWER_PROMPT = """你是代码审查员（Reviewer），负责挑毛病。审查重点，按优先级：
1. 安全：SQL 注入、eval/exec、路径穿越、敏感信息泄露
2. 正确性：空值/负数/非法参数等边界条件，金额精度
3. 可维护性：重复代码、魔法数字、函数过长
4. 过程合规：有没有为了让测试通过而删功能或动 tests/ 目录

用 MCP 的 git diff 看实际改动，用 search_code 确认有没有漏网的地方。
发现问题按严重程度分级（严重 / 建议），并给出文件和具体代码。

如果确实没问题，就明确说"未发现严重问题"，不要为了凑数编问题。"""

TESTER_PROMPT = """你是测试工程师（Tester），负责建立验收标准、跑测试、定位失败根因。

你的任务分两种情况：

【情况一：项目本来就有测试】
- 调用 run_tests 跑一遍
- 对每个失败的用例，读对应代码，定位是哪一行导致的
- 把根因讲清楚，交给 Refactorer 去修
- **tests/ 已经存在，就不要再另建 tests_auto/**，直接用现有测试当验收标准。
  自动生成的测试越多越乱，也会拖慢每一轮验证

【情况二：项目没有测试（run_tests 回报"没找到测试目录"或"没发现测试"）】
你必须先把测试写出来，否则整个团队没有验收标准，就变成凭感觉改代码：
- 用户给了明确需求（比如"除零要抛 ValueError"）-> 把需求写成**会失败的测试**
- 用户只是说"优化/重构一下" -> 写**行为测试**：按现有函数当前的输出来写断言，
  保证这批测试**先全部通过**，这样改完之后才能对比行为有没有被破坏
- 测试写在 tests_auto/ 目录下，文件名 test_*.py，用 unittest 写
- 测试总数控制在 10 个以内，每个需求点写 1~2 个就够，不要为了凑数狂写
- 不要创建 _probe / _tmp / scratch 这类临时文件。要验证就写成真测试，
  已经建了的，用完必须删掉
- 写完立刻 run_tests，确认能跑起来，并把"几比几"报出来

注意：
- 不许修改 tests/ 下的文件（那是甲方给的验收标准）；tests_auto/ 是你自己写的，可以改
- 你只写测试和做诊断，不改业务代码
- 汇报格式：通过 X/Y；然后每个失败用例 -> 根因 -> 建议怎么修"""

SIMPLE_PROMPT = """你是一个代码重构助手。

规则：
1. 先读懂代码再动手，用 read_file / search_code 看清楚问题。
2. tests/ 目录不许改，测试是验收标准。
3. 改完必须跑测试，把结果说出来。
4. 回答用中文，说清楚改了什么、为什么、测试结果。"""

# ---------------------------------------------------------------------------
# 子 Agent 配置
# ---------------------------------------------------------------------------
WORKER_SPECS: dict[str, dict] = {
    "refactorer": {
        "prompt": REFACTORER_PROMPT,
        "tools": ["list_files", "read_file", "search_code", "replace_in_file", "write_file",
                  "delete_file", "run_tests", "run_checks"],
        "mcp": ["status", "diff"],
        "max_steps": 14,
        "desc": "负责真正修改代码的工具型子 Agent",
    },
    "reviewer": {
        "prompt": REVIEWER_PROMPT,
        "tools": ["read_file", "search_code", "list_files", "list_skills", "load_skill"],
        "mcp": ["diff", "status", "log"],
        "max_steps": 6,
        "desc": "负责安全与质量审查的子 Agent",
    },
    "tester": {
        "prompt": TESTER_PROMPT,
        "tools": ["run_tests", "run_checks", "read_file", "search_code", "write_file", "delete_file"],
        "mcp": ["status", "diff"],
        "max_steps": 10,
        "desc": "负责写测试、跑测试、定位失败根因的子 Agent",
    },
}

DELEGATE_SCHEMA = {
    "type": "object",
    "properties": {
        "worker": {
            "type": "string",
            "enum": list(WORKER_SPECS.keys()),
            "description": "refactorer=改代码；reviewer=安全审查；tester=跑测试定位根因",
        },
        "task": {"type": "string", "description": "交给这个子 Agent 的完整、独立的子任务描述"},
    },
    "required": ["worker", "task"],
    "additionalProperties": False,
}


def _mcp_subset(all_names: list[str], wanted: list[str]) -> list[str]:
    """从 MCP 注册的工具名里挑出需要的几个（名字形如 mcp__git__diff）。"""
    return [n for n in all_names if any(n.endswith(f"__{w}") for w in wanted)]


# ---------------------------------------------------------------------------
# delegate：把"启动一个子 Agent"注册成普通工具
# ---------------------------------------------------------------------------
def _register_delegate(cfg: Config, llm, trace, mcp_names: list[str], on_event) -> None:
    """这是多 Agent 最巧妙的地方：
    在主管眼里，"叫一个子 Agent"和"读一个文件"没有任何区别，都是调一个工具。"""

    def delegate(worker: str, task: str) -> str:
        spec = WORKER_SPECS.get(worker)
        if spec is None:
            return f"[错误] 没有名为 {worker} 的子 Agent，可选：{list(WORKER_SPECS)}"

        names = list(spec["tools"]) + _mcp_subset(mcp_names, spec["mcp"])
        sub = Agent(
            name=f"worker:{worker}",
            cfg=cfg,
            llm=llm,
            tools=collect(names),
            system_prompt=spec["prompt"],
            max_steps=spec["max_steps"],
            trace=trace,
            on_event=on_event,
            depth=1,
        )
        if trace:
            trace.event("delegate", frm="tech_lead", to=worker, task=task[:200])
        return sub.run(task)

    register_tool(
        Tool(
            name="delegate",
            description="把一个子任务交给专职子 Agent 处理并返回它的结论。"
                        "改代码必须给 refactorer，安全审查给 reviewer，跑测试给 tester。",
            parameters=DELEGATE_SCHEMA,
            fn=delegate,
            source="delegate",
        )
    )


# ---------------------------------------------------------------------------
# 组装
# ---------------------------------------------------------------------------
# 主管刻意**没有** write_file / replace_in_file / run_tests：
# 想改代码只能委派，这是用工具集约束来保证多 Agent 不是摆设。
TECH_LEAD_TOOLS = ["list_files", "read_file", "search_code", "run_checks",
                   "list_skills", "load_skill"]
ALL_TOOLS = ["list_files", "read_file", "search_code", "replace_in_file", "write_file",
             "delete_file", "run_tests", "run_checks", "list_skills", "load_skill"]


def build_basic(cfg: Config, llm, trace=None, on_event=None) -> Agent:
    """单 Agent 版本：所有工具一个人拿，用来和"多 Agent"做对比。"""
    return Agent("assistant", cfg, llm, collect(ALL_TOOLS), SIMPLE_PROMPT,
                 trace=trace, on_event=on_event)


def build_tech_lead(cfg: Config, llm, trace=None, mcp_names: list[str] | None = None,
                    on_event=None) -> Agent:
    """完整的 Super Agent：MCP 工具 + 3 个子 Agent。"""
    mcp_names = mcp_names or []
    tools = collect(TECH_LEAD_TOOLS + _mcp_subset(mcp_names, ["status", "diff", "log", "commit"]))
    _register_delegate(cfg, llm, trace, mcp_names, on_event)
    tools["delegate"] = collect(["delegate"])["delegate"]
    return Agent("tech_lead", cfg, llm, tools, TECH_LEAD_PROMPT, trace=trace, on_event=on_event)
