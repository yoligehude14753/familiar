# 「这台机器的模型同时能处理几个请求」（pam-muse-ref CONCURRENCY.md，用户 11-12 定；11-13 改成按「最佳并发」）：一个数 N 推出模型门名额、闲时档上限、
# 后台件数、分给朋友的合计；没设数时按估出来的最佳并发（显存带宽 ÷ 每路每 token 读的字节 × 目标速度），认不出显卡按 model.own_default（2），
# 不拿后端宣称的并行路数当能耐（model.estimate_from_backend = 0 默认；写 1 是旧口径：认不出显卡取路数的一半、显卡估算不超过路数）；
# 没有上限，建议的「最多」= 最佳 × 2 只给设置页看；出错或变慢自动减半、平稳 10 分钟加回 1；
# 运行时覆盖文件写了 runs.background / share_host 的照写的（线上 background = 4 的临时覆盖要一直生效）。
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web

from pam.model import concurrency, model_gate, model_sources
from pam.base import design
from pam.jobs import run_center
from pam.app import App
from pam.conf.config import PLATFORM, load_config
from pam.model.llm import LLMClient
from pam.model.model_gate import IDLE, USER, ModelGate

REAL_PROBE_PLATFORM = model_sources.ModelSources._probe_platform


@pytest.fixture(autouse=True)
def no_machine_dependence(monkeypatch):
    """启动后读平台组引擎（默认配置里是 127.0.0.1:18792 / 18790）和跑测试的机器有关：默认关掉，专门的用例自己打开。"""
    monkeypatch.setattr(model_sources.ModelSources, "_probe_platform", lambda self: None)


def prov(name="own", **kw):
    return SimpleNamespace(name=name, base_url=kw.pop("base_url", "http://127.0.0.1:9/v1"), user=kw.pop("user", False), sign=kw.pop("sign", None),
                           concurrency=kw.pop("concurrency", None), pref_concurrency=kw.pop("pref", None), auto_concurrency=kw.pop("auto", None),
                           engine_gpus=kw.pop("gpus", None))


# ---------- 名额 N 从哪来 ----------
def test_capacity_prefers_setting_then_best_estimate_then_default(monkeypatch):
    assert model_gate.capacity_source(prov()) == (2, "default")  # 都没有：保守的 2
    # 默认（estimate_from_backend = 0）：引擎宣称开了几路只是事实，不当这台机器同时喂得饱几路 → 一律回落到保守的 2
    assert model_gate.capacity_source(prov(auto=8)) == (2, "default")
    assert model_gate.capacity_source(prov(auto=3)) == (2, "default")
    assert model_gate.capacity_source(prov(auto=40)) == (2, "default")
    assert model_gate.capacity_source(prov(auto=8, concurrency=10)) == (10, "set")  # 他设的（来源的 concurrency）
    assert model_gate.capacity_of(prov(auto=8, concurrency=100)) == 100  # 他设的可以远超建议，不拦
    assert model_gate.capacity_of(prov(auto=8, concurrency=10, pref=6)) == 6  # 平台组那一行设的比 config.toml 优先
    paid = prov(user=True, base_url="https://api.example.com/v1", auto=3, gpus="NVIDIA H100")
    assert model_gate.capacity_of(paid) == 8  # 付费云端不估
    assert model_gate.capacity_of(prov(sign=lambda *a: {}, auto=6)) == 1  # 朋友分享不估
    # 回到旧口径（信后端宣称的并行路数）：开关留着，行为可复现
    real = design.policy("runs").get
    monkeypatch.setattr(model_gate, "pol", lambda k, d: 1 if k == "estimate_from_backend" else real(f"model.{k}", d))
    assert model_gate.capacity_source(prov(auto=8)) == (4, "engine")  # 认不出显卡、引擎开了 8 路：最佳取一半
    assert model_gate.capacity_source(prov(auto=3)) == (1, "engine")
    assert model_gate.capacity_source(prov(auto=40)) == (20, "engine")  # 不封顶


