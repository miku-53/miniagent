"""全局配置。

设计原则：只依赖标准库。所以 .env 自己解析，不装 python-dotenv。

所有配置都能用环境变量覆盖，方便老师在他自己电脑上直接跑。
"""

from __future__ import annotations

import os
from pathlib import Path

# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent.parent      # 项目根目录
WORKSPACE = ROOT / "workspace"                      # 工具只允许在这里读写
RUNS = ROOT / "runs"                                # 轨迹日志目录
SKILLS_DIR = Path(__file__).resolve().parent / "skills"
EVAL_CASES = ROOT / "eval" / "cases.json"


def load_env(path: Path | None = None) -> None:
    """极简 .env 读取：KEY=VALUE，忽略 # 注释和空行。

    用 os.environ.setdefault，所以已经存在的环境变量优先级更高。
    """
    p = path or (ROOT / ".env")
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


class Config:
    """一次运行的配置快照。"""

    def __init__(self) -> None:
        load_env()

        # --- 模型 ---
        self.base_url = os.getenv("AGENT_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
        self.model = os.getenv("AGENT_MODEL", "deepseek-chat")
        self.api_key = (
            os.getenv("AGENT_API_KEY")
            or os.getenv("DEEPSEEK_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or ""
        )
        self.temperature = float(os.getenv("AGENT_TEMPERATURE", "0.2"))

        # --- Agent 行为 ---
        self.max_steps = int(os.getenv("AGENT_MAX_STEPS", "12"))
        self.token_budget = int(os.getenv("AGENT_TOKEN_BUDGET", "48000"))
        self.max_tool_chars = int(os.getenv("AGENT_MAX_TOOL_CHARS", "4000"))

        # --- 计费（元 / 百万 token），只用于估算展示 ---
        self.price_in = float(os.getenv("AGENT_PRICE_IN", "1.0"))
        self.price_out = float(os.getenv("AGENT_PRICE_OUT", "2.0"))

        # --- 离线模拟模式 ---
        # 没有 API Key 时自动进入 mock，这样第一次运行也能看到完整的 loop。
        self.force_mock = os.getenv("AGENT_MOCK") == "1"
        self.mock = self.force_mock or not self.api_key

        WORKSPACE.mkdir(parents=True, exist_ok=True)
        RUNS.mkdir(parents=True, exist_ok=True)

    @property
    def mock_reason(self) -> str:
        if not self.mock:
            return ""
        if self.force_mock:
            return "AGENT_MOCK=1 强制离线模拟"
        return "未找到 API Key（.env 里配 AGENT_API_KEY）"

    def cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        """估算花费，单位元。"""
        return (
            prompt_tokens / 1_000_000 * self.price_in
            + completion_tokens / 1_000_000 * self.price_out
        )


_config: Config | None = None


def get_config() -> Config:
    global _config
    if _config is None:
        _config = Config()
    return _config
