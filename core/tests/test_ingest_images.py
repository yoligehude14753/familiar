# 读图（docs/design/portrait.md §A）：设备传来的截图 / 照片（缩过的 JPEG + 取出的文字）怎么进画像。
# 测：收图与取图接口、敏感图入库即抹掉（验证码 / 付款码 / 证件 / 银行卡 / 密钥 / 成人内容；订单号不误伤）、一张图一次调用且图真的给到模型、
# 模型判敏感整张不记并删图、不是说用户的句子与号码不进、没图没字不调模型、读不了的一张不卡住整个源、条目带得出原图的出处、先截图后照片、进度。假模型。
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import make_mocked_request

from conftest import finish, step_of
from pam.entry.ingest_http import IngestHttp
from pam.ingest import images, recognition, rollup
from pam.mem import memory_guard
from pam.entry.rpc import Rpc
from test_gateway import client, login  # noqa: F401  （client 是夹具）

T0 = 1794300000.0  # 2026-11-10 北京时间下午
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200
SHOT = "android.screenshots"
PIC = "android.pictures"


def meta(name: str = "Screenshot_2026-11-10-21-03-11-123_com.tencent.mm.jpg", typ: str = "screenshot", **kw) -> str:
    m = {"album": "Screenshots", "name": name, "size": "1080x2400", "type": typ, **kw}
    return "\n[meta] " + "; ".join(f"{k}={m[k]}" for k in sorted(m))


