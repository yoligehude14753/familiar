# 握手回包（hello_ok）和 /v1/health 的字段登记口：每一段由所属的域交（name + 可能出现的键 + 函数），网关只管合并。
# 属于连接本身的字段（type / core_id / role / epoch / seq / proto / min_proto / started_at / reset* / now_ms / active_streams）留在 gateway.py，各域不许再交这些键。
# 约定：两个域交了同名字段 → 登记时就报 PartClash（模块导入即失败，Core 起不来）；动态键（keys=None）在合并时再查一次。
# 谁要给握手 / 健康口加字段：在这里照下面的样子登记一段，不用改 gateway.py。
from __future__ import annotations

import contextlib
import contextvars
import copy
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from ..conf import client_config, config_check, group_variant, hotcfg
from ..guard import credentials
from ..datalife import deps_status
from ..base import diskspace, limits
from ..chat import naming
from ..identity import trust
from ..voice.service import get_voice

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.entry.gateway")
_PREFETCH: contextvars.ContextVar[dict | None] = contextvars.ContextVar("pam_entry_control_prefetch", default=None)
_MISSING = object()


def _prefetched(key: str, default=_MISSING):
    data = _PREFETCH.get()
    if data is not None and key in data:
        return data[key]
    return default


@contextlib.contextmanager
def prefetch_scope(data: dict):
    token = _PREFETCH.set(data)
    try:
        yield
    finally:
        _PREFETCH.reset(token)


class PartClash(RuntimeError):
    """两个域交了同名字段（或交了连接本身的字段）。"""


@dataclass(frozen=True)
class Who:
    """在问的是谁：各段据此决定给不给。origin 是 trust.Origin（M36）；authed = 带着有效登录令牌（握手里恒为 True）。"""

    origin: "trust.Origin"
    authed: bool = False
    platform: str = ""  # 握手：这条连接的平台；health 为空
    claim_auth: dict = field(default_factory=dict)  # 握手：claim / 加入码换到的登录结果
    web_dir: Path | None = None  # health：web 产物目录（版本 / 构建 hash）
    started_at: int = 0  # health：本进程启动时刻（毫秒）

    @property
    def local(self) -> bool:
        return self.origin.this_machine()

    @property
    def public(self) -> bool:
        return self.origin.public()


Part = Callable[["App", Who], dict]


class Parts:
    def __init__(self, kind: str, own: frozenset[str]):
        self.kind, self.own = kind, own  # own：网关自己的键
        self._parts: list[tuple[str, Part, tuple[str, ...] | None]] = []
        self._keys: dict[str, str] = {}

    def register(self, name: str, fn: Part, keys: tuple[str, ...] | None) -> None:
        if any(n == name for n, _, _ in self._parts):
            raise PartClash(f"{self.kind} 段 {name!r} 登记了两次")
        for k in keys or ():
            if k in self.own:
                raise PartClash(f"{self.kind} 字段 {k!r}（{name}）是连接本身的字段，各域不许再交")
            if k in self._keys:
                raise PartClash(f"{self.kind} 字段 {k!r} 被 {self._keys[k]} 和 {name} 同时登记")
            self._keys[k] = name
        self._parts.append((name, fn, keys))

    def part(self, name: str, keys: tuple[str, ...] | None = None):
        def deco(fn: Part) -> Part:
            self.register(name, fn, keys)
            return fn
        return deco

    def names(self) -> list[str]:
        return [n for n, _, _ in self._parts]

    def merge(self, app: "App", who: Who, base: dict, timer: "dict[str, float] | None" = None) -> dict:
        """按登记顺序调用各段、并进 base（网关自己那几个键）；同名键报 PartClash，已登记的段返回了没登记的键也报。
        timer 给了就把每段耗时（毫秒）记进去：握手慢的时候要能指出是哪一段（gateway 只用它在超阈值时打一行日志）。"""
        out = dict(base)
        owner = {k: "gateway" for k in base}
        for name, fn, keys in self._parts:
            t0 = time.monotonic() if timer is not None else 0.0
            got = fn(app, who)
            if timer is not None:
                timer[name] = timer.get(name, 0.0) + (time.monotonic() - t0) * 1000
            for k, v in got.items():
                if k in owner:
                    raise PartClash(f"{self.kind} 字段 {k!r} 被 {owner[k]} 和 {name} 同时给出")
                if keys is not None and k not in keys:
                    raise PartClash(f"{self.kind} 段 {name} 给出了没登记的字段 {k!r}")
                owner[k] = name
                out[k] = v
        return out


