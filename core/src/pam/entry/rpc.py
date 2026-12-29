# 网关方法表（proto/CONTRACT.md「方法」）：每个方法 async (params, conn) -> result；内容走事件（chat.stream 等后台跑）。
# 时间字段一律 epoch 毫秒（与事件 ts_ms 一致）。错误抛 RpcError(code, message)；KeyError -> not_found，ValueError -> bad_request，
# TypeError 认出参数（或带中文原话）-> bad_request，认不出的按代码 bug 交给网关的 internal 出口（G08-F5，原文只进日志）。
# 参数契约（未知键 / 类型 / 分页钳制 / 鉴权）只在 call_text 一处执行，处理函数里不再各自 int()/比对键集。
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import uuid
from collections import OrderedDict
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from .. import edition
from ..base import limits
from ..conf import group_variant
from ..identity import trust
from ..turn import fact_targets
from ..base.route_params import PARAMS
from ..base.rpc_base import Field, Route, RouteTable, RpcError, Schema, caller_tag, conn_tag, param_guess

if TYPE_CHECKING:
    from ..app import App
    from .gateway_conn import Conn

log = logging.getLogger("pam.rpc")


def _has_cjk(text: str) -> bool:
    """处理函数故意写给用户的中文原话（含中文字符才算）。"""
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def internal_failure(app: Any, method: str, conn: "Conn | None", params: Any) -> dict:
    """接口内部出错时回给端的 error 对象（在 except 里调，网关是唯一调用处）：code 固定 internal，message 是跟 Core 语言的一句人话，ref 是日志里对得上的 8 位短编号；
    异常类名和原文只进日志（带堆栈），绝不回给端。"""
    from ..base import locale as i18n

    ref = uuid.uuid4().hex[:8]
    log.exception("rpc %s [ref=%s] %s", method, ref, caller_tag(conn, params))
    return {"code": "internal", "message": i18n.t("rpc.internal", i18n.effective(app)), "ref": ref}


# 域模块名单（登记顺序）：(模块名, 额外参数)；"" = routes(app)，"bg" = routes(app, bg)，"gw" = routes(app, gateway)，"bg,gw" = routes(app, bg, gateway)，
# "rpc" = routes(app, rpc)（要经 rpc.route(名).fn 直调别的域的处理函数：群聊、清空对话、简报），"bg,rpc" = routes(app, bg, rpc)（聊天：把 rpc 交给冻结队列 / 混合模式）
DOMAINS: tuple[tuple[str, str], ...] = (
    ("entry.status_rpc", "gw"), ("entry.chat_rpc", "bg,rpc"), ("entry.runs_rpc", ""), ("entry.runtime_rpc", ""), ("model.llm_kinds", ""), ("mem.diary", ""), ("chat.persona", ""), ("entry.nodes_rpc", "bg,gw"), ("entry.network_rpc", "gw"),
    ("entry.feed_rpc", ""), ("entry.ideas_rpc", "bg"), ("entry.artifacts_rpc", ""), ("ingest.uploads", ""), ("entry.goals_rpc", "bg"), ("entry.tasks_rpc", "bg"), ("entry.approvals_rpc", ""), ("entry.modules_rpc", ""),
    ("identity.auth_session", ""), ("feeds.inspiration_rpc", "bg"), ("browser.rpc", ""), ("works.projects", ""), ("entry.muse_rpc", "bg"), ("voice.rpc", ""),
    ("base.design", ""), ("conf.hotcfg", ""), ("conf.edition", ""), ("chat.soul", ""), ("chat.avatar", ""), ("initiative.proactive_settings", ""), ("initiative.push", ""), ("chat.output_prefs", ""), ("turn.reply_prefs", ""), ("chat.nav_bar", ""), ("chat.settings_rows", ""),
    ("initiative.apns", ""), ("initiative.proactive_work", ""), ("initiative.proactive_exits", ""), ("initiative.proactive_deliver", ""), ("mem.memory_files", ""), ("datalife.uninstall", ""),
    ("chat.naming", ""), ("onboarding.rpc", ""), ("feeds.feed_stream", ""), ("chat.search", ""), ("chat.sessions", ""), ("datalife.data_controls", ""), ("datalife.selfupdate", ""), ("chat.persona_changes", ""), ("comm", ""), ("bots", ""),
    ("groups", "rpc"), ("workflows.rpc", ""), ("model.model_sources", ""), ("compute_share.free_compute", ""), ("store.ledger", ""), ("compute_share", ""), ("model.share_relay", ""), ("ingest.device_data", ""),
    ("datalife.device_purge", ""), ("agent_ingest", ""), ("phone.llm_proxy", ""), ("phone.phone_use", ""), ("phone.phone_vision", ""), ("ingest.rpc", "bg"), ("ingest.source_health", ""),
    ("chat.chat_clear", "rpc"), ("turn.brief", "rpc"), ("chat.first_screen", "bg"), ("datalife.install_hint", ""), ("base.location", ""), ("initiative.im_patrol", ""), ("ingest.screen", ""), ("hybrid", ""),
    # 年度报告（U28，契约 §10）：三条 annual_report.* 方法，自己在 pam/annual_report/rpc.py 里编排扫盘 → 叙事 → 渲染 → 产物
    ("annual_report.rpc", ""),
    # Familiar Group 五个域模块（群组计划 §3.4）：各自的 routes(app) 里先判 app.modules.enabled(id)，关着就不登记；
    # 登记在这里 = 打开模块后方法可用，关掉后由框架的 owns.rpc 拦截回 module_disabled（数据原样保留）。
    ("team.rpc", ""), ("project.rpc", ""), ("iteration.rpc", ""), ("review.rpc", ""), ("share_sync.rpc", ""),
    ("entry.agent_workers", ""),
)
WRAPPED_DOMAINS = ("bots", "groups")


