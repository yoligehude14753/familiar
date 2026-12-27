# 浏览器任务状态机（逆向 §1.2–1.5）：两层租约——窗口租约（一个任务一个 Chromium，有过期时间，任何活动续期，空闲到期回收）
# 与控制权租约（control_owner=agent|user；takeover 给用户一个 takeover_id 和 control_expires_at_ms，心跳续租，release 交回 agent，过期自动交回）。
# 纯逻辑、注入时钟，不碰 Playwright。用法：t = BrowserTask(...); t.takeover(); t.heartbeat(); t.release(takeover_id); t.record()
from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from ..base.timeconv import ms

CONTROL_TTL_S = float(os.environ.get("PAM_BROWSER_CONTROL_TTL_S", "120"))  # 用户控制租约：不心跳 120 s 自动交回 agent
LEASE_TTL_S = float(os.environ.get("PAM_BROWSER_LEASE_TTL_S", str(2 * 3600)))  # 窗口空闲约 2 小时关闭（docs/browser.md）


def lease_ttl() -> float:
    """窗口租约时长（秒）：配置表 PAM_BROWSER_LEASE_S（familiar.env），没写用上面的常量。"""
    from ..runtime import vars as v

    n = v.resolve("PAM_BROWSER_LEASE_S", "PAM_BROWSER_LEASE_TTL_S")
    return float(n) if n else LEASE_TTL_S


def control_ttl() -> float:
    """用户控制权租约时长（秒），规则同 lease_ttl。"""
    from ..runtime import vars as v

    n = v.resolve("PAM_BROWSER_CONTROL_S", "PAM_BROWSER_CONTROL_TTL_S")
    return float(n) if n else CONTROL_TTL_S

# 内部状态（Muse 原始 status 词）→ 显示态（resolveBrowserTaskDisplayState）
STATUSES = ("queued", "starting", "running", "awaiting_user_input", "needs_user", "user_controlled", "completed", "failed", "stopped", "closed")
TERMINAL = frozenset({"stopped", "closed"})  # 窗口不再可用（failed 仍可看、可接管排障，照 isBrowserTaskLiveViewable；CONTRACT.md BrowserTaskRecord）
FINISHED = frozenset({"completed", "failed"}) | TERMINAL  # agent 不再运行：专家 steer/kill 不再接受
DISPLAY = {"queued": "queued", "starting": "starting", "running": "working", "awaiting_user_input": "waiting", "needs_user": "needs_you",
           "user_controlled": "paused", "completed": "completed", "failed": "failed", "stopped": "stopped", "closed": "stopped"}


