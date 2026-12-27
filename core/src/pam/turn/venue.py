# 执行环境事实（R4：工具路由与「去哪做」由模型决定）：他的手机在不在线、手机上装了哪些 App、云浏览器能不能用、他的电脑在不在线——
# 这些是 Core 查得到的事实，每轮 decide() 现查，render() 写成本轮指令（blocks/turn_directives/venue.md），当上下文交给模型。
# 这件事该去手机 App、云浏览器还是他的电脑办，由模型自己按他的话和这些事实定；这里不看他说了什么、不按关键词 / 正则判去处，
# 也不改写模型选的工具（用户点名「云电脑」之类的改写、手机在线时把 browser.browse 退回去，都已删掉）。
# 浏览器组等懒加载工具由模型用 tool_search{action:load} 自己加载（调了没加载的组时 Agent._unseen_call 也会替它加载）。
# file / exec 没给 device_id 时落在哪还在这里定（aim()）：这一轮已经在某台 Mac 上干过活，就落在那台 Mac，不落到 Core 主机。
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from ..base import design
from .. import prompts
from ..mesh.nodes import DESKTOPS, PHONES, _noun as node_noun, cmd_names, label as node_label, find as nodes_find, ranked

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.venue")

PHONE, BROWSER, COMPUTER = "phone", "browser", "computer"
NO_CONTROL = "no_control"
APPS: dict[str, dict] = {}  # node_id -> {"at": 拿到的时间, "apps": [{package, app_name, last_used, minutes}], "usage": bool, "failed_at": float}
_REFRESH: dict[str, asyncio.Task] = {}


@dataclass
class Facts:
    """这一轮设备和云端环境的实时状态（只有事实，没有「该去哪」的判断）。"""
    # ready / reconnecting / a11y_off / control_off / offline（没有连上的手机）/ unpaired（从没连过手机）/ disabled（手机模块关着）/
    # no_control（「替你操作手机」模块关着：手机连着也不派任务，只说这项没打开）
    phone_state: str = "offline"
    phone_id: str | None = None
    phone_label: str = ""
    why: str = ""  # control_off：iPhone 报的差哪一步（phone_use.IOS_CONTROL 的一句事实）
    control_name: str = ""  # no_control：「替你操作手机」模块给用户看的名字（模型照它说去 设置 › 关于 › 开发者选项 打开哪一项）
    abilities_off: list[str] = field(default_factory=list)  # 连过手机时，关着的其他高敏手机能力的名字（短信、通话记录…）；都开着为空
    apps: list[str] = field(default_factory=list)  # 手机上报的已装 App 名（最近用过的在前）；没报为空
    apps_known: bool = False  # 手机报过已装列表（空列表也算报过）
    computers: list[dict] = field(default_factory=list)  # [{node_id, label, status}] 他的 Mac：在线的在前
    browser: bool = False  # 云浏览器模块开着
    envs: list[dict] = field(default_factory=list)  # [{venue, label, status, note}] 写给模型看的各环境一行

    @property
    def phone_usable(self) -> bool:
        return self.phone_state in ("ready", "reconnecting")

    def to_dict(self) -> dict:
        return asdict(self)


def _pol():
    return design.policy("venue")


# ---------- 手机上装了哪些 App ----------
def _installed(node_id: str | None) -> dict | None:
    return APPS.get(node_id or "")


async def _fetch(app: "App", node_id: str) -> None:
    try:
        r = await app.nodes.invoke(node_id, "apps.list", {"days": 7})
        res = (r.get("result") or {}) if r.get("ok") else None
        if not isinstance(res, dict) or not isinstance(res.get("apps"), list):
            raise ValueError(str(r.get("error") or "apps.list 没有返回 apps"))
        APPS[node_id] = {"at": time.time(), "apps": res["apps"], "usage": bool(res.get("usage_access"))}
    except Exception as e:  # noqa: BLE001  拿不到就当不知道，路由照走
        log.info("手机 %s 的已装 App 列表没拿到：%s", node_id, e)
        APPS[node_id] = {**APPS.get(node_id, {}), "failed_at": time.time()}
    finally:
        _REFRESH.pop(node_id, None)