HELLO_OWN = frozenset({"type", "core_id", "role", "epoch", "seq", "proto", "min_proto", "started_at", "reset", "reset_reason", "now_ms",
                       "active_streams"})  # active_streams 由网关从 StreamRegistry.connect 取（连接本身的字段）
HEALTH_OWN = frozenset({"ok", "core_id", "role", "proto", "min_proto"})
HELLO = Parts("hello_ok", HELLO_OWN)
HEALTH = Parts("health", HEALTH_OWN)

# 不带令牌、不是本机回环时 /v1/health 只回这些键（登录前选路 / 首次打开 / 版本核对要用的）；名单之外的一律走 `authed or 本机回环`，新加的字段默认不公开
HEALTH_PUBLIC_KEYS = frozenset({
    "ok", "core_id", "role", "host_id", "auto_login", "claim_pending", "draining", "restarting", "new_device", "primary",
    "proto", "min_proto", "naming_asked", "web_build", "core_version", "web_version",
    # 构建变体（PAM_GROUP）：登录前就要知道这一份构建有没有 Group（端上据此隐藏整组入口 / 不调那些方法）
    "features",
})


def public_view(payload: dict) -> dict:
    """匿名请求（不带令牌、不是本机回环）能看到的 health：只留 HEALTH_PUBLIC_KEYS 里的键。
    这是一条**运行期**闸门，不是文档：以前这份名单只被 tests/test_health_public.py 引用，各段自己判「给不给」，
    新加一段忘了判就等于对公网多开一个字段。现在合并完统一过一遍，段里判漏了也漏不出去。"""
    return {k: v for k, v in payload.items() if k in HEALTH_PUBLIC_KEYS}


def health_merge(app: "App", who: Who, base: dict, timer: "dict[str, float] | None" = None) -> dict:
    """`/v1/health` 的唯一合并口：各段按自己的口径合并，最后按「这条请求能不能看到运行细节」滤一次
    （who.authed 带有效令牌、who.local 本机回环直连 → 全给；其余只给公开名单）。
    新加一段 / 一个键时不用再记得写 `if not (authed or local): return {}`——漏了也出不去，契约由
    tests/test_health_contract_filter.py 守着。"""
    out = HEALTH.merge(app, who, base, timer)
    return out if (who.authed or who.local) else public_view(out)


def _health_safe_reads(app: "App", who: Who) -> dict:
    """把 health 的纯 DB 读取合并到一个快照。"""
    from ..tasking import tasks as tasks_mod

    data = {}
    with app.db.snapshot():
        data["claim_pending"] = app.auth.claim_pending()
        data["naming_asked"] = naming.asked(app)
        if who.authed or who.local:
            data["cursor"] = app.bus.cursor()
            data["heartbeat"] = tasks_mod.heartbeat(app)
    return data


def _health_files(who: Who) -> dict:
    data = {"web": _web_info(who.web_dir)}
    if who.local:
        data["design_overrides"] = hotcfg.fingerprints()
    if who.authed:
        data["deps"] = deps_status.public()
    return data


async def health_merge_async(app: "App", who: Who, base: dict, timer: "dict[str, float] | None" = None) -> dict:
    """health 的异步合并入口：只把无副作用的 DB 读取放到 control_read，段合并仍在事件循环上做。"""
    data = await app.db.control_read(_health_safe_reads, app, who)
    # 文件读取不占数据库读连接。磁盘档位可能触发事件和运行时状态切换，仍由事件循环结算。
    data.update(await app.job_manager.thread(_health_files, who, kind="core_status", name="health.files"))
    with prefetch_scope(data):
        return health_merge(app, who, base, timer)


# ───────────── web 产物 / 服务版本（health 的 web 段，也是 Gateway.web_version 等的实现）─────────────
def web_version(web_dir: Path | None) -> dict:
    """web 产物里的 version.json（vite 构建时写）{version, sha}；没构建或旧产物为空。"""
    f = web_dir / "version.json" if web_dir else None
    try:
        v = json.loads(f.read_text(encoding="utf-8")) if f and f.is_file() else {}
    except (OSError, json.JSONDecodeError):
        v = {}
    return {"version": str(v.get("version", "")), "sha": str(v.get("sha", ""))}


