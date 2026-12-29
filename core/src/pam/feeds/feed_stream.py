# 动态无限流（feed-stream 一期 1a/1b）：期刊下面接着刷的搜集卡。
# 采集免 key 公开源（RSS / V2EX / xkcd / Wikimedia 每日图 / SMBC / B 站热门 / HN）→ A1 打标（质量、敏感、重复）→ A10 选题（push / explore / skip，带理由与优先级）
# → A4 写导语 → 进池；feedstream.next 每次从池里取 6 张（按选题给的优先级排、相邻不同源），落成当天 fill 期的 unit（表情 / 已读 / 讨论照旧用 feed.unit.*）。
# 1d 排序与调整面板：feedstream.prefs.get/set 存 kv feed_stream.prefs（AI 占比、探索位间隔、排序、屏蔽话题 / 来源），只影响之后的 feedstream.next。
# AI 占比和探索位间隔停在面板的默认档 = 他没指定：不按固定比例插，探索卡和生成卡跟别的卡一起按选题给的优先级排，给多少由选题看他的反馈定（HARD-RULES D-04）。
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from collections import Counter
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import httpx

from . import feed_card
from .. import prompts
from ..base import locale as i18n, safe_xml
from ..store.db import dumps, new_id, now
from ..store.events import FEED_UPDATED
from .feed import clean_hint
from .feed_gen import AI_RATIO_DEFAULT, GEN_LOW, SEED_KINDS, SEED_KINDS_DESC, FeedGen
from ..jobs.pipeline import S, StepError, Workflow, obj
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..store.events import EventBus

log = logging.getLogger("pam.feed_stream")

BATCH = 6
EXPLORE_EVERY = 6        # 面板的默认档 = 他没指定，不设固定探索位；他改成 0 / 3 / 12 才按那个间隔放
EXPLORE_CHOICES = (0, 3, 6, 12)
ORDERS = ("recommended", "newest")
PREFS_KEY = "feed_stream.prefs"
DEFAULT_PREFS = {"ai_ratio": AI_RATIO_DEFAULT, "explore_every": EXPLORE_EVERY, "order": "recommended", "muted_topics": [], "muted_sources": []}
LOW_WATER = 12           # 池里少于这么多张就后台再采一轮
HARVEST_EVERY_S = 30 * 60  # 两轮采集至少隔多久（源大多 30 min 更新）
POOL_MAX_AGE_S = 3 * 86400
TAG_MAX = 40             # 一轮最多打标 / 选题多少条
FETCH_TIMEOUT = 15
UA = {"User-Agent": "Mozilla/5.0 (Macintosh) FamiliarFeed/0.1"}
TOPICS = ("科技/AI、编程、硬件与芯片、互联网公司、金融市场、宏观经济、创业、科学、太空、健康、运动健身、美食、旅行、户外、家居、汽车、游戏、动漫、影视、音乐、读书、历史、"
          "设计与审美、摄影、宠物、育儿、职场、生活技巧、本地、other")
FORMATS = ("news", "article", "comic", "video", "image", "podcast", "paper", "other")
SENSITIVE = ("none", "politics", "violence", "adult", "medical", "finance_advice", "death")
USES = ("push", "seed", "both", "explore", "skip")
TOPIC_NAMES = tuple(TOPICS.split("、"))

# 源（sources.md §1.1）：名字 → (类型, 地址)。全是免 key 的公开接口；单个源失败只跳过它
RSS = {"36氪": "https://www.36kr.com/feed", "IT之家": "https://www.ithome.com/rss/", "Solidot": "https://www.solidot.org/index.rss",
       "少数派": "https://sspai.com/feed", "爱范儿": "https://www.ifanr.com/feed"}
SOURCES = (*RSS, "V2EX", "xkcd", "SMBC", "Wikimedia 每日图", "B站热门", "Hacker News")  # 全部源名（harvest_items.source 的取值；面板屏蔽用）
PER_SOURCE = 8


def _text(s: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(s or ""))).strip()


def _https(u: str) -> str:
    return "https:" + u[5:] if u.startswith("http:") else "https:" + u if u.startswith("//") else u


