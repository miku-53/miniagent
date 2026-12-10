"""一个最小的 MCP server（stdio 传输）。

它模拟的是"外部的数据平台"：Agent 通过标准协议问它"有哪些数据集"，
而不是把数据目录硬编码在 Agent 的代码里。

协议：stdin/stdout 上一行一条 JSON-RPC 2.0 消息。
可以单独运行起来手动测试：
    python -m miniagent.mcp_server
然后每一行敲一个 JSON 请求。
"""

from __future__ import annotations

import json
import sys
from datetime import datetime

SERVER_INFO = {"name": "miniagent-demo-server", "version": "0.1.0"}

TOOLS = [
    {
        "name": "now",
        "description": "获取服务器当前时间。演示「远程工具」最省事的一个。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "dataset_catalog",
        "description": "查询外部数据平台上有哪些数据集（名称、行数、字段、描述）。做数据分析前先用它确认数据源。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]

CATALOG = [
    {
        "name": "sales.csv",
        "rows": 12,
        "columns": ["month", "revenue", "orders"],
        "description": "2024 年每月销售额与订单数（本地文件 data/sales.csv）",
    },
    {
        "name": "students.csv",
        "rows": 30,
        "columns": ["name", "score", "class"],
        "description": "某班 30 名学生的成绩（本地文件 data/students.csv）",
    },
]


def call_tool(name: str, args: dict) -> str:
    if name == "now":
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if name == "dataset_catalog":
        lines = ["外部数据平台可用数据集："]
        for d in CATALOG:
            lines.append(
                f"- {d['name']}（{d['rows']} 行，字段：{', '.join(d['columns'])}）{d['description']}"
            )
        return "\n".join(lines)
    return f"[错误] 未知工具：{name}"


def handle(req: dict) -> dict | None:
    method = req.get("method")
    rid = req.get("id")

    # 通知（没有 id）不回复
    if rid is None:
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
            return {
                "jsonrpc": "2.0", "id": rid,
                "result": {"content": [{"type": "text", "text": text}], "isError": False},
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