def web_build(web_dir: Path | None) -> str:
    """web 构建 hash = index.html 的 sha256 前 12 位（vite 产物带内容 hash，index.html 变了就是新构建）；没构建时为空。"""
    f = web_dir / "index.html" if web_dir else None
    return hashlib.sha256(f.read_bytes()).hexdigest()[:12] if f and f.is_file() else ""


def _modules_prefetch(app: "App") -> dict:
    """hello 前把 modules 的三个缓存读一次性在受控线程里取好；不在这里结算模式切换。"""
    mod = getattr(app, "modules", None)
    if mod is None:
        return {}
    # 这些 getter 通过替换元组填充缓存。只在副本上读，超时、取消的请求不能修改共享状态。
    view = copy.copy(mod)
    previous = {key: getattr(view, key) for key in ("_cache", "_choice_epoch_cache") if hasattr(view, key)}
    view.overrides()
    view.choice_epochs()
    out = {key: (old, getattr(view, key)) for key, old in previous.items() if getattr(view, key) is not old}
    if getattr(mod, "_edition_seen", None) is None:
        mark = getattr(mod, "_read_edition_mark", None)
        out["edition_mark"] = mark() if callable(mark) else None
    return out


def _apply_modules_prefetch(app: "App", data: dict | None) -> None:
    mod = getattr(app, "modules", None)
    if mod is None or not data:
        return
    if "edition_mark" in data and getattr(mod, "_edition_seen", None) is None:
        from ..conf import edition as edition_switch

        current = edition_switch.unrestricted()
        stored = data["edition_mark"]
        if stored is None:
            mod._edition_seen = (current, 0)
        elif stored[0] == current:
            mod._edition_seen = stored
    # 只提交期间没有失效或被改写的缓存。沿用实际读取时刻，高频轮询也不能续期旧值。
    for key in ("_cache", "_choice_epoch_cache"):
        if key in data:
            old, fresh = data[key]
            if getattr(mod, key) is old:
                setattr(mod, key, fresh)


def _hello_safe_reads(app: "App", include_parts: bool) -> dict:
    out = {}
    with app.db.snapshot():
        out["cursor"] = app.bus.cursor()
        if include_parts:
            out["soul"] = app.soul.hello()
            out["status"] = app.agent.status_snapshot()
            out["naming_asked"] = naming.asked(app)
            out["modules"] = _modules_prefetch(app)
    return out


async def hello_prefetch(app: "App", *, include_parts: bool = True) -> dict:
    """hello 的补推边界与回包各段的纯读取走受控线程；写库登记与内存观察仍在原属主。"""
    return await app.db.control_read(_hello_safe_reads, app, include_parts)


# ───────────── 语音（hello_ok.voice）─────────────
def _voice_server(app: "App") -> dict:
    """hello_ok.voice.server（服务器流式识别可不可用）与 voice.client（端上自动切换的阈值）；出错按不可用，不影响握手。"""
    from ..voice.stream_asr import client_policy
    try:
        return {"server": get_voice(app).server_status(), "client": client_policy()}
    except Exception:
        log.warning("读服务器识别状态失败，按不可用", exc_info=True)
        return {"server": {"available": False, "reason": "engine_failed"}, "client": {}}


def _asr_models(app: "App") -> list[dict]:
    """hello_ok.voice.asr_models：识别模型清单（唯一来源 asr_dist.DEFAULT），不管 Core 自己有没有这份模型都下发；voice_input 关着时为空。
    文件地址：Core 自己（已有这份模型才列）→ 公开镜像。"""
    if not app.modules.enabled("voice_input"):
        return []
    from ..voice import asr_dist

    return [asr_dist.manifest(app.cfg.data_dir, own=asr_dist.staged(asr_dist.asr_dir(app.cfg.data_dir)))]


# ───────────── 握手各段 ─────────────
@HELLO.part("identity", keys=("host_id",))
def _hello_identity(app: "App", who: Who) -> dict:
    return {"host_id": app.keys.host_id}  # 端据此核对「这是不是我加入的那台」；不是就不接着用（docs/design/one-core-per-user.md）


