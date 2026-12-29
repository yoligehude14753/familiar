# 2026-12-14 动态管线收口（WP6）：
# A1 表情解读里的形态标签不再反着说（origin=generated 以前被写死成「图文」）；
# A2 无限流的 fill 期卡不占期刊的「最近写过」去重窗口；A4 「忘掉这个话题」把动态卡连图一起清、并置 deleted=1（不留空白幽灵卡）；
# B6 「更多动态」的 RSS 除 description 外也读 content:encoded 取图（爱范儿这类源只在那里放 <img>）；
# B7 「今日动态」配头图（kind=hero）：优先用搜索后端给的 image，没有就抓来源网页的 og:image，且内网 / 云元数据地址被 SSRF 拦下；
# B8 取图的标签结束只看引号（`alt="a &gt; b"` 里的 `>` 不再把标签截断、整张图丢掉），未闭合的 `<img ` 序列单遍扫描、不再平方级。
from __future__ import annotations

import asyncio
import json
import time
import types

import pytest

from conftest import finish, step_of
from pam.feeds import feed as feed_mod
from pam.feeds.feed import _og_image, _reaction_format
from pam.feeds.feed_stream import _first_img

REAL_HERO_FROM_PAGE = feed_mod._hero_from_page  # conftest 的 autouse 夹具把它换成「离线」，要测真实链路时用它换回来
HOME = "https://example.com/agent-news-1"


# ---------- A1 形态标签 ----------

def test_reaction_format_reads_attachment_then_origin():
    """有图 / 视频就按 attachment 的 kind 说形态；没有才是「纯文」+ origin。以前把 generated 写死成「图文」，模型读到的形态是反的。"""
    assert _reaction_format({"origin": "generated", "attachment": json.dumps({"kind": "image", "src": "https://x/a.jpg"})}) == "图文"
    assert _reaction_format({"origin": "generated", "attachment": json.dumps({"kind": "hero", "src": "https://x/a.jpg"})}) == "图文"
    assert _reaction_format({"origin": "harvest", "attachment": json.dumps({"kind": "video", "bvid": "BV1"})}) == "视频"
    assert _reaction_format({"origin": "gen", "attachment": json.dumps({"kind": "chart", "type": "bar"})}) == "数据图"
    assert _reaction_format({"origin": "generated", "attachment": None}) == "期刊纯文"
    assert _reaction_format({"origin": "harvest", "attachment": None}) == "搜集纯文"
    assert _reaction_format({"origin": "gen", "attachment": None}) == "AI生成"
    assert _reaction_format({"origin": "output", "attachment": None}) == "output"  # 其余 origin 原样，不猜
    assert _reaction_format({"origin": None, "attachment": b""}) == ""  # 坏数据不抛


async def test_reading_prompt_labels_cards_by_shape_not_origin(app, fake_llm):
    app.feed.set_prompt("AI 与互联网公司")
    pid = app.feed.get_prompt("default")["prompt_id"]
    with app.db.write() as c:
        c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,title,trigger,generated_at) VALUES('ed1',?,'morning','2026-10-31','t','x',1)", (pid,))
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,origin,created_at,reaction,reacted_at) "
                  "VALUES('u_j','ed1',?,0,'期刊','一条期刊帖','正文。','[]','generated',1,'👍',2)", (pid,))
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,origin,created_at,reaction,reacted_at,attachment) "
                  "VALUES('u_s','ed1',?,1,'搜集','一条带了视频的搜集帖','正文。','[]','harvest',1,'❤️',2,?)",
                  (pid, json.dumps({"kind": "video", "provider": "bilibili", "bvid": "BV1"})))
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,origin,created_at,reaction,reacted_at) "
                  "VALUES('u_g','ed1',?,2,'解读','一条 AI 生成的纯文帖','正文。','[]','gen',1,'😂',2)", (pid,))
    seen = {}

    def r(messages, role, tools):
        if step_of(messages) == "feed_signal/reaction_read":
            seen["task"] = messages[0]["content"]
            return finish(items=[{"id": u, "meaning": "还行", "signal": "neutral", "target": "card", "strength": 0.2, "receipt": "收到"} for u in ("u_j", "u_s", "u_g")])
        return "好的。"
    fake_llm.responder = r
    await app.feed.read_reactions()
    assert "u_j | 👍 | 期刊纯文 |" in seen["task"]  # 期刊的纯文卡不再被说成「图文」
    assert "u_s | ❤️ | 视频 |" in seen["task"]  # 有视频就按视频说
    assert "u_g | 😂 | AI生成 |" in seen["task"]
    assert "| 图文 |" not in seen["task"]


