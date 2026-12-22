# 安卓自带识别模型随 Core 放（voice/asr_dist.py，R3-18）：从本地假托管下小文件（不下真模型）、续传、校验失败不放、换托管、
# 换版本旧文件清掉、已放好的旧命名清单照认、启动和设备连上不触发下载、用到才下（按需触发，不重复起）、失败有原因类别且不打断、
# voice.model 事件、hello_ok 常驻下发清单（urls：Core 自己在前、镜像在后）、server.model 三种状态。
import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from pam.conf import familiar_env
from pam.voice import asr_dist
from pam.voice.asr_dist import ModelFile, ModelSpec, Stager, asr_dir, dist_name, ensure, own_file, staged
from test_gateway import WS
from conftest import TEST_LOCAL_TOKEN, gw_tasks, mk


def spec_of(blobs: dict[str, bytes], version="v1") -> ModelSpec:
    files = tuple(ModelFile(role, f"{role}-up.{'txt' if role == 'tokens' else 'onnx'}", len(b), hashlib.sha256(b).hexdigest()) for role, b in blobs.items())
    return ModelSpec(id="zh-test", version=version, kind="transducer", repo="org/zh-test", files=files)


BLOBS = {"encoder": bytes(range(256)) * 40, "decoder": b"d" * 3000, "joiner": b"j" * 500, "tokens": "你 1\n好 2\n".encode()}


@pytest.fixture
async def host(tmp_path):
    """假托管：<root>/<repo>/<file>，FileResponse 自带 Range；记下每个请求的 Range 头。"""
    root = tmp_path / "host"
    seen: list[tuple[str, str]] = []

    async def h(req):
        seen.append((req.match_info["file"], req.headers.get("Range", "")))
        p = root / req.match_info["repo"] / req.match_info["file"]
        return web.FileResponse(p) if p.is_file() else web.Response(status=404)

    wa = web.Application()
    wa.router.add_get("/m/{repo:.+}/resolve/main/{file}", h)
    srv = TestServer(wa)
    await srv.start_server()

    def put(spec: ModelSpec, blobs: dict[str, bytes]):
        d = root / spec.repo
        d.mkdir(parents=True, exist_ok=True)
        for f in spec.files:
            (d / f.upstream).write_bytes(blobs[f.role])

    srv.put, srv.seen = put, seen
    srv.tpl = f"http://{srv.host}:{srv.port}" + "/m/{repo}/resolve/main/{file}"
    yield srv
    await srv.close()


async def test_downloads_verifies_and_writes_manifest_last(host, tmp_path):
    spec = spec_of(BLOBS)
    host.put(spec, BLOBS)
    assert await ensure(tmp_path, spec, urls=(host.tpl,)) == "done"
    d = asr_dir(tmp_path)
    m = json.loads((d / "zh-test.json").read_text())
    assert m["version"] == "v1" and m["kind"] == "transducer"
    for f in m["files"]:
        assert (d / f["name"]).read_bytes() == BLOBS[f["role"]]
        assert f["name"] == dist_name(spec, next(x for x in spec.files if x.role == f["role"]))
        assert f["sha256"][:8] in f["name"]  # 文件名带内容摘要：换版本时不原地覆盖
    assert staged(d, spec)
    assert not list((d / ".part").iterdir())
    host.seen.clear()
    assert await ensure(tmp_path, spec, urls=(host.tpl,)) == "present"  # 升级 / 重启再核对：已是这一版就不下
    assert host.seen == []


async def test_resumes_partial_download(host, tmp_path):
    spec = spec_of(BLOBS)
    host.put(spec, BLOBS)
    part = asr_dir(tmp_path) / ".part"
    part.mkdir(parents=True)
    enc = next(f for f in spec.files if f.role == "encoder")
    (part / (dist_name(spec, enc) + ".part")).write_bytes(BLOBS["encoder"][:4000])
    assert await ensure(tmp_path, spec, urls=(host.tpl,)) == "done"
    assert ("encoder-up.onnx", "bytes=4000-") in host.seen
    assert (asr_dir(tmp_path) / dist_name(spec, enc)).read_bytes() == BLOBS["encoder"]


