# 方法表与调用日志共用的几个最底层定义：错误类型、参数契约、必填参数检查、读 / 写方法判别、日志里的连接标识。
# 底座层：不 import 任何 pam.*。
from __future__ import annotations

import dis
from dataclasses import dataclass, field as dc_field
from typing import Any, Awaitable, Callable

# 参数不对，对外只有一个码（C6-03）：「缺参 / 类型不符 / 取值不在集合」都是同一个语义，端上按一个码出文案。
# 旧码 invalid_params 在构造时归一，避免再留下两套口径（谁 raise 旧码都落到 bad_request，不必逐个改处理函数）。
CODE_ALIASES = {"invalid_params": "bad_request"}


class RpcError(Exception):
    def __init__(self, code: str, message: str = "", **extra):
        """message 可省（只给码，文案在端上）；extra 是随错误一起回的结构化字段（如 not_available 带 model、bad_request 带 param）。"""
        super().__init__(message)
        self.code = CODE_ALIASES.get(code, code)
        self.extra = extra

    def body(self) -> dict:
        """res / voice.error 帧里的 error 对象：没有 message 时不带这个键。"""
        return {"code": self.code, **({"message": str(self)} if str(self) else {}), **self.extra}


READ_METHODS = frozenset({"chat.history", "chat.unread_count"})


def is_read(method: str) -> bool:
    return method in READ_METHODS or method.endswith((".list", ".get"))


def conn_tag(conn: "Any | None") -> str:
    """日志里标明是哪台设备、从哪条路进来的（edge / cloudflare / lan，+noise 表示走加密通道）；只有标识，不含请求内容。"""
    if conn is None:
        return "node=- via=-"
    return f"node={getattr(conn, 'who', {}).get('node_id') or '-'} via={getattr(conn, 'via', '') or '-'}"


def caller_tag(conn: "Any | None", params: "Any" = None) -> str:
    """conn_tag 再加 platform 与请求里的 session_id（截 64 字），RPC 报错日志用，线上 not_found 才能归类到设备和会话。"""
    sid = params.get("session_id") if isinstance(params, dict) else None
    return f"{conn_tag(conn)} platform={getattr(conn, 'platform', '') or '-'}" + (f" session={sid[:64]}" if isinstance(sid, str) and sid else "")


def need(params: dict, *keys: str) -> None:
    miss = [k for k in keys if params.get(k) in (None, "")]
    if miss:
        raise RpcError("bad_request", f"缺少参数：{', '.join(miss)}")


# ---------- 参数契约（声明式）：未知键拒绝 / 类型强校 / 分页钳制 ----------
# 契约写在 Route.params_schema 上，由 rpc.py 的 call_text 单一入口执行；处理函数里不再各自 int()/比对键集。
# 三个不变量：① 请求里出现契约之外的键 → bad_request（C6-01，拼错 sessionid 不再静默落主聊天）；
# ② 已声明键的类型与声明不符 → bad_request（C6-02，端上看到「参数不对」而不是 internal）；
# ③ 分页参数一律钳到 [1, page_max]（C6-10，负数在 SQLite 里等于不限）。
DEFAULT_PAGE_MAX = 100
DEFAULT_PAGE_SIZE = 50

def _got(v: Any) -> str:
    return {dict: "对象", list: "数组", str: "字符串", bool: "布尔值", int: "整数", float: "小数", type(None): "null"}.get(type(v), type(v).__name__)


def _bad(param: str, want: str, v: Any) -> RpcError:
    return RpcError("bad_request", f"参数 {param} 要写成{want}（收到 {_got(v)}）", param=param)


def _as_int(param: str, v: Any) -> int:
    if isinstance(v, bool):
        raise _bad(param, "整数", v)
    if isinstance(v, int):
        return v
    if isinstance(v, float) and float(v).is_integer():
        return int(v)
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    raise _bad(param, "整数", v)


def _as_float(param: str, v: Any) -> float:
    if isinstance(v, bool):
        raise _bad(param, "数字", v)
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            pass
    raise _bad(param, "数字", v)