def domains() -> tuple[tuple[str, str], ...]:
    """本进程要登记的全部 RPC 域 = DOMAINS +（enterprise 时的 edition.enterprise_rpc_domains()）。

    WP-01 的硬门控就在这一处：standard 下这里直接返回 DOMAINS，既不问也不 import 任何 pam.enterprise.*，
    所以 admin.* 一个方法都不会被登记，调用时走「没有方法」那条路回 unknown_method（不是 denied / 403：
    403 等于承认这个方法存在）。enterprise 下先 load_enterprise()（幂等，标准版回来是空），再拼企业版域。"""
    # Group 构建变体（PAM_GROUP=0，conf/group_variant.py）的硬门控也在这一处：整组 5 个域一个都不登记，
    # 它们拥有的方法（team.* / member.* / projects.* / iterations.* / reviews.* / shares.* / sync.* …）走
    # 「没有方法」那条路回 unknown_method —— 与上面 standard 版 enterprise 的 404 / unknown 口径一致，不是 module_disabled。
    off = frozenset(group_variant.closed_modules())
    own = DOMAINS if not off else tuple((name, extra) for name, extra in DOMAINS if name.split(".", 1)[0] not in off)
    if not edition.is_enterprise():
        return own
    edition.load_enterprise()
    return (*own, *edition.enterprise_rpc_domains())

# ---------- 声明式参数契约（C6-01 / C6-02 / C6-10） ----------
# 底表 = base/route_params.PARAMS（从 proto/methods.json 生成，422 个方法一个不漏）：每个方法按它声明的参数键生成
# Schema（严格：多一个键就 bad_request；类型不声明就只做基本 JSON 通过，值原样交给处理函数）。
# 域模块可以在自己的 Route(params_schema=...) 上覆盖底表（加类型 / enum / 分页钳制 / auth_policy）——覆盖优先，底表只兜底。
HISTORY_LIMIT_MAX = 500  # chat.history 一页最多多少条（与 chat_rpc 的同一个数）
REPLAY_MAX = 1024  # 幂等重放表最多记多少条（FIFO 挤掉最旧的）


# 底表漏收、但客户端真的会发的键：静态扫处理函数时按 `run.items()` / **kwargs 整组透传的那些读不出来（这类键在 methods.json 里没有），
# 又不能就这么放行未知键——所以在这里按方法名逐个补，补之前必须能指出是哪个处理函数真的收它。
EXTRA_KEYS: dict[str, tuple[str, ...]] = {
    # 首屏示例点进来的那一条：turn_queue.py:443 从排队的 run 列整组透传（`for k, v in run.items()`），静态扫不到
    "chat.stream": ("first_screen_id", "runtime"),  # runtime：端上带的选择（本机/云），chat_rpc 不读但历史上一直允许
    # bots.list 的处理函数写成 wrap(lambda p: …)（bots/__init__.py:302）：导出器看不进 lambda，methods.json 里 params 是空的，
    # 但群聊自己就会发 include_archived（groups/__init__.py:133）。
    "bots.list": ("include_archived",),
}


