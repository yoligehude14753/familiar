# 节点与设备的接口（node.* / client.* / devices.*）：从 rpc.py 搬来（X37 批 ④），行为与返回结构不变。

from __future__ import annotations

import asyncio
import json

from ..datalife import app_latest
from ..identity import trust
from ..jobs import bg as jobs_bg
from .approvals_rpc import approval_of
from ..identity.auth import ABSENT, AuthError, PAIRING_TTL_MAX_S, PAIRING_TTL_S, UNKNOWN_BUILD, join_payload, join_web_link, share_code_of
from ..store.events import DEVICES_UPDATED
import logging

from ..base.outcome import best_effort
from ..base.rpc_base import Route, RpcError, need
from ..base.timeconv import ms
from ..runtime import capabilities as runtime_capabilities

log = logging.getLogger("pam.entry.nodes")


NODE_STATES = ("active", "locked", "sleeping", "quitting")
PERMISSION_STATES = ("granted", "denied", "not_determined", "restricted", "not_running")  # node.register.permissions 的取值；not_running = 设置里开着、服务没在跑
CORE_EPOCH = 0
# 手机登记 / 握手时带的那一代 Core 的世代号（**预留字段，现在恒 0**）。
# 用途：「晚到的包 / 接回凭据属不属于这一代 Core」——换代的判定只在 process 启动处改这一处，判定侧一律 `== CORE_EPOCH`，不做大小比较。
# 老端不报、报的不是整数都按 0 算，两侧都不必为它做分支。


def _reported_epoch(p: dict) -> int:
    """端在 node.register 里报的 core_epoch（老端不报 = CORE_EPOCH）。只认整数：写坏的字 / true 都不认，按 CORE_EPOCH 算。"""
    v = p.get("core_epoch", CORE_EPOCH)
    return v if isinstance(v, int) and not isinstance(v, bool) else CORE_EPOCH


def _save_device_hardware(app, node_id: str, raw) -> dict | None:
    """设备登记带的可选 hardware：校验后按 node_id 持久化；没有有效字段就不写、保留上次值。"""
    hw = runtime_capabilities.normalize_hardware(raw)
    if hw is None or not isinstance(node_id, str) or not node_id:
        return None
    try:
        # 沿用 U25 已登记的键值前缀（rendering: / data_sources: 同属设备能力），本模块与属主同单元。
        app.db.kv_set(f"rendering:{node_id}:hardware", json.dumps(hw, ensure_ascii=False))
    except (AttributeError, OSError, TypeError, ValueError):
        log.warning("设备硬件落库失败 node=%s", node_id)
    return hw


def _load_device_hardware(app, node_id: str) -> dict | None:
    if not isinstance(node_id, str) or not node_id:
        return None
    db = getattr(app, "db", None)
    if db is None:
        return None
    try:
        raw = db.kv_get(f"rendering:{node_id}:hardware")
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    if not raw:
        return None
    try:
        return runtime_capabilities.normalize_hardware(json.loads(raw))
    except (TypeError, ValueError):
        return None


def _delete_device_hardware(app, node_id: str) -> None:
    if not isinstance(node_id, str) or not node_id:
        return
    db = getattr(app, "db", None)
    if db is None:
        return
    try:
        db.kv_del(f"rendering:{node_id}:hardware")
    except (AttributeError, OSError, TypeError, ValueError):
        pass