def _as_str(param: str, v: Any) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        raise _bad(param, "字符串", v)
    if isinstance(v, (int, float)):
        return str(v)  # 端上把 id 写成数字照收（不改变键名，只改表示）
    raise _bad(param, "字符串", v)


def _as_bool(param: str, v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, int) and v in (0, 1):
        return bool(v)
    if isinstance(v, str) and v.strip().lower() in ("true", "false", "1", "0"):
        return v.strip().lower() in ("true", "1")
    raise _bad(param, "true / false", v)


def _as_list(param: str, v: Any) -> list:
    if isinstance(v, list):
        return v
    raise _bad(param, "数组", v)


def _as_dict(param: str, v: Any) -> dict:
    if isinstance(v, dict):
        return v
    raise _bad(param, "对象", v)


_COERCE: dict[str, Callable[[str, Any], Any]] = {"str": _as_str, "int": _as_int, "float": _as_float, "bool": _as_bool,
                                                 "list": _as_list, "dict": _as_dict, "json": lambda _p, v: v}


@dataclass(frozen=True)
class Field:
    """一个参数的声明。kind ∈ str / int / float / bool / list / dict / json（json = 不校类型）；
    required = 必须给且非空；nullable = 允许显式 null（可选参数给 null 当没给）；enum = 取值集合；min / max = 数值范围。"""
    kind: str = "json"
    required: bool = False
    nullable: bool = False
    enum: tuple = ()
    min: float | None = None
    max: float | None = None


@dataclass(frozen=True)
class Schema:
    """一张路由的参数契约。apply(params) 返回规范化后的参数（类型统一后的拷贝），不合契约抛 bad_request（带 param 字段）。
    page = 分页键名（如 "limit"）：缺省时补 page_default，出界钳到 [1, page_max]，类型不对抛 bad_request。
    strict = False：宽松档——只校已声明的键、未知键原样交给处理函数（proto 的参数列表不全，不能当白名单）。"""
    fields: "dict[str, Field]" = dc_field(default_factory=dict)
    page: str | None = None
    page_max: int = DEFAULT_PAGE_MAX
    page_default: int = DEFAULT_PAGE_SIZE
    strict: bool = True

    def known(self) -> set[str]:
        return set(self.fields) | ({self.page} if self.page else set())

    def describe(self) -> str:
        parts = [f"{k}（{'必填' if f.required else '可选'}{'，1–%d' % self.page_max if k == self.page else ''}）" for k, f in self.fields.items()]
        return "、".join(parts) or "无参数"

    def apply(self, params: Any) -> dict:
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise RpcError("bad_request", "参数要写成对象（{…}）")
        unknown = sorted(k for k in params if not isinstance(k, str) or k not in self.known())
        if unknown and self.strict:
            raise RpcError("bad_request", f"参数不认识：{'、'.join(map(str, unknown))}（这个方法收 {self.describe()}）", param=str(unknown[0]))
        # 宽松档（strict=False）的未知键原样留着：契约只是「已声明的键照声明的校」，不是白名单——
        # 处理函数自己认识、proto 的 params 列表没扫到的键（phone 的 action 之类）必须一个字节不少地交到它手里。
        out: dict = {k: v for k, v in params.items() if k not in self.fields and isinstance(k, str)}
        for k, spec in self.fields.items():
            if k not in params:
                if spec.required:
                    raise RpcError("bad_request", f"缺少参数：{k}", param=k)
                continue
            v = params[k]
            if v is None:
                if spec.required:
                    raise RpcError("bad_request", f"缺少参数：{k}", param=k)
                # 不校类型的键（kind="json"，全路由底表用的就是它）原样留着：处理函数看到的 p 和以前一模一样，契约只多了一条「键名要对」
                if spec.nullable or spec.kind == "json":
                    out[k] = None
                continue
            if spec.required and v == "":
                raise RpcError("bad_request", f"缺少参数：{k}", param=k)
            if spec.enum and v not in spec.enum:
                raise RpcError("bad_request", f"参数 {k} 只能是 {' / '.join(map(str, spec.enum))}（收到 {v!r}）", param=k)
            out[k] = _COERCE.get(spec.kind, lambda _p, x: x)(k, v)
            if spec.min is not None and out[k] < spec.min:
                raise RpcError("bad_request", f"参数 {k} 不能小于 {spec.min}（收到 {v!r}）", param=k)
            if spec.max is not None and out[k] > spec.max:
                raise RpcError("bad_request", f"参数 {k} 不能大于 {spec.max}（收到 {v!r}）", param=k)
        if self.page:
            n = _as_int(self.page, out.get(self.page, self.page_default))
            out[self.page] = 1 if n < 1 else (self.page_max if n > self.page_max else n)
        return out


