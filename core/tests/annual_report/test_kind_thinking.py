# 年终总结原生通路（three kinds → kind_call.chat）的「关不掉思考 + 额度被吃光」回归：
# 场景实测是 3/4 段静默退回 offline（engines={narrative:offline, semantics:offline, themes:offline, angles:offline}，
# 请求体 max_tokens=1200/900、thinking=None，回包 completion_tokens=1200/900、finish_reason="length"、正文 0 字）。
# 这一份守四件事：
#   ① KindCfg.chat_kwargs 把 thinking = "off" 翻成 think_off=True（和 json_kwargs 同一语义、同一字段名）；
#   ② 端到端：kind_call.chat(app.llm, cfg, …) 真的把 think_off 透传进 llm.chat，请求体里是 thinking = {type = "disabled"}、
#      max_tokens ≥ 2048（认不出关法的模型靠这个下限也能写出正文）；
#   ③ trace.toml 按**上游模型名**认 deepseek*（自建内网网关 / 本地代理不绑公网域名，按 host 的两条命中不到）；
#   ④ 回包 finish_reason = "length" + 空正文时 _KindCaller 返回 None 并记 warning（失败不许静默）。
# 模型全是假的：不连网、不调真模型、不写盘。
from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from pam.conf.config import Provider, load_config
from pam.model import kind_call, thinking
from pam.model.llm import LLMResult
from pam.model.llm_kinds import KindCfg, kind_cfg
from pam.annual_report import rpc as ar_rpc

GATEWAY = "https://gw.example/v1"  # 自建网关的样子：host 不是 deepseek.com，模型名才是 deepseek*
KINDS = ("annual_report.semantics", "annual_report.themes", "annual_report.angles")


@pytest.fixture
def cfg(tmp_path):
    """真 Config + 一个网关来源（serves "*"）：thinking 规则按 base_url 的 host 与上游模型名去匹配，这里只需要来源存在。"""
    c = load_config(tmp_path)
    c.providers = [Provider("gw", GATEWAY, None, ["*"])]
    return c


class FakeLLM:
    """假 LLMClient：按 llm.py::_once_body 的顺序拼出这次真正会发出去的请求体，再把它记下来。

    真客户端这条路上还有模型门、来源排序、SSE 流；这一份只守「请求体里到底有没有那几项」，
    所以 model / 来源附加字段 / 思考字段 / temperature / max_tokens 的先后顺序照抄 _once_body。
    """

    def __init__(self, cfg, text: str = '{"themes": []}', finish_reason: str = "stop", usage: dict | None = None) -> None:
        self.cfg = cfg
        self.text = text
        self.finish_reason = finish_reason
        self.usage = dict(usage or {})
        self.body: dict | None = None
        self.role: str | None = None
        self.kw: dict = {}

    async def chat(self, messages: list[dict], *, role: str, **kw) -> LLMResult:
        self.role, self.kw = role, kw
        mdl = kw.get("model") or self.cfg.model_for(role)
        prov = self.cfg.providers_for(mdl)[0]
        body: dict = {"model": mdl, "messages": messages, "stream": True}
        body.update(self.cfg.model_options.get(mdl, {}))
        if kw.get("think_off"):  # llm.chat 里 think_off 那条分支：不看设置里的思考开关，发这家自己的关法
            patch = thinking.off(self.cfg, mdl, provider=prov)
        else:
            patch = thinking.patch(self.cfg, mdl, role, kw.get("response_format"), provider=prov)[0]
        body = thinking.merge(body, patch)
        if kw.get("temperature") is not None:
            body["temperature"] = kw["temperature"]
        if kw.get("max_tokens"):
            body["max_tokens"] = kw["max_tokens"]
        self.body = body
        return LLMResult(text=self.text, finish_reason=self.finish_reason, usage=dict(self.usage))


# ---------- ① thinking = "off" → think_off=True ----------
def test_chat_kwargs_turns_thinking_off_into_think_off():
    """thinking = "off" 的 kind 走 llm.chat 这条路也必须带 think_off（修之前只有 json_kwargs 带了，chat() 那条路全漏）。"""
    assert KindCfg(thinking="off").chat_kwargs()["think_off"] is True
    assert "think_off" not in KindCfg(thinking="").chat_kwargs()  # 没登记的 kind 一个参数都不多加
    # 和 json_kwargs 同一语义、同一字段名（同一个字段两种调用方式都认，不各写一套）
    assert KindCfg(thinking="off").json_kwargs()["think_off"] is True
    assert "think_off" not in KindCfg(thinking="").json_kwargs()


def test_registered_annual_report_kinds_carry_think_off_and_roomy_max_tokens():
    """登记值也是真的：三个 annual_report kind 都 thinking = "off"，且 max_tokens 都 ≥ 2048（关不掉思考时的兜底额度）。"""
    for kind in KINDS:
        c = kind_cfg(None, kind)
        assert c.thinking == "off", kind
        assert c.chat_kwargs()["think_off"] is True, kind
        assert (c.params.max_tokens or 0) >= 2048, kind
        assert c.role == "subagent", kind