async def test_bad_hash_is_not_staged(host, tmp_path):
    spec = spec_of(BLOBS)
    bad = dict(BLOBS, decoder=b"x" * 3000)  # 同样大小、内容不对
    host.put(spec, bad)
    assert await ensure(tmp_path, spec, urls=(host.tpl,)) == "failed"
    d = asr_dir(tmp_path)
    assert not (d / "zh-test.json").exists()  # 没有清单 = 手机看不到这个模型
    assert not list((d / ".part").glob("*decoder*"))


async def test_falls_back_to_next_mirror(host, tmp_path):
    spec = spec_of(BLOBS)
    host.put(spec, BLOBS)
    dead = host.tpl.replace("/m/", "/nope/")
    assert await ensure(tmp_path, spec, urls=(dead, host.tpl)) == "done"


async def test_new_version_replaces_old_files(host, tmp_path):
    v1 = spec_of(BLOBS)
    host.put(v1, BLOBS)
    assert await ensure(tmp_path, v1, urls=(host.tpl,)) == "done"
    d = asr_dir(tmp_path)
    old_names = {p.name for p in d.glob("zh-test-*")}
    blobs2 = dict(BLOBS, encoder=bytes(reversed(range(256))) * 40)
    v2 = spec_of(blobs2, version="v2")
    host.put(v2, blobs2)
    assert await ensure(tmp_path, v2, urls=(host.tpl,)) == "done"
    new_names = {p.name for p in d.glob("zh-test-*")}
    enc_old = dist_name(v1, next(f for f in v1.files if f.role == "encoder"))
    assert enc_old in old_names and enc_old not in new_names  # 旧版本的文件清掉，新文件名不同
    assert staged(d, v2) and not staged(d, v1)


def test_legacy_named_manifest_counts_as_staged(tmp_path):
    """已用 ops/asr_model_stage.sh 放好的（文件名不带摘要）：版本和 sha256 对得上就照认，不重下。"""
    spec = spec_of(BLOBS)
    d = asr_dir(tmp_path)
    d.mkdir(parents=True)
    files = []
    for f in spec.files:
        name = f"zh-test-{f.role}" + (".txt" if f.role == "tokens" else ".onnx")
        (d / name).write_bytes(BLOBS[f.role])
        files.append({"role": f.role, "name": name, "size": f.size, "sha256": f.sha256})
    (d / "zh-test.json").write_text(json.dumps({"id": "zh-test", "version": "v1", "kind": "transducer", "files": files}))
    assert staged(d, spec)
    (d / "zh-test-joiner.onnx").write_bytes(b"short")
    assert not staged(d, spec)  # 文件不全也不算


def test_default_spec_matches_documented_model():
    s = asr_dist.DEFAULT
    assert s.id == "zh-multi-int8" and {f.role for f in s.files} == {"encoder", "decoder", "joiner", "tokens"}
    assert sum(f.size for f in s.files) == 76_321_340  # docs/design/voice-input.md 部署表的总字节
    assert all(len(f.sha256) == 64 for f in s.files)


class FakeGw:
    """记下 Stager 经任务管理器登记起的下载任务（name = asr.model_download），其余照常登记。"""

    def __init__(self, app, monkeypatch):
        self.started = []
        real = app.job_manager.spawn

        def spy(coro, *, name, **kw):
            t = real(coro, name=name, **kw)
            if name == "asr.model_download":
                self.started.append(t)
            return t

        monkeypatch.setattr(app.job_manager, "spawn", spy)