def clamp_page(name: str, v: Any, page_max: int, default: int = DEFAULT_PAGE_SIZE) -> int:
    """分页参数统一钳制口（处理函数里直接拿到的 limit 也走这里）：类型不对抛 bad_request，出界钳到 [1, page_max]。"""
    n = _as_int(name, default if v is None else v)
    return 1 if n < 1 else (page_max if n > page_max else n)


def param_guess(exc: BaseException, params: Any) -> "str | None":
    """内建异常落在哪个参数上（内建异常的原文只有类型名、拿不到键名）：先看原文里有没有参数名；
    再顺着堆栈找抛出那一行引用的键名（出错指令之前最近一次引用的、params 里真有的字符串常量）。猜不到返回 None。"""
    if not isinstance(params, dict) or not params:
        return None
    keys = {k for k in params if isinstance(k, str) and k}
    text = str(exc)
    for k in keys:
        if k in text:
            return k
    tb, frames = exc.__traceback__, []
    while tb is not None:
        frames.append(tb)
        tb = tb.tb_next
    for frame_tb in reversed(frames):  # 从最内层往外：最内层那行才是真正拿这个键的地方
        code = frame_tb.tb_frame.f_code
        if not any(isinstance(c, str) and c in keys for c in code.co_consts):
            continue
        hit = None
        for ins in dis.get_instructions(code):
            if ins.offset > frame_tb.tb_lasti:
                break
            if isinstance(ins.argval, str) and ins.argval in keys and ins.opname.startswith("LOAD_"):
                hit = ins.argval
        if hit:
            return hit
        return next((c for c in code.co_consts if isinstance(c, str) and c in keys), None)
    return None


Handler = Callable[[dict, "Any | None"], Awaitable[Any]]  # async (params, conn) -> result
Middleware = Callable[[Handler, dict, "Any | None"], Awaitable[Any]]  # async (inner, params, conn) -> result


@dataclass(frozen=True)
class Route:
    """方法表里的一项。owner = 治理单元号；kind / audience / category 与 proto/methods.json 同一口径。
    timeout_s / max_resp_bytes / shrink / max_inflight（M58 生效，Rpc.call 里套）：None = 用 policies/gateway.toml 里该 kind 的默认值；timeout_s / max_resp_bytes 写 0 = 不设；
    shrink = 回包超体积时减半重跑一次的那个参数名（如 "limit"）；max_inflight = 这个方法同时只许几个在跑。
    params_schema = 参数契约（Schema），由 rpc.py 的 call_text 在进处理函数之前统一执行；None = 还没声明（rpc.Rpc.contract_gaps() 列得出来）。
    auth_policy = 这条路由要的能力（trust.CAPS，如 "owner_device"），同样在 call_text 里统一执法；None = 由处理函数自己校验（现状）。
    idempotent_on = 幂等键（参数名，如 ("kind", "key")）：同样的值再来一次，call_text 直接回上一次成功的结果（有界、进程内），
                     同一件被两个端先后点停止不会一个成功一个 not_found。空 = 不做重放。
    sandbox_only = 只在评测沙箱装置里存在的方法（test.reset_case / test.world_seed / test.set_clock）：
                    登记处（entry/runtime_rpc.py）按显式开关才建这几条 Route，产品进程里根本不登记；
                    标记本身导出进 proto/methods.json（同名字段 true），让读到契约的人知道这行不是产品接口。
                    它不参与任何执法：注册与否在登记处决定，执行闸仍在各 handler 自己查 PAM_TEST_MODE。"""
    name: str
    fn: Handler
    owner: str
    kind: str = "write"  # "read" | "write" | "stream"
    audience: str = "client"  # "client" | "core" | "node" | "cli" | "internal"
    category: str | None = None  # 目前只有 "ops"：运维 / 日志 / 调试入口（正式的一类，不得当死代码清掉）
    sandbox_only: bool = False  # 仅评测沙箱装置里登记的方法（见类文档）：导出到 proto/methods.json 的同名字段
    timeout_s: float | None = None
    max_resp_bytes: int | None = None
    shrink: str | None = None
    max_inflight: int | None = None
    params_schema: Schema | None = None
    auth_policy: str | None = None
    idempotent_on: tuple = ()


