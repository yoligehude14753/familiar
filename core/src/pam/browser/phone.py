# 手机浏览器运行时（target=phone）：接口和 runtime.BrowserRuntime 一致（view / act / tabs_op / files / page / save_state / close / tab_list …），
# 不起 Playwright，全部经 app.nodes.invoke(node_id, cmd, params) 发给 Android 节点，在手机 App 自带的 WebView 浏览器里执行；没有 VNC（用户在手机上自己看）。
# 用法：rt = await PhoneRuntime.start(task_id, root, app=app, node_id="ph1", profile="default"); await rt.view(); await rt.act({...}); await rt.close()
#
# ---------- Core ↔ Android 协议（Android 端照此实现；这段原样转给做 Android 的会话） ----------
# 节点用 node.register 登记下面 4 个命令（缺 browser.open 时 Core 不会选这台手机）。超时由 Core 的 nodes.invoke 按登记的 timeout_ms 管：
# browser.act 建议登记 timeout_ms ≥ 60000（navigate 最长 45 s，wait 最长 60 s），其余 15000。
# 返回都放在 client.invoke.result 的 result 里；命令本身跑崩了（异常、WebView 没起来）才回 ok=false + error，Core 当作手机无响应。
#
#   browser.open   {session?, url?, profile} -> {session, tab, url, title}
#                  session 省略 = 新会话（新窗口，用 profile 对应的 WebView 档案：cookie / 登录态按档案名隔离，"default" 是默认档案）；
#                  同 session 再 open = 在这个会话里开新 tab。url 省略 = 空白页。
#   browser.status {session?} -> {sessions: [{session, profile, active_tab, tabs: [{tab, url, title, active}]}]}
#                  session 省略 = 列出全部会话。
#   browser.close  {session, tab?} -> {closed: [tab, ...]}
#                  给 tab 只关这个 tab；不给关整个会话。关掉的 tab 再被引用时 act 回 unknown_tab。
#   browser.act    {session, tab?, op, ...参数} -> {ok: true, url, title, tab, ...} 或 {ok: false, reason, detail}
#                  带 tab 时手机先把这个 tab 切到前台再执行（用户在手机上看到的就是 agent 正在操作的 tab）；省略 = 当前 tab。
#                  op 只有这些（未列出的回 {ok:false, reason:"unsupported"}）：
#                    navigate {url}                                  只接受 http(s)，否则 bad_url
#                    click    {ref? | look?, button?, count?}        button: left|middle|right；count: 1|2（2 = 双击）
#                    click_at {x, y}                                 capture 截图的像素坐标
#                    fill     {ref? | look?, text, mode?}            mode: replace（默认）| append
#                    select   {ref, value}                           下拉框选 value
#                    press    {ref?, key, modifiers?}                key：单个字符或 Enter/Tab/Escape/Backspace/Delete/Space/Arrow*/Home/End/PageUp/PageDown；
#                                                                    modifiers: [Shift|Control|Alt|Meta]
#                    scroll   {ref? | look?, direction, pages?}      direction: up|down|left|right；pages 默认 1（一屏）
#                    hover    {ref? | look?}
#                    read     {mode: "text", query?}                 -> text：页面可见文字（给 query 只留含 query 的行）
#                    observe  {mode: "auto"|"element", query?, ref?, fields?}
#                             auto    -> content：无障碍树文本，可交互控件带 [ref=eN]，和云浏览器同一格式（如 `- button "下单" [ref=e9]`）；
#                                        ref 在同一 tab 下一次 observe 前有效
#                             element -> element：{text, value, href, image_url, role, name, state} 里 fields 要的那些（ref 必填）
#                    capture  {} -> {image_b64 (jpeg), width, height}  当前 tab 可见区域截图，width/height 为像素
#                    wait     {ref? | text?, condition: visible|hidden, timeout_ms?}  都不给 = 干等 timeout_ms
#                    history  {direction: back|forward}
#                    reload   {}
#                    info     {} -> {url, title, tab}
#                  ref 与 look 都给时先 ref，ref 失效再按 look（look 是目标上的可见文字描述，引号里的字优先匹配）。
#                  动作让页面开了新 tab 时在返回里加 opened_tab（新 tab 的 id，并把它切到前台）。
#                  reason 用云浏览器同一套：covered（被遮挡）、not_visible（找不到 / 不可见 / ref 失效）、disabled、ambiguous（look 匹配多处）、
#                  page_unresponsive（页面没及时响应，动作可能已生效）、page_busy、needs_reference（缺 ref/look）、unsupported、unknown_tab、bad_url。
# tab / session 的 id 用 ^[A-Za-z][A-Za-z0-9:_-]*$（建议 t1、t2…；会话如 s_xxxx）。上传下载、PDF、拖动、长按、勾选、鼠标按下/移动/松开不在协议里，Core 侧直接拒绝。
from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .runtime import BLOCKED_CHORDS, KEYS, VIEW_MAX_CHARS, ActionRefused, BrowserRuntime

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.browser.phone")
OPEN, STATUS, CLOSE, ACT = "browser.open", "browser.status", "browser.close", "browser.act"
COMMANDS = (OPEN, STATUS, CLOSE, ACT)
# 云浏览器 act 里手机协议没有的动作：第一步就拒绝（照 BrowserRuntime.act 的 results 结构）
UNSUPPORTED = frozenset({"set_checked", "drag", "hold", "mouse_down", "mouse_move", "mouse_up", "program"})
BUSY = "手机没有及时响应，动作可能已生效：先 observe 再决定是否重复"


