# X30：模型层端口。LLMClient 构造时收下 SourcePolicy / UsageSink / 门，没有事后赋值的槽；外部不摸私有成员、不直接读写上下文变量；探活问答只有一份。
# 跑：uv run pytest tests/test_model_ports.py
from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import pytest

from pam.model import model_gate
from pam.base import model_ports
from pam.conf.config import Provider, load_config
from pam.model.llm import LLMClient, LLMError, NullSources, NullUsage
from test_llm_events import ch, sse

CORE = Path(__file__).resolve().parents[1]
SRC, TESTS = CORE / "src", CORE / "tests"
MSGS = [{"role": "user", "content": "hi"}]

SLOTS = {"on_usage", "ctx_chars", "before_chat", "served", "source_info", "paid_policy", "on_paid_block", "lost_share", "bg_filter",
         "on_source_usage", "on_share_lost_bg", "images", "gate"}
# 这几个上下文变量只许在定义它们的模块里 .set / .reset，别处走 model_gate / llm 的帮助函数
CTX_VARS = {"PRIORITY", "ON_PREEMPT", "JOB", "ON_START", "FRIEND", "TASK", "COST", "SHARE_OK", "SHARE_SINCE", "WAIT_NOTE", "FOREGROUND"}
CTX_OWNERS = {"base/turn_context.py", "model/model_gate.py", "model/llm.py"}


def py_files():
    for root in (SRC, TESTS):
        for p in sorted(root.rglob("*.py")):
            if "__pycache__" not in p.parts:
                yield p


def tail(node: ast.AST) -> str:
    """表达式最后一段的名字：a.b.llm -> llm；llm -> llm。"""
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""


def parse(p: Path) -> ast.AST:
    return ast.parse(p.read_text(encoding="utf-8"), filename=str(p))


# ---------- 1. AST：没有摸私有、没有赋槽、没有直接读写上下文变量 ----------
def test_no_private_llm_access_outside_llm_py():
    bad = []
    for p in py_files():
        if p.name == "model/llm.py" and p.parent == SRC / "pam" or p.name == "test_model_ports.py":
            continue
        for n in ast.walk(parse(p)):
            if isinstance(n, ast.Attribute) and n.attr in ("_client", "_transport") and tail(n.value) in ("llm", "client", "llm2"):
                bad.append(f"{p.relative_to(CORE)}:{n.lineno} {tail(n.value)}.{n.attr}")
    assert not bad, bad


def test_no_slot_assignment_on_llm_clients():
    bad = []
    for p in py_files():
        if p.name == "test_model_ports.py":
            continue
        for n in ast.walk(parse(p)):
            targets = []
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    targets += list(t.elts) if isinstance(t, ast.Tuple) else [t]
            elif isinstance(n, (ast.AugAssign, ast.AnnAssign)):
                targets = [n.target]
            for t in targets:
                if isinstance(t, ast.Attribute) and t.attr in SLOTS and tail(t.value) in ("llm", "client", "llm2"):
                    bad.append(f"{p.relative_to(CORE)}:{n.lineno} {tail(t.value)}.{t.attr} =")
    assert not bad, bad


def test_context_vars_only_set_in_their_own_modules():
    bad = []
    for p in py_files():
        if p.is_relative_to(SRC / "pam") and p.relative_to(SRC / "pam").as_posix() in CTX_OWNERS:
            continue
        for n in ast.walk(parse(p)):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("set", "reset") and tail(n.func.value) in CTX_VARS:
                bad.append(f"{p.relative_to(CORE)}:{n.lineno} {tail(n.func.value)}.{n.func.attr}(")
    assert not bad, bad


# ---------- 6. 探活问答只有一份 ----------
def test_probe_text_defined_once():
    hits = [str(p.relative_to(CORE)) for p in sorted(SRC.rglob("*.py")) if "等于几？只回答数字" in p.read_text(encoding="utf-8")]
    assert hits == ["src/pam/base/model_ports.py"]
    hits = [str(p.relative_to(CORE)) for p in sorted(SRC.rglob("*.py")) if "unit 填「个」" in p.read_text(encoding="utf-8")]
    assert hits == ["src/pam/base/model_ports.py"]
    assert model_ports.probe_messages() == model_ports.PROBE_MESSAGES and model_ports.probe_messages() is not model_ports.PROBE_MESSAGES


# ---------- 假端口 ----------
class FakeSources(NullSources):
    managed = True

    def __init__(self, paid: set[str] = frozenset(), lost: dict | None = None):
        super().__init__()
        self.paid, self.lost = set(paid), lost
        self.synced = 0
        self.blocked: list[tuple[BaseException, str]] = []
        self.lost_bg: list[tuple[dict, BaseException]] = []

    def sync(self, force: bool = False) -> None:
        self.synced += 1

    def source_info(self, model: str):
        return {"id": model, "kind": "user", "name": f"来源{model}", "paid": model in self.paid} if model in self.paid else None

    def paid_policy(self) -> str:
        return "ask"

    def on_paid_block(self, err, role: str = "chat") -> None:
        self.blocked.append((err, role))

    def lost_share(self, model: str):
        return self.lost

    def on_share_lost_bg(self, lost, err) -> None:
        self.lost_bg.append((lost, err))


class FakeUsage:
    def __init__(self, keep: list[str] | None = None, why: str | None = None, kind: str | None = None):
        self.rows: list[tuple] = []
        self.filtered: list[list[str]] = []
        self.keep, self.why, self.kind = keep, why, kind

    def record(self, source, kind, model, usage, bg, preempted=False, **meta):
        self.rows.append((source, kind, model, dict(usage or {}), bg, preempted, meta))
        return len(self.rows)

    def bg_filter(self, models):
        self.filtered.append(list(models))
        return (models if self.keep is None else self.keep), self.why, self.kind


