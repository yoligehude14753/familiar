# 缺口补扫 G5c（model/ 目录除 llm.py、llm_kinds.py 之外）的回归：每组一条触发 + 一条不误伤。
# 用法：cd core && PYTHONPATH=src:../diary/src python -m pytest tests/test_model_dir_misc.py
from __future__ import annotations

import asyncio
import copy

import pytest

from pam.base import design
from pam.conf.config import Provider, load_config
from pam.model import engines, share_relay, thinking

from test_model_sources import mapp, server, _rpc  # noqa: F401  （夹具：真 LLMClient + 本机假 OpenAI 服务）


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path)
    c.providers = []
    return c


# ---- G1 「这一次不要思考」只有一个实现 ----
def _rule_probe(rule: dict, tmp_cfg) -> tuple[str, str]:
    """给一条规则造一个能命中它（且不被前面的规则抢走）的 (base_url, model)。"""
    host = str(rule.get("host") or "").replace("\\.", ".")
    m = rule.get("model")
    model = (m[0] if isinstance(m, list) else m or "some-model").replace("*", "x1")
    return (f"https://{host or 'plain.example'}/v1"), model


def test_think_false_turns_off_every_vendor_rule_that_knows_how(cfg):
    """修之前：think=False 只对写了 steps_off 的一条规则发关闭字段，其余照模型原来的设置。"""
    rules = [r for r in design.policy("trace").get("thinking.rule", []) if isinstance(r, dict)]
    assert len(rules) >= 10
    checked = 0
    for rule in rules:
        if not isinstance(rule.get("off"), dict) or not rule["off"]:
            continue  # 关不掉 / 关掉什么都不发的规则，没有字段可发
        base, model = _rule_probe(rule, cfg)
        cfg.providers = [Provider("p", base, None, ["*"])]
        spec = thinking.resolve(cfg, model, provider=cfg.providers[0])
        if spec is None or spec["label"] != rule.get("label"):
            continue  # 前面的规则先命中了这个探针：它自己的那条会单独检查
        assert thinking.off(cfg, model, provider=cfg.providers[0]) == rule["off"], rule["label"]
        checked += 1
    assert checked >= 6  # 不是只剩一两条在验


def test_off_returns_a_copy(cfg):
    cfg.providers = [Provider("p", "https://api.openai.com/v1", None, ["*"])]
    a = thinking.off(cfg, "gpt-5", provider=cfg.providers[0])
    assert a == {"reasoning_effort": "minimal"}
    a["reasoning_effort"] = "high"  # 返回的是拷贝：改它不污染下一次
    assert thinking.off(cfg, "gpt-5", provider=cfg.providers[0]) == {"reasoning_effort": "minimal"}


def test_off_leaves_always_on_and_unknown_models_alone(cfg):
    cfg.providers = [Provider("p", "https://api.openai.com/v1", None, ["*"])]
    assert thinking.off(cfg, "o3-mini", provider=cfg.providers[0]) is None  # 一直在想的：请求体不变
    cfg.providers = [Provider("p", "https://nothing.example/v1", None, ["*"])]
    assert thinking.off(cfg, "mystery-model-9", provider=cfg.providers[0]) is None  # 认不出的：不乱发字段


def test_broken_host_regex_in_a_rule_does_not_break_every_call(cfg, monkeypatch):
    rules = [{"label": "bad", "host": "(unclosed", "on": {"x": 1}, "off": {"x": 0}}, {"label": "ok", "model": "m1", "on": {"y": 1}, "off": {"y": 0}}]
    monkeypatch.setattr(thinking, "_pol", lambda: {"thinking.rule": rules, "thinking.roles": ["chat"]})
    cfg.providers = [Provider("p", "https://h.example/v1", None, ["*"])]
    assert thinking.resolve(cfg, "m1", provider=cfg.providers[0])["label"] == "ok"  # 坏正则那条当不命中，后面的规则照常生效


