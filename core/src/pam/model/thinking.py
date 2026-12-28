# 「思考模式」开关（设置 › 模型，每个来源一个，默认开）怎么落到请求上，以及正文里的 <think>…</think> 分流。
# 供应商目录在 policies/trace.toml [[thinking.rule]]：按 API 域名 / 上游模型名第一条命中的生效，打开发 on、关掉发 off，没有 off 的显示为不可用。
# 来源测试时探到的关法（model_options 里有 chat_template_kwargs.enable_thinking / enable_thinking）优先于目录。
# 只管 policies/trace.toml thinking.roles 里的角色（对话、子 agent、定时任务）走「设置里的开关」(patch)；
# 「这一次不要思考」只有一个实现 off()：llm.chat 的 think_off=True / think="off" / think=False 三种写法都落到它（调用点只认 off，不再有别名），
# 不看设置里的开关，认得出关法的模型发它自己的关闭字段，关不掉 / 认不出的原样不动。
# 用法：patch, echo = thinking.patch(cfg, model, role, response_format, provider=chosen_provider)；body = thinking.merge(body, patch)；view(cfg, model) 给 models.list。
# ThinkStreamFilter / split_think 出处：nanoMuse nanomuse/llm/base.py（GPL-3.0-or-later），规则优先级照 nanoMuse
# android provider/thinking/ThinkingRuleResolver.kt。
from __future__ import annotations

import copy
import fnmatch
import re
from typing import Any

from ..base import design
from ..guard import egress
from ..conf.config import PLATFORM, SRC_PREFIX
from . import model_config

PROBED = {
    "chat_template_kwargs": {"label": "chat-template", "on": {"chat_template_kwargs": {"enable_thinking": True}},
                             "off": {"chat_template_kwargs": {"enable_thinking": False}}},
    "enable_thinking": {"label": "enable-thinking", "on": {"enable_thinking": True}, "off": {"enable_thinking": False}},
}


def _pol():
    return design.policy("trace")


def pref_key(model: str) -> str:
    """开关按来源记：用户 / 共享来源是 src:<id>，config.toml 那组都算平台。"""
    return model if model.startswith(SRC_PREFIX) else PLATFORM


def wanted(cfg: Any, model: str) -> bool:
    return bool((getattr(cfg, "thinking_pref", None) or {}).get(pref_key(model), _pol().get("thinking.default_on", True)))


def _match(rule: dict, host: str, upstream: str) -> bool:
    h, m = rule.get("host"), rule.get("model")
    if not h and not m:
        return False
    if h:
        try:
            if not re.search(str(h), host or "", re.I):
                return False
        except re.error:  # trace.toml 被手改坏的正则：这条规则不命中，不让每次聊天都抛错
            return False
    if m:
        pats = [m] if isinstance(m, str) else list(m)
        if not any(fnmatch.fnmatch((upstream or "").lower(), str(p).lower()) for p in pats):
            return False
    return True


def resolve(cfg: Any, model: str, *, provider) -> dict | None:
    """这个模型的思考开关怎么发：{label, on, off|None, echo}；不认识的返回 None（开关不可用）。"""
    opts = model_config.model_options(cfg, model)
    if isinstance(opts.get("chat_template_kwargs"), dict) and "enable_thinking" in opts["chat_template_kwargs"]:
        return {**copy.deepcopy(PROBED["chat_template_kwargs"]), "echo": False}
    if "enable_thinking" in opts:
        return {**copy.deepcopy(PROBED["enable_thinking"]), "echo": False}
    host, upstream = egress.host_of(provider.base_url), provider.upstream_model(model)
    for rule in _pol().get("thinking.rule", []) or []:
        if isinstance(rule, dict) and _match(rule, host, upstream):
            return {"label": str(rule.get("label") or ""), "on": dict(rule.get("on") or {}),
                    "off": dict(rule["off"]) if isinstance(rule.get("off"), dict) else None, "echo": bool(rule.get("echo"))}
    return None


def view(cfg: Any, model: str) -> dict:
    """models.list 每行的 thinking：{on, available, always?}。available=false：这家关不掉（always=true，一直在想）或认不出怎么开关。"""
    specs = [resolve(cfg, model, provider=p) for p in cfg.providers_for(model)]
    on = wanted(cfg, model)
    if not specs or any(s is None for s in specs):
        return {"on": on, "available": False}
    if any(s["off"] is None for s in specs):
        return {"on": True, "available": False, "always": True}
    return {"on": on, "available": True}


def phone_steps() -> bool | None:
    """手机操作器的调用（每一步出动作、看一眼屏、核对结果、读付款页、判断插话）传给 llm.chat 的 think。
    这些调用是一步一调的小决定，共用 subagent 角色；跟着开关想的话每一步多出上千字思考、多等十几秒。默认不跟（返回 False = 照模型原来的设置）。"""
    return None if _pol().get("thinking.phone_steps", False) else False


def browser_steps() -> bool | None:
    """浏览器 agent 和它的三个专家每一步（出一次工具调用）传给 llm.chat 的 think。和手机操作器同一个问题：共用 subagent 角色，
    跟着开关想的话每一步多出上千字思考，一件事二十来步。默认不跟（返回 False = 照模型原来的设置）。"""
    return None if _pol().get("thinking.browser_steps", False) else False


