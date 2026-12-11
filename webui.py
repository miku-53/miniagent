#!/usr/bin/env python
"""网页版 UI：浏览器里的"左边 diff、右边对话流"。

它只做三件事，没有任何框架：
  1. GET /            返回一个 HTML 文件
  2. GET /api/state   返回当前仓库状态（测试结果、diff、提交记录）
  3. GET /api/run     SSE 流：边跑 Agent 边把事件推给浏览器

真正的逻辑一行都不在这里 —— 全在 miniagent/ 里。
这个文件只是把 Agent 的事件"翻译"成浏览器能画的 JSON。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from miniagent.agents import build_tech_lead
from miniagent.config import RUNS, get_config
from miniagent.llm import make_llm
from miniagent.repoutil import (
    ARCHIVE_DIR,
    DEMO_DIR,
    REPO,
    child_env,
    clear_source,
    current_source,
    delete_archive,
    ensure_repo,
    export_project,
    git,
    list_archives,
    list_repo_files,
    repo_path,
    reset_repo,
    run_tests,
    test_counts,
    use_project,
)
from miniagent.trace import Trace, total_usage

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "web" / "index.html"

# 前后端版本号：前端每次刷新都会拿最新的 HTML，但后端是启动时的那个进程。
# 两边对不上时前端会提示"需要重启"，避免出现"点了没反应/接口 404"这种哑谜。
API_VERSION = 9

# 提交 hash -> 那一次运行的轨迹文件名。存在 runs/.commits.json 里，
# 这样「提交记录」里每个提交都能点开回放对应的过程。
COMMIT_MAP = RUNS / ".commits.json"


def load_commit_map() -> dict:
    try:
        return json.loads(COMMIT_MAP.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def save_commit_map(m: dict) -> None:
    try:
        COMMIT_MAP.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def backfill_commit_map(tolerance: int = 300) -> int:
    """给老提交补上"这条提交是哪次运行产生的"。

    做法：拿提交时间和每条轨迹的**最后一条事件时间**比，差在 5 分钟内就认。
    只补没有记录的；返回补了多少条。
    """
    mapping = load_commit_map()
    code, out = git("log", "-30", "--pretty=%h|%ct")
    if code != 0 or not out.strip():
        return 0

    def trace_end(name: str) -> float | None:
        p = RUNS / name
        try:
            with p.open("rb") as f:                   # 只读文件末尾，别整本读
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 4000))
                tail = f.read().decode("utf-8", "ignore")
        except OSError:
            return None
        for line in reversed(tail.strip().splitlines()):
            try:
                ts = json.loads(line).get("ts")
                return time.mktime(time.strptime(ts, "%Y-%m-%d %H:%M:%S"))
            except Exception:  # noqa: BLE001
                continue
        return None

    traces = {p.name: trace_end(p.name) for p in RUNS.glob("*.jsonl")}
    added = 0
    for line in out.strip().splitlines():
        try:
            h, ct = line.split("|", 1)
            ct = int(ct)
        except ValueError:
            continue
        if h in mapping:
            continue
        best, best_gap = None, tolerance + 1
        for name, end in traces.items():
            if end is None:
                continue
            gap = abs(end - ct)
            if gap < best_gap:
                best, best_gap = name, gap
        if best:
            mapping[h] = {"trace": best, "time": "", "task": ""}
            added += 1
    if added:
        save_commit_map(mapping)
    return added


def commits_list(limit: int = 20) -> dict:
    """本地副本的提交历史 + 每个提交对应的运行轨迹（如果有）。"""
    code, out = git("log", f"-{limit}", "--no-color",
                    "--pretty=format:%h|%s|%ad", "--date=format:%m-%d %H:%M")
    mapping = load_commit_map()
    items = []
    for line in (out or "").splitlines():
        parts = line.split("|", 2)
        if len(parts) < 3:
            continue
        h, subject, when = parts
        rec = mapping.get(h) or {}
        # 初始提交是导入项目时建的，不是某次运行的产物，别给它挂运行记录
        trace = None if subject.startswith("初始提交") else rec.get("trace")
        items.append({
            "hash": h,
            "subject": subject,
            "time": when,
            "trace": trace,
            "task": rec.get("task"),
        })
    return {"items": items, "repo": str(REPO)}


def commit_diff(sha: str, limit: int = 20000) -> dict:
    if not sha or not all(c in "0123456789abcdef" for c in sha.lower()):
        return {"ok": False, "diff": "", "message": "[错误] 提交号不合法"}
    code, out = git("show", "--no-color", "--stat", "--patch", sha)
    if code != 0 or not out.strip():
        return {"ok": False, "diff": "", "message": f"[错误] 找不到提交 {sha}"}
    return {"ok": True, "diff": out[:limit], "message": ""}

DEMO_TASK = (
    "重构 legacy/shop.py，让 tests/ 里的 10 个测试全部通过。"
    "不许修改 tests/ 目录，不许删功能，保持公共接口不变。最后用 git 提交。"
)

USER_TASK = (
    "先读一遍项目结构，找出代码里明显的问题（安全、边界、异常处理、重复代码），"
    "把它们改掉；项目没有测试的话先补一批测试来验证。最后用 git 提交。"
)

# 三档预算：给用户一个"跑多深"的选择，而不是只能改 .env
BUDGETS = {
    "fast":   (10, "快（约 10 步，1 分钟内，适合小改动）"),
    "normal": (18, "标准（约 18 步，2~3 分钟，默认）"),
    "deep":   (28, "彻底（约 28 步，5 分钟内，适合多文件重构）"),
}


# 用独立进程弹系统文件夹选择框：Tk 必须在主线程里跑，不能塞进 HTTP 处理线程。
_PICK_SCRIPT = (
    "import tkinter as tk\n"
    "from tkinter import filedialog\n"
    "root = tk.Tk()\n"
    "root.withdraw()\n"
    "root.attributes('-topmost', True)\n"
    "root.update()\n"
    "path = filedialog.askdirectory(title=__TITLE__)\n"
    "root.destroy()\n"
    "print(path or '', end='')\n"
)

DEFAULT_PICK_TITLE = "选择你的项目文件夹（里面有代码的那个）"


def pick_folder(title: str = DEFAULT_PICK_TITLE) -> dict:
    """弹系统文件夹选择框，返回 {"ok": True, "path": ...} 或 {"ok": False, ...}。

    title 会被 repr() 转成安全的 Python 字符串字面量再拼进临时脚本，
    避免用户从 URL 传进来的内容破坏脚本语法。
    """
    script = _PICK_SCRIPT.replace("__TITLE__", repr(title or DEFAULT_PICK_TITLE))
    try:
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            env=child_env(),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": "对话框超时未操作"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": f"弹不出对话框：{e}"}

    path = (proc.stdout or "").strip()
    if path:
        return {"ok": True, "path": path}
    err = (proc.stderr or "").strip()
    if err:
        return {"ok": False, "message": f"对话框不可用：{err[-200:]}"}
    return {"ok": False, "cancelled": True}


def default_task() -> str:
    """内置 demo 和用户自己的项目，默认任务不一样。"""
    return DEMO_TASK if current_source() == DEMO_DIR else USER_TASK

# MCP 客户端全局只开一份，避免每次请求都新起一个子进程
_LOCK = threading.Lock()
_mcp_client = None
_mcp_names: list[str] = []


def _ensure_mcp() -> list[str]:
    global _mcp_client, _mcp_names
    if _mcp_client is not None:
        return _mcp_names
    from miniagent.mcp_client import connect_git_server

    _mcp_client, _mcp_names = connect_git_server()
    return _mcp_names


def baseline_commit() -> str:
    """仓库的第一次提交（就是我们导入项目时建的那个），用它当 diff 的基线。"""
    code, out = git("rev-list", "--max-parents=0", "HEAD")
    lines = [x for x in (out or "").strip().splitlines() if x.strip()]
    return lines[-1] if lines else ""


def snapshot() -> dict:
    """当前仓库状态，前端用它渲染左侧面板。"""
    ensure_repo()
    # 关键：Agent 会把改动 commit 掉，只跑 `git diff` 就永远看不到东西。
    # 所以拿「第一次提交 → 当前工作区」的累积 diff，这样提交过没提交过都能看到。
    base = baseline_commit()
    if base:
        _, diff = git("diff", "--no-color", base)
    else:
        _, diff = git("diff", "--no-color")
    _, log = git("log", "--oneline", "--no-color", "-8")
    return {
        "api": API_VERSION,
        "tests": run_tests(detail=False),
        "counts": test_counts(),
        "total": total_usage(get_config()),
        "diff": diff[:20000],
        "diff_base": base[:8] if base else "",
        "log": log.strip() or "(还没有提交)",
        "files": list_repo_files(),
        "repo": str(REPO),
        "source": str(current_source()),
        "is_demo": current_source() == DEMO_DIR,
        "default_task": default_task(),
        "dirty": bool(diff.strip()),
    }


def runs_list() -> dict:
    """runs/ 目录里的历史记录（轨迹 + 评测报告），给"存储管理"用。"""
    items = []
    total = 0
    RUNS.mkdir(parents=True, exist_ok=True)
    for p in RUNS.glob("*"):
        if not p.is_file() or p.name.startswith("."):
            continue
        st = p.stat()
        total += st.st_size
        items.append({
            "name": p.name,
            "size": st.st_size,
            "time": time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime)),
        })
    items.sort(key=lambda x: x["time"], reverse=True)
    return {"items": items[:60], "count": len(items), "total": total, "dir": str(RUNS)}


def load_trace(name: str, limit: int = 1500) -> dict:
    """读一份历史轨迹，给前端回放用。"""
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return {"ok": False, "message": "[错误] 文件名不合法", "events": []}
    p = (RUNS / name).resolve()
    if RUNS.resolve() not in p.parents or not p.is_file():
        return {"ok": False, "message": f"[错误] 找不到轨迹：{name}", "events": []}
    try:
        from miniagent.trace import load_events

        events = load_events(p)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": f"[错误] 解析失败：{e}", "events": []}
    return {"ok": True, "events": events[-limit:], "total": len(events), "name": name}


def delete_run(name: str) -> dict:
    """删掉一个历史文件。只允许删 runs/ 下的直接子文件，防止路径穿越。"""
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return {"ok": False, "message": "[错误] 文件名不合法"}
    p = (RUNS / name).resolve()
    if RUNS.resolve() not in p.parents:
        return {"ok": False, "message": "[错误] 只能删 runs 目录里的文件"}
    if not p.is_file():
        return {"ok": False, "message": f"[错误] 文件不存在：{name}"}
    p.unlink()
    return {"ok": True, "message": f"已删除 {name}"}


def clear_runs() -> dict:
    n = 0
    for p in RUNS.glob("*"):
        if p.is_file():
            p.unlink()
            n += 1
    return {"ok": True, "message": f"已清空 {n} 个历史文件"}


class QuietServer(ThreadingHTTPServer):
    """浏览器关页面时会抛 ConnectionResetError，这是正常现象，
    默认实现会把整个 traceback 打到控制台，看起来像崩了。这里吞掉它。"""

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 安静点，别刷屏
        pass

    # -- 响应工具 ---------------------------------------------------------
    def _send_bytes(self, body: bytes, ctype: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj) -> None:
        self._send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                         "application/json; charset=utf-8")

    # -- 路由 -------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        path, query = url.path, parse_qs(url.query)

        if path in ("/", "/index.html"):
            if not INDEX.exists():
                self._send_bytes(b"index.html missing", "text/plain; charset=utf-8")
                return
            self._send_bytes(INDEX.read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/state":
            self._json(snapshot())
        elif path == "/api/reset":
            if query.get("demo", ["0"])[0] == "1":
                clear_source()
            reset_repo()
            self._json(snapshot())
        elif path == "/api/help":
            p = ROOT / "使用手册.md"
            try:
                self._json({"ok": True, "text": p.read_text(encoding="utf-8")})
            except Exception as e:  # noqa: BLE001
                self._json({"ok": False, "text": f"读不到使用手册：{e}"})
        elif path == "/api/commits":
            self._json(commits_list())
        elif path == "/api/commit-diff":
            self._json(commit_diff((query.get("hash", [""])[0] or "").strip()))
        elif path == "/api/archives":
            self._json({"items": list_archives(), "dir": str(ARCHIVE_DIR)})
        elif path == "/api/delete-archive":
            name = (query.get("name", [""])[0] or "").strip()
            self._json({"ok": True, "message": delete_archive(name)})
        elif path == "/api/runs":
            self._json(runs_list())
        elif path == "/api/trace":
            self._json(load_trace((query.get("name", [""])[0] or "").strip()))
        elif path == "/api/delete":
            self._json(delete_run((query.get("name", [""])[0] or "").strip()))
        elif path == "/api/clear-runs":
            self._json(clear_runs())
        elif path == "/api/export":
            target = (query.get("path", [""])[0] or "").strip()
            if not target:
                target = str(current_source()) + "_fixed"
            data = snapshot()
            msg = export_project(target)
            data.update({"ok": not msg.startswith("[错误]"), "message": msg})
            self._json(data)
        elif path == "/api/pick":
            title = (query.get("title", [""])[0] or "").strip()
            self._json(pick_folder(title or DEFAULT_PICK_TITLE))
        elif path == "/api/use":
            p = (query.get("path", [""])[0] or "").strip()
            data = snapshot()
            if not p:
                data.update({"ok": False, "message": "[错误] 没有给路径"})
            else:
                msg = use_project(p)
                data = snapshot()
                data.update({"ok": not msg.startswith("[错误]"), "message": msg})
            self._json(data)
        elif path == "/api/file":
            rel = (query.get("path", [""])[0] or "").strip()
            try:
                content = repo_path(rel).read_text(encoding="utf-8", errors="replace")
                self._json({"path": rel, "content": content[:80000]})
            except Exception as e:  # noqa: BLE001
                self._json({"path": rel, "content": f"[错误] {type(e).__name__}: {e}"})
        elif path == "/api/cancel":
            from miniagent.loop import STOP

            STOP.set()
            self._json({"ok": True})
        elif path == "/api/run":
            task = (query.get("task", [""])[0] or "").strip() or default_task()
            budget = (query.get("budget", ["normal"])[0] or "normal").strip()
            self._stream(task, budget)
        else:
            self.send_error(404)

    # -- SSE --------------------------------------------------------------
    def _stream(self, task: str, budget: str = "normal") -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(kind: str, data: dict) -> None:
            payload = json.dumps({"kind": kind, **data}, ensure_ascii=False)
            try:
                self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
            except (BrokenPipeError, ConnectionAbortedError):
                raise SystemExit  # 浏览器关了页面，停下来

        try:
            with _LOCK:
                ensure_repo()
                cfg = get_config()
                steps, budget_label = BUDGETS.get(budget, BUDGETS["normal"])
                cfg.max_steps = steps          # 按用户选的"跑多深"覆盖步数预算
                llm = make_llm(cfg)
                trace = Trace(name="web")
                agent = build_tech_lead(cfg, llm, trace, _ensure_mcp(), emit)

                emit("meta", {"agent": agent.name, "tools": len(agent.tools),
                              "model": "mock" if cfg.mock else cfg.model,
                              "budget": budget_label, "steps": steps,
                              "trace": str(trace.path), "task": task})
                emit("tests", {"summary": run_tests(detail=False)})

                _, head_before = git("rev-parse", "--short", "HEAD")
                answer = agent.run(task)
                _, head_after = git("rev-parse", "--short", "HEAD")

                # 如果这次运行产生了新提交，记下 "提交 hash -> 轨迹文件"，
                # 「提交记录」里就能点开回放那一轮到底做了什么。
                head_before = (head_before or "").strip()
                head_after = (head_after or "").strip()
                if head_after and head_after != head_before:
                    m = load_commit_map()
                    m[head_after] = {"trace": trace.path.name,
                                     "time": time.strftime("%m-%d %H:%M"),
                                     "task": task[:120]}
                    save_commit_map(m)

                stats = trace.stats(cfg)
                emit("answer", {"text": answer})
                emit("stats", {"stats": stats})
                emit("diff", {"diff": (git("diff", "--no-color")[1] or "(没有未提交改动)")[:20000],
                              "log": (git("log", "--oneline", "--no-color", "-8")[1] or "").strip()})
                emit("done", {})
        except SystemExit:
            return
        except Exception as e:  # noqa: BLE001
            try:
                emit("fatal", {"error": f"{type(e).__name__}: {e}"})
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                self.wfile.flush()
                self.close_connection = True
            except Exception:  # noqa: BLE001
                pass


def main(port: int = 8000) -> int:
    # 注意：这里**不重置**工作仓库。重启不该把用户改了半天的东西抹掉。
    # 想从 4 通过 / 6 失败 重新开始，点页面上的「重置仓库」。
    ensure_repo()
    try:
        n = backfill_commit_map()
        if n:
            print(f"[提示] 给 {n} 个历史提交补上了运行记录关联")
    except Exception:  # noqa: BLE001
        pass
    if git("status", "--porcelain")[1].strip():
        print("[提示] 检测到上次未提交的改动，已保留。想从头开始请点页面上的「重置仓库」。")
    else:
        print(f"工作仓库就绪：{REPO}")
    try:
        _ensure_mcp()
    except Exception as e:  # noqa: BLE001
        print(f"[警告] MCP 启动失败：{e}")

    for p in (port, port + 1, port + 2):   # 端口被占就顺延
        try:
            server = QuietServer(("127.0.0.1", p), Handler)
            break
        except OSError:
            continue
    else:
        print("端口都被占用了，换个 --port 试试")
        return 1

    url = f"http://127.0.0.1:{p}/"
    print(f"\n  miniagent Web UI  ->  {url}")
    print("  Ctrl+C 退出\n")
    if os.getenv("AGENT_NO_BROWSER") != "1":
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[退出]")
    finally:
        server.server_close()
        if _mcp_client:
            _mcp_client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
