# 动态无限流 · 文字生成卡（feed-stream 一期 1c）：选题员标的种子（harvest_items.seed_kind）→ A3 下单 → A5a 写两版（解读 / 汇总 / 知识）
# 或 A5e 数据卡（每个数字代码核对原句）→ A6 审稿选一版、fix 的修一次 → gen_cards 池；feed_stream 把它和搜集卡混排（他在面板指定了 ai_ratio 就按那个占比，没指定按优先级），卡上打「AI 生成」。
# 个人卡（日程 / 邮件）要连接器有真实账号，一期不做；出图、漫画、短片是二期。
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import TYPE_CHECKING

from . import feed_card
from .. import prompts
from ..base import locale as i18n
from ..store.db import dumps, new_id, now
from ..jobs.pipeline import S, StepError, Workflow, obj

if TYPE_CHECKING:
    from .feed_stream import FeedStream

log = logging.getLogger("pam.feed_gen")

SEED_KINDS = ("explainer", "digest", "knowledge", "chart")
SEED_KINDS_DESC = "解读、多来源对照、知识点、数据图"
AI_RATIO_DEFAULT = 0.4  # 面板的默认档 = 他没指定，生成卡不按固定占比出（feed_stream._pick）；他在面板上改成别的数才按那个占比
PER_ROUND = 4         # 一批做几张（批大小：种子做几个由选题定，没做完的下一轮接着做）
GEN_LOW = 4           # 生成池少于这么多张就在下一轮采集里接着做
KIND_RULE = {
    "explainer": "解读：先一句话说发生了什么，再讲和读者的关系，最后一句「接下来看什么」。",
    "digest": "对照：开头一句说这是什么事，然后逐个来源列出各自说法（每条标来源名），最后一句指出说法的分歧点。只用材料里的话。",
    "knowledge": "知识点：借材料当由头讲一个知识点或技巧，不需要复述新闻；summary 必须可操作。",
}
FIELDS = ("kicker", "title", "summary", "points", "body_md", "why_did_i_see_this")  # 一张生成卡的文字：body_md 是后台层，其余给用户看（feed_card）
NUM = re.compile(r"\d+(?:\.\d+)?")


def _num_in(y, quote: str) -> bool:
    """y 这个数在原句里出现（允许 1.50 / 1.5、带千分位逗号）。"""
    try:
        v = float(y)
    except (TypeError, ValueError):
        return False
    return any(abs(float(n) - v) < 1e-9 for n in NUM.findall(quote.replace(",", "")))


def check_chart(chart: dict | None, quotes: list[dict], refs: dict[str, str]) -> str | None:
    """数据卡代码校验：3–12 个点；每个点都有逐字出现在材料里、且含这个数的原句。返回不通过的原因，通过返回 None。"""
    if not chart or not isinstance(chart.get("series"), list) or chart.get("type") not in ("line", "bar"):
        return "no_chart"
    pts = [(str(p.get("x")), p.get("y")) for s in chart["series"] for p in s.get("points") or []]
    if not 3 <= len(pts) <= 12:
        return "points"
    by = {(str(q.get("x")), str(q.get("y"))): q for q in quotes}
    for x, y in pts:
        q = by.get((x, str(y)))
        src = refs.get(str((q or {}).get("ref_id")), "")
        if not q or not q.get("quote") or q["quote"] not in src or not _num_in(y, q["quote"]):
            return f"unquoted:{x}"
    return None