# ---------- A2 fill 期不占期刊去重窗口 ----------

DUP = "AI 生成的测试代码可能掩盖真实缺陷，覆盖率有误导"


def _responder(titles: list[str]):
    def r(messages, role, tools):
        st = step_of(messages)
        if st == "feed/plan":
            return finish(beats=[{"beat": "AI", "query": "AI 测试 本周"}])
        if st == "feed/write_edition":
            cid = next(t.split("]")[0][1:] for t in messages[0]["content"].split("\n") if t.startswith("[c"))
            return finish(title="晚报", units=[{"beat": "AI", "kicker": "测试", "title": t, "body_md": f"{t} 的正文。", "source_ids": [cid],
                                               "why_did_i_see_this": "你关注测试", "verify_hint": "", "stake_type": "work", "act_by": "", "category": "ai"} for t in titles])
        if st == "feed/judge":
            return finish(reviews=[{"index": i, "grounded": True, "fresh": True, "verdict": "keep", "fix": ""} for i in range(len(titles))])
        return "好的。"
    return r


@pytest.mark.cfg(modules={"feed": True})
async def test_fill_edition_units_do_not_block_journal_dedupe(app, fake_llm):
    """无限流刷过的卡是「更多动态」的事：它出现在最近标题里的话，期刊会因为「写过」而不写（台账 A2）。"""
    pid = app.feed.set_prompt("AI 测试")["prompt_id"]
    with app.db.write() as c:  # 今天的 fill 期 + 一张流卡
        c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,title,trigger,generated_at) VALUES('ed_fill',?,'fill','2026-10-31','t','stream',1)", (pid,))
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,origin,created_at) "
                  "VALUES('u_fill','ed_fill',?,0,'搜集',?,'流里的导语。','[]','harvest',2)", (pid, DUP))
    assert DUP not in app.feed._recent_titles()  # 流卡不进最近标题
    fake_llm.responder = _responder([DUP])
    r = await app.feed.generate(kind="evening")
    assert r["editions"][0]["units"] == 1  # 期刊照样写这条：流里刷过不算写过
    assert app.db.one("SELECT COUNT(*) AS n FROM units WHERE title=?", (DUP,))["n"] == 2
    # 期刊自己写过之后，下一期还是会被去重挡住（口径没变）
    with pytest.raises(feed_mod.FeedUnavailable):
        await app.feed.generate(kind="evening")
    assert app.db.one("SELECT COUNT(*) AS n FROM units WHERE title=?", (DUP,))["n"] == 2


# ---------- A4 遗忘：连图一起清，并置 deleted=1 ----------

def test_forget_blanks_attachment_and_hides_the_card(app):
    """图片也是内容：忘了这个话题，图和 alt 一起清（attachment 留在 text_cols 里）；清空之后那张卡不再出现在动态页，
    否则页面上留一张标题、正文、图全空的幽灵白卡（台账 A4）。"""
    pid = app.feed.set_prompt("AI 与互联网公司")["prompt_id"]
    with app.db.write() as c:
        c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,title,trigger,generated_at) VALUES('ed1',?,'morning','2026-10-31','t','x',1)", (pid,))
        c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,origin,created_at,attachment) "
                  "VALUES('u1','ed1',?,0,'互联网','某大厂再裁员 20%','管理层称是为了 AI 转型。','[]','generated',1,?)",
                  (pid, json.dumps({"kind": "hero", "src": "https://cdn.example.com/裁员.jpg", "alt": "裁员现场"})))
    assert app.feed.show()[0]["units"], "遗忘之前这张卡是看得见的"
    app.forget.execute(["裁员"])
    row = app.db.one("SELECT title, body_md, attachment, deleted FROM units WHERE unit_id='u1'")
    assert row["deleted"] == 1, "清空之后要标成系统收掉，不能留空白幽灵卡"
    assert row["attachment"] is None and "裁员" not in (row["title"] or "")  # 图 / alt 和标题正文一起清
    assert app.feed.show() == [] or all(not e["units"] for e in app.feed.show())


