"""评测：用一组固定题目跑一遍，算出通过率。

这是本项目的"独立功能"之一。
它回答的是"你怎么知道它好不好用"——不能只靠感觉，要有可重复的数字。
答辩时可以直接说：「9 道题，通过 8 道，失败的那道是……原因是……」

每道题的判定只有两条：
    1. 该调的工具调了没有（must_call_any）
    2. 最终回答里有没有关键结论（answer_any）
两条都满足才算通过。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .agents import build_supervisor
from .config import EVAL_CASES, RUNS, Config
from .trace import Trace


def load_cases(path: str | Path | None = None) -> list[dict]:
    p = Path(path) if path else EVAL_CASES
    if not p.exists():
        raise FileNotFoundError(f"找不到评测题目：{p}")
    return json.loads(p.read_text(encoding="utf-8"))


def check(case: dict, tools_called: list[str], answer: str) -> tuple[bool, str]:
    want_tools = case.get("must_call_any") or []
    want_text = case.get("answer_any") or []

    tool_ok = (not want_tools) or any(t in tools_called for t in want_tools)
    text_ok = (not want_text) or any(t in answer for t in want_text)

    problems = []
    if not tool_ok:
        problems.append(f"没调用 {want_tools}（实际调用：{tools_called}）")
    if not text_ok:
        problems.append(f"回答里没有 {want_text}")
    return (tool_ok and text_ok), "；".join(problems)


def run_eval(cfg: Config, llm, mcp_names: list[str] | None = None,
             cases_path: str | Path | None = None, limit: int | None = None,
             on_case=None) -> dict:
    cases = load_cases(cases_path)
    if limit:
        cases = cases[:limit]

    started = time.strftime("%Y-%m-%d %H:%M:%S")
    t0 = time.time()
    results = []

    for i, case in enumerate(cases, 1):
        trace = Trace(name=f"eval-{case['id']}")
        agent = build_supervisor(cfg, llm, trace, mcp_names or [])
        answer = agent.run(case["task"])
        tools_called = [e["name"] for e in trace.events if e["kind"] == "tool"]
        ok, why = check(case, tools_called, answer)
        row = {
            "id": case["id"],
            "task": case["task"],
            "ok": ok,
            "why": why,
            "tools": tools_called,
            "answer": answer[:400],
            "stats": trace.stats(cfg),
            "trace": str(trace.path),
        }
        results.append(row)
        if on_case:
            on_case(i, len(cases), row)

    passed = sum(1 for r in results if r["ok"])
    report = {
        "started": started,
        "duration_ms": int((time.time() - t0) * 1000),
        "total": len(results),
        "passed": passed,
        "rate": round(passed / len(results), 3) if results else 0.0,
        "cases": results,
    }
    _save(report, cfg)
    return report


def _save(report: dict, cfg: Config) -> None:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    RUNS.mkdir(parents=True, exist_ok=True)
    (RUNS / f"eval-{stamp}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    lines = [
        "# 评测报告",
        "",
        f"- 时间：{report['started']}",
        f"- 通过率：**{report['passed']}/{report['total']}（{report['rate'] * 100:.0f}%）**",
        f"- 总耗时：{report['duration_ms'] / 1000:.1f}s",
        "",
        "| # | 题目 | 结果 | 调用工具 | 说明 |",
        "|---|---|---|---|---|",
    ]
    for i, r in enumerate(report["cases"], 1):
        tools_ = ", ".join(dict.fromkeys(r["tools"])) or "-"
        mark = "通过" if r["ok"] else "未通过"
        lines.append(f"| {i} | {r['task']} | {mark} | {tools_} | {r['why'] or '-'} |")
    lines.append("")
    (RUNS / "eval-report.md").write_text("\n".join(lines), encoding="utf-8")
