"""轨迹（trace）：把 Agent 的每一步都记下来。

为什么要有它：
1. 板书要求"工作过程"——轨迹文件就是最硬的过程证据；
2. 答辩时可以直接把一次运行的步骤树打印出来，比讲十页 PPT 直观；
3. 统计 token / 耗时 / 花费，这也是本项目的"独立功能"之一。

格式：一行一个事件（JSONL），方便用任何工具后处理。
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from .config import RUNS, Config

_sessions: list["Trace"] = []


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Trace:
    """一次运行的轨迹。每个 Agent（含子 Agent）共用一个实例。"""

    def __init__(self, name: str = "session", path: Path | None = None) -> None:
        self.name = name
        if path:
            self.path = Path(path)
        else:
            # 同一秒内跑两次不能互相覆盖，所以重名时自动加序号
            stamp = time.strftime("%Y%m%d-%H%M%S")
            self.path = RUNS / f"{stamp}-{name}.jsonl"
            n = 2
            while self.path.exists():
                self.path = RUNS / f"{stamp}-{name}-{n}.jsonl"
                n += 1
        self.events: list[dict] = []
        self.start = time.time()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("", encoding="utf-8")  # 清空上一次同名文件
        _sessions.append(self)
        self.event("session_start", name=name)

    # -- 写入 --------------------------------------------------------------
    def event(self, kind: str, **fields) -> dict:
        rec = {"ts": _now_iso(), "elapsed_ms": int((time.time() - self.start) * 1000), "kind": kind}
        rec.update(fields)
        self.events.append(rec)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def llm(self, agent: str, step: int, latency_ms: int, usage: dict) -> None:
        self.event(
            "llm",
            agent=agent,
            step=step,
            latency_ms=latency_ms,
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
        )

    def tool(self, agent: str, step: int, name: str, args: dict, ok: bool, ms: int, result: str) -> None:
        self.event(
            "tool",
            agent=agent,
            step=step,
            name=name,
            args=args,
            ok=ok,
            ms=ms,
            result=str(result)[:300],
        )

    def final(self, agent: str, text: str) -> None:
        self.event("final", agent=agent, text=str(text)[:500])

    # -- 统计 --------------------------------------------------------------
    def stats(self, cfg: Config | None = None) -> dict:
        ev = self.events
        llm = [e for e in ev if e["kind"] == "llm"]
        tools_ = [e for e in ev if e["kind"] == "tool"]
        pt = sum(e.get("prompt_tokens", 0) for e in llm)
        ct = sum(e.get("completion_tokens", 0) for e in llm)
        by_tool: dict[str, int] = {}
        for e in tools_:
            by_tool[e["name"]] = by_tool.get(e["name"], 0) + 1
        cost = cfg.cost(pt, ct) if cfg else 0.0
        return {
            "steps": len(llm),
            "tool_calls": len(tools_),
            "tool_failed": sum(1 for e in tools_ if not e.get("ok")),
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "total_tokens": pt + ct,
            "llm_ms": sum(e.get("latency_ms", 0) for e in llm),
            "tool_ms": sum(e.get("ms", 0) for e in tools_),
            "cost": cost,
            "by_tool": by_tool,
            "agents": sorted({e.get("agent", "") for e in ev if e.get("agent")}),
            "path": str(self.path),
            "elapsed_ms": int((time.time() - self.start) * 1000),
        }


# ---------------------------------------------------------------------------
# 读取 / 渲染一个历史轨迹文件
# ---------------------------------------------------------------------------
def load_events(path: str | Path) -> list[dict]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"找不到轨迹文件：{p}")
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def render(path: str | Path, cfg: Config | None = None) -> str:
    """把轨迹渲染成一棵可读的步骤树。"""
    events = load_events(path)
    lines = [f"轨迹文件：{path}", "=" * 68]
    n = 0
    for e in events:
        kind = e.get("kind")
        agent = e.get("agent", "-")
        if kind == "session_start":
            lines.append(f"[开始] {e.get('name', '')}  {e.get('ts', '')}")
        elif kind == "llm":
            n += 1
            lines.append(
                f"[{n:02d}] {agent:<12} 思考 step={e.get('step')} "
                f"{e.get('latency_ms', 0)}ms  tokens {e.get('prompt_tokens', 0)}"
                f"→{e.get('completion_tokens', 0)}"
            )
        elif kind == "tool":
            flag = "OK  " if e.get("ok") else "FAIL"
            args = json.dumps(e.get("args", {}), ensure_ascii=False)
            if len(args) > 70:
                args = args[:70] + "..."
            lines.append(f"     {flag} {agent:<12} 调用 {e.get('name')}({args})  {e.get('ms', 0)}ms")
            preview = str(e.get("result", "")).replace("\n", " ⏎ ")
            if preview:
                lines.append(f"          结果: {preview[:110]}")
        elif kind == "final":
            text = str(e.get("text", "")).replace("\n", " ⏎ ")
            lines.append(f"[完成] {agent} -> {text[:160]}")
    lines.append("=" * 68)
    stats = _stats_from_events(events, cfg)
    lines.append(
        f"思考 {stats['steps']} 次 | 工具调用 {stats['tool_calls']} 次"
        f"（失败 {stats['tool_failed']}） | tokens {stats['total_tokens']} "
        f"| 约 {stats['cost']:.4f} 元 | 总耗时 {stats['elapsed_ms'] / 1000:.1f}s"
    )
    if stats["by_tool"]:
        detail = ", ".join(f"{k}×{v}" for k, v in sorted(stats["by_tool"].items()))
        lines.append(f"工具明细：{detail}")
    return "\n".join(lines)


def _stats_from_events(events: list[dict], cfg: Config | None = None) -> dict:
    llm = [e for e in events if e.get("kind") == "llm"]
    tools_ = [e for e in events if e.get("kind") == "tool"]
    pt = sum(e.get("prompt_tokens", 0) for e in llm)
    ct = sum(e.get("completion_tokens", 0) for e in llm)
    by_tool: dict[str, int] = {}
    for e in tools_:
        by_tool[e.get("name", "?")] = by_tool.get(e.get("name", "?"), 0) + 1
    return {
        "steps": len(llm),
        "tool_calls": len(tools_),
        "tool_failed": sum(1 for e in tools_ if not e.get("ok")),
        "prompt_tokens": pt,
        "completion_tokens": ct,
        "total_tokens": pt + ct,
        "cost": cfg.cost(pt, ct) if cfg else 0.0,
        "by_tool": by_tool,
        "elapsed_ms": max((e.get("elapsed_ms", 0) for e in events), default=0),
    }


def latest_trace() -> Path | None:
    files = sorted(RUNS.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


# ---------------------------------------------------------------------------
# 累计花费：把所有历史轨迹里的 token 加起来
# ---------------------------------------------------------------------------
_FILE_CACHE: dict = {}      # 文件路径 -> (mtime_ns, size, prompt_tokens, completion_tokens)


def total_usage(cfg=None) -> dict:
    """汇总 runs/ 下所有轨迹的 token 与花费。

    按文件做缓存：只有新增或改动过的轨迹才会重新解析，
    所以正常使用中每次只解析一个新文件，不用把几十个文件全读一遍。
    """
    from .config import RUNS as _RUNS

    pt = ct = runs = 0
    seen = set()

    for p in _RUNS.glob("*.jsonl"):
        key = str(p)
        seen.add(key)
        try:
            st = p.stat()
        except OSError:
            continue

        cached = _FILE_CACHE.get(key)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            pt += cached[2]
            ct += cached[3]
            runs += 1
            continue

        f_pt = f_ct = 0
        try:
            events = load_events(p)
        except Exception:  # noqa: BLE001 坏文件跳过，不影响总数
            events = []
        for e in events:
            if e.get("kind") == "llm":
                f_pt += int(e.get("prompt_tokens") or 0)
                f_ct += int(e.get("completion_tokens") or 0)

        _FILE_CACHE[key] = (st.st_mtime_ns, st.st_size, f_pt, f_ct)
        pt += f_pt
        ct += f_ct
        runs += 1

    # 清掉已经被删除的文件的缓存
    for gone in [k for k in _FILE_CACHE if k not in seen]:
        _FILE_CACHE.pop(gone, None)

    return {
        "runs": runs,
        "prompt_tokens": pt,
        "completion_tokens": ct,
        "total_tokens": pt + ct,
        "cost": cfg.cost(pt, ct) if cfg else 0.0,
    }
