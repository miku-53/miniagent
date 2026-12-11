"""工具层。

核心思想：**一个 Python 函数 = 一个工具**。
函数名就是工具名，docstring 就是给模型看的说明书，参数类型注解会自动转成 JSON Schema。
加一个工具只需要写一个函数 + 一行装饰器。

这个项目里的工具全部**只作用于 workspace/repo 那个工作仓库**，
模型碰不到框架本身的源码，这是一道硬边界。
"""

import inspect
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .config import SKILLS_DIR
from .repoutil import REPO, list_repo_files, repo_path, run_checks as _run_checks, run_tests as _run_tests

_JSON_TYPE = {str: "string", int: "integer", float: "number", bool: "boolean"}


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    fn: Callable[..., Any]
    source: str = "builtin"          # builtin / mcp / delegate，答辩时好区分

    def openai_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


TOOLS: dict[str, Tool] = {}


def register_tool(t: Tool) -> None:
    TOOLS[t.name] = t


def collect(names: list[str]) -> dict[str, Tool]:
    return {n: TOOLS[n] for n in names if n in TOOLS}


def schema_from_function(fn: Callable) -> dict:
    """读函数签名 -> 生成 JSON Schema。这是"函数即工具"的关键一步。"""
    sig = inspect.signature(fn)
    props: dict[str, dict] = {}
    required: list[str] = []

    for p in sig.parameters.values():
        if p.name in ("self", "cls"):
            continue
        ann = p.annotation
        origin = getattr(ann, "__origin__", None)
        if origin in (list, tuple):
            item = getattr(ann, "__args__", (str,))[0]
            spec = {"type": "array", "items": {"type": _JSON_TYPE.get(item, "string")}}
        elif origin is dict:
            spec = {"type": "object"}
        else:
            spec = {"type": _JSON_TYPE.get(ann, "string")}

        if p.default is inspect.Parameter.empty:
            required.append(p.name)
        else:
            spec["default"] = p.default
        props[p.name] = spec

    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


def tool(description: str):
    """装饰器：把函数注册成工具。description 要写清楚"什么时候该用它"。"""

    def deco(fn: Callable) -> Callable:
        register_tool(Tool(fn.__name__, description, schema_from_function(fn), fn))
        return fn

    return deco


# ---------------------------------------------------------------------------
# 读代码
# ---------------------------------------------------------------------------
@tool("列出工作仓库里的所有源码文件（相对路径）。动手前先看清项目结构。")
def list_files() -> str:
    files = list_repo_files()
    if not files:
        return "(仓库是空的)"
    return "\n".join(files)


@tool("读取仓库里某个文件的完整内容。path 例如 'legacy/shop.py'。读大文件时用 max_chars 截断。")
def read_file(path: str, max_chars: int = 8000) -> str:
    p = repo_path(path)
    if not p.exists():
        return f"[错误] 文件不存在：{path}"
    # utf-8-sig：Windows 上不少文件带 BOM，直接按 utf-8 读会让第一行前面多一个 \ufeff，
    # 模型会把它当成代码的一部分，replace_in_file 也匹配不上。
    text = p.read_text(encoding="utf-8-sig", errors="replace")
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n...[已截断，全文 {len(text)} 字符]"
    return text


