# 装完首屏（MVP A3，first_screen.py / home.first_screen）：列出接上了哪些数据来源、各读到多少条；推荐是 policy 里那几条（test_first_screen_ideas.py），
# 不读用户数据、不调模型；数据陆续进来去抖后发 home.updated。旧的「按已读数据拼示例、模型补写」那条路已删（S-02）：返回形状不变，旧端传的参数和线上留着的旧键都不报错。
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta

from pam.chat import first_screen as fs_mod
from pam.entry.rpc import Rpc
from pam.onboarding import state as onboarding

PDD = "您的订单 240611-88231 商家还未发货，已为您催促"


def rpc(app) -> Rpc:
    return Rpc(app, background=asyncio.ensure_future)


async def turn_done(app, sid: str) -> None:
    for _ in range(500):
        if not app.agent.busy(sid):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("回合没跑完")


def events(app, name):
    seen: list[dict] = []
    app.bus.observe(lambda ev: seen.append(ev["payload"]) if ev["event"] == name else None)
    return seen


def seed(app) -> None:
    """一台手机（拼多多未发货、微信消息、明天的日程）+ 一台 Mac（文件），外加一个登记了、还没授权也没读到的源。"""
    ms = int(time.time() * 1000)
    app.ingest_android.store("ph1", "notifications", [
        {"key": "k1", "package": "com.xunmeng.pinduoduo", "app_name": "拼多多", "title": "订单提醒", "text": PDD, "posted_at": ms - 3600_000},
        {"key": "k2", "package": "com.tencent.mm", "app_name": "微信", "title": "张三", "text": "周五的方案你看了吗", "posted_at": ms - 600_000},
        {"key": "k3", "package": "com.android.systemui", "app_name": "系统", "title": "USB 调试已连接", "text": "", "posted_at": ms - 60_000},
    ])
    start = (datetime.now(app.tasks.tz) + timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
    app.ingest_android.store("ph1", "calendar", [{"event_id": "e1", "title": "项目评审", "start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(), "location": "3 楼会议室"}])
    app.ingest.register_source("mac.fs", platform="macos", origin_kind="file", permission="granted")
    app.ingest.put_observations("mac.fs", [{"kind": "file.meta", "text": "~/Documents/季度汇报.pptx", "observed_at": time.time() - 7200}])
    app.ingest.register_source("android.sms", platform="android", origin_kind="message", permission="denied")


async def test_first_screen_lists_sources_and_counts_without_reading_them_into_picks(app, fake_llm):
    """首屏：接上的源（关了读取 / 没授权也没读到的不算）和各自条数，与库里实际条数一致；推荐不引用读到的东西，生成时不调模型。"""
    seed(app)
    onboarding.complete(app)
    app.ingest.register_source("mac.mail", platform="macos", origin_kind="mail", permission="granted")
    app.ingest.set_switches("mac.mail", read_enabled=False)
    out = await rpc(app).call("home.first_screen", {})
    assert fake_llm.calls == []
    got = {s["source"]: s["observations"] for s in out["sources"]}
    assert got == {"android.notifications": 2,  # 系统界面的空通知（USB 调试）入口就丢，不入库
                    "android.calendar": 1, "mac.fs": 1}
    for src, n in got.items():
        assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE source=?", (src,))["n"] == n
    assert out["state"] == "ready" and out["total"] == 4
    assert {s["source"]: s["label"] for s in out["sources"]}["android.notifications"] == "手机通知"
    st = out["starters"]
    # 年报入口是专用 trigger，其余是固定推荐；两种都不引用读到的东西
    assert st and [s["by"] for s in st] == ["trigger", "pick", "pick"]
    assert all(not s["refs"] and not s["sources"] and not s["source_labels"] for s in st)
    assert not any(w in s["text"] for s in st for w in ("拼多多", "张三", "项目评审", "季度汇报"))


async def test_data_trickling_in_refreshes_only_while_first_screen_is_open(app, monkeypatch):
    """回填一批批进来：首屏开着（拉过 home.first_screen）时去抖后发一次 home.updated，条数跟着变；没人看首屏时不发。"""
    real = fs_mod.pol
    monkeypatch.setattr(fs_mod, "pol", lambda k, d: 0.05 if k == "debounce_seconds" else real(k, d))
    onboarding.complete(app)
    upd = events(app, "home.updated")
    app.ingest.register_source("mac.fs", platform="macos", origin_kind="file", permission="granted")
    app.ingest.put_observations("mac.fs", [{"kind": "file.meta", "text": "~/Documents/a.md", "observed_at": time.time()}])
    await asyncio.sleep(0.15)
    assert upd == []
    first = await rpc(app).call("home.first_screen", {})
    assert first["total"] == 1
    for i in range(3):
        app.ingest.put_observations("mac.fs", [{"kind": "file.meta", "text": f"~/Documents/b{i}.md", "observed_at": time.time()}])
    await asyncio.sleep(0.15)
    assert upd == [{"change": "sources"}]
    again = await rpc(app).call("home.first_screen", {})
    assert again["total"] == 4 and [s["text"] for s in again["starters"]] == [s["text"] for s in first["starters"]]


async def test_no_data_still_gets_the_same_picks(app):
    """什么都没接上：no_sources；登记了还在读：reading；ingest 模块关着：方法照常可用。三种情况三条首屏内容不变。"""
    onboarding.complete(app)
    out = await rpc(app).call("home.first_screen", {})
    assert out["state"] == "no_sources" and out["sources"] == [] and out["total"] == 0
    picks = [s["text"] for s in out["starters"]]
    assert len(picks) == 3 and [s["by"] for s in out["starters"]] == ["trigger", "pick", "pick"]
    assert all(not s["refs"] and s["prompt"] == s["text"] for s in out["starters"])
    app.ingest.register_source("android.notifications", platform="android", origin_kind="message", permission="granted")
    out = await rpc(app).call("home.first_screen", {})
    assert out["state"] == "reading" and out["reading"] is True and out["sources"][0]["observations"] == 0
    assert [s["text"] for s in out["starters"]] == picks
    app.modules.set("ingest", False)
    out = await rpc(app).call("home.first_screen", {})
    assert out["state"] == "no_sources" and [s["text"] for s in out["starters"]] == picks


def test_every_device_source_has_a_label():
    """首屏来源行写中文名：手机 / Mac 的每个上报源都要在 LABELS 里（0.3.9.3 线上相册、手机屏幕两行显示成 android.photos / android.screen）。"""
    from pam.ingest.device_data import SOURCES

    missing = sorted(f"android.{s}" for s in SOURCES if f"android.{s}" not in fs_mod.LABELS)
    assert missing == []


async def test_old_clients_and_old_override_keys_still_work(app, fake_llm):
    """S-02 删了数据示例那条路：线上覆盖里留着它的键（data_starters=true、fallback、push_senders…）不报错、不起作用；
    旧端传的 limit 照收；返回里旧端在读的键都在；旧端点推荐时带的 first_screen_id 当普通消息，不给模型塞隐藏输入。"""
    seed(app)
    onboarding.complete(app)
    d = app.cfg.data_dir / "design" / "policies"
    d.mkdir(parents=True, exist_ok=True)
    (d / "ingest.toml").write_text('[first_screen]\ndata_starters = true\nmodel = true\nlimit = 8\nmin = 3\nrefine_min_seconds = 0\nsimilar_max = 0.6\n'
                                   'push_senders = ["服务通知"]\nlast_resort_sources = ["mac.screen"]\nfallback = ["帮我把这周要做的事排个先后"]\n', encoding="utf-8")
    r = rpc(app)
    out = await r.call("home.first_screen", {"limit": 8})
    assert set(out) == {"state", "sources", "total", "reading", "starters", "refining", "updated_at", "doing"}
    assert out["refining"] is False and len(out["starters"]) == 3 and fake_llm.calls == []
    for s in out["starters"]:
        assert set(s) == {"id", "kind", "text", "prompt", "by", "sources", "source_labels", "refs"}
    assert not app.db.all("SELECT 1 FROM workflow_runs WHERE workflow='first_screen'")

    pick = out["starters"][1]  # 普通推荐仍按普通消息处理
    fake_llm.push("好，我来理一理。")
    ack = await r.call("chat.stream", {"text": pick["prompt"], "first_screen_id": pick["id"]})
    await turn_done(app, ack["session_id"])
    hist = (await r.call("chat.history", {"session_id": ack["session_id"]}))["messages"]
    assert [m["text"] for m in hist if m["role"] == "user"] == [pick["prompt"]]
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE meta LIKE '%first_screen_id%'")["n"] == 0