async def test_stager_kick_on_demand(host, app, monkeypatch):
    """用到才下：kick 起后台下载（不等），放好了不再起；模块关着、PAM_ASR_AUTOSTAGE=0 不下。"""
    spec = spec_of(BLOBS)
    host.put(spec, BLOBS)
    monkeypatch.setenv("PAM_ASR_AUTOSTAGE", "1")
    familiar_env.update(app.cfg.data_dir, {"PAM_ASR_MIRRORS": host.tpl})  # 托管地址写在 familiar.env（配置表）
    app.modules.set("voice_input", True)
    gw, st = FakeGw(app, monkeypatch), mk(app, Stager, spec=spec)
    assert not hasattr(st, "on_start") and not hasattr(st, "on_android")  # 启动和设备连上不再触发
    st.kick("听写")
    st.kick("听写")
    assert len(gw.started) == 1 and st.state == "downloading"  # 后台起，kick 本身不等；在下不重复起
    assert st.model_state()["state"] == "downloading"
    assert await gw.started[0] == "done"
    assert staged(asr_dir(app.cfg.data_dir), spec) and st.model_state() == {"state": "ready", "have": sum(f.size for f in spec.files), "size": sum(f.size for f in spec.files)}
    st.kick("听写")
    assert len(gw.started) == 1  # 放好了不再起
    st2 = mk(app, Stager, spec=spec_of(BLOBS, version="v2"))
    app.modules.set("voice_input", False)
    st2.kick("听写")
    assert len(gw.started) == 1  # 模块关着不放
    monkeypatch.setenv("PAM_ASR_AUTOSTAGE", "0")
    app.modules.set("voice_input", True)
    st2.kick("听写")
    assert len(gw.started) == 1  # PAM_ASR_AUTOSTAGE=0：连按需也不下


async def test_download_registered_as_background_task_once_and_cancelled_on_exit(app, monkeypatch):
    """触发下载后任务管理器里有一条后台任务（归属 asr_model）；下载中再触发不起第二条；Core 退出（stop_all）时这条被取消并出账。"""
    monkeypatch.setenv("PAM_ASR_AUTOSTAGE", "1")
    app.modules.set("voice_input", True)
    gate = asyncio.Event()

    async def hang(_d, _s):
        await gate.wait()
        return "done"

    monkeypatch.setattr(asr_dist, "ensure", hang)
    st = mk(app, Stager, spec=spec_of(BLOBS))
    bg = app.job_manager.bg
    st.kick("听写")
    st.kick("听写")
    assert bg.count(asr_dist.OWNER) == 1 and st.state == "downloading"
    [row] = [r for r in bg.status()["tasks"] if r["owner"] == asr_dist.OWNER]
    assert row["name"] == "asr.model_download"
    left = await app.job_manager.stop_all(2.0)
    assert left == [] and bg.count(asr_dist.OWNER) == 0 and st.state == "idle"


async def test_stager_failure_backs_off(app, monkeypatch):
    monkeypatch.setenv("PAM_ASR_AUTOSTAGE", "1")
    app.modules.set("voice_input", True)

    async def fail(_d, _s):
        return "failed"

    monkeypatch.setattr(asr_dist, "ensure", fail)
    gw, st = FakeGw(app, monkeypatch), mk(app, Stager, spec=spec_of(BLOBS))
    st.kick("听写")
    assert await gw.started[0] == "failed"
    assert st.model_state()["state"] == "missing" and st.model_state()["error"] == "error"  # 没带类别的失败也有个说法
    st.kick("听写")
    assert len(gw.started) == 1  # 失败后一小时内不再试
    st.failed_at -= asr_dist.RETRY_AFTER_S + 1
    st.kick("听写")
    assert len(gw.started) == 2


async def test_failure_reason_categories(host, tmp_path):
    spec = spec_of(BLOBS)
    host.put(spec, BLOBS)
    dead = host.tpl.replace("/m/", "/nope/")
    r = await ensure(tmp_path, spec, urls=(dead,))
    assert r == "failed" and r.reason == "http"  # 托管回 404
    r = await ensure(tmp_path, spec, urls=("http://127.0.0.1:9/{repo}/{file}",))
    assert r == "failed" and r.reason == "network"  # 连不上
    bad = dict(BLOBS, decoder=b"x" * 3000)
    host.put(spec, bad)
    r = await ensure(tmp_path, spec, urls=(host.tpl,))
    assert r == "failed" and r.reason == "checksum"
    host.put(spec, BLOBS)
    ok = await ensure(tmp_path, spec, urls=(host.tpl,))
    assert ok == "done" and ok.reason == ""


