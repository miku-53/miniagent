#!/usr/bin/env python
"""命令行入口。

用法（在本目录下执行）：

    python run.py                    交互模式，一次输入一个需求
    python run.py ask "把 shop.py 重构到测试全过"
    python run.py demo               完整演示：基线测试 -> Agent 重构 -> 验收 -> git 记录
    python run.py eval               跑评测集，输出通过率
    python run.py tools              看当前 Agent 有哪些工具
    python run.py trace              查看最近一次运行的轨迹
    python run.py reset              把工作仓库恢复到初始状态（4 通过 / 6 失败）
    python run.py web                打开网页版 UI
    python run.py mcp                单独启动 Git MCP server（调试用）

常用参数：
    --mock      强制离线模拟（不调用真实模型）
    --simple    单 Agent 模式（不用多 Agent，对比用）
"""

from __future__ import annotations

import argparse
import json
import sys
import time

# Windows 控制台默认可能是 GBK，输出中文会报错，这里统一切到 UTF-8
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

from miniagent.agents import build_basic, build_tech_lead
from miniagent.config import get_config
from miniagent.llm import make_llm
from miniagent.repoutil import (
    DEMO_DIR,
    REPO,
    clear_source,
    current_source,
    ensure_repo,
    export_project,
    git,
    reset_repo,
    restore_stash,
    run_tests,
    stash_repo,
    use_project,
)
from miniagent.trace import Trace, latest_trace, render

BANNER = r"""
  miniagent - 代码重构 Agent
  循环: 思考 -> 调用工具 -> 观察结果 -> 再思考
  团队: Tech Lead + Refactorer + Reviewer + Tester
"""

DEMO_TASK = (
    "重构 legacy/shop.py，让 tests/ 里的 10 个测试全部通过。"
    "要求：不许修改 tests/ 目录，不许删功能，保持公共接口不变。"
    "最后用 git 提交这次改动。"
)


# ---------------------------------------------------------------------------
# 事件打印
# ---------------------------------------------------------------------------
class Printer:
    def __init__(self, quiet: bool = False) -> None:
        self.quiet = quiet
        self.step = 0

    def __call__(self, kind: str, d: dict) -> None:
        if self.quiet:
            return
        agent = d.get("agent", "")
        tag = "" if agent in ("tech_lead", "assistant") else f"[{agent}] "
        if kind == "llm":
            self.step += 1
            print(f"{tag}[{self.step:02d}] 思考  {d.get('latency_ms', 0)}ms  "
                  f"token {d.get('prompt_tokens', 0)}->{d.get('completion_tokens', 0)}")
        elif kind == "tool":
            args = json.dumps(d.get("args", {}), ensure_ascii=False)
            if len(args) > 88:
                args = args[:88] + "..."
            print(f"{tag}     -> 调用 {d.get('name')}({args})  {d.get('ms', 0)}ms")
            text = str(d.get("result", "")).replace("\n", " | ")
            flag = "OK " if d.get("ok") else "ERR"
            print(f"{tag}        {flag} {text[:120]}")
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

    ensure_repo()
    llm = make_llm(cfg)
    trace = Trace(name=args.name or "run")
    printer = Printer(quiet=args.quiet)

    mcp_names: list[str] = []
    mcp_client = None
    if not args.no_mcp:
        try:
            from miniagent.mcp_client import connect_git_server

            mcp_client, mcp_names = connect_git_server()
        except Exception as e:  # noqa: BLE001
            print(f"[警告] Git MCP server 启动失败，跳过：{e}")

    if args.simple:
        agent = build_basic(cfg, llm, trace, printer)
    else:
        agent = build_tech_lead(cfg, llm, trace, mcp_names, printer)

    return cfg, agent, trace, mcp_client


def show_banner(cfg, agent) -> None:
    print(BANNER)
    mode = "离线模拟（MockLLM）" if cfg.mock else f"真实模型 {cfg.model}"
    if cfg.mock:
        mode += f"  <- {cfg.mock_reason}"
    print(f"  模式   : {mode}")
    print(f"  Agent  : {agent.name}，工具 {len(agent.tools)} 个，最多 {agent.max_steps} 步")
    print(f"  仓库   : {REPO}")
    print()
    print("  第一次用先跑：python run.py check（验证配置，10 秒，不花钱）")
    print("  完整演示：    python run.py demo     网页版：python run.py web")
    print()


