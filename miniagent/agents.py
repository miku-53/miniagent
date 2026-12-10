"""多 Agent 编排：SuperAgent + 2 个子 Agent。

结构（答辩时画这张图就行）：

                    ┌──────────────────────┐
    用户任务  ───▶  │  supervisor（主管）   │
                    │  有全部工具 + delegate│
                    └──────────┬───────────┘
                               │ 调 delegate 工具
                 ┌─────────────┴─────────────┐
                 ▼                           ▼
        ┌────────────────┐          ┌────────────────┐
        │ researcher     │          │ coder          │
        │ 查资料/读文件   │          │ 写代码/画图    │
        └────────────────┘          └────────────────┘

关键点：子 Agent 本身也是一个完整的 Agent（有自己的工具集和循环），
区别只在于它的工具被裁剪过、而且它不能再往下委派（depth 限制）。
"""

from __future__ import annotations

from .config import Config
from .loop import Agent
from .tools import Tool, collect, register_tool

SUPERVISOR_PROMPT = """你是一个数据分析团队的主管（SuperAgent）。

你的团队有 2 个专职子 Agent，用 delegate 工具调用它们：
- researcher：查资料、读文件、确认数据结构（有哪些字段、多少行、长什么样）
- coder：写 Python 代码做计算、画图、把结果写进文件

硬性规则：
1. 你不写代码、不画图、不写文件——这些"干活"的事必须 delegate 给 coder。
2. 需要先确认数据长什么样时，delegate 给 researcher（或者你自己用 read_file 快速看一眼）。
3. 任何算术都必须调用 calculator 工具，不许心算。模型算数是不可靠的。
4. 任何具体数字都必须来自工具或子 Agent 的真实返回，绝对不许凭记忆或推测。
5. 只有两种情况可以不调工具：打招呼、介绍你能做什么。
6. 子 Agent 会返回它自己的结论，你负责汇总成给用户的最终回答。
7. 最终回答用中文，结论先行，给出关键数字和产物文件路径。
8. 工具返回以 [错误] 开头时，读错误信息并换一种做法，不要重复同样的调用。"""

RESEARCHER_PROMPT = """你是资料研究员，负责把数据摸清楚。

你的任务：
- 确认有哪些文件、数据有多少行、字段名是什么、数据长什么样
- 可以用 MCP 数据源目录、list_dir、read_file、技能手册

你不做的事：复杂计算、画图、写最终结论（那是 coder 和主管的活）。
最后用简洁的中文汇报你的发现，必须包含具体的字段名和行数。"""

CODER_PROMPT = """你是数据工程师，负责计算和出图。

你的任务：
- 用 run_python 写代码算结果（优先用标准库）
- 用 make_chart 画图（不要用 matplotlib，环境里不一定有）
- 用 write_file 保存产物

注意：
- run_python 的工作目录是项目根目录，读数据直接写 'data/sales.csv'
- 所有产物必须写到 'workspace/' 下，禁止在项目根目录新建任何文件或目录
- 凡是数字都必须来自代码的真实输出，不许编
- 一次成功就汇报，不要反复验证已经完成的结果
- 汇报格式：关键数字 + 产物文件路径"""

WORKER_SPECS: dict[str, dict] = {
    "researcher": {
        "prompt": RESEARCHER_PROMPT,
        "tools": ["list_dir", "read_file", "list_skills", "load_skill", "http_get"],
        "max_steps": 6,
        "desc": "负责查资料、读文件、摸清数据结构的子 Agent",
        "mcp": True,
    },
    "coder": {
        "prompt": CODER_PROMPT,
        "tools": ["list_dir", "read_file", "run_python", "calculator", "write_file", "make_chart"],
        "max_steps": 10,
        "desc": "负责写代码做计算、画图、产出文件的子 Agent",
        "mcp": False,
    },
}

DELEGATE_SCHEMA = {
    "type": "object",
    "properties": {
        "worker": {
            "type": "string",
            "enum": list(WORKER_SPECS.keys()),
            "description": "researcher=查资料读文件；coder=写代码算数据画图",
        },
        "task": {"type": "string", "description": "交给这个子 Agent 的独立、完整的子任务描述"},
    },
    "required": ["worker", "task"],
    "additionalProperties": False,
}


def _register_delegate(cfg: Config, llm, trace, mcp_names: list[str], on_event) -> None:
    """把 delegate 注册成一个普通工具——这是多 Agent 最巧妙的地方：
    在主管眼里，"叫一个子 Agent" 和 "读一个文件" 没有任何区别，都是调一个工具。"""

    def delegate(worker: str, task: str) -> str:
        spec = WORKER_SPECS.get(worker)
        if spec is None:
            return f"[错误] 没有名为 {worker} 的子 Agent，可选：{list(WORKER_SPECS)}"

        tools = collect(spec["tools"])
        if spec["mcp"]:
            tools.update(collect(mcp_names))

        sub = Agent(
            name=f"worker:{worker}",
            cfg=cfg,
            llm=llm,
            tools=tools,
            system_prompt=spec["prompt"],
            max_steps=spec["max_steps"],
            trace=trace,
            on_event=on_event,
            depth=1,
        )
        if trace:
            trace.event("delegate", frm="supervisor", to=worker, task=task[:200])
        return sub.run(task)

    register_tool(
        Tool(
            name="delegate",
            description="把一个子任务交给专职子 Agent 处理，返回它的结论。"
            "complex 任务请拆成子任务分别委派。",
            parameters=DELEGATE_SCHEMA,
            fn=delegate,
            source="delegate",
        )
    )


# 主管（SuperAgent）能用的工具：只有"看"和"轻计算"。
# 故意不给 run_python / make_chart / write_file —— 这样"干活"必须委派给子 Agent，
# 主管才能真正扮演"规划者 + 汇总者"的角色。这也是多 Agent 架构最核心的取舍。
SUPERVISOR_TOOLS = ["list_dir", "read_file", "calculator", "list_skills", "load_skill"]

# 单 Agent 模式用：全部工具都给，用来对比"一个 Agent 全干"的效果
ALL_TOOLS = SUPERVISOR_TOOLS + ["run_python", "make_chart", "write_file", "http_get"]

SIMPLE_PROMPT = """你是一个数据分析助手，运行在「思考 → 调用工具 → 观察结果」的循环里。

规则：
1. 不要凭空猜测数据，具体数字必须来自工具返回。
2. 需要读文件、计算、画图时用工具，不要心算。
3. 打招呼、问你能做什么这类问题直接回答，不必调用工具。
4. 回答用中文，结论先行，给出关键数字和文件路径。
5. 工具返回 [错误] 时，读错误信息并换一种做法。"""


def build_basic(cfg: Config, llm, trace=None, on_event=None) -> Agent:
    """不带多 Agent 的版本，用来对比"单 Agent 也能干活"。"""
    return Agent("assistant", cfg, llm, collect(ALL_TOOLS), SIMPLE_PROMPT,
                 trace=trace, on_event=on_event)


def build_supervisor(cfg: Config, llm, trace=None, mcp_names: list[str] | None = None,
                     on_event=None) -> Agent:
    """带 MCP 工具 + 2 个子 Agent 的完整版本。"""
    mcp_names = mcp_names or []
    tools = collect(SUPERVISOR_TOOLS + mcp_names)
    _register_delegate(cfg, llm, trace, mcp_names, on_event)
    tools["delegate"] = collect(["delegate"])["delegate"]
    return Agent("supervisor", cfg, llm, tools, SUPERVISOR_PROMPT, trace=trace, on_event=on_event)