# ---------- ② 端到端：请求体 ----------
def test_kind_call_sends_thinking_disabled_and_roomy_max_tokens(cfg):
    """annual_report.semantics 走 kind_call.chat：请求体里 thinking 关掉、max_tokens 有 2048 的余量。

    这是场景里 3/4 段退回 offline 的直接根因：think_off 没到 llm.chat → 请求体没有关闭字段 → 思考链把 1200 吃完、正文 0 字。
    用 asyncio.run 而不是 async def 用例：远端门禁的 pytest 环境不装 pytest-asyncio，同步用例在哪都能跑。
    """
    llm = FakeLLM(cfg)
    messages = [{"role": "user", "content": "这一年我都在忙什么"}]
    res = asyncio.run(kind_call.chat(llm, kind_cfg(None, "annual_report.semantics"), messages, role="subagent",
                                     model="deepseek-chat-1017"))

    assert res.text == '{"themes": []}' and llm.body is not None
    assert llm.role == "subagent"  # role 取登记的（llm_kinds 回填的现状角色）
    assert llm.kw["think_off"] is True, "think_off 必须透传到 llm.chat（不信这一项，请求体里就不会有关思考字段）"
    assert llm.body["thinking"] == {"type": "disabled"}
    assert llm.body["max_tokens"] >= 2048
    assert llm.body["temperature"] == 0.2  # 其余参数照登记的来


# ---------- ③ trace.toml：按模型名认 deepseek* ----------
def test_trace_rule_matches_deepseek_by_model_name_only(cfg):
    """自建网关 / 本地代理不绑公网域名：host 匹配不到那两条 deepseek.com 的规则，只能靠上游模型名认人。"""
    prov = cfg.providers[0]
    # 新规则名字 + 关法：off 发 thinking.type = disabled，on 留空（不主动开思考）
    spec = thinking.resolve(cfg, "deepseek-chat-1017", provider=prov)
    assert spec is not None and spec["label"] == "deepseek-by-model"
    assert spec["off"] == {"thinking": {"type": "disabled"}} and spec["on"] == {}
    assert thinking.off(cfg, "deepseek-chat-1017", provider=prov) == {"thinking": {"type": "disabled"}}
    # deepseek-v4 系在前面的规则里已经按模型名命中（它实测只认 reasoning_effort，thinking.type 关不掉）：
    # 顺序是「第一条命中生效」，新规则排在最后，不抢 v4 那一条。
    v4 = thinking.resolve(cfg, "deepseek-v4.1-flash-1017", provider=prov)
    assert v4 is not None and v4["label"] == "deepseek-v4-gateway"
    assert thinking.off(cfg, "deepseek-v4.1-flash-1017", provider=prov) == {"reasoning_effort": "none"}
    # 别的厂商的模型不受影响（新规则只认 deepseek*：claude 那条规则要 host = anthropic.com 才命中，这里不命中）
    assert thinking.off(cfg, "claude-sonnet-4-5", provider=prov) is None


# ---------- ④ 空正文 + length：返回 None 且记 warning ----------
def _run_threaded(app, coro, *, timeout):
    """把协程交给另一条线程自己的事件循环跑完（本线程是同步的 __call__）：真跑一遍 _ask → kind_call.chat，不造假数据。"""
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result(timeout=timeout)


def test_kind_caller_warns_on_length_with_empty_body(cfg, monkeypatch, caplog):
    """回包 finish_reason = "length"、正文 0 字：这一段返回 None（退回确定性兜底）并留一条 warning，带够排障字段。"""
    llm = FakeLLM(cfg, text="", finish_reason="length", usage={"completion_tokens": 1200, "prompt_tokens": 900})
    caller = ar_rpc._KindCaller(SimpleNamespace(llm=llm, cfg=cfg), "annual_report.semantics")
    monkeypatch.setattr(ar_rpc, "_run_in_loop", _run_threaded)

    with caplog.at_level(logging.WARNING, logger="pam.annual_report.rpc"):
        assert caller("给我一段年度主题", system="你是写手") is None

    assert (caller.calls, caller.hits) == (1, 0) and caller.live is False
    assert caller.finish_reason == "length" and caller.completion_tokens == 1200 and caller.chars == 0
    lines = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(lines) == 1, [r.getMessage() for r in caplog.records]
    msg = lines[0].getMessage()
    assert "annual_report.semantics" in msg and "length" in msg and "1200" in msg


def test_kind_caller_warns_with_exception_type_when_the_call_blows_up(cfg, monkeypatch, caplog):
    """调不通（模型层抛错）：照样返回 None，warning 里带异常类型——不许再是 debug 里一句「调不通」。"""
    caller = ar_rpc._KindCaller(SimpleNamespace(llm=FakeLLM(cfg), cfg=cfg), "annual_report.themes")

    async def boom(self, prompt, **kw):  # 换成实例方法：_ask 是 self._ask(...)，绑定后第一个参数是 self
        raise RuntimeError("没有在跑的事件循环，宿主内模型调用不可用")

    monkeypatch.setattr(ar_rpc._KindCaller, "_ask", boom)
    monkeypatch.setattr(ar_rpc, "_run_in_loop", _run_threaded)

    with caplog.at_level(logging.WARNING, logger="pam.annual_report.rpc"):
        assert caller("这一年的主题", system="") is None

    lines = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(lines) == 1
    msg = lines[0].getMessage()
    assert "annual_report.themes" in msg and "RuntimeError" in msg
    assert (caller.calls, caller.hits) == (1, 0)


def test_kind_caller_returns_text_and_counts_a_hit(cfg, monkeypatch):
    """有正文就照旧算一次 hit（live 判据不变）：这条是上面两条的对照，别把成功也记成失败。"""
    caller = ar_rpc._KindCaller(SimpleNamespace(llm=FakeLLM(cfg, text="  这一年，你把工具用成了同事  "), cfg=cfg), "annual_report.angles")
    monkeypatch.setattr(ar_rpc, "_run_in_loop", _run_threaded)
    assert caller("给个称号", system="").strip() == "这一年，你把工具用成了同事"
    assert (caller.calls, caller.hits) == (1, 1) and caller.live is True