async def test_stager_failure_does_not_break_core_and_reports_reason(app, monkeypatch, tmp_path):
    """放模型失败（离线 / 写盘出错）：不抛出来，只记日志；voice.server.model 带 error，一小时后再试。"""
    from pam.voice.stream_asr import StreamASR

    monkeypatch.setenv("PAM_ASR_AUTOSTAGE", "1")
    familiar_env.update(app.cfg.data_dir, {"PAM_ASR_MIRRORS": "http://127.0.0.1:9/{repo}/{file}"})
    app.modules.set("voice_input", True)
    monkeypatch.setattr(asr_dist, "TRIES", 1)
    gw, st = FakeGw(app, monkeypatch), mk(app, Stager, spec=spec_of(BLOBS))
    asr = mk(app, StreamASR, installed=lambda: True)
    assert asr.status()["model"]["state"] == "missing" and "error" not in asr.status()["model"]  # 没失败过不带 error
    st.kick("听写")
    assert asr.status()["model"]["state"] == "downloading"
    assert await gw.started[0] == "failed"
    s = asr.status()
    assert s["reason"] == "no_model" and s["available"] is False
    assert s["model"]["state"] == "missing" and s["model"]["error"] == "network"
    # 写盘出错（dist 目录建不出来）：同样不抛，类别 disk
    st.failed_at = 0.0

    async def boom(_d, _s):
        raise PermissionError("read-only")

    monkeypatch.setattr(asr_dist, "ensure", boom)
    st.kick("听写")
    assert await gw.started[1] == "failed" and st.model_state()["error"] == "disk"


async def test_model_events_start_progress_ready_and_failure(host, app, monkeypatch):
    """下载过程中推 voice.model：开始（downloading）、至少一次进度、ready；失败时 missing + error。"""
    spec = spec_of(BLOBS)
    host.put(spec, BLOBS)
    monkeypatch.setenv("PAM_ASR_AUTOSTAGE", "1")
    familiar_env.update(app.cfg.data_dir, {"PAM_ASR_MIRRORS": host.tpl})
    app.modules.set("voice_input", True)
    seen: list[dict] = []
    app.bus.observe(lambda ev: seen.append(dict(ev["payload"])) if ev["event"] == "voice.model" else None)
    real = asr_dist.ensure

    async def slow(d, sp):
        await asyncio.sleep(0.15)  # 让进度节流的定时推送至少走一拍
        return await real(d, sp)

    monkeypatch.setattr(asr_dist, "ensure", slow)
    monkeypatch.setattr("pam.voice.stream_asr.conf", lambda k, d: 0.05 if k == "model_event_interval_s" else d)
    gw, st = FakeGw(app, monkeypatch), mk(app, Stager, spec=spec)
    st.kick("听写")
    assert await gw.started[0] == "done"
    states = [e["state"] for e in seen]
    assert states[0] == "downloading" and states[-1] == "ready" and states.count("downloading") >= 2
    assert seen[-1]["have"] == seen[-1]["size"] == sum(f.size for f in spec.files)
    # 失败
    seen.clear()
    familiar_env.update(app.cfg.data_dir, {"PAM_ASR_MIRRORS": "http://127.0.0.1:9/{repo}/{file}"})
    monkeypatch.setattr(asr_dist, "ensure", real)
    monkeypatch.setattr(asr_dist, "TRIES", 1)
    st2 = mk(app, Stager, spec=spec_of(dict(BLOBS, decoder=b"x" * 3000), version="v2"))
    st2.kick("听写")
    assert await gw.started[1] == "failed"
    assert seen[-1]["state"] == "missing" and seen[-1]["error"] == "network"


def _manifest_of(hello_voice: dict) -> dict:
    [m] = hello_voice["asr_models"]
    return m


async def _hello_voice(app, tmp_path):
    from aiohttp.test_utils import TestClient

    from pam.entry.gateway import Gateway

    gw = Gateway(app, None)
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    try:
        r = await c.post("/v1/auth/login", json={"node_id": "ph1", "platform": "android", "display_name": "手机"},
                         headers={"X-Pam-Local": TEST_LOCAL_TOKEN})
        tok = (await r.json())["access_token"]
        w = WS(await c.ws_connect("/v1/ws"))
        await w.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok, "node_id": "ph1", "platform": "android", "last_seq": 0})
        ok = await w.until(lambda f: f.get("type") in ("hello_ok", "error"))
        return gw, ok["voice"]
    finally:
        for t in list(gw_tasks()):
            t.cancel()
        await c.close()


