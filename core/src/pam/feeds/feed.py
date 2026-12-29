# Feed 管线（逆向 E3，按 E0 骨架）：brief（feed prompt，可多个具名）+ taste summary（Love/Discuss/主聊天）→ plan beats+查询
# → 采集候选（web_search；可选 aha-radar；relay 状态）→ 无材料结束 → 唯一 writer 每帖新写（beat/stake_type/act_by/why）
# → 独立 judge（有据/新写）→ fix 的修一次 → 代码校验来源 → 有用性排序 → 存 edition(kind, day) → feed.updated。
# 交互：reaction、seen、delete unit、discuss（以 unit 为上下文开对话）。模型工具 feed（tools/feed）另用 start/status/search/recent/add_unit/update_unit/reorder/reset_prompt。
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import urljoin

import httpx

from ..base import design, locale as i18n
from . import feed_card
from .. import prompts
from ..conf import switches
from ..chat import user_text
from ..store.db import dumps, new_id, now
from ..store.events import FEED_UPDATED
from ..store.tables import USER_DELETED  # units.deleted 的口径登记在数据面（store/tables.py）：遗忘执行器按同一个值守
from ..jobs import bg as jobs_bg
from ..jobs.pipeline import S, StepError, Workflow, obj, fail_running
from ..tools.web.backend import web_search

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..conf.config import Config
    from ..store.workspace import Workspace
    from ..store.events import EventBus

log = logging.getLogger("pam.feed")
# update：后台按新内容和闲时写的一期（refresh）；morning / midday / evening 是以前按固定时刻写的旧期，库里还有、照常显示
KINDS = ("update", "morning", "midday", "evening", "adhoc", "fill")
SIGNALS = ("more", "less", "neutral")
TARGETS = ("card", "topic", "format", "source", "style")
MENTION_KINDS = ("interest", "avoid", "temporary", "watch")


# 旧帖和手工帖可带操作提醒；来源疑点不当作提醒，包含两者的整句也不保留。
_HEDGE = re.compile(
    r"核实|核验|证实|不确定|(?:未(?:能|经|获|被)?|待|无法|没)(?:确认|验证)|待核对|"
    r"仅供参考|镜像页|旧文档|二手转述|以.{0,16}为准|"
    r"\b(?:unverified|unconfirmed|not (?:yet )?(?:verified|confirmed)|for reference only|old docs?|mirror site)\b", re.I)
_REMINDER = re.compile(
    r"截止|到期|过期|请在|请于|(?:之前|以前|前)(?:请|先|务必|记得|确认|核对|检查|提交|完成|备份|保存|更新|报名|申请|支付)|"
    r"^(?:务必|记得|别忘了|不要|切勿|请勿|请先|备份|保存|提交|检查)|"
    r"\b(?:before|deadline|expires?|due by|submit by|back up|remember to|do not)\b", re.I)


def clean_hint(v) -> str:
    """只保留单行的操作或截止提醒。"""
    s = str(v or "").strip()
    return s if s and len(s.splitlines()) == 1 and not _HEDGE.search(s) and _REMINDER.search(s) else ""


# 没写过动态指令时用的默认指令（用户在动态页可随时改）；USER.md / 目标里有内容时会拼在后面
# 默认指令不点名哪个领域：写什么从他的记忆、目标和最近在做的事来（选题那一步看得到），都没有就由模型定
DEFAULT_BRIEF = "按我平时关心的事给我写动态：和我在做的事、我的目标直接相关的新进展优先，其次是我平时关心的领域里值得一看的新进展；每条讲清对我有什么用，不要标题党。"
OLD_DEFAULT_BRIEF = "按我平时关心的事给我写动态：和我在做的事、我的目标直接相关的新进展优先，其次是科技与 AI 领域值得一看的新闻；每条讲清对我有什么用，不要标题党和融资快讯。"


REFRESH_ASKED = "feed.refresh_asked_at"  # kv：后台上一次让选题判断要不要写的时间（防抖用，写没写都记）
MANUAL_ORDER = "feed.manual_order:"  # kv：手动排过顺序的期（feed.reorder），show() 不再按有用性重排
RECENT_TITLES = 40  # 给选题和写作看的「最近已写过的标题」条数（篇幅上限，不按天数）；入库时标题一模一样的也只和这一份比


def title_key(t: str | None) -> str:
    """标题去重用（0.3.9.1：同一天两期晚报出了两张标题一字不差的卡）：去掉空白和标点、转小写。"""
    return re.sub(r"[\W_]+", "", t or "").lower()


def _reaction_format(u: dict) -> str:
    """这张卡是「什么形态」（表情解读时给模型看的一列）。有配图 / 视频就按 attachment 的 kind 说，
    没有就按 origin 说它是纯文：以前把 origin == "generated" 写死成「图文」，模型读到的形态是反的（台账 A1）。"""
    att = u.get("attachment")
    if att:
        try:
            a = json.loads(att) if isinstance(att, str) else att
        except ValueError:
            a = None
        kind = a.get("kind") if isinstance(a, dict) else None
        return {"video": "视频", "chart": "数据图"}.get(kind, "图文")
    return {"generated": "期刊纯文", "harvest": "搜集纯文", "gen": "AI生成"}.get(u.get("origin") or "", u.get("origin") or "")


# 审稿流程的内部话（旧数据）：「这帖没过审稿…」「这站没过审…」「因为这期其余都被拒才保留」「did not pass review」
_REVIEW_TALK = re.compile(r"没过审|审稿|其余都被拒|被拒才保留|did not pass review|rest of this edition was rejected", re.I)


def dedupe_sources(srcs: list[dict]) -> list[dict]:
    """同一篇来源只留一条（MC17：同一个 URL、或同标题的转载被拼成一长串）。按 URL（去掉协议、末尾斜杠、#）和标题判。"""
    out, seen = [], set()
    for s in srcs or []:
        if not isinstance(s, dict):
            continue
        url = re.sub(r"^https?://(www\.)?|/+$|#.*$", "", str(s.get("url") or "").strip().lower())
        keys = {k for k in (url and "u:" + url, title_key(s.get("title")) and "t:" + title_key(s.get("title"))) if k}
        if keys and keys & seen:
            continue
        seen |= keys
        out.append(s)
    return out


def _unit_fields(fields: dict) -> dict:
    """模型能写的帖子字段；act_by 只收 YYYY-MM-DD（和生成管线一样），其余转成去空白的字符串。"""
    out = {}
    for k in Feed.UNIT_FIELDS:
        if k in fields and fields[k] is not None:
            v = str(fields[k]).strip()
            if k == "act_by" and v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                raise ValueError("act_by 要写成 YYYY-MM-DD")
            out[k] = clean_hint(v) if k == "verify_hint" else v
    return out


class FeedUnavailable(Exception):
    """这一期没生成出来的原因（给用户看的话，不带内部 id 和命令）。"""

    def __init__(self, message: str = "", *, cancelled: bool = False):
        super().__init__(message)
        self.cancelled = cancelled
STAKES = ["none", "money", "time", "health", "work", "relationship"]
DROP_REASONS = ["ungrounded", "off_brief", "copied"]
COPY_OVERLAP = 0.5  # judge 判 copied 时，正文 8 字片段在所引材料里出现的比例低于这个值就不认，改回 keep


def overlap(body: str, source: str, n: int = 8) -> float:
    """正文里长度 n 的字符片段（去空白、小写）有多少比例原样出现在材料里；用来核对 judge 的"照抄"判定。"""
    b = re.sub(r"\s+", "", body or "").lower()
    src = re.sub(r"\s+", "", source or "").lower()
    grams = {b[i:i + n] for i in range(max(0, len(b) - n + 1))}
    return sum(g in src for g in grams) / len(grams) if grams else 0.0


# ---------- 今日动态的头图（attachment = {"kind": "hero", "src": url}） ----------
# 端上 FeedMedia 早就支持 hero（无下载按钮、加载失败自动隐藏）：这里只负责把图找出来，找不到就算了，绝不让配图挡住这一期。
HERO_MAX = 6             # 每期最多配几张（和 feed_max_units 同一量级：再多也不值当多发请求）
HERO_TIMEOUT_S = 4.0     # 一张卡的配图预算（抓前 64 KB 就停）
HERO_BYTES = 64 << 10

_META_TAG = re.compile(r"(?is)<meta\b[^>]*>")
_META_ATTR = re.compile(r"""(?is)([a-z:-]+)\s*=\s*["']([^"']*)["']""")
_OG_NAMES = ("og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src")


def _is_https(u) -> bool:
    return isinstance(u, str) and u.strip().lower().startswith("https://")


def _og_image(page: str, base: str) -> str | None:
    """HTML 里的 og:image / twitter:image（相对地址按页面地址补全、http 补成 https），没有就 None。"""
    for tag in _META_TAG.finditer(page or ""):
        attrs = {k.lower(): v for k, v in _META_ATTR.findall(tag.group(0))}
        if (attrs.get("property") or attrs.get("name") or "").strip().lower() not in _OG_NAMES:
            continue
        u = html.unescape((attrs.get("content") or "").strip())
        if not u or u.startswith("data:"):
            continue
        u = urljoin(base, u)
        if u.startswith("http://"):
            u = "https://" + u[len("http://"):]
        if _is_https(u):
            return u
    return None


