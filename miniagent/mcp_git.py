"""Git MCP Server：把本地 git 仓库变成一个 Agent 可以调用的"远程能力"。

这是本项目里 MCP 的落点。为什么用 git 做 MCP 而不是随便找个 API：
  1. git 是真实存在的外部工具，不是我为演示编的；
  2. "改了什么"这件事只有 git diff 能给出客观答案；
  3. 协议是真的跨进程 —— Agent 通过 JSON-RPC 让另一个进程去执行 git 命令。

协议：stdin/stdout 上一行一条 JSON-RPC 2.0 消息。
可以单独跑起来手动试：
    python -m miniagent.mcp_git
"""

from __future__ import annotations

import json
import sys

from .repoutil import REPO, git

SERVER_INFO = {"name": "git-mcp-server", "version": "0.1.0"}

TOOLS = [
    {
        "name": "status",
        "description": "查看仓库当前状态：哪些文件被修改/新增/删除。改代码前先看一眼基线。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "diff",
        "description": "查看工作区的改动（unified diff）。不传 path 就是全部改动。"
                       "这是判断'到底改了什么'的唯一客观依据。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "只查看某个文件的改动，例如 legacy/shop.py；留空看全部"}
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "log",
        "description": "查看最近的提交记录（一行一条）。",
        "inputSchema": {
            "type": "object",
            "properties": {"n": {"type": "integer", "description": "查看最近几条，默认 5"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "commit",
        "description": "把当前所有改动提交到仓库。只有主管（Tech Lead）会调用它。",
        "inputSchema": {
            "type": "object",
            "properties": {"message": {"type": "string", "description": "提交信息，写清楚改了什么"}},
            "required": ["message"],
            "additionalProperties": False,
        },
    },
]


def call_tool(name: str, args: dict) -> str:
    if name == "status":
        code, out = git("status", "--short")
        return out.strip() or "(工作区干净，没有任何改动)"

    if name == "diff":
        target = (args.get("path") or "").strip()
        cmd = ["diff", "--no-color"] + (["--", target] if target else [])
        code, out = git(*cmd)
        if not out.strip():
            return "(没有未提交的改动)"
        return out[:8000]

    if name == "log":
        n = int(args.get("n") or 5)
        code, out = git("log", "--oneline", "--no-color", f"-{max(1, min(n, 20))}")
        return out.strip() or "(还没有提交)"

    if name == "commit":
        message = (args.get("message") or "").strip()
        if not message:
            return "[错误] commit 必须带 message"
        git("add", "-A")
        code, out = git("commit", "-q", "-m", message)
        if code != 0:
            return f"[错误] 提交失败：{out.strip()[:300]}"
        return f"已提交：{message}"

    return f"[错误] 未知工具：{name}"


def handle(req: dict) -> dict | None:
    method = req.get("method")
    rid = req.get("id")

    if rid is None:                      # 通知，不需要回复
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0", "id": rid,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = req.get("params") or {}
        name = params.get("name", "")
        args = params.get("arguments") or {}
        try:
            text = call_tool(name, args)
            is_error = text.startswith("[错误]")
            return {
                "jsonrpc": "2.0", "id": rid,
                "result": {"content": [{"type": "text", "text": text}], "isError": is_error},
            }
        except Exception as e:  # noqa: BLE001
            return {
                "jsonrpc": "2.0", "id": rid,
                "result": {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}],
                           "isError": True},
            }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}

    return {
        "jsonrpc": "2.0", "id": rid,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    # 协议要求 UTF-8。即使父进程没帮我们设好环境变量，这里也要自己顶住，
    # 否则中文工具描述会被按 GBK 写出去，父进程解码就崩。
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    if not REPO.exists():
        sys.stderr.write(f"仓库不存在：{REPO}\n")
        return
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