async def ensure_apps(app: "App", node: dict | None, wait_s: float | None = None) -> None:
    """手机报了 apps.list 时保证缓存够新：没有缓存最多等 wait_s 秒（policy apps_cache.first_wait_s），旧了在后台刷新、先用旧的。
    「手机使用情况」（phone_usage）关着时不去手机拉：装了哪些 App 是这个模块的数据，旧手机还报着 apps.list 也不调。"""
    if not node or "apps.list" not in cmd_names(node) or not node.get("online") or not app.modules.enabled("phone_usage"):
        return
    pol, nid = _pol(), node["node_id"]
    cur = APPS.get(nid) or {}
    now = time.time()
    if cur.get("apps") is not None and now - cur.get("at", 0) < float(pol.get("apps_cache.fresh_min", 30)) * 60:
        return
    if cur.get("failed_at") and now - cur["failed_at"] < float(pol.get("apps_cache.retry_min", 5)) * 60:
        return
    task = _REFRESH.get(nid)
    if task is None:
        task = _REFRESH[nid] = asyncio.ensure_future(_fetch(app, nid))
    if cur.get("apps") is None:
        await asyncio.wait({task}, timeout=float(pol.get("apps_cache.first_wait_s", 2.5) if wait_s is None else wait_s))


def _ago(iso: str | None) -> str:
    if not iso:
        return ""
    from datetime import datetime

    try:
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return ""
    d = max(0, time.time() - t)
    if d < 3600:
        return f"{max(1, int(d // 60))} 分钟前用过"
    if d < 86400:
        return f"{int(d // 3600)} 小时前用过"
    return f"{int(d // 86400)} 天前用过"


# ---------- 设备 ----------
def ios_blocked(node: dict | None) -> str | None:
    from ..phone.phone_use import ios_blocked as why

    return why(node) if node else None



def app_names(cache: dict | None) -> list[str]:
    """手机上报的已装 App 名；手机报了用量（usage_access）时最近用过的在前，没用过的排后。"""
    if not cache or cache.get("apps") is None:
        return []
    apps = [x for x in cache["apps"] if str(x.get("app_name") or "").strip()]
    if cache.get("usage"):
        apps = sorted(apps, key=lambda x: x.get("last_used") or "", reverse=True)  # ISO 时间串可直接比
    return [str(x["app_name"]).strip() for x in apps]


def _apps_note(cache: dict | None) -> str:
    """已装 App 的名字列给模型（最多 facts.apps_list_max 个），由它自己挑要开哪个。"""
    if not cache or cache.get("apps") is None:
        return ""
    names = app_names(cache)
    cap = int(_pol().get("facts.apps_list_max", 40))
    s = f"；装了 {len(cache['apps'])} 个 App"
    if names:
        s += "（" + ("最近用过的在前，" if cache.get("usage") else "") + ("只列前 %d 个，没列出的不代表没装：" % cap if len(names) > cap else "有：") + "、".join(names[:cap]) + "）"
    return s


