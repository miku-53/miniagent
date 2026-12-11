"""模型调用层。

这里只有两种实现，返回的数据结构完全一致，所以上层 loop 不关心用的是哪个：

- RealLLM : 直接 POST OpenAI 兼容的 /chat/completions 接口。
            只用标准库 urllib，所以不需要 pip install openai。
- MockLLM : 离线规则引擎。没有 API Key 时也能把整个 loop 走完，
            方便调试框架本身（和老师的电脑上演示）。

返回结构：
    {
        "content": str,                # 模型的文字输出，可能为空
        "tool_calls": [                # 模型要求调用的工具，可能为空
            {"id": str, "name": str, "arguments": dict}
        ],
        "raw": dict,                   # 原始 assistant 消息，直接 append 回 messages
        "usage": {"prompt_tokens": int, "completion_tokens": int},
    }
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from .config import Config


class LLMError(RuntimeError):
    """模型调用失败（网络 / 鉴权 / 限流）。"""


# ---------------------------------------------------------------------------
# 真实模型
# ---------------------------------------------------------------------------
class RealLLM:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.endpoint = cfg.base_url + "/chat/completions"

    def chat(self, messages: list[dict], tool_schemas: list[dict] | None = None) -> dict:
        payload: dict = {
            "model": self.cfg.model,
            "messages": messages,
            "temperature": self.cfg.temperature,
        }
        if tool_schemas:
            payload["tools"] = tool_schemas
            payload["tool_choice"] = "auto"

        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.cfg.api_key}",
        }

        body = self._post_with_retry(data, headers)
        choice = body["choices"][0]
        msg = choice.get("message", {})

        calls = []
        for c in msg.get("tool_calls") or []:
            fn = c.get("function", {})
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args)
                if not isinstance(args, dict):
                    args = {}
            except json.JSONDecodeError:
                # 模型偶尔会吐坏 JSON，这里不崩，交给工具层报错让模型自己修正
                args = {"__raw__": raw_args}
            calls.append({"id": c.get("id", ""), "name": fn.get("name", ""), "arguments": args})

        return {
            "content": msg.get("content") or "",
            "tool_calls": calls,
            "raw": msg,
            "usage": {
                "prompt_tokens": (body.get("usage") or {}).get("prompt_tokens", 0),
                "completion_tokens": (body.get("usage") or {}).get("completion_tokens", 0),
            },
        }

    def _post_with_retry(self, data: bytes, headers: dict, attempts: int = 3) -> dict:
        last = ""
        for i in range(attempts):
            req = urllib.request.Request(self.endpoint, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "ignore")[:500]
                last = f"HTTP {e.code}: {detail}"
                # 429 限流 / 5xx 服务端抖动才重试，4xx 直接抛
                if e.code in (429, 500, 502, 503) and i < attempts - 1:
                    time.sleep(2 * (i + 1))
                    continue
                raise LLMError(last) from e
            except Exception as e:  # noqa: BLE001 网络异常统一兜底
                last = f"{type(e).__name__}: {e}"
                if i < attempts - 1:
                    time.sleep(2 * (i + 1))
                    continue
                raise LLMError(last) from e
        raise LLMError(last)


# ---------------------------------------------------------------------------
# 离线模拟
# ---------------------------------------------------------------------------
class MockLLM:
    """一个很小的规则引擎，模拟"模型决定下一步"。

    它不做真正的推理，只按关键词挑一个工具，拿到结果后再总结。
    目的是让 loop / 工具 / 轨迹这些机制在没有网络时也能被完整观察。
    """

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._n = 0

    def chat(self, messages: list[dict], tool_schemas: list[dict] | None = None) -> dict:
        names = {t["function"]["name"] for t in (tool_schemas or [])}
        task = self._last_user(messages)
        tool_results = [m for m in messages if m.get("role") == "tool"]

        # 已经有工具结果了 -> 直接给最终答案
        if tool_results:
            last = str(tool_results[-1].get("content", ""))
            # 子 Agent 的答复可能本身带这个前缀，别套娃
            content = last if last.startswith("（离线模拟）") else "（离线模拟）根据工具返回结果：\n" + last[:600]
            return self._final(content, messages)

        picked = self._pick(task, names)
        if picked is None:
            return self._final(
                "（离线模拟）我是一个只会按关键词调用工具的替身，没有真正的推理能力。"
                "在 .env 里配上 AGENT_API_KEY 就能用真模型（deepseek-chat）。",
                messages,
            )

        name, args = picked
        self._n += 1
        cid = f"mock_call_{self._n}"
        raw_args = json.dumps(args, ensure_ascii=False)
        raw = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": cid, "type": "function", "function": {"name": name, "arguments": raw_args}}
            ],
        }
        return {
            "content": "",
            "tool_calls": [{"id": cid, "name": name, "arguments": args}],
            "raw": raw,
            "usage": self._usage(messages, raw_args),
        }

    # -- 内部工具 ----------------------------------------------------------
    @staticmethod
    def _last_user(messages: list[dict]) -> str:
        for m in reversed(messages):
            if m.get("role") == "user":
                c = m.get("content")
                return c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)
        return ""

    def _pick(self, task: str, names: set[str]) -> tuple[str, dict] | None:
        # 主管：要改代码就得委派
        if "delegate" in names and any(k in task for k in ("重构", "改", "修", "提交")):
            return "delegate", {"worker": "refactorer", "task": task}

        if "list_files" in names and any(k in task for k in ("文件", "结构", "项目里")):
            return "list_files", {}

        if "run_tests" in names and any(k in task for k in ("测试", "通过", "失败")):
            return "run_tests", {}

        git_status = next((n for n in names if n.endswith("__status")), None)
        if git_status and any(k in task for k in ("改动", "仓库状态", "未提交")):
            return git_status, {}

        if "load_skill" in names and any(k in task for k in ("技能", "手册", "清单")):
            skill = "security_checklist" if "安全" in task else "refactor_plan"
            return "load_skill", {"name": skill}

        if "read_file" in names and any(k in task for k in ("读", "看看", "shop.py")):
            return "read_file", {"path": "legacy/shop.py"}

        if "search_code" in names and any(k in task for k in ("搜索", "查找", "找")):
            return "search_code", {"pattern": "def "}

        return None

    def _final(self, content: str, messages: list[dict]) -> dict:
        raw = {"role": "assistant", "content": content}
        return {
            "content": content,
            "tool_calls": [],
            "raw": raw,
            "usage": self._usage(messages, content),
        }

    @staticmethod
    def _usage(messages: list[dict], completion: str) -> dict:
        """粗略估算 token（约 2 个字符 1 token），只为了让统计面板有数字。"""
        prompt_chars = sum(len(str(m.get("content") or "")) for m in messages)
        return {
            "prompt_tokens": max(1, prompt_chars // 2),
            "completion_tokens": max(1, len(completion) // 2),
        }


def make_llm(cfg: Config):
    if cfg.mock:
        return MockLLM(cfg)
    return RealLLM(cfg)
