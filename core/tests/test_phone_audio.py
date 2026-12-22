# 手机录音取回（D14）：phone.audio 工具 → media.list / media.fetch 两个节点命令 → 手机按 media_origins / media_parts 契约
# 分段 POST /v1/ingest/media → 这一头按段名回读 media_text / recognition。
# 测：工具注册与 schema、参数映射与夹值、Core 侧三道闸（源没登记 / 读取关了 / 录音转文字关了）不发到手机、
# 「是否已转写」认两种投递口径（MediaStore id 与 <origin>-p<k>of<n>）、失败码分流（not_found / permission_denied / too_large），
# 以及端到端最小路径：真 HTTP 网关 + 假手机把三段投进 /v1/ingest/media，回读得到三段 queued，再转出一段文字。
# D15（正文回读）：list 每条带 preview、transcript 按段拼正文（段号 / 时长 / 字数都在）、超上限截断并写明总字数、
# pending / empty / not_found 三个态、以及「本地回读不占设备预算、不下发手机」。
# 跑：cd core && uv run --frozen pytest tests/test_phone_audio.py -q
from __future__ import annotations

import hashlib
import inspect
import json
import struct
import time

import aiohttp
import pytest

from conftest import mk
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.ingest import media_text, recognition
from pam.mem import memory_guard
from pam.phone import media_audio
from pam.tools import phone as mt
from pam.voice.stream_asr import StreamASR
from test_gateway import client, login  # noqa: F401  （client 是夹具）
from test_voice_server import RATE, FakeEngine, stage_fake_model

REC = "android.recordings"
ORIGIN = "a101-1a2b3c4d"
PHONE = "phone-audio-1"  # 假手机的 node_id：真机上手机投 /v1/ingest/media 时带的 device_id 就是它（P0 起读路径按这个分设备）


def ctx() -> ToolContext:
    return ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


