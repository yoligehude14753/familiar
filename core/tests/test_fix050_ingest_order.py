# 0.5.0 修复 09 块 R1「先推进进度、后落盘」：device_data 先记序号再发事件（S18-F5）、TTL 清原件按批记账可重跑（ING-03）、
# 上传收尾先写 .done 再做识别（MED-02）。跑：uv run pytest tests/test_fix050_ingest_order.py
import pytest

import pam.ingest as ingest_mod
from pam.ingest import TTL_PENDING_KV, recognition
from pam.ingest.device_data import DEVICE_DATA
from test_ingest_android import FRAMES, obs, on, publish  # noqa: F401  （on 是夹具）

SRC = "mac.safari_history"


async def test_device_data_crash_between_emit_and_seq(on, monkeypatch):  # noqa: F811
    """发事件时出错（进程停在发事件这一步）：序号已经记下，手机重发整批算重复，hook 不会第二次触发。"""
    real_emit = on.bus.emit
    attempts: list[dict] = []

    def emit_then_crash(name, payload):
        if name == DEVICE_DATA:
            attempts.append(payload)
            raise RuntimeError("crash after store")
        return real_emit(name, payload)

    monkeypatch.setattr(on.bus, "emit", emit_then_crash)
    with pytest.raises(Exception):
        await publish(on, "sms", [FRAMES["sms"]], queue="q1", seqs=[1])
    assert on.db.kv_get("device_data.seq:phone-1:sms") is not None
    monkeypatch.setattr(on.bus, "emit", real_emit)
    again = await publish(on, "sms", [FRAMES["sms"]], queue="q1", seqs=[1])
    assert again == {"accepted": 0, "duplicates": 1, "acked_seq": 1}
    assert len(attempts) == 1 and len(obs(on, "sms")) == 1


def _expiring(app, names):
    app.ingest.register_source(SRC, platform="macos", origin_kind="browser")
    raw = app.ingest.raw_dir(SRC) / "d"
    raw.mkdir()
    for n in names:
        (raw / n).write_text("{}")
    app.ingest.put_observations(SRC, [{"kind": "visit", "text": n, "raw_ref": f"raw:{SRC}/d/{n}"} for n in names])
    with app.db.write() as c:
        c.execute("UPDATE observations SET ttl_until=1, summarized_at=1")
    return raw


def test_ttl_interrupted_no_orphan(app, monkeypatch):
    """叫停在第 1 批之后：这一批的原件已删、下一批原件还被引用着；接着跑完，全部清掉，没有库里没人引用的孤儿文件。"""
    raw = _expiring(app, ["a.json", "b.json", "c.json"])
    real_pol = ingest_mod.pol
    monkeypatch.setattr(ingest_mod, "pol", lambda k, d: 1 if k == "ttl.batch" else 0 if k == "ttl.pause_ms" else real_pol(k, d))
    checks = [0]

    def stop_after_first_batch():
        checks[0] += 1
        return checks[0] > 1

    out = app.ingest.purge_expired(stop=stop_after_first_batch)
    assert out["observations"] == 1 and out["raw_files"] == 1
    left = {p.name for p in raw.iterdir()}
    refs = {r["raw_ref"].rsplit("/", 1)[1] for r in app.db.all("SELECT raw_ref FROM observations")}
    assert left == refs and len(left) == 2  # 留下的文件都还有观察引用
    assert app.ingest.purge_expired()["raw_files"] == 2
    assert not any(raw.iterdir()) and app.ingest._ttl_pending() == {"refs": [], "imports": []}


def test_ttl_crash_after_commit_resumes_next_run(app, monkeypatch):
    """删行已提交、删文件前出错（停机）：要清的原件记在账上，下一次 purge_expired 开头补删，不留孤儿。"""
    raw = _expiring(app, ["a.json"])
    real = recognition.drop_refs

    def boom(*a, **k):
        raise OSError("killed")

    monkeypatch.setattr(recognition, "drop_refs", boom)
    with pytest.raises(OSError):
        app.ingest.purge_expired()
    assert app.db.one("SELECT COUNT(*) AS n FROM observations")["n"] == 0 and (raw / "a.json").exists()
    assert app.db.kv_get(TTL_PENDING_KV)
    monkeypatch.setattr(recognition, "drop_refs", real)
    assert app.ingest.purge_expired()["raw_files"] == 1
    assert not (raw / "a.json").exists()


async def test_sources_publish_accepts_login_node_id(app):
    """S18-F1：Windows 壳不单独 node.register，sources.publish 带登录时的 node_id 也算本连接的设备，观察记上 device_id；冒充别的设备仍拒。"""
    from pam.base.rpc_base import RpcError
    from pam.entry.rpc import Rpc

    class WinConn:
        node_ids: set = set()
        who = {"platform": "windows", "node_id": "win-1"}

    app.ingest.register_source("win.fs", platform="windows", origin_kind="file")
    rpc = Rpc(app, background=lambda c: None)
    await rpc.call("sources.publish", {"source": "win.fs", "device_id": "win-1", "items": [{"kind": "file.meta", "text": "方案.docx"}]}, WinConn())
    assert app.db.one("SELECT device_id FROM observations WHERE source='win.fs'")["device_id"] == "win-1"
    with pytest.raises(RpcError) as e:
        await rpc.call("sources.publish", {"source": "win.fs", "device_id": "win-2", "items": [{"kind": "file.meta", "text": "x"}]}, WinConn())
    assert e.value.code == "forbidden"


async def test_put_429_has_retry_after(app, monkeypatch):
    """S07-F1：PUT 满额回 429 带 Retry-After，端上据此原地等待重试。"""
    from aiohttp.test_utils import make_mocked_request
    from pam.entry import files_http
    from pam.ingest.uploads import TooMany

    async def busy(*a, **k):
        raise TooMany(1)

    h = files_http.FilesHttp(app)
    monkeypatch.setattr(app.uploads, "append", busy)
    req = make_mocked_request("PUT", "/v1/uploads/ups_x?offset=0", match_info={"id": "ups_x"}, app=None)
    monkeypatch.setattr(files_http.trust, "bearer", lambda *a, **k: None)
    r = await h.h_upload_chunk(req)
    assert r.status == 429 and r.headers["Retry-After"] == str(files_http.UPLOAD_BUSY_RETRY_S)


async def test_finish_recognize_raises_still_done(app, monkeypatch):
    """识别提交出错：.done 照样写下，续传会话再来（status / 重发最后一块）拿回同一个文件。"""
    u = app.uploads

    def boom(row, digest):
        raise RuntimeError("recognition down")

    monkeypatch.setattr(u, "_recognize", boom)
    b = u.begin("图.png", 3)

    class S:
        def __init__(self):
            self.d = [b"abc"]

        async def read_chunk(self, n):
            return self.d.pop() if self.d else b""

    got = await u.append(b["upload_id"], 0, S())
    assert (u._sess_dir() / f"{b['upload_id']}.done").is_file()
    again = u.status(b["upload_id"])
    assert again["file"]["file_id"] == got["file"]["file_id"] and again["offset"] == 3
    assert (await u.append(b["upload_id"], 3, S()))["file"]["file_id"] == got["file"]["file_id"]
