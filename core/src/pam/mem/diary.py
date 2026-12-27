# 日记（照 Today，agent_diary 包）：每晚按当天对话写一篇 agent 视角日记，存 <data_dir>/diary.db。
# 心跳任务 heartbeat-diary 调 run()：写今天 + 补最近 7 天漏的；过去某天自动写的那篇之后又有对话的，次日重写一次（schedule-F4）；RPC diaries.list / diaries.get 给端上，HTTP /v1/diaries 给其他应用。
# 模型走 pam 的 LLMClient（角色 diary_writer，缺省跟 chat），名字取 IDENTITY.md「名字：」和 USER.md「称呼：」。
# 用法：await app.diary.run(trigger="manual")；app.diary.store.list("owner", 30)
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from agent_diary import DiaryGenerator, DiaryStore, PamSource
from agent_diary.generator import day_window

from ..base import design, locale as i18n, schedule as sch
from .. import prompts
from ..chat import user_text
from ..guard import safety
from ..base.rpc_base import Route
from ..store.workspace import identity_fields

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..conf.config import Config

log = logging.getLogger("pam.diary")

OWNER = "owner"  # 单用户
CATCHUP_DAYS = 7


# 日记给用户看的长度（policies/diary.toml [text]，英文实例 [text.en]；docs/design/diary.md）。*_max / *_min 渲染进提示词，
# *_cut 是程序兜底：模型数不准字数，留一点余量，超过才在句子、分句、词的边界收短
ZH = {"title_max_chars": 12, "body_min_chars": 100, "body_max_chars": 200, "body_max_sentences": 4, "title_cut_chars": 18, "body_cut_chars": 300, "summary_chars": 40}
EN = {"title_max_chars": 40, "body_min_chars": 300, "body_max_chars": 600, "body_max_sentences": 4, "title_cut_chars": 60, "body_cut_chars": 900, "summary_chars": 120}
KINDS = ["main", "side"]  # 日记只读他本人说话的会话（policies/diary.toml input.session_kinds）


def limits(lang: str = "zh") -> dict:
    pol = design.policy("diary")
    base = "text.en." if lang == "en" else "text."
    return {k: int(pol.get(base + k, v)) for k, v in (EN if lang == "en" else ZH).items()}


def out(d, lang: str = "zh") -> dict:
    """端上用的一篇（diaries.*）：Today 的形状加 summary——列表卡片上的那一句，取正文开头放得下的整句，出口现算、不入库，旧日记也有。"""
    o = d.to_detail()
    n = limits(lang)["summary_chars"]
    if n > 0 and (cut := user_text.fit(d.diary.strip().split("\n")[0], n, lang, 1)):
        o["summary"] = cut
    o["card"] = card(o, lang)
    return o


def card(o: dict, lang: str = "zh") -> dict:
    """列表卡片上给用户看的那一层：{date, month, title, summary}（端上不再自己从正文里取）。
    有标题就用标题、summary 用 out() 算好的一句；没有标题（旧数据、模型没给）取正文开头一句当标题（去掉句末句号），下一句当 summary；正文也没有，标题为空（端上显示日期）。"""
    lim = limits(lang)
    body = user_text.clean(o.get("diary") or "")
    title = str(o.get("title") or "").strip()
    if title:
        return {"date": o["date"], "month": o["date"][:7], "title": title, "summary": o.get("summary") or ""}
    first = user_text.fit(body, lim["title_cut_chars"], lang, 1)
    lead = first.rstrip("。.")
    stem = first.rstrip("…")
    rest = body[len(stem):].strip() if stem and body.startswith(stem) else ""
    n = lim["summary_chars"]
    return {"date": o["date"], "month": o["date"][:7], "title": lead, "summary": user_text.fit(rest, n, lang, 1) if n > 0 else ""}


def _field(text: str, *keys: str) -> str:
    for k in keys:
        m = re.search(rf"^{k}[：:][ \t]*(\S.*)$", text, re.M)
        if m:
            return m.group(1).strip()
    return ""