# 严格名单：这些方法「未知键一律拒」（拼错的参数不许静默落成别的语义）。其余方法用宽松档——proto 的 params 列表不全，
# 拿它当白名单会误拒内部合法调用（phones/approvals 的 action 之类），所以宽松档只校已知键、未知键原样放过。
# 名字进这张表 = 有意的严格承诺；加名字之前先确认端上 / 内部调用不会带表外的键。
STRICT_METHODS: frozenset[str] = frozenset({
    "chat.stream",    # C6-01 的原始反例：sessionid 少一个下划线必须拒，不然消息静默落主聊天
    "chat.history",   # 游标 / 分页 / cleared 只有这几个键（另有显式 Schema 覆盖：类型 + 分页钳制）
    "approvals.list",  # 读权限不宽于决定权限（脱敏 / 权限对齐仍归块 2），参数键必须先收口
    "runs.stop",      # 停止是写操作：kind / key / job_id / queued 之外的键一律拒
    "runs.reorder",
})


def contract_table() -> dict[str, Schema]:
    """全路由契约：底表（proto/methods.json 的 params 键集，SSOT）+ EXTRA_KEYS 的补漏 + 本文件里显式覆盖的那几条。
    strict 只在 STRICT_METHODS 里打开；其余方法宽松（已知键照校、未知键忽略），避免拿不全的 proto 列表当白名单误拒正常调用。
    params 为 None 的方法（静态扫不全，多为混合模式 tools.* / sessions.*）不生成契约（连宽松档也不生成）。"""
    gen = {name: Schema(fields={k: Field("json") for k in (*keys, *EXTRA_KEYS.get(name, ()))}, strict=name in STRICT_METHODS)
           for name, keys in PARAMS.items() if keys is not None}
    gen.update({  # 显式覆盖：类型 / 分页钳制 / enum 都比「键名对了就行」更严
        # 会话历史：session_id 可省（主聊天）/ 显式 null，before 是上一页最早一条的 message_id，limit 钳到 [1, 500]，
        # cleared 只看分界点之前的（chat_clear）。未知键（sessionid、befor…）在底表那一层就拒，不再静默落主聊天。
        "chat.history": Schema(fields={"session_id": Field("str", nullable=True), "before": Field("str"),
                                      "limit": Field("int"), "cleared": Field("bool")},
                               page="limit", page_max=HISTORY_LIMIT_MAX, page_default=50),
        # 审批列表（C6-10）：负数在 SQLite 里是「不限」，端上只想看一页却把整库拉进内存并压进单帧。
        # 这里先把 limit 钳到 [1, 200]；payload 脱敏与「读权限不宽于决定权限」仍归块 2（entry/approvals_rpc.py）。
        "approvals.list": Schema(fields={"session_id": Field("str"), "limit": Field("int")},
                                 page="limit", page_max=200, page_default=50),
    })
    return gen


SCHEMAS: dict[str, Schema] = contract_table()