# ---------- A4 的两条后遗症：恢复产物别放回空白幽灵卡；别把用户删的卡降级成可恢复 ----------

def _card(app, title):
    """发一份文件产物 + 把它挂到一条任务消息上（走真实的 presentations / feed_output 事件链）。"""
    app.ws.path("outputs").mkdir(parents=True, exist_ok=True)
    app.ws.path(f"outputs/{title}.md").write_text("# " + title, encoding="utf-8")
    return app.artifacts.publish(f"outputs/{title}.md", "main", title=title)


def _attached(app, card, text="这周的竞品动态整理好了。"):
    app.session_store.main_session_id()
    return app.session_store.post_agent_message("main", f"{text}\n\n{card['embed_token']}", meta={"source": "task", "job_id": "job_a4"})


async def _feed_change(app, card, change):
    """写锁忙时事件延后派发。等当前产物对应的事件到达，再查动态卡。"""
    aid = card["artifact_id"]

    def matches(ev):
        payload = ev["payload"]
        if change == "attached":
            return ev["event"] == "delta.presentation" and payload.get("data", {}).get("artifact_id") == aid
        return ev["event"] == "artifacts.updated" and payload.get("artifact_id") == aid and payload.get("change") == change

    queue = app.bus.subscribe(matches)
    try:
        if change == "attached":
            _attached(app, card)
        elif change == "removed":
            app.artifacts.trash(aid)
        else:
            app.artifacts.restore(aid)
        await queue.get()
    finally:
        app.bus.unsubscribe(queue)


async def test_artifact_restore_does_not_revive_a_card_blanked_by_forget(app):
    """删产物 → 卡 deleted=1 → 「忘掉这个话题」清空文本 → 回收站恢复产物：不能放回一张标题、正文全空的幽灵卡（台账 A4）。
    放回去的话动态页上只剩一张点开也没内容的空白卡，正是这次要消灭的那种。"""
    app.db.kv_set("output.feed_sync", "1")
    card = _card(app, "裁员周报")
    await _feed_change(app, card, "attached")
    uid = app.db.one("SELECT unit_id FROM units WHERE artifact_id=?", (card["artifact_id"],))["unit_id"]
    assert app.db.one("SELECT deleted FROM units WHERE unit_id=?", (uid,))["deleted"] == 0
    await _feed_change(app, card, "removed")
    assert app.db.one("SELECT deleted FROM units WHERE unit_id=?", (uid,))["deleted"] == 1
    app.forget.execute(["裁员周报"])
    row = app.db.one("SELECT title, body_md, attachment, deleted FROM units WHERE unit_id=?", (uid,))
    assert row["deleted"] == 1 and not (row["title"] or "").strip() and not (row["body_md"] or "").strip()
    await _feed_change(app, card, "restored")
    assert app.db.one("SELECT deleted FROM units WHERE unit_id=?", (uid,))["deleted"] == 1, "被遗忘清空的卡不放回"
    assert app.feed.show() == [] or all(not e["units"] for e in app.feed.show())


async def test_forget_keeps_a_user_deleted_card_from_becoming_restorable(app):
    """用户亲手删的卡（deleted=2，语义「不放回」）被遗忘清空时还是 2：改写成 1 之后，恢复产物那条路就会把它放回来。
    原文照样清（隐私口径不变），只有这一列不被降级。"""
    app.db.kv_set("output.feed_sync", "1")
    card = _card(app, "裁员周报")
    await _feed_change(app, card, "attached")
    uid = app.db.one("SELECT unit_id FROM units WHERE artifact_id=?", (card["artifact_id"],))["unit_id"]
    app.feed.delete_unit(uid, by_user=True)
    assert app.db.one("SELECT deleted FROM units WHERE unit_id=?", (uid,))["deleted"] == 2
    app.forget.execute(["裁员周报"])
    row = app.db.one("SELECT title, body_md, deleted FROM units WHERE unit_id=?", (uid,))
    assert row["deleted"] == 2, "用户删的卡不能被降级成「系统收掉」"
    assert not (row["title"] or "").strip() and not (row["body_md"] or "").strip()
    await _feed_change(app, card, "removed")
    await _feed_change(app, card, "restored")
    assert app.db.one("SELECT deleted FROM units WHERE unit_id=?", (uid,))["deleted"] == 2
    assert app.feed.show() == [] or all(not e["units"] for e in app.feed.show())