@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path)
    tok = tmp_path / "tok"
    tok.write_text("secret")
    c.providers = [Provider("relay", "http://relay/v1", tok, ["*"])]
    c.max_retries = 0
    c.fallback = []
    c.probe_ttl_s = 0
    return c


def ok_handler(seen: list | None = None):
    def h(req: httpx.Request):
        if seen is not None:
            seen.append(req)
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=sse(ch({"content": "好"}, "stop", usage={"prompt_tokens": 3, "completion_tokens": 1}), "[DONE]"))

    return h


# ---------- 2. 假端口走一遍 ----------
async def test_fake_ports_called_once_on_success(cfg):
    src, use = FakeSources(), FakeUsage()
    llm = LLMClient(cfg, transport=httpx.MockTransport(ok_handler()), sources=src, usage=use)
    r = await llm.chat(MSGS, role="chat")
    assert r.text == "好"
    assert src.synced == 1
    assert len(use.rows) == 1 and use.rows[0][4] is False and use.rows[0][3].get("prompt_tokens") == 3  # 成功一行，前台
    assert use.filtered == []  # 前台不过后台筛


async def test_background_call_goes_through_bg_filter(cfg):
    src, use = FakeSources(), FakeUsage()
    llm = LLMClient(cfg, transport=httpx.MockTransport(ok_handler()), sources=src, usage=use)
    with model_gate.level(model_gate.IDLE):
        r = await llm.chat(MSGS, role="memory_writer")
    assert r.text == "好"
    assert len(use.filtered) == 1 and len(use.rows) == 1 and use.rows[0][4] is True


async def test_paid_block_fires_callback_once(cfg):
    cfg.providers = [Provider("free", "http://free/v1", None, ["free-m"]), Provider("paid", "http://paid/v1", None, ["paid-m"])]
    cfg.fallback = ["paid-m"]
    seen: list[httpx.Request] = []

    def h(req):
        seen.append(req)
        return httpx.Response(500, json={"error": "down"})

    src = FakeSources(paid={"paid-m"})
    llm = LLMClient(cfg, transport=httpx.MockTransport(h), sources=src, usage=FakeUsage())
    with pytest.raises(LLMError) as ei:
        await llm.chat(MSGS, role="chat", model="free-m")
    assert ei.value.kind == "paid_fallback_needs_ok"
    assert len(src.blocked) == 1 and src.blocked[0][1] == "chat" and src.blocked[0][0] is ei.value
    assert all("paid" not in str(r.url.host) for r in seen)  # 没有发给付费来源


async def test_share_lost_in_background_fires_callback_once(cfg):
    lost = {"id": "s", "name": "老王", "state": "kicked"}
    src = FakeSources(lost=lost)
    use = FakeUsage(keep=[], why="共享失效", kind="share_lost")
    llm = LLMClient(cfg, transport=httpx.MockTransport(ok_handler()), sources=src, usage=use)
    with model_gate.level(model_gate.IDLE), pytest.raises(LLMError):
        await llm.chat(MSGS, role="memory_writer")
    assert len(src.lost_bg) == 1 and src.lost_bg[0][0] == lost and isinstance(src.lost_bg[0][1], LLMError)


# ---------- 3. 构造完即可用 ----------
async def test_constructed_client_is_usable_without_wiring(cfg):
    llm = LLMClient(cfg, transport=httpx.MockTransport(ok_handler()))
    assert isinstance(llm.sources, model_ports.SourcePolicy) and isinstance(llm.usage, model_ports.UsageSink)
    assert isinstance(llm.sources, NullSources) and isinstance(llm.usage, NullUsage)
    assert isinstance(llm.gate, model_gate.ModelGate)
    assert (await llm.chat(MSGS, role="chat")).text == "好"
    assert (await llm.chat(MSGS, role="memory_writer")).text == "好"


# ---------- 4. clone_for_test 共用门和传输层 ----------
async def test_clone_for_test_shares_gate_and_transport(cfg):
    seen: list[httpx.Request] = []
    llm = LLMClient(cfg, transport=httpx.MockTransport(ok_handler(seen)), sources=FakeSources(), usage=FakeUsage())
    other = cfg.__class__(**{**cfg.__dict__})
    clone = llm.clone_for_test(other)
    assert clone.gate is llm.gate and clone is not llm
    assert isinstance(clone.sources, NullSources) and isinstance(clone.usage, NullUsage)  # 不接来源策略和记账
    assert (await clone.chat(MSGS, role="chat")).text == "好"
    assert len(seen) == 1  # 走的是同一个传输层


# ---------- 5. embeddings / http ----------
async def test_embeddings_and_http_request_shape(cfg):
    seen: list[httpx.Request] = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2]}]})

    llm = LLMClient(cfg, transport=httpx.MockTransport(h))
    prov = cfg.providers[0]
    r = await llm.embeddings(prov, "emb-m", ["甲", "乙"])
    assert r.status_code == 200 and r.json()["data"][0]["embedding"] == [0.1, 0.2]
    q = seen[0]
    assert str(q.url) == "http://relay/v1/embeddings" and q.method == "POST"
    assert q.headers["authorization"] == "Bearer secret"
    assert json.loads(q.content) == {"model": "emb-m", "input": ["甲", "乙"]}
    pool = llm.http(prov)
    assert llm.http(prov) is pool  # 同一个连接池
    g = await pool.get(f"{prov.base_url}/models")
    assert g.status_code == 200 and str(seen[-1].url) == "http://relay/v1/models"
