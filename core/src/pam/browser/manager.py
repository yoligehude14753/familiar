# 浏览器任务管理（逆向 §1、§3）：browser.browse 派任务 → 每任务一个 Entry（状态机 + 懒启动的 Chromium + 浏览器 agent 循环）；
# 结果按子 agent 机制（subagents 表 + 隐藏 handoff）异步回流发起会话；卡片 delta.presentation kind=browser_task 随步骤更新；
# 接管：takeover 暂停 agent、x11vnc 开放输入，心跳续租，release / 过期交还 agent；reaper 回收过期控制权与空闲窗口。
# 文件选择框：Chromium 原生对话框一律被拦下（不暴露本机文件系统）；用户接管时卡片带 file_chooser，客户端从自己设备选文件
# 上传（POST /v1/files）后 browser_task.set_files 填进网页；交还 agent 时丢弃。
# 档案：profiles/<name>.json 是一份 storage_state（cookie / 登录），default 是默认档案，命名档案给同一网站的另一个账号用；窗口开时选定、之后不变。
# target=phone：窗口不起 Chromium，经 phone.PhoneRuntime 发给在线的 Android 节点（手机 App 里的浏览器执行），没有 VNC、不给接管。
# 用法：mgr = get_manager(app); await mgr.browse(ctx, {...}); mgr.takeover(task_id); mgr.profile_list(); await mgr.shutdown()
from __future__ import annotations

from ..base.tool_api import ALLOW_ALL

import asyncio
import json
import logging
import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..base import card_result, oscompat
from ..jobs import delegated, task_steer, bg
from ..base import diskspace
from ..mesh import nodes
from ..tasking import task_grants
from ..store.db import dumps, new_id, now
from ..runtime import vars as _vars
from ..store.events import BROWSER_FILE_CHOOSER, DELTA_PRESENTATION, SUBAGENTS_UPDATED
from ..base.tool_api import ToolContext
from .agent import BrowserWorker, failure_report, gate_tool
from ..base.timeconv import ms
from .lease import FINISHED, BrowserTask, LeaseError
from .phone import OPEN as PHONE_OPEN
from .phone import PhoneRuntime
from . import edition
from . import runtime as _runtime
from .runtime import ActionRefused, BrowserRuntime, live_capable, resolve_mode, vnc_capable

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..conf.config import Config
    from ..store.workspace import Workspace
    from ..store.events import EventBus

log = logging.getLogger("pam.browser")
# 卡片上给用户看的 Core 自写文案（BU-04）：按 [locale] language 出中英
TEXT = {"zh": {"ask": "等你操作：{why}", "co_ready": "结账：订单已填好，等你确认", "co_draft": "结账：整理购物车", "mine": "我的浏览器",
               "submit": "提交订单", "stopped": "停下了，订单没有提交", "sign_in": "需要你登录", "view": "查看 {site}", "open": "打开网页",
               "lost": "Familiar 重启了，这个窗口已关闭；再说一声我重新打开",
               "own_captcha": "需要你在网页上完成人机验证", "phone_captcha": "请在手机页面上完成人机验证，然后告诉我继续。",
               "own_password": "需要你自己输入或设置密码", "own_code": "需要你输入验证码", "own_identity": "需要你自己填实名、证件号或银行卡号",
               "registered": "在 {site} 用 {account} 提交了注册", "registered_msg": "「{title}」途中注册了账号：{items}。",
               "ask_msg": "「{title}」这一步要你自己来：{why}。点浏览器卡片上的「我来操作」，弄好后点「交还给 Familiar」，我从这一步接着做（{minutes} 分钟内没操作这次就先停下）。"},
        "en": {"ask": "Needs you: {why}", "co_ready": "Checkout: order ready for your review", "co_draft": "Checkout: reviewing cart", "mine": "My browser",
               "submit": "Placing order", "stopped": "stopped before the order was placed", "sign_in": "sign in", "view": "Viewing {site}", "open": "Opening page",
               "lost": "Familiar restarted and this window was closed; ask again and I'll reopen it",
               "own_captcha": "complete the human verification on the page", "phone_captcha": "Complete verification on your phone, then tell me to continue.",
               "own_password": "enter or set the password yourself", "own_code": "enter the verification code",
               "own_identity": "fill in the real-name, ID or bank card number yourself",
               "registered": "signed up on {site} with {account}", "registered_msg": "\"{title}\" signed up for an account along the way: {items}.",
               "ask_msg": "\"{title}\" needs you for this step: {why}. Tap \"Do it myself\" on the browser card, then \"Hand back to Familiar\" when done and I'll continue from here "
                          "(if nothing happens within {minutes} minutes I'll stop for now)."}}
# 卡片 / 电脑页上「为什么用不了、该怎么办」（record.unavailable）：browser_unavailable 按原因给建议，restarted 提示再说一声。
# 给用户的话只说现在用不了、谁能修；装什么、跑哪个脚本写进日志（agent.failure_report）和 docs/troubleshooting.md「云电脑」
UNAVAILABLE = {"zh": {"cloud": "云电脑没能启动", "phone": "手机浏览器没能打开", "restarted": "Familiar 重启了，这个窗口已关闭",
                      "hint_cloud": "运行 Familiar 的服务器缺少云电脑要用的组件，重试不会好，要管这台服务器的人来修，修法写在服务器日志里。只读网页文字的可以直接让我读，不用云电脑。",
                      "hint_disk": "服务器磁盘快满了，清出空间后再叫我。",
                      "preparing": "正在准备浏览器", "hint_preparing": "第一次用要先下载浏览器，下好了再叫我一次。只读网页文字的可以直接让我读。",
                      "hint_phone": "确认手机在线、Familiar 手机端开着并允许浏览器协作，再叫我一次。",
                      "hint_restarted": "登录状态还在，再说一声我重新打开。"},
               "en": {"cloud": "The cloud computer couldn't start", "phone": "Couldn't open the phone browser", "restarted": "Familiar restarted and this window was closed",
                      "hint_cloud": "The server running Familiar is missing parts the cloud computer needs, so retrying won't help. Whoever manages that server needs to fix it; the server log says how. If you only need a page's text, I can read it without the cloud computer.",
                      "hint_disk": "The server is almost out of disk space. Free some up, then ask again.",
                      "preparing": "Getting the browser ready", "hint_preparing": "The browser has to be downloaded before its first use. Ask again once it's done; if you only need a page's text, I can read it now.",
                      "hint_phone": "Make sure the phone is online with the Familiar app open and browser collaboration allowed, then ask again.",
                      "hint_restarted": "Your sign-ins are kept. Ask again and I'll reopen it."}}
RESTORE_WINDOW_S = float(os.environ.get("PAM_BROWSER_RESTORE_WINDOW_S", str(48 * 3600)))  # 重启后只把这段时间内活跃过的窗口列回来（更早的只改卡片）
CLOSED_KEEP_S = float(os.environ.get("PAM_BROWSER_CLOSED_KEEP_S", str(24 * 3600)))  # 关掉的窗口在 browser.sessions / browser_task.get 里再留这么久（看最后截图），之后自动移除
COMPUTER_UPDATED = "computer.updated"
SHUTDOWN_CANCEL_S = 2.0  # Core 关停：在途浏览器任务被取消后给它收尾的时间
SHUTDOWN_CLOSE_S = 4.0  # Core 关停：所有窗口一起 close 的上限，到点没关完的直接杀进程树


def restore_window_s() -> float:
    """重启后只把这段时间内活跃过的窗口列回来：配置表 PAM_BROWSER_RESTORE_S，没写用上面的常量。"""
    n = _vars.resolve("PAM_BROWSER_RESTORE_S", "PAM_BROWSER_RESTORE_WINDOW_S")
    return float(n) if n is not None else RESTORE_WINDOW_S


def closed_keep_s() -> float:
    n = _vars.resolve("PAM_BROWSER_CLOSED_KEEP_S", "PAM_BROWSER_CLOSED_KEEP_S")
    return float(n) if n is not None else CLOSED_KEEP_S


def reap_s() -> float:
    """回收间隔：内部常量 5 秒。"""
    return 5.0


def takeover_wait_s() -> float:
    """登录专家等用户接管的上限（秒）：policies/tools.toml browser.takeover_wait_s。"""
    return float(_vars.policy_value("tools", "browser.takeover_wait_s", 600.0, "PAM_BROWSER_TAKEOVER_WAIT_S"))


# 选文件卡的结果：给浏览器专家（模型）看的说明，不是界面文案
FC_NOTES = {"uploaded": "用户已在网页上传框里选好文件并传进去了；看一下页面再继续。",
            "cancelled": "用户没选文件，上传框已关；没有这个文件也继续，或在 report 里说明。",
            "timed_out": "等用户选文件超时，上传框已关；没有这个文件也继续，或在 report 里说明。"}


def file_chooser_wait_s() -> float:
    """agent 等用户选文件的上限（秒）：policies/tools.toml browser.file_chooser_wait_s。"""
    return float(_vars.policy_value("tools", "browser.file_chooser_wait_s", 600.0, "PAM_BROWSER_FILE_CHOOSER_WAIT_S"))
# 窗口停下等用户登录后，用户没在卡片上接管过就又派活（bugs-0.3.9.1 A12：用户问了个新问题，主 agent 先回「你登录好了」）
UNVERIFIED_FOR_MAIN = ("用户在这个窗口停下等他之后没有操作过，登录没有完成的证据：回复里不要说他已经登录好了，"
                       "只说在核实；浏览器看过页面后结果会交回，还要登录就再请他操作。")
UNVERIFIED_FOR_WORKER = "[Familiar 记录：你停下等用户之后，他没有操作过这个窗口，多半还没登录。先看页面是不是还要登录，不要当成已经登录；还要登录就照实报告。]"
RECONNECT_DELAYS_MS = [500, 1000, 2000, 5000, 10000]  # useBrowserSessionWebSocket
SCREENSHOT_URL = "/v1/browser/screenshot?task={task}&action={action}"
TASK_ID = re.compile(r"browser-task:[0-9a-f-]{36}")  # 用 fullmatch：$ 会放过结尾换行
ACTION_ID = re.compile(r"act_[0-9]{4,9}")  # runtime.screenshot 的 act_{n:04d}，n 过万后是 5 位；上限防超长文件名 OSError
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
DEFAULT_PROFILE = "default"
TARGETS = ("cloud", "phone")
EMPTY_STATE = '{"cookies": [], "origins": []}'  # 新档案：空的 Playwright storage_state


CLIPBOARD_MAX_CHARS = 200_000  # 接管时一次粘贴 / 复制 / 输入的上限（同 xclip.MAX_CHARS）
# 可接管的显示态。0.3.9.1 起含 completed：任务做完后窗口还留着（交互模式下留到空闲回收），用户打开它多半就是想接着自己操作，
# 而这时查看器里一个接管入口都没有（bugs-0.3.9 A2）。交还后状态回到 completed（lease._give_back）
TAKEOVER_STATES = frozenset({"working", "waiting", "needs_you", "paused", "failed", "completed"})
LIVE_SHOT_MIN_S = 1.0  # action=live 截图的最短间隔：多个查看器 / 连点刷新时共用上一张，不让 Chromium 连续截图


def _chromium_missing(ex: BaseException) -> bool:
    """Playwright 起浏览器时报的是「浏览器没装」（不是别的起不来）。"""
    return "Executable doesn't exist" in str(ex) or "playwright install" in str(ex)


@dataclass
class Entry:
    task: BrowserTask
    parent_session_id: str
    origin: str = "chat"
    unattended: bool = False  # 发起它的那一轮没人在场（origins.unattended）：不给接管、要批准的动作没授权就不出卡
    job_id: str | None = None  # 发起它的定时任务 / 点子（审批“只对这个定时任务”按它收窄，cards-approval CA-13）
    idea_id: str | None = None
    message_id: str | None = None  # 派这个任务的那条助手消息：审批卡挂在它后面（CA-04）
    presentation_id: str | None = None
    runtime: BrowserRuntime | None = None
    rt_id: str | None = None  # 运行环境登记表里这个窗口的记录
    run: asyncio.Task | None = None
    agent_id: str | None = None  # 当前这一轮对应的 subagents 行
    history: list[dict] = field(default_factory=list)  # 浏览器 agent 的上下文（同一窗口后续指令接着用）
    granted: dict[str, dict] = field(default_factory=dict)  # file_id -> {path, purpose}
    checkouts: dict[str, dict] = field(default_factory=dict)
    registrations: list[dict] = field(default_factory=list)  # 途中提交过的注册 {site, account}：收尾时告诉用户在哪注册、用了哪个号
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    closing: bool = False  # 关闭未确认时保留 runtime 和窗口名额
    viewer: dict | None = None
    file_chooser: dict | None = None  # 网页弹出的文件选择框：接管时 {multiple, accept}；Familiar 操作时专家调 ask_files 之后才有，带 agent_initiated=True 和模型写的 card
    _agent_fc: dict | None = None  # Familiar 操作时网页弹出的选择框 {multiple, accept}：专家还没出卡（没调 ask_files）时只记在这里，端上看不到
    _fc_notified: bool = False  # 专家下一步已收到过 file_chooser=pending；再来一步还没调 ask_files 就按取消处理
    _agent_fc_event: asyncio.Event | None = None  # Familiar 操作时弹出选择框后建；ask_files 挂在它上面，选好 / 取消 / 超时 / 任务停了时释放
    last_report: dict | None = None
    _activity: str = ""
    _last_sig: tuple = ()
    shot_lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # live_screenshot：同一窗口一次只截一张
    live_shot: tuple = (0.0, None)  # (截图时刻, JPEG)
    dismissed: bool = False  # 用户在列表里「关闭浏览器 / 从列表移除」过：不再出现在 computer.context（browser-ui 审查）
    profile: str = DEFAULT_PROFILE  # 用哪个浏览器档案（cookie / 登录态）；开窗口时定下，之后不变
    proactive: dict | None = None  # 派它的那一轮在做主动卡上确认过的事（ctx.turn["proactive"]）：提交照卡上的内容不再问，收尾时结果写回那张卡
    target: str = "cloud"  # cloud = 本机 Chromium；phone = Android 节点上的手机浏览器
    device_id: str | None = None  # target=phone 时的节点 id
    lost: bool = False  # Core 重启后从 browser_windows 表恢复的元数据：Chromium 已不在，只能看最后截图 / 从列表移除
    verification_tab: str | None = None
    took_over: bool = False  # 窗口停下等用户（登录、验证码）之后，用户在卡片上接管过没有；没接管过就不能当他已经登录好了
    stop_why: str = ""  # 不是用户自己停的（关掉了云电脑浏览器功能）：卡上和交回发起对话的说明写这个原因