# ---------- B6 「更多动态」读 content:encoded 取图 ----------

RSS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><title>爱范儿</title>
<item><title>正文里有图的那条</title><link>https://www.ifanr.com/123</link>
<description>一句摘要，图只在 content:encoded 里。</description>
<content:encoded><![CDATA[<p>开头。</p><p><img src="https://cdn.ifanr.com/a.jpg"/></p>]]></content:encoded></item>
<item><title>摘要里就有图的那条</title><link>https://www.ifanr.com/124</link>
<description><![CDATA[<p><img src="//cdn.ifanr.com/b.jpg"/></p><p>摘要。</p>]]></description></item>
<item><title>一条没图的</title><link>https://www.ifanr.com/125</link><description>只有文字。</description></item>
</channel></rss>"""


class _Resp:
    def __init__(self, content: bytes):
        self.content = content

    def raise_for_status(self) -> None:
        return None


class _Client:
    def __init__(self, content: bytes):
        self._content = content

    async def get(self, url, **kw):
        return _Resp(self._content)


async def test_rss_reads_content_encoded_for_image(app):
    items = await app.feed_stream._rss(_Client(RSS_XML.encode()), "爱范儿", "https://www.ifanr.com/feed")
    assert [x["media"] for x in items] == [
        {"kind": "hero", "src": "https://cdn.ifanr.com/a.jpg"},   # 只在 content:encoded 里：照样取到
        {"kind": "hero", "src": "https://cdn.ifanr.com/b.jpg"},   # 摘要里本来就有：不变（相对协议补成 https）
        None,
    ]
    assert items[0]["summary"] == "一句摘要，图只在 content:encoded 里。"  # 短摘要仍按 description 生成，没被正文带跑


def test_first_img_only_takes_an_absolute_renderable_src():
    """图源只收端上能直接画的绝对地址：data: 占位图（几十 KB base64 会落进 units.attachment、进 feed.list 响应）、
    懒加载的 data-src（不是 src）、相对路径（端上必然 404）都跳过，接着看这张标签里别的 src、再下一张图；srcset 里没 src 不硬凑。"""
    assert _first_img('<img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">') is None
    assert _first_img('<img src="data:image/gif;base64,AAAA">', '<p><img src="https://cdn.example.com/b.jpg"/></p>') == "https://cdn.example.com/b.jpg"
    assert _first_img('<img data-src="https://a/lazy.jpg">') is None  # data-src 的尾巴没被当成 src
    assert _first_img('<img data-src="https://a/lazy.jpg" src="https://a/real.jpg">') == "https://a/real.jpg"
    assert _first_img('<img srcset="https://a/1.jpg 1x, https://a/2.jpg 2x">') is None
    assert _first_img('<img src="/rel/a.jpg">') is None and _first_img('<img src="../a.jpg">') is None
    assert _first_img('<img src="blob:https://a/123">') is None
    assert _first_img('<img src="https://cdn.example.com/c.jpg?a=1&amp;b=2">') == "https://cdn.example.com/c.jpg?a=1&b=2"  # &amp; 解码
    assert _first_img('<img src="http://cdn.example.com/a.jpg">') == "https://cdn.example.com/a.jpg"
    assert _first_img('<img src="//cdn.example.com/a.jpg">') == "https://cdn.example.com/a.jpg"
    assert _first_img('<img data-src="data:image/gif;base64,AA" src="https://cdn.example.com/e.jpg">') == "https://cdn.example.com/e.jpg"
    assert _first_img('<img alt="src=x" src="https://cdn.example.com/f.jpg">') == "https://cdn.example.com/f.jpg"  # 别的属性值里写着 src= 也不算
    assert _first_img("<p>只有文字</p>") is None


def test_first_img_survives_gt_inside_an_attribute():
    """标签在哪结束只看引号：`html.unescape` 把 `&gt;` 变回 `>` 之后，属性值里那个 `>` 不能当标签结束。
    以前先切 `<img\\b[^>]*>` 再收 src，这一条会被在属性值里截断，整张图丢掉（返回 None）。"""
    assert _first_img('<img alt="a &gt; b" src="https://x/a.png">') == "https://x/a.png"
    assert _first_img("<img alt='a &gt; b' src='https://x/d.png'>") == "https://x/d.png"  # 单引号一样
    assert _first_img('<img src="https://x/e.png" alt="x > y">') == "https://x/e.png"  # `>` 在后面也一样
    assert _first_img('<img src="data:image/gif;base64,AAA"><img src="https://x/b.png">') == "https://x/b.png"  # 占位图之后那张照取
    assert _first_img('<img data-src="https://x/c.png">') is None  # 这条保持 None：data-src 不是 src
    assert _first_img('<img alt="a > b" data-src="https://x/c.png">') is None
    assert _first_img('<img alt="src=x > y" src="https://x/f.png?a=1&amp;b=2">') == "https://x/f.png?a=1&b=2"  # 引号里的 src= 不算；&amp; 照样解码
    assert _first_img('<img alt="a &gt; b">', '<img src="https://x/g.png">') == "https://x/g.png"  # 这张没 src 就看下一张
    assert _first_img('<img src="https://x/broken.png', '<img src="https://x/ok.png">') == "https://x/ok.png"  # 没闭合的跳过，后面的照找


def test_first_img_unclosed_tags_stay_linear():
    """没闭合的 `<img ` 序列：以前是平方级（实测 4000 → 42 ms、8000 → 232 ms、16000 → 822 ms，每个开头都把剩下的再扫一遍），
    现在指针一次推进一整段（4000 / 8000 / 16000 都是 3~4 ms：扫描上界 32 KiB 一到就停）。
    阈值给得松（0.3 s），只抓数量级，不做会抖的严格比较；16000 这一档是特意留的——旧实现要 0.8 s，换回平方级会被这条抓住。"""
    t0 = time.perf_counter()
    assert _first_img("<img " * 4000) is None
    assert _first_img("<img " * 8000) is None
    assert _first_img("<img " * 16000) is None
    assert time.perf_counter() - t0 < 0.3
    # 扫描有上限（前 32 KiB）：正文远处的图不再陪着整段扫，也就取不到
    assert _first_img("<p>" + "x" * 40000 + '<img src="https://x/late.png">') is None
    assert _first_img("<p>" + "x" * 30000 + '<img src="https://x/ok.png">') == "https://x/ok.png"


# ---------- B7 「今日动态」配头图 ----------

def test_og_image_parses_and_upgrades_to_https():
    page = """<html><head>
      <meta content="https://cdn.example.com/a.jpg" property="og:image">
      <meta name="twitter:image" content="/rel/b.png">
      <meta property="og:image" content="http://cdn.example.com/c.jpg">
    </head></html>"""
    assert _og_image(page, "https://example.com/post/1") == "https://cdn.example.com/a.jpg"
    assert _og_image('<meta name="twitter:image" content="/rel/b.png">', "https://example.com/post/1") == "https://example.com/rel/b.png"
    assert _og_image('<meta property="og:image" content="http://cdn.example.com/c.jpg">', "https://a/") == "https://cdn.example.com/c.jpg"
    assert _og_image("<html><body>没有 meta</body></html>", "https://a/") is None


async def test_journal_card_gets_hero_from_the_search_backend_image(app, fake_llm, monkeypatch):
    """候选自带 image（SearXNG / Brave / Tavily 给的）就用它：不发任何额外请求。"""
    asked = []

    async def hero(url, cfg):
        asked.append(url)
        return "https://page.example.com/never.jpg"
    monkeypatch.setattr(feed_mod, "_hero_from_page", hero)

    async def search(cfg, q, *a, **k):
        return {"query": q, "answer": "", "xposts": [],
                "results": [{"title": "搜索给了图的一条", "url": HOME, "snippet": "摘要。", "published": "2026-10-25", "image": "https://img.example.com/x.jpg"}]}
    monkeypatch.setattr(feed_mod, "web_search", search)
    fake_llm.responder = _responder(["搜索给了图的一条"])
    await app.feed.generate(kind="morning")
    row = app.db.one("SELECT attachment FROM units")
    assert json.loads(row["attachment"]) == {"kind": "hero", "src": "https://img.example.com/x.jpg"}  # 落库（INSERT 里补上了 attachment 列）
    assert asked == []
    unit = app.feed.show()[0]["units"][0]
    assert json.loads(unit["attachment"])["kind"] == "hero"  # 端上拿到的是 attachment（FeedMedia 直接画）


async def test_hero_falls_back_to_og_image_of_the_first_source(app, fake_llm, monkeypatch):
    async def hero(url, cfg):
        assert url == HOME  # 抓的就是这张卡第一个外部来源
        return "https://cdn.example.com/og.jpg"
    monkeypatch.setattr(feed_mod, "_hero_from_page", hero)
    fake_llm.responder = _responder(["没有候选图的一条"])
    await app.feed.generate(kind="morning")
    assert json.loads(app.db.one("SELECT attachment FROM units")["attachment"]) == {"kind": "hero", "src": "https://cdn.example.com/og.jpg"}


async def test_hero_skips_internal_urls_by_ssrf_guard(app, fake_llm, monkeypatch):
    """来源是内网 / 云元数据地址时，走 backend.check_public 的那条路会拦下：没有图，也不发请求（以前这种抓取等于把内网内容读进来）。"""
    monkeypatch.setattr(feed_mod, "_hero_from_page", REAL_HERO_FROM_PAGE)  # 换回真实链路（conftest 默认把它关掉）

    async def search(cfg, q, *a, **k):
        return {"query": q, "answer": "", "xposts": [],
                "results": [{"title": "本地服务上的一条", "url": "http://127.0.0.1:11434/v1/models", "snippet": "内网。", "published": "", "image": None}]}
    monkeypatch.setattr(feed_mod, "web_search", search)
    fake_llm.responder = _responder(["本地服务上的一条"])
    await app.feed.generate(kind="morning")
    assert app.db.one("SELECT attachment FROM units")["attachment"] is None  # 拦下就是没有图，这一期照发
    assert await REAL_HERO_FROM_PAGE("http://169.254.169.254/latest/meta-data/", app.cfg) is None
    assert await REAL_HERO_FROM_PAGE("http://127.0.0.1:8080/x", app.cfg) is None


async def test_hero_failure_is_silent(app, fake_llm, monkeypatch):
    async def boom(url, cfg):
        raise RuntimeError("抓不动")
    monkeypatch.setattr(feed_mod, "_hero_from_page", boom)
    fake_llm.responder = _responder(["配图挂了也照发的一条"])
    r = await app.feed.generate(kind="morning")
    assert r["editions"][0]["units"] == 1 and app.db.one("SELECT attachment FROM units")["attachment"] is None


# ---------- 关于页：界面版本带 web_build ----------

async def test_core_status_web_version_carries_build(app, tmp_path):
    from pam.entry import status_rpc
    from pam.entry.entry_parts import web_build

    web = tmp_path / "dist"
    web.mkdir()
    (web / "index.html").write_text("<html>pam web</html>", encoding="utf-8")
    (web / "version.json").write_text(json.dumps({"version": "0.6.1", "sha": "abc1234"}), encoding="utf-8")
    status_rpc.prime_relay(app)  # 不在用例里探真的模型 provider
    route = next(r for r in status_rpc.routes(app, types.SimpleNamespace(web_dir=web)) if r.name == "core.status")
    out = await route.fn({}, None)
    assert out["web_version"] == {"version": "0.6.1", "sha": "abc1234", "build": web_build(web)}
    assert len(out["web_version"]["build"]) == 12  # index.html 的 sha256 前 12 位
    # 没有 web 产物（自编译 / 还没构建）：三项都是空串，端上「关于」页原样显示，不出错
    empty = next(r for r in status_rpc.routes(app, types.SimpleNamespace(web_dir=tmp_path / "nope")) if r.name == "core.status")
    assert await empty.fn({}, None) and (await empty.fn({}, None))["web_version"] == {"version": "", "sha": "", "build": ""}