# 覆盖链的顺序号（wrap 的 order）：数字小的离原处理函数近（先登记的在里），大的在外；同一方法上不许同号。
#   chat.stream   : 0 rpc.py（原处理函数） → 100 bots → 200 groups（最外，先看到请求）
#   chat.cancel   : 0 rpc.py → 200 groups
#   chat.history  : 0 rpc.py → 200 groups
WRAP_ORDER_BOTS = 100
WRAP_ORDER_GROUPS = 200


@dataclass(frozen=True)
class Wrap:
    """给已登记的方法套一层：mw(inner, params, conn)。order 越大越靠外（见上面的顺序表）。"""
    name: str
    mw: Middleware
    owner: str
    order: int


class RouteTable:
    """方法表：显式名单。重名登记直接抛错；wrap 按顺序号把中间层套在已登记的处理函数外面。底座层，不 import pam.*。"""

    def __init__(self) -> None:
        self._routes: dict[str, Route] = {}
        self._wraps: dict[str, list[tuple[int, str, Middleware]]] = {}
        self._cache: dict[str, Handler] = {}

    def register(self, routes: "list[Route]") -> None:
        for r in routes:
            old = self._routes.get(r.name)
            if old is not None:
                raise ValueError(f"方法 {r.name} 重复登记：{old.owner} 和 {r.owner}")
            self._routes[r.name] = r

    def wrap(self, name: str, mw: Middleware, *, owner: str, order: int) -> None:
        if name not in self._routes:
            raise KeyError(f"没有方法 {name} 可包")
        ws = self._wraps.setdefault(name, [])
        if any(o == order for o, _, _ in ws):
            raise ValueError(f"方法 {name} 的覆盖顺序号 {order} 重复：{owner}")
        ws.append((order, owner, mw))
        ws.sort(key=lambda w: w[0])
        self._cache.pop(name, None)

    def has(self, name: str) -> bool:
        return name in self._routes

    def route(self, name: str) -> Route | None:
        return self._routes.get(name)

    def names(self) -> list[str]:
        return list(self._routes)

    def routes(self) -> list[Route]:
        return list(self._routes.values())

    def chain(self, name: str) -> list[str]:
        """从外到内：谁先看到请求（wrap 的 owner 由大到小，最后是登记方 owner）。"""
        return [o for _, o, _ in reversed(self._wraps.get(name, []))] + [self._routes[name].owner]

    def wrapped(self, name: str) -> list[tuple[int, str, Middleware]]:
        return list(self._wraps.get(name, []))

    def handler(self, name: str) -> Handler | None:
        r = self._routes.get(name)
        if r is None:
            return None
        if name in self._cache:
            return self._cache[name]
        fn: Handler = r.fn
        for _, _, mw in self._wraps.get(name, []):
            fn = _layer(mw, fn)
        self._cache[name] = fn
        return fn


def _layer(mw: Middleware, inner: Handler) -> Handler:
    async def layered(p: dict, conn):
        return await mw(inner, p, conn)

    return layered
