"""工作仓库：Agent 真正动手改的那份代码。

为什么要单独开一个 workspace/repo？
1. 演示时每跑一次都要"恢复出厂设置"，不能污染项目源码；
2. 它本身是一个 git 仓库，这样 MCP 的 Git 工具才有东西可以 diff / log / commit，
   "改了什么"才有客观证据。

流程：demo/（干净种子） --复制--> workspace/repo（git init + 初始提交）
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from .config import WORKSPACE

DEMO_DIR = WORKSPACE.parent / "demo"
REPO = WORKSPACE / "repo"

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache"}


def child_env() -> dict:
    """给所有子进程统一的 UTF-8 环境变量。

    踩过的坑：子进程的 stdout 是管道时，Python 默认用系统区域编码（中文 Windows 上是 GBK），
    父进程按 UTF-8 解码就会 UnicodeDecodeError。这个 bug 只在没有设置
    PYTHONIOENCODING 的机器上才出现（也就是"双击运行"的默认情况）。

    PYTHONIOENCODING 管的是 stdio 的编码，PYTHONUTF8 让整个解释器进入 UTF-8 模式
    （影响 open() 的默认编码），两个都设上最稳。
    """
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def repo_path(rel: str) -> Path:
    """把相对路径解析成仓库内的绝对路径，越界直接拒绝。"""
    p = (REPO / rel).resolve()
    if REPO not in p.parents and p != REPO:
        raise PermissionError(f"路径必须在仓库内：{rel}")
    return p


def _force_remove(func, path, exc_info):
    """Windows 上 git 的对象文件是只读的，直接删会 PermissionError。
    这里先去掉只读属性再删一次。"""
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except Exception:  # noqa: BLE001
        pass


def git(*args: str, timeout: int = 20) -> tuple[int, str]:
    """在仓库里执行一条 git 命令。"""
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=child_env(),
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _ensure_git_identity() -> None:
    """有的电脑没配 git 的 user.name / user.email，commit 会直接失败。

    这里只在真的没配的时候补一个仓库内的本地身份，不会动用户的全局配置。
    """
    code, out = git("config", "user.email")
    if not out.strip():
        git("config", "user.email", "agent@localhost")
        git("config", "user.name", "miniagent")


def reset_repo() -> str:
    """把 demo/ 复制成一份新的仓库，并做一次初始提交。"""
    if REPO.exists():
        shutil.rmtree(REPO, onerror=_force_remove)
    shutil.copytree(DEMO_DIR, REPO, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    # 跑测试会产生 __pycache__，不忽略的话会被提交进仓库，diff 会变脏
    (REPO / ".gitignore").write_text("__pycache__/\n*.pyc\n", encoding="utf-8")

    git("init", "-q", "-b", "main")
    _ensure_git_identity()
    git("add", "-A")
    code, out = git("commit", "-q", "-m", "初始提交：遗留代码 + 10 个测试（6 个失败）")
    if code != 0:
        return f"仓库初始化失败：{out}"
    return f"仓库已重置：{REPO}"


def ensure_repo() -> str:
    """工作仓库不存在就建一份，存在就不动（避免每次运行都清空上次的成果）。"""
    if REPO.exists() and (REPO / ".git").exists():
        return "工作仓库已就绪"
    return reset_repo()


def list_repo_files() -> list[str]:
    """仓库里的源码文件（跳过 .git 和缓存）。"""
    files = []
    for p in sorted(REPO.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        files.append(str(p.relative_to(REPO)).replace("\\", "/"))
    return files


def run_tests(timeout: int = 60, detail: bool = True) -> str:
    """在仓库里跑一遍单元测试，返回一份人能读懂的报告。

    detail=False 时只返回摘要（演示时打印基线用，不然满屏 traceback）。
    """
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=child_env(),
    )
    out = (proc.stdout or "") + (proc.stderr or "")

    ran = re.search(r"Ran (\d+) tests?", out)
    total = int(ran.group(1)) if ran else 0

    failed_names = re.findall(r"^(?:FAIL|ERROR): (\S+)", out, flags=re.MULTILINE)
    bad = len(failed_names)
    passed = max(0, total - bad)

    head = f"测试结果：{passed} 通过 / {bad} 失败（共 {total}）"
    if bad:
        head += "\n失败用例：" + ", ".join(failed_names)
        if detail:
            head += "\n" + "-" * 50 + "\n" + out[-2500:]
    else:
        head += "\n全部通过。"
    return head
