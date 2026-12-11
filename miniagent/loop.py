"""Agent 主循环（整台机器的心脏）。

它其实就是下面这个 while：

    想 → 决定调用工具 → 执行工具 → 把结果喂回去 → 再想 → ... → 直到模型不再要工具

为什么必须循环？因为模型不知道工具会返回什么。
比如"先改掉 build_user_query 的 SQL 注入"，改完到底对不对，只有跑一遍测试才知道；
测试报错了，下一步该改哪里，也只有看到报错的那一行才能定。
所以"下一步做什么"只能等工具结果回来之后再决定。这一步是 Agent 和普通聊天机器人的本质区别。
"""

from __future__ import annotations

import json
import threading
import time
from typing import Callable

from .config import Config
from .llm import LLMError
from .tools import Tool

EventHook = Callable[[str, dict], None]

# 全局"停止"信号：前端点「停止」时置位，所有 Agent（含子 Agent）在下一步开始前退出。
# 用全局变量而不是层层传参，是因为子 Agent 是递归构造出来的，参数要穿透好几层。
STOP = threading.Event()


class Agent:
    def __init__(
        self,
        name: str,
        cfg: Config,
        llm,
        tools: dict[str, Tool],
        system_prompt: str,
        max_steps: int | None = None,
        trace=None,
        on_event: EventHook | None = None,
        depth: int = 0,
    ) -> None:
        self.name = name
        self.cfg = cfg
        self.llm = llm
        self.tools = tools
        self.system_prompt = system_prompt
        self.max_steps = max_steps or cfg.max_steps
        self.trace = trace
        self.on_event = on_event
        self.depth = depth            # 0=主 Agent，1=子 Agent，用来控制递归深度
        self.messages: list[dict] = [{"role": "system", "content": system_prompt}]
        self._repeat: dict[str, int] = {}

    # -- 对外接口 ----------------------------------------------------------
    def run(self, task: str) -> str:
        if self.depth == 0:          # 只有顶层 Agent 负责清空停止信号
            STOP.clear()
        self.messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": task},
        ]
        self._repeat.clear()
        self._emit("start", {"agent": self.name, "task": task})

        for step in range(1, self.max_steps + 1):
            if STOP.is_set():
                return self._stopped()
            self._trim()

            # 快没步数了：提前提醒它收尾，别等到硬上限被斩断（那样什么都交代不了）
            left = self.max_steps - step + 1
            if left == 3:
                self.messages.append({
                    "role": "user",
                    "content": "注意：只剩 3 步了。请开始收尾：不要再开新的子任务，"
                               "先把正在做的这步做完，然后汇总结论。",
                })
            elif left == 1:
                self.messages.append({
                    "role": "user",
                    "content": "这是最后一步。不要再调用任何工具，直接用中文给出最终总结："
                               "做了什么改动、验证结果如何、还有什么没做完。",
                })

            # ① 问模型：这一步要干什么
            t0 = time.time()
            try:
                resp = self.llm.chat(self.messages, [t.openai_schema() for t in self.tools.values()])
            except LLMError as e:
                text = f"[模型调用失败] {e}"
                self._emit("error", {"agent": self.name, "error": str(e)})
                if self.trace:
                    self.trace.final(self.name, text)
                return text
            latency = int((time.time() - t0) * 1000)

            if self.trace:
                self.trace.llm(self.name, step, latency, resp["usage"])
            self._emit("llm", {"agent": self.name, "step": step, "latency_ms": latency, **resp["usage"]})

            # ② 把模型的这条回复原样接回对话历史（tool_calls 必须保留，否则下一轮对不上 id）
            self.messages.append(resp["raw"])
            calls = resp["tool_calls"]

            # ③ 模型说"我说完了" -> 结束
            if not calls:
                text = (resp["content"] or "").strip() or "(模型没有给出文字输出)"
                self._emit("final", {"agent": self.name, "text": text})
                if self.trace:
                    self.trace.final(self.name, text)
                return text

            # ④ 否则挨个执行工具，把结果作为 observation 回填
            for call in calls:
                if STOP.is_set():
                    return self._stopped()
                self._execute(call, step)
            self._guard_repeat()

        # 跑满步数还没结束：再问一次，但这次**不给任何工具**，逼它做总结。
        # 只返回一句"未完成"是最没用的——用户看到的是"跑了 5 分钟什么都没有"。
        return self._forced_summary()

    def _forced_summary(self) -> str:
        """步数用尽后的兜底：禁用工具，让模型把已经做的事讲清楚。"""
        self.messages.append({
            "role": "user",
            "content": "步数已经用完了。现在不要调用任何工具，直接用中文给用户一个最终总结：\n"
                       "1) 做了哪些改动（哪几个文件）\n"
                       "2) 验证结果如何（测试几比几）\n"
                       "3) 还有什么没做完、建议下一步做什么\n"
                       "不要道歉，不要把「未完成」当结论，说清楚现状就行。",
        })
        try:
            self._trim()
            resp = self.llm.chat(self.messages, [])     # 关键：tools 传空
            text = (resp["content"] or "").strip()
            if text:
                self._emit("final", {"agent": self.name, "text": text})
                if self.trace:
                    self.trace.final(self.name, text)
                return text
        except Exception:  # noqa: BLE001 兜底失败也要给个能看的东西
            pass

        text = (
            f"[已达步数上限 {self.max_steps}] 没能生成总结。\n"
            f"已有的改动不会丢：用 git diff 看改了什么，用 python run.py trace 看完整过程。\n"
            f"想再跑一次可以在 .env 里调大 AGENT_MAX_STEPS。"
        )
        self._emit("final", {"agent": self.name, "text": text})
        if self.trace:
            self.trace.final(self.name, text)
        return text

    # -- 内部 --------------------------------------------------------------
    def _stopped(self) -> str:
        text = "[已手动停止] 用户点了停止按钮，本次运行中断。"
        self._emit("final", {"agent": self.name, "text": text})
        if self.trace:
            self.trace.final(self.name, text)
        return text

    def _execute(self, call: dict, step: int) -> None:
        name = call.get("name", "")
        args = call.get("arguments", {}) or {}
        t = self.tools.get(name)
        elapsed = 0

        if t is None:
            result = f"[错误] 没有名为 {name} 的工具。可用工具：{', '.join(self.tools)}"
        elif "__raw__" in args:
            result = f"[错误] 参数不是合法 JSON，请重新调用。原始内容：{str(args['__raw__'])[:200]}"
        else:
            # 工具执行完才发事件的话，像 delegate 这种几十秒的调用界面会一片空白，
            # 看起来像卡死了。所以先发一个 tool_start，让外面知道"正在跑"。
            self._emit("tool_start", {"agent": self.name, "step": step, "name": name, "args": args})
            t0 = time.time()
            try:
                result = t.fn(**args)
            except TypeError as e:
                result = f"[错误] 参数不匹配：{e}。请检查参数名和类型。"
            except PermissionError as e:
                result = f"[错误] 权限不足：{e}"
            except Exception as e:  # noqa: BLE001 任何工具异常都不能让整个 Agent 崩掉
                result = f"[错误] {type(e).__name__}: {e}"
            elapsed = int((time.time() - t0) * 1000)

        result = str(result)
        ok = not result.startswith("[错误]")
        self.messages.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": result})

        if self.trace:
            self.trace.tool(self.name, step, name, args, ok, elapsed, result)
        self._emit(
            "tool",
            {"agent": self.name, "step": step, "name": name, "args": args,
             "ok": ok, "result": result, "ms": elapsed},
        )

    def _guard_repeat(self) -> None:
        """同一个工具 + 同一组参数连续调 3 次以上，就提醒模型换个思路。

        没有这道闸，模型有时会在失败的调用上无限打转。
        """
        key = json.dumps(self.messages[-1].get("content", ""), ensure_ascii=False)[:200]
        self._repeat[key] = self._repeat.get(key, 0) + 1
        if self._repeat[key] == 3:
            self.messages.append(
                {"role": "user", "content": "你已经在重复同样的工具调用。请换一种方法，或者直接给出结论。"}
            )

    def _trim(self) -> None:
        """上下文超预算时，从最老的一轮开始丢（保留 system 和最新消息）。

        这是"上下文超了怎么办"的答案：丢最老的 assistant + 它的 tool 结果，
        而不是把整段对话清空。
        """
        while self._estimate() > self.cfg.token_budget and len(self.messages) > 4:
            idx = next(
                (i for i, m in enumerate(self.messages) if i > 0 and m.get("role") == "assistant"),
                None,
            )
            if idx is None:
                break
            del self.messages[idx]
            while idx < len(self.messages) and self.messages[idx].get("role") == "tool":
                del self.messages[idx]
            self._emit("trim", {"agent": self.name, "messages": len(self.messages)})

    def _estimate(self) -> int:
        """粗略估 token：中文约 1 字 1 token，英文约 4 字符 1 token，这里统一按 2 字符 1 token 估。"""
        chars = sum(len(json.dumps(m, ensure_ascii=False)) for m in self.messages)
        return chars // 2

    def _emit(self, kind: str, data: dict) -> None:
        if self.on_event:
            self.on_event(kind, data)

    # -- 调试 --------------------------------------------------------------
    def describe(self) -> str:
        lines = [f"Agent: {self.name}", f"模型: {self.cfg.model}",
                 f"最大步数: {self.max_steps}", "工具:"]
        for t in self.tools.values():
            lines.append(f"  - {t.name:<16} [{t.source}] {t.description[:40]}")
        return "\n".join(lines)