@HELLO.part("soul", keys=("soul",))
def _hello_soul(app: "App", who: Who) -> dict:
    got = _prefetched("soul")
    return {"soul": app.soul.hello() if got is _MISSING else got}  # soul 快照：补推时跳过 seq <= soul.seq 的 soul.state，断线期间的动作不重播


@HELLO.part("turn", keys=("status",))
def _hello_turn(app: "App", who: Who) -> dict:
    got = _prefetched("status")
    return {"status": app.agent.status_snapshot() if got is _MISSING else got}


@HELLO.part("modules", keys=("modules",))
def _hello_modules(app: "App", who: Who) -> dict:
    _apply_modules_prefetch(app, _prefetched("modules", None))
    return {"modules": app.modules.public()}


@HELLO.part("roster", keys=("roster",))
def _hello_roster(app: "App", who: Who) -> dict:
    # 端上每次连上都拿到当前名册（以前只随登录 / 刷新令牌给，Core 加了入口要等十几个小时）
    return {"roster": app.auth.roster(who.platform, remote=who.public or not who.origin.loopback)}


@HELLO.part("voice", keys=("voice",))
def _hello_voice(app: "App", who: Who) -> dict:
    return {"voice": {"asr_models": _asr_models(app), **_voice_server(app)}}


@HELLO.part("disk", keys=("disk",))
def _hello_disk(app: "App", who: Who) -> dict:
    return {"disk": diskspace.public(app)}  # 磁盘水位（diskspace.py）：不是 ok 时端上顶部给一句提示，之后跟 storage.level 事件


@HELLO.part("deps", keys=("deps",))
def _hello_deps(app: "App", who: Who) -> dict:
    return {"deps": deps_status.public()}  # 本机核这一版的依赖没装上、先用上一版环境起（deps_status.py）：ok=false 时端上顶部给一句提示


@HELLO.part("credentials", keys=("credential_masking",))
def _hello_credentials(app: "App", who: Who) -> dict:
    return {"credential_masking": credentials.enabled()}  # 聊天里的密码 / 验证码会不会被隐去：关着时输入框改提醒「聊天里别发密码」


@HELLO.part("naming", keys=("naming_asked",))
def _hello_naming(app: "App", who: Who) -> dict:
    got = _prefetched("naming_asked")
    return {"naming_asked": naming.asked(app) if got is _MISSING else got}  # 首次引导那一屏要不要出：端上握手时就知道，不用先画主界面再盖（naming.get 回来才盖会闪）


@HELLO.part("client_config", keys=("client_config",))
def _hello_client_config(app: "App", who: Who) -> dict:
    return {"client_config": client_config.snapshot()}  # 客户端下发配置（policies/client.toml）：链接、阈值、文案，缺的键端上用自己的默认值


@HEALTH.part("features", keys=("features",))
def _health_features(app: "App", who: Who) -> dict:
    """这一份构建带不带 Group（PAM_GROUP，conf/group_variant.py）。公开口就给：登录前选路 / 首屏兜底也要知道。
    端上必须有这个字段 —— 模块表里没有的 id 端上按「开着」处理（没有模块表的旧 Core 也这么判），
    所以「这一份构建里根本没有 Group」只能靠它说清楚；hello_ok.client_config.features 是同一份。"""
    return {"features": group_variant.summary()}


@HELLO.part("drain", keys=("restarting",))
def _hello_drain(app: "App", who: Who) -> dict:
    return {"restarting": app.drain.state()} if app.drain.active() else {}  # 准备重启中连上来的端也显示「服务即将重启」


@HELLO.part("claim", keys=("auth",))
def _hello_claim(app: "App", who: Who) -> dict:
    return {"auth": who.claim_auth} if who.claim_auth else {}


# ───────────── 健康口各段（谁能看什么由各段自己定；M21 的口径不变）─────────────
@HEALTH.part("identity", keys=("host_id",))
def _health_identity(app: "App", who: Who) -> dict:
    # host_id：这台 Familiar 的身份（Noise 公钥的指纹，换数据目录才会变）。core_id 只是配置里的名字（默认都叫 local），epoch 重置 / 导入就变，都认不出「是不是同一台」；
    # 端和本机壳据此核对「端口上答话的是不是我加入的那台」（docs/design/one-core-per-user.md）。host_id 本来就写在加入链接和通道地址里，不是秘密
    return {"host_id": app.keys.host_id}