# ---- G2 手动测试来源互不串名额 ----
async def test_concurrent_source_tests_use_separate_gate_lanes(mapp, server, monkeypatch):
    """修之前：被测来源的后端名固定叫 "test"，同时测两个来源（本机引擎 + 云端 key）共用模型门里的一条后端，
    退避 / 降档 / 速度样本互相串，测完还会把对方正在用的那条摘掉。"""
    names = []
    real = mapp.llm.clone_for_test

    def spy(cfg, *, usage=None, sources=None):
        names.extend(p.name for p in cfg.providers)
        return real(cfg, usage=usage, sources=sources)

    monkeypatch.setattr(mapp.llm, "clone_for_test", spy)
    server.keys["a"], server.keys["b"] = "sk-aaaaaaaaaaaaaaaa1111", "sk-bbbbbbbbbbbbbbbb2222"
    r = await asyncio.gather(*(mapp.model_sources.test(f"{server.url}/{k}/v1", server.keys[k], "m-" + k, level="basic", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None) for k in ("a", "b")))
    assert all(x["ok"] for x in r)
    assert len(names) == 2 and len(set(names)) == 2 and all(n.startswith("test#") for n in names)
    assert not [k for k in mapp.llm.gate.lanes if k.startswith("test")]  # 测完各自的那条都摘掉了


async def test_source_test_still_works_for_a_single_call(mapp, server):
    server.keys["a"] = "sk-aaaaaaaaaaaaaaaa1111"
    r = await mapp.model_sources.test(f"{server.url}/a/v1", server.keys["a"], "m-a", level="basic", fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
    assert r["ok"] and [c["id"] for c in r["checks"]] == ["reply", "tools", "json_schema", "vision"]


# ---- G3 装引擎：两个端同时点「安装」只起一份 ----
@pytest.mark.asyncio
async def test_double_click_install_starts_one_process(tmp_path, monkeypatch):
    started = []

    class P:
        pid = 4242

    async def slow_start(cmd, **kw):
        started.append(cmd)
        await asyncio.sleep(0.05)
        return P()

    class App:
        pass

    app = App()
    app.cfg = type("C", (), {"data_dir": tmp_path})()
    monkeypatch.setattr(engines.subproc, "start", slow_start)
    monkeypatch.setattr(engines, "_install_argv", lambda *a: ["echo", *a])
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())
    monkeypatch.setattr(engines, "install_progress", lambda app: {"state": "running"})
    monkeypatch.setattr(engines, "_alive", lambda pid_file: pid_file.is_file())  # 有 pid 文件 = 在跑
    r1, r2 = await asyncio.gather(engines.install_start(app), engines.install_start(app))
    assert len(started) == 1
    assert sorted(bool(r.get("started")) for r in (r1, r2)) == [False, True]


@pytest.mark.asyncio
async def test_failed_start_releases_the_install_slot(tmp_path, monkeypatch):
    calls = []

    async def boom(cmd, **kw):
        calls.append(1)
        raise OSError("no bash")

    app = type("A", (), {})()
    app.cfg = type("C", (), {"data_dir": tmp_path})()
    monkeypatch.setattr(engines.subproc, "start", boom)
    monkeypatch.setattr(engines, "_install_argv", lambda *a: ["x"])
    monkeypatch.setattr(engines, "_alive", lambda pid_file: False)
    for _ in range(2):  # 起不来不能把占位留着：第二次照样能再试
        with pytest.raises(OSError):
            await engines.install_start(app)
    assert len(calls) == 2


# ---- G4 分享通道地址：公网只收 https ----
def test_share_relay_rejects_plain_http_to_public_hosts():
    for bad in ("http://relay.example.com", "http://8.8.8.8:8000", "https://ok.example.com http://bad.example.com"):
        with pytest.raises(ValueError):
            share_relay.check(bad)


def test_share_relay_keeps_https_and_local_http():
    assert share_relay.check("https://relay.example.com/") == "https://relay.example.com"
    assert share_relay.check("http://127.0.0.1:9") == "http://127.0.0.1:9"
    assert share_relay.check("http://192.168.1.5:8798") == "http://192.168.1.5:8798"
    assert share_relay.check("") == ""
    assert copy.deepcopy(share_relay.check("https://a.example.com https://b.example.com")) == "https://a.example.com https://b.example.com"