class PamDiaryGenerator(DiaryGenerator):
    def __init__(self, app: "App", store: DiaryStore):
        self.app = app
        self.ws = app.ws
        super().__init__(store, PamSource(app.cfg.db_path), llm=None, tz=sch.get_tz(app.cfg.timezone or None))
        self.lang = "zh"

    def refresh_names(self) -> None:
        self.tz = self.app.tasks.tz  # 唯一时区（S-TM-9）：每次写之前按 USER.md 的时区行刷新
        self.agent_name = identity_fields(self.ws.read("IDENTITY.md"))["name"]
        self.user_name = _field(self.ws.read("USER.md"), "称呼", "What to call them", "名字", "Name") or "用户"
        self.lang = i18n.effective(self.app)  # 一个实例一种语言：提示词、材料标签、遮盖符号都跟它，不跟「对话的主要语言」
        self.user_name = self.user_name if self.lang != "en" or self.user_name != "用户" else "the user"
        self.secret_mask = safety.mask(self.lang)  # S-PV-7：日记里遮掉的值按实例语言显示
        self.source.kinds = tuple(design.policy("diary").get("input.session_kinds", KINDS)) or None

    def system_prompt(self) -> str:
        lim = limits(self.lang)
        return prompts.render("steps/diary_write_en" if self.lang == "en" else "steps/diary_write", agent_name=self.agent_name, user_name=self.user_name, no_record=self.app.forget.no_record(),
                              title_max=lim["title_max_chars"], body_min=lim["body_min_chars"], body_max=lim["body_max_chars"],
                              body_sentences=lim["body_max_sentences"])

    def user_prompt(self, day: str, transcript: str) -> str:
        return f"Date: {day}\n\nToday's conversations:\n{transcript}" if self.lang == "en" else super().user_prompt(day, transcript)

    def settle(self, title: str, text: str) -> tuple[str, str]:
        """写库前：标题和正文都给用户直接读，去掉内部记号；超过 *_cut 的在句子、分句、词的边界收短，不截成半个词。
        再过一遍密钥兜底（M-08 登记表里的 diary.db）：模型写出来的正文没人核，值命中就换成实例语言的占位（话留着，值不留），
        diary.db 是用户直接读的文件，也是备份包里带出去的东西。"""
        from .memory_guard import scrub_text

        lim = limits(self.lang)
        title = user_text.fit(user_text.clean(title), lim["title_cut_chars"], self.lang, 1).rstrip("。.")
        body = user_text.fit(user_text.strip_internal(text).strip(), lim["body_cut_chars"], self.lang)
        body, n = scrub_text(body, getattr(self, "secret_mask", "***"))
        if n:
            log.warning("日记：正文里有 %d 处命中密钥兜底，写库前换成了占位", n)
        if not body.strip():
            return title, body  # 全被遮掉：这篇当没写成（下面 generate 按空正文处理）
        return title, body

    def known_secrets(self) -> set[str]:
        return set(self.app.redactor.values())  # S-PV-10 登记过的密钥精确值

    async def complete(self, messages: list[dict]) -> str:
        from ..model import kind_call
        from ..model.llm_kinds import kind_cfg
        from . import privacy_scope

        cfg = kind_cfg(self.app, "diary.write")  # temperature 0.7 等现状值在 llm_kinds 的登记里；每次现取，改配置立即生效
        # 日记模型输入边界：当天 transcript 在 messages 里，发出去前按当前 PrivacyScope 逐句剔除；策略读坏 fail closed。
        messages = privacy_scope.load(self.app).scrub_messages(messages)
        res = await kind_call.chat(self.app.llm, cfg, messages, role="diary_writer")
        # 模型没给正文时 LLM 层会拿推理过程顶上当 text（from_reasoning）：日记不能用它，返回空 → generate 当这天没写成
        return "" if res.from_reasoning else res.text