# ---------------------------------------------------------------------------
# 子命令
# ---------------------------------------------------------------------------
def cmd_chat(args) -> int:
    cfg, agent, trace, mcp = build_runtime(args)
    try:
        show_banner(cfg, agent)
        print("输入需求回车执行；/tools 看工具，/test 跑测试，/trace 看轨迹，/exit 退出")
        print()
        print("  可以试试：")
        print("    /test")
        print("    看一下项目里有哪些文件")
        print("    把 build_user_query 改成收到非整数就抛 ValueError")
        print()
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
            if line == "/test":
                print(run_tests())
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


def cmd_demo(args) -> int:
    print(BANNER)

    # ① 先把仓库恢复出厂设置（必须在起 MCP server 之前做）
    print("=" * 74)
    print("【0】重置工作仓库")
    print("-" * 74)
    print(reset_repo())
    print()
    print("【基线】重构前跑一遍测试")
    print("-" * 74)
    print(run_tests(detail=False))
    print()

    # ② 交给 Agent
    cfg, agent, trace, mcp = build_runtime(args)
    try:
        print("=" * 74)
        print("【1】交给 Agent 重构")
        print(f"任务：{DEMO_TASK}")
        print("-" * 74)
        t0 = time.time()
        answer = agent.run(DEMO_TASK)
        print(f"\n[Agent 结论]（{(time.time() - t0):.1f}s）\n{answer}\n")

        # ③ 验收
        print("=" * 74)
        print("【2】验收：再跑一遍测试（这一步不是 Agent 跑的，是我直接跑的）")
        print("-" * 74)
        print(run_tests(detail=False))
        print()

        # ④ git 记录
        print("=" * 74)
        print("【3】git 记录（客观证据：到底改了什么）")
        print("-" * 74)
        _, log = git("log", "--oneline", "--no-color")
        print(log.strip() or "(没有提交)")
        print()
        _, stat = git("diff", "--stat", "HEAD~1" if _has_two_commits() else "HEAD", "--no-color")
        print(stat.strip() or "(没有差异)")

        st = trace.stats(cfg)
        print()
        print(f"[本次统计] 思考 {st['steps']} 次 | 工具 {st['tool_calls']} 次"
              f"（失败 {st['tool_failed']}） | tokens {st['total_tokens']}"
              f" | 约 {st['cost']:.4f} 元")
        print(f"[轨迹] {trace.path}")
        return 0
    finally:
        if mcp:
            mcp.close()


def _has_two_commits() -> bool:
    code, out = git("rev-list", "--count", "HEAD")
    try:
        return int((out or "0").strip()) >= 2
    except ValueError:
        return False


def cmd_eval(args) -> int:
    from miniagent.eval import run_eval

    cfg = get_config()
    if args.mock:
        cfg.mock = True
        cfg.force_mock = True
    ensure_repo()
    # 评测会改工作仓库（其中一道题要改代码）。先整份备份，跑完还原，
    # 这样用户之前的改动和提交记录都不会丢。
    stashed = stash_repo()
    llm = make_llm(cfg)

    mcp_names: list[str] = []
    mcp_client = None
    if not args.no_mcp:
        from miniagent.mcp_client import connect_git_server

        mcp_client, mcp_names = connect_git_server()

    def on_case(i, total, row):
        mark = "通过" if row["ok"] else "未通过"
        print(f"[{i}/{total}] {row['id']:<14} {mark}  {row['why']}")

    try:
        print(f"\n开始评测：模型={'mock' if cfg.mock else cfg.model}\n")
        report = run_eval(cfg, llm, mcp_names, limit=args.limit, on_case=on_case)
        print("\n" + "=" * 60)
        print(f"通过率：{report['passed']}/{report['total']} "
              f"({report['rate'] * 100:.0f}%)   用时 {report['duration_ms'] / 1000:.1f}s")
        print("详细报告：runs/eval-report.md")
        return 0
    finally:
        if mcp_client:
            mcp_client.close()
        if stashed and restore_stash():
            print("[提示] 评测结束，工作仓库已还原到评测前的状态")