def test_best_concurrency_from_gpu_bandwidth_calibrated_on_daheng(monkeypatch):
    """daheng：单卡 RTX 5090 D（1792 GB/s），Strata --parallel 8 → 最佳 1792 ÷ (5.6 × 80) = 4，建议最多 8。"""
    daheng = prov(auto=8, gpus="NVIDIA GeForce RTX 5090 D")
    assert model_gate.gpu_bandwidth("NVIDIA GeForce RTX 5090 D") == 1792
    assert model_gate.best_estimate(daheng) == (4, "gpu")
    s = model_gate.suggestion(daheng)
    assert (s["best"], s["max"], s["basis"]) == (4, 8, "gpu")
    assert "建议同时处理 4 个，最多 8 个" in s["hint"] and "显卡" in s["hint"]
    # heyi：两张 5090 按层切开，带宽不叠加（gpu_extra_gain = 0）→ 也是 4（实测 4 路每路 66–80 tok/s）
    assert model_gate.best_estimate(prov(auto=8, gpus="NVIDIA GeForce RTX 5090 + NVIDIA GeForce RTX 5090 D")) == (4, "gpu")
    # 带宽更高的卡估得更多，不封顶；也不再被引擎开的路数夹住（默认不信那个数：路数只是事实）
    assert model_gate.best_estimate(prov(gpus="NVIDIA H200")) == (10, "gpu")  # 4800 ÷ 448
    assert model_gate.best_estimate(prov(auto=6, gpus="NVIDIA H200")) == (10, "gpu")
    assert model_gate.best_estimate(prov(auto=8, gpus="NVIDIA GeForce RTX 3080")) == (1, "gpu")  # 至少 1
    # 认不出的卡：不拿引擎路数当能耐（None → 上层按 own_default）；runs.toml 可以补带宽
    assert model_gate.best_estimate(prov(auto=8, gpus="Some Future GPU")) is None
    # 旧口径（estimate_from_backend = 1）：路数封顶、认不出显卡按一半估
    real = design.policy("runs").get
    monkeypatch.setattr(model_gate, "pol", lambda k, d: 1 if k == "estimate_from_backend" else real(f"model.{k}", d))
    assert model_gate.best_estimate(prov(auto=6, gpus="NVIDIA H200")) == (6, "gpu")
    assert model_gate.best_estimate(prov(auto=8, gpus="Some Future GPU")) == (4, "engine")


def test_estimate_parameters_are_tunable(monkeypatch):
    vals = {"gpu_bw_gbps": {"Future GPU": 4480}, "target_tok_s": 40, "max_factor": 3}
    monkeypatch.setattr(model_gate, "pol", lambda k, d: vals.get(k, d))
    p = prov(gpus="Some Future GPU X")
    assert model_gate.best_estimate(p) == (20, "gpu")  # 4480 ÷ (5.6 × 40)
    assert model_gate.suggestion(p)["max"] == 60
    s = model_gate.suggestion(prov())
    assert (s["best"], s["max"], s["basis"]) == (2, 6, "default") and "保守" in s["hint"]


# ---------- 一个数推出三件事 ----------
class FakeCfg:
    sources: list = []

    def __init__(self, provs):
        self.provs = provs

    def model_for(self, role):
        return "m"

    def providers_for(self, m):
        return self.provs


class FakeApp:
    def __init__(self, cfg):
        self.cfg = cfg


@pytest.fixture
def design_dir(tmp_path):
    saved = dict(design._state)
    design.configure(tmp_path / "design")
    yield tmp_path / "design"
    design._state.clear()
    design._state.update(saved)


def override(dd: Path, text: str) -> None:
    f = dd / "policies" / "runs.toml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)


@pytest.mark.parametrize("n, bg, friends", [(1, 1, 0), (2, 2, 1), (3, 3, 1), (4, 4, 2), (10, 10, 5), (16, 16, 8)])
def test_one_number_drives_background_and_friends(design_dir, n, bg, friends):
    app = FakeApp(FakeCfg([prov(concurrency=n)]))
    assert concurrency.background(app) == bg and concurrency.friends(app) == friends
    concurrency.attach(app)
    assert run_center.limit("runs.background", 3) == bg