def _envs(app: "App", phone_state: str, phone: dict | None, cache: dict | None, macs: list[dict] | None = None) -> list[dict]:
    from ..phone.phone_use import phone_paired

    out = []
    if phone_state == NO_CONTROL:
        if phone is not None:
            note = ("在线" if phone.get("online") else "不在线") + f"；「{app.modules.specs['phone_control'].name_zh}」没打开，手机操作器用不了"
            out.append({"venue": PHONE, "label": f"手机{node_label(phone)}", "status": phone_state, "note": note})
    elif app.modules.enabled("phone"):
        if phone is None:
            note = "没有连上的手机（手机没开 Familiar 或没联网）" if phone_paired(app) else "他还没有把手机连到 Familiar"
            out.append({"venue": PHONE, "label": "他的手机", "status": "offline", "note": note})
        else:
            note = {"ready": "在线，手机操作器能用（phone.use）", "reconnecting": "刚断开几秒，多半在重连（phone.use 会等它）",
                    "a11y_off": "在线，但 Familiar 的无障碍没开，读不了也点不了别的 App",
                    "control_off": f"iPhone 在线，但现在操控不了别的 App：{ios_blocked(phone)}"}.get(phone_state, "不在线")
            note += _apps_note(cache)
            out.append({"venue": PHONE, "label": f"手机{node_label(phone)}", "status": phone_state, "note": note})
    if app.modules.enabled("browser"):
        out.append({"venue": BROWSER, "label": "云浏览器（云电脑）", "status": "ready",
                    "note": "在 Familiar 主机上，browser.browse 派任务；网页版购物 / 外卖多半要他自己登录"})
    for m in macs or []:
        st = m.get("state")
        is_mac = m.get("platform") == "macos"
        if m.get("online"):
            if is_mac:
                status, note = "ready", f"在线，可以 exec.run / file.* 带 device_id={m['node_id']} 在上面做" + ("；但锁屏了，屏幕上的点按、截屏、读屏要他先解锁" if st == "locked" else "")
            else:
                status, note = "ready", f"在线，可以 computer / clipboard 带 device_id={m['node_id']} 在上面做（仅支持电脑操作与剪贴板）" + ("；但锁屏了，屏幕上的点按、截屏、读屏要他先解锁" if st == "locked" else "")
        elif m.get("silent"):
            ops = "exec.run / file.*" if is_mac else "computer / clipboard"
            status, note = "silent", f"没响应（连接还在，可能正忙或合盖睡着了）；{ops} 带 device_id 调时会先试着叫醒一次"
        elif m.get("reconnecting"):
            ops = "exec.run / file.*" if is_mac else "computer / clipboard"
            status, note = "reconnecting", f"刚断开几秒，多半在重连；{ops} 带 device_id 照常调，会先等它连回来"
        else:
            who = node_noun(m)
            what = "读不到他电脑上的文件" if is_mac else "读不到屏幕和剪贴板"
            status, note = "offline", f"不在线，{what}" + {"sleeping": "（睡着了，合盖或休眠，叫醒后会自己连回来）",
                                                           "quit": f"（Familiar 在{who}上退出了，要他重新打开）"}.get(st or "", "")
        out.append({"venue": COMPUTER, "label": f"电脑{node_label(m)}", "status": status, "note": note})
    return out


def _computers(app: "App") -> list[dict]:
    """他的电脑（Mac / Windows / Linux）：在线的在前，其次是没响应、连接还在的和刚断开在重连的，最后是断开的；同一档里最近在用的在前。"""
    desktops = ranked([n for n in app.nodes.list() if n.get("platform") in DESKTOPS])
    return sorted(desktops, key=lambda n: 0 if n.get("online") else (1 if n.get("silent") or n.get("reconnecting") else 2))


_macs = _computers


def _phone(app: "App") -> tuple[str, dict | None]:
    from ..phone.phone_use import is_phone, phone_paired, phone_state

    if not app.modules.enabled("phone"):
        return "offline", None
    if not app.modules.enabled("phone_control"):  # 模块关着时手机不报 phone.task，认不出操作器：按平台找连过的手机，在线的在前
        phones = ranked([n for n in app.nodes.list() if n.get("platform") in PHONES])
        return NO_CONTROL, phones[0] if phones else None
    state, node = phone_state(app)
    if node is None:  # 离线：仍找最近那台，替代说明里叫得出名字
        phones = ranked([n for n in app.nodes.list() if is_phone(n)])
        node = phones[0] if phones else None
    if node is None and not phone_paired(app):
        state = "unpaired"  # 从没连过手机：说怎么连上，不当成「手机没开」（blocks/venue/phone_unpaired.md）
    return state, node


def _abilities_off(app: "App", phone: dict | None) -> list[str]:
    """连过手机、手机模块开着时，关着的高敏手机能力的名字（「替你操作手机」另由 no_control 说，不列在这里）。"""
    from ..phone.phone_use import phone_paired

    mods = app.modules
    if not mods.enabled("phone") or (phone is None and not phone_paired(app)):
        return []
    return [mods.specs[m].name_zh for m in mods.sensitive_ids() if m != "phone_control" and not mods.enabled(m)]