async def _hero_from_page(url: str, cfg) -> str | None:
    """来源网页里的 og:image / twitter:image。出网规矩和 web_fetch 同一条：配了出口代理就走代理（国内直连打不开的站也能取图），
    没配就 check_public → runtime.pinned_http 钉住校验过的 IP，每一跳重定向都重新校验（公网页面 302 到内网也拦）。
    网页里的地址可能是本机 / 内网 / 云元数据，不许裸 httpx.get。只读前 64 KB、总超时 4 s，任何失败都当没有图。"""
    from ..runtime.pinned_http import pinned_transport
    from ..tools.web import backend

    proxy = (cfg.egress_proxy or "").strip() or None
    fail_ok = proxy is not None  # 有出口代理才允许「本机解析不出来」放行（出口机会重新解析），同 web_fetch
    deadline = time.monotonic() + HERO_TIMEOUT_S
    for _ in range(3):  # 跟几次重定向
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        try:
            pin = await backend.check_public(url, fail_ok)
        except backend.FetchBlocked as e:
            log.info("feed hero: 不抓 %s（%s）", url, e)
            return None
        kw: dict = {"timeout": httpx.Timeout(left, connect=min(left, 2.0)), "follow_redirects": False,
                    "headers": {"User-Agent": "Mozilla/5.0 (Macintosh) FamiliarFeed/0.1"}}
        if proxy:  # 和 web_fetch 一致：配了出口代理就一律走代理（否则国内直连打不开的站配图基本不生效）
            kw["proxy"] = proxy
        elif pin is not None:
            kw["transport"] = pinned_transport(pin)  # 连校验过的 IP，Host / TLS SNI 仍是名字
            kw["trust_env"] = False  # 不认环境代理：否则「连这个 IP」会变成「连代理」
        try:
            async with httpx.AsyncClient(**kw) as c:
                async with c.stream("GET", url) as r:
                    if pin is not None and not proxy and (why := backend.peer_verdict(r, pin)):  # 直连时核对对端确实是校验过的那个地址
                        log.info("feed hero: 不抓 %s（%s）", url, why)
                        return None
                    loc = r.headers.get("location") if r.is_redirect else None
                    if loc:
                        url = urljoin(url, loc)  # 不读体直接换下一跳：read() 会把重定向响应整个吃进内存（64 KB 上限就白设了）
                        if not re.match(r"(?i)^https?://", url):
                            return None
                        continue
                    if r.status_code >= 400:
                        return None
                    buf = bytearray()
                    async for chunk in r.aiter_bytes():
                        buf += chunk[: max(0, HERO_BYTES - len(buf))]  # 只留前 64 KB，后面的块直接丢
                        if len(buf) >= HERO_BYTES:
                            break
        except (httpx.HTTPError, OSError, ValueError) as e:
            log.info("feed hero: 抓 %s 失败（%s: %s）", url, type(e).__name__, e)
            return None
        if deadline - time.monotonic() <= 0:  # 正文拿到了但时间用完了：不再解析（正则对超大页面是同步的，会占事件循环）
            return None
        return _og_image(buf.decode("utf-8", "ignore"), url)
    return None


def usefulness(u: dict, today: str) -> tuple:
    """近三天的有用性排序（H2）：截止临近要行动的在前，没看过的其次，其余按原顺序；截止已过的沉底。"""
    act = u.get("act_by") or ""
    if act and act < today:
        tier = 3
    elif act:
        tier = 0
    elif not u.get("seen_at"):
        tier = 1
    else:
        tier = 2
    return (tier, act or "", u.get("position") or 0)