def get_manager(app: "App") -> "BrowserManager":
    m = getattr(app, "_browser_manager", None)
    if m is None:
        m = BrowserManager(app, app.db, app.cfg, app.ws, app.bus)
        app._browser_manager = m
    return m


class BrowserManager:
    def __init__(self, app: "App", db: "DB", cfg: "Config", ws: "Workspace", bus: "EventBus"):
        self.app = app
        self.db, self.cfg, self.ws, self.bus = db, cfg, ws, bus
        self.entries: dict[str, Entry] = {}
        self.closing = False  # Core 关停中（shutdown 置 True）：不再开新窗口
        self.discarding = False  # 重置数据中（discard_all 置 True，做完调用方放回）：关窗口不写回档案，登录态不再落盘
        self.interactive = False  # pam serve 里为 True：有端可以看 / 接管；CLI 单次运行时任务结束即关窗
        self.root = cfg.data_dir / "browser"
        self.profiles_dir = self.root / "profiles"
        self._reaper: asyncio.Task | None = None
        self._drop_after: set[str] = set()  # 会话删了、窗口还在关：关完连目录和行一起删
        self.runtime_factory = self._start_runtime  # 测试可替换
        _runtime.VNC_PASSWORD = getattr(app.cfg, "vnc_password", "")
        _runtime.MIN_DISK_GB = float(getattr(app.cfg, "min_disk_gb", 20) or 20)
        use_egress = getattr(app.cfg, "browser_via_egress", False)
        _runtime.EGRESS_PROXY = (getattr(app.cfg, "egress_proxy", "") or "") if use_egress else ""
        _runtime.EGRESS_DIRECT = tuple(getattr(app.cfg, "egress_direct", ()) or ())
        self.phone_factory = PhoneRuntime.start  # target=phone 的运行时，测试可替换
        try:
            self.prune_tasks()
        except Exception:  # 清旧截图失败不挡开浏览器
            log.warning("清理旧浏览器窗口失败", exc_info=True)

    # ---------- 档案（browser.profiles） ----------

    # app.ws / uploads / artifacts 只在这里取一次
    @property
    def _ws(self): return self.ws

    @property
    def _uploads(self): return self.app.uploads

    @property
    def _artifacts(self): return self.app.artifacts

    def _push(self, e: Entry) -> None:
        """选文件卡的变化立刻推给各端（记录里的 file_chooser 变了）。"""
        self.emit(e, force=True)

    def profile_path(self, name: str) -> Path:
        if not PROFILE_RE.match(name or ""):
            raise ValueError(f"档案名只能是小写字母、数字、- 和 _，以字母或数字开头，最多 32 个字：{name!r}")
        return self.profiles_dir / f"{name}.json"

    def profile_names(self) -> list[str]:
        named = sorted(p.stem for p in self.profiles_dir.glob("*.json") if PROFILE_RE.match(p.stem) and p.stem != DEFAULT_PROFILE) \
            if self.profiles_dir.is_dir() else []
        return [DEFAULT_PROFILE, *named]

    def profile_users(self, name: str) -> list[str]:
        """正在用这个档案的活窗口（没关掉的）。"""
        return [tid for tid, e in self.entries.items() if e.profile == name and e.task.alive]

    def profile_list(self) -> list[dict]:
        out = []
        for n in self.profile_names():
            p = self.profile_path(n)
            out.append({"name": n, "is_default": n == DEFAULT_PROFILE, "in_use_by": self.profile_users(n),
                        "updated_at": p.stat().st_mtime if p.is_file() else None})
        return out

    def profile_create(self, name: str) -> dict:
        from ..base import design

        try:
            p = self.profile_path(name)
        except ValueError as ex:
            return {"error": str(ex)}
        if name == DEFAULT_PROFILE or p.exists():
            return {"error": f"档案 {name} 已存在"}
        cap = int(design.policy("tools").get("browser.profiles_max", 20))
        if len(self.profile_names()) - 1 >= cap:
            return {"error": f"命名档案已有 {cap} 个（上限）；先删掉不用的"}
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(EMPTY_STATE)
        return {"created": name, "profiles": self.profile_list()}

    def profile_delete(self, name: str) -> dict:
        try:
            p = self.profile_path(name)
        except ValueError as ex:
            return {"error": str(ex)}
        if name == DEFAULT_PROFILE:
            return {"error": "默认档案 default 不能删除"}
        if not p.is_file():
            return {"error": f"没有档案 {name}；现有 {self.profile_names()}"}
        users = self.profile_users(name)
        if users:
            return {"error": f"档案 {name} 正被窗口使用：{users}；先关掉这些窗口（browser action=close）再删"}
        p.unlink()
        return {"deleted": name, "profiles": self.profile_list()}

    # ---------- 派任务（browser.browse） ----------
    @staticmethod
    def _user_steering(ctx: ToolContext) -> bool:
        """这一轮是用户本人触发的（打字、点卡、在浏览器窗口上说话都算；tools.source_ok 成立）：只看结构化来源，不看文字。"""
        from ..tools import source_ok

        return source_ok(ctx)

    async def browse(self, ctx: ToolContext, a: dict) -> dict:
        tid = (a.get("task_id") or "new").strip()
        if not (a.get("task") or "").strip():  # S1 接口下必填校验在 agent.exec_tool，直接调 handler 也不能 KeyError
            return {"error": "action=browse 需要参数：task"}
        profile, target = a.get("profile"), a.get("target")
        bg = getattr(self.app, "background", None)
        if bg is not None and bg.paused() and (bg.owner() or bg.owns(ctx.session_id)):
            return {"error": "后台已暂停：Familiar 自己的活先不开浏览器任务，恢复后再做"}
        grants: list[tuple[Path, str]] = []  # 授权文件先验：放在开窗口之前，文件不对就什么都没建（原来先建窗口、会话、卡再验，留下一个永远排队的空窗口）
        for g in a.get("files") or []:
            name = g.get("file") if isinstance(g, dict) else None
            try:
                path = self._ws.path(name)
            except (ValueError, TypeError):
                return {"error": f"文件 {name} 不在工作区里"}
            if not path.is_file():
                return {"error": f"工作区里没有文件 {name}"}
            grants.append((path, g.get("purpose") or ""))
        if tid == "new":
            profile, target = profile or DEFAULT_PROFILE, target or "cloud"
            if target not in TARGETS:
                return {"error": f"target 只能是 {list(TARGETS)}"}
            if profile not in self.profile_names():
                return {"error": f"没有档案 {profile}；现有 {self.profile_names()}（只在用户要求时用 browser action=profiles 新建）"}
            device_id = None
            if target == "phone":
                chosen = nodes.pick(self.app, platforms=("android",), need_cmds={"android": (PHONE_OPEN,)}, device_id=a.get("device_id"),
                                    what="浏览器手机窗口只能用 Android 手机")
                if chosen.error:
                    return {"error": chosen.error + ("" if chosen.code == nodes.ASK else "；也可以用 target=cloud")}
                device_id = chosen.node_id
            e = self._new_entry(ctx.session_id, (a.get("title") or a["task"])[:60],
                                owner_kind="cron" if ctx.origin == "schedule" else "main_agent", origin=ctx.origin,
                                started_by=delegated.started_by(ctx), unattended=ctx.unattended,
                                profile=profile, target=target, device_id=device_id)
            task = e.task
            e.task.worker_session_id = self.app.session_store.new_session("subagent", title=task.title, parent_id=ctx.session_id,
                                                                    depth=ctx.depth + 1, context={"browser_task_id": task.task_id})
            self.entries[task.task_id] = e
            self._create_card(e)
            self._persist(e)
        else:
            e = self.entry(tid)
            if not e.task.alive:
                return {"error": f"窗口 {tid} 已结束（{e.task.status}）；用 task_id=\"new\" 开新窗口"}
            if (profile and profile != e.profile) or (target and target != e.target):
                return {"error": f"窗口 {tid} 用的是档案 {e.profile}、target={e.target}，开好后不能换；"
                                 f"要用别的档案或设备就 task_id=\"new\" 开新窗口"}
            if e.run and not e.run.done():
                if self._user_steering(ctx):  # 用户说了话（聊天框 / 浏览器窗口，统一收话口）且窗口还在干：把这句送进它的指令队列，同一件任务接着做
                    raw_src = str(a.get("source_message_id") or "").strip() or None
                    src, src_err = task_steer.resolve_source_message_for_steer(self.app, ctx, raw_src)
                    if src_err:
                        return src_err
                    target = BrowserSteerTarget(self.app, e, self)
                    state = await target.steer(str(a["task"]), source_message_id=src)
                    if state == task_steer.REJECTED:
                        return self.steer_refusal(e) or {"error": f"窗口 {tid} 现在收不了话"}
                    task_steer.mark(self.app, ctx, target, str(a["task"]), task_steer.STEER, state, source_message_id=src)
                    return {"task_id": tid, "queued": len(e.task.steer_queue), "reused": True,
                            "steer": {"target": {"kind": "browser", "id": tid}, "state": state}}
                return {"error": f"窗口 {tid} 还在工作；等它的结果回来，不要重复派"}
        unverified = tid != "new" and e.task.status == "needs_user" and not e.took_over
        # 每次派活都记下这次的来源与发起消息（同一窗口的后续指令可能来自新的一轮）
        e.job_id, e.idea_id = ctx.job_id, ctx.idea_id
        e.message_id = ctx.turn.get("message_id") or e.message_id
        if (pc := ctx.turn.get("proactive")) and getattr(self.app, "proactive_exits", None) is not None:
            e.proactive = pc
            self.app.proactive_exits.attach_run(pc["item_id"], e.task.task_id, "browser", attempt_id=pc.get("attempt_id"))
        for path, purpose in grants:
            e.granted[f"file_{len(e.granted) + 1}"] = {"path": path, "purpose": purpose}
        parts = [a["task"]]
        if a.get("url"):
            parts.append(f"起始地址：{a['url']}")
        if a.get("account_hint"):
            parts.append(f"登录账号：{a['account_hint']}")
        if a.get("answer_to"):
            parts.insert(0, f"[回答你的问题 {a['answer_to']}]")
        if e.target == "phone" and e.verification_tab and self._user_steering(ctx):
            e.verification_tab = None  # 手机上直接操作，用户下一条消息恢复任务。
        if unverified:
            parts.insert(0, UNVERIFIED_FOR_WORKER)
        if e.granted:
            parts.append("授权文件：" + "；".join(f"{k}（{v['purpose']}）" for k, v in e.granted.items()))
        instruction = "\n".join(parts)
        e.agent_id = self._handoff_row(e, ctx, instruction)
        e.task.set_status("queued")
        self.emit(e, force=True)
        e.run = asyncio.ensure_future(self._run(e, instruction, a.get("url") if tid == "new" else None, a.get("tab")))
        self.app.subagents.tasks[e.agent_id] = e.run  # 父会话 agent loop 按子 agent 机制等它、收 handoff
        self._ensure_reaper()
        note = "浏览器任务已开始，结果会自动交回给你，不要轮询，也不要重复派。回复里简短告诉用户在做，可以把 embed_token 放进回复显示浏览器卡片。"
        return {"accepted": True, "task_id": e.task.task_id, "status": "queued", "presentation_id": e.presentation_id,
                "embed_token": f"[[widget:{e.presentation_id}]]", **({"user_took_over": False} if unverified else {}),
                "note": UNVERIFIED_FOR_MAIN + note if unverified else note}

    def _handoff_row(self, e: Entry, ctx: ToolContext, instruction: str) -> str:
        aid = new_id("sub")
        self.app.subagents.put({"agent_id": aid, "parent_session_id": e.parent_session_id, "session_id": e.task.worker_session_id, "depth": ctx.depth + 1,
                                "title": f"浏览器任务 · {e.task.title}", "task": instruction, "status": "running", "model": self.cfg.model_for("subagent")})
        self.bus.emit(SUBAGENTS_UPDATED, {"agent_id": aid, "parent_session_id": e.parent_session_id, "depth": ctx.depth + 1,
                                              "change": "spawned", "browser_task_id": e.task.task_id})
        from ..initiative import push

        push.want_tell(self.app, ctx, f"sub:{aid}")
        return aid

    async def _run(self, e: Entry, instruction: str, url: str | None, tab: str | None) -> None:
        aid = e.agent_id
        report: dict
        final = "succeeded"
        try:
            e.task.set_status("starting")
            self.emit(e)
            rt = await self.runtime(e)
            if url:
                await rt.act({"tab": tab or rt.active, "actions": [{"kind": "navigate", "url": url}]})
            e.task.set_status("running")
            self.emit(e)
            report = await BrowserWorker(self, e).run(instruction)
        except asyncio.CancelledError:
            from ..tasking import background
            from ..runtime import shutdown
            from ..base import locale as i18n

            why = (self.db.one("SELECT error FROM subagents WHERE agent_id=?", (aid,)) or {}).get("error") if aid else None
            paused = bool(why) and why == background.note(i18n.effective(self.app))  # 后台总暂停叫停的：卡上照实写
            report = {"status": "blocked", "reason": "paused" if paused else "other", "summary": f"{why}，停下了。" if paused else "浏览器任务被停止。"}
            if e.stop_why:  # 功能关掉叫停的（modules.halt）：卡上写这个原因
                report = {"status": "blocked", "reason": "other", "summary": f"浏览器任务{e.stop_why}。"}
            if e.task.alive and not shutdown.stopping():  # 从哪里停的（子任务行、停止键之前的连带、运行中心）都记已停止、收回窗口，卡片不再转圈（T-021）
                e.task.stop()
                bg.spawn(self.close_runtime(e), name="browser.close_runtime")
            self._finish(e, aid, report, "cancelled")
            raise
        except Exception as ex:
            log.exception("browser task %s", e.task.task_id)
            report = failure_report(ex, getattr(self.cfg, "language", "zh"), started=e.runtime is not None)
            final = "failed"  # 浏览器 / 模型本身出了错（不是网站拦了你）：子任务行记失败，不是「做完了」——否则结果页、任务交回都写成完成
            if e.task.alive:
                e.task.set_status("failed")
        else:
            if e.task.alive:
                st = report.get("status")
                user_only_reasons = ("sign_in", "verification_code", "sign_in_required") + (("captcha",) if edition.human_verification_only() else ())
                needs_you = report.get("reason") in user_only_reasons
                if needs_you:
                    e.took_over = False
                e.task.set_status("completed" if st == "completed" else "needs_user" if needs_you else "awaiting_user_input" if st == "needs_input"
                                  else "completed")
        self._finish(e, aid, report, final)
        if e.runtime and not self.interactive:  # CLI：没有端能看这个窗口，结束就关（保存 cookie）
            await self.close_runtime(e)

    def _finish(self, e: Entry, aid: str | None, report: dict, status: str) -> None:
        self._drop_steers(e)  # 这一次跑完了：收尾前最后一步到的话没人取了（steer_refusal 之后也不再收），逐条记 cancelled，不留在「排队」
        e.last_report = report
        e.task.report = report
        self.emit(e, force=True)
        self._register_downloads(e)
        ex = getattr(self.app, "proactive_exits", None)
        if e.proactive and ex is not None:  # 做主动卡上确认过的事：结果写回那张卡
            ex.run_ended_card(e.proactive["item_id"], e.task.task_id, self.card_outcome(report, status))
        try:
            self._pay_outcome(e, report, status)
        except Exception:  # 写不上付款卡不挡收尾
            log.exception("browser pay card outcome")
        if status != "cancelled":
            from ..tasking.task_done import from_browser

            try:
                from_browser(self.app, e.task.task_id, e.task.title, report, e.parent_session_id)
            except Exception:  # 写回失败不挡收尾
                log.exception("browser task done write-back")
        self._tell_registered(e)
        if not aid:
            return
        text = self.handoff_text(e, report)
        for r in e.registrations:
            r["handed"] = True
        self.app.subagents.patch(aid, status=status, result=text[:20000], error=None if status == "succeeded" else self._error_note(report, status), finished_at=now())
        self.bus.emit(SUBAGENTS_UPDATED, {"agent_id": aid, "change": "finished", "status": status, "browser_task_id": e.task.task_id})
        self.app.subagents.tasks.pop(aid, None)
        if self.app.agent.turns.task(e.parent_session_id) is None:  # 父会话没在跑：交给 Agent 创建隐藏 handoff 回合
            self.app.agent.recovery.handoff_ready(e.parent_session_id)

    @staticmethod
    def card_outcome(report: dict, status: str):
        """浏览器任务收尾 → 主动卡上的结果。停在登录 / 验证码 / 要他回话 = 在做（等你…），不算办成也不算没办成；给 proactive_exits.run_ended_card 当状态映射。"""
        def outcome(t):
            st, reason = report.get("status"), report.get("reason")
            if status == "cancelled":
                why = card_result.Why.STOPPED
            elif st == "completed":
                why = card_result.Why.DONE
            elif reason in ("sign_in", "sign_in_required"):
                why = card_result.Why.SIGN_IN
            elif reason == "verification_code":
                why = card_result.Why.CODE
            elif st == "needs_input":
                why = card_result.Why.NEEDS_INPUT
            else:
                why = card_result.Why.FAILED
            return card_result.card(why, t, str(report.get("summary") or t("浏览器里没做成", "It didn't work in the browser")))
        return outcome

    def _register_downloads(self, e: Entry) -> None:
        """浏览器里下载的文件复制进工作区 outputs/downloads/，登记成产物并在发起会话建文件卡（和 agent 写出的文件同一条链路）。
        每个下载存好时立刻调一次（runtime.on_download_done），任务收尾再兜底调一次；已登记的（有 artifact_id）跳过。
        发起会话正在回复：卡由那一轮结束时挂到回复上；会话已经空闲：直接发一条带卡的消息。"""
        import filecmp
        import shutil

        dl = [d for d in (e.runtime.downloads if e.runtime else []) if d.get("file") and not d.get("artifact_id")]
        if not dl:
            return
        sid, pids = e.parent_session_id, []
        for d in dl:
            try:
                src = Path(d["file"])
                rel = f"outputs/downloads/{src.name}"
                dst = self._ws.path(rel)
                dst.parent.mkdir(parents=True, exist_ok=True)
                n = 1
                while dst.exists() and not filecmp.cmp(src, dst, shallow=False):  # 工作区里已有同名的别的文件：另起名，不覆盖
                    n += 1
                    rel = f"outputs/downloads/{src.stem}_{n}{src.suffix}"
                    dst = self._ws.path(rel)
                if not dst.exists():
                    shutil.copyfile(src, dst)
                r = self._artifacts.publish(rel, sid, title=d.get("name") or src.name, source="browser", source_url=d.get("url", ""))
                d["artifact_id"], d["workspace_path"] = r["artifact_id"], rel
                pids.append(r["presentation_id"])
            except Exception as ex:  # noqa: BLE001  单个文件失败不影响任务收尾
                log.warning("register download %s: %r", d.get("file"), ex)
        if pids and self.app.agent.turns.task(sid) is None:
            from ..base.locale import effective
            from ..chat.presentations import token

            head = "Files downloaded in the browser:" if effective(self.app) == "en" else "浏览器里下载的文件："
            self.app.session_store.post_agent_message(sid, head + "\n" + "\n".join(token(x) for x in pids), meta={"source": "browser"})

    def registered(self, e: Entry, url: str, account: str) -> None:
        from urllib.parse import urlparse

        site = (urlparse(url).hostname or url or "").lower()
        if not any(r["site"] == site and r["account"] == account for r in e.registrations):
            e.registrations.append({"site": site, "account": account, "told": False})

    def _registered_items(self, rows: list[dict]) -> str:
        from ..base.locale import effective

        sep = "; " if effective(self.app) == "en" else "；"
        return sep.join(self.text("registered", site=r["site"], account=r["account"]) for r in rows)

    def _tell_registered(self, e: Entry) -> None:
        """后台（定时 / 主动 / 别的会话）起的任务途中注册了账号：在主对话里说一句（DEC-63），让用户知道在哪、用哪个号注册了。
        从主对话派的由 handoff 里的 registered 行交给主助手回复时说。每个注册只说一次。"""
        new = [r for r in e.registrations if not r["told"]]
        if not new:
            return
        try:
            main = self.app.session_store.main_session_id()
            if e.parent_session_id == main:
                return
            self.app.session_store.post_agent_message(main, self.text("registered_msg", title=e.task.title, items=self._registered_items(new)),
                                              meta={"source": "browser", "browser_task_id": e.task.task_id})
            for r in new:
                r["told"] = True
        except Exception:  # 说不出去不影响收尾
            log.exception("browser registered notice")

    def handoff_text(self, e: Entry, r: dict) -> str:
        lines = [f"browser_task_id: {e.task.task_id}", f"status: {r.get('status')}" + (f"（{r['reason']}）" if r.get("reason") else ""),
                 "summary: " + self._page_text(str(r.get("summary", "") or ""))]
        if r.get("reason") in ("model_unavailable", "browser_unavailable"):  # 原始错误只给主 agent 参考，回复用户时说 summary 里的原因，不念异常原文
            lines.append(f"detail（不要原样转述给用户）: {r.get('detail', '')}")
        if r.get("question_id"):
            lines.append(f"question_id: {r['question_id']}（回答时 browser.browse task_id={e.task.task_id} answer_to={r['question_id']}，答案写在 task）")
        if r.get("outcome"):
            lines.append(f"order_outcome: {r['outcome']}")
        if r.get("products"):
            lines.append("products: " + self._page_text(json.dumps(r["products"], ensure_ascii=False)[:2000]))
        dl = e.runtime.downloads if e.runtime else []
        if dl:
            lines.append("downloads: " + "; ".join(d.get("workspace_path") or d["file"] for d in dl)
                         + ("（下载完成时已存进工作区并发了文件卡，不用再转存）" if any(d.get("artifact_id") for d in dl) else ""))
        regs = [x for x in getattr(e, "registrations", []) if not x.get("handed")]
        if regs:
            told = all(x["told"] for x in regs)
            lines.append("registered: " + self._registered_items(regs)
                         + ("（已在主对话告诉用户）" if told else "（回复用户时说清在哪个网站、用哪个手机号或邮箱注册的；是否注册成功以 summary 为准）"))
        if r.get("reason") == "browser_unavailable":
            lines.append("不要再派 browser.browse 重试（环境没好之前都会一样）。")
        elif r.get("status") != "completed" and self.interactive and e.task.alive and e.task.owner_kind != "cron" and e.runtime is not None:
            lines.append("用户可以在浏览器卡片上操作这个窗口；交还后用同一个 task_id 继续。")  # 窗口根本没起来时没有可操作的画面，不这么说
        return "\n".join(lines)

    def _error_note(self, report: dict, status: str) -> str:
        """subagents.error：只写状态和原因代码，不放报告摘要（摘要引述网页原文，已包好标记放在 result 里，S-IJ-8）。"""
        st = str(report.get("status") or status)
        return st + (f"（{report['reason']}）" if report.get("reason") else "")

    def _page_text(self, text: str) -> str:
        """B:safety-diligence S-IJ-8：报告的摘要和商品引述了网页内容，包进外部内容标记；task_id、状态和给你的操作说明留在外面。
        先截到 [injection].browser_summary_max_chars 再包，结尾标记保证完整。"""
        if not text:
            return text
        from ..guard import safety
        from ..base.locale import effective

        cap = int(safety.design.policy("safety").get("injection.browser_summary_max_chars", 8000))
        if len(text) > cap:
            text = text[:cap] + "…（截断）"
        return "\n" + safety.wrap_external(text, safety.source_label("browser.browse", "浏览器任务"), effective(self.app))

    def text(self, key: str, **kw) -> str:
        from ..base.locale import effective

        return TEXT["en" if effective(self.app) == "en" else "zh"][key].format(**kw)

    @staticmethod
    def _nobody(e: Entry) -> bool:
        """发起它的那一轮没人能来接管 / 选文件：定时任务、主动消息，以及 origins 里没人在场的来源。"""
        return e.unattended or e.origin in ("schedule", "proactive", "proactive_work")

    def takeover_allowed(self, e: Entry) -> bool:
        """BU-13：只给前台任务接管——运行时活着，且不是定时 / 主动 / 非交互任务；手动窗口（owner_kind=user）可以。"""
        if e.runtime is None or not e.task.alive or e.target == "phone":  # 手机窗口没有 VNC：用户在手机上自己看、自己点
            return False
        if e.task.owner_kind == "user":
            return True
        if e.task.display_status not in TAKEOVER_STATES:  # agent 还在做、在等你、失败或已做完但窗口还在：能接管；排队 / 启动中 / 已停止不行
            return False
        return self.interactive and e.task.owner_kind != "cron" and not self._nobody(e)

    # ---------- 运行时 ----------
    async def runtime(self, e: Entry) -> BrowserRuntime:
        async with e.lock:
            if getattr(e, "closing", False):
                raise LeaseError("invalid_state", "浏览器窗口停止中，尚未确认关闭")
            if e.runtime is None:
                if not e.task.alive:
                    raise LeaseError("invalid_state", f"浏览器任务 {e.task.task_id} 已结束")
                if self.closing:
                    raise LeaseError("invalid_state", "Familiar 正在关闭，不开新的浏览器窗口")
                d = self.root / "tasks" / re.sub(r"[^\w-]", "_", e.task.task_id)
                if e.target != "phone":
                    from ..runtime.procs import disk_low

                    low = disk_low(diskspace.env_floor_gb(self.app, getattr(self.cfg, "min_disk_gb", 20)), "/", str(getattr(self.cfg, "data_dir", "/")))
                    if low:
                        raise LeaseError("disk_low", low)
                if e.target == "phone":
                    e.runtime = await self.phone_factory(e.task.task_id, d, app=self.app, node_id=e.device_id, profile=e.profile)
                else:
                    self._check_preparing()
                    await self._pool_enter(e)  # 窗口全局上限（pools.window_capacity）：满了排队不拒绝
                    try:
                        try:
                            e.runtime = await self.runtime_factory(e.task.task_id, d, self.profile_path(e.profile))  # 读这个窗口自己的档案
                        except Exception as ex:
                            self._check_preparing(missing=_chromium_missing(ex))
                            raise
                    except BaseException:
                        self._pool_leave(e)  # 没开成（含被取消）：名额还回去
                        raise
                    await self._fit(e)
                    await self._rt_started(e)  # 运行环境登记（影子，默认关）：这个窗口起的进程记一份，只写不读
                    # 下载一存好就登记出卡，不等任务收尾（agent 下载和用户接管时手动下载都走这里）
                    e.runtime.on_download_done = lambda item, e=e: self._register_downloads(e)
                    e.runtime.on_file_chooser = lambda fc, e=e: asyncio.ensure_future(self._file_chooser_opened(e, fc))
                    e.runtime.user_controls = lambda e=e: e.task.user_controls
                    e.runtime.lease_left = lambda e=e: max(0.0, e.task.expires_at - e.task.clock())
                    if getattr(e.runtime, "cast", None) is not None:
                        e.runtime.cast.user_controls = lambda e=e: e.task.user_controls
                e.task.clipboard_supported = bool(getattr(e.runtime, "clipboard_capable", False))
            return e.runtime

    async def _start_runtime(self, task_id: str, root: Path, storage_state: Path | None = None) -> BrowserRuntime:
        """默认的窗口工厂：限额取 [browser]，夹到外层以内；写得比外层宽且 on_violation=refuse 就不开。"""
        from ..runtime import nesting

        try:
            limits = nesting.spawn_limits(self.app, "browser")
        except nesting.NestingRefused as ex:
            raise LeaseError("limit_exceeds_outer", str(ex)) from None
        return await BrowserRuntime.start(task_id, root, storage_state, limits=limits)

    def _rt_env(self, name: str, *a: Any) -> None:
        """运行环境登记的挂点：全程不抛。"""
        try:
            env = getattr(self.app, "runtime_env", None)
            if env is not None:
                getattr(env, name)(*a)
        except Exception:
            log.debug("runtime_env.%s", name, exc_info=True)

    async def _pool_enter(self, e: Entry) -> None:
        env = getattr(self.app, "runtime_env", None)
        if env is None:
            return
        from ..runtime.pools import PoolTimeout

        try:
            await env.window_acquire(e)
        except PoolTimeout:
            raise LeaseError("pool_timeout", "浏览器窗口排队太久，已放弃；等别的窗口关掉后再试") from None

    def _pool_leave(self, e: Entry) -> None:
        env = getattr(self.app, "runtime_env", None)
        if env is not None:
            env.window_release(e)

    async def _rt_started(self, e: Entry) -> None:
        try:
            env = getattr(self.app, "runtime_env", None)
            if env is not None and e.runtime is not None:
                await env.browser_started(e, e.runtime)
        except Exception:
            log.debug("runtime_env.browser_started", exc_info=True)

    async def close_runtime(self, e: Entry) -> None:
        async with e.lock:
            if getattr(e, "file_chooser", None) is not None or getattr(e, "_agent_fc_event", None) is not None:
                self._drop_file_chooser(e)  # 窗口都要关了：等着的选择框和选文件卡一起作废
            rt = e.runtime
            e.task.clipboard_supported = False
            if rt:
                e.closing = True
                self._rt_env("browser_closing", e)
                if not self.discarding:
                    try:
                        await rt.save_state(self.profile_path(e.profile))  # 合并写回这个窗口自己的档案（手机运行时什么都不做）
                    except Exception as ex:  # noqa: BLE001
                        log.debug("save_state: %r", ex)
                # 先中止 observe, listen 等监视任务避免在 close 过程中触发
                if hasattr(rt, 'stop_monitoring'):
                    try:
                        await rt.stop_monitoring()
                    except Exception as ex:  # noqa: BLE001
                        log.debug("stop_monitoring: %r", ex)
                try:
                    await rt.close()
                except BaseException:  # 取消 / 异常：进程可能还在，登记留着标 stopping（C10），交给对账
                    self._rt_env("browser_closed", e, False)
                    raise
                else:
                    e.runtime = None
                    e.closing = False
                    self._rt_env("browser_closed", e, True)
                    self._pool_leave(e)

    # ---------- 专家 steer/kill ----------
    @staticmethod
    def steer_refusal(e: "Entry") -> dict | None:
        """这个窗口现在能不能收指令：能返回 None，不能返回 {error}（steer 和用户插话共用）。"""
        if e.task.status in FINISHED:
            return {"error": f"窗口 {e.task.task_id} 已结束（{e.task.status}）"}
        if e.task.status not in ("running", "awaiting_user_input"):  # 内部状态词（lease.STATUSES），不是显示态 waiting
            return {"error": f"窗口 {e.task.task_id} 当前状态 {e.task.status} 不支持 steer"}
        return None

    async def steer(self, task_id: str, command: str, args: dict | None = None, *, source_message_id: str | None = None) -> dict:  # default-ok: None = 这条指令没有对应本轮用户消息，不写回执
        """专家中途指挥 / 用户插话：向 agent 循环注入一条指令，agent 下一轮拿到后执行。
        source_message_id：这句话来自本轮哪条用户消息（agent 取走时按 id 回执 delivered）。"""
        e = self.entry(task_id)
        if (why := self.steer_refusal(e)) is not None:
            return why

        steer_id = f"steer_{uuid.uuid4().hex[:8]}"
        steer_cmd = {
            "id": steer_id,
            "source_message_id": str(source_message_id) if source_message_id else None,
            "command": command,
            "args": args or {},
            "enqueued_at": now()
        }
        e.task.steer_queue.append(steer_cmd)
        e.task.touch()
        e.changed.set()  # 通知 agent 循环有新指令
        self.emit(e, force=True)
        return {"task_id": task_id, "steer_id": steer_id, "queued": len(e.task.steer_queue)}

    def _drop_steers(self, e: "Entry") -> None:
        """任务被停 / 终止：没交出去的指令作废（逐条记 cancelled）。"""
        e.task.steer_queue.clear()
        task_steer.cancel_pending(self.app, "browser", e.task.task_id)

    async def kill(self, task_id: str) -> dict:
        """专家立即终止：设置 kill 标志位，agent 循环下一轮检查后立即退出。"""
        e = self.entry(task_id)
        if e.task.status in FINISHED:
            return {"error": f"窗口 {task_id} 已结束（{e.task.status}）"}

        self._drop_steers(e)
        e.task.kill_requested = True
        e.task.touch()
        e.changed.set()  # 通知 agent 循环检查 kill
        self.emit(e, force=True)

        # 如果有运行中的 agent task，取消它
        if e.run and not e.run.done():
            e.run.cancel()

        return {"task_id": task_id, "kill_requested": True}

    # ---------- 用户 tab 管理（查看器 tab 条：specs/browser-ui.md §1-8 一个窗口可多 tab）----------
    async def tab_list(self, task_id: str) -> dict:
        e = self.entry(task_id)
        if e.runtime is None or e.target == "phone":
            return {"tabs": []}
        return {"tabs": await e.runtime.tab_list()}

    async def tab_select(self, task_id: str, tab: str | None) -> dict:
        e = self.entry(task_id)
        if e.runtime is None:
            raise LeaseError("invalid_state", "这个窗口当前没有运行中的浏览器")
        if not tab:
            raise LeaseError("bad_request", "缺少参数：tab")
        await e.runtime.tabs_op({"kind": "select", "tab": tab})
        self.emit(e, force=True)
        return {"tabs": await e.runtime.tab_list(), "task": self.record(e)}

    async def tab_close(self, task_id: str, tab: str | None) -> dict:
        e = self.entry(task_id)
        if e.runtime is None:
            raise LeaseError("invalid_state", "这个窗口当前没有运行中的浏览器")
        if not tab:
            raise LeaseError("bad_request", "缺少参数：tab")
        await e.runtime.tabs_op({"kind": "close", "tab": tab})
        self.emit(e, force=True)
        return {"tabs": await e.runtime.tab_list(), "task": self.record(e)}

    async def wait_if_user_controls(self, e: Entry) -> bool:
        """用户控制中：阻塞到交还（或租约过期）。返回是否等过。"""
        waited = False
        while e.task.user_controls:
            waited = True
            e.changed.clear()
            try:
                await asyncio.wait_for(e.changed.wait(), 1.0)
            except asyncio.TimeoutError:
                pass
            if e.task.expire_if_due():
                await self._viewonly(e, True)
                self.emit(e, force=True)
        return waited

    async def ask_user_takeover(self, e: Entry, why: str) -> str:
        """登录专家：请用户接管浏览器亲自操作。返回 released / unavailable / timed_out。"""
        if e.task.owner_kind == "cron" or self._nobody(e) or not self.interactive:
            return "unavailable"
        e.task.set_status("needs_user")
        e.took_over = False
        e.task.steps.append({"action_id": f"ask_{uuid.uuid4().hex[:6]}", "title": self.text("ask", why=why[:80]), "updated_at_ms": ms(now())})
        self.emit(e, force=True)
        self._tell_takeover(e, why)
        loop = asyncio.get_running_loop()
        end = loop.time() + takeover_wait_s()
        while not (e.task.user_controls or e.took_over):  # took_over：接管后很快就交还的，这里醒来时已经交回来了，也算接管过
            if loop.time() > end or not e.task.alive:
                return "timed_out"
            e.changed.clear()
            try:
                await asyncio.wait_for(e.changed.wait(), 1.0)
            except asyncio.TimeoutError:
                pass
        await self.wait_if_user_controls(e)
        e.task.set_status("running")
        self.emit(e, force=True)
        return "released"

    def _tell_takeover(self, e: Entry, why: str) -> None:
        """要他接管时在发起的会话里说一句并弹通知：只把卡片标成「等你处理」，他不盯着卡片就不知道，等满 takeover_wait_s() 白白超时。"""
        sid = e.parent_session_id
        if not sid:
            return
        try:
            text = self.text("ask_msg", title=e.task.title, why=why.strip().rstrip("。.")[:80], minutes=max(1, round(takeover_wait_s() / 60)))
            mid = self.app.session_store.add_message(sid, "assistant", text, meta={"source": "browser", "browser_task_id": e.task.task_id, "takeover_ask": True})
            self.app.session_store.emit_bot_message(sid, mid, e.task.title, text, source="reply", notify_title=e.task.title,
                                            push_cls="blocked", push_key=f"browser:{e.task.task_id}")
        except Exception:  # 说不出去不影响等接管
            log.exception("browser takeover notice")

    async def cooldown(self, e: Entry, seconds: int) -> str:
        e.changed.clear()
        try:
            await asyncio.wait_for(e.changed.wait(), seconds)
        except asyncio.TimeoutError:
            return "time_up"
        await self.wait_if_user_controls(e)
        return "interrupted_by_takeover"

    async def approve(self, e: Entry, name: str, payload: dict, approval: str) -> bool:
        # 一个浏览器任务 = “只对这个任务”的作用域：turn_id 取 browser_task_id，同一任务里下一次送审 match_grant 拿它来比（CA-13）；
        # 定时任务 / 点子发起的带上 job_id / idea_id，“对这个定时任务始终允许”才落到那个任务上
        origin = e.origin if e.origin in ("chat", "schedule", "idea", "feed", "proactive") else "chat"
        ctx = ToolContext(session_id=e.parent_session_id, origin=origin, job_id=e.job_id, idea_id=e.idea_id, turn_id=e.task.task_id,
                          unattended=e.unattended, turn={**({"proactive": e.proactive} if e.proactive else {}), "approval_invocation_id": new_id("browser-action")},
                          allow=ALLOW_ALL)
        prev = e.task.status
        e.task.set_status("awaiting_user_input")
        self.emit(e, force=True)
        extra: dict = {}
        last = next((st for st in reversed(e.task.steps) if st.get("screenshot")), None)
        if approval == "payment" and last:  # 付款卡带商户页截图（CA-09）
            extra["screenshot_url"] = SCREENSHOT_URL.format(task=e.task.task_id, action=last["screenshot"]["action_id"])
        gate = await self.app.sentinel.gate_for_task(gate_tool(name, approval), payload, ctx, message_id=e.message_id, card_extra=extra)
        if e.task.alive:
            e.task.set_status(prev if prev in ("running",) else "running")
            self.emit(e, force=True)
        if gate.allowed and isinstance(payload.get("action"), dict):
            action = payload["action"]
            action.clear()
            action.update(gate.args["action"])
        return gate.allowed

    def _pay_outcome(self, e: Entry, report: dict, status: str) -> None:
        """这个任务里批准过的付款卡：任务结束时写回结果（T-184）——下单成功 = 已付；提交了但没看到确认、被停在提交之后 = 结果不明；没提交 = 没付成。"""
        r = self.db.one("SELECT approval_id FROM approvals WHERE turn_id=? AND tool='checkout.submit' AND status='approved' AND audit=0"
                            " ORDER BY decided_at DESC LIMIT 1", (e.task.task_id,))
        if not r:
            return
        submitted = any(co.get("status") == "submitted" for co in e.checkouts.values())
        placed = report.get("outcome")
        uncertain = any(co.get("status") == "submission_unknown" for co in e.checkouts.values())
        if submitted and placed == "placed" and status != "cancelled":
            self.app.sentinel.set_outcome(r["approval_id"], "paid")
        elif submitted or uncertain or placed == "unknown":
            self.app.sentinel.set_outcome(r["approval_id"], "unknown")
        else:
            why = self.text("stopped") if status == "cancelled" else str(report.get("summary") or "")
            self.app.sentinel.set_outcome(r["approval_id"], "unpaid", why)

    def record_checkout(self, e: Entry, a: dict) -> dict:
        cid = a.get("checkout") or next((k for k, v in e.checkouts.items() if v["tab"] == a["tab"] and v["status"] in ("draft", "ready")), None) \
            or f"co_{uuid.uuid4().hex[:8]}"
        co = {**e.checkouts.get(cid, {}), **{k: v for k, v in a.items() if v is not None}, "checkout_id": cid}
        e.checkouts[cid] = co
        self.set_activity(e, self.text("co_ready" if a["status"] == "ready" else "co_draft"))
        return co

    # ---------- 卡片 / 事件 ----------
    def record_step(self, e: Entry, title: str, shot: dict, view: dict) -> None:
        e.task.active_tab = {"title": view.get("title") or "", "url": view.get("url") or "", "target_id": view.get("tab")}
        # 卡片第二行只放给用户看的短语：没有 intent 的观察步骤不露网页标题或原始 URL，title 由 view_title 给（自定）
        act = e._activity or title
        e.task.steps.append({"action_id": shot["action_id"], "title": act[:120], "active_tab": e.task.active_tab,
                             "screenshot": {"action_id": shot["action_id"], "width": shot["width"], "height": shot["height"], "updated_at_ms": ms(now())},
                             "updated_at_ms": ms(now())})
        del e.task.steps[:-50]
        e._activity = ""
        e.task.touch()
        self.emit(e)

    def view_title(self, view: dict) -> str:
        """没有 intent 的观察步骤（打开页面、查看窗口）的卡片短语：「查看 {域名}」，无域名时「打开网页」"""
        from urllib.parse import urlparse

        u = urlparse(view.get("url") or "")
        host = (u.hostname or "").lower().removeprefix("www.") if u.scheme in ("http", "https") else ""
        return self.text("view", site=host) if host else self.text("open")

    def set_activity(self, e: Entry, intent: str) -> None:
        e._activity = intent

    def bus_activity(self, e: Entry, name: str, a: dict) -> None:
        if name == "browser.act" and a.get("intent"):
            self.set_activity(e, a["intent"])

    def screens_dir(self, task_id: str) -> Path | None:
        """截图目录：内存里有这个任务直接用；没有（Core 重启后旧卡片）就按约定路径查盘，task_id 须是 browser-task:<uuid> 防穿越"""
        if task_id not in self.entries and not TASK_ID.fullmatch(task_id):
            return None
        return self.root / "tasks" / re.sub(r"[^\w-]", "_", task_id) / "screens"

    def screenshot_path(self, task_id: str, action_id: str) -> Path | None:
        d = self.screens_dir(task_id)
        if d is None or not ACTION_ID.fullmatch(action_id):
            return None
        p = d / f"{action_id}.jpg"
        return p if p.is_file() else None

    async def live_screenshot(self, task_id: str) -> bytes | None:
        """窗口此刻的画面（JPEG）：查看器在实时画面没到 / 连不上时拿它垫底并定时刷新。窗口没在运行、是手机窗口或截不出来 → None（调用方退回最近一步的截图）。
        不续窗口租约（挂着查看器不该让窗口永不回收）；LIVE_SHOT_MIN_S 内重复要图直接给上一张。"""
        e = self.entries.get(task_id)
        rt = e.runtime if e else None
        if rt is None or e.target == "phone" or not e.task.alive or not hasattr(rt, "live_jpeg"):
            return None
        async with e.shot_lock:
            at, data = e.live_shot
            if data is not None and now() - at < LIVE_SHOT_MIN_S:
                return data
            try:
                data = await rt.live_jpeg()
            except Exception as ex:  # noqa: BLE001  页面正在跳转 / 关闭、Chromium 截图超时
                log.debug("live screenshot %s: %r", task_id, ex)
                return None
            e.live_shot = (now(), data)
            return data

    def latest_screenshot_on_disk(self, task_id: str) -> str:
        d = self.screens_dir(task_id)
        names = [f.stem for f in d.glob("act_*.jpg") if ACTION_ID.fullmatch(f.stem)] if d and d.is_dir() else []
        return max(names, key=lambda n: int(n[4:]), default="")

    def record(self, e: Entry) -> dict:
        # 刷新 tab 列表：运行时活着就从 Playwright 同步快照（title 取缓存），没运行时清空。
        # 给查看器 tab 条用（specs/browser-ui.md §1-8 一个窗口可多 tab）；latest_tab 只给当前 tab，tabs 给整窗。
        if e.runtime is not None and e.target != "phone":
            try:
                e.task.tabs = e.runtime.tab_snapshot()
            except Exception:  # noqa: BLE001  运行时刚好关窗等
                e.task.tabs = []
        else:
            e.task.tabs = []
        r = e.task.record(preview_available=e.runtime is not None, screenshot_url=SCREENSHOT_URL)
        if e.closing:
            r["status"], r["status_label"] = "stopping", "停止中"
        ok, _ = live_capable()
        rt = e.runtime if e.target != "phone" else None
        proto = (getattr(rt, "stream_protocol", None) or ("websockify/rfb" if getattr(rt, "vnc_ws_port", None) else None)) if rt is not None else None
        r["vnc_available"] = bool(ok and proto)
        r["stream_protocol"] = proto if r["vnc_available"] else None  # 查看器据此选 noVNC 或 cast.js
        r["vnc_url"] = f"/v1/browser/vnc?task={e.task.task_id}"
        r["presentation_id"] = e.presentation_id
        r["takeover_allowed"] = self.takeover_allowed(e)
        r["target"], r["profile"], r["device_id"] = e.target, e.profile, e.device_id
        r["file_chooser"] = e.file_chooser if e.task.user_controls or e._agent_fc_event is not None else None
        dl = e.runtime.downloads if e.runtime else []
        registered = [d for d in dl if d.get("artifact_id") and d.get("workspace_path")]
        if registered:
            r["downloads"] = [{"name": d.get("name") or Path(d.get("workspace_path", "")).name,
                                "workspace_path": d["workspace_path"]} for d in registered]
        r["unavailable"] = self.unavailable(e)
        return r

    def _check_preparing(self, missing: bool = False) -> None:
        """本机核的浏览器还在后台下载（或刚发现没装、这就开始下）：不起浏览器，抛 browser_preparing，带上已下载多少（browser/install.py）。"""
        from . import install

        lang = getattr(self.cfg, "language", "zh")
        if missing and install.preparing(lang) is None and resolve_mode() == "cast":
            install.kick(self.cfg.data_dir)
        msg = install.preparing(lang)
        if msg:
            raise LeaseError("browser_preparing", msg)

    def unavailable(self, e: Entry) -> dict | None:
        """窗口没有执行能力时给用户看的原因和建议（状态写「在运行」实际起不来 = MVP E01/E07 失败，所以要明说）；能用时 None。"""
        rep = e.task.report or {}
        reason = rep.get("reason")
        if reason not in ("browser_unavailable", "restarted") or e.runtime is not None:
            return None
        t = UNAVAILABLE.get(getattr(self.cfg, "language", "zh"), UNAVAILABLE["zh"])
        if reason == "restarted":
            return {"reason": reason, "kind": "restarted", "message": t["restarted"], "cause": None, "hint": t["hint_restarted"]}
        code = rep.get("cause_code")
        kind = "phone" if e.target == "phone" else "disk" if code == "disk_low" else "preparing" if code == "browser_preparing" else "cloud"
        return {"reason": reason, "kind": kind, "message": t["preparing" if kind == "preparing" else "phone" if kind == "phone" else "cloud"],
                "cause": rep.get("cause") or None, "hint": t[f"hint_{kind}"]}

    def _create_card(self, e: Entry) -> None:
        e.presentation_id = self.app.presentations.create("browser_task", {"browserTask": self.record(e)}, e.parent_session_id)["presentation_id"]

    def emit(self, e: Entry, force: bool = False) -> None:
        """卡片更新：持久化到 presentations.data，发 delta.presentation(update=true)；状态/控制权变了另发 computer.updated。"""
        rec = self.record(e)
        if e.presentation_id:
            row = self.db.one("SELECT message_id FROM presentations WHERE presentation_id=?", (e.presentation_id,))
            self.app.presentations.patch(e.presentation_id, data=dumps({"browserTask": rec}))
            self.bus.emit(DELTA_PRESENTATION, {"session_id": e.parent_session_id, "host_message_id": row["message_id"] if row else None,
                                                   "presentation_id": e.presentation_id, "kind": "browser_task", "data": {"browserTask": rec},
                                                   "state": {}, "inline": False, "update": True})
        sig = (e.task.status, e.task.control_owner, e.task.takeover_id, rec["preview_available"], bool(rec["file_chooser"]))
        if force or sig != e._last_sig:
            e._last_sig = sig
            self.bus.emit(COMPUTER_UPDATED, self.context())
        self._book(e)
        self._persist(e)
        e.changed.set()

    def _book(self, e: Entry) -> None:
        """这个浏览器任务在登记表里的那一件（jobs/native）：emit 是它所有状态变化的出口，在这里登记 / 收工。模型部分占一个子任务名额（agent_slot）；窗口归运行环境，不算。"""
        from ..model import model_gate
        from ..jobs import origins
        from ..jobs import native
        from ..jobs.run_center import LIVE_BROWSER

        try:
            t = e.task
            if t.status not in LIVE_BROWSER and not e.closing:
                native.settle(self.app, "browser_task", t.task_id)
                return
            state = "queued" if t.status == "queued" else "needs_user" if t.status in ("awaiting_user_input", "needs_user", "user_controlled") else "running"
            res = [{"kind": "browser_window", "name": t.task_id}] + ([{"kind": "takeover", "name": t.task_id}] if t.control_owner == "user" else [])
            job = native.put_delegated(self.app, "browser", t.task_id, title=t.title, state=state, session_id=e.parent_session_id,
                                 started_at=t.created_at or None, resources=res,
                                 tier=max(model_gate.DELEGATED, origins.tier(e.origin)), agent_slot=bool(e.agent_id))
            if job is not None and e.closing:
                job.reason_code, job.reason = "stopping", "窗口尚未确认关闭"
        except Exception:  # 登记表出错不挡浏览器任务
            log.warning("浏览器任务 %s 登记出错", e.task.task_id, exc_info=True)

    # ---------- 窗口元数据落库（Core 重启后还能列出、能标「已关闭」） ----------
    def _entry_of(self, row: dict) -> Entry:
        task = BrowserTask(task_id=row["task_id"], session_id=row["session_id"], title=row["title"], owner_kind=row["owner_kind"],
                           started_by=row["started_by"] or "outside", created_at=row["created_at"], updated_at=row["updated_at"],
                           worker_session_id=row["worker_session_id"], status=row["status"])
        task.active_tab = json.loads(row["active_tab"]) if row["active_tab"] else None
        return Entry(task=task, parent_session_id=row["session_id"], origin=row["origin"], unattended=bool(row["unattended"]),
                     presentation_id=row["presentation_id"], profile=row["profile"], target=row["target"], device_id=row["device_id"])

    def _new_entry(self, sid: str, title: str, *, owner_kind: str, origin: str, started_by: str, unattended: bool,
                   profile: str, target: str, device_id: str | None) -> Entry:
        tid, timestamp = f"browser-task:{uuid.uuid4()}", now()
        with self.db.write() as c:
            c.execute("INSERT INTO browser_windows(task_id,session_id,title,owner_kind,origin,started_by,unattended,profile,target,device_id,status,created_at,updated_at)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (tid, sid, title, owner_kind, origin, started_by, int(unattended), profile, target, device_id, "queued", timestamp, timestamp))
        return self._entry_of(self.db.one("SELECT * FROM browser_windows WHERE task_id=?", (tid,)))

    def _persist(self, e: Entry) -> None:
        t = e.task
        last = t.steps[-1]["title"] if t.steps else None
        try:
            with self.db.write() as c:
                c.execute("INSERT INTO browser_windows(task_id,session_id,worker_session_id,presentation_id,title,owner_kind,origin,profile,target,device_id,"
                          "status,active_tab,last_step,created_at,updated_at,closed_at,started_by,unattended) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                          "ON CONFLICT(task_id) DO UPDATE SET status=excluded.status, active_tab=excluded.active_tab, last_step=excluded.last_step, "
                          "worker_session_id=excluded.worker_session_id, started_by=excluded.started_by, unattended=excluded.unattended, "
                          "presentation_id=COALESCE(excluded.presentation_id, presentation_id), updated_at=excluded.updated_at, closed_at=excluded.closed_at",
                          (t.task_id, e.parent_session_id, t.worker_session_id, e.presentation_id, t.title, t.owner_kind, e.origin, e.profile, e.target, e.device_id,
                           t.status, dumps(t.active_tab) if t.active_tab else None, last, t.created_at, t.updated_at, None if t.alive else t.updated_at, t.started_by, int(e.unattended)))
        except Exception as ex:  # noqa: BLE001  落库失败不影响窗口本身
            log.warning("browser_windows 写入失败 %s: %r", t.task_id, ex)

    def restore_after_restart(self) -> int:
        """pam serve 启动时调：上个进程里没关掉的窗口（Chromium、租约都随进程没了）按 browser_windows 表列回来，状态标 stopped、最后一步写
        「Familiar 重启了，这个窗口已关闭」，卡片和 computer.context 同步更新；用户能看最后截图、从列表移除，再说一声就重新开。
        超过 RESTORE_WINDOW_S 没活动的只改卡片不进列表。返回恢复进列表的个数。"""
        from ..base.locale import effective

        lang = effective(self.app)
        rows = self.db.all("SELECT * FROM browser_windows WHERE closed_at IS NULL AND lost_at IS NULL AND status NOT IN ('stopped','closed')")
        t_now, restored = now(), 0
        for r in rows:
            if r["task_id"] in self.entries:
                continue
            e = self._entry_of(r)
            task = e.task
            task.status = "stopped"
            task.steps.append({"action_id": "restart", "title": TEXT.get(lang, TEXT["zh"])["lost"], "updated_at_ms": ms(t_now)})
            e.lost = True
            e.task.report = {"status": "blocked", "reason": "restarted", "summary": TEXT.get(lang, TEXT["zh"])["lost"]}
            recent = t_now - float(r["updated_at"] or 0) <= restore_window_s()
            if recent:
                self.entries[task.task_id] = e
                restored += 1
            else:
                e.dismissed = True
            with self.db.write() as c:
                c.execute("UPDATE browser_windows SET status='stopped', lost_at=?, updated_at=?, last_step=? WHERE task_id=?",
                          (t_now, t_now, task.steps[-1]["title"], task.task_id))
            self.emit(e, force=True)  # 卡片 preview_available=false、status=stopped；computer.updated
            if not recent:
                self.entries.pop(task.task_id, None)
        if rows:
            log.info("Core 重启：上个进程留下 %d 个浏览器窗口，%d 个列回「已关闭」", len(rows), restored)
        return restored

    # ---------- RPC 面 ----------
    def entry(self, task_id: str | None) -> Entry:
        if not task_id:
            raise ValueError("缺少 task_id / browser_task_id")
        e = self.entries.get(task_id)
        if not e:
            row = self.db.one("SELECT status, lost_at FROM browser_windows WHERE task_id=?", (task_id,)) if TASK_ID.fullmatch(task_id or "") else None
            if row:
                raise LeaseError("not_found", "这个浏览器窗口已经关闭" + ("（Familiar 重启时丢失）" if row["lost_at"] else "") + "；再说一声我重新打开")
            raise KeyError(f"没有浏览器任务 {task_id}（只认本 pam serve 进程里的窗口）")
        return e

    def _closed(self, e: Entry) -> bool:
        """用户关掉 / 从列表移除过（end_and_release），浏览器和 agent 都已经不在。"""
        return (e.dismissed or e.task.status == "closed") and e.runtime is None and not (e.run and not e.run.done())

    def sweep_closed(self) -> int:
        """关掉超过 CLOSED_KEEP_S 的窗口从进程里移除（browser_windows 表里那一行留着：再查它回「这个浏览器窗口已经关闭」）。"""
        cut = now() - closed_keep_s()
        gone = [tid for tid, e in self.entries.items() if self._closed(e) and e.task.updated_at < cut]
        for tid in gone:
            self.entries.pop(tid, None)
        if gone:
            self.prune_tasks()
        return len(gone)

    def remove(self, task_id: str) -> dict:
        """browser_task.remove：把一个已经关掉的窗口立刻从 browser.sessions 里删掉；还开着的先 end_and_release。"""
        e = self.entry(task_id)
        if not self._closed(e):
            raise LeaseError("invalid_state", "这个浏览器窗口还开着：先关掉（browser_task.end_and_release）再移除")
        self.entries.pop(task_id, None)
        return {"removed": True, "browser_task_id": task_id}

    def sessions(self) -> list[dict]:
        self.sweep_closed()
        out = []
        for e in self.entries.values():
            r = self.record(e)
            out.append({"browser_task_id": e.task.task_id, "title": e.task.title, "status": e.task.status, "display_status": e.task.display_status,
                        "vnc_url": r["vnc_url"], "vnc_available": r["vnc_available"], "control_owner": e.task.control_owner,
                        "session_id": e.parent_session_id, "updated_at_ms": r["updated_at_ms"], "preview_available": r["preview_available"],
                        "target": e.target, "profile": e.profile, "device_id": e.device_id})
        return sorted(out, key=lambda x: -(x["updated_at_ms"] or 0))

    def context(self) -> dict:
        """computer.context / computer.updated：vnc_available = 本机能不能出实时画面（不能时界面不给「接管」「新浏览器」）。"""
        return {"available": True, "vnc_available": live_capable()[0],
                "tasks": [self.record(e) for e in self.entries.values() if e.task.status != "closed" and not e.dismissed]}

    def get(self, task_id: str) -> dict:
        e = self.entry(task_id)
        return {**e.task.session_snapshot(), "task": self.record(e)}

    async def takeover(self, task_id: str, viewer: dict | None = None) -> dict:
        e = self.entry(task_id)
        if e.runtime is None:
            raise LeaseError("invalid_state", "这个窗口当前没有运行中的浏览器（任务已结束并关窗）")
        if e.target == "phone":
            raise LeaseError("invalid_state", "手机浏览器窗口没有远程画面，请在手机上直接查看和操作")
        if not self.takeover_allowed(e):
            raise LeaseError("invalid_state", "后台任务（定时 / 主动）不提供「我来操作」")
        cur = self.db.one("SELECT message_id FROM messages WHERE session_id=? ORDER BY created_at DESC LIMIT 1", (e.task.worker_session_id,))
        snap = e.task.takeover(viewer)
        e.took_over = True
        e.task.last_interrupted_message_id = cur["message_id"] if cur else None
        e.viewer = viewer or e.viewer
        await self._fit(e)
        await self._viewonly(e, False)
        self.emit(e, force=True)
        return {**e.task.session_snapshot(), "task": self.record(e)}

    async def heartbeat(self, task_id: str) -> dict:
        e = self.entry(task_id)
        was = e.task.user_controls
        e.task.heartbeat()
        if was and not e.task.user_controls:
            await self._viewonly(e, True)
            self.emit(e, force=True)
        return e.task.session_snapshot()

    async def release(self, task_id: str, takeover_id: str | None) -> dict:
        e = self.entry(task_id)
        was = e.task.user_controls
        e.task.release(takeover_id)
        if was:
            e.verification_tab = None
            await self._viewonly(e, True)
            self.emit(e, force=True)
            if e.runtime is not None and e.target != "phone":  # 用户多半是接管去登录的：交还时就把 cookie 写回档案，Core 之后被重启也不丢登录态
                try:
                    await e.runtime.save_state(self.profile_path(e.profile))
                except Exception as ex:  # noqa: BLE001
                    log.debug("release save_state: %r", ex)
        return {**e.task.session_snapshot(), "task": self.record(e)}

    # ---------- 用户接管时的剪贴板和文字输入（vnc 页调；只在用户控制中可用，agent 侧 Ctrl/Meta+C/V/X 仍拦） ----------
    def _user_runtime(self, e: Entry, takeover_id: str | None):
        if not e.task.user_controls:
            raise LeaseError("invalid_state", "只有你在控制这个浏览器时才能粘贴、复制或输入")
        if takeover_id and takeover_id != e.task.takeover_id:
            raise LeaseError("browser_control_conflict", "takeover_id 不匹配当前控制权")
        if e.runtime is None or not getattr(e.runtime, "clipboard_capable", False):
            raise LeaseError("unsupported", "这个窗口不支持和设备互通剪贴板")
        return e.runtime

    @staticmethod
    def _text_param(text) -> str:
        if not isinstance(text, str):
            raise LeaseError("bad_request", "text 必须是字符串")
        if len(text) > CLIPBOARD_MAX_CHARS:
            raise LeaseError("too_large", f"一次最多 {CLIPBOARD_MAX_CHARS} 个字")
        return text

    async def clipboard_paste(self, task_id: str, text, takeover_id: str | None = None, insert: bool = True) -> dict:
        """设备 → 云端：写进云端 X 剪贴板（之后在画面里 Ctrl+V 也能再粘），insert=True 时同时插到焦点处。"""
        e = self.entry(task_id)
        rt = self._user_runtime(e, takeover_id)
        text = self._text_param(text)
        await rt.clipboard_write(text)
        if insert and text:
            await rt.insert_text(text)
        e.task.touch()
        return {"ok": True, "chars": len(text), "inserted": bool(insert and text)}

    async def clipboard_copy(self, task_id: str, takeover_id: str | None = None) -> dict:
        """云端 → 设备：取云端 X 剪贴板里的文字（用户在画面里 Ctrl+C 后调）。"""
        e = self.entry(task_id)
        rt = self._user_runtime(e, takeover_id)
        text = await rt.clipboard_read()
        e.task.touch()
        return {"text": text, "chars": len(text)}

    async def input_text(self, task_id: str, text, takeover_id: str | None = None) -> dict:
        """输入法上屏的一段文字（拼音选词、软键盘、生僻字）直接插到焦点处，不经 x11vnc keysym（槽位有限，长段中文会乱）。"""
        e = self.entry(task_id)
        rt = self._user_runtime(e, takeover_id)
        text = self._text_param(text)
        if text:
            await rt.insert_text(text)
        e.task.touch()
        return {"ok": True, "chars": len(text)}

    async def present(self, task_id: str, viewer: dict | None = None) -> dict:
        e = self.entry(task_id)
        e.viewer = viewer or e.viewer
        await self._fit(e)
        return e.task.session_snapshot()

    async def set_viewer(self, task_id: str, viewer: dict) -> dict:
        e = self.entry(task_id)
        e.viewer = viewer
        await self._fit(e)
        return {"ok": True}

    async def stop(self, task_id: str, by: str = "user") -> dict:
        """停一件浏览器任务；by = 谁喊停的（user / model / caller，同手机任务），记在任务上。"""
        e = self.entry(task_id)
        e.task.stopped_by = e.task.stopped_by or by
        self._drop_steers(e)
        was_alive = e.task.alive
        if e.run and not e.run.done():
            e.run.cancel()
            await asyncio.wait({e.run}, timeout=10)
        e.task.stop()
        if was_alive and e.proactive and (ex := getattr(self.app, "proactive_exits", None)) is not None:  # 还没跑起来就被停（协程没进 try，_finish 不会来）：卡上也要写「被停下了」；跑起来的 _finish 已写过，重写同一句无妨
            ex.run_ended_card(e.proactive["item_id"], e.task.task_id, self.card_outcome({}, "cancelled"))
        await self.close_runtime(e)
        self.emit(e, force=True)
        return {"stopped": True, "task": self.record(e)}

    async def close(self, task_id: str) -> dict:
        """用户关掉查看面板：若还握着控制权就交还 agent；窗口和 agent 照常（照 Muse useBrowserControlLease 的 close）。"""
        e = self.entry(task_id)
        if e.task.user_controls:
            e.task.release(e.task.takeover_id)
            await self._viewonly(e, True)
        e.viewer = None
        self.emit(e, force=True)
        return e.task.session_snapshot()

    async def end_and_release(self, task_id: str) -> dict:
        e = self.entry(task_id)
        stopped = [task_id] if e.task.alive else []
        if e.run and not e.run.done():
            e.run.cancel()
            await asyncio.wait({e.run}, timeout=10)
        released = e.runtime is not None
        e.task.close()
        e.dismissed = True  # 已停止的任务 close 后 status 仍是 stopped，这里显式移出列表
        await self.close_runtime(e)
        self.emit(e, force=True)
        return {"stopped_task_ids": stopped, "lease_released": released}

    def close_for_sessions(self, sids: list[str]) -> list[str]:
        """会话归档 / 删除：这些会话开的、还开着的窗口在后台 end_and_release，不等关完。返回要关的 task_id。"""
        ids = set(sids)
        hit = [tid for tid, e in self.entries.items() if e.parent_session_id in ids and not self._closed(e) and not e.dismissed]
        for tid in hit:
            bg.spawn(self._release_quietly(tid), name="browser.release_quietly")
        return hit

    async def _release_quietly(self, task_id: str) -> None:
        try:
            await self.end_and_release(task_id)
        except Exception as ex:  # noqa: BLE001  关不掉的窗口留给空闲回收，不挡归档 / 删除
            log.warning("会话归档 / 删除时关浏览器窗口 %s 失败：%r", task_id, ex)
        if task_id in self._drop_after:
            self._drop_after.discard(task_id)
            self.drop_tasks([task_id])

    def task_dir(self, task_id: str) -> Path:
        return self.root / "tasks" / re.sub(r"[^\w-]", "_", task_id)

    def drop_tasks(self, task_ids: list[str]) -> None:
        """窗口行和它的截图、下载临时目录一起删（会话删了、超出保留的）。还开着的等关完再删。"""
        for tid in task_ids:
            e = self.entries.get(tid)
            if e is not None and not self._closed(e):
                self._drop_after.add(tid)
                continue
            self.entries.pop(tid, None)
            oscompat.rmtree(self.task_dir(tid), ignore_errors=True)
            with self.db.write() as c:
                c.execute("DELETE FROM browser_windows WHERE task_id=?", (tid,))

    def prune_tasks(self, keep: int = 20, max_age_s: float = 30 * 86400) -> list[str]:
        """关掉的窗口只留最近 keep 个、且不超过 max_age_s（同手机任务过程文件的规则）。"""
        rows = self.db.all("SELECT task_id, COALESCE(closed_at, updated_at) AS at FROM browser_windows WHERE closed_at IS NOT NULL ORDER BY at DESC")
        t = now()
        gone = [r["task_id"] for i, r in enumerate(rows) if i >= keep or t - (r["at"] or 0) > max_age_s]
        self.drop_tasks(gone)
        return gone

    def lease_info(self, task_id: str) -> dict:
        e = self.entry(task_id)
        rt = e.runtime
        if e.target == "phone":
            return {"lease_route": f"phone:{e.device_id}", "lease": e.task.window_lease({"node_id": e.device_id, "egress_profile": e.profile}) if rt else None}
        mode = resolve_mode()
        if rt is None:
            return {"lease_route": f"local:{mode}", "lease": None}
        return {"lease_route": f"local:{mode}", "lease": e.task.window_lease({"vnc_ws_port": rt.vnc_ws_port or 0})}

    def attach(self, task_id: str) -> dict:
        e = self.entry(task_id)
        ok, why = vnc_capable()
        port = e.runtime.vnc_ws_port if e.runtime else None
        base = {"browser_task_id": task_id, "protocol": "websockify/rfb", "vnc_page": f"/v1/browser/vnc?task={task_id}",
                "reconnect_delays_ms": RECONNECT_DELAYS_MS, "view_only": not e.task.user_controls, "control_owner": e.task.control_owner}
        if e.target == "phone":
            return {**base, "available": False, "reason": "手机浏览器窗口没有远程画面，请在手机上直接查看", "ws_path": None, "upstream": None}
        if e.runtime is not None and getattr(e.runtime, "cast", None) is not None:
            from .cast_http import attach_info

            return {**base, **attach_info(task_id)}
        if not ok or not port:
            return {**base, "available": False, "reason": why or "窗口当前没有运行中的浏览器", "ws_path": None, "upstream": None}
        return {**base, "available": True, "ws_path": f"/v1/browser/websockify?task={task_id}", "upstream": f"ws://127.0.0.1:{port}",
                "vnc_password": getattr(e.runtime, "vnc_password", None),
                # WebSocket 握手带不了 Authorization 头：查看页先调 auth.url_ticket 换一张一次性地址票据再拼 ?ticket=
                # （票绑这条路径与这台设备、60 秒、最多换 8 次；trust.bearer 认 ticket，地址里不出现登录令牌）
                "auth": "query ticket=<一次性地址票据>（auth.url_ticket 换取；WS 握手带不了 Authorization 头）"}

    async def lease_new(self, title: str | None = None) -> dict:
        """电脑页手动开一个浏览器（browser.lease）：只开窗口不派 agent，供用户直接接管。"""
        e = self._new_entry(self.app.session_store.main_session_id(), title or self.text("mine"), owner_kind="user",
                            origin="user", started_by="user", unattended=False, profile=DEFAULT_PROFILE, target="cloud", device_id=None)
        task = e.task
        self.entries[task.task_id] = e
        self._persist(e)
        try:
            await self.runtime(e)
        except Exception as ex:  # 起不来就不留一个停在「排队中」的空窗口：落库标关，按 browser_unavailable 把原因和建议回给电脑页
            self.entries.pop(task.task_id, None)
            task.report = failure_report(ex, getattr(self.cfg, "language", "zh"), started=False)
            u = self.unavailable(e) or {}
            task.set_status("closed")
            self._persist(e)
            en = getattr(self.cfg, "language", "zh") == "en"
            cause = (f" ({u['cause']})" if en else f"（{u['cause']}）") if u.get("cause") else ""
            raise LeaseError("browser_unavailable", f"{u.get('message', '')}{cause}{'. ' if en else '。'}{u.get('hint', '')}") from ex
        task.set_status("completed")
        self._ensure_reaper()
        self.emit(e, force=True)
        return self.record(e)

    # ---------- 文件选择框 ----------
    # 接管时：卡上带 file_chooser {multiple, accept}，端上从自己设备选文件 -> set_files（browser_task.set_files）。
    # Familiar 操作时：网页弹框先只记在 e._agent_fc，专家的下一步不执行、收到 file_chooser=pending；专家调 ask_files（卡上的字全由它写）才出卡，
    # 用户点卡 = 一条点击来源的用户输入交主模型（set_upload_files -> user_input.take），主模型调 browser give_files -> deliver_files 填进网页。
    async def _file_chooser_opened(self, e: Entry, fc) -> None:
        if e.runtime is None:
            return
        user = e.task.user_controls
        # agent 控制时：交互式会话里暂停 agent 等用户选文件；定时任务 / 主动推送没人能选，照旧丢掉（agent 走 files upload）
        if not user and (not self.interactive or not e.task.alive or e.task.owner_kind == "cron" or self._nobody(e)):
            e.runtime.drop_file_chooser()
            return
        try:
            accept = await fc.element.get_attribute("accept") or ""
        except Exception:  # noqa: BLE001  元素已经不在页面上
            accept = ""
        spec = {"multiple": fc.is_multiple(), "accept": accept[:200]}
        if user:
            e.file_chooser = spec
            self._push(e)
            return
        if e._agent_fc_event is not None:  # 上一个选择框还挂着：作废（网页自己已经换了新的）
            self._drop_file_chooser(e, keep_runtime=True)
        e._agent_fc, e._fc_notified, e._agent_fc_event = spec, False, asyncio.Event()

    def _drop_file_chooser(self, e: Entry, keep_runtime: bool = False) -> None:
        e.file_chooser, e._agent_fc, e._fc_notified = None, None, False
        ev, e._agent_fc_event = e._agent_fc_event, None
        if ev:  # agent 在等：放行（收不到文件，照常往下做）
            ev.set()
        if not keep_runtime and e.runtime and hasattr(e.runtime, "drop_file_chooser"):
            e.runtime.drop_file_chooser()

    def waiting_files(self, e: Entry) -> dict | None:
        """Familiar 操作时、卡已经出了、网页还在等文件的选择框（{agent_initiated, multiple, accept, card}）；其它情况 None。"""
        fc = e.file_chooser
        if e._agent_fc_event is None or not fc or not fc.get("card") or e.runtime is None or e.runtime.file_chooser is None:
            return None
        return fc

    async def file_chooser_step(self, e: Entry, tool: str, *, can_ask: bool, page_tool: bool) -> dict | None:
        """浏览器 agent 每一步执行前调：返回 None = 照常执行这一步；返回 dict = 这一步不执行，把它当这一步的结果交给模型。
        没有等待的选择框 None；ask_files 自己处理；卡已经出了（别的循环在等用户）就等到有结果；
        卡还没出：第一次返回 pending（让专家决定要不要 ask_files），专家下一步还不要就按取消处理、这一步照做。"""
        if e._agent_fc_event is None or tool == "browser.ask_files":
            return None
        if e.file_chooser is not None:
            out = await self.wait_agent_file_chooser(e)
            return None if out is None else {"file_chooser": out, "note": FC_NOTES[out]}
        if can_ask and page_tool and not e._fc_notified and e._agent_fc is not None:
            e._fc_notified = True
            return {"file_chooser": "pending", **e._agent_fc,
                    "note": "网页弹出了文件选择框在等文件，这一步没执行。要传文件就调 browser.ask_files 请用户选（text 写清网页要什么文件、拿来做什么）；不传就直接做别的，选择框会关掉。"}
        self._drop_file_chooser(e)  # 专家没要这个文件：按取消
        return None

    async def wait_agent_file_chooser(self, e: Entry) -> str | None:
        """选文件卡已经出了：挂起到选好 / 取消 / 超时。返回 uploaded|cancelled|timed_out；没有出卡的选择框返回 None。"""
        ev = e._agent_fc_event
        if ev is None or e.file_chooser is None:
            return None
        try:
            await asyncio.wait_for(ev.wait(), file_chooser_wait_s())
        except asyncio.TimeoutError:
            self._drop_file_chooser(e)
            out = "timed_out"
        else:
            out = getattr(ev, "outcome", "cancelled")
        if e.task.alive and e.task.status == "needs_user":
            e.task.set_status("running")
        self.emit(e, force=True)
        return out

    async def ask_files(self, e: Entry, a: dict) -> dict:
        """浏览器专家的 ask_files：出选文件卡并挂起到选好 / 取消 / 超时，把结果作为工具返回。卡上的字只来自入参，缺了不补。"""
        from .file_card import build_card

        spec, ev = e._agent_fc, e._agent_fc_event
        if spec is None or ev is None or e.runtime is None or e.runtime.file_chooser is None:
            return {"error": "no_file_chooser", "detail": "网页现在没有在等文件的选择框"}
        if e.file_chooser is not None:
            return {"error": "already_asked", "detail": "选文件卡已经出了，等用户选"}
        card = build_card(a)
        if card is None:
            return {"error": "bad_arguments", "detail": "text（卡上的说明）要写；options 里至少要有一个带 label 的来源（artifact / upload / device）"}
        e.file_chooser = {"agent_initiated": True, **spec, "card": card}
        e.task.set_status("needs_user")
        e.task.steps.append({"action_id": f"fc_{uuid.uuid4().hex[:6]}", "title": card["text"], "updated_at_ms": ms(now())})
        self.bus.emit(BROWSER_FILE_CHOOSER, {"session_id": e.parent_session_id, "browser_task_id": e.task.task_id, **spec, "card": card})
        self._push(e)
        out = await self.wait_agent_file_chooser(e)
        out = out or "cancelled"
        return {"outcome": out, "note": FC_NOTES[out]}

    def _file_pairs(self, e: Entry, files: list[dict]) -> list[tuple[Path, str]]:
        """files（upload / artifact）-> [(盘上的文件, 用户看到的原名)]。越出工作区 not_granted、文件不存在 not_found、单文件框传多个 single_file。"""
        from .file_card import norm_files

        try:
            files = norm_files(files)
        except ValueError as ex:
            raise LeaseError("bad_request", str(ex)) from ex
        if not (e.file_chooser or e._agent_fc):
            raise LeaseError("no_file_chooser", "网页当前没有等待文件的选择框")
        if len(files) > 1 and not (e.file_chooser or e._agent_fc or {}).get("multiple"):
            raise LeaseError("single_file", "这个上传框只收一个文件")
        pairs: list[tuple[Path, str]] = []
        for f in files:
            try:
                if f["kind"] == "upload":
                    r = self._uploads.get(f["file_id"])
                    if not r:
                        raise LeaseError("not_found", "附件不存在")
                    p, name = self._ws.path(r["path"]), r["name"]
                else:
                    p, name = self._artifacts.file_of(f["artifact_id"])
            except KeyError as ex:
                raise LeaseError("not_found", "产物不存在") from ex
            except ValueError as ex:
                raise LeaseError("not_granted", str(ex)) from ex
            if not p.is_file():
                raise LeaseError("not_found", "文件不存在")
            pairs.append((p, name or p.name))
        return pairs

    def _link_original_names(self, e: Entry, pairs: list[tuple[Path, str]]) -> list[str]:
        """工作区里的文件名带 file_id 前缀：链到任务目录下按原名放一份，网页收到的是用户原来的文件名。返回链好的路径。"""
        d = self.root / "tasks" / re.sub(r"[^\w-]", "_", e.task.task_id) / "uploads" / uuid.uuid4().hex[:8]
        d.mkdir(parents=True, exist_ok=True)
        paths: list[str] = []
        for p, name in pairs:
            # 原文件名来自上传 / 产物记录：只取最后一段、去掉控制字符，再确认落点还在这个目录里（不信任路径分隔符和 ..）
            clean = re.sub(r"[\x00-\x1f\x7f]", "", Path(str(name).replace("\\", "/")).name).strip()
            dst = d / (clean if clean not in ("", ".", "..") else p.name)
            if dst.resolve().parent != d.resolve():
                dst = d / p.name
            if dst.exists():
                dst = d / f"{len(paths)}_{dst.name}"
            try:
                os.link(p, dst)
            except OSError:
                shutil.copyfile(p, dst)
            paths.append(str(dst))
        return paths

    def pick_request(self, task_id: str, files: list, source: str | None) -> tuple[Entry, list[dict], str]:
        """browser.set_upload_files 里不需要模型的那部分校验：任务存在、卡上有等待的选择框、被点的选项在卡上、文件能取到、数量合规。
        返回 (窗口, 规整后的 files, 被点选项的 label)；不填任何东西——填文件是主模型调 give_files 之后的事。"""
        from .file_card import label_of, norm_files

        e = self.entry(task_id)
        fc = self.waiting_files(e)
        if fc is None:
            raise LeaseError("no_file_chooser", "网页当前没有等待文件的选择框")
        try:
            files = norm_files(files)
        except ValueError as ex:
            raise LeaseError("bad_request", str(ex)) from ex
        label = label_of(fc["card"], (source or None) if files else None)
        if label is None:
            raise LeaseError("bad_request", "卡上没有这个选项")
        if files:
            self._file_pairs(e, files)
        return e, files, label

    async def deliver_files(self, task_id: str, files: list) -> dict:
        """把文件填进 Familiar 操作时等着的选择框，恢复专家；files 为空 = 不传（取消）。主模型的 give_files 工具走这里（来自点卡时 files 以点击带的为准）。"""
        e = self.entry(task_id)
        if self.waiting_files(e) is None:
            raise LeaseError("no_file_chooser", "网页当前没有等待文件的选择框")
        ev = e._agent_fc_event
        if not files:
            self._drop_file_chooser(e)
            self._push(e)
            return {"outcome": "cancelled", "count": 0, "task": self.record(e)}
        pairs = self._file_pairs(e, files)
        try:
            out = await e.runtime.fill_file_chooser(self._link_original_names(e, pairs))
        except ActionRefused as ex:
            raise LeaseError(ex.reason, str(ex)) from ex
        for p, _ in pairs:  # 登记成本任务的授权文件，agent 后续看得到传了什么
            e.granted[f"file_{len(e.granted) + 1}"] = {"path": p, "purpose": "用户在网页上传框里选的文件"}
        e.file_chooser, e._agent_fc, e._agent_fc_event, e._fc_notified = None, None, None, False
        ev.outcome = "uploaded"  # type: ignore[attr-defined]
        ev.set()
        e.task.touch()
        return {**out, "task": self.record(e)}

    def file_candidates(self, task_id: str, source: str, limit=None, cursor=None) -> dict:
        """browser_task.file_candidates：选文件卡上「从产物选 / 从传过的文件选」的候选，按选择框的 accept 过滤，分页。"""
        from .file_card import accepts, page

        e = self.entry(task_id)
        fc = self.waiting_files(e)
        if fc is None:
            raise LeaseError("no_file_chooser", "网页当前没有等待文件的选择框")
        if source == "artifact":
            items = [{"kind": "artifact", "id": a["artifact_id"], "name": a["name"], "size": a["size"], "mime": a["mime"], "updated_ms": a["updated_at"]}
                     for a in self._artifacts.list_items()]
        elif source == "upload":
            items = [{"kind": "upload", "id": u["file_id"], "name": u["name"], "size": u["size"], "mime": u["mime"], "updated_ms": int(u["created_at"] * 1000)}
                     for u in self._uploads.list_for_session(e.parent_session_id)]
        else:
            raise LeaseError("bad_request", "source 取 artifact / upload")
        items = [i for i in items if accepts(fc.get("accept") or "", i["name"], i["mime"])]
        try:
            rows, nxt = page(items, limit, cursor)
        except ValueError as ex:
            raise LeaseError("bad_request", str(ex)) from ex
        return {"items": rows, "next_cursor": nxt}

    async def set_files(self, task_id: str, file_ids: list[str]) -> dict:
        """browser_task.set_files：把用户上传的附件填进当前等待的选择框；file_ids 为空 = 用户取消选择。"""
        e = self.entry(task_id)
        if not e.task.user_controls:
            raise LeaseError("invalid_state", "只有你自己操作时才能往网页里传文件")
        if e.runtime is None or e.file_chooser is None or e.runtime.file_chooser is None:
            e.file_chooser = None
            self.emit(e, force=True)
            raise LeaseError("no_file_chooser", "网页当前没有等待文件的选择框")
        ids = [str(x) for x in (file_ids or [])]
        if not ids:
            self._drop_file_chooser(e)
            self.emit(e, force=True)
            return {"outcome": "cancelled", "count": 0, "task": self.record(e)}
        try:
            rows = self._uploads.resolve(ids)
        except KeyError as ex:
            raise LeaseError("not_found", "附件不存在") from ex
        except ValueError as ex:
            raise LeaseError("bad_request", str(ex)) from ex
        src = [self._ws.path(r["path"]) for r in rows]
        if not all(p.is_file() for p in src):
            raise LeaseError("not_found", "附件不存在")
        paths = self._link_original_names(e, [(p, r["name"] or p.name) for r, p in zip(rows, src)])
        try:
            out = await e.runtime.fill_file_chooser(paths)
        except ActionRefused as ex:
            raise LeaseError(ex.reason, str(ex)) from ex
        e.file_chooser = None
        ev, e._agent_fc_event = e._agent_fc_event, None
        if ev:
            ev.outcome = "uploaded"  # type: ignore[attr-defined]
            ev.set()
        e.task.touch()
        self.emit(e, force=True)
        return {**out, "task": self.record(e)}

    async def _fit(self, e: Entry) -> None:
        """云端画面跟随查看器尺寸（B2-2：比例不一致时 noVNC 等比缩放会留大块黑边）。"""
        v = e.viewer or {}
        try:
            w, h = float(v.get("width") or 0), float(v.get("height") or 0)
        except (TypeError, ValueError):
            return
        if e.runtime and w > 0 and h > 0 and hasattr(e.runtime, "resize"):
            try:
                await e.runtime.resize(w, h)
            except Exception as ex:  # noqa: BLE001
                log.warning("画面跟随查看器 %sx%s 失败：%r", w, h, ex)

    async def _viewonly(self, e: Entry, on: bool) -> None:
        if on:  # 交还 agent（release / 过期 / 关查看器）：等着的选择框没人选了
            self._drop_file_chooser(e)
        if e.runtime and e.runtime.display:
            try:
                await e.runtime.display.set_viewonly(on)
            except Exception as ex:  # noqa: BLE001
                log.warning("x11vnc viewonly=%s 失败：%r", on, ex)

    # ---------- 回收 ----------
    def _ensure_reaper(self) -> None:
        if self._reaper is None or self._reaper.done():
            self._reaper = asyncio.ensure_future(self._reap_loop())

    async def _reap_loop(self) -> None:
        while True:
            await asyncio.sleep(reap_s())
            await self.reap_once()

    async def reap_once(self) -> None:
        for e in list(self.entries.values()):
            try:  # 一个窗口收不动（关窗口抛错、落库出错）不能让后面的窗口、也不能让回收循环本身跟着停：停了就没人收过期的接管权和空闲窗口
                if e.task.expire_if_due():
                    await self._viewonly(e, True)
                    self.emit(e, force=True)
                if e.task.idle_expired() and not (e.run and not e.run.done()):
                    e.task.close()
                    await self.close_runtime(e)
                    self.emit(e, force=True)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("回收浏览器窗口 %s 出错，下一轮再试", e.task.task_id, exc_info=True)

    async def shutdown(self) -> None:
        """Core 关停时关掉所有窗口，总共不超过 SHUTDOWN_CANCEL_S + SHUTDOWN_CLOSE_S：在途任务先取消 → 各窗口一起关（存档案、close）
        → 到点没关完的（close 卡住、启动到一半）直接杀进程树。旧写法等任务 20 s、再逐个窗口关且不限时，Core 收到 SIGTERM 迟迟不退。
        从这里起不再开新窗口（closing）：浏览器排到关停的最前面后，后面几秒里还在跑的回合（任务被停后交回的那一轮）可能重派浏览器，那时起来的 Xvfb / x11vnc 没人关。
        参照 browser-use / OpenHands 关浏览器：cancel 任务 → close → 超时 kill 进程树。"""
        self.closing = True
        if self._reaper:
            self._reaper.cancel()
        runs = [e.run for e in self.entries.values() if e.run and not e.run.done()]
        for r in runs:
            r.cancel()
        if runs:
            await asyncio.wait(runs, timeout=SHUTDOWN_CANCEL_S)
        ents = {id(e.runtime): e for e in self.entries.values() if e.runtime}  # 强杀后按它释放运行环境登记
        live = [(e.runtime, asyncio.ensure_future(self.close_runtime(e))) for e in list(self.entries.values()) if e.runtime]
        late: set = set()
        if live:
            _, late = await asyncio.wait([t for _, t in live], timeout=SHUTDOWN_CLOSE_S)
        stuck = [rt for rt, t in live if t in late or t.cancelled() or t.exception()]
        for t in late:
            t.cancel()
        if late:
            await asyncio.wait(late, timeout=0.5)  # 让被取消的 close 走完自己的 finally
        for rt in stuck:
            kill = getattr(rt, "kill", None)  # 手机运行时没有本机进程
            if kill:
                log.warning("浏览器窗口 %s 关停超时，直接结束进程", getattr(rt, "task_id", "?"))
                kill()
                if id(rt) in ents:
                    self._rt_env("browser_killed", ents[id(rt)])
        from .runtime import kill_live

        kill_live()  # 还活着的都结束：取消后没收尾的任务可能正启动到一半（窗口还没挂到 entry 上）；都关干净了这里什么也不做


    async def discard_all(self) -> None:
        """重置数据前（data_controls.reset）：在途任务取消，所有窗口关掉且不写回档案，进程里的窗口列表清空。
        discarding 留着 True 到调用方删完 browser/ 再放回，免得被取消的任务收尾时又把登录态写回去。"""
        self.discarding = True
        runs = [e.run for e in self.entries.values() if e.run and not e.run.done()]
        for r in runs:
            r.cancel()
        if runs:
            await asyncio.wait(runs, timeout=SHUTDOWN_CANCEL_S)
        live = [asyncio.ensure_future(self.close_runtime(e)) for e in list(self.entries.values()) if e.runtime]
        if live:
            _, late = await asyncio.wait(live, timeout=SHUTDOWN_CLOSE_S)
            for t in late:
                t.cancel()
            if late:
                from .runtime import kill_live

                kill_live()
        self.entries = {key: e for key, e in self.entries.items() if e.runtime is not None}


def close_session_windows(app: "App", sids: list[str]) -> list[str]:
    """会话归档 / 删除时调用：关掉这些会话开的浏览器窗口。本进程没开过浏览器（没建管理器）或不在事件循环里就什么都不做。"""
    m = getattr(app, "_browser_manager", None)
    if m is None:
        return []
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return []
    return m.close_for_sessions(sids)


def drop_session_windows(app: "App", sids: list[str]) -> list[str]:
    """会话删除后：这些会话的窗口行、截图和下载临时目录删掉（没建过管理器时直接按约定路径删）。"""
    if not sids:
        return []
    q = ",".join("?" * len(sids))
    ids = [r["task_id"] for r in app.db.all(f"SELECT task_id FROM browser_windows WHERE session_id IN ({q})", tuple(sids))]
    m = getattr(app, "_browser_manager", None)
    if m is not None:
        m.drop_tasks(ids)
        return ids
    for tid in ids:
        oscompat.rmtree(app.cfg.data_dir / "browser" / "tasks" / re.sub(r"[^\w-]", "_", tid), ignore_errors=True)
    if ids:
        with app.db.write() as c:
            c.execute(f"DELETE FROM browser_windows WHERE session_id IN ({q})", tuple(sids))
    return ids



def _live_browser_tasks(app: "App") -> dict[str, dict]:
    """task_grants 的来源之一：还在做的浏览器任务。"""
    from ..jobs.run_center import LIVE_BROWSER

    mgr = getattr(app, "_browser_manager", None)
    return {tid: {"title": e.task.title or "", "session_id": e.parent_session_id}
            for tid, e in list((mgr.entries if mgr else {}).items()) if e.task.status in LIVE_BROWSER}


task_grants.register("browser", _live_browser_tasks)


class BrowserSteerTarget:
    """浏览器任务：包 manager.steer_refusal / steer / stop。"""
    kind = "browser"

    def __init__(self, app: "App", entry: "Entry", mgr: "BrowserManager"):
        self.app, self.entry, self.mgr = app, entry, mgr
        self.id, self.session_id, self.started_at = entry.task.task_id, entry.parent_session_id, entry.task.created_at

    def goal(self) -> str:
        return self.entry.task.title

    def progress(self) -> str:
        st = self.entry.task
        step = st.steps[-1] if st.steps else None
        return f"状态 {st.status}" + (f"，第 {len(st.steps)} 步：{step.get('title') or ''}" if step else "")

    def asking(self) -> dict | None:
        """窗口在等用户回话时的问题：{ask_id（= question_id）, kind, question, options}；没有为 None。"""
        e = self.entry
        if e.task.status != "awaiting_user_input":
            return None
        rep = e.task.report or {}
        if not rep.get("question_id"):
            return None
        return {"ask_id": rep["question_id"], "kind": "ask", "question": str(rep.get("summary") or "")[:200], "options": []}

    def accepts(self) -> bool:
        return self.mgr.steer_refusal(self.entry) is None and bool(self.entry.run and not self.entry.run.done())

    async def steer(self, text: str, *, source_message_id: str | None = None) -> str:  # default-ok: None = 调用方没有来源用户消息，回执只走普通任务状态
        if not self.accepts():
            return task_steer.NEXT_TURN if self.entry.task.status in ("completed", "failed", "stopped", "closed") else task_steer.REJECTED
        out = await self.mgr.steer(self.id, text, source_message_id=source_message_id)
        if out.get("error"):
            return task_steer.REJECTED
        self.entry.task.on_delivered = lambda mids: task_steer.delivered(self.app, "browser", self.id, mids)  # agent 取走时推 delivered（来源消息 id）
        return task_steer.QUEUED

    async def stop(self, why: str) -> dict:
        return await self.mgr.stop(self.id, by="model")


def _steer_targets(app: "App", sid: str) -> list[BrowserSteerTarget]:
    """task_steer 的浏览器来源：这个会话在途、还能收话（窗口在干活）或在等用户回话的窗口。"""
    mgr = getattr(app, "_browser_manager", None)
    out = []
    for e in list(mgr.entries.values()) if mgr else []:
        if e.parent_session_id != sid or e.dismissed or e.task.stopped_by or not e.task.alive:
            continue
        t = BrowserSteerTarget(app, e, mgr)
        if t.accepts() or t.asking() is not None:
            out.append(t)
    return out


task_steer.register("browser", _steer_targets)