class FeedGen:
    def __init__(self, stream: "FeedStream"):
        self.s = stream
        self.app = stream.app
        self.db = stream.db

    def ready(self) -> int:
        return self.db.one("SELECT COUNT(*) AS n FROM gen_cards WHERE state='ready'")["n"]

    def pending(self) -> int:
        return self.db.one("SELECT COUNT(*) AS n FROM harvest_items WHERE seed_state='todo' AND fetched_at>?", (now() - 86400,))["n"]

    def _seeds(self) -> list[dict]:
        rows = self.db.all("SELECT * FROM harvest_items WHERE seed_state='todo' AND fetched_at>? ORDER BY priority DESC, fetched_at DESC LIMIT ?",
                           (now() - 86400, PER_ROUND))
        for r in rows:
            r["tags"] = json.loads(r["tags"]) if r.get("tags") else {}
        return rows

    def _refs_for(self, seed: dict) -> list[dict]:
        """种子 + 同一件事的其他来源（打标时判成重复的那几条）。"""
        return [seed] + self.db.all("SELECT * FROM harvest_items WHERE dup_of=? LIMIT 4", (seed["item_id"],))

    async def run(self, wf: Workflow) -> int:
        """做一轮：最多 PER_ROUND 张。返回进池张数。某一步失败抛 StepError，种子标 failed 不再重试（种子每轮都有新的）。"""
        seeds = self._seeds()
        if not seeds:
            return 0
        with self.db.write() as c:
            for r in seeds:
                c.execute("UPDATE harvest_items SET seed_state='doing' WHERE item_id=?", (r["item_id"],))
        try:
            n = await self._run(wf, seeds)
        except asyncio.CancelledError:
            # 关停 / 取消不是种子本身失败：退回 todo，下次启动还能接着做，不永久 failed。
            with self.db.write() as c:
                for r in seeds:
                    c.execute("UPDATE harvest_items SET seed_state='todo' WHERE item_id=? AND seed_state='doing'", (r["item_id"],))
            raise
        except BaseException:
            with self.db.write() as c:
                for r in seeds:
                    c.execute("UPDATE harvest_items SET seed_state='failed' WHERE item_id=? AND seed_state='doing'", (r["item_id"],))
            raise
        with self.db.write() as c:
            for r in seeds:
                c.execute("UPDATE harvest_items SET seed_state='done' WHERE item_id=? AND seed_state='doing'", (r["item_id"],))
        return n

    async def _run(self, wf: Workflow, seeds: list[dict]) -> int:
        reader = self.s._reader(wf)
        refs: dict[str, dict] = {}
        slots = []
        for i, sd in enumerate(seeds):
            group = self._refs_for(sd)
            for r in group:
                refs.setdefault(r["item_id"], r)
            kind = sd["seed_kind"] if sd["seed_kind"] in SEED_KINDS else "explainer"
            if kind == "digest" and len(group) < 2:
                kind = "explainer"  # 没有第二个来源，对照不起来
            if kind == "chart" and len(NUM.findall(" ".join(r["summary"] for r in group))) < 3:
                kind = "explainer"  # 摘要里数字不够，画不出图
            slots.append({"slot": i, "kind": kind, "seed": sd, "group": [r["item_id"] for r in group]})
        rid = {iid: f"r{k}" for k, iid in enumerate(refs, 1)}  # 给模型看的短 id
        ref_text = {rid[i]: f"{r['title']}。{r['summary']}" for i, r in refs.items()}
        ref_lines = "\n".join(f"{rid[i]} | {r['source']} | {r['title']} | {r['summary'][:400]}" for i, r in refs.items())
        recent = "\n".join(f"- {g['title']}" for g in self.db.all(
            "SELECT json_extract(card,'$.title') AS title FROM gen_cards WHERE created_at>? ORDER BY created_at DESC LIMIT 20", (now() - 3 * 86400,))) or "（无）"
        order = obj({"slot": {"type": "integer"}, "angle": S, "why": S, "refs": {"type": "array", "items": S}, "tone": S, "avoid": S})
        out = await wf.model("gen_direct", role="feed_writer", llm_kind="feed.write", schema=obj({"orders": {"type": "array", "items": order}}),
                             task=prompts.render("steps/gen_direct", n=len(slots), user_block=reader, recent_gen=recent, refs=ref_lines,
                                                 slots="\n".join(f"{s['slot']} | {s['kind']} | {', '.join(rid[g] for g in s['group'])} | {s['seed'].get('seed_angle') or ''}" for s in slots)))
        orders = []
        for o in out.get("orders", []):
            s = next((x for x in slots if x["slot"] == o.get("slot")), None)
            if not s or not (o.get("why") or "").strip() or not (o.get("angle") or "").strip():
                continue  # 说不出为什么适合他：撤单
            kind = "explainer" if s["kind"] == "chart" and o["angle"].startswith("改解读") else s["kind"]
            used = [r for r in o.get("refs") or [] if r in ref_text] or [rid[g] for g in s["group"]]
            orders.append({**s, "kind": kind, "order": o, "refs": used})
        wf.code("gen_orders", {"slots": len(slots), "orders": len(orders), "kinds": [o["kind"] for o in orders]})
        if not orders:
            return 0
        drafts = await asyncio.gather(*(self._write(wf, o, reader, ref_text) for o in orders), return_exceptions=True)
        cards = []  # (order, versions)
        for o, d in zip(orders, drafts):
            if isinstance(d, BaseException):
                log.info("feed_gen write failed: %r", d)
                continue
            if d:
                cards.append((o, d))
        if not cards:
            return 0
        kept = await self._judge(wf, cards, reader, ref_text, recent)
        t, lang = now(), i18n.effective(self.app)
        with self.db.write() as c:
            for o, v in kept:
                v = {**v, **feed_card.settle(v, lang)}  # 给用户看的那层定稿（还超上限的按句子边界收短），同期刊
                srcs = [next(r for i, r in refs.items() if rid[i] == x) for x in o["refs"]]
                c.execute("INSERT INTO gen_cards(card_id,kind,seed_id,card,refs,chart,priority,state,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                          (new_id("gc"), o["kind"], o["seed"]["item_id"], dumps({k: v.get(k) or ([] if k == "points" else "") for k in FIELDS}),
                           dumps([{"title": r["source"], "url": r["url"], "type": r["format_hint"]} for r in srcs]), dumps(v["chart"]) if v.get("chart") else None,
                           o["seed"]["priority"] or 0.5, "ready", t))
        wf.code("gen_persist", {"kept": len(kept), "written": len(cards)})
        return len(kept)

    async def _write(self, wf: Workflow, o: dict, reader: str, ref_text: dict[str, str]) -> list[dict]:
        order = json.dumps({k: o["order"].get(k) for k in ("angle", "why", "tone", "avoid")}, ensure_ascii=False)
        refs = "\n".join(f"[{r}] {ref_text[r]}" for r in o["refs"])
        # 两层（feed_card）：title / summary / points / kicker / why 给用户看，body_md 是后台层。summary、points 不进 required：没交的按旧卡显示
        lang = i18n.effective(self.app)
        lim = feed_card.limits(lang)
        face = {"summary": S, "points": {"type": "array", "maxItems": lim["points_max"], "items": S}}
        if o["kind"] == "chart":
            point = obj({"x": S, "y": {"type": "number"}})
            chart = {"anyOf": [{"type": "null"}, obj({"type": {"type": "string", "enum": ["line", "bar"]}, "x_label": S, "y_label": S, "unit": S,
                                                         "series": {"type": "array", "items": obj({"name": S, "points": {"type": "array", "items": point}})}})]}
            out = await wf.model(f"gen_chart_{o['slot']}", role="feed_writer", llm_kind="feed.write", schema=obj({
                "kicker": S, "title": S, "chart": chart, "why_did_i_see_this": S,
                "quotes": {"type": "array", "items": obj({"x": S, "y": {"type": "number"}, "ref_id": S, "quote": S})}, **face},
                ["kicker", "title", "chart", "why_did_i_see_this", "quotes"]),
                task=prompts.render("steps/gen_chart", user_block=reader, order=order, refs=refs, card_layer=feed_card.spec(lang)))
            bad = check_chart(out.get("chart"), out.get("quotes") or [], ref_text)
            wf.code(f"chart_check_{o['slot']}", {"ok": bad is None, "reason": bad})
            if bad:
                return []  # 数字对不上原文：整卡不要
            body = "\n".join(f"- {p['x']}：{p['y']}{out['chart'].get('unit') or ''}" for s in out["chart"]["series"] for p in s["points"])
            return [{**out, "body_md": body}]
        ver = obj({"kicker": S, "title": S, "body_md": S, "why_did_i_see_this": S, **face}, ["kicker", "title", "body_md", "why_did_i_see_this"])
        out = await wf.model(f"gen_post_{o['slot']}", role="feed_writer", llm_kind="feed.write", schema=obj({"versions": {"type": "array", "minItems": 1, "maxItems": 2, "items": ver}}),
                             task=prompts.render("steps/gen_post", kind_rule=KIND_RULE[o["kind"]], user_block=reader, order=order, refs=refs,
                                                 card_layer=feed_card.spec(lang), body_min=lim["body_min_chars"], body_max=lim["body_max_chars"]))
        return [v for v in out.get("versions", [])[:2] if (v.get("body_md") or "").strip() and (v.get("title") or "").strip()]

    async def _judge(self, wf: Workflow, cards: list[tuple[dict, list[dict]]], reader: str, ref_text: dict[str, str], recent: str) -> list[tuple[dict, dict]]:
        lines = []
        for i, (o, vs) in enumerate(cards):
            for k, v in enumerate(vs):
                lines.append(f"index {i} version {k}（{o['kind']}，引用 {', '.join(o['refs'])}）：{json.dumps({x: v.get(x) for x in ('title', 'summary', 'points', 'body_md')}, ensure_ascii=False)}")
        used = sorted({r for o, _ in cards for r in o["refs"]})
        review = obj({"index": {"type": "integer"}, "version": {"type": "integer"}, "grounded": {"type": "boolean"}, "on_brief": {"type": "boolean"},
                      "safe": {"type": "boolean"}, "craft": {"type": "integer"}, "novelty": {"type": "integer"},
                      "verdict": {"type": "string", "enum": ["keep", "fix", "drop"]}, "fix": S}, ["index", "version", "verdict"])
        jv = await wf.model("gen_judge", role="feed_judge", llm_kind="feed.judge", kind="judge", schema=obj({
            "reviews": {"type": "array", "items": review}, "picks": {"type": "array", "items": obj({"index": {"type": "integer"}, "pick": {"type": "integer"}})}}),
            task=prompts.render("steps/gen_judge", user_block=reader, cards="\n\n".join(lines), refs="\n".join(f"[{r}] {ref_text[r]}" for r in used), recent=recent))
        rv = {(r["index"], r.get("version", 0)): r for r in jv.get("reviews", []) if isinstance(r.get("index"), int)}
        picks = {p["index"]: p["pick"] for p in jv.get("picks", []) if isinstance(p.get("index"), int)}
        out, fixes, lang = [], [], i18n.effective(self.app)
        for i, (o, vs) in enumerate(cards):
            ok = [k for k in range(len(vs)) if (r := rv.get((i, k))) and r["verdict"] != "drop" and r.get("safe", True) is not False]
            k = picks.get(i, -1)
            if k not in ok:  # 审稿没选或选了 drop 的：退回到能用的里 craft+novelty 最高的
                k = max(ok, key=lambda x: (rv[(i, x)].get("craft") or 0) + (rv[(i, x)].get("novelty") or 0), default=-1)
            if k < 0:
                continue
            r = rv[(i, k)]
            if (r.get("craft") or 3) <= 2:
                continue
            # 给用户看的那层超了上限的，和审稿要改的并进同一次修改；修不回来的入库时按句子边界收短（feed_card.settle）。数据卡不修，直接收短
            over = feed_card.issues(vs[k], lang) if o["kind"] != "chart" else []
            must = r["verdict"] == "fix"
            (fixes if must or over else out).append((i, o, vs[k], "；".join(x for x in (r.get("fix") or "", *over) if x), must))
        wf.code("gen_judge_result", {"cards": len(cards), "keep": len(out), "fix": len([f for f in fixes if f[4]]), "over_limit": len([f for f in fixes if not f[4]])})
        if fixes:
            out += await self._repair(wf, fixes, ref_text)
        return [(o, v) for _, o, v, *_ in out]

    async def _repair(self, wf: Workflow, fixes: list[tuple], ref_text: dict[str, str]) -> list[tuple]:
        """fix 的修一次，修后不再审（同期刊 feed_repair）；数据卡不修（数字改了就要重新核对，直接不要）。
        只是长度超了的（must=False）没修回来就用原稿，入库时收短；审稿要求改的（must=True）没修回来不要。"""
        fixes = [f for f in fixes if f[1]["kind"] != "chart"]
        if not fixes:
            return []
        asis = [f for f in fixes if not f[4]]
        item = obj({"index": {"type": "integer"}, **{k: S for k in FIELDS if k != "points"}, "points": {"type": "array", "items": S}}, ["index", "body_md"])
        try:
            rep = await wf.model("gen_repair", role="feed_writer", llm_kind="feed.write", kind="repair", schema=obj({"items": {"type": "array", "items": item}}),
                                 task=prompts.render("steps/gen_repair", items="\n\n".join(
                                     f"index {i}：{json.dumps({x: v.get(x) for x in FIELDS}, ensure_ascii=False)}\n意见：{fx}"
                                     for i, o, v, fx, _ in fixes), refs="\n".join(f"[{r}] {t}" for r, t in ref_text.items())))
        except StepError:
            return asis
        got = {x["index"]: x for x in rep.get("items", []) if isinstance(x.get("index"), int) and (x.get("body_md") or "").strip()}
        return [(i, o, {**v, **{k: got[i][k] for k in FIELDS if got[i].get(k)}}, fx, must) if i in got else (i, o, v, fx, must)
                for i, o, v, fx, must in fixes if i in got or not must]