def cmd_tools(args) -> int:
    cfg, agent, trace, mcp = build_runtime(args)
    try:
        show_banner(cfg, agent)
        print("主管（Tech Lead）可用工具：\n")
        for t in agent.tools.values():
            print(f"  {t.name:<24} [{t.source}]")
            print(f"      {t.description[:72]}")
            print(f"      参数：{list(t.parameters.get('properties', {}))}")
        from miniagent.tools import list_skill_meta

        print("\n技能手册：")
        for name, desc in list_skill_meta():
            print(f"  {name:<22} {desc}")
        return 0
    finally:
        if mcp:
            mcp.close()


def cmd_trace(args) -> int:
    cfg = get_config()
    path = args.path or latest_trace()
    if not path:
        print('还没有任何轨迹文件，先跑一次 python run.py ask "..."')
        return 1
    print(render(path, cfg))
    return 0


def cmd_check(args) -> int:
    """验证当前配置能不能跑通：连通性 + 工具调用支持。

    换供应商（DeepSeek / 通义 / 智谱 / Kimi / 本地 Ollama …）时先跑这个，
    省得在答辩现场才发现模型不支持 tools。
    """
    cfg = get_config()
    print("当前配置：")
    print(f"  接口   : {cfg.base_url}/chat/completions")
    print(f"  模型   : {cfg.model}")
    if cfg.api_key:
        k = cfg.api_key
        print(f"  Key    : {k[:7]}...{k[-4:]}（长度 {len(k)}）")
    else:
        print("  Key    : (未配置)")

    if cfg.mock:
        print(f"\n  模式   : 离线模拟（{cfg.mock_reason}）")
        print("  结论   : 可以跑，但用的是规则引擎不是真模型。")
        return 0

    llm = make_llm(cfg)

    print("\n[1/2] 连通性测试…")
    try:
        r = llm.chat([{"role": "user", "content": "只回复两个字：收到"}])
        text = (r["content"] or "").strip().replace("\n", " ")[:40]
        print(f"      OK  模型返回：{text}")
    except Exception as e:  # noqa: BLE001
        print(f"      失败：{str(e)[:400]}")
        print("\n  常见原因：Key 错了 / base_url 少了 /v1 / 网络或代理问题 / 余额用完")
        return 1

    print("\n[2/2] 工具调用（function calling）测试…")
    ping = {
        "type": "function",
        "function": {
            "name": "ping",
            "description": "测试连通性用，调用它并传入 msg 参数",
            "parameters": {"type": "object",
                           "properties": {"msg": {"type": "string"}},
                           "required": ["msg"]},
        },
    }
    try:
        r = llm.chat([{"role": "user", "content": "请调用 ping 工具，msg 传 'hello'"}], [ping])
        calls = r["tool_calls"]
        if calls:
            print(f"      支持  发起调用 {calls[0]['name']}({json.dumps(calls[0]['arguments'], ensure_ascii=False)})")
            print("\n  结论：可以正常使用本项目的全部功能。")
            return 0
        print("      不支持  模型没有返回 tool_calls")
        print("\n  结论：这个模型很可能不支持 function calling，"
              "Agent 的循环会退化成普通聊天。换一个支持 tools 的模型。")
        return 1
    except Exception as e:  # noqa: BLE001
        print(f"      失败：{str(e)[:400]}")
        print("\n  结论：接口能聊天但不接受 tools 参数，换模型或换供应商。")
        return 1


def cmd_reset(args) -> int:
    if getattr(args, "demo", False):
        clear_source()
        print("已切回内置 demo")
    else:
        src = current_source()
        if src != DEMO_DIR:
            print(f"当前种子：{src}")
            print("（想切回内置 demo 用：python run.py reset --demo）")
    print(reset_repo())
    print()
    print(run_tests(detail=False))
    return 0


def cmd_use(args) -> int:
    """把用户自己的项目设为工作副本的来源。"""
    print(f"把「{args.path}」设为工作仓库的来源…")
    msg = use_project(args.path)
    print(msg)
    if msg.startswith("[错误]"):
        return 1

    src = current_source()
    if not (src / "tests").is_dir():
        print()
        print("[提示] 这个目录里没有 tests/ 目录。没关系：")
        print("       Tech Lead 会让 Tester 先在 tests_auto/ 下写一批测试当验收标准，")
        print("       再让 Refactorer 动手改。你给了明确需求就写失败测试，只说'优化'就锁现有行为。")

    print()
    print(run_tests(detail=False))
    print()
    print("接下来可以： python run.py web")
    print("             python run.py ask \"把 xxx 改成 yyy\"")
    print()
    print("改完之后：先看左边的 Diff 确认没问题，再导出到一个**新目录**：")
    print("    python run.py export \"%s_fixed\"" % src)
    print("确认无误后，再把它覆盖回原目录（建议先备份）。")
    print("Agent 只改 workspace/repo 里的副本，你的原目录一个字节都不会动。")
    return 0