def _self_node(claimed: str, conn, *, field: str = "node_id", bind: bool = False) -> str:
    """这次报文要操作的「自身节点」：缺省用认证主体；显式写了别的 ID 就在任何 KV / 节点 / 发送通道写入之前拒绝。
    报文不能给连接增加新的身份——conn.node_ids 只是运行态的发送能力记录，不是写权。
    bind=True（node.register 家族）：允许第一次把「本连接要登记的那个 ID」写进运行态记录。
    进程内调用（conn=None）沿用报文里的 ID；没有认证层的连接替身（进程内构造、测试夹具）沿用它的 node_ids。"""
    claimed = str(claimed or "")
    if conn is None:
        if not claimed:
            raise RpcError("bad_request", f"需要 {field}")
        return claimed
    subject = trust.subject_of(conn)
    if not subject:  # 连接替身没有认证主体这一层（真实连接一定带 who）：沿用它的 node_ids
        ids = set(getattr(conn, "node_ids", ()) or ())
        if claimed:
            if bind or claimed in ids:
                return claimed
            raise RpcError("forbidden", "只能声明自己这台设备")
        if len(ids) == 1:
            return next(iter(ids))
        raise RpcError("bad_request", f"需要 {field}")
    if claimed and claimed != subject:
        raise RpcError("forbidden", "只能声明自己这台设备")
    return subject


def _platform(p: dict, conn) -> str:
    """参与身份判定的平台取认证结果，报文里的 platform 只在进程内调用时用。"""
    if conn is not None:
        return str(conn.platform or "")
    return str(p.get("platform") or "")


def _reachability(app, roster: list[dict]) -> dict:
    """devices.pairing.create 回包里的三条线路（P0-4）：局域网（含 tailnet）/ 公网 / 中继各自的地址与真实连通状态，
    端上据此显示「同 Wi-Fi 可直连」或「跨网连接已就绪」，不再拿一张不可达的码骗人、也不再靠 loopback_only 猜。
    relay.state 取 disabled（没连中继）/ connecting（名册里有中继、链路还没握上）/ connected / error（连过但出错：error 里是错误码）。"""
    lan = [r["url"] for r in roster if r.get("kind") in ("lan", "tailscale")]
    public = [r["url"] for r in roster if r.get("kind") == "public"]
    relay_url = next((r["url"] for r in roster if r.get("kind") == "relay"), "")
    status: dict = {}
    relay = getattr(app, "self_relay", None)
    if relay_url and relay is not None:
        with best_effort("通道状态读不出来只影响 reachability 这一栏的说明，不影响已签发的链接", log):
            status = relay.status() or {}
    connected = bool(relay_url and status.get("connected"))
    error = str(status.get("error") or "") if relay_url else ""
    state = "disabled" if not relay_url else ("connected" if connected else ("error" if error else "connecting"))
    return {"lan": lan, "public": public,
            "relay": {"url": relay_url, "connected": connected, "state": state, "error": error}}


NO_REACHABLE_MSG = ("这台 Familiar 现在没有别的设备能连上的入口：手机和电脑要连同一张 Wi-Fi（局域网直连），"
                    "或在设备页打开「在外面也能连回电脑」，然后重新生成")
RELAY_WAIT_S = 3.0  # 名册里只剩中继时，签发前最多等它握手这么久（与回给端上的 retry_after_s 对齐：别让用户点「重试」时链路其实还没握上）
RELAY_POLL_S = 0.1  # 等的时候多久看一次 relay.status


async def _await_relay(app, wait_s: float = RELAY_WAIT_S) -> dict:
    """中继链路的握手最多等 wait_s 秒：握上就立刻返回，超时把最后一次状态交回去由调用方判。
    只在名册里确实有中继条目、且 App 有 self_relay 时调用（没有中继对象时等多久都不会变）。"""
    relay = getattr(app, "self_relay", None)
    if relay is None:
        return {}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, wait_s)
    status: dict = {}
    while True:
        with best_effort("通道状态读不出来只影响这次等待，不影响后面的判定", log):
            status = relay.status() or {}
        if status.get("connected") or loop.time() >= deadline:
            return status
        await asyncio.sleep(min(RELAY_POLL_S, max(0.0, deadline - loop.time())))