def put(core, name: str, text: str, source: str = SHOT, at: float = T0, with_image: bool = True, **kw) -> str:
    """登记源、放图、写一条图片观察，返回观察 id。kw 进 [meta]（app=截自哪个 App、typ=photo …）。"""
    ing = core.ingest
    if not ing.get_source(source):
        ing.register_source(source, platform="android" if source.startswith("android") else "macos", origin_kind="image")
    ref = images.save(ing, source, name, JPEG + name.encode()) if with_image else None  # 每张图内容不同（识别按内容去重）
    ing.put_observations(source, [{"kind": "image", "text": text + meta(**kw), "observed_at": at, "dedup_key": f"image:{name}",
                                   **({"raw_ref": ref} if ref else {})}])
    return core.db.one("SELECT id FROM observations WHERE source=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (source,))["id"]


@pytest.fixture(autouse=True)
def idle(monkeypatch):
    """没人在等的事：闲时的图片识别照常跑。"""
    monkeypatch.setattr(memory_guard, "busy_ahead", lambda a: None)


def by_step(summarize, recognize=lambda messages: finish(text="", caption="", sensitive="none")):
    """假模型：媒体识别那一步（ingest_summarize/media_image）交给 recognize，摘要读图那一步交给 summarize。"""
    def reply(messages, role, tools):
        if step_of(messages) == "ingest_summarize/media_image":
            return recognize(messages)
        return summarize(messages, role, tools)
    return reply


async def read_all(app) -> dict:
    """先把排着的图识别完（统一入口，闲时执行；识别失败的按 recognition.attempts 重试到记成失败），再摘要。"""
    for _ in range(10):
        if not (await recognition.run(app))["left"]:
            break
    app.ingest_summarizer.kicked = True
    return await app.ingest.observations_to_items()


@pytest.fixture
def see(monkeypatch):
    """摘要模型能收图（测试替身不出网，探不到能力）。"""
    async def yes(app, role):
        return True, "测试"

    monkeypatch.setattr(images, "can_see", yes)


# 正反例和 Android 端上的判法（node/ImageSensitive.kt）共用一份，以这里为准
CASES = json.loads((Path(__file__).parent / "data" / "image_sensitive_cases.json").read_text("utf-8"))


@pytest.mark.parametrize("case", CASES["hit"] + CASES["core_only_hit"], ids=lambda c: c["why"])
def test_sensitive_images_are_recognised(case):
    assert images.sensitive(case["text"]) == case["why"]


@pytest.mark.parametrize("text", CASES["quiet"])
def test_ordinary_images_are_not_flagged(text):
    assert images.sensitive(text) is None


async def test_upload_and_fetch_image(client, app):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    url = f"/v1/ingest/image?source={SHOT}&name=88231"
    assert (await client.post(url, data=JPEG)).status == 401
    assert (await client.post(url, data=JPEG, headers=h)).status == 404  # 源没登记
    app.ingest.register_source(SHOT, platform="android", origin_kind="image")
    r = await client.post(url, data=JPEG, headers=h)
    assert r.status == 200 and (await r.json()) == {"raw_ref": f"raw:{SHOT}/88231.jpg"}
    assert (app.ingest.raw_root() / SHOT / "88231.jpg").read_bytes() == JPEG
    assert (await client.post(url, data=b"\x89PNG....", headers=h)).status == 415
    assert (await client.post(f"/v1/ingest/image?source={SHOT}&name=../x", data=JPEG, headers=h)).status == 400
    r = await client.post(url, data=JPEG + b"0" * images.MAX_BYTES, headers=h)
    assert r.status == 413 and (await r.json())["error"]["code"] == "too_large"
    app.ingest.put_observations(SHOT, [{"kind": "image", "text": "周六朝阳公园见" + meta(), "raw_ref": f"raw:{SHOT}/88231.jpg", "dedup_key": "image:88231"}])
    oid = app.db.one("SELECT id FROM observations WHERE source=?", (SHOT,))["id"]
    denied = await client.get(f"/v1/ingest/image/{oid}")
    assert denied.status == 401 and denied.headers["Cache-Control"] == "no-store"
    g = await client.get(f"/v1/ingest/image/{oid}?access_token={tok}")
    assert g.status == 200 and g.headers["Content-Type"] == "image/jpeg" and await g.read() == JPEG
    for method, extra_headers, status in (("HEAD", {}, 200), ("GET", {"If-None-Match": g.headers["ETag"]}, 304),
                                           ("GET", {"Range": "bytes=0-2"}, 206), ("GET", {"Range": "bytes=9999-"}, 416)):
        response = await client.request(method, f"/v1/ingest/image/{oid}", headers={**h, **extra_headers})
        assert response.status == status
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["Referrer-Policy"] == "no-referrer"
    missing = await client.get("/v1/ingest/image/obs_nope", headers=h)
    assert missing.status == 404 and missing.headers["Cache-Control"] == "no-store"
    app.ingest.set_switches(SHOT, read_enabled=False)  # 读取关了：设备收到 409 就停读
    r = await client.post(url, data=JPEG, headers=h)
    assert r.status == 409 and (await r.json())["error"]["code"] == "read_disabled"
    app.ingest.set_switches(SHOT, read_enabled=True)
    app.background.set_paused(True)  # D14：后台总暂停时图片上传也停，设备这一轮不记已读、恢复后接着传
    r = await client.post(f"/v1/ingest/image?source={SHOT}&name=88232", data=JPEG, headers=h)
    assert r.status == 503 and (await r.json())["error"]["code"] == "background_paused"
    assert not (app.ingest.raw_root() / SHOT / "88232.jpg").exists()
    app.background.set_paused(False)
    assert (await client.post(f"/v1/ingest/image?source={SHOT}&name=88232", data=JPEG, headers=h)).status == 200


async def test_original_image_forbids_http_caching(tmp_path, monkeypatch):
    original = tmp_path / "original.jpg"
    original.write_bytes(JPEG)
    monkeypatch.setattr("pam.entry.ingest_http.trust.bearer", lambda request, app: None)
    monkeypatch.setattr(images, "path_of", lambda ingest, observation_id: original)
    request = make_mocked_request("GET", "/v1/ingest/image/obs_fixture", match_info={"id": "obs_fixture"})

    response = await IngestHttp(SimpleNamespace(ingest=object())).h_ingest_image_get(request)

    assert response.status == 200
    assert response.headers["Cache-Control"] == "no-store"


async def test_sensitive_image_is_wiped_on_arrival(app, fake_llm):
    """老客户端没在设备上拦住的验证码截图：入库时文字抹掉、图删掉，之后也不调模型。"""
    oid = put(app, "1", "【某银行】验证码 482913，请勿泄露")
    o = app.db.one("SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE id=?", (oid,))
    assert "482913" not in o["text"] and "type=screenshot" in o["text"] and o["raw_ref"] is None
    assert json.loads(o["entities"]) == [{"type": "image_skip", "value": "otp"}]
    assert not (app.ingest.raw_root() / SHOT / "1.jpg").exists()
    fake_llm.responder = lambda *a: pytest.fail("敏感图不该调模型")
    out = await read_all(app)
    assert out["observations"] == 1 and out["items"] == 0 and out["pending"] == 0


async def test_image_goes_to_model_and_only_user_facts_are_kept(app, fake_llm, see):
    oid = put(app, "2", "王姐\n周六下午 3 点朝阳公园南门见\n好的 到时候见\n我儿子最近住院了", app="com.tencent.mm")
    seen = {}

    def look(messages):
        seen["look"] = messages[1]["content"]
        return finish(text="王姐 周六下午 3 点朝阳公园南门见", caption="微信聊天截图", sensitive="none")

    def reply(messages, role, tools):
        assert step_of(messages) == "ingest_summarize/image"
        seen["system"], seen["user"] = messages[0]["content"], messages[1]["content"]
        return finish(type="chat", sensitive="none", people=["王姐"], when="2026-11-14 周六",
                      rows=[{"text": "2026-11-10 用户和王姐约了周六（11-14）下午 3 点在朝阳公园南门见面，对方电话 13812345678", "about_user": True},
                            {"text": "王姐的儿子最近住院了", "about_user": False},
                            {"text": "用户的银行卡密码是 382915", "about_user": True}])

    fake_llm.responder = by_step(reply, look)
    out = await read_all(app)
    assert out["items"] == 1 and out["pending"] == 0
    # 图只在统一识别那一次给到模型；摘要读的是识别出的字和整图描述
    assert [b["type"] for b in seen["look"]] == ["text", "image_url"] and seen["look"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert isinstance(seen["user"], str)
    assert "手机截图 · 2026-11-10" in seen["system"] and "截自 com.tencent.mm" in seen["system"] and "朝阳公园南门见" in seen["system"] and "整图描述：微信聊天截图" in seen["system"]
    it = app.db.one("SELECT * FROM memory_items")
    assert it["source"] == f"image:{SHOT}" and it["source_ref"] == f"obs:{oid}" and it["kind"] == "image" and it["observed_at"] == T0
    assert "朝阳公园南门" in it["text"] and "13812345678" not in it["text"]  # 号码抹掉；别人的私事、带密码的句子不进
    ents = json.loads(app.db.one("SELECT entities FROM observations WHERE id=?", (oid,))["entities"])
    assert {"type": "image_type", "value": "chat"} in ents and {"type": "person", "value": "王姐"} in ents


async def test_model_flags_sensitive_then_nothing_is_kept(app, fake_llm, see):
    """设备没取出字（一张证件照）：识别时模型看图判了证件 → 不出条目，图删掉。"""
    oid = put(app, "3", "", typ="photo", ocr="none")
    fake_llm.responder = by_step(lambda m, r, t: pytest.fail("识别已判敏感，摘要不该再调模型"), lambda m: finish(text="", caption="", sensitive="id_doc"))
    out = await read_all(app)
    assert out["items"] == 0 and out["pending"] == 0
    o = app.db.one("SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE id=?", (oid,))
    assert o["raw_ref"] is None and json.loads(o["entities"]) == [{"type": "image_skip", "value": "id_doc"}]
    assert not (app.ingest.raw_root() / SHOT / "3.jpg").exists() and images.path_of(app.ingest, oid) is None


async def test_text_only_when_model_cannot_see(app, fake_llm):
    """摘要模型不收图：只凭设备取出的文字读；没字的不调模型，标成没读。"""
    a = put(app, "4", "12306 订单\n11月15日 G87 北京南 → 成都东 08:00 开\n二等座 ¥778", app="com.MobileTicket")
    b = put(app, "5", "", typ="photo", ocr="none", at=T0 - 10)
    # Mac 端没取出字时正文是占位行（观察正文不能空），不是图上的字：也按没字算
    c = put(app, "6", "image raw:android.screenshots/6.jpg 这一行是占位不是取出的文字", typ="photo", ocr="none", at=T0 - 20)
    calls = []

    def reply(messages, role, tools):
        calls.append(messages[1]["content"])
        assert "这次没有附图" in messages[0]["content"]
        return finish(type="trip", sensitive="none", when="2026-11-15", rows=[{"text": "2026-11-10 用户订了 11-15 北京南到成都东的 G87 高铁票", "about_user": True}])

    fake_llm.responder = by_step(reply)
    out = await read_all(app)
    assert out["items"] == 1 and out["pending"] == 0 and len(calls) == 1 and isinstance(calls[0], str)
    for oid in (b, c):
        assert json.loads(app.db.one("SELECT entities FROM observations WHERE id=?", (oid,))["entities"]) == [{"type": "image_skip", "value": "no_vision"}]
    assert images.path_of(app.ingest, a) is not None  # 图留着，画像页能点开


async def test_long_extracted_text_goes_to_the_model_in_full(app, fake_llm):
    """设备取出的文字不再截到 4000 字：整段原文进提示词（放不下所用模型窗口时由预算统一处理）。"""
    long_text = "聊天记录第一行\n" + "这是一段很长的聊天内容。" * 600 + "\n结尾标记：末行还在"
    assert len(long_text) > 4000
    put(app, "7", long_text, app="com.tencent.mm")
    prompts_seen = []

    def reply(messages, role, tools):
        prompts_seen.append("\n".join(str(message["content"]) for message in messages))
        return finish(type="chat", sensitive="none", when="", rows=[{"text": "2026-11-10 用户在微信里聊了很久", "about_user": True}])

    fake_llm.responder = by_step(reply)
    await read_all(app)
    assert len(prompts_seen) == 1 and "结尾标记：末行还在" in prompts_seen[0]


async def test_one_unreadable_image_does_not_block_the_source(app, fake_llm, see):
    bad = put(app, "6", "一张读不了的图，上面有一些认不出来的字")
    good = put(app, "7", "周六朝阳公园见", at=T0 - 5)
    tries = []

    def look(messages):
        import base64

        picture = base64.b64decode(messages[1]["content"][1]["image_url"]["url"].split(",", 1)[1])
        if picture.endswith(b"6"):
            tries.append("look")
            return "我看不懂"  # 识别交不出结构化结果：重试到上限记成失败，摘要只凭设备取出的文字
        return finish(text="周六朝阳公园见", caption="一张记事便签，写着周六去朝阳公园", sensitive="none")

    def reply(messages, role, tools):
        if "一张读不了的图" in messages[0]["content"]:
            return "我看不懂"  # 交不出结构化结果 → StepError
        return finish(type="note", sensitive="none", rows=[{"text": "2026-11-10 用户记了周六去朝阳公园", "about_user": True}] * 2)

    fake_llm.responder = by_step(reply, look)
    out = await read_all(app)
    assert out["items"] == 1 and out["pending"] == 0  # 模型把同一句写了两遍也只记一条
    assert recognition.counts(app, ("image",))["pending"] == 0 and tries
    assert json.loads(app.db.one("SELECT entities FROM observations WHERE id=?", (bad,))["entities"]) == [{"type": "image_skip", "value": "unreadable"}]
    assert app.db.one("SELECT source_ref FROM memory_items")["source_ref"] == f"obs:{good}"


async def test_vision_hiccup_falls_back_to_text(app, fake_llm, see):
    """识别时看图被模型拒了（实测本机图像编码器会短暂掉线）：重试到上限记成失败，摘要只凭取出的文字读，不丢这张图。"""
    from pam.model.llm import LLMError

    oid = put(app, "6b", "12306 订单\n11月15日 G87 北京南 → 成都东", app="com.MobileTicket")
    calls = []

    def look(messages):
        calls.append("look")
        e = LLMError("the image could not be read: the vision encoder stopped")
        e.status = 400
        raise e

    def reply(messages, role, tools):
        calls.append("read")
        assert "这次没有附图" in messages[0]["content"]
        return finish(type="trip", sensitive="none", rows=[{"text": "2026-11-10 用户订了 11-15 北京南到成都东的 G87 高铁票", "about_user": True}])

    fake_llm.responder = by_step(reply, look)
    out = await read_all(app)
    assert out["items"] == 1 and calls[-1] == "read" and "look" in calls
    assert images.path_of(app.ingest, oid) is not None  # 图留着，出处还能点开


async def test_screenshot_taken_during_a_phone_task_is_not_read(app, fake_llm, see):
    """手机任务进行中（含结束后一小段）这台手机上新出现的截图是 Familiar 自己在办事时留下的：不读、不出条目、不进记忆。"""
    from pam.phone import phone_tasks

    phone_tasks.record(app, "prun_img", "phone-1", "ses_x", "chat", "买桶装水", "美团")
    phone_tasks.update(app, "prun_img", status="done")
    with app.db.write() as c:
        c.execute("UPDATE phone_runs SET started_at=?, ended_at=? WHERE run_id=?", (T0 - 60, T0 + 20, "prun_img"))
    a = put(app, "7a", "订单待支付\n景田桶装水 18.9 元 去支付", at=T0)
    b = put(app, "7b", "周六朝阳公园见\n下午三点", at=T0 + 20 + 600)  # 任务结束十分钟后他自己截的
    calls = []

    def reply(messages, role, tools):
        calls.append(messages[1]["content"])
        return finish(type="chat", sensitive="none", rows=[{"text": "2026-11-10 朋友约用户周六下午三点在朝阳公园见面", "about_user": True}])

    fake_llm.responder = by_step(reply)
    out = await read_all(app)
    assert out["items"] == 1 and len(calls) == 1
    mark = lambda i: json.loads(app.db.one("SELECT entities FROM observations WHERE id=?", (i,))["entities"])[0]  # noqa: E731
    assert mark(a) == {"type": "image_skip", "value": "phone_task"}
    assert mark(b) == {"type": "image_type", "value": "chat"}


async def test_long_image_and_own_screenshot(app, fake_llm, see):
    """长图缩完字太小：不给模型看图，只凭取出的文字；截的是 Familiar 自己的界面：不读。"""
    a = put(app, "6c", "和房东王姐的聊天长截图\n下月起房租涨到 6500", size="1220x9800")
    b = put(app, "6d", "Familiar\n今天的简报做好了", app="dev.yoli.pam", at=T0 - 5)
    c = put(app, "6e", "", size="1260x36687", ocr="none", at=T0 - 9)
    calls = []

    def reply(messages, role, tools):
        calls.append(messages[1]["content"])
        return finish(type="chat", sensitive="none", rows=[{"text": "2026-11-10 房东王姐通知用户下月起房租涨到 6500", "about_user": True}])

    fake_llm.responder = by_step(reply)
    out = await read_all(app)
    assert out["items"] == 1 and out["pending"] == 0 and len(calls) == 1 and isinstance(calls[0], str)
    mark = lambda i: json.loads(app.db.one("SELECT entities FROM observations WHERE id=?", (i,))["entities"])[0]  # noqa: E731
    assert mark(b) == {"type": "image_skip", "value": "self"} and mark(c) == {"type": "image_skip", "value": "no_text"}
    assert mark(a) == {"type": "image_type", "value": "chat"}


async def test_saved_pictures_and_feed_screenshots_are_not_the_users_own_story(app, fake_llm, see):
    """存下来的图、内容平台上截的图：提示词里交代「里面的事不是用户的」，产出最多一行。"""
    a = put(app, "6f", "如何评价某某发布\n（表哥）家里出事了\n出什么事了？", app="com.zhihu.android")
    b = put(app, "6g", "兄弟，下个月我要去外地了\n先不一起打球了", source=PIC, typ="photo", at=T0 - 5)
    c = put(app, "6h", "王姐\n周六下午 3 点朝阳公园南门见\n好的 到时候见", app="com.tencent.mm", at=T0 - 9)
    notes = {}

    def reply(messages, role, tools):
        sysmsg = messages[0]["content"]
        key = "feed" if "截自内容平台（com.zhihu.android）" in sysmsg else "saved" if "不是在这台设备上截的屏" in sysmsg else "own"
        notes[key] = notes.get(key, 0) + 1
        return finish(type="chat", sensitive="none", rows=[{"text": f"{key} 第一句", "about_user": True}, {"text": f"{key} 第二句", "about_user": True},
                                                             {"text": "用户拍了一张模糊的照片，具体细节无法辨认", "about_user": True}])

    fake_llm.responder = by_step(reply)
    await read_all(app)
    assert notes == {"feed": 1, "saved": 1, "own": 1}
    n = lambda oid: app.db.one("SELECT COUNT(*) AS n FROM memory_items WHERE source_ref=?", (f"obs:{oid}",))["n"]  # noqa: E731
    assert (n(a), n(b), n(c)) == (1, 1, 2)  # 模型自己都说认不出的那一行不记


async def test_claim_from_image_points_back_to_the_picture(app, fake_llm, see):
    """整条链：截图 → 条目 → 整理成 claim（单一来源，先当假设）→ 记忆页出处带得出原图。"""
    oid = put(app, "8", "12306 订单\n11月15日 G87 北京南 → 成都东", app="com.MobileTicket")

    def reply(messages, role, tools):
        st = step_of(messages)
        if st == "ingest_summarize/image":
            return finish(type="trip", sensitive="none", rows=[{"text": "2026-11-10 用户订了 11-15 北京南到成都东的 G87 高铁票", "about_user": True}])
        if st == "memory/extract_import":
            return finish(claims=[{"kind": "fact", "text": "他订了 11-15 北京南到成都东的 G87 高铁票", "source": "n1", "quote": "订了 11-15 北京南到成都东的 G87 高铁票",
                                   "topic": "成都行程", "confidence": 0.9}])
        if st == "memory/verify_claims":
            return finish(verdicts=[{"index": 0, "verdict": "keep"}])
        if st == "memory/reconcile":  # 写进文件才算记住（没写进去的不列在记忆页）
            return finish(edits=[{"op": "insert_after", "line": 1, "text": "- 订了 11-15 北京南到成都东的 G87 高铁票"}])
        if st == "memory/review":
            return finish(reviews=[{"index": 0, "approve": True}])
        return finish(edits=[], reviews=[])

    fake_llm.responder = by_step(reply)
    assert (await read_all(app))["items"] == 1
    await app.memory.consolidate(trigger="test")
    c = app.db.one("SELECT * FROM memory_claims WHERE origin=?", (f"image:{SHOT}",))
    assert c["hypothesis"] == 1 and c["confidence"] <= 0.6 and c["source_ref"] == f"obs:{oid}" and c["basis"] == "external"
    from pam.mem.memory_files import page_items

    shown = next(x for sec in page_items(app).values() for x in sec if x["claim_id"] == c["claim_id"])
    src = shown["source"]
    assert src["from"] == "手机截图" and src["at"] == int(T0 * 1000)
    assert src["images"] == [{"id": oid, "at": int(T0 * 1000), "type": "trip", "shot": True, "available": True}]
    # 原图过期清掉之后：出处还在，只是点不开
    images.drop(app.ingest, SHOT, f"raw:{SHOT}/8.jpg")
    shown = next(x for sec in page_items(app).values() for x in sec if x["claim_id"] == c["claim_id"])
    assert shown["source"]["images"][0]["available"] is False


async def test_screenshots_before_pictures_in_small_batches(app, fake_llm, see):
    assert images.is_source("android.screenshots") and images.is_source("mac.pictures") and not images.is_source("android.photos")
    order = sorted(["android.pictures", "mac.fs", "android.screenshots", "android.sms", "mac.chrome_history", "mac.pictures", "android.photos"], key=rollup.priority)
    assert order.index("android.sms") < order.index("android.screenshots") < order.index("mac.fs") < order.index("android.photos")
    assert order[-2:] == ["android.pictures", "mac.pictures"] and order.index("mac.chrome_history") < order.index("android.pictures")
    for i in range(30):
        put(app, f"s{i}", f"截图 {i} 周六朝阳公园见", at=T0 - i)
    put(app, "p0", "照片 海边落日 2026", source="android.pictures", typ="photo", at=T0 + 100)
    read = []

    def reply(messages, role, tools):
        read.append("照片" if "手机照片" in messages[0]["content"] else "截图")
        return finish(type="other", sensitive="none", rows=[])

    fake_llm.responder = by_step(reply)
    out = await read_all(app)
    # 一次作业：截图读 3 批 × 8 张（最近的在前），再轮到照片；剩下的截图下次
    assert read.count("截图") == 24 and read.count("照片") == 1 and out["pending"] == 6
    left = [r["text"].split()[1] for r in app.db.all("SELECT text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE summarized_at IS NULL")]
    assert sorted(int(x) for x in left) == list(range(24, 30))
    assert app.ingest_summarizer.peak <= 2  # 读图并发 images.concurrency


async def test_sources_list_shows_reading_progress(app):
    ing = app.ingest
    ing.register_source(SHOT, platform="android", origin_kind="image", permission="granted")
    ing.put_observations(SHOT, [], cursor={"done": "120", "total": "4567", "skipped": "3", "oldest": "1794200000000", "state": "waiting", "wait": "charging", "at": "1794300000000"})
    rpc = Rpc(app, background=lambda c: None)
    row = next(s for s in (await rpc.call("sources.list", {}))["sources"] if s["source"] == SHOT)
    assert row["label"] == "手机截图" and row["origin"] == f"image:{SHOT}"
    assert row["progress"] == {"done": 120, "total": 4567, "skipped": 3, "oldest_at": 1794200000000, "state": "waiting", "wait": "charging"}
    ing.register_source("android.sms", platform="android", origin_kind="message")
    assert next(s for s in (await rpc.call("sources.list", {}))["sources"] if s["source"] == "android.sms")["progress"] is None


@pytest.mark.parametrize("kind,choice,vision,sees,waiting", [
    ("own", "allow", True, True, None),        # 自己的算力：能看图就给图，不问
    ("own", "allow", False, False, None),      # 自己的模型看不了图：只用文字
    ("cloud", "allow", True, True, None),      # 云端能看图：默认放行，不问同意
    ("cloud", "deny", True, False, None),      # 用户关掉了：只用设备取出的文字
    ("cloud", "allow", False, False, None),    # 云端看不了图：只用文字
    ("shared", "allow", True, False, "shared"),  # 朋友的算力：图不发出去，也不占朋友额度
])
async def test_who_reads_the_image_depends_on_whose_compute(app, monkeypatch, kind, choice, vision, sees, waiting):
    from pam.phone import phone_vision
    from pam.ingest.summarize import ROLE

    async def capable(_app, _model):
        return vision, "测试"

    monkeypatch.setattr(images, "compute", lambda _app, _role: kind)
    monkeypatch.setattr(phone_vision, "capable", capable)
    images.set_cloud_choice(app, choice)
    assert (await images.can_see(app, ROLE))[0] is sees
    st = await images.status(app, ROLE)
    assert st == {"compute": kind, "cloud": choice, "vision": None if kind == "shared" else vision, "waiting": waiting}


async def test_shared_compute_defers_image_sources_without_calling_the_model(app, fake_llm, monkeypatch):
    monkeypatch.setattr(images, "compute", lambda _app, _role: "shared")
    oid = put(app, "7", "12306 订单\n11月15日 G87 北京南 → 成都东 08:00 开")
    fake_llm.responder = lambda *a: pytest.fail("朋友的算力上不该读图")
    out = await read_all(app)
    assert out["items"] == 0 and app.db.one("SELECT summarized_at FROM observations WHERE id=?", (oid,))["summarized_at"] is None


async def test_images_set_rpc(app):
    rpc = Rpc(app, background=lambda c: None)
    assert (await rpc.call("sources.list", {}))["images"]["cloud"] == "allow"  # 默认放行，不需要同意
    assert images.cloud_choice(app) == "allow"
    app.db.kv_set(images.KV_CLOUD, "ask")  # 旧版本留下的值也按放行算
    assert images.cloud_choice(app) == "allow"
    assert (await rpc.call("sources.images.set", {"cloud": "deny"}))["images"]["cloud"] == "deny"
    assert images.cloud_choice(app) == "deny"
    with pytest.raises(Exception):
        await rpc.call("sources.images.set", {"cloud": "maybe"})
    with pytest.raises(Exception):
        await rpc.call("sources.images.set", {"cloud": "ask"})


async def test_whose_compute_reads_images_follows_the_whole_chain(app, fake_llm, see, monkeypatch):
    """N-D14-01：按整条后台链判（compute_kind）：首选是朋友的、链里有自己的 = own；平台组在公网地址上也算自己的、不去问云端同意；
    只有用户填的付费 key = cloud；只剩朋友的 = shared。真去读图时带上「不走朋友的来源」。"""
    from types import SimpleNamespace as NS

    from pam.ingest.summarize import ROLE

    platform = NS(sign=None, user=False, base_url="https://models.example.com/v1")
    friend = NS(sign=lambda *a: {}, user=False, base_url="https://relay.example.com/v1")
    key = NS(sign=None, user=True, base_url="https://api.example.com/v1")
    provs = {"src:friend": [friend], "src:mine": [platform], "src:key": [key]}
    monkeypatch.setattr(app.cfg, "providers_for", lambda m: provs.get(m, []))
    for chain, kind, first in ((["src:friend", "src:mine"], "own", "src:mine"), (["src:mine"], "own", "src:mine"),
                               (["src:friend", "src:key"], "cloud", "src:key"), (["src:friend"], "shared", None), ([], "none", None)):
        monkeypatch.setattr(app.cfg, "chain_for", lambda role, _c=chain: list(_c))
        monkeypatch.setattr(app.cfg, "sources", list(chain))
        assert (images.compute(app, ROLE), images.vision_model(app, ROLE)) == (kind, first), chain
    monkeypatch.setattr(app.cfg, "chain_for", lambda role: ["src:friend", "src:mine"])
    put(app, "9", "王姐\n周六下午 3 点朝阳公园南门见", app="com.tencent.mm")
    fake_llm.responder = by_step(lambda *a: finish(type="chat", sensitive="none", people=[], when="", rows=[]))
    await read_all(app)
    reads = [c for c in fake_llm.calls if c["role"] == ROLE]
    assert reads and all(c.get("no_share") is True for c in reads)


def test_same_image_from_a_new_phone_is_not_stored_or_read_again(app, monkeypatch):
    """换手机：图库 id 变了（去重键、原图名都不同），文件名 + 拍摄时间 + 尺寸一样就是同一张——不入库（也就不再读），新传的图删掉。"""
    ing = app.ingest
    ing.register_source(SHOT, platform="android", origin_kind="image")
    name = "Screenshot_2026-11-10-21-03-11-123_com.tencent.mm.jpg"

    def put_from(device_key: str, at: float = T0, text: str = "周六朝阳公园见") -> tuple[int, str]:
        ref = images.save(ing, SHOT, device_key, JPEG)
        n = ing.put_observations(SHOT, [{"kind": "image", "text": text + meta(name=name), "observed_at": at,
                                         "dedup_key": f"image:{device_key}", "raw_ref": ref}])
        return n, ref

    assert put_from("1001")[0] == 1
    n, ref = put_from("55")  # 新手机：同一张图，取出的字也可能差一点
    assert n == 0 and ing._raw_path(ref) is not None and not ing._raw_path(ref).exists()
    assert put_from("1001")[0] == 0 and (ing.raw_root() / SHOT / "1001.jpg").exists()  # 老手机重报：图还被观察引用，不删
    assert put_from("56", at=T0 + 60)[0] == 1  # 拍摄时间不同：另一张
    assert app.db.one("SELECT COUNT(*) n FROM observations WHERE source=?", (SHOT,))["n"] == 2

    # 升级前按设备的键存过的：新版再报同一条（内容键第一次出现）也认得出
    monkeypatch.setattr(images, "content_key", lambda item: None)
    assert put_from("2001", at=T0 + 120)[0] == 1
    monkeypatch.undo()
    assert put_from("2001", at=T0 + 120)[0] == 0
    assert images.content_key({"kind": "image", "observed_at": T0, "text": "x\n[meta] name=a.jpg; type=photo"}) is None  # 没尺寸：照旧按设备的键


def test_dup_image_ref_check_uses_an_index_not_a_table_scan(app):
    """卡顿 2026-11-20：重复上传的图删之前问「还有没有观察引用这个 raw_ref」，没带 kind、raw_ref 又没有通用索引 = 每张图整表扫 observations（线上 2 GB，栈占 43%）。
    抓 by_content 真正发出的那条 SQL，EXPLAIN QUERY PLAN 必须走 ix_observations_image_ref。"""
    ing = app.ingest
    ing.register_source(SHOT, platform="android", origin_kind="image")
    ref = images.save(ing, SHOT, "1001", JPEG)
    ing.put_observations(SHOT, [{"kind": "image", "text": "周六朝阳公园见" + meta(), "observed_at": T0, "dedup_key": "image:1001", "raw_ref": ref}])
    seen: list[tuple[str, tuple]] = []
    real = app.db.one
    app.db.one = lambda sql, args=(): (seen.append((sql, tuple(args))), real(sql, args))[1]  # type: ignore[method-assign]
    ref2 = images.save(ing, SHOT, "55", JPEG)
    out = images.by_content(ing, SHOT, [{"kind": "image", "text": "周六朝阳公园见" + meta(), "observed_at": T0, "dedup_key": "image:55", "raw_ref": ref2}])
    app.db.one = real  # type: ignore[method-assign]
    assert out == []
    refq = [(q, a) for q, a in seen if "raw_ref" in q]
    assert len(refq) == 1
    plan = " ".join(r["detail"] for r in app.db.all("EXPLAIN QUERY PLAN " + refq[0][0], refq[0][1]))
    assert "ix_observations_image_ref" in plan and "SCAN" not in plan, plan


async def test_publish_runs_the_ingest_write_off_the_event_loop(app, monkeypatch):
    """sources.publish 把整段入库（去重查库、写事务、脱敏）放线程里：图片一批几十张在事件循环里同步跑，所有连接的回包 / ping 一起等。"""
    import threading

    class Conn:
        who = {"platform": "android", "node_id": "p1"}
        node_ids = {"p1"}
        platform = "android"

    where: list[int] = []
    real = app.ingest.put_observations

    def spy(*a, **k):
        where.append(threading.get_ident())
        return real(*a, **k)

    monkeypatch.setattr(app.ingest, "put_observations", spy)
    r = Rpc(app, background=lambda c: None)
    app.ingest.register_source(SHOT, platform="android", origin_kind="image")
    out = await r.call("sources.publish", {"source": SHOT, "device_id": "p1", "items": [
        {"kind": "image", "text": "周六朝阳公园见" + meta(), "observed_at": T0 * 1000, "dedup_key": "image:7"}]}, Conn())
    assert out["added"] == 1
    assert where and where[0] != threading.get_ident()


# ---------- 图片进主动：识别出整张图的描述才进触发（不看图上有没有字）----------
def _triggers(app):
    return app.db.all("SELECT * FROM proactive_triggers WHERE kind='material' ORDER BY created_at")


async def test_textless_landscape_enters_proactive_with_vlm_caption(app, fake_llm, see):
    oid = put(app, "p1", "", source=PIC, typ="photo", ocr="none", at=time.time())
    seen = {}

    def look(messages):
        seen["system"] = messages[0]["content"]
        return finish(text="", caption="傍晚的海边，天空橙红，远处有两艘小船，沙滩上有人遛狗", sensitive="none")

    fake_llm.responder = by_step(lambda m, r, t: finish(type="photo", sensitive="none", people=[], when="", rows=[]), look)
    await read_all(app)
    assert "caption" in seen["system"]  # 识别提示词要求写整张图的描述
    ts = _triggers(app)
    assert len(ts) == 1 and ts[0]["origin"] == f"ingest:{PIC}" and ts[0]["refs"] == json.dumps([f"obs:{oid}"])
    assert "傍晚的海边" in ts[0]["detail"] and "[meta]" not in ts[0]["detail"] and "p1" not in ts[0]["detail"]
    # 同一类又来一张：并进同一个还没判的触发
    put(app, "p2", "", source=PIC, typ="photo", ocr="none", size="1080x2401", at=time.time() + 1)
    fake_llm.responder = by_step(lambda m, r, t: finish(type="photo", sensitive="none", rows=[]),
                                 lambda m: finish(text="", caption="桌上一杯拿铁和一本摊开的书", sensitive="none"))
    await read_all(app)
    ts = _triggers(app)
    assert len(ts) == 1 and "新增 2 条" in ts[0]["title"] and "拿铁" in ts[0]["detail"] and "海边" in ts[0]["detail"]


async def test_sensitive_failed_or_waiting_images_do_not_enter_proactive(app, fake_llm, see, monkeypatch):
    # 入库把关：验证码截图不调模型、不进
    put(app, "s1", "【某银行】验证码 482913，请勿泄露")
    # 模型判敏感：就算给了描述也不进
    put(app, "s2", "", typ="photo", ocr="none", at=T0 + 1)
    # 识别失败（交不出结构化结果）：不进
    put(app, "s3", "", typ="photo", ocr="none", at=T0 + 2)

    def look(messages):
        import base64

        picture = base64.b64decode(messages[1]["content"][1]["image_url"]["url"].split(",", 1)[1])
        if picture.endswith(b"s2"):
            return finish(text="", caption="一本护照的内页", sensitive="id_doc")
        return "我看不懂"

    fake_llm.responder = by_step(lambda m, r, t: finish(type="other", sensitive="none", rows=[]), look)
    await read_all(app)
    assert _triggers(app) == []


async def test_images_not_read_while_compute_unavailable_do_not_enter(app, fake_llm, monkeypatch):
    """朋友分享的算力：不读图（既有规则），所以也不进主动，不换付费。"""
    async def shared(app_, role):
        return {"compute": "shared", "cloud": "allow", "vision": None, "waiting": "shared"}

    monkeypatch.setattr(images, "status", shared)
    put(app, "w1", "", typ="photo", ocr="none")
    fake_llm.responder = lambda *a: pytest.fail("朋友的算力上不该读图")
    await read_all(app)
    assert _triggers(app) == []