class Rpc:
    def __init__(self, app: "App", background: Callable[[Awaitable], Any], gateway=None):
        self.app = app
        self.bg = background  # 后台任务登记（网关负责保存引用与记录异常）
        self.gw = gateway
        self._method_running: dict[str, int] = {}  # 每个方法此刻在跑几个（Route.max_inflight 据此判）
        self._replay: "OrderedDict[tuple, tuple]" = OrderedDict()  # 幂等键（Route.idempotent_on）→ 上一次成功的结果，有界
        self._table = RouteTable()
        import importlib

        for name, extra in domains():  # 域模块名单（含企业版域，仅 enterprise）：重名在这里直接报错；顺序即登记顺序
            mod = importlib.import_module(f"pam.{name}")
            self.register(mod.routes(app, *{"": (), "bg": (background,), "gw": (gateway,), "bg,gw": (background, gateway), "bg,rpc": (background, self), "rpc": (self,)}[extra]))
        for name in WRAPPED_DOMAINS:  # 覆盖链：在全部方法登记完之后按顺序号套（rpc_base 里有顺序表）
            for w in importlib.import_module(f"pam.{name}").wraps(app):
                self.wrap(w.name, w.mw, owner=w.owner, order=w.order)

    # ---------- 方法表（只读查询口；登记只在构造时） ----------
    def register(self, routes: "list[Route]") -> None:
        self._table.register([r if r.params_schema is not None or r.name not in SCHEMAS else replace(r, params_schema=SCHEMAS[r.name]) for r in routes])

    def wrap(self, name: str, mw, *, owner: str, order: int) -> None:
        self._table.wrap(name, mw, owner=owner, order=order)

    def has(self, name: str) -> bool:
        return self._table.has(name)

    def route(self, name: str) -> "Route | None":
        return self._table.route(name)

    def routes(self) -> "list[Route]":
        return self._table.routes()

    def route_names(self) -> list[str]:
        return self._table.names()

    def handler(self, name: str):
        """最终调用的处理函数（套完所有覆盖层）；没有这个方法返回 None。"""
        return self._table.handler(name)

    def export_table(self) -> dict:
        """接口表导出用：方法名 -> (Route, 套在外面的覆盖层函数，里 → 外)。"""
        return {r.name: (r, tuple(mw for _, _, mw in self._table.wrapped(r.name))) for r in self._table.routes()}

    def chain(self, name: str) -> list[str]:
        return self._table.chain(name)

    def contract_gaps(self) -> dict:
        """契约还空着的路由（交接清单）：params_schema 为空 = proto/methods.json 里 params 是 null（静态扫不全，多为混合模式方法）
        或这个方法还没进 methods.json；auth_policy 为空 = 这条路由没声明能力要求（读写归属由各自的块定）。
        块 6 用 methods.json 底表覆盖了 406/422 个方法的键集校验，剩下的名字就是还欠契约的清单。"""
        rows = self._table.routes()
        return {"params_schema": sorted(r.name for r in rows if r.params_schema is None),
                "auth_policy": sorted(r.name for r in rows if not r.auth_policy)}

    async def call(self, method: str, params: dict, conn: "Conn | None" = None) -> Any:
        return (await self.call_text(method, params, conn))[0]

    def _bind(self, route: "Route | None", params: Any, conn: "Conn | None") -> dict:
        """参数契约的唯一执行口（call_text 在进处理函数之前调）：先鉴权，再按声明的 schema 归一参数。
        分页钳制也在这里（Schema.page），所以处理函数拿到的 limit 一定在 [1, page_max] 里。"""
        p: Any = params if params is not None else {}
        if not isinstance(p, dict):
            raise RpcError("bad_request", "参数要写成对象（{…}）")
        if route is not None and route.auth_policy:
            trust.require(trust.who_of(conn), route.auth_policy)
        schema = route.params_schema if route is not None else None
        # 只扩展这一次诊断请求，不修改公共契约或其他 Rpc 实例的白名单。
        if (schema is not None and route is not None and route.name == "chat.stream"
                and fact_targets.KEY in p and fact_targets.enabled()):
            schema = replace(schema, fields={**schema.fields, fact_targets.KEY: Field("json")})
        return schema.apply(p) if schema is not None else p

    async def call_text(self, method: str, params: dict, conn: "Conn | None" = None) -> "tuple[Any, str | None]":
        """call 的完整形态：回 (结果, 结果序列化后的文本)。方法有回包体积上限时，量体积要序列化一次，文本一并交出去，网关直接拼进回包帧、不再序列化第二遍；没量过时第二项是 None。
        参数契约（未知键 / 类型 / 分页 / auth_policy）在进处理函数之前统一执行，所有路由走同一条路。"""
        from ..hybrid.identity import CORE_METHODS
        from ..hybrid.remote import RemoteError
        from ..base.diskspace import DiskLow
        if conn is not None and trust.allows(trust.who_of(conn), "core_peer") and method not in CORE_METHODS:
            raise RpcError("denied", "Familiar 身份不可调用此方法")
        # 连接控制消息只作用于发送方的 WS，不进入可转发、可重放的业务方法表。
        if method == "client.cancel":
            rid = params.get("id") if isinstance(params, dict) else None
            if type(rid) not in (str, int) or rid == "":
                raise RpcError("bad_request", param="id")
            return {"ok": True, "cancelled": conn is not None and conn.cancel_rpc(rid)}, None
        fn = self._table.handler(method)
        if not fn:
            raise RpcError("unknown_method", f"没有方法 {method}")
        if off := self.app.modules.rpc_ok(method):  # 关着的模块：方法不可用，数据原样保留（docs/design/modules.md）
            raise RpcError("module_disabled", f"功能模块 {off} 已关闭")
        route = self._table.route(method)
        params = self._bind(route, params, conn)
        replay = self._replay_key(method, route, params)
        if replay is not None:
            hit = self._replay.get(replay)
            if hit is not None:  # 同一件、同样的参数再来一次：回上一次的结果（幂等，见 Route.idempotent_on）
                log.info("rpc %s 幂等重放 %s %s", method, replay[1:], conn_tag(conn))
                return hit[0], hit[1]
        try:
            out = await self._limited(route, fn, params, conn)
        except RpcError:
            raise
        except RemoteError as e:
            raise RpcError(e.code, str(e)) from e
        except DiskLow as e:
            raise RpcError(e.code, str(e)) from e
        except KeyError as e:
            raise RpcError("not_found", self._public("not_found", str(e.args[0] if e.args else e), method, e)) from e
        except sqlite3.OperationalError as e:
            # 磁盘只读 / 文件损坏这类是环境问题，不是参数错：仍按 internal 报（带原因），端上提示「Core 内部错误」
            raise RpcError("internal", self._public("internal", f"{type(e).__name__}: {e}", method, e)) from e
        except (ValueError, TypeError, OverflowError, sqlite3.IntegrityError, sqlite3.ProgrammingError) as e:
            # C6-02：参数写错（int({})、10**19 撑爆列、拿对象当游标绑进 SQL）必须回 bad_request，不能炸成 internal + 8 位编号。
            # sqlite3.Error 覆盖 IntegrityError / ProgrammingError / OperationalError 这些子类（只列 ProgrammingError 会漏 IntegrityError）。
            # 「哪个参数」从堆栈里认出来（param_guess），端上据此高亮；代码自己的 bug 仍带堆栈进日志，只是不再冒充内部故障。
            param = param_guess(e, params)
            # G08-F5：认不出是哪个参数的 TypeError、原文里也没有中文原话——这是处理函数自己的 bug（None 当 dict 用、1 + "a"），
            # 不是「你的请求不对」：照旧放给网关的 internal 出口（留堆栈、回编号），端上同样看不到异常原文。
            # 认得出参数（端把某个键传成了对象 / 类型不对）就按 C6-02 回 bad_request + 参数名，两边的口径并存。
            if isinstance(e, TypeError) and not param and not _has_cjk(str(e)):
                # C6-02 / G08-F5 的共同口径：认不出参数的 TypeError 也回 bad_request，但只给中文泛化说明，
                # 不把 "NoneType + int" 这类原文透给用户（原文只进日志）。
                log.info("rpc %s -> bad_request：TypeError 认不出是哪个参数：%s", method, str(e)[:300])
                raise RpcError("bad_request", "参数不对：请求里的某个值类型不对") from e
            if _has_cjk(str(e)):
                # 处理函数故意写给用户的中文原话：逐字照回（不加异常类名——端上看到的就是那句话，不是 "ValueError: 那句话"）
                raise RpcError("bad_request", str(e), **({"param": param} if param else {})) from e
            raw = f"{type(e).__name__}: {e}" + (f"（参数 {param}）" if param else "")
            raise RpcError("bad_request", self._public("bad_request", raw, method, e), **({"param": param} if param else {})) from e
        if replay is not None:
            self._replay[replay] = out
            while len(self._replay) > REPLAY_MAX:
                self._replay.popitem(last=False)
        return out

    def _replay_key(self, method: str, route: "Route | None", params: dict) -> "tuple | None":
        """幂等键：idempotent_on 里的键依次取值（缺的按空串算，所以同一个 kind+key、job_id 不同的那一件不会被上一件的结果吞掉）；
        第一个键都没给就不重放（那是坏请求，不该被缓存成「成功」）。
        处理函数上挂了 replay_scope 的再补一截「这次动的是哪一张票 / 哪一件」（runs.stop 用它认闸门里那张票）：票是一次性消费的，
        票换了就是另一件事，不能拿上一张票的结果回它——不然取消排队中的目标圈之后，目标下一圈重新排上，再点取消只是命中上一次的重放。"""
        keys = route.idempotent_on if route is not None else ()
        if not keys or params.get(keys[0]) in (None, ""):
            return None
        key = (method, *(str(params.get(k) or "") for k in keys))
        scope = getattr(route.fn, "replay_scope", None) if route is not None else None
        return key + (str(scope(params) or ""),) if callable(scope) else key

    def _public(self, code: str, raw: str, method: str, e: Exception) -> str:
        """内置异常（KeyError / ValueError / TypeError）映射成 not_found / bad_request 时回给端的话：处理函数故意写给用户的中文原话照回（含中文才算），
        其余（Python 自己的英文报错、键名、类型名）换成统一的人话，原文只进日志。和网关的 internal 出口同一原则：端上看不到异常类名和原文。"""
        from ..base import locale as i18n

        if _has_cjk(raw):
            return raw
        log.info("rpc %s -> %s：%s 的原文不回给端：%s", method, code, type(e).__name__, raw[:300])
        return i18n.t("rpc." + code, i18n.effective(self.app))

    # ---------- 逐方法上限（M58；数值见 limits.py / policies/gateway.toml） ----------
    async def _limited(self, route: "Route | None", fn, params: dict, conn) -> "tuple[Any, str | None]":
        lim = limits.limits()
        name = route.name if route is not None else ""
        cap = route.max_inflight if route is not None else None
        n = self._method_running.get(name, 0)
        if cap and n >= cap:  # 同一个方法同时只许这么多个（data.export 等一次一个）
            limits.note("method_overloaded", f"rpc 并发已满：{name} 在跑 {n} 个，上限 {cap} {conn_tag(conn)}")
            raise RpcError("overloaded", "请求过多")
        self._method_running[name] = n + 1
        try:
            tmo, max_bytes = limits.route_limits(route)
            result = await self._timed(name, fn, params, conn, tmo, lim)
            if max_bytes <= 0:
                return result, None
            text = json.dumps(result, ensure_ascii=False, default=str)  # 回包本来就要序列化：这一份交给网关用
            size = len(text.encode("utf-8"))
            if size <= max_bytes:
                return result, text
            limits.note("too_large", f"rpc 回包过大：{name} {size} B，上限 {max_bytes} B {conn_tag(conn)}")
            return await self._shrunk(route, fn, params, conn, tmo, lim, max_bytes)
        finally:
            left = self._method_running.get(name, 1) - 1
            if left > 0:
                self._method_running[name] = left
            else:
                self._method_running.pop(name, None)

    async def _timed(self, name: str, fn, params: dict, conn, tmo: float, lim) -> Any:
        if tmo <= 0:
            return await fn(params, conn)
        try:
            async with asyncio.timeout(tmo) as cm:
                return await fn(params, conn)
        except TimeoutError:
            if not cm.expired():  # 处理函数自己抛的超时：照旧往外走
                raise
            limits.note("timeout", f"rpc 超时：{name} 超过 {tmo:g} s，已中止 {conn_tag(conn)}")
            raise RpcError("timeout", "超时") from None

    async def _shrunk(self, route: "Route | None", fn, params: dict, conn, tmo: float, lim, max_bytes: int) -> "tuple[Any, str | None]":
        """回包超限：有 shrink 参数的把它减半重跑一次、结果带 truncated: true；减半后还超、或没有 shrink、或结果不是对象 → too_large。"""
        key = route.shrink if route is not None else None
        if key:
            cur = params.get(key)
            cur = cur if isinstance(cur, int) and not isinstance(cur, bool) and cur >= 1 else lim.shrink_default_limit
            if cur >= 2:
                r2 = await self._timed(route.name, fn, {**params, key: cur // 2}, conn, tmo, lim)
                if isinstance(r2, dict):
                    r2 = {**r2, "truncated": True}
                    text = json.dumps(r2, ensure_ascii=False, default=str)
                    if len(text.encode("utf-8")) <= max_bytes:
                        limits.STATS.hit("shrunk")
                        return r2, text
        raise RpcError("too_large", "返回过大")