def _pairing_roster(app) -> list[dict]:
    """一次 RPC 只读一次名册，取「默认那份 ∪ android 那份」的并集——roster(platform) 对 android 是默认那份的**超集**
    （公网明文入口只下发给 NOISE_ENTRY_PLATFORMS，是追加在末尾的），所以读 android 这一份就同时满足两件事：
    ① 公网明文入口（http://公网IP:端口，仅 android 认可）进得了配对名册；② 整个 RPC 只读一次。
    只读一次是硬要求：换 Wi-Fi 的那一瞬间名册会在两次读之间变，link / web_link / reachability 各自读到不同的名册，
    就会拼出「名册里有局域网、链接里没有」的废码。"""
    return app.auth.pairing_roster("android")


def routes(app, bg, gw) -> "list[Route]":
    # ---------- 节点 / 设备 / 状态 ----------
    async def node_register(p: dict, conn) -> dict:
        node_id = _self_node(p.get("node_id"), conn, bind=True)
        cmds = p.get("commands") or []
        if not isinstance(cmds, list):
            raise RpcError("bad_request", "commands 必须是数组")
        perms = p.get("permissions")
        if perms is not None:
            if not isinstance(perms, dict) or any(not isinstance(k, str) or v not in PERMISSION_STATES for k, v in perms.items()):
                raise RpcError("bad_request", f"permissions 必须是 {{项: {'/'.join(PERMISSION_STATES)}}}")
        app.nodes.register(node_id, p.get("display_name") or "", _platform(p, conn), cmds, perms)
        if p.get("hardware") is not None:
            _save_device_hardware(app, node_id, p.get("hardware"))
        if conn is not None:
            if gw is not None and not conn.can_register_node(gw):
                return {}  # 保留已接收的登记写入，失效会话不能接管命令或触发重连恢复。
            conn.node_ids.add(node_id)  # 运行态：这条连接登记了哪个节点的发送能力；授权只认 trust.subject_of
            app.nodes.attach(node_id, conn.send)
        if p.get("state") in NODE_STATES:
            app.nodes.set_state(node_id, p["state"])
        # Core 重启后手机第一次连上来：接回还在跑的、结束没人认领的（on_node_registered 自己按 _SEEN_NODES 只认第一次）。
        # 判据是「这台手机在这个 Core 进程里报到了」，不是「它有没有报 state」——安卓的 node.register 不带 state，
        # 放在上面那个分支里等于安卓永远触发不了重启接回（A19-002）。
        from ..phone import phone_use

        phone_use.on_node_registered(app, node_id, cmds, core_epoch=_reported_epoch(p))
        return {}

    async def node_state(p: dict, conn) -> dict:
        """电脑报自己的状态：active / locked（锁屏）/ sleeping（要睡了）/ quitting（App 要退出了）。只认这条连接的认证主体"""
        st = p.get("state")
        if st not in NODE_STATES:
            raise RpcError("bad_request", f"state 只能是 {'/'.join(NODE_STATES)}")
        app.nodes.set_state(_self_node(p.get("node_id"), conn), st)
        return {}

    async def register_capabilities(p: dict, conn) -> dict:
        """Muse Android 的 client.register_capabilities → node.register：client_id→node_id，
        capabilities.device_commands{name: {description, required, optional, permission_required, timeout_ms, ...}} → commands[]。
        主体先解析：不是自己这台设备的话，data_sources / rendering 的 KV 与来源登记一个都不写（提前返回的分支也一样）。"""
        node_id = _self_node(p.get("client_id"), conn, field="client_id", bind=True)
        caps = p.get("capabilities") or {}
        platform = _platform(p, conn)
        if caps.get("data_sources"):  # 端报的数据源清单（device_data.py）：记一份，并登记成 ingest 源带上授权状态（C0-2）
            app.db.kv_set(f"data_sources:{node_id}", json.dumps(caps["data_sources"]))
            app.ingest_android.on_capabilities(node_id, caps["data_sources"], platform or None)
        rend = caps.get("rendering") or p.get("rendering")
        if isinstance(rend, dict):  # 端能渲染的卡（cards-widgets §2.6）：先只记录，按 client_id 存
            app.db.kv_set(f"rendering:{node_id}", json.dumps({k: list(rend.get(k) or []) for k in
                               ("supported_presentations", "supported_inline_presentations", "supported_text_entities")} | {"platform": platform or None}))
            if "device_commands" not in caps:  # web 只报渲染能力，不是设备节点
                return {}
        if "device_commands" not in caps and caps.get("data_sources"):  # iPhone 命令走 node.register，这里只报数据源：不重登命令
            return {}
        dc = caps.get("device_commands") or {}
        if isinstance(dc, list):
            dc = {c.get("name"): c for c in dc if isinstance(c, dict)}
        if not isinstance(dc, dict):
            raise RpcError("bad_request", "capabilities.device_commands 必须是对象")
        cmds = []
        for name, spec in dc.items():
            spec = spec if isinstance(spec, dict) else {}
            req, opt = list(spec.get("required") or []), list(spec.get("optional") or [])
            to = int(spec.get("timeout_ms") or 0) or (120000 if spec.get("permission_required") else 10000)  # Muse：0 由规则推导
            cmds.append({"name": name, "description": spec.get("description") or "", "timeout_ms": to,
                         "params_schema": {"type": "object", "properties": {k: {} for k in req + opt}, "required": req}})
        perms = p.get("permissions")
        if perms is None and isinstance(p.get("enabled_permissions"), list):  # Muse 格式：只列已开的项
            perms = {str(k): "granted" for k in p["enabled_permissions"]}
        return await node_register({"node_id": node_id, "display_name": p.get("display_name"), "platform": platform,
                                         "commands": cmds, "permissions": perms,
                                         "hardware": p.get("hardware")}, conn)

    async def invoke_result(p: dict, conn) -> dict:
        need(p, "invoke_id")
        owner = trust.subject_nodes(conn) if conn is not None else None  # 只认认证主体与发出 invoke 的目标比对
        if not app.nodes.resolve(p["invoke_id"], bool(p.get("ok")), p.get("result"), p.get("error"), owner=owner):
            raise RpcError("not_found", f"没有等待中的 invoke {p['invoke_id']}（可能已超时）")
        return {}

    async def invoke_progress(p: dict, conn) -> dict:
        """设备报一条 invoke 的阶段（phase=confirming：在等用户点确认框，不计时；running）和新输出（output，追加）。"""
        need(p, "invoke_id")
        owner = trust.subject_nodes(conn) if conn is not None else None
        phase = p.get("phase") if p.get("phase") in ("confirming", "running") else None
        if not app.nodes.progress(p["invoke_id"], str(p.get("output") or "")[:64_000] or None, phase, owner=owner):
            raise RpcError("not_found", f"没有等待中的 invoke {p['invoke_id']}（可能已超时）")
        return {}

    async def devices_list(p: dict, conn) -> dict:
        """设备页（A4:settings-devices §8.3）：只读 devices 表 + 在线连接；假节点、内部登录、已移除的不在表里或被过滤。"""
        from ..mesh.nodes import public_nodes_of

        online = gw.online_nodes() if gw else {}
        perms = {n["node_id"]: n.get("permissions") or {} for n in public_nodes_of(app.nodes)}
        latest = app_latest.latest(app.cfg.data_dir)
        device_rows = await jobs_bg.current().thread(app.auth.devices, kind="control_read", name="devices.list")
        hardware_by_device = {d["node_id"]: _load_device_hardware(app, d["node_id"]) for d in device_rows}
        overview = runtime_capabilities.device_task_overview(
            app,
            device_ids=[d["node_id"] for d in device_rows],
            online={d["node_id"]: d["node_id"] in online for d in device_rows},
            hardware=hardware_by_device,
        )
        out = []
        for d in device_rows:
            nid = d["node_id"]
            last = max(d["last_seen_at"] or 0, online.get(nid, 0)) or None
            behind, latest_version = app_latest.behind(d.get("build"), d["platform"], latest)
            activity = overview["devices"].get(nid) or {}
            out.append({"node_id": nid, "name": d["name"], "device_family": d["device_family"] or "computer", "platform": d["platform"],
                        "online": nid in online, "last_seen_at": ms(last) if last else None, "permissions": perms.get(nid, {}),
                        # 端上报的原值；端没报（老记录是 NULL，新记录是 "unknown"）一律显式给 unknown，界面不显示成「没有这一项」
                        "build": d.get("build") or UNKNOWN_BUILD, "route": d.get("route") or None, "seen_route": d.get("seen_route") or None,
                        "connected_at": ms(d["connected_at"]) if d.get("connected_at") else None,
                        "behind": behind, "latest_version": latest_version,
                        "approved": approval_of(app, d),
                        "hardware": activity.get("hardware"),
                        "agents": activity.get("agents") or [],
                        "running_tasks_count": int(activity.get("running_tasks_count") or 0),
                        "queued_tasks_count": int(activity.get("queued_tasks_count") or 0),
                        "active_tasks": activity.get("active_tasks") or []})
        return {
            "this_node_id": conn.who.get("node_id") if conn is not None else None,
            "devices": out,
            "host": overview["host"],
            "unassigned_tasks": overview["unassigned_tasks"],
            "orchestration_unlimited": overview["orchestration_unlimited"],
        }

    async def devices_rename(p: dict, conn) -> dict:
        need(p, "node_id")
        name = str(p.get("name") or "").strip()
        if not 1 <= len(name) <= 40:
            raise RpcError("bad_request", "name 去掉首尾空白后要 1-40 字")
        d = app.auth.device(p["node_id"])
        who = conn.who if conn is not None else {}
        if not d and who.get("node_id") == p["node_id"] and trust.allows(who, "owner_device"):
            # 界面合成的本设备行（§3.4，设备表里还没有这台）：按调用连接的身份补登记，保证总能改本机名字
            app.auth.upsert_device(p["node_id"], who["platform"], who.get("display_name") if who.get("display_name") != p["node_id"] else "")
            d = app.auth.device(p["node_id"])
        if not d or d["removed_at"]:
            raise RpcError("not_found", "没有这台设备")
        app.auth.rename_device(p["node_id"], name)
        app.bus.emit(DEVICES_UPDATED, {"change": "renamed", "node_id": p["node_id"]})
        return {}

    async def devices_pairing_create(p: dict, conn) -> dict:
        who = conn.who if conn is not None else {}
        node_id = str(who.get("node_id") or "")
        device = app.auth.device(node_id)
        trust.require(who, "owner_device", msg="只有已登录的设备能生成加入码")
        if not device or device["removed_at"]:
            raise RpcError("forbidden", "只有已登录的设备能生成加入码")
        ttl = p.get("ttl_s", PAIRING_TTL_S)
        if not isinstance(ttl, int) or isinstance(ttl, bool) or not 60 <= ttl <= PAIRING_TTL_MAX_S:
            raise RpcError("bad_request", f"ttl_s 取 60–{PAIRING_TTL_MAX_S} 秒")
        # 可选键 share_code（跨端契约 CONTRACT-1plusn §3.1）：把朋友的算力链接码一起编进载荷的 s，
        # 端上配对成功后直接挂载算力，全流程不再手贴第二条链接。不传 / 空串 = 载荷与今天逐字节相同（老端照旧能读）。
        # 取值口径与 CLI 同一份（identity.auth.share_code_of）：**键没给**才算没给；键给了但不是字符串（含 null / false /
        # 0 / [] / {}）一律 bad_request —— 不能 `x or ""` 把它们悄悄吞成空串，否则坏请求照样签发、白占一个待用名额。
        try:
            share_code = share_code_of(p.get("share_code", ABSENT))
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None
        # 这个链接是给别的设备用的（手机扫 / 电脑粘贴）：名册和链接都按 remote=True 生成，有非回环入口时绝不把 127.0.0.1 塞进去——
        # 别的设备按回环地址连只会连到它自己那台机器上的 Familiar（或什么都不通），配对必失败（P1-3）。
        # 纯回环核（只监听 127.0.0.1、没配局域网 / 公网 / 中继）是唯一例外：名册里本来就只剩回环那一条，
        # 由 auth.pairing_roster 交回来（端和 Core 在同一台电脑上就照它连），这里照签，不再回 no_reachable_entry。
        # 名册只读一次（_pairing_roster 的说明）：link / web_link / reachability 全部从这一份快照派生。
        snapshot = _pairing_roster(app)
        if app.access.mode() == "lan":
            # 「只局域网」时公网入口 / 中继进来的连接一律 403 lan_only（access 契约）：把它们从配对名册里剔掉再判空，
            # 否则会签出一张扫码后必被拒的废码。
            snapshot = [r for r in snapshot if r.get("kind") in ("lan", "tailscale")]
        # 名册里一条别的设备能连上的入口都没有（只剩没连上的中继 / 局域网还没探测到且名册里还有中继）：
        # 先判再签发，不吐一张必连不上的「废码」、也不白占 5 个待用名额里的一个（P0-4）。
        if not snapshot:
            raise RpcError("no_reachable_entry", NO_REACHABLE_MSG)
        reachable = _reachability(app, snapshot)
        # local：纯回环核的那一条（见 auth.pairing_roster）。它不是中继，不该落到下面「等中继握上」那一支里去等一个不存在的东西。
        if not any(r.get("kind") in ("lan", "tailscale", "public", "local") for r in snapshot):
            # 名册里只剩中继：链路还没握上就签，签出来的是一条「只有中继」的码，手机扫了连不上。
            # 先等它（最多 RELAY_WAIT_S）——中继刚启动、刚换网时这一等通常就够了。
            if getattr(app, "self_relay", None) is not None:
                await _await_relay(app)
                reachable = _reachability(app, snapshot)
            # 名册里到了这一支就只剩中继条目（回环那条要么已被剔掉、要么是纯回环核那一支不走到这），所以 relay.state 只会是
            # connected / connecting / error 三者之一。三种状态说三句话，别把「出了错」也说成「正在连接」：
            #   connecting → 还在握手中，几秒后自己就好 → relay_connecting + retry_after_s，端上按它重试；
            #   error      → 连过但出错（status 里带着错误码），重试一万次也不会自己好 → relay_unavailable，
            #                让用户去设备页把「在外面也能连回电脑」打开 / 修好（换中继、重新 enable）再来。
            state = reachable["relay"]["state"]
            if state == "connecting":
                raise RpcError("relay_connecting", "正在连接远程通道，几秒后重试：这条加入码要走远程通道才连得回来", retry_after_s=3)
            if state == "error":
                detail = str(reachable["relay"].get("error") or "")
                raise RpcError("relay_unavailable",
                               "远程通道出错" + (f"（{detail}）" if detail else "") +
                               "：这条加入码要走远程通道才连得回来。去设备页打开或修复「在外面也能连回电脑」，"
                               "再重新生成加入码")
            if state != "connected":  # 理论上到不了（这一支里名册只剩中继，state 只会是上面三种）：真出现了就不签发
                raise RpcError("no_reachable_entry", NO_REACHABLE_MSG)
        try:
            pairing = app.auth.create_pairing(node_id, ttl_s=ttl)
        except AuthError as e:
            raise RpcError(e.code, str(e)) from None
        # 链接与网页链接都从同一份快照派生（快照为空时上面已经回了 no_reachable_entry，不会签发）
        link = app.auth.pairing_link_for_device(pairing["token"], roster=snapshot, share_code=share_code)
        payload, _ = join_payload(app.auth, pairing["token"], True, roster=snapshot, share_code=share_code)
        web_link = join_web_link(payload, snapshot)  # 未截断的快照里挑 https 公网入口：H5 直接打开
        return {**pairing, "roster": snapshot, "core_pub": app.keys.pub_b64,
                "host_id": app.keys.host_id, "link": link,
                # 通用链接：手机扫码不装 App 也能用（H5 擦 hash → Noise 兑换 → /v1/auth/device 种 Cookie）；没有 https 公网入口时为空串
                "web_link": web_link,
                # 三条线路各自的真实可用状况（P0-4）：端上据此显示「同 Wi-Fi 可直连 / 跨网连接已就绪」，不再拿一张不可达的码骗人
                "reachability": reachable,
                # 纯本机核（只监听回环、没开中继 / 没配局域网）：名册里只有回环那一条（FIX-BUILD-META 起照签、链接里 r 是这一条）。
                # 老端只认「名册为空 = 没有入口」，这个字段留给它们做同样的判断（只在成立时出现；旧端不看、行为不变）
                **({"loopback_only": True} if all(r.get("kind") == "local" for r in snapshot) else {})}

    async def devices_remove(p: dict, conn) -> dict:
        """吊销该 node_id 全部令牌、关它的连接（4401 device_removed）、让等待中的 invoke 失败、删 nodes 行、记 removed_at。重复移除幂等。"""
        trust.require(trust.who_of(conn), "owner_device", msg="只有已登录的设备能移除设备")
        need(p, "node_id")
        nid = p["node_id"]
        d = app.auth.device(nid)
        if not d and not app.auth.has_tokens(nid):
            raise RpcError("not_found", "没有这台设备")
        if d and d["removed_at"] and not app.auth.has_live_tokens(nid):
            return {}  # 重复移除幂等；设备行虽已标记移除但又有了有效令牌（internal 登录不走 rejoin）时照常再吊销一遍
        actor = str(conn.who.get("node_id") or "") if conn is not None else ""
        app.auth.event("device_removed", node_id=nid, name=app.auth._device_label(nid), platform=(d or {}).get("platform") or "", by=actor, actor=actor, notify=False)
        app.auth.remove_device(nid)
        app.nodes.detach(nid)
        _delete_device_hardware(app, nid)
        if getattr(app, "apns", None) is not None:  # 移除的 iPhone 不再收推送
            app.apns.unregister(nid)
        if gw:
            # 删的是自己这条连接：先让 res 发出去再关（同 network_set），否则调用方只收到 error+4401、等不到回复
            own = conn is not None and (conn.who.get("node_id") == nid or nid in conn.node_ids)
            await gw.close_node(nid, except_conn=conn if own else None)
            if own:
                asyncio.get_running_loop().call_later(0.1, lambda: bg(gw.close_removed(conn)))
        app.bus.emit(DEVICES_UPDATED, {"change": "removed", "node_id": nid})
        return {}

    async def auth_url_ticket(p: dict, conn) -> dict:
        """一次性 URL 票据（B8）：<img src> / <a download> / 壳 file.open 这类只能在地址里带凭据的读取用。
        票绑这台设备与这条路径，60 秒内一次性；地址里不再出现长期 access_token。"""
        need(p, "path")
        return trust.issue_url_ticket(
            app,
            trust.who_of(conn) or {},
            str(getattr(conn, "token_hash", "") or ""),
            str(p["path"]),
        )

    return [
        Route("node.register", node_register, owner="U25-entry-shell", kind="write"),
        Route("auth.url_ticket", auth_url_ticket, owner="U25-entry-shell", kind="read"),
        Route("node.state", node_state, owner="U25-entry-shell", kind="write"),
        Route("client.register_capabilities", register_capabilities, owner="U25-entry-shell", kind="write"),
        Route("client.invoke.result", invoke_result, owner="U25-entry-shell", kind="write"),
        Route("client.invoke.progress", invoke_progress, owner="U25-entry-shell", kind="write"),
        Route("devices.list", devices_list, owner="U25-entry-shell", kind="read"),
        Route("devices.rename", devices_rename, owner="U25-entry-shell", kind="write"),
        Route("devices.remove", devices_remove, owner="U25-entry-shell", kind="write"),
        Route("devices.pairing.create", devices_pairing_create, owner="U25-entry-shell", kind="write"),
    ]