class LeaseError(Exception):
    """code：invalid_state / browser_control_conflict / not_found / lease_expired"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class BrowserTask:
    task_id: str
    session_id: str  # 发起会话（卡片挂在这里）
    title: str
    owner_kind: str = "main_agent"  # user / main_agent / cron
    started_by: str = "outside"  # 派出它的那一轮是谁发起的（user_input 的来源常量 user / outside）：用户点停止时只连带停用户本人触发的（delegated.stop_with_turn）
    stopped_by: str | None = None  # 谁喊停的：user / model / caller（同手机 Run.stopped_by）；喊停那一刻记下，没停过为 None
    clock: Callable[[], float] = time.time
    status: str = "queued"
    control_owner: str = "agent"
    takeover_id: str | None = None
    control_expires_at: float | None = None
    last_interrupted_message_id: str | None = None
    created_at: float = 0.0
    expires_at: float = 0.0
    last_heartbeat_at: float = 0.0
    updated_at: float = 0.0
    paused_status: str | None = None  # takeover 前的状态，release 后恢复
    steps: list[dict] = field(default_factory=list)  # [{action_id, title, active_tab, screenshot, updated_at_ms}]
    active_tab: dict | None = None
    # 全部 tab：[{tab, title, url, active}]，运行时每步刷新（runtime.tab_snapshot()）；没运行时为空。
    # latest_tab 只给当前 tab，tabs 给整窗，给查看器 tab 条用（specs/browser-ui.md §1-8 一个窗口可多 tab）。
    tabs: list[dict] = field(default_factory=list)
    report: dict | None = None
    worker_session_id: str | None = None
    lease_ttl_s: float = field(default_factory=lambda: lease_ttl())
    control_ttl_s: float = field(default_factory=lambda: control_ttl())
    # 专家 steer/kill：运行中的浏览器 agent 可被中途指挥（steer）与立即终止（kill）
    steer_queue: list[dict] = field(default_factory=list)  # 专家 / 用户指令队列：[{id, source_message_id, command, args, enqueued_at}]
    kill_requested: bool = False  # kill 标志位
    on_delivered: Callable[[list[str]], None] | None = None  # agent 取走指令时回调，参数是来源用户消息 id（task_steer：改 delivered）；不序列化
    ended_as: str | None = None  # 关窗前已是 completed / failed：关窗后显示态保持它
    clipboard_supported: bool = False  # 接管时能不能和设备双向复制粘贴（有虚拟显示 + 剪贴板助手才行；manager 起运行时后设置）

    def __post_init__(self):
        t = self.clock()
        self.created_at = self.created_at or t
        self.last_heartbeat_at = self.last_heartbeat_at or t
        self.expires_at = self.expires_at or t + self.lease_ttl_s
        self.updated_at = self.updated_at or t

    # ---------- 派生 ----------
    @property
    def display_status(self) -> str:
        if self.status == "closed" and self.ended_as:  # 做完后才关的窗：卡片仍是「已完成 / 失败」，不是「已停止」
            return DISPLAY[self.ended_as]
        return DISPLAY.get(self.status, "unknown")

    @property
    def alive(self) -> bool:
        return self.status not in TERMINAL

    @property
    def user_controls(self) -> bool:
        return self.control_owner == "user"

    def touch(self) -> None:
        """窗口活动：续窗口租约。"""
        t = self.clock()
        self.updated_at = t
        self.expires_at = max(self.expires_at, t + self.lease_ttl_s)

    def set_status(self, status: str) -> None:
        assert status in STATUSES, status
        if not self.alive and status not in TERMINAL:
            raise LeaseError("invalid_state", f"浏览器任务 {self.task_id} 已结束（{self.status}）")
        if self.user_controls and status not in TERMINAL and status != "user_controlled":
            # 用户控制期间 agent 侧状态变化（含模型又派活的 queued / starting）：卡片一直是「已暂停」，release 后生效
            self.paused_status = status
        else:
            self.status = status
        self.touch()

    # ---------- 控制权 ----------
    def takeover(self, viewer: dict | None = None) -> dict:
        if not self.alive:
            raise LeaseError("invalid_state", f"浏览器任务 {self.task_id} 已结束（{self.status}），不能操作")
        if self.user_controls:
            if self.control_expires_at and self.control_expires_at > self.clock():
                # 同一用户重复点：续租并返回现有 takeover_id（单用户产品，不做多 viewer 冲突）
                self.control_expires_at = self.clock() + self.control_ttl_s
                return self.session_snapshot()
            self._expire_control()
        self.paused_status = self.status
        self.control_owner = "user"
        self.takeover_id = f"to_{uuid.uuid4().hex[:12]}"
        self.control_expires_at = self.clock() + self.control_ttl_s
        self.status = "user_controlled"
        self.touch()
        return self.session_snapshot()

    def heartbeat(self) -> dict:
        if not self.alive:
            raise LeaseError("invalid_state", f"浏览器任务 {self.task_id} 已结束（{self.status}）")
        t = self.clock()
        self.last_heartbeat_at = t
        self.touch()
        if self.user_controls:
            if self.control_expires_at is not None and self.control_expires_at <= t:
                self._expire_control()  # 已过期：交回 agent，返回的 control_owner=agent 让前端判租约丢失
            else:
                self.control_expires_at = t + self.control_ttl_s
        return self.session_snapshot()

    def release(self, takeover_id: str | None = None) -> dict:
        if not self.user_controls:
            if not self.alive:
                raise LeaseError("invalid_state", f"浏览器任务 {self.task_id} 已结束（{self.status}）")
            return self.session_snapshot()  # 已经在 agent 手里：幂等
        # 用户控制中：必须带上这次接管的 takeover_id 才能交回，空的也算冲突（web / Android / vnc.html / manager 都带）
        if not takeover_id or takeover_id != self.takeover_id:
            raise LeaseError("browser_control_conflict", "takeover_id 不匹配当前控制权")
        self._give_back()
        return self.session_snapshot()

    def expire_if_due(self) -> bool:
        """reaper 调：用户控制租约过期 → 交回 agent。返回是否发生了交回。"""
        if self.user_controls and self.control_expires_at is not None and self.control_expires_at <= self.clock():
            self._expire_control()
            return True
        return False

    def idle_expired(self) -> bool:
        return self.alive and self.expires_at <= self.clock() and self.status not in ("running", "starting", "queued")

    def _expire_control(self) -> None:
        self._give_back()

    def _give_back(self) -> None:
        self.control_owner = "agent"
        self.takeover_id = None
        self.control_expires_at = None
        if self.status == "user_controlled":
            st = self.paused_status or "completed"
            self.status = "running" if st in ("queued", "starting") else st  # 接管期间派的活已经在等交还，交还即开做
        self.paused_status = None
        self.touch()

    def stop(self) -> None:
        if self.status in ("stopped", "closed"):
            return
        self.control_owner, self.takeover_id, self.control_expires_at = "agent", None, None
        self.status = "stopped"
        self.touch()

    def close(self) -> None:
        self.control_owner, self.takeover_id, self.control_expires_at = "agent", None, None
        if self.status in ("completed", "failed"):
            self.ended_as = self.status
        if self.status != "stopped":
            self.status = "closed"
        self.touch()

    # ---------- 序列化（字段照 Muse） ----------
    def control_lease(self) -> dict:
        return {"control_owner": self.control_owner, "takeover_id": self.takeover_id, "task_id": self.task_id,
                "last_interrupted_message_id": self.last_interrupted_message_id, "control_expires_at_ms": ms(self.control_expires_at)}

    def session_snapshot(self) -> dict:
        """takeover / release / heartbeat / get 的返回（extractBrowserSessionData）。"""
        return {"session_id": self.session_id, "presented_task_id": self.task_id, "active_tab": self.active_tab,
                "device_clipboard_supported": self.clipboard_supported, "lease": self.control_lease(), "status": self.status,
                "display_status": self.display_status, "kill_requested": self.kill_requested, "pending_steers": len(self.steer_queue)}

    def window_lease(self, extra: dict | None = None) -> dict:
        """lease_info 的 lease：任务号 + 本机窗口的创建 / 到期 / 心跳时间（本机没有 VM，不再带 VM 字段）。"""
        return {"task_id": self.task_id, "created_at_ms": ms(self.created_at),
                "expires_at_ms": ms(self.expires_at), "last_heartbeat_at_ms": ms(self.last_heartbeat_at), **(extra or {})}

    def record(self, *, preview_available: bool = False, screenshot_url: str | None = None) -> dict:
        """browser_task 卡片 / computer.context 记录（extractBrowserTaskData）。"""
        latest = next((s for s in reversed(self.steps) if s.get("screenshot")), None)
        shot = None
        if latest and screenshot_url:
            shot = {**latest["screenshot"], "url": screenshot_url.format(task=self.task_id, action=latest["action_id"])}
        domain = None
        if self.active_tab and self.active_tab.get("url"):
            from urllib.parse import urlparse

            domain = urlparse(self.active_tab["url"]).hostname
        return {
            "browser_task_id": self.task_id, "session_id": self.session_id, "title": self.title,
            "activity_title": self.steps[-1]["title"] if self.steps else None,
            "status": self.status, "display_status": self.display_status,
            "preview_available": bool(preview_available and self.alive),
            "current_site": {"domain": domain} if domain else None,
            "latest_action_id": self.steps[-1]["action_id"] if self.steps else None,
            "latest_tab": self.active_tab, "latest_screenshot": shot,
            "tabs": list(self.tabs),
            "steps": [{k: v for k, v in s.items() if k != "screenshot"} for s in self.steps[-20:]],
            "updated_at_ms": ms(self.updated_at), "control_owner": self.control_owner, "owner_kind": self.owner_kind,
            "control_expires_at_ms": ms(self.control_expires_at), "takeover_id": self.takeover_id,
        }
