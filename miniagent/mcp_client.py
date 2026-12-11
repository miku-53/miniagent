"""极简 MCP 客户端（stdio 传输）。

MCP（Model Context Protocol）本质上就是：
    在子进程的 stdin / stdout 上跑 JSON-RPC 2.0，一行一条消息。
所以它一点都不神秘，自己实现一遍反而比调库更清楚。

一个客户端要做的事情只有 4 步：
    1. 启动 server 子进程（stdio 管道）
    2. initialize          —— 握手，交换协议版本和能力
    3. tools/list          —— 问它有哪些工具
    4. tools/call          —— 调用某个工具

MCP 工具会被注册进本项目的 TOOLS 表，名字形如 mcp__demo__now，
这样主循环完全不区分它是本地工具还是远程工具。
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from .config import ROOT
from .repoutil import child_env
from .tools import Tool, register_tool


class MCPError(RuntimeError):
    pass


class MCPClient:
    def __init__(self, command: list[str], name: str = "demo", cwd: Path | None = None) -> None:
        self.command = command
        self.name = name
        self.cwd = str(cwd or ROOT)
        self.proc: subprocess.Popen | None = None
        self._q: queue.Queue = queue.Queue()
        self._id = 0
        self._reader: threading.Thread | None = None
        self.server_info: dict = {}

    # -- 生命周期 ----------------------------------------------------------
    def start(self) -> "MCPClient":
        self.proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,   # server 的日志不能混进协议流
            text=True,
            encoding="utf-8",
            # errors="replace" 是兜底：万一编码还是对不上，宁可出几个乱码字符，
            # 也不能让读线程抛异常死掉（那会导致 MCP 整层静默失效）
            errors="replace",
            bufsize=1,
            cwd=self.cwd,
            env=child_env(),             # 强制子进程用 UTF-8 说话，见 repoutil.child_env
        )
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        return self

    def _read_loop(self) -> None:
        assert self.proc and self.proc.stdout
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if line:
                    self._q.put(line)
        except Exception as e:  # noqa: BLE001 读线程不能悄无声息地死掉
            self._q.put(json.dumps({"__error__": f"读取 MCP 输出失败：{type(e).__name__}: {e}"}))
        finally:
            self._q.put(None)  # 进程结束标记

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()      # type: ignore[union-attr]
            except Exception:                # noqa: BLE001
                pass
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:                # noqa: BLE001
                self.proc.kill()

    # -- 协议 --------------------------------------------------------------
    def _send(self, obj: dict) -> None:
        if not self.proc or not self.proc.stdin:
            raise MCPError("MCP server 没有启动")
        self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def notify(self, method: str, params: dict | None = None) -> None:
        """通知：没有 id，不需要回复。"""
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def request(self, method: str, params: dict | None = None, timeout: float = 40) -> dict:
        self._id += 1
        rid = self._id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        deadline = time.time() + timeout
        while True:
            remain = deadline - time.time()
            if remain <= 0:
                raise MCPError(f"MCP 请求超时：{method}")
            try:
                line = self._q.get(timeout=remain)
            except queue.Empty:
                raise MCPError(f"MCP 请求超时：{method}") from None
            if line is None:
                raise MCPError("MCP server 意外退出")
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and "__error__" in msg:
                raise MCPError(msg["__error__"])
            if msg.get("id") != rid:
                continue                    # 别人的响应 / 通知，跳过
            if "error" in msg:
                raise MCPError(f"{method} 失败：{msg['error']}")
            return msg.get("result") or {}

    def initialize(self) -> dict:
        result = self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "miniagent", "version": "0.1.0"},
            },
        )
        self.server_info = result
        self.notify("notifications/initialized")
        return result

    def list_tools(self) -> list[dict]:
        return self.request("tools/list").get("tools", [])

    def call_tool(self, tool_name: str, arguments: dict) -> str:
        result = self.request("tools/call", {"name": tool_name, "arguments": arguments})
        texts = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
        body = "\n".join(texts) or json.dumps(result, ensure_ascii=False)
        if result.get("isError"):
            return "[错误] " + body
        return body

    # -- 接进本项目的工具表 -------------------------------------------------
    def register_tools(self) -> list[str]:
        names = []
        for t in self.list_tools():
            short = t.get("name", "")
            full = f"mcp__{self.name}__{short}"
            client = self

            def make_call(tool_name: str):
                def call(**kwargs):
                    return client.call_tool(tool_name, kwargs)
                return call

            register_tool(
                Tool(
                    name=full,
                    description=f"[MCP/{self.name}] {t.get('description', '')}",
                    parameters=t.get("inputSchema") or {"type": "object", "properties": {}},
                    fn=make_call(short),
                    source="mcp",
                )
            )
            names.append(full)
        return names


def connect_git_server(name: str = "git") -> tuple[MCPClient, list[str]]:
    """启动项目自带的 Git MCP server 并注册它的工具。

    注意：这里启动的是一个**独立进程**，Agent 通过 stdio 上的 JSON-RPC 和它说话，
    和直接 import 一个函数在本质上是不同的（进程隔离、协议标准、可替换实现）。
    """
    client = MCPClient([sys.executable, "-m", "miniagent.mcp_git"], name=name).start()
    info = client.initialize()
    names = client.register_tools()
    label = info.get("serverInfo", {}).get("name", "?")
    print(f"[MCP] 已连接 {label}，注册工具 {len(names)} 个：{', '.join(names)}")
    return client, names