# 只找标签开头。标签在哪结束得看引号（见 _img_tags）：`<img\b[^>]*>` 会在属性值里的 `>` 处截断——
# `html.unescape` 把 `&gt;` 变回 `>` 之后，`alt="a > b" src="…"` 这种标签整条都取不到 src。
_IMG_START = re.compile(r"<img\b", re.I)
# 属性名前面得真是空白（或标签开头）：`data-src` 不是 src，`srcset` 也不是 src
_IMG_SRC = re.compile(r"""(?:^|\s)src\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.I)
IMG_SCAN_MAX = 32 * 1024  # 一次最多看这么多字：图都在正文开头附近，整段正文（几十 KB）不陪着重扫
IMG_TAG_MAX = 4096        # 一张 <img> 最长这么多字；到这个上限还没遇到不在引号里的 `>`，就当它没闭合，放弃这一处接着往后找


def _img_url(u: str | None) -> str | None:
    """只认端上能直接画的绝对地址：http:// 、https:// 与协议相对的 //（补成 https，沿用 _https 的口径）。
    data: 占位图、blob:、相对路径端上都画不出来（前者还会把几十 KB base64 送进库、进 feed.list），返回 None 让调用方接着找下一张。"""
    u = (u or "").strip()
    low = u.lower()
    if low.startswith("//"):
        return "https:" + u
    if low.startswith("http://"):
        return "https:" + u[5:]
    return u if low.startswith("https://") else None


def _img_tags(s: str):
    """按出现顺序给出每个 <img> 标签的文本。标签在哪结束只看引号：从 `<img` 往后找**不在引号里**的第一个 `>`
    （`"` / `'` 进出引号态），所以属性值里的 `>`（`html.unescape` 把 `&gt;` 变回来之后）不会把标签截断。
    没闭合的开头扫到 IMG_TAG_MAX 就放弃这一处、接着往后找；整段最多看 IMG_SCAN_MAX 个字。
    扫描指针每次都向前推进一整段，n 个未闭合的 `<img ` 也是线性的（以前用 `<img\\b[^>]*>` 找，一个 `>` 都找不到时每个开头都把剩下的再扫一遍）。"""
    i, stop = 0, min(len(s), IMG_SCAN_MAX)
    while True:
        m = _IMG_START.search(s, i, stop)
        if not m:
            return
        start, j, end = m.start(), m.end(), min(stop, m.start() + IMG_TAG_MAX)
        quote = ""
        while j < end:
            ch = s[j]
            if quote:
                if ch == quote:
                    quote = ""
            elif ch in "\"'":
                quote = ch
            elif ch == ">":
                yield s[start:j + 1]
                break
            j += 1
        i = j + 1 if j < end else end


def _first_img(*markup: str) -> str | None:
    """正文 HTML 里的第一张能画的图（按给的顺序找，都没有就 None）。图源常与摘要不同处：
    爱范儿这类源的 <img> 全在 `content:encoded` 里，`description` 只有一句摘要（台账 #4）。
    一张 <img> 的 src 不合格（data: 占位图、相对路径）就接着看这张标签里别的 src、再下一张图；不拿 data-src / srcset 硬凑。"""
    for s in markup:
        for tag in _img_tags(html.unescape(s or "")):
            for m in _IMG_SRC.finditer(tag):
                url = _img_url(next((g for g in m.groups() if g is not None), ""))
                if url:
                    return url
    return None


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def norm_prefs(d: dict, strict: bool = False) -> dict:
    """补默认、夹值（ai_ratio 夹到 0–1、取 0.05 一档）、去重并只留认识的话题 / 源。
    strict：类型或枚举不对抛 bad_request（set 用）；否则那一项回默认（读存盘用）。"""
    def bad(msg: str) -> None:
        if strict:
            from ..base.rpc_base import RpcError
            raise RpcError("bad_request", msg)
    out = {**DEFAULT_PREFS, "muted_topics": [], "muted_sources": []}
    v = d.get("ai_ratio", out["ai_ratio"])
    if _is_num(v):
        out["ai_ratio"] = round(max(0.0, min(1.0, float(v))) * 20) / 20
    else:
        bad("ai_ratio 必须是 0–1 的数")
    v = d.get("explore_every", out["explore_every"])
    if _is_num(v) and v in EXPLORE_CHOICES:
        out["explore_every"] = int(v)
    else:
        bad("explore_every 只能是 0 / 3 / 6 / 12")
    v = d.get("order", out["order"])
    if v in ORDERS:
        out["order"] = v
    else:
        bad("order 只能是 recommended / newest")
    for k, known in (("muted_topics", TOPIC_NAMES), ("muted_sources", SOURCES)):
        v = d.get(k, [])
        if isinstance(v, list) and all(isinstance(x, str) for x in v):
            out[k] = [x for x in dict.fromkeys(v) if x in known]
        else:
            bad(f"{k} 必须是字符串数组")
    return out


class FeedStream:
    def __init__(self, app: "App", db: "DB", bus: "EventBus"):
        self.app = app
        self.db, self.bus = db, bus
        self._harvest: asyncio.Task | None = None
        self._harvested_at = 0.0
        self.gen = FeedGen(self)

    # ---------- 采集 ----------
    async def _get(self, c: httpx.AsyncClient, url: str, **kw) -> httpx.Response:
        r = await c.get(url, **kw)
        r.raise_for_status()
        return r

    async def _rss(self, c, name: str, url: str) -> list[dict]:
        x = safe_xml.fromstring((await self._get(c, url)).content)
        a = "{http://www.w3.org/2005/Atom}"
        ce = "{http://purl.org/rss/1.0/modules/content/}encoded"
        out = []
        for it in (x.findall(".//item") or x.findall(f".//{a}entry"))[:PER_SOURCE]:
            link = (it.findtext("link") or (it.find(f"{a}link").get("href") if it.find(f"{a}link") is not None else "") or "").strip()
            raw = it.findtext("description") or it.findtext(f"{a}summary") or ""
            img = _first_img(raw, it.findtext(ce) or "")  # 摘要之外再读 content:encoded 取图（短摘要仍按 description 生成）
            out.append({"source": name, "format_hint": "news", "title": _text(it.findtext("title") or it.findtext(f"{a}title")), "url": link,
                        "summary": _text(raw)[:300], "media": {"kind": "hero", "src": img} if img else None})
        return out

    async def _v2ex(self, c) -> list[dict]:
        return [{"source": "V2EX", "format_hint": "article", "title": t["title"], "url": t["url"],
                 "summary": f"节点 {t['node']['title']}，{t['replies']} 回复。{_text(t.get('content'))[:200]}", "media": None}
                for t in (await self._get(c, "https://www.v2ex.com/api/topics/hot.json")).json()[:PER_SOURCE]]

    async def _xkcd(self, c) -> list[dict]:
        d = (await self._get(c, "https://xkcd.com/info.0.json")).json()
        return [{"source": "xkcd", "format_hint": "comic", "title": d["title"], "url": f"https://xkcd.com/{d['num']}/", "summary": d.get("alt", ""),
                 "media": {"kind": "image", "src": d["img"], "alt": d.get("alt", ""), "license": "CC BY-NC 2.5", "author": "Randall Munroe", "downloadable": False}}]

    async def _smbc(self, c) -> list[dict]:
        it = safe_xml.fromstring((await self._get(c, "https://www.smbc-comics.com/comic/rss")).content).find(".//item")
        img = re.search(r'src="([^"]+)"', html.unescape(it.findtext("description") or ""))
        if not img:
            return []
        return [{"source": "SMBC", "format_hint": "comic", "title": (it.findtext("title") or "").replace("Saturday Morning Breakfast Cereal - ", ""),
                 "url": it.findtext("link") or "", "summary": "",
                 "media": {"kind": "image", "src": _https(img.group(1)), "license": "版权保留", "author": "Zach Weinersmith", "downloadable": False}}]

    async def _wikimedia(self, c) -> list[dict]:
        for d in (datetime.now(), datetime.now() - timedelta(days=1)):  # 当天的可能还没出
            try:
                im = (await self._get(c, d.strftime("https://api.wikimedia.org/feed/v1/wikipedia/zh/featured/%Y/%m/%d"))).json().get("image")
            except httpx.HTTPError:
                continue
            if im:
                break
        else:
            return []
        title = re.sub(r"^File:|\.\w+$", "", im["title"]).replace("_", " ")
        return [{"source": "Wikimedia 每日图", "format_hint": "image", "title": title, "url": im.get("file_page") or "https://commons.wikimedia.org/wiki/" + im["title"],
                 "summary": _text((im.get("description") or {}).get("text"))[:300],
                 "media": {"kind": "image", "src": im["thumbnail"]["source"].split("?")[0], "full": im["image"]["source"].split("?")[0], "alt": title,
                           "license": (im.get("license") or {}).get("type", ""), "author": _text((im.get("artist") or {}).get("text"))[:60], "downloadable": True}}]

    async def _bilibili(self, c) -> list[dict]:
        r = (await self._get(c, "https://api.bilibili.com/x/web-interface/popular", params={"ps": 20, "pn": 1}, headers={**UA, "Referer": "https://www.bilibili.com"})).json()
        out = []
        for v in (r.get("data") or {}).get("list", [])[:PER_SOURCE * 2]:
            # 付费 / 充电专属 / 互动视频外链播不了：采集时就滤掉
            if (v.get("rights") or {}).get("pay") or (v.get("rights") or {}).get("ugc_pay") or v.get("is_ugc_pay_preview") or (v.get("rights") or {}).get("is_stein_gate"):
                continue
            dim = v.get("dimension") or {}
            w, h = (dim.get("height"), dim.get("width")) if dim.get("rotate") else (dim.get("width"), dim.get("height"))
            out.append({"source": "B站热门", "format_hint": "video", "title": v["title"], "url": f"https://www.bilibili.com/video/{v['bvid']}",
                        "summary": f"UP 主 {v['owner']['name']}，{v['duration'] // 60} 分 {v['duration'] % 60} 秒，{v['stat']['view']} 播放。{_text(v.get('desc'))[:160]}",
                        "media": {"kind": "video", "provider": "bilibili", "bvid": v["bvid"], "cover": _https(v["pic"]), "duration": v["duration"],
                                  "vertical": bool(w and h and h > w), "author": v["owner"]["name"]}})
            if len(out) >= PER_SOURCE:
                break
        return out

    async def _hn(self, c) -> list[dict]:
        ids = (await self._get(c, "https://hacker-news.firebaseio.com/v0/topstories.json")).json()[:PER_SOURCE]
        items = await asyncio.gather(*(self._get(c, f"https://hacker-news.firebaseio.com/v0/item/{i}.json") for i in ids), return_exceptions=True)
        return [{"source": "Hacker News", "format_hint": "news", "title": d["title"], "url": d.get("url") or f"https://news.ycombinator.com/item?id={d['id']}",
                 "summary": f"{d.get('score', 0)} 分，{d.get('descendants', 0)} 条评论", "media": None}
                for d in (r.json() for r in items if not isinstance(r, BaseException)) if d and d.get("title")]

    async def fetch(self) -> tuple[list[dict], dict]:
        """拉所有源，返回 (材料, {源: 条数或错误})。"""
        async with httpx.AsyncClient(timeout=FETCH_TIMEOUT, trust_env=False, follow_redirects=True, headers=UA) as c:
            jobs = {**{n: self._rss(c, n, u) for n, u in RSS.items()}, "V2EX": self._v2ex(c), "xkcd": self._xkcd(c), "SMBC": self._smbc(c),
                    "Wikimedia 每日图": self._wikimedia(c), "B站热门": self._bilibili(c), "Hacker News": self._hn(c)}
            res = await asyncio.gather(*jobs.values(), return_exceptions=True)
        items, stat = [], {}
        for name, r in zip(jobs, res):
            if isinstance(r, BaseException):
                stat[name] = f"失败：{type(r).__name__}"
                log.info("feed_stream source %s failed: %r", name, r)
                continue
            r = [x for x in r if x.get("url") and x.get("title")]
            stat[name] = len(r)
            items += r
        return items, stat

    # ---------- 打标 → 选题 → 导语（后台一轮，单飞） ----------
    def harvesting(self) -> bool:
        return bool(self._harvest and not self._harvest.done())

    def backlog(self) -> int:
        """采到了、还没走完打标 / 选题 / 导语的材料。"""
        n = self.db.one("SELECT COUNT(*) AS n FROM harvest_items WHERE state IN ('new','tagged','picked') AND fetched_at>?", (now() - POOL_MAX_AGE_S,))["n"]
        return n + (self.gen.pending() if self.gen.ready() < GEN_LOW else 0)  # 生成池不够时，没做的种子也算

    def start_harvest(self, force: bool = False) -> asyncio.Task | None:
        """后台跑一轮。正在跑就返回那一轮。拉源受 HARVEST_EVERY_S 限制（force 不限）；没到时间但有没处理完的材料，就只处理不拉源。"""
        if self.app.drain.active():
            return None
        if self.harvesting():
            return self._harvest
        fetch = force or now() - self._harvested_at >= HARVEST_EVERY_S
        if not fetch and not self.backlog():
            return None
        if fetch:
            self._harvested_at = now()
        self._harvest = self.app.job_manager.spawn(self._run(fetch), name="feed_stream.harvest")
        return self._harvest

    def _reader(self, wf: Workflow) -> str:
        feed = self.app.feed
        brief = "\n".join(p["prompt"] for p in feed.prompts() if p["enabled"]) or feed.ensure_default_prompt()["prompt"]
        avoid = [m["what"] for m in feed.mentions() if m["kind"] == "avoid"]
        out = f"他给动态的指令：{brief[:600]}\n口味画像：{self.db.kv_get('feed.taste') or '（还没有）'}"
        if (prefs := feed._active_prefs()):
            out += f"\n这阵子的偏好与要盯的事：\n{prefs}"
        if avoid:
            out += "\n明确不要：" + "、".join(avoid)
        return out

    async def _run(self, fetch: bool = True) -> dict:
        wf = Workflow(self.app, "feed_stream", "harvest" if fetch else "backlog")
        try:
            return await self._run_wf(wf, fetch)
        except asyncio.CancelledError:
            wf.end("cancelled", "cancelled", status="cancelled")
            raise

    async def _run_wf(self, wf: Workflow, fetch: bool = True) -> dict:
        items, stat = await self.fetch() if fetch else ([], {})
        t = now()
        added = 0
        with self.db.write() as c:
            for it in items:
                cur = c.execute("INSERT OR IGNORE INTO harvest_items(item_id,source,url,title,summary,format_hint,media,fetched_at) VALUES(?,?,?,?,?,?,?,?)",
                                (new_id("hv"), it["source"], it["url"], it["title"][:300], it["summary"], it["format_hint"], dumps(it["media"]) if it["media"] else None, t))
                added += cur.rowcount
        wf.code("fetch", {"sources": stat, "new": added})
        try:
            await self.app.feed.taste(wf)  # 把新点的表情、聊天里说的折进画像，这一轮选题就用上
        except Exception as e:  # noqa: BLE001
            log.info("feed_stream taste skipped: %s", e)
        ready = 0
        try:
            for _ in range(4):  # 一次打标 / 选题 / 导语各一批；第一批进池就通知端上，剩下的接着做
                await self._tag(wf)
                await self._curate(wf)
                n = await self._lede(wf)
                ready += n
                if n:
                    self.bus.emit(FEED_UPDATED, {"change": "stream_ready", "ready": n})
                if not n or not self.backlog():
                    break
        except StepError as e:  # 某一步没跑成：材料停在原状态，下一轮接着跑
            wf.end("failed", str(e)[:300], status="failed")
            return {"new": added, "ready": ready, "sources": stat}
        gen = 0
        if self.gen.ready() < GEN_LOW:  # 搜集卡进池之后再做生成卡：生成慢，不挡第一批
            try:
                gen = await self.gen.run(wf)
            except asyncio.CancelledError:
                raise  # 关停取消：gen.run 已把 seed_state 退回 todo，这里照常向上传播为 cancelled
            except Exception as e:  # noqa: BLE001  模型断线等：搜集卡已经进池，生成这轮不做
                log.info("feed_stream gen failed: %s", e)
            if gen:
                self.bus.emit(FEED_UPDATED, {"change": "stream_ready", "ready": gen})
        wf.end("ready", f"新 {added} 条，入池 {ready} 张，生成 {gen} 张")
        return {"new": added, "ready": ready, "gen": gen, "sources": stat}

    def _rows(self, state: str, limit: int = TAG_MAX) -> list[dict]:
        order = "use='explore', priority DESC, fetched_at DESC" if state == "picked" else "fetched_at DESC"  # 导语先写 push 里优先级高的
        rows = self.db.all(f"SELECT * FROM harvest_items WHERE state=? AND fetched_at>? ORDER BY {order} LIMIT ?", (state, now() - POOL_MAX_AGE_S, limit))
        for i, r in enumerate(rows, 1):
            r["k"] = f"m{i}"  # 给模型看的短 id
            r["tags"] = json.loads(r["tags"]) if r.get("tags") else {}
        return rows

    def _set(self, c, item_id: str, **kw) -> None:
        c.execute(f"UPDATE harvest_items SET {','.join(k + '=?' for k in kw)} WHERE item_id=?", (*kw.values(), item_id))

    async def _tag(self, wf: Workflow) -> None:
        rows = self._rows("new")
        if not rows:
            return
        lines = "\n".join(f"[{r['k']}] 来源 {r['source']}（{r['format_hint']}）| {r['title']} | {r['summary'][:200]}" for r in rows)
        item = obj({"id": S, "topic": S, "sub": S, "format": {"type": "string", "enum": list(FORMATS)}, "quality": {"type": "integer", "minimum": 1, "maximum": 5},
                    "sensitive": {"type": "string", "enum": list(SENSITIVE)}, "hook": S, "dup_of": S})
        out = await wf.model("tag", role="feed_writer", llm_kind="feed.write", schema=obj({"items": {"type": "array", "items": item}}),
                             task=prompts.render("steps/harvest_tag", items=lines, topic_list=TOPICS))
        by = {r["k"]: r for r in rows}
        with self.db.write() as c:
            for x in out.get("items", []):
                r = by.get(x.get("id"))
                if not r:
                    continue
                tags = {k: x.get(k) for k in ("topic", "sub", "format", "quality", "sensitive", "hook")}
                dup = by.get(x.get("dup_of") or "")
                drop = (x.get("quality") or 3) <= 1 or x.get("sensitive") in ("adult", "violence") or (dup is not None and dup is not r)
                self._set(c, r["item_id"], tags=dumps(tags), state="dropped" if drop else "tagged",
                          dup_of=dup["item_id"] if dup is not None and dup is not r else None)  # 重复的记下主条：汇总卡拿来对照

    async def _curate(self, wf: Workflow) -> None:
        rows = self._rows("tagged")
        if not rows:
            return
        recent = "\n".join(f"- {u['title']}" for u in self.db.all(
            "SELECT title FROM units WHERE created_at>? AND deleted=0 ORDER BY created_at DESC LIMIT 40", (now() - 86400,))) or "（无）"
        goals = "\n".join(f"- {g['title']}" for g in self.app.goals.own("active")[:8]) or "（无）"
        dups = {d["dup_of"]: d["n"] for d in self.db.all("SELECT dup_of, COUNT(*) AS n FROM harvest_items WHERE dup_of IS NOT NULL GROUP BY dup_of")}
        lines = "\n".join(f"{r['k']} | {r['source']} | {r['tags'].get('topic')}/{r['tags'].get('sub')} | {r['tags'].get('format')} | {r['tags'].get('quality')} | "
                          f"{r['tags'].get('hook') or ''} | {r['title']} | {r['summary'][:160]}" + (f"（同一件事还有 {dups[r['item_id']]} 个来源）" if r["item_id"] in dups else "") for r in rows)
        item = obj({"id": S, "use": {"type": "string", "enum": list(USES)}, "reason": S, "priority": {"type": "number"},
                    "seed_kind": {"type": "string", "enum": [*SEED_KINDS, ""]}, "seed_angle": S}, ["id", "use", "reason", "priority"])
        out = await wf.model("curate", role="feed_writer", llm_kind="feed.write", schema=obj({"items": {"type": "array", "items": item}}),
                             task=prompts.render("steps/harvest_curate", user_block=self._reader(wf), personal_hooks=goals, recent=recent, items=lines,
                                                 seed_kinds=" / ".join(SEED_KINDS), seed_kinds_desc=SEED_KINDS_DESC))
        by = {r["k"]: r for r in rows}
        with self.db.write() as c:
            for x in out.get("items", []):
                r = by.get(x.get("id"))
                if r:
                    use = x.get("use") if x.get("use") in USES else "skip"
                    seed = use in ("seed", "both")
                    self._set(c, r["item_id"], use=use, reason=(x.get("reason") or "")[:300], priority=max(0.0, min(1.0, float(x.get("priority") or 0))),
                              state={"skip": "skipped", "seed": "seeded"}.get(use, "picked"),  # seed 只当生成原料，不单独成卡
                              seed_kind=(x.get("seed_kind") or "explainer") if seed else None, seed_angle=(x.get("seed_angle") or "")[:200] if seed else None,
                              seed_state="todo" if seed else None)

    async def _lede(self, wf: Workflow) -> int:
        rows = self._rows("picked", 16)
        if not rows:
            return 0
        lines = "\n".join(f"{r['k']} | {r['source']} | {r['tags'].get('format') or r['format_hint']} | {r['title']} | {r['summary'][:240]} | "
                          f"{'（不在他的关注里，换换口味）' + r['reason'] if r['use'] == 'explore' else r['reason']}" for r in rows)
        # 搜集卡只有给用户看的那层（feed_card）：原文就是它的全文。超限的不为它多调一次模型，入库时按句子边界收短
        lang = i18n.effective(self.app)
        lim = feed_card.limits(lang)
        item = obj({"id": S, "kicker": S, "title": S, "summary": S, "points": {"type": "array", "maxItems": lim["points_max"], "items": S},
                    "why_did_i_see_this": S})
        out = await wf.model("lede", role="feed_writer", llm_kind="feed.write", schema=obj({"items": {"type": "array", "items": item}}),
                             task=feed_card.write_prompt("steps/harvest_lede", lang, user_block=self._reader(wf), items=lines, card_layer=feed_card.spec(lang)))
        by = {r["k"]: r for r in rows}
        n = 0
        with self.db.write() as c:
            for x in out.get("items", []):
                r = by.get(x.get("id"))
                face = feed_card.settle({**x, "title": x.get("title") or r["title"]}, lang) if r else None
                if face and face["summary"]:
                    card = {"kicker": (x.get("kicker") or "").strip(), "title": face["title"], "summary": face["summary"], "points": face["points"],
                            "why": face["why_did_i_see_this"], "verify": clean_hint(x.get("verify_hint"))}
                    self._set(c, r["item_id"], card=dumps(card), state="ready")
                    n += 1
        return n

    # ---------- 排序与调整面板（1d） ----------
    def prefs(self) -> dict:
        """kv feed_stream.prefs 里的偏好；读不到或坏了用默认。"""
        try:
            raw = json.loads(self.db.kv_get(PREFS_KEY) or "{}")
        except ValueError:
            raw = {}
        return norm_prefs(raw if isinstance(raw, dict) else {})

    def set_prefs(self, patch: dict) -> dict:
        """只改传了的字段（None 当没传），合并后存盘，发 feed.updated {change: stream_prefs}。只影响之后的 feedstream.next。"""
        p = norm_prefs({**self.prefs(), **{k: v for k, v in patch.items() if v is not None}}, strict=True)
        self.db.kv_set(PREFS_KEY, dumps(p))
        self.bus.emit(FEED_UPDATED, {"change": "stream_prefs"})
        return p

    def panel(self) -> dict:
        """{prefs, topics:[{name, n}], sources:[{name, n}]}：n 是池里 ready 的张数。话题 = TOPICS 全部 + 池里出现过的，按 n 降序再按 TOPICS 顺序；源 = SOURCES 全部。"""
        rows = self.db.all("SELECT source, json_extract(tags,'$.topic') AS topic FROM harvest_items WHERE state='ready' AND fetched_at>?", (now() - POOL_MAX_AGE_S,))
        tn, sn = Counter(r["topic"] for r in rows if r["topic"]), Counter(r["source"] for r in rows)
        topics = sorted(({"name": t, "n": tn.get(t, 0)} for t in dict.fromkeys((*TOPIC_NAMES, *tn))), key=lambda x: -x["n"])
        return {"prefs": self.prefs(), "topics": topics, "sources": [{"name": s, "n": sn.get(s, 0)} for s in SOURCES]}

    # ---------- 下发 ----------
    def pool_size(self) -> int:
        return self.db.one("SELECT COUNT(*) AS n FROM harvest_items WHERE state='ready' AND fetched_at>?", (now() - POOL_MAX_AGE_S,))["n"] + self.gen.ready()

    def _pick(self, n: int, start: int, more_coming: bool = False) -> list[dict]:
        """池里取 n 张：按选题优先级（越新越靠前；order=newest 只看时间），相邻两张不同源，屏蔽的话题 / 源不出。
        他在面板上指定了探索位间隔 / AI 占比才按那个数插（0 = 不放 / 不出）；停在默认档就不设固定位置，探索卡、生成卡和别的卡一起按优先级排。
        start = 今天已经下发的张数（探索位按总序号算）。"""
        pf = self.prefs()
        mt, ms = set(pf["muted_topics"]), set(pf["muted_sources"])
        rows = [r for r in self.db.all("SELECT *, 'harvest' AS pool FROM harvest_items WHERE state='ready' AND fetched_at>?", (now() - POOL_MAX_AGE_S,))
                if r["source"] not in ms and json.loads(r["tags"] or "{}").get("topic") not in mt]
        if pf["order"] == "newest":
            rank = lambda r: r.get("fetched_at") or r.get("created_at") or 0  # noqa: E731
        else:
            rank = lambda r: (r["priority"] or 0) - (now() - (r.get("fetched_at") or r.get("created_at"))) / 86400 * 0.1  # noqa: E731  一天降 0.1
        ratio, every = pf["ai_ratio"], pf["explore_every"]
        own_explore, own_ratio = every != EXPLORE_EVERY, ratio != AI_RATIO_DEFAULT  # 他自己在面板上指定过
        main = sorted((r for r in rows if not own_explore or r["use"] != "explore"), key=rank, reverse=True)
        explore = sorted((r for r in rows if own_explore and r["use"] == "explore"), key=rank, reverse=True)
        gen = sorted(({**g, "pool": "gen", "source": "AI 生成"} for g in self.db.all("SELECT * FROM gen_cards WHERE state='ready'")), key=rank, reverse=True) if ratio > 0 else []
        if not own_ratio:
            main, gen = sorted(main + gen, key=rank, reverse=True), []
        # 生成卡占比：今天已下发里生成卡低于 ai_ratio 就这一张给生成卡（plan §3.1，误差 ±10%）；ai_ratio=0 一张都不出
        eid, _ = self._edition()
        done = self.db.one("SELECT COUNT(*) AS n, SUM(origin='gen') AS g FROM units WHERE edition_id=?", (eid,))
        total, ai = done["n"] or 0, done["g"] or 0
        out: list[dict] = []
        last = None
        for i in range(n):
            slot_explore = own_explore and every > 0 and (start + i + 1) % every == 0
            if not slot_explore and gen and ai < ratio * (total + 1):
                # 生成卡位也过相邻同源检查（G10-F6）：上一张已经是生成卡、主位里有别的来源，这一位先给主位
                q = main if gen[0]["source"] == last and any(x["source"] != last for x in main) else gen
            else:
                q = (explore or main) if slot_explore else main
                if not q and gen and not slot_explore:
                    q = gen  # 搜集卡没了：用生成卡补
                if not q:
                    if not explore or (out and more_coming):  # 后台还在写主位：先给这几张，别全换成探索位
                        break
                    q = explore  # 没有更多主位了：剩下的用探索位补满

            # 唯一的「挑一张、放进去」：相邻两张尽量不同源
            r = next((x for x in q if x["source"] != last), q[0])
            q.remove(r)
            out.append(r)
            last = r["source"]
            total += 1
            ai += r["pool"] == "gen"
        return out

    def _edition(self) -> tuple[str, str]:
        """当天的 fill 期（无限流的卡都挂在这一期下，期刊列表不显示它）。"""
        day = datetime.now(self.app.tasks.tz).strftime("%Y-%m-%d")
        pid = (self.app.feed.get_prompt("default") or self.app.feed.ensure_default_prompt())["prompt_id"]
        e = self.db.one("SELECT edition_id FROM editions WHERE kind='fill' AND day=? ORDER BY generated_at LIMIT 1", (day,))
        if e:
            return e["edition_id"], pid
        eid = new_id("ed")
        with self.db.write() as c:
            c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,title,trigger,generated_at) VALUES(?,?,?,?,?,?,?)", (eid, pid, "fill", day, f"{day} 无限流", "stream", now()))
        return eid, pid

    def _materialize(self, rows: list[dict]) -> list[str]:
        eid, pid = self._edition()
        pos = self.db.one("SELECT COALESCE(MAX(position), -1) AS p FROM units WHERE edition_id=?", (eid,))["p"] + 1
        ids = []
        t = now()
        with self.db.write() as c:
            for i, r in enumerate(rows):
                uid = new_id("unit")
                if r["pool"] == "gen":  # 生成卡：两层（summary / points 给用户看，body_md 是全文）；数据卡的图放 attachment；来源是它引用的材料
                    card = json.loads(r["card"])
                    # 池里升级前写好的卡没有 summary，只有正文加一句 takeaway：照旧拼在正文后面，端上按旧帖兜底
                    body = card["body_md"].strip() + (f"\n\n{card['takeaway'].strip()}" if card.get("takeaway") else "")
                    summary, points = card.get("summary") or None, card.get("points") or []
                    att = dumps({"kind": "chart", **json.loads(r["chart"])}) if r.get("chart") else None
                    c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,why_did_i_see_this,verify_hint,category,origin,"
                              "beat,stake_type,attachment,created_at,summary,points) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (uid, eid, pid, pos + i, card.get("kicker") or "", card["title"], body, r["refs"], card.get("why_did_i_see_this") or "", "",
                               r["kind"], "gen", card.get("kicker") or "", "none", att, t, summary, dumps(points) if summary else None))
                    c.execute("UPDATE gen_cards SET state='delivered', unit_id=?, delivered_at=? WHERE card_id=?", (uid, t, r["card_id"]))
                    ids.append(uid)
                    continue
                card, tags = json.loads(r["card"]), json.loads(r["tags"] or "{}")
                # 池里升级前备好的卡只有 lede：照旧当正文，不带给用户看的那层（端上按旧帖兜底）
                summary, points = card.get("summary"), card.get("points") or []
                c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,why_did_i_see_this,verify_hint,category,origin,"
                          "beat,stake_type,attachment,created_at,summary,points) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (uid, eid, pid, pos + i, card["kicker"], card["title"], "\n".join([summary, *points]) if summary else card["lede"],
                           dumps([{"title": r["source"], "url": r["url"], "type": r["format_hint"]}]),
                           card["why"], clean_hint(card.get("verify")), tags.get("topic") or "", "harvest", card["kicker"], "none", r["media"], t,
                           summary or None, dumps(points) if summary else None))
                self._set(c, r["item_id"], state="delivered", unit_id=uid, delivered_at=t)
                ids.append(uid)
        return ids

    async def next(self, have: list[str] | None = None, n: int = BATCH) -> dict:
        """取下一批。先补回今天下发过、端上还没有、也没看过的（刷新页面后接着刷）；再从池里取。
        池空：等正在跑的一轮采集（≤90 s）；还是没有 → done=exhausted（端上 60 s 后再试）。池子低于水位就后台再采。"""
        have_set = set(have or [])
        eid, _ = self._edition()
        replay = [u["unit_id"] for u in self.db.all("SELECT unit_id FROM units WHERE edition_id=? AND deleted=0 AND seen_at IS NULL AND created_at>? ORDER BY position",
                                                     (eid, now() - 6 * 3600)) if u["unit_id"] not in have_set][:n]
        ids = list(replay)
        if len(ids) < n:
            if self.pool_size() == 0:
                task = self.start_harvest(force=now() - self._harvested_at > 5 * 60) or self._harvest
                t_end = now() + 90
                while task and not task.done() and not self.pool_size() and now() < t_end:  # 第一批导语写完就给，不等整轮
                    await asyncio.wait({task}, timeout=1)
            start = self.db.one("SELECT COUNT(*) AS n FROM units WHERE edition_id=?", (eid,))["n"]
            ids += self._materialize(self._pick(n - len(ids), start, more_coming=self.harvesting() or self.backlog() > 0))
        if self.pool_size() < LOW_WATER:
            self.start_harvest()
        units = [self.app.feed.unit(i) for i in ids]
        done = None if units else ("busy" if self.harvesting() else "exhausted")
        return {"units": units, "done": done, "pool": self.pool_size()}


def unit_out(u: dict, lang: str = "zh") -> dict:
    """端上看到的一张卡（feed.list 与 feedstream.next 共用）。summary / points / tags / layer 见 feed_card.present；
    card：做好的结果同步来的那条对应的登记卡（pam.feed_output.card_of），其余为 null。"""
    from .feed_output import card_of

    att = json.loads(u["attachment"]) if u.get("attachment") else None
    return {"unit_id": u["unit_id"], "title": u["title"], "body": u["body_md"], **feed_card.present(u, lang), "beat": u.get("beat") or "", "stake_type": u.get("stake_type") or "none",
            "act_by": u.get("act_by"), "sources": [{"title": s.get("title", ""), "url": s.get("url", "")} for s in u["sources"]], "source_names": feed_card.source_names(u["sources"]),
            "why_did_i_see_this": u["why_did_i_see_this"], "verify_hint": clean_hint(u["verify_hint"]), "reaction": u["reaction"] or None, "seen": bool(u["seen_at"]),
            "origin": u.get("origin") or "generated", "attachment": att, "card": card_of(u), "deletable": True}


def routes(app) -> "list[Route]":

    async def stream_next(p: dict, conn) -> dict:
        """{have?: [unit_id], n?} → {units, done: null | busy | exhausted, pool}"""
        have = p.get("have") or []
        if not isinstance(have, list):
            from ..base.rpc_base import RpcError
            raise RpcError("bad_request", "have 必须是数组")
        try:
            n = int(p.get("n") or BATCH)
        except (TypeError, ValueError):
            from ..base.rpc_base import RpcError
            raise RpcError("bad_request", "n 必须是整数") from None
        r = await app.feed_stream.next([str(x) for x in have], max(1, min(12, n)))
        lang = i18n.effective(app)
        return {"units": [unit_out(u, lang) for u in r["units"]], "done": r["done"], "pool": r["pool"]}

    async def prefs_get(p: dict, conn) -> dict:
        """{} → {prefs, topics:[{name, n}], sources:[{name, n}]}"""
        return app.feed_stream.panel()

    async def prefs_set(p: dict, conn) -> dict:
        """{ai_ratio?, explore_every?, order?, muted_topics?, muted_sources?} → 同 prefs.get（合并后的完整结果）；类型 / 枚举不对 → bad_request"""
        if not isinstance(p, dict):
            from ..base.rpc_base import RpcError
            raise RpcError("bad_request", "参数必须是对象")
        app.feed_stream.set_prefs(p)
        return app.feed_stream.panel()

    return [
        Route("feedstream.next", stream_next, owner="U20-feed-ideas", kind="write"),
        Route("feedstream.prefs.get", prefs_get, owner="U20-feed-ideas", kind="read"),
        Route("feedstream.prefs.set", prefs_set, owner="U20-feed-ideas", kind="write")]