async def decide(app: "App", wait_apps: float | None = None) -> Facts | None:
    """这一轮的设备 / 环境事实。不判这件事该在哪做；一个能用的环境都没有（手机模块关着、没开云浏览器、没接过电脑）返回 None，不加指令。"""
    phone_on = app.modules.enabled("phone")
    state, phone = _phone(app)
    if state in ("ready", "reconnecting"):
        await ensure_apps(app, phone, wait_apps)
    nid = phone["node_id"] if phone else None
    cache = _installed(nid) if app.modules.enabled("phone_usage") else None  # 关着时之前拉过的列表也不再写给模型
    macs = _computers(app)
    envs = _envs(app, state, phone, cache, macs)
    if not envs:
        return None
    apps = app_names(cache)
    comp_envs = [e for e in envs if e["venue"] == COMPUTER]  # _envs 按 macs 的顺序各给一行
    f = Facts(phone_state=state if phone_on else "disabled", phone_id=nid, phone_label=node_label(phone) if phone else "",
              apps=apps, apps_known=bool(cache and cache.get("apps") is not None), browser=app.modules.enabled("browser"), envs=envs,
              computers=[{"node_id": m["node_id"], "label": node_label(m), "status": e["status"]} for m, e in zip(macs, comp_envs)])
    setattr(f, "computer_platforms", [m.get("platform") or "" for m in macs])
    if state == "control_off" and phone is not None:
        f.why = ios_blocked(phone) or ""
    if state == NO_CONTROL:
        f.control_name = app.modules.specs["phone_control"].name_zh
    f.abilities_off = _abilities_off(app, phone)
    return f


# ---------- file / exec 没给 device_id 时落在哪 ----------
MAC_TOOLS = ("exec.run", "file.read", "file.write", "file.edit")  # 带 device_id 在 Mac 节点上做、不带在 Core 工作区做的工具
WORKSPACE = "workspace"  # device_id 写它 = 点名要工作区（Core 主机）


def _online_macs(app: "App") -> list[dict]:
    return [n for n in ranked([n for n in app.nodes.list() if n.get("platform") == "macos"]) if n.get("online")]


def _mac_in_use(app: "App", ctx: Any) -> str | None:
    """这一轮的事在哪台 Mac 上做：这一轮已经在某台 Mac 上跑过命令 / 读写过文件（模型自己选的）。那台断开了返回 None；
    只是没响应（连接还在）或刚断开在重连仍算它：命令照旧指向那台，由调用前的「先试一次 / 先等它连回来」决定执行还是照实报，不悄悄落到 Core 主机上。"""
    online = {n["node_id"] for n in app.nodes.list() if n.get("platform") == "macos" and (n.get("online") or n.get("silent") or n.get("reconnecting"))}
    for c in reversed(ctx.turn.get("calls") or []):
        a = c.get("args") if isinstance(c.get("args"), dict) else {}
        if c.get("status") == "ok" and c.get("name") in MAC_TOOLS and a.get("device_id") in online:
            return a["device_id"]
    return None