def test_runtime_override_wins_over_derived(design_dir):
    """线上 daheng 的临时覆盖 background = 4：设成多少都照覆盖；share_host 同理。删掉覆盖就回到推出的数。"""
    app = FakeApp(FakeCfg([prov(concurrency=10)]))
    concurrency.attach(app)
    override(design_dir, "[runs]\nbackground = 4\n")
    assert run_center.limit("runs.background", 3) == 4 and concurrency.background(app) is None
    assert concurrency.friends(app) == 5  # 只覆盖了 background
    override(design_dir, "[runs]\nbackground = 4\nshare_host = 2\n")
    assert concurrency.friends(app) is None and run_center.limit("runs.share_host", 3) == 2
    (design_dir / "policies" / "runs.toml").unlink()
    assert run_center.limit("runs.background", 3) == 10


def test_no_own_backend_keeps_runs_toml_defaults(design_dir):
    paid = prov(user=True, base_url="https://api.example.com/v1")
    app = FakeApp(FakeCfg([paid]))
    concurrency.attach(app)
    assert concurrency.background(app) is None and concurrency.friends(app) is None
    assert run_center.limit("runs.background", 3) == 3


def test_goals_have_no_count_limit():
    """能开几个目标不设上限：runs.toml 里没有目标个数这一项，同时推进几个只由后台件数和排队管。"""
    pol = design.policy("runs")
    assert not any("goal" in k for k in (pol.data.get("runs") or {}))


# ---------- 自动降档 ----------
def gate_at(t: list[float]) -> ModelGate:
    g = ModelGate()
    g.clock = lambda: t[0]
    return g


def test_error_halves_once_per_burst_and_recovers_one_per_calm_period():
    t = [1000.0]
    g, p = gate_at(t), prov(concurrency=8)
    for _ in range(4):  # 几路同时出错：只减一次
        g.backoff(p, 503)
    ln = g.lane(p)
    ln.inflight += [model_gate.Entry(model_gate.IDLE) for _ in range(8)]  # 一直满负荷：加回要看活跃并发有没有顶到名额（空闲时不加，见 test_active_concurrency）
    assert g.cap(ln) == 4 and g.lane_view(p) == {"set": 8, "now": 4, "why": "error"}
    t[0] += 31
    g.backoff(p, None)  # 过了 30 s 又断开：再减半
    assert g.cap(ln) == 2
    t[0] += 599
    assert g.cap(ln) == 2  # 还没平稳满 10 分钟
    t[0] += 1
    assert g.cap(ln) == 3  # 加回 1 个
    t[0] += 300
    g.backoff(p, 502)  # 又出事：平稳重新算起，30 s 内刚好没减过 → 再减半
    assert g.cap(ln) == 1
    for _ in range(7):
        t[0] += 600
        g.cap(ln)
    assert g.cap(ln) == 8 and g.lane_view(p)["why"] is None  # 回到设定的数，提示消失


def test_client_errors_and_paid_or_shared_backends_do_not_step_down():
    t = [0.0]
    g = gate_at(t)
    own, paid = prov(concurrency=4), prov("paid", user=True, base_url="https://api.example.com/v1", concurrency=4)
    g.backoff(own, 400)
    assert g.cap(g.lane(own)) == 4
    g.backoff(paid, 503)
    assert g.cap(g.lane(paid)) == 4


def test_slowdown_against_solo_speed_halves():
    t = [0.0]
    g, p = gate_at(t), prov(concurrency=4)
    fast, slow = SimpleNamespace(usage={"completion_tokens": 300}), SimpleNamespace(usage={"completion_tokens": 30 * 4})
    for _ in range(3):
        g.observe(p, fast, 1.0, True, gen_s=1.0)  # 一个在途时 300 tok/s
    for _ in range(5):
        g.observe(p, slow, 4.0, False, gen_s=4.0)  # 并发时 30 tok/s
    ln = g.lane(p)
    assert g.cap(ln) == 2 and ln.why == "slow"
    n = len(ln.rates)
    g.observe(p, SimpleNamespace(usage={"completion_tokens": 5}), 10.0, False)  # 太短的不算速度
    assert len(ln.rates) == n


