# 系统预设目标「持续完善用户画像」（loops.PRESETS["portrait"]，docs/design/loop.md「系统预设目标」）的工作段。
# 读图本身在摄取链路里（ingest/images.py、summarize：设备挑一小批传上来，Core 一张一次模型调用读成条目，docs/design/portrait.md §A）；
# 这里给它接上 loop：有新图就醒、积压没读完就闲时接着读（不等摘要的去抖和五分钟一拍）、各来源读到哪记在这个目标的工作状态里，
# 前台让路、总暂停、重启续跑、运行记录都由 loop 管。复核（memory_review，§C.5）装上了就作为第二段，接管它的内置作业。
# 用法：install(app)（App 装配时，在 ingest 和摘要之后）；画像页 / 目标页读 app.loops.segment_state("portrait", "images")。
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from ..base import locale as i18n
from ..store.db import write_off_loop

if TYPE_CHECKING:
    from ..app import App
    from ..tasking.loops import Round

log = logging.getLogger("pam.portrait_loop")
PRESET = "portrait"
REVIEW_JOB = "heartbeat-memory-review"


def image_sources(app: "App") -> list[str]:
    """登记过的图片内容源（android.screenshots、mac.pictures …，ingest.images.is_source）。"""
    from ..ingest import images

    return [r["source"] for r in app.db.all("SELECT source FROM ingest_sources ORDER BY source") if images.is_source(r["source"])]


def counts(app: "App") -> dict[str, dict]:
    """各图片源在 Core 这边：收到几张、读过几张、因为敏感 / 读不了跳过几张、还在排队几张；设备报的进度（读到第几张、共几张、在等什么）一并带上。"""
    from ..ingest import images

    out = {}
    for src in image_sources(app):
        r = app.db.one("SELECT COUNT(*) AS n, SUM(summarized_at IS NULL) AS pend, SUM(entities LIKE ?) AS skip FROM observations WHERE source=?",
                       (f'%"{images.SKIPPED}"%', src))
        n, pend, skip = int(r["n"] or 0), int(r["pend"] or 0), int(r["skip"] or 0)
        c = {"got": n, "read": n - pend - skip, "skipped": skip, "pending": pend}
        dev = app.db.one("SELECT cursor FROM ingest_sources WHERE source=?", (src,))
        try:
            cur = json.loads(dev["cursor"] or "{}") if dev else {}
        except ValueError:
            cur = {}
        if "total" in cur:
            c["device_total"] = int(float(cur.get("total") or 0))
        if cur.get("state"):
            c["device_state"] = str(cur["state"])
        out[src] = c
    return out


def progress_text(app: "App", per: dict[str, dict]) -> str:
    lang = i18n.effective(app)
    fs = getattr(app, "first_screen", None)
    parts = []
    for src, c in per.items():
        if not c["got"]:
            continue
        name = fs.label(src) if fs is not None else src
        key = "loop.portrait.images.line_pending" if c["pending"] else "loop.portrait.images.line"
        parts.append(i18n.t(key, lang, name=name, read=c["read"], skipped=c["skipped"], pending=c["pending"]))
    return i18n.t("loop.portrait.images.sep", lang).join(parts)


async def images_segment(app: "App", rnd: "Round") -> str:
    """一圈：有排队的图就让摘要读一小批（每个源最多几批，见 summarize.image_*），读完记各来源读到哪；还有就马上接着，读完了等新图。"""
    ing = getattr(app, "ingest", None)
    summ = getattr(app, "ingest_summarizer", None)
    if ing is None or summ is None or not ing.on():
        rnd.wake("new_data")
        return ""
    before = await write_off_loop(counts, app)
    pending = sum(c["pending"] for c in before.values())
    if pending and await rnd.pause_point():
        await summ.run_now()
    after = await write_off_loop(counts, app)
    left = sum(c["pending"] for c in after.values())
    done = sum(c["read"] + c["skipped"] for c in after.values()) - sum(c["read"] + c["skipped"] for c in before.values())
    prev = (rnd.state.get("cursor") or {}).get("sources")
    if left and done > 0:
        rnd.wake("now")  # 积压没读完、这一批读成了：闲时接着读
    elif left:
        rnd.wake("10m")  # 有排队的但这一圈没读成（让路、额度、模型不可用）：过一会儿再看，不空转
    else:
        rnd.wake("new_data")
    if after == prev:
        return ""  # 和上一圈一样：没事可做（不算没进展）
    lang = i18n.effective(app)
    text = progress_text(app, after)
    rnd.save(progress=text, cursor={"sources": after},
             next=i18n.t("loop.portrait.images.next_more" if left else "loop.portrait.images.next_new", lang))
    if done > 0:
        return i18n.t("loop.portrait.images.note", lang, n=done, left=left)
    return text


async def review_segment(app: "App", rnd: "Round") -> str:
    """一圈：复核一小批（重读没读成的图、拿新条目复核旧结论、合并重复，memory_review.run）。还有该复核的就接着，没有就过一阵再看。"""
    rev = getattr(app, "memory_review", None)
    if rev is None or not await rnd.pause_point():
        return ""
    out = await rev.run(trigger="loop") or {}  # pipeline.Workflow.end：{outcome, summary}
    outcome, note = str(out.get("outcome") or ""), str(out.get("summary") or "").strip()
    if outcome == "failed":
        raise RuntimeError(note or "memory review failed")
    every = str(rev_policy("schedule", "interval@20m")).split("@", 1)[-1]
    if outcome in ("deferred", "idle", "") or not note:
        rnd.wake(every)
        return ""
    total = int((rnd.state.get("cursor") or {}).get("rounds") or 0) + 1
    rnd.save(progress=note[:300], cursor={"rounds": total})
    rnd.wake(every)
    return note[:300]


def rev_policy(key: str, default):
    from ..base import design

    return design.policy("memory").get(f"review.{key}", default)


def install(app: "App") -> None:
    loops = app.loops
    loops.register_segment(PRESET, "images", images_segment, sources=lambda: image_sources(app), applies=lambda: bool(image_sources(app)))
    if getattr(app, "memory_review", None) is not None:
        loops.register_segment(PRESET, "review", review_segment, replaces=[REVIEW_JOB])
