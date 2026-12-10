#!/usr/bin/env python
"""命令行入口。

用法（在本目录下执行）：

    python run.py                    交互模式，一次输入一个任务
    python run.py ask "画个柱状图"    执行单个任务
    python run.py demo               跑完整演示（录屏用这个）
    python run.py eval               跑评测集，输出通过率
    python run.py tools              看当前 Agent 有哪些工具
    python run.py trace              查看最近一次运行的轨迹
    python run.py trace runs/xxx.jsonl
    python run.py mcp                单独启动 demo MCP server（调试用）

常用参数：
    --mock      强制离线模拟（不调用真实模型，用来验证框架本身）
    --simple    不用多 Agent，单 Agent 直接干活（对比用）
    --no-mcp    不连接 MCP server
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

# Windows 控制台默认可能是 GBK，输出中文会报错，这里统一切到 UTF-8
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

from miniagent.agents import build_basic, build_supervisor
from miniagent.config import WORKSPACE, get_config
from miniagent.llm import make_llm
from miniagent.trace import Trace, latest_trace, render

BANNER = r"""
  miniagent - 一个从零手写的 Agent
  循环: 思考 -> 调用工具 -> 观察结果 -> 再思考
"""


# ---------------------------------------------------------------------------
# 事件打印
# ---------------------------------------------------------------------------
class Printer:
    """把 Agent 循环里的每个事件打到屏幕上。"""

    def __init__(self, quiet: bool = False) -> None:
        self.quiet = quiet
        self.step = 0

    def __call__(self, kind: str, d: dict) -> None:
        if self.quiet:
            return
        agent = d.get("agent", "")
        tag = "" if agent in ("supervisor", "assistant") else f"[{agent}] "
        if kind == "llm":
            self.step += 1
            print(f"{tag}[{self.step:02d}] 思考  {d.get('latency_ms', 0)}ms  "
                  f"token {d.get('prompt_tokens', 0)}->{d.get('completion_tokens', 0)}")
        elif kind == "tool":
            args = json.dumps(d.get("args", {}), ensure_ascii=False)
            if len(args) > 90:
                args = args[:90] + "..."
            print(f"{tag}     -> 调用 {d.get('name')}({args})  {d.get('ms', 0)}ms")
            text = str(d.get("result", "")).replace("\n", " | ")
            flag = "OK " if d.get("ok") else "ERR"
            print(f"{tag}        {flag} {text[:130]}")
        elif kind == "error":
            print(f"{tag}[!] {d.get('error')}")


# ---------------------------------------------------------------------------
# 组装运行环境
# ---------------------------------------------------------------------------
def build_runtime(args):
    cfg = get_config()
    if args.mock:
        cfg.mock = True
        cfg.force_mock = True

    llm = make_llm(cfg)
    trace = Trace(name=args.name or "run")
    printer = Printer(quiet=args.quiet)

    mcp_names: list[str] = []
    mcp_client = None
    if not args.no_mcp:
        try:
            from miniagent.mcp_client import connect_demo_server

            mcp_client, mcp_names = connect_demo_server()
        except Exception as e:  # noqa: BLE001
            print(f"[警告] MCP server 启动失败，跳过：{e}")

    if args.simple:
        agent = build_basic(cfg, llm, trace, printer)
    else:
        agent = build_supervisor(cfg, llm, trace, mcp_names, printer)

    return cfg, agent, trace, mcp_client


def show_banner(cfg, agent) -> None:
    print(BANNER)
    mode = "离线模拟（MockLLM）" if cfg.mock else f"真实模型 {cfg.model}"
    if cfg.mock:
        mode += f"  <- {cfg.mock_reason}"
    print(f"  模式   : {mode}")
    print(f"  接口   : {cfg.base_url}")
    print(f"  Agent  : {agent.name}，工具 {len(agent.tools)} 个，最多 {agent.max_steps} 步")
    print()


# ---------------------------------------------------------------------------
# 各个子命令
# ---------------------------------------------------------------------------
def cmd_chat(args) -> int:
    cfg, agent, trace, mcp = build_runtime(args)
    try:
        show_banner(cfg, agent)
        print("输入任务回车执行；/tools 看工具，/trace 看轨迹，/exit 退出\n")
        while True:
            try:
                line = input("你> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            if line in ("/exit", "/quit", "exit", "quit"):
                break
            if line == "/tools":
                print(agent.describe())
                print()
                continue
            if line == "/trace":
                print(render(trace.path, cfg))
                print()
                continue

            print()
            answer = agent.run(line)
            print(f"\n[回答]\n{answer}\n")
        print(f"本次轨迹已保存：{trace.path}")
        return 0
    finally:
        if mcp:
            mcp.close()


def cmd_ask(args) -> int:
    cfg, agent, trace, mcp = build_runtime(args)
    try:
        show_banner(cfg, agent)
        t0 = time.time()
        answer = agent.run(args.task)
        print(f"\n[回答]（{(time.time() - t0):.1f}s）\n{answer}")
        print(f"\n[轨迹] {trace.path}")
        st = trace.stats(cfg)
        print(f"[统计] 思考 {st['steps']} 次，工具 {st['tool_calls']} 次"
              f"（失败 {st['tool_failed']}），tokens {st['total_tokens']}，"
              f"约 {st['cost']:.4f} 元")
        return 0
    finally:
        if mcp:
            mcp.close()


DEMO_STAGES = [
    ("1/4  MCP 远程工具", "外部数据平台上有哪些数据集？"),
    ("2/4  工具调用 + 代码执行", "用 Python 统计 data/sales.csv 的全年总销售额，并告诉我哪个月最高"),
    ("3/4  生成图表产物", "画一张 2024 年各月销售额柱状图，标签用月份，保存到 workspace/sales_chart.svg"),
    ("4/4  多 Agent 协作", "完整分析 data/sales.csv：找出销售额最高的月份，画图保存到 workspace/chart_month.svg，"
                    "并写成 workspace/report.md，最后给我结论"),
]


def cmd_demo(args) -> int:
    cfg, agent, trace, mcp = build_runtime(args)
    try:
        show_banner(cfg, agent)
        for title, task in DEMO_STAGES:
            print("=" * 72)
            print(f"### {title}")
            print(f"任务：{task}")
            print("-" * 72)
            t0 = time.time()
            answer = agent.run(task)
            print(f"\n[结论] （{(time.time() - t0):.1f}s）")
            print(answer[:800])
            print()
        print("=" * 72)
        st = trace.stats(cfg)
        print(f"[本次演示统计] 思考 {st['steps']} 次 | 工具 {st['tool_calls']} 次"
              f"（失败 {st['tool_failed']}） | tokens {st['total_tokens']}"
              f" | 约 {st['cost']:.4f} 元")
        print(f"[轨迹] {trace.path}")
        files = sorted(p for p in WORKSPACE.rglob("*") if p.is_file() and not p.name.startswith("_"))
        print("[产物] workspace 下生成了：")
        for f in files:
            print(f"        {f.relative_to(WORKSPACE)}  ({f.stat().st_size}B)")
        return 0
    finally:
        if mcp:
            mcp.close()


def cmd_eval(args) -> int:
    from miniagent.eval import run_eval

    cfg = get_config()
    if args.mock:
        cfg.mock = True
        cfg.force_mock = True
    llm = make_llm(cfg)

    mcp_names: list[str] = []
    mcp_client = None
    if not args.no_mcp:
        from miniagent.mcp_client import connect_demo_server

        mcp_client, mcp_names = connect_demo_server()

    def on_case(i, total, row):
        mark = "通过" if row["ok"] else "未通过"
        print(f"[{i}/{total}] {row['id']:<14} {mark}  {row['why']}")

    try:
        print(f"\n开始评测：模型={'mock' if cfg.mock else cfg.model}\n")
        report = run_eval(cfg, llm, mcp_names, limit=args.limit, on_case=on_case)
        print("\n" + "=" * 60)
        print(f"通过率：{report['passed']}/{report['total']} "
              f"({report['rate'] * 100:.0f}%)   用时 {report['duration_ms'] / 1000:.1f}s")
        print(f"详细报告：runs/eval-report.md")
        return 0
    finally:
        if mcp_client:
            mcp_client.close()


def cmd_tools(args) -> int:
    cfg, agent, trace, mcp = build_runtime(args)
    try:
        show_banner(cfg, agent)
        print("可用工具：\n")
        for t in agent.tools.values():
            print(f"  {t.name:<26} [{t.source}]")
            print(f"      {t.description[:70]}")
            print(f"      参数：{list(t.parameters.get('properties', {}))}")
        print(f"\n技能：")
        from miniagent.tools import list_skill_meta

        for name, desc in list_skill_meta():
            print(f"  {name:<20} {desc}")
        return 0
    finally:
        if mcp:
            mcp.close()


def cmd_trace(args) -> int:
    cfg = get_config()
    path = args.path or latest_trace()
    if not path:
        print("还没有任何轨迹文件，先跑一次 python run.py ask \"...\"")
        return 1
    print(render(path, cfg))
    return 0


def cmd_mcp(args) -> int:
    from miniagent.mcp_server import main as server_main

    print("[MCP] demo server 已启动，按 JSON-RPC 一行一条消息输入（Ctrl+C 退出）")
    server_main()
    return 0


# ---------------------------------------------------------------------------
def main() -> int:
    p = argparse.ArgumentParser(description="miniagent 命令行")
    p.add_argument("--mock", action="store_true", help="强制离线模拟，不调用真实模型")
    p.add_argument("--simple", action="store_true", help="单 Agent 模式（不用多 Agent）")
    p.add_argument("--no-mcp", action="store_true", help="不连接 MCP server")
    p.add_argument("--quiet", action="store_true", help="不打印过程，只要结果")
    p.add_argument("--name", default="", help="给这次运行起个名字，用于轨迹文件名")

    sub = p.add_subparsers(dest="cmd")

    sp = sub.add_parser("ask", help="执行单个任务")
    sp.add_argument("task")

    sp = sub.add_parser("demo", help="跑完整演示")
    sp = sub.add_parser("eval", help="跑评测集")
    sp.add_argument("--limit", type=int, default=0, help="只跑前 N 道题")

    sp = sub.add_parser("tools", help="列出所有工具")
    sp = sub.add_parser("trace", help="查看轨迹")
    sp.add_argument("path", nargs="?", default="")
    sp = sub.add_parser("mcp", help="单独启动 demo MCP server")

    args = p.parse_args()
    handlers = {
        "ask": cmd_ask, "demo": cmd_demo, "eval": cmd_eval,
        "tools": cmd_tools, "trace": cmd_trace, "mcp": cmd_mcp,
    }
    handler = handlers.get(args.cmd, cmd_chat)
    try:
        return handler(args)
    except KeyboardInterrupt:
        print("\n[中断] 已退出")
        return 130


if __name__ == "__main__":
    sys.exit(main())