class Diary:
    def __init__(self, app: "App", cfg: "Config", bus: "EventBus"):
        self.app = app
        self.bus = bus
        self.store = DiaryStore(cfg.data_dir / "diary.db")
        self.gen = PamDiaryGenerator(app, self.store)

    def close(self) -> None:
        """关 diary.db（可重复调用）：lifecycle 没有 diary 服务，由 App.close 兜底收尾。"""
        self.store.close()

    async def generate(self, day: str, *, force: bool = False, auto: bool = False):
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("date 必须是 YYYY-MM-DD 格式的有效日期") from None
        self.gen.refresh_names()
        diary = await self.gen.generate(OWNER, day, force=force, auto=auto)
        if diary is not None:
            self.bus.emit("diaries.updated", {"date": day})
        return diary

    async def run(self, trigger: str = "manual") -> dict:
        self.gen.refresh_names()
        now = datetime.now(self.gen.tz)
        written, failed = [], []
        for i in range(CATCHUP_DAYS, -1, -1):
            day = (now - timedelta(days=i)).date().isoformat()
            force = False
            if old := self.store.get(OWNER, day):
                # 已有的不覆盖（D-PRO-31：手动生成的那篇留着）。唯一例外（schedule-F4）：过去某天那篇是到点自动写的，
                # 写完之后当天又有对话（22:00 之后才聊的），次日重写一次；重写后 generated_at 落在第二天，不会再重写
                if i == 0 or not self._late_talk(day, old.generated_at):
                    continue
                force = True
            try:
                if await self.generate(day, force=force, auto=True):
                    written.append(day)
            except Exception as e:  # 单天失败不影响其他天  # noqa: BLE001  既有异常边界，吞错数量由 ratchet_swallow 限制
                failed.append({"date": day, "error": str(e)[:200]})
        return {"trigger": trigger, "written": written, "failed": failed}

    def _late_talk(self, day: str, generated_at: str) -> bool:
        """这天那篇是到点自动写的，并且写完之后、这天结束之前还有对话：次日该重写一次。手动生成的（auto=0）一律不动。"""
        if not self.store.is_auto(OWNER, day):
            return False
        try:
            written_at = datetime.fromisoformat(generated_at.replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            return False
        _, day_end = day_window(day, self.gen.tz)
        return written_at < day_end and bool(self.gen.source.messages_between(written_at, day_end))


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError

    # ---------- 日记（照 Today /v1/diaries：字段 date/title/diary/generatedAt，按日期倒序，游标=上一页最后一篇的 date） ----------
    async def diaries_list(p: dict, conn) -> dict:
        limit = p.get("limit", 30)
        if not isinstance(limit, int) or not 1 <= limit <= 90:
            raise RpcError("bad_request", "limit 必须是 1..90 的整数")
        items, cursor, more, total = app.diary.store.list(OWNER, limit, p.get("cursor") or None)
        lang = i18n.effective(app)
        return {"diaries": [out(d, lang) for d in items], "next_cursor": cursor, "has_more": more, "total": total}

    async def diaries_get(p: dict, conn) -> dict:
        d = app.diary.store.get(OWNER, str(p.get("date", "")))
        if not d:
            raise KeyError("这篇日记不存在")
        return {"diary": out(d, i18n.effective(app))}

    async def diaries_generate(p: dict, conn) -> dict:
        """手动写某天（默认今天）；当天没有对话返回 diary=null。"""
        day = str(p.get("date") or app.diary.gen.today())
        d = await app.diary.generate(day, force=bool(p.get("force", True)))
        return {"diary": out(d, i18n.effective(app)) if d else None}

    return [
        Route("diaries.list", diaries_list, owner="U25-entry-shell", kind="read"),
        Route("diaries.get", diaries_get, owner="U25-entry-shell", kind="read"),
        Route("diaries.generate", diaries_generate, owner="U25-entry-shell", kind="write"),
    ]


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（没有 pam.db 的表，管日记模块自己的 diary.db，和 memory/ 下的记忆日记不是一处）：写到这件事的句子换成占位。
    备份包里的 diary.db 不重写；恢复后按 forget_block 再删（forget_block.reapply）。"""
    store = getattr(getattr(app, "diary", None), "store", None)
    if scope.archive or store is None or not hasattr(store, "scrub") or not scope.matching:
        return {}
    n = store.scrub(scope.line_scrub)
    return {"diary": n} if n else {}