async def test_user_turn_not_limited_by_step_down_and_idle_keeps_one_free():
    t = [0.0]
    g, p = gate_at(t), prov(concurrency=4)
    g.backoff(p, 500)
    g.lane(p).cool_until = 0  # 只看名额
    assert g.cap(g.lane(p)) == 2
    a = await g.acquire(p, IDLE)
    assert not g.idle_room(g.lane(p))  # 名额 2：闲时档最多 1 个
    b = await g.acquire(p, model_gate.DELEGATED)
    u_task = asyncio.create_task(g.acquire(p, USER))
    await asyncio.sleep(0.05)
    assert not u_task.done()  # W2-T3：名额满且无超额放行，当面也排队
    g.release(p, b)
    u = await asyncio.wait_for(u_task, 1)
    for e in (a, u):
        g.release(p, e)


async def test_gate_run_records_speed():
    t = [0.0]
    g, p = gate_at(t), prov(concurrency=2)

    async def call():
        model_gate.first_token()  # 首字到了才开始计解码速度（没首字的调用不记，见 test_gate_user_waiting_top.py）
        t[0] += 2.0
        return SimpleNamespace(usage={"completion_tokens": 200})

    await g.run(p, call, prio=model_gate.DELEGATED)
    ln = g.lane(p)
    assert list(ln.rates) == [100.0] and list(ln.solo) == [100.0]