class Feed:
    def __init__(self, app: "App", db: "DB", cfg: "Config", ws: "Workspace", bus: "EventBus"):
        self.app = app
        self.db, self.cfg, self.ws, self.bus = db, cfg, ws, bus
        self._inflight: asyncio.Task | None = None  # 同一时间只跑一期：定时、自动、手动共用
        self._halt_why: str | None = None  # halt() 取消写作时记下原因，写作任务收尾时写进 job.progress(failed)
        self._pending_cancel: FeedUnavailable | None = None
        self._auto_tried_at = 0.0
        with self.db.write() as c:  # 以前程序替他写的默认指令点了「科技与 AI」：开头那句还是原样的换成不点名领域的，他自己加的话留着
            c.execute("UPDATE feed_prompts SET prompt = ? || substr(prompt, ?) WHERE substr(prompt, 1, ?) = ?",
                      (DEFAULT_BRIEF, len(OLD_DEFAULT_BRIEF) + 1, len(OLD_DEFAULT_BRIEF), OLD_DEFAULT_BRIEF))

    # ---------- prompt ----------
    def set_prompt(self, prompt: str, name: str = "default") -> dict:
        t = now()
        row = self.db.one("SELECT prompt_id, prompt FROM feed_prompts WHERE name=?", (name,))
        changed = not row or row["prompt"].strip() != prompt.strip()  # H2：重新保存同样的文字不触发新帖
        with self.db.write() as c:
            if row:
                c.execute("UPDATE feed_prompts SET prompt=?, enabled=1, updated_at=? WHERE name=?", (prompt, t, name))
                pid = row["prompt_id"]
            else:
                pid = new_id("fp")
                c.execute("INSERT INTO feed_prompts(prompt_id,name,prompt,created_at,updated_at) VALUES(?,?,?,?,?)", (pid, name, prompt, t, t))
        self.bus.emit(FEED_UPDATED, {"prompt_id": pid, "change": "prompt_updated", "changed": changed})
        return {**self.get_prompt(name), "changed": changed}

    def get_prompt(self, name: str = "default") -> dict | None:
        return self.db.one("SELECT * FROM feed_prompts WHERE name=?", (name,))

    def prompts(self) -> list[dict]:
        return self.db.all("SELECT * FROM feed_prompts ORDER BY created_at")

    def ensure_default_prompt(self) -> dict:
        """默认指令：DEFAULT_BRIEF + USER.md 里填了的「在意的事」+ 进行中的目标。写进 feed_prompts(name=default)，之后用户在动态页能看到和改。"""
        row = self.get_prompt("default")
        if row:
            return row
        self.set_prompt(self.default_brief(), name="default")
        return self.get_prompt("default")

    def default_brief(self) -> str:
        """默认指令的文字（ensure_default_prompt 和 reset_prompt 共用）。"""
        user = "\n".join(ln.strip() for ln in re.sub(r"<!--.*?-->", "", self.ws.read("USER.md") or "", flags=re.S).splitlines()
                         if ln.strip() and not ln.lstrip().startswith("#") and not re.fullmatch(r"[^：:]{1,8}[：:]\s*", ln.strip()))
        goals = "、".join(g["title"] for g in self.app.goals.own("active")[:5])
        return DEFAULT_BRIEF + (f"\n我在意的事：{user[:400]}" if user else "") + (f"\n我的目标：{goals}" if goals else "")

    def reset_prompt(self, name: str = "default") -> dict:
        """恢复默认指令（feed.reset_brief）：只换文字，不删行（旧期刊按 prompt_id 关联着）。"""
        return self.set_prompt(self.default_brief(), name=name)

    def auto_bootstrap_instructions(self) -> dict:
        """指令为空时建一条可编辑的默认指令（feed.status 工具发现没有指令时调）。
        不再按「2 个以上目标 / 3 条以上记忆」另建目标、兴趣两条指令（D-10）：他有哪些目标、记着什么，选题那一步每期都看得到，这期写不写目标进展、写不写兴趣由它定。"""
        if self.prompts():
            return {"prompts": [{"name": p["name"], "prompt": p["prompt"]} for p in self.prompts()], "bootstrapped": False}
        self.set_prompt(self.default_brief(), name="default")  # DEFAULT_BRIEF + USER.md 在意的事 + 进行中目标
        return {"prompts": [{"name": p["name"], "prompt": p["prompt"]} for p in self.prompts()], "bootstrapped": True, "created": ["default"]}

    def _memories(self, prompt: str) -> list[dict]:
        # 模板文字会占满中文查询的前 40 个词。没有具体检索词时按时间取可见记忆。
        query = prompt.removeprefix(DEFAULT_BRIEF).strip()
        if query:
            return self.app.memory.search(query, top_k=5)
        return self.app.memory.search("", top_k=5, since=now() - 7 * 86400)

    def personal_material(self, notes: list[dict]) -> list[dict]:
        """搜索完全无结果时，在选题已读的记忆和目标之外，加上最近主聊天。"""
        msgs = self.db.all("SELECT content FROM messages WHERE session_id='main' AND role='user' AND content!='' AND created_at>=?"
                           " AND (meta NOT LIKE '%\"hidden\": true%' AND meta NOT LIKE '%\"hidden\":true%') ORDER BY created_at DESC LIMIT 8", (now() - 7 * 86400,))
        return notes + [{"type": "chat", "title": "你最近聊到", "url": "", "text": m["content"][:400]} for m in msgs]

    def delete_prompt(self, name: str) -> None:
        with self.db.write() as c:
            c.execute("DELETE FROM feed_prompts WHERE name=?", (name,))
        self.bus.emit(FEED_UPDATED, {"name": name, "change": "prompt_deleted"})

    # ---------- 生成 ----------
    AUTO_STALE_S = 24 * 3600   # 最近一期早于这个就自动补一期
    AUTO_RETRY_S = 10 * 60     # 自动补失败后多久再试

    def generating(self) -> bool:
        return bool(self._inflight and not self._inflight.done())

    def halt(self, why: str) -> bool:
        """关掉动态（modules/halt.py）：正在写的那一期立刻停，不写完、不再花模型。返回有没有停掉一期。"""
        if not self.generating():
            return False
        # 只取消；收尾由写作任务自己在 _generate 的 except 里做（按它自己开的 Workflow 收，不按名字收别的）
        self._halt_why = why
        self._inflight.cancel()
        return True

    def auto_start(self, background) -> bool:
        """打开动态页时调用：24 h 内没有一期、也没在生成，就在后台自动写一期（用户不用点「生成一期」）。返回是否在生成。"""
        if self.generating():
            return True
        last = self.db.one("SELECT MAX(generated_at) AS t FROM editions WHERE kind!='fill'")  # 无限流的 fill 期不算一期
        if last and last["t"] and now() - last["t"] < self.AUTO_STALE_S:
            return False
        if now() - self._auto_tried_at < self.AUTO_RETRY_S:
            return False
        self._auto_tried_at = now()
        # shield 只隔离调用者的取消。实际生成任务由本实例登记，关库前才能一起收尾。
        self._inflight = self.app.job_manager.spawn(self._generate_task("adhoc", None, "auto"), name="feed.generate")

        async def run():
            try:
                outcome = await asyncio.shield(self._inflight)
            except FeedUnavailable as e:
                log.info("feed auto: %s", e)
            else:
                if isinstance(outcome, FeedUnavailable):
                    log.info("feed auto: %s", outcome)
        background(run())
        return True

    async def beat(self, background, on, has_model) -> None:
        """一拍（jobs/boot 登记的 feed_beat）：读还没读的主聊天偏好；24 h 内没有一期且有可用模型就开写；无限流的池子低了就再采。读接口不再顺手做这些。
        on(模块名)：模块开着没有；has_model()：有没有能用的模型来源。"""
        if on("feed") and switches.on("feed"):
            try:
                await self.read_mentions()
            except Exception as e:  # noqa: BLE001
                log.info("feed mention_read skipped: %s", e)
            if has_model():
                self.auto_start(background)
        if on("feed_stream"):
            from .feed_stream import LOW_WATER

            fs = self.app.feed_stream
            if fs.pool_size() < LOW_WATER:
                fs.start_harvest()

    def start(self, kind: str = "adhoc", trigger: str = "manual") -> bool:
        """后台开写一期（feed.regenerate 工具）：已经在写就不再开，返回 False。失败只记日志（端上看 job.progress）。"""
        if kind not in KINDS or kind == "fill":
            raise ValueError("kind 只能是 adhoc / update")
        if self.generating():
            return False
        self._inflight = self.app.job_manager.spawn(self._generate_task(kind, None, trigger), name="feed.generate")
        return True

    def new_signals(self, since: float) -> str:
        """上一期之后他这边新增了什么（主聊天里他说的话、新记下的记忆、目标进展、说过想看 / 不想看、改过动态指令），一行一类，没有的不列。
        只查库，是给选题那一步的事实：值不值得写新一期由它判断（HARD-RULES D-01）。"""
        q = [("他在主聊天里说了 {n} 句话", "SELECT COUNT(*) AS n FROM messages WHERE session_id='main' AND role='user' AND content!='' AND created_at>?"
              " AND (meta NOT LIKE '%\"hidden\": true%' AND meta NOT LIKE '%\"hidden\":true%')"),
             ("新记下 {n} 条关于他的记忆", "SELECT COUNT(*) AS n FROM memory_claims WHERE created_at>?"),
             ("他的目标有 {n} 条新进展", "SELECT COUNT(*) AS n FROM goal_updates WHERE effective_at>?"),
             ("他提到想看或不想看什么 {n} 次", "SELECT COUNT(*) AS n FROM feed_mentions WHERE created_at>?"),
             ("他改过动态指令", "SELECT COUNT(*) AS n FROM feed_prompts WHERE updated_at>?")]
        got = [(text, int((self.db.one(sql, (since,)) or {}).get("n") or 0)) for text, sql in q]
        return "\n".join(f"- {text.format(n=n)}" for text, n in got if n) or "（没有）"

    def refresh_due(self) -> str | None:
        """后台现在能不能去看要不要写新一期（policies/feed.toml [refresh]）：返回先不看的原因，None = 可以。
        这里只管调度：正在写、夜里、他在前台、刚看过（防抖）。有没有值得写的不在这里判，交给选题那一步（HARD-RULES D-01）。"""
        pol = design.policy("feed")
        if self.generating():
            return "generating"
        t = now()
        hm = datetime.fromtimestamp(t, self.app.tasks.tz).strftime("%H:%M")
        qs, qe = str(pol.get("refresh.quiet_start", "23:00")), str(pol.get("refresh.quiet_end", "07:00"))
        if qs != qe and ((qs <= hm or hm < qe) if qs > qe else (qs <= hm < qe)):
            return "quiet_hours"
        if self.app.background.foreground(float(pol.get("refresh.idle_seconds", 300))):
            return "foreground"
        last = max(self._last_edition(), float(self.db.kv_get(REFRESH_ASKED) or 0))
        if last and t - last < float(pol.get("refresh.min_gap_minutes", 60)) * 60:
            return "too_soon"
        return None

    def _last_edition(self) -> float:
        return float((self.db.one("SELECT MAX(generated_at) AS t FROM editions WHERE kind!='fill'") or {}).get("t") or 0)

    async def refresh(self, trigger: str = "scheduled") -> dict:
        """heartbeat-feed-refresh：能看的时候让选题那一步判断要不要写（kind=update）。它说没有值得写的就不写，回 {skipped: nothing_new}。
        第一期（还没写过）直接写。"""
        why = self.refresh_due()
        if why:
            return {"skipped": why}
        self.db.kv_set(REFRESH_ASKED, str(now()))
        r = await self.generate(kind="update", trigger=trigger, since=self._last_edition() or None)
        return r if any(e.get("edition_id") for e in r["editions"]) else {"skipped": next((e["skipped"] for e in r["editions"] if e.get("skipped")), "nothing_new")}

    def status(self) -> dict:
        """今天几期、下一次检查什么时候（内置 heartbeat-feed-refresh 任务）、是不是正在写。"""
        tz = self.app.tasks.tz
        fmt = lambda t: datetime.fromtimestamp(t, tz=tz).strftime("%Y-%m-%d %H:%M") if t else None  # noqa: E731
        today = datetime.now(tz).strftime("%Y-%m-%d")
        eds = self.db.all("SELECT e.edition_id, e.kind, e.generated_at, (SELECT COUNT(*) FROM units u WHERE u.edition_id=e.edition_id AND u.deleted=0) AS units"
                          " FROM editions e WHERE e.kind!='fill' AND e.day=? ORDER BY e.generated_at", (today,))
        nxt = self.db.one("SELECT prompt AS kind, next_run_at FROM tasks WHERE job_id LIKE 'heartbeat-feed-%' AND enabled=1 AND next_run_at IS NOT NULL"
                          " ORDER BY next_run_at LIMIT 1")
        return {"today": today, "today_editions": len(eds), "editions": [{"edition_id": e["edition_id"], "kind": e["kind"], "at": fmt(e["generated_at"]), "units": e["units"]} for e in eds],
                "next_at": fmt(nxt["next_run_at"]) if nxt else None, "next_kind": nxt["kind"] if nxt else None, "generating": self.generating(),
                "prompts": [{"name": p["name"], "prompt": p["prompt"]} for p in self.prompts()]}

    async def generate(self, kind: str = "adhoc", name: str | None = None, trigger: str = "manual", since: float | None = None) -> dict:
        """已有一期在写时不再并发开新的，等它写完返回同一结果。since：后台自己来看时传上一期的时间，选题那一步可以判断这次不写。"""
        if self.generating():
            outcome = await asyncio.shield(self._inflight)
        else:
            self._inflight = self.app.job_manager.spawn(self._generate_task(kind, name, trigger, since), name="feed.generate")
            outcome = await asyncio.shield(self._inflight)
        if isinstance(outcome, FeedUnavailable):
            raise outcome
        return outcome

    def _cancel_outcome(self) -> FeedUnavailable:
        """Close a cancelled generation cleanly: record the failure status, log at INFO (no traceback), return the
        user-facing FeedUnavailable outcome."""
        why, self._halt_why = self._halt_why, None
        message = why or "这一期没写完，稍后再试"
        fail_running(message, self.app)
        log.info("feed generate cancelled%s", f": {why}" if why else "")
        return FeedUnavailable(message, cancelled=True)

    async def _generate_task(self, kind: str, name: str | None, trigger: str, since: float | None = None):
        """Task boundary for job_manager.spawn: expected outcomes (FeedUnavailable / cancellation) are returned
        as a FeedUnavailable value so the background task bookkeeping does not log them as failed jobs with a
        traceback. Callers re-raise or log at INFO. Genuine unexpected exceptions still propagate unchanged."""
        try:
            if since is None:
                return await self._generate(kind, name, trigger)
            return await self._generate(kind, name, trigger, since)
        except FeedUnavailable as e:
            return e
        except asyncio.CancelledError:
            pending, self._pending_cancel = self._pending_cancel, None
            return pending if pending is not None else self._cancel_outcome()

    async def _generate(self, kind: str, name: str | None, trigger: str, since: float | None = None) -> dict:
        if kind not in KINDS:
            raise ValueError(f"kind 必须是 {KINDS}")
        rows = [self.get_prompt(name)] if name else [p for p in self.prompts() if p["enabled"]]
        rows = [r for r in rows if r]
        if not rows and not name:
            rows = [self.ensure_default_prompt()]  # 从没写过指令：用默认指令 + USER.md/目标里的关注点，不挡住生成
        if not rows:
            err = FeedUnavailable(f"找不到名为「{name}」的动态指令")
            fail_running(str(err), self.app)
            log.info("feed generate unavailable: %s", err)
            raise err
        out = []
        for p in rows:
            try:
                out.append(await self._generate_one(p, kind, trigger, since))
            except asyncio.CancelledError:
                self._pending_cancel = self._cancel_outcome()
                raise
            except FeedUnavailable as e:
                fail_running(str(e), self.app)  # job.progress(failed)：端上显示这句话
                log.info("feed generate unavailable: %s", e)
                raise
            except Exception as e:
                why, self._halt_why = self._halt_why, None
                if why is None:
                    log.exception("feed generate failed")
                fail_running(why or "这一期没写完，稍后再试", self.app)  # 不把异常类名和内部信息给端上；关掉动态时写关的原因
                raise FeedUnavailable("这一期没写完，稍后再试") from e
        return {"editions": out}

    def _recent_titles(self) -> list[str]:
        """最近给过他的标题（含他自己删掉的），新的在前。同一件事有没有新进展、值不值得再写由选题和写作判断（HARD-RULES D-02）。
        只算期刊的期（kind != 'fill'）：无限流刷过的卡是「更多动态」的事，不能占期刊的去重窗口（台账 A2）。"""
        return [r["title"] for r in self.db.all(
            "SELECT u.title FROM units u JOIN editions e ON e.edition_id = u.edition_id"
            " WHERE e.kind != 'fill' AND u.deleted IN (0, ?) ORDER BY u.created_at DESC LIMIT ?", (USER_DELETED, RECENT_TITLES))]

    def _context_prep(self, prompt: str) -> tuple[str, list[str], str, list[dict]]:
        """同一轮选题 / 写作前的个人上下文：时区（USER.md）、记忆、目标、USER.md、最近标题（都只读）。
        整批交给 jobs.bg.current().thread 的 goal_read 聚合读资源，不在事件循环里同步查库 / 读盘；顺序与可见范围不变。"""
        day = datetime.now(self.app.tasks.tz).strftime("%Y-%m-%d")
        memories = self._memories(prompt)
        active = self.app.goals.own("active")
        mem = "\n".join(f"- {h['text'][:300]}" for h in memories) or "（无）"
        goals = "\n".join(f"- {g['title']}：{g['momentum'] or g['summary']}" for g in active) or "（无）"
        context = f"USER.md：\n{self.ws.read('USER.md')[:1500]}\n\n记忆：\n{mem}\n\n目标：\n{goals}"
        notes = [{"type": "memory", "title": "你的记忆", "url": "", "text": h["text"][:500]} for h in memories]
        notes += [{"type": "goal", "title": f"你的目标：{g['title']}", "url": "", "text": (g.get("momentum") or g.get("summary") or g["title"])[:500]} for g in active[:5]]
        return context, self._recent_titles(), day, notes

    async def collect(self, queries: list[str]) -> list[dict]:
        cands: list[dict] = []
        results = await asyncio.gather(*(web_search(self.cfg, q) for q in queries), return_exceptions=True)
        seen = set()
        for q, r in zip(queries, results):
            if isinstance(r, BaseException):
                log.warning("feed search failed %s: %s", q, r)
                continue
            for x in r["results"]:
                if x["url"] in seen:
                    continue
                seen.add(x["url"])
                # 搜索后端给了图（SearXNG / Brave / Tavily 的 image）就带上：这一期配头图时先用它，零额外请求
                cands.append({"type": "web", "title": x["title"], "url": x["url"], "text": x["snippet"], "published": x.get("published", ""), "query": q,
                              "image": x["image"].strip() if _is_https(x.get("image")) else None})
            for p in r["xposts"][:3]:
                if p["url"] and p["url"] not in seen:
                    seen.add(p["url"])
                    cands.append({"type": "social", "title": f"X @{p['author']}", "url": p["url"], "text": p["text"], "published": p["time"][:10], "query": q})
        cands += await self._aha_radar()
        if self.cfg.include_machine_status:
            cands += await self._machine_status()
        for i, c in enumerate(cands, 1):
            c["id"] = f"c{i}"
        return cands

    async def _aha_radar(self) -> list[dict]:
        base = self.cfg.aha_radar_url.rstrip("/")
        if not base:
            return []
        try:
            async with httpx.AsyncClient(timeout=15, trust_env=False) as c:
                r = await c.get(f"{base}/api/items", params={"limit": 15})
                data = r.json()
        except Exception as e:  # noqa: BLE001
            log.warning("aha-radar failed: %s", e)
            return []
        items = data.get("items", data) if isinstance(data, dict) else data
        out = []
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict) and it.get("url"):
                out.append({"type": "aha-radar", "title": it.get("title", ""), "url": it["url"], "text": str(it.get("summary") or it.get("text") or "")[:500]})
        return out

    async def _machine_status(self) -> list[dict]:
        urls = self.cfg.relay_urls
        if not urls:  # 没有带平台来源的 provider（没配中继）：机器状态素材无从取，直接没有，不是错
            return []
        base = urls[0].rsplit("/v1", 1)[0]
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False) as c:
                h = (await c.get(f"{base}/health")).json()
        except Exception as e:  # noqa: BLE001
            return [{"type": "status", "title": "model-relay 状态", "url": f"{base}/health", "text": f"不可达：{type(e).__name__}"}]
        if not isinstance(h, dict) or "vendors" not in h:  # 那头不是 model-relay（多数用户没有）：它的 health 不是素材，别写成一条「中继异常」
            return []
        return [{"type": "status", "title": "model-relay 状态", "url": f"{base}/health",
                 "text": f"ok={h.get('ok')}，上游 {len(h.get('vendors', []))} 个，目录 {h.get('catalog')} 个模型，停用 {', '.join(h.get('benched', [])) or '无'}"}]

    # ---------- 口味摘要（逆向 E3：来自 Love/Discuss/主聊天，阅读本身不算） ----------
    async def taste(self, wf: Workflow) -> str:
        """口味摘要是增量折叠的单例投影（H2：feed.preferences_projection.folded_through_ms）：只把水位之后的新证据折进上一版。
        证据：卡片表情（先经 feed.reaction_read 解读，neutral 不算）、Discuss 里用户的话、主聊天里用户表达的偏好
        （先经 feed.mention_read 提取，只给提取结果不给原话；提取失败才退回原话）、用户撤回的偏好；阅读本身不算。"""
        last = float(self.db.kv_get("feed.taste_at") or 0)
        prev = self.db.kv_get("feed.taste") or ""
        since = last if prev else 0.0
        try:
            await self.read_reactions()
        except Exception as e:  # noqa: BLE001  解读失败不挡生成，没解读的按原表情给
            log.warning("feed reaction_read failed: %s", e)
        reacts = self.db.all("SELECT title, reaction, reaction_read FROM units WHERE reaction IS NOT NULL AND deleted=0 AND COALESCE(reacted_at, seen_at, created_at)>?"
                             " ORDER BY created_at DESC LIMIT 30", (since,))
        rl = []
        for r in reacts:
            rd = json.loads(r["reaction_read"]) if r["reaction_read"] else None
            if rd and rd.get("signal") == "neutral":
                continue
            rl.append(f"- {r['reaction']}：{r['title']}" + (f"（{rd['meaning']}；{'多看' if rd['signal'] == 'more' else '少看'}，落在{rd['target']}，强度 {rd['strength']:.1f}）" if rd else ""))
        disc = self.db.all("SELECT m.content FROM messages m JOIN sessions s ON s.session_id=m.session_id WHERE s.kind='feed' AND m.role='user'"
                           " AND m.created_at>? ORDER BY m.created_at DESC LIMIT 15", (since,))
        chat = ""
        try:
            await self.read_mentions()
            ms = self.db.all("SELECT kind, what, until FROM feed_mentions WHERE deleted_at IS NULL AND created_at>? ORDER BY created_at", (since,))
            label = {"interest": "长期想多看", "avoid": "不想看", "temporary": "这阵子", "watch": "盯着"}
            chat = "\n".join(f"- {label[m['kind']]}：{m['what']}" + (f"（到 {datetime.fromtimestamp(m['until'], self.app.tasks.tz):%m-%d}）" if m["until"] else "") for m in ms)
        except Exception as e:  # noqa: BLE001  提取失败：这一轮不更新口味里「聊天里说的偏好」那一块，不把用户原话直接交给模型（F-07：动态只用对话里提取的结果）
            log.warning("feed mention_read failed: %s", e)
            chat = ""
        revoked = "\n".join(f"- {m['what']}" for m in self.db.all("SELECT what FROM feed_mentions WHERE deleted_at>?", (since,)))
        if not rl and not disc and not chat and not revoked:
            if prev:
                wf.code("taste_summary", {"cached": True, "folded_through": last})
            return prev or "（还没有口味证据）"
        out = await wf.model("taste_summary", role="feed_writer", llm_kind="feed.write", schema=obj({"summary": S, "likes": {"type": "array", "items": S}, "avoid": {"type": "array", "items": S}}),
                             task=prompts.render("steps/feed_taste", reactions="\n".join(rl) or "（无）",
                                                 discuss="\n".join(f"- {d['content'][:200]}" for d in disc) or "（无）", chat=chat or "（无）",
                                                 revoked=revoked or "（无）", previous=prev or "（无）"))
        text = out["summary"] + ("\n喜欢：" + "、".join(out["likes"]) if out.get("likes") else "") + ("\n避开：" + "、".join(out["avoid"]) if out.get("avoid") else "")
        self.db.kv_set("feed.taste", text)
        self.db.kv_set("feed.taste_at", str(now()))  # folded_through：下次只折这之后的新证据
        return text

    def _active_prefs(self) -> str:
        """这阵子的偏好与要盯的事（对话提及里 temporary / watch，未过期未撤回），给选题用。"""
        rows = [m for m in self.mentions() if m["kind"] in ("temporary", "watch")]
        return "\n".join(f"- {'盯着' if m['kind'] == 'watch' else '这阵子'}：{m['what']}" for m in rows)

    async def _generate_one(self, p: dict, kind: str, trigger: str, since: float | None = None) -> dict:
        wf = Workflow(self.app, "feed", trigger, polite=True)
        context, recent_titles, day, notes = await jobs_bg.current().thread(self._context_prep, p["prompt"], kind="goal_read", name="feed.context")
        recent = "\n".join(f"- {t}" for t in recent_titles) or "（无）"
        wf.code("window", {"prompt": p["name"], "kind": kind})
        taste = await self.taste(wf)
        prefs = self._active_prefs()  # 读完对话提及之后再取，刚说的「这周多推成都」这一期就能用上
        if prefs:
            context += f"\n\n这阵子的偏好与要盯的事：\n{prefs}"
        # since（后台自己来看）：把上一期什么时候写的、之后他这边新增了什么交给选题，它可以交空 beats = 这次不写；他自己点的一定写
        fmt = lambda t: datetime.fromtimestamp(t, self.app.tasks.tz).strftime("%Y-%m-%d %H:%M")  # noqa: E731
        refresh = prompts.render("steps/feed_plan_refresh", last=fmt(since), now=fmt(now()), since=self.new_signals(since)) if since else ""
        plan = await wf.model("plan", role="feed_writer", llm_kind="feed.write", schema=obj({"beats": {"type": "array", "minItems": 0 if since else 1, "maxItems": 4, "items": obj({"beat": S, "query": S})}}),
                              task=prompts.render("steps/feed_plan", kind=kind, day=day, prompt=p["prompt"], taste=taste, context=context, recent=recent, refresh=refresh)
                              + "\n每条查询只搜一个具体对象，把产品名、项目名或事件名放在最前，时间词放最后。不要拼接多个产品或整句需求。"
                                "有多个关注点时让各选题覆盖不同对象；不要把通用建议写成用户偏好。")
        beats = plan["beats"][:4]
        if since and not beats:
            wf.end("nothing_new", "选题判断这次没有值得写的")
            return {"prompt": p["name"], "kind": kind, "day": day, "skipped": "nothing_new", "run_id": wf.run_id}
        queries = list(dict.fromkeys(b["query"].strip() for b in beats if b["query"].strip()))
        cands = await self.collect(queries)
        external = [c for c in cands if c["type"] != "status"]
        missing = set(queries).difference(c.get("query") for c in external)
        wf.code("collect", {"queries": queries, "candidates": len(cands), "covered": len(queries) - len(missing)})
        # 同一事件常有多个来源。候选数刚及上限或有选题落空时，也让写作者使用真实个人材料。
        if not external:
            notes = await jobs_bg.current().thread(self.personal_material, notes, kind="goal_read", name="feed.personal_material")
        if notes and (len(external) <= self.cfg.feed_max_units or missing):
            for note in notes:
                cands.append({**note, "id": f"c{len(cands) + 1}"})
            wf.code("collect_personal", {"added": len(notes), "candidates": len(cands)})
        if not [c for c in cands if c["type"] != "status"]:
            wf.end("no_candidates", "搜索和个人资料都没有可写的材料")
            raise FeedUnavailable("暂时找不到可写的材料：网上搜索没有结果，你的记忆和目标里也还没有内容。和 Familiar 多聊几句或稍后再试。")
        ctext = "\n\n".join(f"[{c['id']}] ({c['type']}) {c['title']}\n{('URL: ' + c['url'] + chr(10)) if c['url'] else ''}{('发布: ' + c['published'] + chr(10)) if c.get('published') else ''}{c['text'][:600]}" for c in cands)
        # 两层（feed_card）：title / summary / points / kicker / why 给用户看；body_md / source_ids / beat 是后台层。
        # summary、points 不进 required：没交的那帖按旧帖显示，不让整期因为少一个字段失败
        lang = i18n.effective(self.app)
        lim = feed_card.limits(lang)
        base = {"beat": S, "kicker": S, "title": S, "body_md": S, "source_ids": {"type": "array", "minItems": 1, "items": S}, "why_did_i_see_this": S,
                "stake_type": {"type": "string", "enum": STAKES}, "act_by": S}
        unit_schema = obj({**base, "summary": S, "points": {"type": "array", "maxItems": lim["points_max"], "items": S}}, list(base))
        target = self.cfg.feed_max_units
        focus = (f"Edition requirements (override the display and sourcing notes above): aim for {target} distinct, well-supported posts when possible. Cover different beats before returning to one. "
                 "Merge reports of the same event. Skip stale news and unsupported claims. Personal material can accompany web results. "
                 "Use it only for relevant reminders or next steps. Readers can open the full text; omit editorial notes."
                 if lang == "en" else
                 f"本期展示和取材以此为准。材料充足时写满 {target} 条独立动态，优先覆盖不同选题。同一事件的多篇报道合并，过时、无关或无据的不写。"
                 "个人材料可与网络材料同时出现，仅据此写相关提醒或下一步建议。用户会点开读全文，不写候选编号、审稿过程或材料说明。")
        comp = await wf.model("write_edition", role="feed_writer", llm_kind="feed.write", schema=obj({"title": S, "units": {"type": "array", "items": unit_schema}}),
                              task=feed_card.write_prompt("steps/feed_write", lang, kind=kind, day=day, prompt=p["prompt"], taste=taste, context=context, recent=recent,
                                                  beats="\n".join(f"- {b['beat']}" for b in beats), candidates=ctext, max_units=self.cfg.feed_max_units,
                                                  card_layer=feed_card.spec(lang), body_min=lim["body_min_chars"], body_max=lim["body_max_chars"]) + "\n" + focus)
        units = comp["units"][: self.cfg.feed_max_units]
        # 独立 judge：有据 / 新写；最多修一次
        by_id = {c["id"]: c for c in cands}
        if units:
            jv = await wf.model("judge", role="feed_judge", llm_kind="feed.judge", kind="judge", schema=obj({"reviews": {"type": "array", "items": obj({
                "index": {"type": "integer"}, "grounded": {"type": "boolean"}, "fresh": {"type": "boolean"}, "score": {"type": "integer", "minimum": 1, "maximum": 5},
                "verdict": {"type": "string", "enum": ["keep", "fix", "drop"]}, "drop_reason": {"type": "string", "enum": [*DROP_REASONS, ""]}, "fix": S},
                ["index", "verdict"])}}),
                task=f"本期日期：{day}\n用户的动态指令（仅用于判断相关性）：{p['prompt']}\n\n"
                     + prompts.render("steps/feed_judge", candidates=ctext, units="\n\n".join(f"{i}. {json.dumps(u, ensure_ascii=False)}" for i, u in enumerate(units))))
            rv = {r["index"]: r for r in jv.get("reviews", []) if isinstance(r.get("index"), int)}
            overrule = self._overrule_copied(units, rv, by_id)
            if overrule:
                wf.code("judge_overrule", {"copied_but_low_overlap": overrule})
            # 给用户看的那层超了上限的，和审稿要改的并进同一次修改；修不回来的入库时按句子边界收短（feed_card.settle）
            over = {i: x for i, x in ((i, feed_card.issues(u, lang)) for i, u in enumerate(units) if rv.get(i, {}).get("verdict", "keep") != "drop") if x}
            if over:
                wf.code("card_limits", {"over": over})
            fixes = sorted({i for i, r in rv.items() if r["verdict"] == "fix" and 0 <= i < len(units)} | set(over))
            if fixes:
                note = "Notes: " if lang == "en" else "意见："
                try:
                    rep = await wf.model("repair", role="feed_writer", llm_kind="feed.write", kind="repair",
                                         schema=obj({"units": {"type": "array", "items": obj({"index": {"type": "integer"}, **unit_schema["properties"]}, ["index", *unit_schema["required"]])}}),
                                         task=feed_card.write_prompt("steps/feed_repair", lang, candidates=ctext, items="\n\n".join(
                                             f"{i}. {json.dumps(units[i], ensure_ascii=False)}\n{note}{'；'.join(x for x in (feed_card.strip_cites(rv.get(i, {}).get('fix', '')), *over.get(i, [])) if x)}"
                                             for i in fixes)))
                    for u in rep.get("units", []):
                        if u["index"] in fixes:
                            units[u["index"]] = {k: v for k, v in u.items() if k != "index"}
                            if u["index"] in rv:
                                rv[u["index"]]["verdict"] = "keep"
                except StepError:
                    pass
            # 审稿没给过的不发；一条都没过就这期不出（HARD-RULES D-03：以前全拒时硬留评分最高的 2 条）
            units = [u for i, u in enumerate(units) if rv.get(i, {}).get("verdict", "keep") == "keep"]
        # 代码校验：来源必须是候选 id，act_by 必须是日期；和给模型看的那份最近标题一模一样的不再入库（搜索失败退回记忆时模型会照着上一期重写同题）
        kept, dups = [], []
        seen = {title_key(t) for t in recent_titles}
        for u in units:
            srcs = dedupe_sources([{"title": by_id[s]["title"], "url": by_id[s]["url"], "type": by_id[s]["type"]} for s in u.get("source_ids") or [] if s in by_id])
            if not srcs:
                continue
            u = {**u, **feed_card.settle(u, lang)}  # 给用户看的那层定稿（还超上限的按句子边界收短）；去重比的是入库的标题
            k = title_key(u.get("title"))
            if k and k in seen:
                dups.append(u.get("title"))
                continue
            seen.add(k)
            act_by = u.get("act_by", "") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", u.get("act_by", "") or "") else ""
            kept.append({**u, "sources": srcs, "act_by": act_by})
        if dups:
            wf.code("dedupe", {"dropped_titles": dups})
        if not kept:  # 没有一条站得住（审稿都没过、来源无效或都写过）：不出空的一期
            wf.end("nothing_passed", "写出来的没有一条能发")
            if since:
                return {"prompt": p["name"], "kind": kind, "day": day, "skipped": "nothing_passed", "run_id": wf.run_id}
            raise FeedUnavailable("这次找到的都是给你写过的，过一会儿再试试。" if dups else "这次没写出我有把握的内容，过一会儿再试试。")
        # 有用性排序：有 act_by 的按日期靠前（逆向 E3）
        kept.sort(key=lambda u: (0, u["act_by"]) if u["act_by"] and u["act_by"] >= day else (1, ""))
        await self._pick_hero_attachments(kept, by_id, self.cfg)  # 审稿和去重都过了才配图：白配的请求一次都不发
        eid = new_id("ed")
        t = now()
        with self.db.write() as c:
            c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,title,trigger,generated_at) VALUES(?,?,?,?,?,?,?)",
                      (eid, p["prompt_id"], kind, day, comp.get("title") or f"{day} {kind}", trigger, t))
            for i, u in enumerate(kept):
                c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,why_did_i_see_this,verify_hint,category,origin,"
                          "beat,stake_type,act_by,run_id,created_at,review,summary,points,attachment) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (new_id("unit"), eid, p["prompt_id"], i, u.get("kicker", ""), u["title"], u.get("body_md", ""), dumps(u["sources"]),
                           u["why_did_i_see_this"], clean_hint(u.get("verify_hint")), u.get("category", ""), "generated",
                           u.get("beat", ""), u.get("stake_type", "none"), u["act_by"] or None, wf.run_id, t, None,
                           u["summary"] or None, dumps(u["points"]) if u["summary"] else None,
                           dumps(u["attachment"]) if u.get("attachment") else None))
        wf.code("persist", {"edition_id": eid, "units": len(kept)})
        self.bus.emit(FEED_UPDATED, {"prompt_id": p["prompt_id"], "edition_id": eid, "kind": kind, "units": len(kept), "change": "edition_created"})
        wf.end("published", f"{len(kept)} 帖")
        return {"edition_id": eid, "prompt": p["name"], "kind": kind, "day": day, "queries": [b["query"] for b in beats], "candidates": len(cands),
                "units": len(kept), "run_id": wf.run_id}

    @staticmethod
    def _overrule_copied(units: list[dict], rv: dict, by_id: dict) -> list[int]:
        """judge 以 copied 丢掉、但正文和所引材料重合度低的帖：不是照抄，改回 keep。"""
        out = []
        for i, r in rv.items():
            if r.get("verdict") != "drop" or r.get("drop_reason") != "copied" or not 0 <= i < len(units):
                continue
            src = "\n".join(by_id[s]["title"] + "\n" + by_id[s]["text"] for s in units[i].get("source_ids") or [] if s in by_id)
            if src and overlap(units[i].get("body_md", ""), src) < COPY_OVERLAP:
                r["verdict"] = "keep"
                out.append(i)
        return out

    async def _pick_hero_attachments(self, kept: list[dict], by_id: dict, cfg) -> None:
        """给这一期的卡配一张头图（写进 `u["attachment"] = {"kind": "hero", "src": url}`，端上 FeedMedia 原生支持）。
        ① 先用候选自带的 `image`（搜索后端顺手给的 https 图，零额外请求）；② 没有就抓这张卡第一个外部来源网页读 og:image / twitter:image。
        每期最多 HERO_MAX 张、并发跑、每张 ≤ HERO_TIMEOUT_S，失败静默置空——配图绝不阻塞或拖垮这一期。"""
        if not kept:
            return

        async def one(u: dict) -> dict | None:
            for cid in u.get("source_ids") or []:
                img = (by_id.get(cid) or {}).get("image")
                if _is_https(img):
                    return {"kind": "hero", "src": img.strip()}
            url = next((s.get("url") for s in u.get("sources") or []
                        if isinstance(s, dict) and re.match(r"(?i)^https?://", str(s.get("url") or ""))), None)
            if not url:
                return None
            # 抓不到图不是错误：这一期照发，卡上就是没图。异常交给下面的 gather(return_exceptions=True) 吞掉，
            # 这里不写 except —— 既不吞错、也不给棘轮加一条吞错计数（ratchet_swallow）。
            src = await asyncio.wait_for(_hero_from_page(url, cfg), timeout=HERO_TIMEOUT_S)
            return {"kind": "hero", "src": src} if _is_https(src) else None

        picks = await asyncio.gather(*(one(u) for u in kept[:HERO_MAX]), return_exceptions=True)
        for u, p in zip(kept[:HERO_MAX], picks):
            if isinstance(p, dict):
                u["attachment"] = p

    # ---------- 查看与交互 ----------
    def show(self, name: str | None = None, days: int = 3) -> list[dict]:
        from .feed_output import is_scan_receipt

        sql = "SELECT e.*, p.name AS prompt_name FROM editions e JOIN feed_prompts p ON p.prompt_id=e.prompt_id WHERE e.kind!='fill'"  # fill 期是无限流（feedstream.next）
        args: list = []
        if name:
            sql += " AND p.name=?"
            args.append(name)
        eds = self.db.all(sql + " ORDER BY e.generated_at DESC LIMIT ?", (*args, days * 5))
        today = datetime.now(self.app.tasks.tz).strftime("%Y-%m-%d")
        lang = i18n.effective(self.app)
        for e in eds:
            rows = self.db.all("SELECT * FROM units WHERE edition_id=? AND deleted=0 ORDER BY position", (e["edition_id"],))
            # 在同题去重之前略过旧的扫描回执，避免盖掉同名正文。
            e["units"] = [self._present(u, lang) for u in rows if not (u["origin"] == "output" and is_scan_receipt(u["body_md"]))]
            if now() - e["generated_at"] < 3 * 86400 and not self.db.kv_get(MANUAL_ORDER + e["edition_id"]):  # 手动排过的期按 position
                e["units"].sort(key=lambda u: usefulness(u, today))
        # 同一件事只出一张卡（MC17：入库去重之前的旧数据、不同期各写一遍同题）：同标题留没被「兜底保留」的、再留新的
        best: dict[str, tuple] = {}
        for e in eds:
            for u in e["units"]:
                k = title_key(u.get("title"))
                if k:
                    rank = (u.get("review") == "rescued", -e["generated_at"])
                    if k not in best or rank < best[k][0]:
                        best[k] = (rank, u["unit_id"])
        keep = {v[1] for v in best.values()}
        for e in eds:
            e["units"] = [u for u in e["units"] if not title_key(u.get("title")) or u["unit_id"] in keep]
        return [e for e in eds if e["units"]]

    def _present(self, u: dict, lang: str) -> dict:
        """给端上的一张卡：来源去重；verify_hint 里的原因码（M23）、旧数据「这帖没过审稿…才保留」这类审稿流程话（MC17）换成给他看的话。"""
        u["sources"] = dedupe_sources(json.loads(u["sources"] or "[]"))
        for k in ("body_md", "verify_hint", "why_did_i_see_this"):
            if u.get(k):
                u[k] = feed_card.strip_cites(u[k])
        if u.get("verify_hint"):
            lines = [user_text.clean(x.replace("候选材料中", "来源中")) for x in u["verify_hint"].split("\n") if x.strip()]
            note = i18n.t("feed.rescue_hint", lang)
            lines = [note if _REVIEW_TALK.search(x) else x for x in lines]
            u["verify_hint"] = "\n".join(dict.fromkeys(x for x in lines if x))
        return u

    def unit(self, unit_id: str) -> dict:
        u = self.db.one("SELECT * FROM units WHERE unit_id=?", (unit_id,))
        if not u:
            raise KeyError(f"unit 不存在：{unit_id}")
        return self._present(u, i18n.effective(self.app))

    def _touch(self, unit_id: str, sql: str, args: tuple, change: str) -> dict:
        u = self.unit(unit_id)
        with self.db.write() as c:
            c.execute(sql, args)
        self.bus.emit(FEED_UPDATED, {"prompt_id": u["prompt_id"], "unit_id": unit_id, "change": change})
        return self.unit(unit_id)

    def react(self, unit_id: str, reaction: str | None) -> dict:
        """卡片上的表情（与聊天消息同一套，任意 emoji）。换表情或取消都清掉上一次的解读。"""
        if reaction is not None:
            from ..turn.reactions import normalize
            reaction = normalize(reaction)
        return self._touch(unit_id, "UPDATE units SET reaction=?, reacted_at=?, reaction_read=NULL WHERE unit_id=?", (reaction, now(), unit_id), "reaction")

    async def read_reactions(self, unit_ids: list[str] | None = None, limit: int = 20) -> dict[str, dict]:
        """表情解读（feed.reaction_read，agents-prompts A2a）：同一个表情在不同卡上意思不同，连同卡片内容交模型判断
        more / less / neutral、落在哪一层、强度，并写一句给用户的回执。结果存 units.reaction_read。失败不抛（表情照样记下，只是没有回执）。"""
        q = "SELECT * FROM units WHERE reaction IS NOT NULL AND reaction_read IS NULL AND deleted=0"
        args: tuple = ()
        if unit_ids:
            q += f" AND unit_id IN ({','.join('?' * len(unit_ids))})"
            args = tuple(unit_ids)
        rows = self.db.all(q + " ORDER BY reacted_at DESC LIMIT ?", (*args, limit))
        if not rows:
            return {}
        def dwell(u: dict) -> str:
            # 给事实：停了几秒、正文多长；算不算认真看过由模型自己看，不折成「占预期时长」的比例
            return f"{(u.get('dwell_ms') or 0) / 1000:.0f} 秒 / {len(u.get('body_md') or '')} 字" if u.get("dwell_ms") else "未知"
        lines = "\n".join(f"{u['unit_id']} | {u['reaction']} | {_reaction_format(u)} | {u.get('beat') or u.get('category') or ''}"
                          f" | {', '.join(x.get('title', '') for x in json.loads(u['sources'] or '[]'))[:40]} | {u['title']} | {dwell(u)}" for u in rows)
        wf = Workflow(self.app, "feed_signal", "reaction")
        item = obj({"id": S, "meaning": S, "signal": {"type": "string", "enum": list(SIGNALS)}, "target": {"type": "string", "enum": list(TARGETS)},
                    "strength": {"type": "number"}, "receipt": S})
        try:
            out = await wf.model("reaction_read", role="feed_writer", llm_kind="feed.write", schema=obj({"items": {"type": "array", "items": item}}),
                                 task=prompts.render("steps/feed_reaction_read", taste=self.db.kv_get("feed.taste") or "（还没有）", reactions=lines))
        except StepError as e:
            wf.end("failed", str(e)[:300], status="failed")
            return {}
        got = {}
        ids = {u["unit_id"] for u in rows}
        with self.db.write() as c:
            for x in out.get("items", []):
                if x.get("id") in ids:
                    r = {k: x.get(k) for k in ("meaning", "signal", "target", "strength", "receipt")}
                    r["strength"] = max(0.0, min(1.0, float(r.get("strength") or 0)))
                    c.execute("UPDATE units SET reaction_read=? WHERE unit_id=? AND reaction IS NOT NULL", (dumps(r), x["id"]))
                    got[x["id"]] = r
        wf.end("read", f"{len(got)} 条")
        return got

    # ---------- 对话提及（feed.mention_read，agents-prompts A11） ----------
    MENTION_CUE = re.compile(r"想看|不想看|别推|别再|少推|多推|多来|少来|推给我|盯一下|盯着|关注|感兴趣|没兴趣|不看|烦|腻|喜欢|讨厌")

    def mentions(self, active_only: bool = True) -> list[dict]:
        rows = self.db.all("SELECT * FROM feed_mentions WHERE deleted_at IS NULL ORDER BY created_at DESC")
        return [m for m in rows if not active_only or not m["until"] or m["until"] > now()]

    def delete_mention(self, mention_id: str) -> None:
        with self.db.write() as c:
            c.execute("UPDATE feed_mentions SET deleted_at=? WHERE mention_id=? AND deleted_at IS NULL", (now(), mention_id))
        self.bus.emit(FEED_UPDATED, {"change": "mentions", "mention_id": mention_id})

    async def read_mentions(self, limit: int = 30) -> list[dict]:
        """把水位之后主聊天里用户的话交模型，只挑出对信息流有态度的句子记成偏好。只有命中提示词（想看 / 别推 / 盯一下…）的消息才送去，
        大部分闲聊不调模型。原话只存在本机库里给「你在聊天里说过」显示，不进写作 prompt（照 Muse：writer 不读聊天）。"""
        mark = float(self.db.kv_get("feed.mentions_at") or 0)
        rows = self.db.all("SELECT message_id, content, created_at FROM messages WHERE session_id='main' AND role='user' AND content!='' AND created_at>? AND created_at>=?"
                           " AND (meta NOT LIKE '%\"hidden\": true%' AND meta NOT LIKE '%\"hidden\":true%') ORDER BY created_at LIMIT ?", (mark, now() - 7 * 86400, limit))
        if not rows:
            return []
        mark_to = str(rows[-1]["created_at"])
        cand = [r for r in rows if self.MENTION_CUE.search(r["content"])]
        if not cand:
            self.db.kv_set("feed.mentions_at", mark_to)
            return []
        existing = "\n".join(f"- {m['kind']}：{m['what']}" for m in self.mentions()) or "（无）"
        wf = Workflow(self.app, "feed_signal", "mention")
        item = obj({"id": S, "quote": S, "kind": {"type": "string", "enum": list(MENTION_KINDS)}, "what": S, "topic": S,
                    "days": {"type": "integer"}, "confidence": {"type": "number"}})
        try:
            out = await wf.model("mention_read", role="feed_writer", llm_kind="feed.write", schema=obj({"items": {"type": "array", "items": item}}),
                                 task=prompts.render("steps/feed_mention_read", taste=self.db.kv_get("feed.taste") or "（还没有）", existing=existing,
                                                     messages="\n".join(f"{r['message_id']} | {r['content'][:300]}" for r in cand)))
        except Exception as e:  # 水位只在读成功之后才往前走：模型连不上、额度、超时、被让路都算没读成，下次再读这批（以前只有输出不合格才退回，别的错误这批话就永远没人读了）
            wf.end("failed", str(e)[:300], status="failed")
            raise
        self.db.kv_set("feed.mentions_at", mark_to)
        ids = {r["message_id"] for r in cand}
        added = []
        with self.db.write() as c:
            for x in out.get("items", []):
                if x.get("id") not in ids or float(x.get("confidence") or 0) < 0.6 or not (x.get("what") or "").strip():
                    continue
                days = int(x.get("days") or 0) if x["kind"] in ("temporary", "watch") else 0
                m = {"mention_id": new_id("fm"), "message_id": x["id"], "quote": (x.get("quote") or "")[:80], "kind": x["kind"], "what": x["what"].strip()[:60],
                     "topic": (x.get("topic") or "")[:20], "until": now() + max(1, days) * 86400 if days else None, "confidence": float(x["confidence"]), "created_at": now()}
                c.execute("INSERT INTO feed_mentions(mention_id,message_id,quote,kind,what,topic,until,confidence,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                          tuple(m.values()))
                added.append(m)
        wf.end("read", f"{len(added)} 条")
        if added:
            self.bus.emit(FEED_UPDATED, {"change": "mentions", "added": len(added)})
        return added

    def seen(self, unit_id: str, dwell_ms: int = 0) -> dict:
        return self._touch(unit_id, "UPDATE units SET seen_at=COALESCE(seen_at, ?), dwell_ms=COALESCE(dwell_ms,0)+? WHERE unit_id=?", (now(), dwell_ms, unit_id), "seen")

    # ---------- 模型工具（feed.search / list / create / update / reorder） ----------
    def search(self, query: str, limit: int = 10) -> list[dict]:
        """帖子关键词检索（标题、正文、kicker、why），新的在前；无限流的帖子也算。"""
        from ..mem.memory import query_terms

        terms = query_terms(query or "")
        if not terms:
            return []
        rows = self.db.all("SELECT * FROM units WHERE deleted=0 ORDER BY created_at DESC LIMIT 500")
        hit = []
        for u in rows:
            blob = f"{u['title']} {u.get('summary') or ''} {u['body_md']} {u.get('kicker') or ''} {u['why_did_i_see_this']}".lower()
            n = sum(1 for t in terms if t.lower() in blob)
            if n:
                hit.append((n, u))
        hit.sort(key=lambda x: -x[0])  # sort 稳定：同分保持新的在前
        return [u for _, u in hit[:limit]]

    def recent(self, days: int = 1, limit: int = 20) -> list[dict]:
        """最近 days 天的帖子（期刊顺序：新的期在前，期内按 position），不含无限流。"""
        return self.db.all("SELECT u.* FROM units u JOIN editions e ON e.edition_id=u.edition_id WHERE u.deleted=0 AND e.kind!='fill' AND e.generated_at>=?"
                           " ORDER BY e.generated_at DESC, u.position LIMIT ?", (now() - days * 86400, limit))

    UNIT_FIELDS = ("title", "body_md", "kicker", "why_did_i_see_this", "verify_hint", "category", "act_by", "beat")

    LINK_FIELDS = ("artifact_id", "source_session_id", "source_message_id", "source_presentation_id", "output_source", "card_kind")

    def add_unit(self, title: str, body_md: str, *, name: str = "default", sources: list[dict] | None = None, origin: str = "manual",
                 links: dict | None = None, **fields) -> dict:
        """手工加一条帖子到当期（今天这条指令最新的一期；今天还没有就开一期 adhoc / manual），排在最后。
        origin：manual（默认）/ output（做好的结果同步过来，pam.feed_output）；links：LINK_FIELDS 里的来历字段。"""
        title, body_md = (title or "").strip(), (body_md or "").strip()
        if not title or not body_md:
            raise ValueError("title 和 body_md 都要填")
        p = self.ensure_default_prompt() if name == "default" else self.get_prompt(name)
        if not p:
            raise KeyError(f"找不到名为「{name}」的动态指令")
        day = datetime.now(self.app.tasks.tz).strftime("%Y-%m-%d")
        ed = self.db.one("SELECT edition_id FROM editions WHERE prompt_id=? AND day=? AND kind!='fill' ORDER BY generated_at DESC LIMIT 1", (p["prompt_id"], day))
        t, uid = now(), new_id("unit")
        f = _unit_fields(fields)
        with self.db.write() as c:
            if ed:
                eid = ed["edition_id"]
            else:
                eid = new_id("ed")
                c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,title,trigger,generated_at) VALUES(?,?,?,?,?,?,?)",
                          (eid, p["prompt_id"], "adhoc", day, f"{day} adhoc", "manual", t))
            pos = c.execute("SELECT COALESCE(MAX(position),-1)+1 FROM units WHERE edition_id=?", (eid,)).fetchone()[0]
            c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,kicker,title,body_md,sources,why_did_i_see_this,verify_hint,category,origin,"
                      "beat,stake_type,act_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (uid, eid, p["prompt_id"], pos, f.get("kicker", ""), title, body_md, dumps(sources or []), f.get("why_did_i_see_this", ""),
                       f.get("verify_hint", ""), f.get("category", ""), origin, f.get("beat", ""), "none", f.get("act_by") or None, t))
            ln = {k: v for k, v in (links or {}).items() if k in self.LINK_FIELDS}
            if ln:
                c.execute(f"UPDATE units SET {', '.join(f'{k}=?' for k in ln)} WHERE unit_id=?", (*ln.values(), uid))
        self.bus.emit(FEED_UPDATED, {"prompt_id": p["prompt_id"], "edition_id": eid, "unit_id": uid, "change": "unit_created"})
        return self.unit(uid)

    def update_unit(self, unit_id: str, **fields) -> dict:
        f = _unit_fields({k: v for k, v in fields.items() if v is not None})
        if "title" in f and not f["title"]:
            raise ValueError("title 不能为空")
        if not f:
            return self.unit(unit_id)
        sets = ", ".join(f"{k}=?" for k in f)
        if "body_md" in f:  # 全文改了，原来那句结论和要点可能不再成立：清掉，端上改按新全文的开头显示（feed_card.present）
            sets += ", summary=NULL, points=NULL"
        return self._touch(unit_id, f"UPDATE units SET {sets} WHERE unit_id=?", (*[v or None if k == "act_by" else v for k, v in f.items()], unit_id), "unit_updated")

    def reorder(self, unit_ids: list[str]) -> list[dict]:
        """给一期里帖子的新顺序（没列出的接在后面，保持原顺序）；排过的期不再按有用性重排（MANUAL_ORDER）。"""
        ids = [str(x) for x in unit_ids or [] if str(x).strip()]
        if not ids:
            raise ValueError("unit_ids 不能为空")
        rows = [self.unit(i) for i in dict.fromkeys(ids)]
        eids = {u["edition_id"] for u in rows}
        if len(eids) != 1:
            raise ValueError("unit_ids 必须属于同一期")
        eid = eids.pop()
        rest = [r["unit_id"] for r in self.db.all("SELECT unit_id FROM units WHERE edition_id=? AND deleted=0 ORDER BY position", (eid,)) if r["unit_id"] not in ids]
        order = [u["unit_id"] for u in rows] + rest
        with self.db.write() as c:
            for i, uid in enumerate(order):
                c.execute("UPDATE units SET position=? WHERE unit_id=?", (i, uid))
        self.db.kv_set(MANUAL_ORDER + eid, "1")
        self.bus.emit(FEED_UPDATED, {"prompt_id": rows[0]["prompt_id"], "edition_id": eid, "change": "reordered"})
        return self.db.all("SELECT unit_id, title, position FROM units WHERE edition_id=? AND deleted=0 ORDER BY position", (eid,))

    def delete_unit(self, unit_id: str, by_user: bool = False) -> dict:
        """deleted=1 系统收掉（产物或消息删了、模型工具删的，产物恢复时会放回来）；deleted=2 用户自己删的：不放回、同题不再写、同一份产物不再出。读路径都按 deleted=0 过滤。"""
        return self._touch(unit_id, "UPDATE units SET deleted=? WHERE unit_id=?", (USER_DELETED if by_user else 1, unit_id), "unit_deleted")

    def discuss_session(self, unit_id: str) -> str:
        u = self.unit(unit_id)
        face = feed_card.present(u, i18n.effective(self.app))  # 他在卡片上读到的只有结论和要点；全文是后台层，这里交给讨论会话
        extra = prompts.render("feed_discuss", title=u["title"], seen="\n".join([face["summary"], *(f"- {x}" for x in face["points"])]),
                               body=u["body_md"], why=u["why_did_i_see_this"], verify=clean_hint(u["verify_hint"]) or "无",
                               beat=u.get("beat") or "", act_by=u.get("act_by") or "无",
                               sources="\n".join(f"- {s['title']} {s['url']}" for s in u["sources"]))
        sid = self.app.session_store.new_session("feed", title=u["title"][:30], context={"unit_id": unit_id, "extra": extra})
        self._touch(unit_id, "UPDATE units SET discuss_count=discuss_count+1 WHERE unit_id=?", (unit_id,), "discuss")
        return sid

    async def discuss_turn(self, unit_id: str, sid: str, text: str | None = None) -> dict:
        """讨论会话里的第一轮。自己打了话（命令行）就是打字，原话照发；没打话 = 点了「讨论」：气泡里只有按钮上的字，
        要讲什么（关键事实、对我意味着什么、哪些要核验）走隐藏说明给模型，来源仍是用户本人（user_input，via=click）。"""
        from ..chat import user_input

        lang = i18n.effective(self.app)
        if text and text.strip():
            return await user_input.run(self.app, sid, text, via=user_input.CLI, ref={"unit": unit_id}, run={"origin": "feed"})
        return await user_input.run(self.app, sid, i18n.t("feed.discuss_label", lang), via=user_input.CLICK, ref={"unit": unit_id}, run={"origin": "feed"})

    async def discuss(self, unit_id: str, text: str | None = None) -> dict:
        return await self.discuss_turn(unit_id, self.discuss_session(unit_id), text)


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子：对话提及（feed_mentions）里写到这件事的、来源消息在围栏里的删；口味摘要（feed.taste）里写到这件事的整段作废，下次按反应重写。"""
    if not (scope.matching or scope.fence):
        return {}
    d = scope.conn(app, cx)
    n = 0
    if d.has("feed_mentions"):
        have = d.cols("feed_mentions")
        cols = [c for c in ("quote", "what", "topic") if c in have]
        sel = ", ".join([*cols, *(["message_id"] if "message_id" in have else [])])
        gone = [r["_rid"] for r in d.scan(sel, "feed_mentions")
                if (scope.fence and r.get("message_id") in scope.fence) or scope.hit(" ".join(str(r.get(k) or "") for k in cols))]
        for part in scope.chunks(gone):
            with d.write() as c:
                c.execute(f"DELETE FROM feed_mentions WHERE rowid IN ({','.join('?' * len(part))})", part)
        n += len(gone)
    taste = d.kv_get("feed.taste") or ""
    if taste and any(scope.hit(p) for p in re.split(r"(?<=[。！？.!?\n])", taste)):
        d.kv_set("feed.taste", None)
        d.kv_set("feed.taste_at", None)  # 下次按反应重写
        n += 1
    return {"feed": n} if n else {}