def aim(app: "App", ctx: Any, name: str, args: dict) -> dict:
    """file / exec 的默认目标只在这里定（Agent.exec_tool 每次调用前过一遍，返回补好 device_id 的参数）：
    给了 device_id 照它；写 workspace 就是点名工作区（去掉 device_id）；没给时——这一轮已经在某台 Mac 上干活，
    命令就落在那台 Mac，不落到 Core 主机（MVP T5：漏写 device_id 的 find / 跑在了 Core 主机上）；AppleScript 只能在 Mac 上跑，落在在线的那台。
    文件看路径：相对路径和工作区里的路径是工作区，绝对路径 / ~ 开头才跟着去 Mac。其余情况不动，照旧是工作区。"""
    if name not in MAC_TOOLS:
        return args
    given = str(args.get("device_id") or "").strip()
    if given:
        if given.lower() == WORKSPACE:
            return {k: v for k, v in args.items() if k != "device_id"}
        n = nodes_find(app.nodes.list(), given)  # 写的是设备名：换成 node_id，后面按 node_id 认「这一轮在哪台 Mac 上干活」
        return {**args, "device_id": n["node_id"]} if n is not None and n["node_id"] != given else args
    if name != "exec.run":
        path = str(args.get("path") or args.get("file_path") or "")
        if not path.startswith(("/", "~")):
            return args
        if path.startswith("/"):
            try:
                app.ws.path(path)
                return args  # 工作区里的绝对路径
            except ValueError:
                pass
    nid = _mac_in_use(app, ctx)
    if nid is None and name == "exec.run" and args.get("lang") == "applescript":
        macs = _online_macs(app)
        nid = macs[0]["node_id"] if macs else None
    return {**args, "device_id": nid} if nid else args


# ---------- 写成本轮指令 ----------
# blocks/venue/computer_offline.md 的两个空：电脑真断开时的说法
COMPUTER_AWAY = {"offline": {"state": "此刻不在线", "ask": "就请他打开电脑上的 Familiar"}}


def _guides(f: Facts) -> list[str]:
    """按设备此刻的状态（事实）给的用法提示，一个状态一块；每块都写成「要在 X 办事时……」，要不要用由模型按他的话定。"""
    kw: dict[str, Any] = {"device": f.phone_label or "", "why": f.why, "module": f.control_name}
    out: list[str] = []
    if f.phone_state == NO_CONTROL:
        if f.phone_id:  # 「替你操作手机」关着又没连过手机：手机的事一句不提
            out.append(prompts.render("blocks/venue/phone_no_control", **kw).strip())
    elif f.phone_state != "disabled":
        out.append(prompts.render(f"blocks/venue/phone_{'ready' if f.phone_usable else f.phone_state}", **kw).strip())
    if f.abilities_off:
        out.append(prompts.render("blocks/venue/phone_abilities_off", names="、".join(f.abilities_off)).strip())
    if f.browser:
        out.append(prompts.load("blocks/venue/browser").strip())
    platforms = getattr(f, "computer_platforms", []) or []
    for idx, c in enumerate(f.computers[:1]):  # 多台电脑只给最靠前（在线 / 最近在用）那台的用法，其余台的状态在上面各环境里
        plat_code = platforms[idx] if idx < len(platforms) else "macos"
        is_mac = plat_code == "macos"
        if not is_mac:
            plat = "Windows" if plat_code == "windows" else "Linux"
            if c["status"] in ("ready", "reconnecting", "silent"):
                out.append(f"电脑{c['label']}（{plat}）：要在它上面看屏幕、点按、打字或读写剪贴板时，用 computer / clipboard 带 device_id={c['node_id']}（这个节点只提供电脑操作与剪贴板）。")
            else:
                out.append(f"电脑{c['label']}（{plat}）此刻不在线：读不到它上面的屏幕和剪贴板，要他打开那台电脑上的 Familiar。")
        elif c["status"] in ("ready", "reconnecting", "silent"):  # 没响应的那台：exec.run / file.* 带 device_id 调时会先试着叫醒，没醒由工具照实报
            out.append(prompts.render("blocks/venue/computer", device=c["label"], node_id=c["node_id"]).strip())
        else:
            out.append(prompts.render("blocks/venue/computer_offline", device=c["label"], **COMPUTER_AWAY["offline"]).strip())
    return [g for g in out if g]


def render(f: Facts, *, detached: bool = False) -> str:
    """本轮指令（blocks/turn_directives/venue.md 框 + blocks/venue/<状态>.md 用法提示）。"""
    envs = "；".join(f"{e['label']}：{e['note']}" for e in f.envs) or "（没有连上的设备）"
    guide = "\n  ".join(_guides(f))
    if detached:
        guide += "\n  这一轮没人在看：要他处理或拍板的，写进结果里，不要等他。"
    return prompts.render("blocks/turn_directives/venue", envs=envs, guide=guide).strip()