# ---------- 设置 › 模型：存、读、引擎自报 ----------
class Engine:
    """本机假引擎：chat 正常回；/props、/health 按 kind 回 llama.cpp / Strata / 都没有。"""

    def __init__(self):
        self.kind: dict[str, str] = {}

    async def chat(self, req: web.Request) -> web.Response:
        body = await req.json()
        msg: dict = {"role": "assistant", "content": "42"}
        if body.get("tools"):
            msg = {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "上海"}'}}]}
        elif body.get("response_format"):
            msg["content"] = '{"answer": 42, "unit": "个"}'
        return web.json_response({"model": body["model"], "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 1}})

    async def models(self, req: web.Request) -> web.Response:
        return web.json_response({"data": []})

    async def props(self, req: web.Request) -> web.Response:
        k = self.kind.get(req.match_info["path"])
        if k == "llama":
            return web.json_response({"default_generation_settings": {"n_ctx": 8192}, "total_slots": 8})
        if k == "strata":
            return web.json_response({"total_slots": 8, "default_generation_settings": {}})
        return web.Response(status=404)

    async def health(self, req: web.Request) -> web.Response:
        if self.kind.get(req.match_info["path"]) == "strata":
            return web.json_response({"service": "strata", "loaded": True})
        return web.json_response({"status": "ok"})

    async def status(self, req: web.Request) -> web.Response:
        """Strata /v1/status（daheng 11-13 实读的字段）：--parallel 8，显存只够 6 路时 serving = 6。"""
        if self.kind.get(req.match_info["path"]) == "strata":
            return web.json_response({"service": "strata", "concurrency": {"serving": 6, "requested": 8}, "activity": {"in_flight": 0},
                                      "machine": {"gpu": {"name": "NVIDIA GeForce RTX 5090 D", "total_mib": 32607.0}}})
        return web.Response(status=404)


@pytest.fixture
async def engine():
    e = Engine()
    wa = web.Application()
    wa.router.add_post("/{path}/v1/chat/completions", e.chat)
    wa.router.add_get("/{path}/v1/models", e.models)
    wa.router.add_get("/{path}/v1/status", e.status)
    wa.router.add_get("/{path}/props", e.props)
    wa.router.add_get("/{path}/health", e.health)
    runner = web.AppRunner(wa)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    e.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    yield e
    await runner.cleanup()


@pytest.fixture
async def mapp(tmp_path, monkeypatch):
    saved = dict(design._state)

    async def rpc_call(self, method, params):
        from pam.entry.rpc import Rpc

        if not hasattr(self, "_test_rpc"):
            self._test_rpc = Rpc(self, background=lambda c: None)
        return await self._test_rpc.call(method, params)

    monkeypatch.setattr(App, "rpc_call", rpc_call, raising=False)
    cfg = load_config(tmp_path / "pam")
    cfg.probe_ttl_s, cfg.max_retries = 0, 0
    a = App(cfg, llm_factory=LLMClient)
    yield a
    await a.llm.aclose()
    await a.close()
    design._state.clear()
    design._state.update(saved)


def row(view: dict, sid: str) -> dict:
    return next(s for s in view["sources"] if s["id"] == sid)


async def add(app, engine, path: str, kind: str | None = None, **kw) -> dict:
    if kind:
        engine.kind[path] = kind
    return await app.rpc_call("models.set", {"preset": "custom", "base_url": f"{engine.url}/{path}/v1", "model": f"m-{path}", **kw})


async def test_engine_report_read_once_on_sync_for_llama_and_strata(mapp, engine):
    r = await add(mapp, engine, "l", "llama")
    c = row(r, r["id"])["concurrency"]
    # llama.cpp 报 8 路、不报显卡：默认不信这个数（estimate_from_backend = 0），按保守的 2
    assert c["auto"] == 8 and c["set"] == 2 and c["value"] is None
    assert (c["best"], c["suggest_max"], c["basis"]) == (2, 4, "default") and "建议同时处理 2 个，最多 4 个" in c["hint"]
    r = await add(mapp, engine, "s", "strata")
    c = row(r, r["id"])["concurrency"]
    # Strata 读 /v1/status concurrency.serving 6 和显卡 RTX 5090 D：1792 ÷ (5.6 × 80) = 4（显卡算出来是多少就是多少）
    assert c["auto"] == 6 and c["set"] == 4 and (c["best"], c["suggest_max"], c["basis"]) == (4, 8, "gpu")
    assert c["max"] >= 8  # 下拉至少列到建议的最多
    r = await add(mapp, engine, "n")
    c = row(r, r["id"])["concurrency"]
    assert c["set"] == 2 and c["basis"] == "default"  # 读不到：2


async def test_platform_backend_engine_report_read_after_start(mapp, engine, monkeypatch):
    """平台组（config.toml 的后端，daheng 本机 Strata 那种）以前从不读引擎自报，一律按 2；现在有事件循环后读一次。"""
    from pam.conf.config import Provider

    monkeypatch.setattr(model_sources.ModelSources, "_probe_platform", REAL_PROBE_PLATFORM)
    engine.kind["plat"] = "strata"
    p = Provider(name="local-strata", base_url=f"{engine.url}/plat/v1")
    mapp.cfg.providers = [x for x in mapp.cfg.providers if x.user] + [p]
    assert model_gate.capacity_of(p) == 2
    mapp.model_sources.sync()
    await asyncio.gather(*mapp.model_sources._plat_tasks)
    assert p.auto_concurrency == 6 and p.engine_gpus == "NVIDIA GeForce RTX 5090 D"
    assert model_gate.capacity_source(p) == (4, "gpu")
    q = Provider(name="local-strata", base_url=p.base_url)  # Config 重载换了对象：从缓存补上，不再发请求
    mapp.cfg.providers = [x for x in mapp.cfg.providers if x.user] + [q]
    mapp.model_sources.sync()
    assert q.auto_concurrency == 6 and q.engine_gpus and not mapp.model_sources._plat_tasks
    v = await mapp.rpc_call("models.list", {})
    c = row(v, PLATFORM)["concurrency"]
    assert c["auto"] == 6 and c["set"] == 4 and c["suggest_max"] == 8
    assert v["concurrency"]["background"] == 4  # 后台跟着有效容量 M（不再 max(3, N+1)）
    assert mapp.compute_share.max_shared_concurrency() == 2  # 分给朋友 最佳 // 2


async def test_setting_saved_on_source_and_kept_when_editing(mapp, engine):
    sid = (await add(mapp, engine, "a", "llama"))["id"]
    v = await mapp.rpc_call("models.prefs.set", {"id": sid, "concurrency": 10})
    c = row(v, sid)["concurrency"]
    assert c["value"] == 10 and c["set"] == 10 and c["now"] == 10
    p = next(x for x in mapp.cfg.providers if x.name.endswith("#" + sid))
    assert model_gate.capacity_of(p) == 10
    assert v["concurrency"]["main"] == sid and v["concurrency"]["background"] == 10  # 这台机器的模型：后台 = M
    v = await mapp.rpc_call("models.set", {"id": sid, "name": "改个名"})
    assert row(v, sid)["concurrency"]["value"] == 10  # 改名、重新保存不丢
    v = await mapp.rpc_call("models.prefs.set", {"id": sid, "concurrency": None})
    assert row(v, sid)["concurrency"]["value"] is None and row(v, sid)["concurrency"]["set"] == 2  # 回到保守的 2（不信引擎宣称的 8 路）
    v = await mapp.rpc_call("models.prefs.set", {"id": sid, "concurrency": 40})
    assert row(v, sid)["concurrency"]["set"] == 40 and row(v, sid)["concurrency"]["max"] >= 40  # 可以远超建议，不拦
    for bad in (0, -1, "3", True):
        with pytest.raises(Exception):
            await mapp.rpc_call("models.prefs.set", {"id": sid, "concurrency": bad})


@pytest.fixture
def platform_app(mapp):
    from pam.conf.config import Provider

    mapp.cfg.providers = [Provider(name="fixture-platform", base_url="http://127.0.0.1:9/v1", models=[mapp.cfg.base_model_for("chat")])]
    mapp.model_sources.sync()
    return mapp


async def test_platform_row_setting_applies_to_platform_providers(platform_app):
    mapp = platform_app
    v = await mapp.rpc_call("models.list", {})
    assert "concurrency" in row(v, PLATFORM)
    v = await mapp.rpc_call("models.prefs.set", {"id": PLATFORM, "concurrency": 3})
    assert row(v, PLATFORM)["concurrency"]["value"] == 3
    assert all(model_gate.capacity_of(p) == 3 for p in mapp.cfg.providers if not p.user)


async def test_step_down_shows_on_row(mapp, engine):
    sid = (await add(mapp, engine, "a"))["id"]
    await mapp.rpc_call("models.prefs.set", {"id": sid, "concurrency": 6})
    p = next(x for x in mapp.cfg.providers if x.name.endswith("#" + sid))
    mapp.llm.gate.backoff(p, 503)
    c = row(await mapp.rpc_call("models.list", {}), sid)["concurrency"]
    assert c["set"] == 6 and c["now"] == 3 and c["why"] == "error"


async def test_runtime_override_background_4_kept_with_setting(mapp, engine):
    """线上那份覆盖（~/.pam/design/policies/runs.toml [runs] background = 4）：设置里调成几，后台都照 4。"""
    override(mapp.cfg.data_dir / "design", "[runs]\nbackground = 4\n")
    sid = (await add(mapp, engine, "a"))["id"]
    for n in (1, 2, 8, 16):
        v = await mapp.rpc_call("models.prefs.set", {"id": sid, "concurrency": n})
        assert v["concurrency"]["background"] == 4 and run_center.limit("runs.background", 3) == 4
        assert v["concurrency"]["fixed"] == {"background": True, "friends": False}


async def test_paid_and_shared_rows_have_no_setting(mapp, engine):
    sid = (await add(mapp, engine, "a"))["id"]
    d = mapp.model_sources._load()
    d["items"][0]["base_url"] = "https://api.example.com/v1"
    mapp.model_sources._save(d)
    v = await mapp.rpc_call("models.list", {})
    assert "concurrency" not in row(v, sid)
    with pytest.raises(Exception):
        await mapp.rpc_call("models.prefs.set", {"id": sid, "concurrency": 4})


# ---------- 分给朋友 ----------
async def test_single_slot_machine_does_not_share(platform_app):
    """分出去的是平台组的模型：那一行设 1 个时不分给朋友，6 个时分 3 个。"""
    mapp = platform_app
    await mapp.rpc_call("models.prefs.set", {"id": PLATFORM, "concurrency": 1})
    assert mapp.compute_share.max_shared_concurrency() == 0
    await mapp.rpc_call("models.prefs.set", {"id": PLATFORM, "concurrency": 6})
    assert mapp.compute_share.max_shared_concurrency() == 3
    assert mapp.compute_share.unlimited_cap() == 3  # 建分享时能选的并发上限同样是一半


async def test_background_and_friends_set_from_settings_write_override_and_keep_other_keys(mapp, engine):
    """设置页把「后台同时做几件事」「最多分给朋友几个」单独定：写进同一份覆盖 runs.toml，手调的其它键保留；null = 改回跟着上面。"""
    import tomllib

    dd = mapp.cfg.data_dir / "design"
    override(dd, "[runs]\nbackground = 4\nshare_host = 3\n\n[model]\nown_default = 2\n")
    sid = (await add(mapp, engine, "a"))["id"]
    await mapp.rpc_call("models.prefs.set", {"id": sid, "concurrency": 6})
    v = await mapp.rpc_call("models.list", {})
    assert v["concurrency"]["background"] == 4 and v["concurrency"]["friends"] == 3
    assert v["concurrency"]["editable"] == {"background": True, "friends": True} and v["concurrency"]["max"] == model_sources.CONC_MAX  # 只是下拉列到几
    v = await mapp.rpc_call("models.prefs.set", {"id": sid, "background": 6, "friends": 2})
    assert v["concurrency"]["background"] == 6 and run_center.limit("runs.background", 3) == 6
    assert v["concurrency"]["friends"] == 2 and mapp.compute_share.max_shared_concurrency() == 2
    f = dd / "policies" / "runs.toml"
    assert tomllib.loads(f.read_text()) == {"runs": {"background": 6, "share_host": 2}, "model": {"own_default": 2}}
    assert tomllib.loads((dd / "policies" / "runs.toml.bak").read_text())["runs"] == {"background": 4, "share_host": 3}
    v = await mapp.rpc_call("models.prefs.set", {"id": sid, "background": None})  # 改回跟着上面：6 → M
    assert v["concurrency"]["background"] == 6 and v["concurrency"]["fixed"]["background"] is False
    v = await mapp.rpc_call("models.prefs.set", {"id": sid, "friends": None})
    from pam.model import concurrency

    cs = mapp.compute_share
    assert v["concurrency"]["friends"] == concurrency.friends(mapp, cs.machine_slots()) == cs.max_shared_concurrency()  # 分出去的模型名额的一半
    assert v["concurrency"]["fixed"] == {"background": False, "friends": False}
    assert tomllib.loads(f.read_text()) == {"model": {"own_default": 2}}
    for k, bad in (("background", 0), ("background", -1), ("friends", 0), ("friends", "3"), ("friends", True)):
        with pytest.raises(Exception):
            await mapp.rpc_call("models.prefs.set", {"id": sid, k: bad})


async def test_friends_from_config_not_editable(mapp, engine):
    sid = (await add(mapp, engine, "a"))["id"]
    mapp.compute_share.shared_cap = 5
    v = await mapp.rpc_call("models.list", {})
    assert v["concurrency"]["editable"]["friends"] is False and v["concurrency"]["friends"] == 5
    with pytest.raises(Exception):
        await mapp.rpc_call("models.prefs.set", {"id": sid, "friends": 2})