def cmd_export(args) -> int:
    """把工作仓库里改好的代码导出到指定目录。"""
    summary = run_tests(detail=False)
    print(summary)
    if "0 失败" not in summary and "没找到测试" not in summary:
        print("\n[警告] 测试还没全过。2 秒后仍然导出，不想导出现在按 Ctrl+C。")
        time.sleep(2)
    print()
    print(export_project(args.path))
    return 0


def cmd_mcp(args) -> int:
    from miniagent.mcp_git import main as server_main

    print("[MCP] demo server 已启动，按 JSON-RPC 一行一条消息输入（Ctrl+C 退出）")
    server_main()
    return 0


def cmd_web(args) -> int:
    import webui

    return webui.main(port=args.port)


# ---------------------------------------------------------------------------
def main() -> int:
    p = argparse.ArgumentParser(
        description="miniagent —— 代码重构 Agent（Tech Lead + Refactorer + Reviewer + Tester）",
        epilog=(
            "常用例子:\n"
            "  python run.py check                 验证模型配置能不能用（10 秒，不花钱）\n"
            "  python run.py demo                  完整演示：4/10 -> 10/10（约 2 分钟，约 0.3 元）\n"
            "  python run.py web                   打开网页版（左边 diff，右边对话流）\n"
            "  python run.py ask \"把 shop.py 改到测试全过\"\n"
            "  python run.py --mock demo           免费跑流程，不调用真模型\n"
            "  python run.py reset                 仓库恢复成 4 通过 / 6 失败\n"
            "\n完整操作说明看 使用手册.md"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--mock", action="store_true", help="强制离线模拟，不调用真实模型")
    p.add_argument("--simple", action="store_true", help="单 Agent 模式")
    p.add_argument("--no-mcp", action="store_true", help="不连接 MCP server")
    p.add_argument("--quiet", action="store_true", help="不打印过程")
    p.add_argument("--name", default="", help="给这次运行起个名字")

    sub = p.add_subparsers(dest="cmd")

    sp = sub.add_parser("ask", help="执行单个需求")
    sp.add_argument("task")
    sub.add_parser("demo", help="跑完整演示")
    sp = sub.add_parser("eval", help="跑评测集")
    sp.add_argument("--limit", type=int, default=0, help="只跑前 N 道题")
    sub.add_parser("tools", help="列出所有工具")
    sp = sub.add_parser("trace", help="查看轨迹")
    sp.add_argument("path", nargs="?", default="")
    sp = sub.add_parser("reset", help="重置工作仓库")
    sp.add_argument("--demo", action="store_true", help="切回内置 demo 当种子")
    sp = sub.add_parser("use", help="用你自己的项目当工作仓库")
    sp.add_argument("path", help="你项目所在的目录，例如 \"D:\\code\\myproj\"")
    sp = sub.add_parser("export", help="把改好的代码导出到目录")
    sp.add_argument("path", help="导出到哪个目录（可以就是你的原项目）")
    sub.add_parser("check", help="检查当前模型配置能不能跑通（连通性 + 工具调用）")
    sub.add_parser("mcp", help="单独启动 Git MCP server")
    sp = sub.add_parser("web", help="打开网页版")
    sp.add_argument("--port", type=int, default=8000)

    args = p.parse_args()
    handlers = {
        "ask": cmd_ask, "demo": cmd_demo, "eval": cmd_eval, "tools": cmd_tools,
        "trace": cmd_trace, "reset": cmd_reset, "mcp": cmd_mcp, "web": cmd_web,
        "check": cmd_check, "use": cmd_use, "export": cmd_export,
    }
    handler = handlers.get(args.cmd, cmd_chat)
    try:
        return handler(args)
    except KeyboardInterrupt:
        print("\n[中断] 已退出")
        return 130


if __name__ == "__main__":
    sys.exit(main())