def pcm(seconds: float, tone: int = 3000) -> bytes:
    """假音频：按 0.1 秒一个「喵」的假引擎认。tone 让每段的字节不同（同一段内容 Core 按 sha256 只转一次，真实分段本来也不同）。"""
    n = int(RATE * seconds)
    return struct.pack(f"<{n}h", *([tone, -tone] * (n // 2) + [tone] * (n % 2)))


def parts_payload(n: int = 3, name: str = ORIGIN, recorded_at: int | None = None) -> dict:
    """一段 640 秒的录音被手机切成 n 段（真机是 MediaTextParts.plan；这里只照它的口径造结果）。"""
    at = recorded_at or int(time.time() * 1000) - 3_600_000
    return {"ok": True, "result": {"items": [
        {"media_id": "101", "name": "会议.m4a", "origin": name, "duration_ms": 640_000, "size": 20_480_000,
         "at": at, "mime": "audio/mp4", "is_recording": True, "parts": n},
        {"media_id": "102", "name": "散步.mp3", "duration_ms": 61_000, "size": 2_048_000, "at": at - 86_400_000, "mime": "audio/mpeg", "is_recording": True},
    ], "total": 2}}


class FakePhone:
    """一台假手机：登记了 media.list / media.fetch，回包由 answers 决定，记下每一次下发。"""

    def __init__(self, app, monkeypatch, answers: dict | None = None):
        self.node = {"node_id": PHONE, "platform": "android", "online": True, "display_name": "我的手机",
                     "commands": [{"name": "media.list", "description": ""}, {"name": "media.fetch", "description": ""}]}
        self.answers = answers or {}
        self.calls: list[tuple] = []
        monkeypatch.setattr(app.nodes, "list", lambda: [self.node])
        monkeypatch.setattr(app.nodes, "invoke", self.invoke)

    async def invoke(self, node_id, command, params, **kw):
        self.calls.append((node_id, command, params))
        answer = self.answers.get(command, {"ok": True, "result": {}})
        out = answer(params) if callable(answer) else answer
        return await out if inspect.isawaitable(out) else out  # 假手机也可以异步（端到端那条要真发 HTTP）


@pytest.fixture
def rec(app):
    """录音源登记过、读取开着；Core 的「录音和视频转成文字」也开着。"""
    app.modules.set("phone", True)
    app.modules.set("ingest", True)
    if app.ingest.get_source(REC) is None:
        app.ingest.register_source(REC, platform="android", origin_kind="device", permission="granted")
    media_text.set_on(app, True)
    return app


def tool(app):
    t = app.tools.get(mt.TOOL_NAMES["audio"])
    assert t is not None
    return t


# ---------- 注册与 schema ----------
def test_registered_with_two_actions(rec):
    t = tool(rec)
    assert t.name == "phone.audio" and t.location == "node"
    assert t.parameters["properties"]["action"]["enum"] == ["list", "fetch", "transcript"]
    assert t.audiences == mt.AUDIENCES
    assert "media_ids" in t.parameters["properties"] and t.parameters["required"] == ["action"]
    assert {"media_id", "origin", "from_part", "max_chars"} <= set(t.parameters["properties"])


# ---------- 参数映射 ----------
async def test_list_maps_params_and_marks_transcribed(rec, monkeypatch):
    fake = FakePhone(rec, monkeypatch, {"media.list": parts_payload()})
    out = await tool(rec).handler(rec, ctx(), {"action": "list", "max": 500, "until_ms": 1000})
    assert fake.calls == [("phone-audio-1", "media.list", {"until_ms": 1000, "max": media_audio.MAX_LIST, "include_music": False})]
    items = out["result"]["items"]
    assert [i["media_id"] for i in items] == ["101", "102"] and out["result"]["total"] == 2
    assert items[0]["transcribed"] is False and items[0]["delivered_parts"] == 0


async def test_list_sees_both_delivery_shapes(rec, monkeypatch):
    """节律那条路用 MediaStore id 当 name；取回这条路按 <origin>-p<k>of<n>。两种都要认成「已转写」。"""
    FakePhone(rec, monkeypatch, {"media.list": parts_payload()})
    media_text.save(rec, REC, "101", {"kind": "audio", "name": "会议.m4a", "observed_at": time.time() * 1000, "duration_ms": 640_000, "fresh": False}, pcm(0.3),
                    device_id=PHONE)
    out = await tool(rec).handler(rec, ctx(), {"action": "list"})
    assert out["result"]["items"][0]["transcribed"] is False  # 只投了、还没转完 → 不算转过
    assert out["result"]["items"][0]["status"] == recognition.QUEUED

    names = [f"{ORIGIN}-p{n:03d}of003" for n in (1, 2, 3)]
    for name in names:
        media_text.save(rec, REC, name, {"kind": "audio", "name": "会议.m4a", "observed_at": time.time() * 1000, "duration_ms": 300_000, "fresh": False,
                                         "origin": {"id": ORIGIN, "content_ver": "1", "dur_ms": 640_000},
                                         "part": {"no": names.index(name) + 1, "total": 3}}, pcm(0.3), device_id=PHONE)
    out = await tool(rec).handler(rec, ctx(), {"action": "list", "include_music": True})
    first = out["result"]["items"][0]
    # 1 条按 id（就是第 1 段）+ 3 段按 origin：同一段内容按（段号, 分片号）只算一段，所以是 3 不是 4（D15 起去重，正文不会重复一半）
    assert first["delivered_parts"] == 3 and first["status"] == recognition.QUEUED


async def test_fetch_parses_ids_and_clamps_seconds(rec, monkeypatch):
    fake = FakePhone(rec, monkeypatch, {"media.fetch": {"ok": True, "result": {"fetch_id": "f1", "status": "running", "files": []}}})
    out = await tool(rec).handler(rec, ctx(), {"action": "fetch", "media_ids": "101，102, 103", "max_seconds": 99_999})
    assert fake.calls == [("phone-audio-1", "media.fetch", {"media_ids": ["101", "102", "103"], "max_seconds": media_audio.MAX_SECONDS_CAP})]
    assert out["result"]["fetch_id"] == "f1" and out["result"]["media_text"]["on"] is True


async def test_fetch_needs_ids(rec, monkeypatch):
    fake = FakePhone(rec, monkeypatch)
    out = await tool(rec).handler(rec, ctx(), {"action": "fetch"})
    assert "media_ids" in out["error"] and fake.calls == []


# ---------- Core 侧的闸：关着时不发到手机，也不假装同步 ----------
async def test_media_text_off_refuses_before_dialing(rec, monkeypatch):
    fake = FakePhone(rec, monkeypatch)
    media_text.set_on(rec, False)
    for action in ("list", "fetch"):
        out = await tool(rec).handler(rec, ctx(), {"action": action, "media_ids": ["101"]})
        assert out["ok"] is False and out["error"]["code"] == "read_disabled" and out["error"]["message"]
    assert fake.calls == []


async def test_source_off_or_unregistered_refuses(rec, monkeypatch):
    fake = FakePhone(rec, monkeypatch)
    rec.ingest.set_switches(REC, read_enabled=False)
    out = await tool(rec).handler(rec, ctx(), {"action": "list"})
    assert out["error"]["code"] == "source_off" and fake.calls == []
    with rec.db.write() as c:  # 手机从没登记过这个源
        c.execute("DELETE FROM ingest_sources WHERE source=?", (REC,))
    out = await tool(rec).handler(rec, ctx(), {"action": "list"})
    assert out["error"]["code"] == "source_off" and "没登记" in out["error"]["message"]


# ---------- 失败码分流：哪个 code 说哪句话，别混成「失败了」 ----------
@pytest.mark.parametrize("code,needle", [("not_found", "找不到"), ("permission_denied", "权限"), ("too_large", "300 秒")])
async def test_failure_codes_keep_their_meaning(rec, monkeypatch, code, needle):
    FakePhone(rec, monkeypatch, {"media.fetch": {"ok": False, "error": {"code": code}}})
    out = await tool(rec).handler(rec, ctx(), {"action": "fetch", "media_ids": ["101"]})
    assert out["ok"] is False and out["error"]["code"] == code and needle in out["error"]["message"]


# ---------- 端到端最小路径：真 HTTP 入口 + 假手机分段投递 + 按段回读 ----------
async def test_list_fetch_ingest_readback_end_to_end(client, rec, monkeypatch):  # noqa: F811
    tok = (await login(client, rec, node_id="phone-audio-1", platform="android"))["access_token"]
    posted: list[str] = []

    async def fetch(params):
        """手机这一头：按 max_seconds 切段，逐段 POST /v1/ingest/media（name = <origin>-p<k>of<n>，meta 带 origin / part）。"""
        names = [f"{ORIGIN}-p{n:03d}of003" for n in (1, 2, 3)]
        for i, name in enumerate(names):
            form = aiohttp.FormData()
            form.add_field("meta", json.dumps({"kind": "audio", "name": "会议.m4a", "observed_at": time.time() * 1000, "duration_ms": 640_000,
                                               "fresh": False, "origin": {"id": ORIGIN, "content_ver": "1", "dur_ms": 640_000},
                                               "part": {"no": i + 1, "total": 3, "start_ms": i * 300_000, "end_ms": min((i + 1) * 300_000, 640_000)}}),
                           content_type="application/json")
            form.add_field("audio", pcm(0.3, 3000 + i * 100), filename="audio.pcm", content_type="application/octet-stream")
            r = await client.post(f"/v1/ingest/media?source={REC}&name={name}&device_id=phone-audio-1", data=form,
                                  headers={"Authorization": f"Bearer {tok}"})
            assert r.status == 200, await r.text()
            posted.append(name)
        return {"ok": True, "result": {"fetch_id": "f-1", "status": "running", "files": [
            {"media_id": "101", "name": "会议.m4a", "size": 20_480_000, "duration_ms": 640_000,
             "parts": [{"name": n, "no": i + 1, "total": 3, "start_ms": i * 300_000, "end_ms": min((i + 1) * 300_000, 640_000)}
                       for i, n in enumerate(names)]}]}}

    fake = FakePhone(rec, monkeypatch, {"media.list": parts_payload(), "media.fetch": fetch})

    listed = await tool(rec).handler(rec, ctx(), {"action": "list"})
    [item] = [i for i in listed["result"]["items"] if i["media_id"] == "101"]
    assert item["transcribed"] is False and fake.calls[-1][1] == "media.list"

    out = await tool(rec).handler(rec, ctx(), {"action": "fetch", "media_ids": [item["media_id"]]})
    assert fake.calls[-1] == ("phone-audio-1", "media.fetch", {"media_ids": ["101"], "max_seconds": 300})
    assert len(posted) == 3 and out["result"]["media_text"]["pending"] == 3  # 三段都进了排队
    rb = out["result"]["files"][0]["readback"]
    assert [r["name"] for r in rb] == posted
    assert {r["status"] for r in rb} == {recognition.QUEUED} and all(r["total_s"] is None for r in rb)


async def test_fetched_parts_become_transcript_after_recognition(rec, monkeypatch):
    """取回的每一段都走既有转写路径：转完一段 media_text.status 的 pending 就少一条，清单里那段变成 transcribed。"""
    stage_fake_model(rec.cfg.data_dir)
    rec._stream_asr = mk(rec, StreamASR, engine_factory=FakeEngine, installed=lambda: True)
    monkeypatch.setattr(memory_guard, "busy_ahead", lambda a: None)
    FakePhone(rec, monkeypatch, {"media.list": parts_payload()})
    media_text.save(rec, REC, f"{ORIGIN}-p001of003", {"kind": "audio", "name": "会议.m4a", "observed_at": time.time() * 1000,
                                                     "duration_ms": 300_000, "fresh": False}, pcm(0.5), device_id=PHONE)
    out = await recognition.run(rec)
    assert out == {"done": 1, "left": 0}
    listed = await tool(rec).handler(rec, ctx(), {"action": "list"})
    first = listed["result"]["items"][0]
    assert first["transcribed"] is True and first["status"] == recognition.DONE and first["chars"] > 0
    assert rec.db.one("SELECT text FROM media_results WHERE status=?", (recognition.DONE,))["text"].startswith("喵")


# ---------- D15：正文回读（list 的 preview + transcript 按段拼）----------
def names_of(origin: str, n: int, style: str = "pad", total: int | None = None) -> list[str]:
    """真机上出现过的三种段名：pad = <origin>-p001of003（老版本补零）、plain = <origin>-p1of3（MediaTextParts.name）、
    tail = <origin>-p1of3.p0001（老版本还带一段内序号尾巴，和段号同值）。
    total 是这场录音一共几段（手机按 max_seconds / 12 段切）：只到了前几段时它比 n 大，比如 48 段只取回 12 段。"""
    t = total or n
    if style == "plain":
        return [f"{origin}-p{k}of{t}" for k in range(1, n + 1)]
    if style == "tail":
        return [f"{origin}-p{k}of{t}.p{k:04d}" for k in range(1, n + 1)]
    return [f"{origin}-p{k:03d}of{t:03d}" for k in range(1, n + 1)]


def seed(app, texts: list[str], origin: str = ORIGIN, done: bool = True, tone0: int = 3000, style: str = "pad",
         total: int | None = None, device_id: str | None = PHONE) -> list[str]:
    """造一段被手机切成 n 段取回的录音：每段落一行 ref（段名见 names_of），done=true 时把它标成转好并写上正文。
    走的是真路径（media_text.save → recognition.submit），所以段名、sha、状态都和真机一致。
    total 给的是这场录音一共几段：手机一条录音一次最多切 12 段，48 段的录音只能先取回前 12 段（texts 给 12 条、total=48）。
    device_id 是投递的那台手机（真机由 /v1/ingest/media?device_id= 带进来，media_refs.device_id 就是它）：跨设备那条用例靠它分开。"""
    n = len(texts)
    all_n = total or n
    names = names_of(origin, n, style, total=all_n)
    for i, name in enumerate(names):
        audio = pcm(0.3, tone0 + i * 100)  # 每段字节不同（同一段内容 Core 按 sha256 只转一次）
        media_text.save(app, REC, name, {"kind": "audio", "name": "会议.m4a", "observed_at": time.time() * 1000,
                                         "duration_ms": all_n * 300_000, "fresh": False,
                                         "origin": {"id": origin, "content_ver": "1", "dur_ms": all_n * 300_000},
                                         "part": {"no": i + 1, "total": all_n}}, audio, device_id=device_id)
        if done:
            with app.db.write() as c:
                c.execute("UPDATE media_results SET status=?, text=?, covered_s=?, total_s=? WHERE sha256=?",
                          (recognition.DONE, texts[i], 300.0, all_n * 300.0, hashlib.sha256(audio).hexdigest()))
    return names


async def test_list_carries_preview(rec, monkeypatch):
    """清单每条带 chars + preview（前 120 字）：模型在 list 这一步就能认出是哪一场，不用先拿整套正文。"""
    seed(rec, ["第一段说的是机房和预算。", "第二段说的是分阶段上线，先小范围再全校，后面服务要跟得上。" * 4, "第三段说的是预算四五十万。"])
    FakePhone(rec, monkeypatch, {"media.list": parts_payload()})
    out = await tool(rec).handler(rec, ctx(), {"action": "list"})
    first = out["result"]["items"][0]
    assert first["transcribed"] is True and first["status"] == recognition.DONE
    assert first["parts_done"] == 3 and first["parts_total"] == 3
    assert first["chars"] == len("第一段说的是机房和预算。") + len("第二段说的是分阶段上线，先小范围再全校，后面服务要跟得上。" * 4) + len("第三段说的是预算四五十万。")
    assert first["preview"].startswith("第一段说的是机房和预算。第二段说的是分阶段上线")
    assert len(first["preview"]) == media_audio.PREVIEW_CHARS and "\n" not in first["preview"]


def tr(app, **kw) -> dict:
    """调一次 transcript（默认问 PHONE 这台；跨设备那条用例显式给别的 device_id），失败就把回包原样报出来。"""
    kw.setdefault("device_id", PHONE)
    out = media_audio.transcript(app, kw)
    assert out.get("ok") is True, out
    return out["result"]


async def test_transcript_joins_parts_in_order(rec):
    """transcript 把各段正文按段号拼起来：段号 / 时长 / 字数都在正文里，顺序按段号不按写入顺序。"""
    seed(rec, ["甲" * 10, "乙" * 20, "丙" * 30])
    r = tr(rec, media_id="101")
    assert r["status"] == "done" and r["done"] == 3 and r["total"] == 3
    assert r["chars"] == 60 and r["given"] == 60 and r["truncated"] is False
    assert [p["no"] for p in r["parts"]] == [1, 2, 3] and [p["chars"] for p in r["parts"]] == [10, 20, 30]
    text = r["text"]
    assert text.index("〔段 1/3 · 300s · 10 字〕") < text.index("甲" * 10) < text.index("〔段 2/3 · 300s · 20 字〕") \
        < text.index("乙" * 20) < text.index("〔段 3/3 · 300s · 30 字〕") < text.index("丙" * 30)
    # origin 和 media_id 指向同一场录音（段名里的 key 是 a101）——两种都认
    assert tr(rec, origin=ORIGIN)["text"] == text


async def test_transcript_truncates_and_says_how_much(rec):
    """超上限只给前 max_chars 字，并在正文末尾写明「共 N 字，只给前 M 字」+ 从第几段接着要。"""
    seed(rec, ["甲" * 150, "乙" * 150])
    r = tr(rec, media_id="101", max_chars=120)
    assert r["truncated"] is True and r["chars"] == 300 and r["given"] == 150  # 只在段边界截断，不切半段
    assert "（已截断：共 300 字，只给前 150 字；要后面的给 from_part=2）" in r["text"]
    assert r["next_from_part"] == 2
    nxt = tr(rec, media_id="101", from_part=r["next_from_part"])
    assert nxt["status"] == "done" and "乙" in nxt["text"] and "甲" not in nxt["text"] and nxt["truncated"] is False
    # 要过了头：不报错，告诉他从 1 开始，正文为空
    over = tr(rec, media_id="101", from_part=9)
    assert over["status"] == "done" and over["text"] == "" and "from_part=9 之后没有段" in over["note"]


async def test_transcript_pending_says_done_over_total(rec):
    """还没转完：status=pending + done/total，别让模型当成「没有这段录音」。"""
    seed(rec, ["甲" * 10, "乙" * 10], done=False)
    r = tr(rec, media_id="101")
    assert r["status"] == "pending" and r["done"] == 0 and r["total"] == 2
    assert r["text"] == "" and "还在转：0/2 段好了" in r["note"]
    assert [p["status"] for p in r["parts"]] == [recognition.QUEUED, recognition.QUEUED]


async def test_transcript_empty_and_not_found(rec):
    """转完了但一个字都没有 → empty；一条行都没有 → not_found（带一句「先 list / fetch」）。"""
    seed(rec, ["", ""])
    r = tr(rec, media_id="101")
    assert r["status"] == "empty" and r["text"] == "" and "一个字都没有" in r["note"]
    gone = media_audio.transcript(rec, {"media_id": "999", "device_id": PHONE})
    assert gone["ok"] is False and gone["error"]["code"] == "not_found" and "list" in gone["error"]["message"]
    bare = media_audio.transcript(rec, {"device_id": PHONE})
    assert bare["ok"] is False and bare["error"]["code"] == "not_found"


async def test_transcript_counts_a_part_once_across_origin_hashes(rec):
    """真机上的形状：同一场录音被取回两遍，origin 哈希变了、段名一个带 .p<k> 尾巴一个不带（都是 5 段）。
    同一段只能算一次 —— 不然 done 会报到 10/5、正文整整翻一倍（D15 跑真机时就是这么暴露的）。"""
    seed(rec, ["甲" * 10, "乙" * 20, "丙" * 30], origin="a101-1a2b3c4d", style="pad")
    seed(rec, ["甲" * 10, "乙" * 20, "丙" * 30], origin="a101-9f8e7d6c", style="plain", tone0=5000)
    r = tr(rec, media_id="101")
    assert r["done"] == 3 and r["total"] == 3 and r["chars"] == 60
    assert r["text"].count("甲" * 10) == 1 and r["text"].count("乙" * 20) == 1
    listed = media_audio.transcribed(rec, "101", device_id=PHONE)
    assert listed["delivered_parts"] == 3 and listed["chars"] == 60  # 清单里也是 3 段、60 字，不是 6 段、120 字


async def test_transcript_is_local_and_free(rec, monkeypatch):
    """transcript 是本地动作：一个字节都不发到手机（假手机一次调用都没收到）；list / fetch 才要下发手机去取。"""
    seed(rec, ["甲" * 10])
    fake = FakePhone(rec, monkeypatch)
    out = await tool(rec).handler(rec, ctx(), {"action": "transcript", "media_id": "101"})
    assert out["result"]["status"] == "done" and fake.calls == []
    assert tr(rec, media_id="101")["status"] == "done"


# ---------- 12 段上限：partial + from_part 续取（48 段只到 12 段时不能说 done）----------
async def test_fetch_passes_from_part_through(rec, monkeypatch):
    """from_part 透传到 media.fetch：48 段的录音先取了前 12 段，接着从第 13 段取剩下的。
    不给时不下发（默认 1），报文与今天逐字节相同——旧版手机不认识这个键。"""
    fake = FakePhone(rec, monkeypatch, {"media.fetch": {"ok": True, "result": {"fetch_id": "f2", "status": "running", "files": []}}})
    await tool(rec).handler(rec, ctx(), {"action": "fetch", "media_ids": "101", "from_part": "13"})
    await tool(rec).handler(rec, ctx(), {"action": "fetch", "media_ids": "101", "from_part": 1})
    first, second = [c[2] for c in fake.calls]
    assert first["from_part"] == 13 and first["media_ids"] == ["101"]
    assert "from_part" not in second  # 1 = 从头，等于没给：不下发
    assert media_audio.fetch_params({"media_ids": ["101"], "from_part": 0}) == {"media_ids": ["101"], "max_seconds": media_audio.DEFAULT_SECONDS}


async def test_transcript_partial_until_all_parts_arrive(rec):
    """48 段的录音只取回前 12 段（手机一条录音一次最多切 12 段）：不能回 done，回 partial + next_from_part=13，
    note 写清「先 fetch 带 from_part=13 取剩下的」；被 max_chars 截断时段号优先（先接着读，再去取剩下的段）。"""
    seed(rec, [f"第{k}段：" + "预算和上线顺序。" * 8 for k in range(1, 13)], total=48)  # 每段 68 字
    r = tr(rec, media_id="101")
    assert r["status"] == "partial" and r["done"] == 12 and r["total"] == 48
    assert r["next_from_part"] == 13 and r["truncated"] is False
    assert r["missing_parts"] == list(range(13, 49))
    assert "只到了 12/48 段" in r["note"] and "from_part=13" in r["note"] and "不要当成整场" in r["note"]
    assert "第1段" in r["text"] and "第12段" in r["text"]
    listed = media_audio.transcribed(rec, "101", device_id=PHONE)  # list 那一步也看得出没取完
    assert listed["parts_done"] == 12 and listed["parts_total"] == 48
    # 又截断又缺段：段号优先（先接着把正文读完，再去 fetch 剩下的段）。每段 68 字、max_chars 最低 200 → 只给到第 2 段
    cut = tr(rec, media_id="101", max_chars=200)
    assert cut["status"] == "partial" and cut["truncated"] is True and cut["next_from_part"] == 3
    assert cut["missing_parts"] == list(range(13, 49)) and "from_part=13" in cut["note"]


async def test_transcript_done_when_every_part_arrived(rec):
    """48 段全到了才 done：missing_parts 空、next_from_part=0、不带 note。"""
    seed(rec, [f"第{k}段。" for k in range(1, 49)])
    r = tr(rec, media_id="101")
    assert r["status"] == "done" and r["done"] == 48 and r["total"] == 48
    assert r["missing_parts"] == [] and r["next_from_part"] == 0 and "note" not in r


# ---------- P0：跨设备同名 media_id 不许串（两台手机都有 MediaStore id=1481）----------
def phone_node(node_id: str, online: bool = True) -> dict:
    """一台安卓手机（media.list / media.fetch 都登记了）：给 device_of 的多机场景用。"""
    return {"node_id": node_id, "platform": "android", "online": online, "display_name": node_id,
            "commands": [{"name": "media.list", "description": ""}, {"name": "media.fetch", "description": ""}]}


async def test_same_media_id_on_two_phones_does_not_mix(rec):
    """两台手机都有 media_id=1481，段名前缀都是 raw:android.recordings/a1481-（只差 origin 哈希）：
    问 A 只回 A 的段、问 B 只回 B 的段；A 只取回第 1 段时是 partial 1/2，不会拿 B 的两段凑成 done 2/2（这就是这次的 P0）。"""
    phone_b = "phone-b"
    seed(rec, ["[[A机]]我的会议：第一段（短）。"], origin="a1481-1a2b3c4d", total=2)
    seed(rec, ["[[B机]]别人的会议：第一段，字数比 A 机多得多，好让 _better 选中它。", "[[B机]]别人的会议：第二段正文。"],
         origin="a1481-9f8e7d6c", tone0=5000, device_id=phone_b)
    a = tr(rec, media_id="1481", device_id=PHONE)
    assert a["device_id"] == PHONE and "[[A机]]" in a["text"] and "[[B机]]" not in a["text"]
    assert a["done"] == 1 and a["total"] == 2 and a["status"] == "partial"
    b = tr(rec, media_id="1481", device_id=phone_b)
    assert b["device_id"] == phone_b and "[[B机]]" in b["text"] and "[[A机]]" not in b["text"]
    assert b["done"] == 2 and b["total"] == 2 and b["status"] == "done"
    # 清单那一步同一套口径：只看本设备的段，不会被对方的正文撑大 chars / parts_done
    assert media_audio.transcribed(rec, "1481", device_id=PHONE)["parts_done"] == 1
    assert media_audio.transcribed(rec, "1481", device_id=phone_b)["parts_done"] == 2
    assert media_audio.transcribed(rec, "1481", device_id=PHONE)["preview"].startswith("[[A机]]")


async def test_transcript_requires_device_when_ambiguous(rec, monkeypatch):
    """不传 device_id 又说不清是哪台（两台安卓都连着）→ device_required（问用户），不再静默按 media_id 取全部。
    只有一台在线时它是确定的，照旧读得出来。"""
    seed(rec, ["甲" * 10])
    monkeypatch.setattr(rec.nodes, "list", lambda: [phone_node(PHONE), phone_node("phone-b")])
    out = media_audio.transcript(rec, {"media_id": "101"})
    assert out["ok"] is False and out["error"]["code"] == "device_required"
    assert "2 台" in out["error"]["message"] and "device_id" in out["error"]["message"]
    assert (await tool(rec).handler(rec, ctx(), {"action": "transcript", "media_id": "101"}))["error"]["code"] == "device_required"
    monkeypatch.setattr(rec.nodes, "list", lambda: [phone_node(PHONE), phone_node("phone-b", online=False)])
    only = media_audio.transcript(rec, {"media_id": "101"})  # 另一台不在线：只可能是这台
    assert only["ok"] is True and only["result"]["device_id"] == PHONE and only["result"]["text"]


async def test_single_phone_without_device_id_keeps_old_behavior(rec, monkeypatch):
    """单设备回归：只配着一台手机、调用时不带 device_id —— 和以前拿到的正文逐字一致（list / transcript 两条路）。"""
    FakePhone(rec, monkeypatch, {"media.list": parts_payload()})
    seed(rec, ["甲" * 10, "乙" * 20])
    via_tool = await tool(rec).handler(rec, ctx(), {"action": "transcript", "media_id": "101"})
    assert via_tool["result"]["device_id"] == PHONE
    assert via_tool["result"]["text"] == tr(rec, media_id="101")["text"]
    assert via_tool["result"]["status"] == "done" and via_tool["result"]["chars"] == 30
    listed = await tool(rec).handler(rec, ctx(), {"action": "list"})
    first = listed["result"]["items"][0]
    assert first["transcribed"] is True and first["parts_done"] == 2 and first["chars"] == 30


async def test_list_reads_back_only_the_phone_it_called(rec, monkeypatch):
    """两台手机都连着、list 不点名：下发按老规则选一台并钉死，回读也只认它 ——
    另一台同名 media_id 转好的段不能把这一条标成 transcribed（否则模型会跳过 fetch、直接读到别人的正文）。"""
    fake = FakePhone(rec, monkeypatch, {"media.list": parts_payload()})
    seed(rec, ["甲" * 10], device_id="phone-b")  # 段是 phone-b 投的
    monkeypatch.setattr(rec.nodes, "list", lambda: [phone_node("phone-audio-2"), phone_node("phone-audio-3")])
    out = await tool(rec).handler(rec, ctx(), {"action": "list"})
    assert fake.calls[0][0] in ("phone-audio-2", "phone-audio-3")  # 钉住被叫的那台
    assert out["result"]["items"][0]["transcribed"] is False and out["result"]["items"][0]["delivered_parts"] == 0