def applies(role: str, response_format: Any) -> bool:
    return not response_format and role in (_pol().get("thinking.roles", []) or [])


def patch(cfg: Any, model: str, role: str, response_format: Any = None, *, provider) -> tuple[dict | None, bool]:
    """这次调用要合进请求体的字段和要不要在同轮工具往来里交回思考。不归开关管、或认不出这家：(None, False)，照旧发。"""
    if not applies(role, response_format):
        return None, False
    spec = resolve(cfg, model, provider=provider)
    if spec is None:
        return None, False
    if not wanted(cfg, model):
        return (spec["off"], False) if spec["off"] is not None else (None, spec["echo"])
    on = copy.deepcopy(spec["on"])
    if "reasoning_effort" in on and model_config.effort_for(cfg, role):
        on["reasoning_effort"] = model_config.effort_for(cfg, role)
    return on, spec["echo"]


def off(cfg: Any, model: str, *, provider) -> dict | None:
    """「这一次调用不要思考」的唯一实现：认得出这家模型怎么关的，返回它的关闭字段（深拷贝）；认不出 / 关不掉（一直在想）的返回 None，请求体不变，由登记的 max_tokens 给足额度。
    不看设置里的思考开关：手机 / 浏览器的一步一调（think=False）、一步出一小段 JSON 的调用（think="off"）、llm_kinds 登记 thinking = off（think_off=True）都是这个语义。
    以前 think=False 只对 trace.toml 里写了 steps_off 字段的一条规则发关闭字段，其余十一条规则「照模型原来的设置」，默认就在想的模型（gpt-5、百炼 qwen3 …）一步照样想上千字。"""
    spec = resolve(cfg, model, provider=provider)
    return copy.deepcopy(spec["off"]) if spec and isinstance(spec.get("off"), dict) else None



def merge(body: dict, extra: dict | None) -> dict:
    """深合并：chat_template_kwargs 里别的键留着，只改 enable_thinking。"""
    if not extra:
        return body
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(body.get(k), dict):
            body[k] = merge(dict(body[k]), v)
        else:
            body[k] = copy.deepcopy(v)
    return body


def echo_messages(messages: list[dict], echo: bool) -> list[dict]:
    """assistant 消息上的 _reasoning（agent 只给本轮工具往来那几步标）：要交回的改名成 reasoning_content，其余去掉，不发给上游。"""
    if not any("_reasoning" in m for m in messages):
        return messages
    out = []
    for m in messages:
        if "_reasoning" not in m:
            out.append(m)
            continue
        m = dict(m)
        r = m.pop("_reasoning")
        if echo and r:
            m["reasoning_content"] = r
        out.append(m)
    return out


_THINK_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL)
_OPEN_RE = re.compile(r"<think>", re.I)
_CLOSE_RE = re.compile(r"</think>", re.I)


def split_think(content: str | None) -> tuple[str | None, str | None]:
    """非流式正文里的 <think>…</think>：返回 (正文, 思考)。没闭合的 <think>（写到上限）后面全算思考。"""
    if not content:
        return content, None
    parts = _THINK_RE.findall(content)
    if not parts:
        if "<think>" in content:
            head, _, tail = content.partition("<think>")
            return head.strip() or None, tail.strip() or None
        return content, None
    visible = _THINK_RE.sub("", content).strip()
    return visible or None, "\n".join(p.strip() for p in parts) or None


class ThinkStreamFilter:
    """流式正文里的 <think>…</think> 分出去当思考，其余照常放行（标签不分大小写，被切在两块之间也认得出）。"""

    OPEN = "<think>"
    CLOSE = "</think>"

    def __init__(self) -> None:
        self.in_think = False
        self._buf = ""
        self._reasoning: list[str] = []

    @staticmethod
    def _partial_suffix(text: str, tag: str) -> int:
        for k in range(len(tag) - 1, 0, -1):
            if text[-k:].isascii() and text[-k:].lower() == tag[:k]:
                return k
        return 0

    def feed(self, text: str) -> tuple[str, str]:
        """返回 (这块放行的正文, 这块分出去的思考)。"""
        self._buf += text
        out: list[str] = []
        think: list[str] = []
        while self._buf:
            tag = self.CLOSE if self.in_think else self.OPEN
            m = (_CLOSE_RE if self.in_think else _OPEN_RE).search(self._buf)
            if m is None:
                keep = self._partial_suffix(self._buf, tag.lower())
                chunk, self._buf = self._buf[: len(self._buf) - keep], self._buf[len(self._buf) - keep:]
                (think if self.in_think else out).append(chunk)
                break
            idx = m.start()
            chunk, self._buf = self._buf[:idx], self._buf[m.end():]
            (think if self.in_think else out).append(chunk)
            self.in_think = not self.in_think
        t = "".join(think)
        if t:
            self._reasoning.append(t)
        return "".join(out), t

    def flush(self) -> tuple[str, str]:
        rest, self._buf = self._buf, ""
        if self.in_think:
            self._reasoning.append(rest)
            return "", rest
        return rest, ""

    @property
    def reasoning(self) -> str | None:
        text = "".join(self._reasoning).strip()
        return text or None