class PhoneError(RuntimeError):
    """命令在手机上没跑起来（client.invoke.result ok=false）。"""


@dataclass
class PhoneTab:
    """page(tab) 的返回：agent 只读 url（送审卡的域名）。"""
    tab: str
    url: str = ""
    title: str = ""


def _pick(step: dict, keys: tuple[str, ...]) -> dict:
    return {k: step[k] for k in keys if step.get(k) not in (None, "", [])}


class PhoneRuntime:
    def __init__(self, task_id: str, root: Path, app: "App", node_id: str, profile: str = "default"):
        self.task_id = task_id
        self.root = root  # 任务目录：screens/
        self.app = app
        self.node_id = node_id
        self.profile = profile
        self.session: str | None = None
        self.tabs: dict[str, PhoneTab] = {}  # 最近一次从手机拿到的 tab 状态（page() 同步读它）
        self.active: str | None = None
        self.downloads: list[dict] = []  # 手机不下载：恒为空，manager 收尾照常走
        self.display = None  # 没有 Xvfb / x11vnc
        self.vnc_ws_port: int | None = None
        self._n = 0

    @classmethod
    async def start(cls, task_id: str, root: Path, *, app: "App", node_id: str, profile: str = "default") -> "PhoneRuntime":
        rt = cls(task_id, root, app, node_id, profile)
        (root / "screens").mkdir(parents=True, exist_ok=True)
        r = await rt._call(OPEN, {"profile": profile})
        if not r.get("session") or not r.get("tab"):
            raise PhoneError(f"手机 {node_id} 的 browser.open 没有返回 session / tab：{str(r)[:200]}")
        rt.session = str(r["session"])
        rt.active = str(r["tab"])
        rt._seen(rt.active, r)
        return rt

    # ---------- 发命令 ----------
    async def _call(self, command: str, params: dict) -> dict:
        res = await self.app.nodes.invoke(self.node_id, command, params)
        if not isinstance(res, dict) or res.get("ok") is False:
            err = res.get("error") if isinstance(res, dict) else res
            if isinstance(err, dict) and err.get("code"):
                raise ActionRefused(str(err["code"]), str(err.get("message") or err.get("detail") or ""))
            raise PhoneError(f"手机 {self.node_id} 执行 {command} 失败：{str(err)[:300]}")
        body = res.get("result")
        return body if isinstance(body, dict) else {}

    async def _op(self, op: str, tab: str | None = None, **params: Any) -> dict:
        """browser.act 一步；手机回 ok:false 转成 ActionRefused(reason, detail)。"""
        tab = tab or self.active
        r = await self._call(ACT, {"session": self.session, **({"tab": tab} if tab else {}), "op": op, **params})
        if r.get("ok") is False:
            raise ActionRefused(str(r.get("reason") or "unknown"), str(r.get("detail") or ""))
        self._seen(r.get("tab") or tab, r)
        return r

    def _seen(self, tab: str | None, r: dict) -> None:
        if not tab:
            return
        t = self.tabs.setdefault(tab, PhoneTab(tab))
        if r.get("url") is not None:
            t.url = str(r["url"])
        if r.get("title") is not None:
            t.title = str(r["title"])

    # ---------- tabs ----------
    def page(self, tab: str | None) -> PhoneTab:
        tab = tab or self.active
        if tab not in self.tabs:
            raise ActionRefused("unknown_tab", f"没有 tab {tab}；可用 {list(self.tabs)}")
        return self.tabs[tab]

    async def tab_list(self) -> list[dict]:
        r = await self._call(STATUS, {"session": self.session})
        mine = next((s for s in r.get("sessions") or [] if s.get("session") == self.session), None)
        if mine is None:  # 会话在手机上已被关掉（用户手动关了 App 里的窗口）
            self.tabs.clear()
            return []
        tabs = {str(t["tab"]): PhoneTab(str(t["tab"]), str(t.get("url") or ""), str(t.get("title") or "")) for t in mine.get("tabs") or [] if t.get("tab")}
        self.tabs = tabs
        if self.active not in tabs:
            self.active = str(mine.get("active_tab") or next(iter(tabs), "")) or None
        return [{"tab": t.tab, "title": t.title, "url": t.url, "active": t.tab == self.active} for t in tabs.values()]

    async def _open_tab(self, url: str | None) -> str:
        r = await self._call(OPEN, {"session": self.session, "profile": self.profile, **({"url": url} if url else {})})
        if not r.get("tab"):
            raise PhoneError(f"手机 {self.node_id} 的 browser.open 没有返回 tab")
        tid = str(r["tab"])
        self.active = tid
        self._seen(tid, r)
        return tid

    async def tabs_op(self, a: dict) -> dict:
        kind = a.get("kind")
        if kind == "open":
            url = a.get("url")
            if a.get("ref"):  # 在新 tab 里打开一个链接：先取 href
                el = (await self._op("observe", a.get("tab"), mode="element", ref=a["ref"], fields=["href"])).get("element") or {}
                url = el.get("href")
                if not url:
                    raise ActionRefused("not_a_link", f"{a['ref']} 不是链接")
            if url and not re.match(r"^https?://", str(url)):
                raise ActionRefused("bad_url", "只能打开 http(s) 地址")
            tid = await self._open_tab(url)
            return {"opened": tid, "tabs": await self.tab_list(), "view": await self.view(tid)}
        if kind == "select":
            tab = a.get("tab")
            self.page(tab)
            await self._op("info", tab)  # 带 tab 的 act 让手机把它切到前台
            self.active = tab
            return {"tabs": await self.tab_list(), "view": await self.view(tab)}
        if kind == "close":
            tab = a.get("tab")
            self.page(tab)
            await self._call(CLOSE, {"session": self.session, "tab": tab})
            self.tabs.pop(tab, None)
            tabs = await self.tab_list()
            if not tabs:  # 关掉了最后一个 tab：补一个空白 tab，窗口还在
                await self._open_tab(None)
                tabs = await self.tab_list()
            elif self.active == tab or self.active not in self.tabs:
                self.active = tabs[0]["tab"]
            return {"closed": tab, "tabs": tabs}
        return {"tabs": await self.tab_list()}

    # ---------- view ----------
    async def screenshot(self, tab: str | None = None) -> dict:
        r = await self._op("capture", tab)
        try:
            data = base64.b64decode(r.get("image_b64") or "", validate=False)
        except (ValueError, TypeError) as e:
            raise PhoneError(f"手机截图不是合法的 base64：{e}") from e
        if not data:
            raise PhoneError("手机截图为空")
        self._n += 1
        aid = f"act_{self._n:04d}"
        path = self.root / "screens" / f"{aid}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return {"action_id": aid, "path": str(path), "width": int(r.get("width") or 0), "height": int(r.get("height") or 0)}

    async def view(self, tab: str | None = None, mode: str = "auto", query: str | None = None, ref: str | None = None,
                   fields: list[str] | None = None) -> dict:
        tab = tab or self.active
        if mode == "element":
            if not ref:
                raise ActionRefused("needs_reference", "view=element 需要 ref")
            r = await self._op("observe", tab, mode="element", ref=ref, fields=fields or ["text", "role", "name", "state"])
            out: dict[str, Any] = {"element": r.get("element") or {}}
        else:
            q = {"query": query} if query else {}
            r = await self._op("observe", tab, mode="auto", **q) if mode == "auto" else await self._op("read", tab, mode="text", **q)
            body = str(r.get("content" if mode == "auto" else "text") or "")
            if len(body) > VIEW_MAX_CHARS:
                body = body[:VIEW_MAX_CHARS] + f"\n…（截断，共 {len(body)} 字；用 query 过滤）"
            out = {"content" if mode == "auto" else "text": body}
        t = self.tabs.get(tab) or PhoneTab(tab or "")
        head = {"tab": tab, "url": t.url, "title": t.title}
        try:
            head["screenshot"] = await self.screenshot(tab)
        except ActionRefused as e:
            if e.reason not in ("not_visible", "unsupported"):
                raise
            head["screenshot_unavailable"] = {"reason": e.reason, "detail": e.detail}
        return {**head, **out}

    async def observe_image(self, tab: str | None, image: dict) -> dict:
        return await BrowserRuntime.observe_image(self, tab, image)

    async def listen(self, tab: str | None, timeout_sec: int) -> dict:
        raise ActionRefused("unsupported", "手机浏览器不支持 listen；用 act 的 wait 或 browser.cooldown")

    # ---------- act ----------
    def _params(self, s: dict) -> tuple[str, dict]:
        """云浏览器的一步动作 -> 手机协议的 (op, 参数)；手机没有的动作抛 ActionRefused(unsupported)。"""
        k = s.get("kind")
        if k in UNSUPPORTED:
            raise ActionRefused("unsupported", f"手机浏览器不支持 {k}")
        if k == "navigate":
            url = s.get("url") or ""
            if not re.match(r"^https?://", url):
                raise ActionRefused("bad_url", "navigate 只接受 http(s) 地址")
            return "navigate", {"url": url}
        if k in ("back", "forward"):
            return "history", {"direction": k}
        if k == "reload":
            return "reload", {}
        if k == "click":
            p = _pick(s, ("ref", "look", "button", "count"))
            if not (p.get("ref") or p.get("look")):
                raise ActionRefused("needs_reference", "这一步需要 ref（或 look 描述）")
            return "click", p
        if k == "click_at":
            if s.get("x") is None or s.get("y") is None:
                raise ActionRefused("needs_reference", "click_at 需要截图像素坐标 x、y")
            return "click_at", {"x": s["x"], "y": s["y"]}
        if k == "fill":
            p = _pick(s, ("ref", "look", "mode"))
            if not (p.get("ref") or p.get("look")):
                raise ActionRefused("needs_reference", "这一步需要 ref（或 look 描述）")
            return "fill", {**p, "text": str(s.get("text") or "")}
        if k == "select":
            if not s.get("ref"):
                raise ActionRefused("needs_reference", "select 需要 ref")
            return "select", {"ref": s["ref"], "value": str(s.get("value") or "")}
        if k == "press":
            key = str(s.get("key") or "")
            mods = list(s.get("modifiers") or [])
            if key not in KEYS and len(key) != 1:
                raise ActionRefused("bad_key", f"key 只能是单个字符或 {sorted(KEYS)}；组合键放 modifiers")
            if key.lower() in BLOCKED_CHORDS and ({"Control", "Meta"} & set(mods)):
                raise ActionRefused("unsupported", "Control/Meta + C/V/X 不可用")
            return "press", {**_pick(s, ("ref",)), "key": key, **({"modifiers": mods} if mods else {})}
        if k == "scroll":
            return "scroll", {**_pick(s, ("ref", "look", "pages")), "direction": s.get("direction") or "down"}
        if k == "hover":
            p = _pick(s, ("ref", "look"))
            if not p:
                raise ActionRefused("needs_reference", "这一步需要 ref（或 look 描述）")
            return "hover", p
        if k == "wait":
            return "wait", {**_pick(s, ("ref", "text", "timeout_ms")), "condition": s.get("condition") or "visible"}
        raise ActionRefused("unsupported", f"不支持的动作 {k}")

    async def act(self, a: dict) -> dict:
        tab = a.get("tab") or self.active
        self.page(tab)
        results: list[dict] = []
        opened: str | None = None
        for i, step in enumerate(a.get("actions") or []):
            kind = step.get("kind")
            try:
                op, params = self._params(step)
                r = await self._op(op, tab, **params)
                results.append({"index": i, "kind": kind, "status": "done"})
            except ActionRefused as e:
                results.append({"index": i, "kind": kind, "status": "refused", "reason": e.reason, "detail": e.detail})
                break
            except Exception as e:  # noqa: BLE001  手机掉线 / 超时 / 命令崩了：动作可能已生效
                log.warning("phone act %s on %s: %r", kind, self.node_id, e)
                results.append({"index": i, "kind": kind, "status": "refused", "reason": "page_unresponsive", "detail": f"{BUSY}（{str(e)[:200]}）"})
                break
            if r.get("opened_tab"):  # 动作开了新 tab：后面的步骤不在原 tab 上做
                opened = str(r["opened_tab"])
                self.active = opened
                self._seen(opened, {})
                break
        out: dict[str, Any] = {"results": results}
        if opened:
            out["opened_tab"] = opened
        out["view"] = await self.view(opened or tab)
        return out

    # ---------- files / 状态 ----------
    async def files(self, a: dict, granted: dict[str, Path]) -> dict:
        raise ActionRefused("unsupported", "手机浏览器不支持上传下载")

    async def save_state(self, path: Path) -> None:
        """登录态在手机 WebView 的档案里，Core 不存。"""
        return None

    async def close(self) -> None:
        if not self.session:
            return
        try:
            await self._call(CLOSE, {"session": self.session})
        except Exception as e:  # noqa: BLE001  手机不在线时只能等它自己回收
            log.debug("phone close %s: %r", self.node_id, e)
        self.session = None
        self.tabs.clear()