async def test_hello_ok_manifest_always_sent_with_mirror_urls(app, tmp_path, monkeypatch):
    """Core 没有模型：清单照发，每个文件的 urls 只有镜像；握手不触发下载，没有 asr_digests / partial / model_fetch。"""
    monkeypatch.setenv("PAM_ASR_AUTOSTAGE", "1")  # 开着也不能因为握手去下
    app.modules.set("voice_input", True)
    gw_started = []
    monkeypatch.setattr(asr_dist.Stager, "_run", lambda self, why: gw_started.append(why))
    gw, v = await _hello_voice(app, tmp_path)
    m = _manifest_of(v)
    d = asr_dist.DEFAULT
    assert m["id"] == d.id and m["version"] == d.version and m["kind"] == d.kind and m["size"] == sum(f.size for f in d.files)
    assert [f["role"] for f in m["files"]] == [f.role for f in d.files]
    for f, spec_f in zip(m["files"], d.files):
        assert f["name"] == dist_name(d, spec_f) and f["size"] == spec_f.size and f["sha256"] == spec_f.sha256
        assert f["urls"] == [t.format(repo=d.repo, file=spec_f.upstream) for t in asr_dist.MIRRORS]  # 只有镜像
    assert gw_started == [] and app.job_manager.bg.count(asr_dist.OWNER) == 0  # 握手后不触发下载
    assert "asr_digests" not in v and "partial" not in v["server"] and "model_fetch" not in v["server"]
    assert v["server"]["model"]["state"] == "missing" and v["server"]["model"]["size"] == m["size"]
    assert v["server"]["available"] is False and v["server"]["reason"] in ("no_model", "no_engine")


async def test_hello_ok_core_url_first_when_staged(app, tmp_path):
    app.modules.set("voice_input", True)
    d = asr_dist.DEFAULT
    dist = asr_dir(app.cfg.data_dir)
    dist.mkdir(parents=True)
    files = []
    for f in d.files:
        name = dist_name(d, f)
        with (dist / name).open("wb") as fh:
            fh.truncate(f.size)  # 稀疏文件：只要大小对（staged 不算 sha256）
        files.append({"role": f.role, "name": name, "size": f.size, "sha256": f.sha256})
    (dist / f"{d.id}.json").write_text(json.dumps({"id": d.id, "version": d.version, "kind": d.kind, "files": files}))
    assert staged(dist, d)
    _, v = await _hello_voice(app, tmp_path)
    for f, spec_f in zip(_manifest_of(v)["files"], d.files):
        assert f["urls"][0] == f"/v1/app/asr-models/{dist_name(d, spec_f)}"
        assert f["urls"][1:] == [t.format(repo=d.repo, file=spec_f.upstream) for t in asr_dist.MIRRORS]


async def test_hello_ok_urls_follow_mirror_env(app, tmp_path):
    familiar_env.update(app.cfg.data_dir, {"PAM_ASR_MIRRORS": "https://m1.test/{repo}/{file},https://m2.test/x/{file}"})
    app.modules.set("voice_input", True)
    _, v = await _hello_voice(app, tmp_path)
    d = asr_dist.DEFAULT
    for f, spec_f in zip(_manifest_of(v)["files"], d.files):
        assert f["urls"] == [f"https://m1.test/{d.repo}/{spec_f.upstream}", f"https://m2.test/x/{spec_f.upstream}"]


async def test_hello_ok_voice_input_off_means_empty_and_off(app, tmp_path):
    app.modules.set("voice_input", False)
    _, v = await _hello_voice(app, tmp_path)
    assert v["asr_models"] == [] and v["server"]["reason"] == "off"


async def test_serve_startup_does_not_start_download(app, monkeypatch):
    """装配网关后 Stager 没有任何下载在跑（启动流程里不再有 on_start）。"""
    from pam.entry.gateway import Gateway

    monkeypatch.setenv("PAM_ASR_AUTOSTAGE", "1")
    app.modules.set("voice_input", True)
    Gateway(app, None)
    assert app.job_manager.bg.count(asr_dist.OWNER) == 0