@HEALTH.part("access", keys=("auto_login", "claim_pending", "new_device", "primary"))
def _health_access(app: "App", who: Who) -> dict:
    # owner_configured 随口令一起删除（现在没有「配没配口令」这个状态，开屏 / 登录流程不看它）
    pending = _prefetched("claim_pending")
    if pending is _MISSING:
        pending = app.auth.claim_pending()
    return {"auto_login": trust.auto_login_ok(app, who.origin), "claim_pending": pending,
            # 公网入口上新设备要加入链接或口令才能用（不是谁打开都能申请）：网页据此先出「这是一台私人的 Familiar」说明页，App 的「我已经有入口」据此提示要对方给加入链接
            **({"new_device": "invite"} if who.public else {}), "primary": None}


@HEALTH.part("drain", keys=("draining", "restarting"))
def _health_drain(app: "App", who: Who) -> dict:
    return {"draining": False, "restarting": app.drain.state()}


@HEALTH.part("naming", keys=("naming_asked",))
def _health_naming(app: "App", who: Who) -> dict:
    got = _prefetched("naming_asked")
    return {"naming_asked": naming.asked(app) if got is _MISSING else got}  # 同 hello_ok.naming_asked：网页打开时第一个请求就知道首次引导那一屏要不要出


def _web_info(web_dir: Path | None) -> dict:
    from ..conf.config import core_version

    return {"web_build": web_build(web_dir), "core_version": core_version(), "web_version": web_version(web_dir)}


@HEALTH.part("web", keys=("web_build", "core_version", "web_version"))
def _health_web(app: "App", who: Who) -> dict:
    got = _prefetched("web")
    return _web_info(who.web_dir) if got is _MISSING else got


@HEALTH.part("runtime")  # 键里有事件循环 / 库锁度量（动态），合并时再查同名
def _health_runtime(app: "App", who: Who) -> dict:
    from ..tasking import tasks as tasks_mod

    if not (who.authed or who.local):  # 运行细节：带登录令牌的请求，或本机回环直连（运维在那台机器上排查）
        return {}
    cursor = _prefetched("cursor")
    if cursor is _MISSING:
        cursor = app.bus.cursor()
    heartbeat = _prefetched("heartbeat")
    if heartbeat is _MISSING:
        heartbeat = tasks_mod.heartbeat(app)
    epoch, seq = cursor
    return {"epoch": epoch, "seq": seq, "started_at": who.started_at,
            "scheduler": heartbeat,  # 调度器心跳：旧了 / 重起过，健康页就看得出定时任务停了
            "bg": app.job_manager.bg.summary(),  # 后台循环 / 散任务 / 工作线程在账条数、累计失败条数（jobs/bg.py）
            "limits": {**limits.STATS.snapshot(), "bg_gateway": app.job_manager.bg.count("gateway")},  # 入口层上限：每类真拦了几次、入口层后台任务在账数（limits.py / policies/gateway.toml）
            **app.loop_monitor.snapshot(), **app.db.lock_stats()}


@HEALTH.part("roster_disk_deps", keys=("roster", "disk", "deps", "config_warnings"))
def _health_authed(app: "App", who: Who) -> dict:
    if not who.authed:  # roster / disk / deps / config_warnings 只给带登录令牌的请求（U-08）
        return {}
    deps = _prefetched("deps")
    return {"roster": app.auth.roster(remote=not who.local), "disk": diskspace.public(app), "deps": deps_status.public() if deps is _MISSING else deps,
            "config_warnings": config_check.warnings(app.cfg)}  # 配置写错 / 不认识的项（运维看，客户端只在开发者选项列）


@HEALTH.part("hotcfg", keys=("design_overrides",))
def _health_hotcfg(app: "App", who: Who) -> dict:
    # 参数覆盖文件的内容指纹和 Core 吃没吃上（不带内容）：ops/hotcfg.sh 写完在那台上走回环核对
    if not who.local:
        return {}
    got = _prefetched("design_overrides")
    return {"design_overrides": hotcfg.fingerprints() if got is _MISSING else got}