@tool(
    "在仓库里用正则搜索代码，返回 文件:行号: 内容。"
    "用来查找所有调用点、重复代码、可疑写法。例如 pattern='0\\.9|0\\.8|0\\.7'。"
)
def search_code(pattern: str, file_glob: str = "*.py") -> str:
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return f"[错误] 正则表达式不合法：{e}"

    hits: list[str] = []
    for rel in list_repo_files():
        if not Path(rel).match(file_glob):
            continue
        try:
            lines = (REPO / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            if rx.search(line):
                hits.append(f"{rel}:{i}: {line.strip()[:120]}")
                if len(hits) >= 60:
                    return "\n".join(hits) + "\n...[结果过多，已截断]"
    return "\n".join(hits) if hits else f"(没有匹配 {pattern} 的行)"


# ---------------------------------------------------------------------------
# 改代码
# ---------------------------------------------------------------------------
# 写死在工具层的护栏：测试文件是"甲方的验收标准"，改测试等于作弊。
# 这条规则不靠提示词求模型遵守，而是直接在代码里拦住。
_PROTECTED_PREFIX = "tests/"


def _is_protected(path: str) -> bool:
    return path.replace("\\", "/").lstrip("./").startswith(_PROTECTED_PREFIX)


@tool(
    "把整个文件覆盖成新内容。只在需要重写整个文件时用；小改动优先用 replace_in_file。"
    "path 例如 'legacy/shop.py'。注意：tests/ 目录禁止修改。"
)
def write_file(path: str, content: str) -> str:
    if _is_protected(path):
        return f"[错误] {path} 在 tests/ 目录下，测试是验收标准，禁止修改。请改 legacy/ 下的实现代码。"
    p = repo_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return f"已写入 {path}（{len(content)} 字符）"


@tool(
    "在文件里把一段旧文本替换成新文本（精确匹配）。"
    "old_text 必须唯一出现，否则会报错——那就多带几行上下文让它变唯一。"
    "注意：tests/ 目录禁止修改。"
)
def replace_in_file(path: str, old_text: str, new_text: str) -> str:
    if _is_protected(path):
        return f"[错误] {path} 在 tests/ 目录下，测试是验收标准，禁止修改。请改 legacy/ 下的实现代码。"
    p = repo_path(path)
    if not p.exists():
        return f"[错误] 文件不存在：{path}"
    src = p.read_text(encoding="utf-8-sig", errors="replace")   # 顺便吃掉 BOM
    count = src.count(old_text)
    if count == 0:
        return f"[错误] 在 {path} 里找不到这段文本，请先用 read_file 确认原文：\n{old_text[:200]}"
    if count > 1:
        return f"[错误] 这段文本在 {path} 里出现了 {count} 次，无法确定改哪一处，请带上更多上下文。"
    p.write_text(src.replace(old_text, new_text, 1), encoding="utf-8")
    return f"已修改 {path}（替换 1 处，{len(old_text)} -> {len(new_text)} 字符）"


@tool(
    "删除仓库里的一个文件。用于清理临时文件、删掉被取代的旧文件。"
    "永远不能删 tests/ 目录下的文件。删之前想清楚：删错了要靠 git 恢复。"
)
def delete_file(path: str) -> str:
    if _is_protected(path):
        return f"[错误] {path} 在 tests/ 目录下，禁止删除。请改 legacy/ 下的实现代码。"
    p = repo_path(path)
    if not p.exists():
        return f"[错误] 文件不存在：{path}"
    if p.is_dir():
        return f"[错误] {path} 是目录，这个工具只能删单个文件。"
    p.unlink()
    return f"已删除 {path}"


# ---------------------------------------------------------------------------
# 跑测试
# ---------------------------------------------------------------------------
@tool("运行仓库里的全部单元测试，返回通过/失败数量和失败详情。改完代码必须跑一次验证。")
def run_tests() -> str:
    try:
        return _run_tests()
    except subprocess.TimeoutExpired:
        return "[错误] 测试执行超时（60 秒）"
    except Exception as e:  # noqa: BLE001
        return f"[错误] 测试跑不起来：{type(e).__name__}: {e}"


@tool(
    "兜底检查：确认仓库里所有 .py 还能编译（抓语法错误）。"
    "只在没有测试可跑、或者想快速确认没写崩的时候用。它不能验证逻辑对不对。"
)
def run_checks() -> str:
    try:
        return _run_checks()
    except subprocess.TimeoutExpired:
        return "[错误] 检查超时（60 秒）"
    except Exception as e:  # noqa: BLE001
        return f"[错误] 检查跑不起来：{type(e).__name__}: {e}"


# ---------------------------------------------------------------------------
# 技能（skill）：按需加载的"操作手册"
# ---------------------------------------------------------------------------
def _parse_skill(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    desc = ""
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            for line in parts[1].splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    if k.strip() == "description":
                        desc = v.strip()
            body = parts[2]
    if not desc:
        desc = next((ln.strip("# ").strip() for ln in body.splitlines() if ln.strip()), "")
    return desc, body.strip()


def list_skill_meta() -> list[tuple[str, str]]:
    out = []
    if SKILLS_DIR.exists():
        for d in sorted(SKILLS_DIR.iterdir()):
            f = d / "SKILL.md"
            if d.is_dir() and f.exists():
                desc, _ = _parse_skill(f)
                out.append((d.name, desc))
    return out


@tool("列出所有可用的技能手册。动手前先看看有没有现成的流程和检查清单。")
def list_skills() -> str:
    meta = list_skill_meta()
    if not meta:
        return "(没有可用技能)"
    return "\n".join(f"- {name}: {desc}" for name, desc in meta)


@tool("加载某个技能的完整手册（SKILL.md）。加载后要严格按照里面的步骤执行。")
def load_skill(name: str) -> str:
    p = SKILLS_DIR / name / "SKILL.md"
    if not p.exists():
        available = ", ".join(n for n, _ in list_skill_meta())
        return f"[错误] 没有技能 {name}，可用：{available}"
    desc, body = _parse_skill(p)
    return f"# 技能：{name}\n说明：{desc}\n\n{body}"
