"""工具层。

核心思想：**一个 Python 函数 = 一个工具**。
函数名就是工具名，docstring 就是给模型看的说明书，
参数的类型注解会被自动转成 JSON Schema。

所以加一个新工具只需要写一个函数 + 一行装饰器，不用改任何别的地方。

写文件被限制在 workspace/ 目录内，读文件限制在项目目录内，
避免模型手滑把源码改坏。
"""

import ast
import inspect
import json
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .config import ROOT, SKILLS_DIR, WORKSPACE

# ---------------------------------------------------------------------------
# 工具对象
# ---------------------------------------------------------------------------
_JSON_TYPE = {str: "string", int: "integer", float: "number", bool: "boolean"}


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    fn: Callable[..., Any]
    source: str = "builtin"          # builtin / mcp / delegate，答辩时好区分

    def openai_schema(self) -> dict:
        """转成 /chat/completions 接口要求的 tools 格式。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


TOOLS: dict[str, Tool] = {}

# 项目根目录本来就存在的条目，run_python 的护栏用它判断"是不是新的垃圾"
_ALLOWED_TOP = {
    "miniagent", "data", "eval", "docs", "runs", "workspace",
    ".git", ".env", ".env.example", ".gitignore", "__pycache__",
    "run.py", "run.bat", "README.md", "requirements.txt",
}


def register_tool(t: Tool) -> None:
    TOOLS[t.name] = t


def collect(names: list[str]) -> dict[str, Tool]:
    """按名字取一组工具，返回 {name: Tool}。"""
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
    """装饰器：把函数注册成工具。description 是给模型看的，要写清楚"什么时候用"。"""

    def deco(fn: Callable) -> Callable:
        register_tool(Tool(fn.__name__, description, schema_from_function(fn), fn))
        return fn

    return deco


# ---------------------------------------------------------------------------
# 路径安全
# ---------------------------------------------------------------------------
def _read_path(path: str) -> Path:
    """读：相对项目根目录，但只能读项目内的文件。"""
    p = (ROOT / path).resolve() if not Path(path).is_absolute() else Path(path).resolve()
    if ROOT not in p.parents and p != ROOT:
        raise PermissionError(f"只能读项目目录内的文件：{path}")
    return p


def _write_path(path: str) -> Path:
    """写：只允许写 workspace/，相对路径会自动落到 workspace 里。

    这样模型写 "report.md" 和写 "workspace/report.md" 都能成功，
    又不会让它改到源码。属于"宽容但安全"的设计。
    """
    p = Path(path)
    target = p.resolve() if p.is_absolute() else (ROOT / p).resolve()

    if WORKSPACE not in target.parents and target != WORKSPACE:
        if p.is_absolute():
            raise PermissionError(f"只能写 workspace 目录内的文件：{path}")
        target = (WORKSPACE / p).resolve()

    if WORKSPACE not in target.parents and target != WORKSPACE:
        raise PermissionError(f"只能写 workspace 目录内的文件：{path}")
    return target


# ---------------------------------------------------------------------------
# 内置工具
# ---------------------------------------------------------------------------
@tool("列出目录里的文件。path 是相对项目根目录的路径，默认 '.'。想知道项目里有什么文件时用。")
def list_dir(path: str = ".") -> str:
    p = _read_path(path)
    if not p.exists():
        return f"[错误] 路径不存在：{path}"
    items = []
    for child in sorted(p.iterdir())[:60]:
        mark = "/" if child.is_dir() else ""
        size = "" if child.is_dir() else f"  {child.stat().st_size}B"
        items.append(f"{child.name}{mark}{size}")
    return "\n".join(items) or "(空目录)"


@tool("读取一个文本文件的内容。path 相对项目根目录，例如 'data/sales.csv'。返回前 max_chars 个字符。")
def read_file(path: str, max_chars: int = 4000) -> str:
    p = _read_path(path)
    if not p.exists():
        return f"[错误] 文件不存在：{path}"
    if p.stat().st_size > 2_000_000:
        return f"[错误] 文件太大（{p.stat().st_size} 字节），请先说明你想看哪一部分"
    text = p.read_text(encoding="utf-8", errors="replace")
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n...[已截断，原文共 {len(text)} 字符]"
    return text


@tool("把文本写入 workspace 目录下的文件（会覆盖同名文件）。写 'report.md' 或 'workspace/report.md' 都可以。产出报告时用。")
def write_file(path: str, content: str) -> str:
    p = _write_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return f"已写入 {p.relative_to(ROOT)}（{len(content)} 字符）"


@tool(
    "执行一段 Python 代码并返回标准输出（超时 30 秒）。"
    "用于统计、数据处理、验证想法。"
    "当前目录是项目根目录，所以读数据直接写 'data/sales.csv' 即可。"
    "最重要：生成的产物必须写到 'workspace/' 下，绝对不要在项目根目录或其他目录创建文件。"
    "优先用标准库；画图请用 make_chart 工具，不要用 matplotlib。"
)
def run_python(code: str) -> str:
    before = {p.name for p in ROOT.iterdir()}
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            cwd=str(ROOT),
        )
    except subprocess.TimeoutExpired:
        return "[错误] 代码执行超时（30 秒）"
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    text = f"stdout:\n{out or '(空)'}"
    if err:
        text += f"\n\nstderr:\n{err}"

    # 护栏：这段代码如果在项目根目录新建了文件/目录，明确提醒模型挪到 workspace
    stray = sorted({p.name for p in ROOT.iterdir()} - before - _ALLOWED_TOP)
    if stray:
        text += (
            f"\n\n[注意] 你的代码在项目根目录新建了 {stray}。"
            "所有产物都必须在 workspace/ 下，请把文件移过去并删除根目录里的这些条目。"
        )
    return text[:4000]


@tool("计算一个数学表达式，支持 + - * / // % ** 和括号，例如 '(120-30)*0.8'。只做纯计算时用，比运行代码更快。")
def calculator(expression: str) -> str:
    allowed = (
        ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant,
        ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.Mod, ast.FloorDiv, ast.USub, ast.UAdd,
    )
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as e:
        return f"[错误] 表达式语法不对：{e}"
    for node in ast.walk(tree):
        if not isinstance(node, allowed):
            return f"[错误] 表达式里有不允许的内容：{type(node).__name__}"
    try:
        return str(eval(compile(tree, "<calc>", "eval"), {"__builtins__": {}}, {}))
    except Exception as e:  # noqa: BLE001
        return f"[错误] 计算失败：{e}"


@tool(
    "根据数据画一张柱状图，保存成 SVG 文件并返回路径（文件会落在 workspace/ 下）。"
    "labels_csv 是逗号分隔的标签，values_csv 是逗号分隔的数字。"
    "例如 labels_csv='一月,二月,三月' values_csv='120,340,210'。"
)
def make_chart(title: str, labels_csv: str, values_csv: str, filename: str = "chart.svg") -> str:
    labels = [x.strip() for x in labels_csv.split(",") if x.strip()]
    raw_values = [x.strip() for x in values_csv.split(",") if x.strip()]
    try:
        values = [float(v) for v in raw_values]
    except ValueError:
        return f"[错误] values_csv 里有不是数字的值：{values_csv}"
    if len(labels) != len(values):
        return f"[错误] 标签 {len(labels)} 个，数值 {len(values)} 个，数量必须一致"
    if not values:
        return "[错误] 没有数据"

    svg = _bar_svg(title, labels, values)
    p = _write_path(filename)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(svg, encoding="utf-8")
    return f"图表已保存：{p.relative_to(ROOT)}（{len(labels)} 个数据点）"


def _bar_svg(title: str, labels: list[str], values: list[float]) -> str:
    w, h = 760, 420
    left, right, top, bottom = 70, 30, 60, 70
    plot_w, plot_h = w - left - right, h - top - bottom
    vmax = max(values) if max(values) > 0 else 1
    n = len(values)
    slot = plot_w / n
    bar_w = min(70, slot * 0.6)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        f'<rect width="{w}" height="{h}" fill="#ffffff"/>',
        f'<text x="{w/2}" y="32" text-anchor="middle" font-family="Microsoft YaHei,sans-serif" '
        f'font-size="20" fill="#1f2937">{_esc(title)}</text>',
        f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top + plot_h}" stroke="#d1d5db"/>',
        f'<line x1="{left}" y1="{top + plot_h}" x2="{left + plot_w}" y2="{top + plot_h}" stroke="#d1d5db"/>',
    ]
    for i, (lab, val) in enumerate(zip(labels, values)):
        bh = max(2, plot_h * val / vmax)
        x = left + slot * i + (slot - bar_w) / 2
        y = top + plot_h - bh
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" fill="#3b82f6" rx="4"/>')
        parts.append(
            f'<text x="{x + bar_w / 2:.1f}" y="{y - 8:.1f}" text-anchor="middle" '
            f'font-family="Consolas,monospace" font-size="12" fill="#374151">{val:g}</text>'
        )
        parts.append(
            f'<text x="{x + bar_w / 2:.1f}" y="{top + plot_h + 22}" text-anchor="middle" '
            f'font-family="Microsoft YaHei,sans-serif" font-size="13" fill="#4b5563">{_esc(lab)}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)


def _esc(s: str) -> str:
    return (
        str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


@tool("发起一个 HTTP GET 请求并返回响应正文（截断到 max_chars）。需要查网页时才用。")
def http_get(url: str, max_chars: int = 2000) -> str:
    if not url.startswith(("http://", "https://")):
        return "[错误] url 必须以 http:// 或 https:// 开头"
    req = urllib.request.Request(url, headers={"User-Agent": "miniagent/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read(400_000).decode("utf-8", "ignore")
            if len(body) > max_chars:
                body = body[:max_chars] + "\n...[已截断]"
            return body
    except Exception as e:  # noqa: BLE001
        return f"[错误] 请求失败：{e}"


# ---------------------------------------------------------------------------
# 技能（skill）：按需加载的"操作手册"
# ---------------------------------------------------------------------------
def _parse_skill(path: Path) -> tuple[str, str]:
    """解析 SKILL.md 头部 --- 之间的元信息，返回 (description, 正文)。"""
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
    """返回 [(技能名, 一句话说明)]，给系统提示词用。"""
    out = []
    if SKILLS_DIR.exists():
        for d in sorted(SKILLS_DIR.iterdir()):
            f = d / "SKILL.md"
            if d.is_dir() and f.exists():
                desc, _ = _parse_skill(f)
                out.append((d.name, desc))
    return out


@tool("列出所有可用技能（skill）的名称和简介。面对复杂任务，先看看有没有现成的操作手册。")
def list_skills() -> str:
    meta = list_skill_meta()
    if not meta:
        return "(没有可用技能)"
    return "\n".join(f"- {name}: {desc}" for name, desc in meta)


@tool("加载某个技能的完整操作手册（SKILL.md）。加载后要严格按照里面的步骤执行。")
def load_skill(name: str) -> str:
    p = SKILLS_DIR / name / "SKILL.md"
    if not p.exists():
        available = ", ".join(n for n, _ in list_skill_meta())
        return f"[错误] 没有技能 {name}，可用：{available}"
    desc, body = _parse_skill(p)
    extra = [f.name for f in p.parent.iterdir() if f.name != "SKILL.md"]
    text = f"# 技能：{name}\n说明：{desc}\n\n{body}"
    if extra:
        text += "\n\n附带文件：" + ", ".join(extra)
    return text


# ---------------------------------------------------------------------------
# 调试用：把工具表打印出来
# ---------------------------------------------------------------------------
def describe(names: list[str] | None = None) -> str:
    items = [TOOLS[n] for n in (names or TOOLS)]
    return "\n".join(
        f"- {t.name}({', '.join(t.parameters.get('properties', {}))}) [{t.source}]"
        for t in items
    )


if __name__ == "__main__":
    print(describe())
    print(json.dumps(TOOLS["make_chart"].parameters, ensure_ascii=False, indent=2))
