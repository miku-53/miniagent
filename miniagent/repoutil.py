"""工作仓库：Agent 真正动手改的那份代码。

为什么要单独开一个 workspace/repo？
1. 演示时每跑一次都要"恢复出厂设置"，不能污染项目源码；
2. 它本身是一个 git 仓库，这样 MCP 的 Git 工具才有东西可以 diff / log / commit，
   "改了什么"才有客观证据。

种子目录（SOURCE）可以是内置的 demo/，也可以是用户自己的项目：
    python run.py use "C:\\我的项目"   -> 之后 reset / web 都以它为种子
    python run.py reset --demo        -> 切回内置 demo

流程：种子目录 --复制--> workspace/repo（git init + 初始提交）
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

from .config import WORKSPACE

DEMO_DIR = WORKSPACE.parent / "demo"
REPO = WORKSPACE / "repo"
SOURCE_FILE = WORKSPACE / ".source"     # 记住当前用的是哪个种子目录
ARCHIVE_DIR = WORKSPACE / "archive"     # 每次重置前，旧副本整份搬到这里
MAX_ARCHIVES = 5                        # 最多留 5 份，更早的自动清掉

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache"}

_COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".git", ".pytest_cache")


def current_source() -> Path:
    """当前用哪份代码当种子（默认 demo/）。"""
    try:
        if SOURCE_FILE.exists():
            p = Path(SOURCE_FILE.read_text(encoding="utf-8").strip())
            if p.is_dir():
                return p
    except OSError:
        pass
    return DEMO_DIR


def set_source(path: Path) -> None:
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    SOURCE_FILE.write_text(str(path), encoding="utf-8")


def use_project(path: str) -> str:
    """把用户自己的项目设为工作副本的来源，并立刻重置一次。"""
    src = Path(path).expanduser()
    if not src.exists():
        return f"[错误] 路径不存在：{src}"
    if not src.is_dir():
        return f"[错误] 这不是一个目录：{src}"

    src = src.resolve()
    if src == REPO or REPO in src.parents:
        return "[错误] 不能用工作仓库自己当来源"

    files = [p for p in src.rglob("*") if p.is_file() and ".git" not in p.parts]
    if not files:
        return f"[错误] 目录是空的：{src}"
    if len(files) > 5000:
        return f"[错误] 文件太多（{len(files)} 个），请先挑一个子目录"

    set_source(src)
    return reset_repo(src)


def clear_source() -> None:
    """切回内置 demo。"""
    try:
        SOURCE_FILE.unlink()
    except OSError:
        pass


def export_project(target: str) -> str:
    """把工作仓库里改好的代码导出到一个目录（默认不动你的原项目）。

    Agent 改的是 workspace/repo 里的副本，原项目一个字节都没动。
    确认没问题再导出回去，这就是"先看不改"的安全边界。
    """
    dst = Path(target).expanduser()
    if dst.exists() and not dst.is_dir():
        return f"[错误] 目标不是目录：{dst}"
    if not REPO.exists():
        return "[错误] 还没有工作仓库，先跑一次 python run.py reset"
    if dst.resolve() == REPO or REPO in dst.resolve().parents:
        return "[错误] 不能导出到工作仓库自己头上"

    dst.mkdir(parents=True, exist_ok=True)
    count = 0
    for p in REPO.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(REPO)
        # 注意：要检查**每一层**路径，不能只看第一段，
        # 否则 app/__pycache__/x.pyc 这种会被一起导出去。
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if rel.as_posix() == ".gitignore":     # 这个是我们加的，别盖掉你原来的
            continue
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, out)
        count += 1
    return f"已导出 {count} 个文件到 {dst}"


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


def archive_repo() -> str | None:
    """重置之前把当前副本整份搬到 workspace/archive/。

    这样"重置"也不会销毁历史：想回看之前那几轮提交，去 archive 里翻。
    最多留 MAX_ARCHIVES 份，更早的自动删掉，避免无限长。
    """
    if not REPO.exists() or not (REPO / ".git").exists():
        return None
    try:
        ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        name = current_source().name or "repo"
        dst = ARCHIVE_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}"
        n = 2
        while dst.exists():
            dst = ARCHIVE_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}-{n}"
            n += 1
        shutil.move(str(REPO), str(dst))
        keep = sorted((p for p in ARCHIVE_DIR.iterdir() if p.is_dir()),
                      key=lambda p: p.name, reverse=True)
        for old in keep[MAX_ARCHIVES:]:
            shutil.rmtree(old, onerror=_force_remove)
        return str(dst)
    except Exception:  # noqa: BLE001 归档失败不能挡住重置本身
        return None


def list_archives() -> list[dict]:
    """归档列表（给网页「历史」标签展示）。"""
    out = []
    if not ARCHIVE_DIR.exists():
        return out
    for p in sorted((x for x in ARCHIVE_DIR.iterdir() if x.is_dir()),
                    key=lambda x: x.name, reverse=True):
        size = 0
        for f in p.rglob("*"):
            try:
                if f.is_file():
                    size += f.stat().st_size
            except OSError:
                pass
        out.append({"name": p.name, "size": size, "path": str(p)})
    return out


def delete_archive(name: str) -> str:
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return "[错误] 名称不合法"
    p = (ARCHIVE_DIR / name).resolve()
    if ARCHIVE_DIR.resolve() not in p.parents or not p.is_dir():
        return f"[错误] 找不到归档：{name}"
    shutil.rmtree(p, onerror=_force_remove)
    return f"已删除归档 {name}"


def reset_repo(source: Path | None = None) -> str:
    """把种子目录复制成一份新的工作仓库，并做一次初始提交。

    种子默认是内置 demo/，用 `run.py use <路径>` 换成用户自己的项目。
    """
    src = Path(source) if source else current_source()
    if not src.is_dir():
        src = DEMO_DIR
    archived = archive_repo()          # 先把旧副本收好，再重建
    if REPO.exists():
        shutil.rmtree(REPO, onerror=_force_remove)
    shutil.copytree(src, REPO, ignore=_COPY_IGNORE)

    # 跑测试会产生 __pycache__，不忽略的话会被提交进仓库，diff 会变脏
    (REPO / ".gitignore").write_text("__pycache__/\n*.pyc\n", encoding="utf-8")

    git("init", "-q", "-b", "main")
    _ensure_git_identity()
    git("add", "-A")
    code, out = git("commit", "-q", "-m", f"初始提交：{src.name}")
    if code != 0:
        return f"仓库初始化失败：{out}"
    tail = f"\n（上一个副本已归档到 {archived}）" if archived else ""
    return f"仓库已重置：{REPO}（来源：{src}）{tail}"


def ensure_repo() -> str:
    """工作仓库不存在就建一份，存在就不动（避免每次运行都清空上次的成果）。"""
    if REPO.exists() and (REPO / ".git").exists():
        return "工作仓库已就绪"
    return reset_repo()


STASH = WORKSPACE / "repo-backup"


def stash_repo() -> bool:
    """把当前工作仓库整份备份（评测前用）。

    评测过程中会改代码，跑完要恢复现场；直接 reset 会把用户之前的提交记录一起清掉，
    所以改成"备份 → 跑 → 还原"。
    """
    if not REPO.exists():
        return False
    if STASH.exists():
        shutil.rmtree(STASH, onerror=_force_remove)
    shutil.copytree(REPO, STASH, ignore=shutil.ignore_patterns("__pycache__"))
    return True


def restore_stash() -> bool:
    """还原备份。"""
    if not STASH.exists():
        return False
    if REPO.exists():
        shutil.rmtree(REPO, onerror=_force_remove)
    shutil.move(str(STASH), str(REPO))
    return True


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


TEST_DIRS = ("tests", "tests_auto")


def _discover(start: str, extra: list[str], timeout: int) -> tuple[str, int, list[str]]:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", start, "-v", *extra],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=child_env(),
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    m = re.search(r"Ran (\d+) tests?", out)
    total = int(m.group(1)) if m else 0
    failed = re.findall(r"^(?:FAIL|ERROR): (\S+)", out, flags=re.MULTILINE)
    return out, total, failed


def test_counts(timeout: int = 60) -> dict:
    """分开统计「甲方给的 tests/」和「Agent 自己写的 tests_auto/」。

    为什么要分开：两者混在一起算，会出现"4 通过 / 6 失败 → 20 通过 / 0 失败"
    这种看不出进步的数字——分母变了，没法比。
    """
    out: dict = {}
    for d in TEST_DIRS:
        if not (REPO / d).is_dir():
            continue
        _o, n, bad = _discover(d, ["-t", "."], timeout)
        if n == 0:
            _o, n, bad = _discover(d, [], timeout)
        out[d] = {"total": n, "failed": len(bad), "passed": max(0, n - len(bad))}
    return out


def run_tests(timeout: int = 60, detail: bool = True) -> str:
    """跑仓库里的单元测试：tests/（甲方给的）和 tests_auto/（Agent 自己写的）都会跑。

    detail=False 时只返回摘要（演示时打印基线用，不然满屏 traceback）。
    """
    dirs = [d for d in TEST_DIRS if (REPO / d).is_dir()]
    if not dirs:
        return ("没找到测试目录（tests/ 或 tests_auto/）。"
                "可以让 Tester 先在 tests_auto/ 下写一批测试，再来验证。")

    total = 0
    failed: list[str] = []
    chunks: list[str] = []

    for d in dirs:
        # -t . 要求目录是个包（有 __init__.py）。用户自己的项目经常没有，
        # 那就退回不带 -t 的写法，unittest 会把该目录自己当顶层。
        out, n, bad = _discover(d, ["-t", "."], timeout)
        if n == 0:
            out2, n2, bad2 = _discover(d, [], timeout)
            if n2 > 0:
                out, n, bad = out2, n2, bad2
        total += n
        failed += bad
        chunks.append(out)

    if total == 0:
        return f"在 {'、'.join(dirs)} 里没发现测试（需要 test_*.py 文件）。"

    passed = max(0, total - len(failed))
    head = f"测试结果：{passed} 通过 / {len(failed)} 失败（共 {total}）"
    if failed:
        head += "\n失败用例：" + ", ".join(failed)
        if detail:
            head += "\n" + "-" * 50 + "\n" + "\n".join(chunks)[-2500:]
    else:
        head += "\n全部通过。"
    return head


def run_checks(timeout: int = 60) -> str:
    """没有测试时的兜底验证：至少确认代码还能编译。

    比"什么都没验证"强，但比真测试弱很多——只抓语法错误，抓不到逻辑错误。
    使用顺序永远是：先跑测试，没测试才跑到这里。
    """
    proc = subprocess.run(
        [sys.executable, "-m", "compileall", "-q", "."],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=child_env(),
    )
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode == 0:
        return "语法检查：通过（所有 .py 都能编译）。提醒：这只说明没有语法错误，不说明逻辑对。"
    return "语法检查：失败\n" + out[-2000:]