def test_cleanup_only_touches_own_files():
    """清旧文件只认这个模型的文件名：id 以它开头的别的模型、清单、下载中的临时目录都不动。"""
    assert own_file("zh-test", "zh-test-encoder-0123abcd.onnx")
    assert own_file("zh-test", "zh-test-tokens.txt")  # ops 脚本旧命名
    assert not own_file("zh-test", "zh-test-big-encoder-0123abcd.onnx")
    assert not own_file("zh-test", "zh-test.json")
    assert not own_file("zh-t", "zh-test-encoder.onnx")


def test_stage_script_uses_hashed_names_and_drops_stale(tmp_path):
    """ops/asr_model_stage.sh：文件名带摘要、换模型后旧文件清掉、别的模型不动（小文件，不下真模型）。"""
    import subprocess
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / "ops" / "asr_model_stage.sh"
    if not script.is_file():
        pytest.skip("ops/asr_model_stage.sh 私有发布脚本不在开源仓（私有覆盖层注入）")
    src = tmp_path / "m-v1"
    src.mkdir()
    for n, b in {"encoder-x.int8.onnx": b"e", "decoder-x.onnx": b"d", "joiner-x.int8.onnx": b"j", "tokens.txt": b"t 0\n"}.items():
        (src / n).write_bytes(b)
    home = tmp_path / "home"
    other = home / "dist" / "asr" / "zh-test-big-encoder.onnx"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"x")
    subprocess.run(["bash", str(script), str(src), "zh-test", str(home)], check=True, capture_output=True)
    m1 = json.loads((other.parent / "zh-test.json").read_text())
    assert {f["name"] for f in m1["files"]} == {
        f"zh-test-{r}-{hashlib.sha256(b).hexdigest()[:8]}.{'txt' if r == 'tokens' else 'onnx'}"
        for r, b in {"encoder": b"e", "decoder": b"d", "joiner": b"j", "tokens": b"t 0\n"}.items()
    }
    (src / "joiner-x.int8.onnx").write_bytes(b"jj")
    subprocess.run(["bash", str(script), str(src), "zh-test", str(home)], check=True, capture_output=True)
    names = {p.name for p in other.parent.iterdir()}
    m2 = json.loads((other.parent / "zh-test.json").read_text())
    assert names == {f["name"] for f in m2["files"]} | {"zh-test.json", "zh-test-big-encoder.onnx"}
    assert f"zh-test-joiner-{hashlib.sha256(b'j').hexdigest()[:8]}.onnx" not in names


async def test_fetch_writes_chunks_off_event_loop(host, tmp_path, monkeypatch):
    """写盘等待期间，事件循环必须能运行解除等待的协程。"""
    import threading
    import aiohttp

    spec = spec_of({"encoder": b"model-chunk"})
    host.put(spec, {"encoder": b"model-chunk"})
    part = tmp_path / "model.part"
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    real_open = Path.open
    observed = []

    class SlowWriter:
        def __enter__(self):
            self.file = real_open(part, "wb")
            return self

        def write(self, chunk):
            loop.call_soon_threadsafe(started.set)
            observed.append(release.wait(2))
            return self.file.write(chunk)

        def __exit__(self, *args):
            self.file.close()

    def open_file(path, *args, **kw):
        return SlowWriter() if path == part and args == ("wb",) else real_open(path, *args, **kw)

    monkeypatch.setattr(Path, "open", open_file)
    url = host.tpl.format(repo=spec.repo, file=spec.files[0].upstream)
    async with aiohttp.ClientSession() as session:
        task = asyncio.create_task(asr_dist._fetch(session, url, part, spec.files[0].size))
        try:
            await asyncio.wait_for(started.wait(), 5)
            release.set()
            assert await asyncio.wait_for(task, 5)
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
    assert observed and all(observed), "写盘阻塞了事件循环，协程未能解除等待"
    assert part.read_bytes() == b"model-chunk"
