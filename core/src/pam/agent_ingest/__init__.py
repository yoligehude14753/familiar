# C0-4 其他 agent 运行时的持续摄取（模块 agent_ingest，默认开；设计：pam-muse-ref/product/FAMILIAR-C0-C1-…设计 §2.1 B 行、§10 #4）。
# 本机核（Core 和 agent 在同一台 Mac / Windows 上）：Core 自己读盘——启动回填（mtime 倒序、全量，没读完时按 ingest/history.py 的节奏歇、用户在前台时让路）、文件监听 + stat 缓存增量、
#   给 Claude Code / Codex / Cursor 装会话结束 hook（设置里可关，关掉即移除）；另读各家配置形成「工具链」观察。
# Core 不在那台机器上：Mac / Windows 客户端经 agents.ingest.plan / diff / push 传原始会话的新增部分，Core 照样解析（remote.py）；
#   旧接口 agents.ingest.publish 收已解析好的 observation 批（同 device.data 的连接校验）。
# 写入：按 C0-1 ingest-schema——有 app.ingest 就 register_source(agent.<agent>, platform=core, origin_kind=agent_runtime) + put_observations；
#   还没合入时按同一表结构、同一去重键（sha256(source + \\0 + dedup_key)）直接写。
# 用法：app.agent_ingest = AgentIngest(app)；gateway.serve 里 create_task(app.agent_ingest.run(stop, port))；路由 POST /v1/ingest/agent_hook；
#   RPC 由 routes(rpc) 登记（agents.ingest.status / set / scan / publish）。
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..base import diskspace
from ..base.bodyread import read_capped
from ..conf import switches
from ..conf.deploy_config import SOLO_NODES
from ..identity import trust
from ..ingest import Accept, StatsFlights, history
from ..jobs import bg
from ..store.db import missing_table
from ..store.events import AGENTS_SESSION_ENDED as SESSION_ENDED  # 会话结束事件名只有一处定义（store/events.py）
from ..chat.first_screen import HOME_UPDATED  # 首屏重拉事件只有一处定义（与 first_screen / install_hint 同一个常量）
from . import aggregate, inject, policy, toolchain
from .obs import KINDS
from .remote import Remote
from .scanner import QUICK_DAYS, QUICK_SESSIONS, Scanner
from .sources import AGENTS, BY_ID, NAMES, SOURCE_ALIAS, SOURCES, home, owner, roots
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from aiohttp import web

    from ..app import App

    from ..store.events import EventBus

    from ..conf.config import Config

    from ..store.db import DB
    from ..entry.gateway_conn import Conn

log = logging.getLogger("pam.agent_ingest")
MODULE = "agent_ingest"
SETTINGS_KEY = policy.SETTINGS_KEY
TOKEN_KEY = "agent_ingest.hook_token"
HOOK_PATH = "/v1/ingest/agent_hook"
START_DELAY_S = 20  # 只留给「全量历史回填」那一拍：冷启动先跑极速首拍（见 hot_quick_scan），首屏不用干等这 20 秒
SCAN_BUDGET_S = 20  # 一轮最多读这么久，回填分多轮做完，中间让出给别的事
FULL_EVERY_S = 300  # 每 5 分钟整树 stat 一次找新会话（本机实测 3800 个会话文件约 2 秒）；有文件监听时也按这个对账
HOT_EVERY_S = 15  # 最近 2 小时变过的文件每 15 秒 stat 一次（没有文件监听时）
TOOLCHAIN_EVERY_S = 86400
HOT_QUICK_DAYS = QUICK_DAYS  # 极速首拍只看最近 7 天动过的会话（首屏要的是「这台机器现在在读什么」，不是全部历史）
HOT_QUICK_SESSIONS = QUICK_SESSIONS  # 最多读 15 个会话：够首屏显示真实计数，又不至于拖慢启动；外部 SQLite 的窗口也用它
HOT_QUICK_BUDGET_S = 2  # 读盘预算：到点就停，剩下的交给常规回填
HOT_QUICK_WALK_S = 1.5  # 找这些文件的预算（整树 stat 在本机实测 ~2 s / 3800 个文件，只取最近的够用）
MAX_PUBLISH = 200
MAX_HOOK_BODY = 64 * 1024


ORIGIN_KIND = "agent_runtime"


def source_id(src: str) -> str:
    """agent:<agent>（或已是 agent.<x>）→ ingest 的数据源 id agent.<x>"""
    if src.startswith("agent."):
        return src
    agent = src.split(":", 1)[-1]
    return f"agent.{SOURCE_ALIAS.get(agent, agent)}"


def agent_of(source: str) -> str:
    x = source.split(".", 1)[-1] if source.startswith("agent.") else source.split(":", 1)[-1]
    if x in BY_ID:
        x = BY_ID[x].agent
    return next((a for a, v in SOURCE_ALIAS.items() if v == x), x)


def _item(r: dict) -> dict:
    """本模块的行 → ingest-schema 的 Observation：entities 成对象、raw_ref 成 file:// 定位、content_hash 当 dedup_key"""
    ents = []
    for e in r.get("entities") or []:
        if isinstance(e, dict):
            ents.append(e)
        elif isinstance(e, str) and e:
            ents.append({"type": "path" if ("/" in e or "\\" in e) else "tool", "value": e})
    ref = r.get("raw_ref") or ""
    if ref and not ref.startswith(("file://", "raw:", "toolchain:", "url:", "row:", "msg:")):
        ref = "file://" + ref.replace("\\", "/")
    return {"kind": r["kind"], "text": r["text"], "observed_at": float(r.get("observed_at") or time.time()), "entities": ents,
            "raw_ref": ref or None, "dedup_key": r.get("dedup_key") or r["content_hash"]}


def _hook_installed(target: str, h: Path | None) -> bool:
    """这个工具的配置里现在还挂着我们装的 hook 吗——不看事件键齐不齐。
    判断「原来装过」用这个而不是 inject.installed：后者要求 EVENTS 里每个事件键都在，新版多了一个事件键时
    老配置会被读成「没装」，升级后就正好走进「当作没装 → 全量 uninstall」那条路。
    MARKER 的匹配复用 inject 的 _load / _ours（那是它的真源），不在这里再写一遍。"""
    data = inject._load(inject.config_path(target, h)) or {}
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    return any(isinstance(lst, list) and any(inject._ours(e) for e in lst) for lst in hooks.values())


class AgentIngest:
    def __init__(self, app: "App", db: "DB", cfg: "Config", bus: "EventBus", h: Path | None = None, plat: str | None = None):
        self.app = app
        self.db = db
        self.agent_db = getattr(app, "agent_db", None) or db
        self.cfg = cfg
        self.bus = bus
        self.h, self.plat = h, plat
        self.scanner = Scanner(self.agent_db, self.accept, h=h, plat=plat, enabled=self.agent_on, batch_masker=app.redactor.batch_masker)
        self.port: int | None = None
        self.last_scan: dict[str, Any] = {}
        self._wake = asyncio.Event()
        self._changed: set[str] = set()
        self._lock = asyncio.Lock()
        self._bg: set[asyncio.Task] = set()
        self.remote = Remote(self)
        self._stats = StatsFlights()
        self._probe_lock = threading.Lock()
        self._probe: sqlite3.Connection | None = None
        self._probe_users = 0
        policy.migrate(self.db, sources_db=self.agent_db)  # 只在装配时迁移，运行时查询不写策略。

    # ---------- 设置 ----------
    def _stored(self) -> "dict[str, Any] | None":
        """设置里存着的那份 JSON：没存过 = 空（等效新装）；解析不出来 = None（不知道用户要什么，别当成「关」）"""
        raw = self.db.kv_get(SETTINGS_KEY)
        if not raw:
            return {}
        try:
            s = json.loads(raw)
        except ValueError:
            return None
        return s if isinstance(s, dict) else None

    def settings(self) -> dict:
        s = self._stored() or {}
        # hooks（往别的 AI 工具的配置里装会话结束回调）恒默认不装（D5）：读别人的会话是只读扫描，改别人的配置是另一件事，
        # 必须用户在设置里明说（agents.ingest.set / enable 的 hooks），不能因为「只读扫描默认开」就静默改写 .claude / .codex / .cursor
        agents = s.get("agents")
        hooks = s.get("hooks")
        local = s.get("local")
        return {"hooks": hooks if isinstance(hooks, bool) else False,
                "local": local if isinstance(local, bool) else None,
                "agents": dict(agents) if isinstance(agents, dict) else {}}

    def hooks_choice(self) -> "bool | None":
        """设置里对「装 hook」的表态：True / False = 用户明说过（装 / 拆）；None = 这里没有可用的表态
        （老配置里没有 hooks 这个键，或者那份 JSON 读不出来）——缺键不等于用户说关，不能拿它去拆已有安装。"""
        s = self._stored()
        if s is None:
            return None
        v = s.get("hooks")
        return v if isinstance(v, bool) else None

    def hooks_wanted(self) -> bool:
        """要不要装 hook：用户明说过就按他说的；缺键（老用户升级上来的配置）按磁盘现状认——
        已经挂着我们的 hook（早先默认会安装）就算要，之后只按事件键补齐缺的那几条、一条也不拆；
        一条都没挂过就照旧不装（D5：改别人的配置必须用户明说），随后 apply_hooks 走卸载把不该有的清干净。
        认下来之后把 hooks=true 写回去：升级不静默改用户的既有安装，之后这条路就和「明说开」完全一样。"""
        c = self.hooks_choice()
        if c is not None:
            return c
        if not any(_hook_installed(t, self.h) for t in inject.TARGETS):
            return False
        s = self._stored()
        if s is not None:  # 读不出来的那份不覆盖：这一拍只按磁盘现状走，别把用户原来那份键写没了
            self._save({**s, "hooks": True})
        return True

    def _save(self, s: dict) -> None:
        self.db.kv_set(SETTINGS_KEY, json.dumps(s, ensure_ascii=False))

    @contextmanager
    def _write_all(self):
        """主库与 agent_sessions.db 的跨库写事务：设置批量写 / 启用中途失败时两库一起回滚。"""
        with ExitStack() as stack:
            stack.enter_context(self.db.write())
            if self.agent_db is not None and self.agent_db is not self.db:
                stack.enter_context(self.agent_db.write())
            yield

    def agent_on(self, agent: str) -> bool:
        """这个逻辑 Agent 读不读：唯一策略（agent_ingest.policy）是唯一判定处。
        普通采集、远端 plan/diff/push、hook、工具链、模型输入、年报都走同一条逻辑决定。"""
        if agent not in AGENTS:
            return False
        return policy.effective_read(self.db, agent, sources_db=self.agent_db)

    def apply_agent_settings(self, updates: dict[str, bool]) -> None:
        """显式 agents.ingest.set：逐个逻辑 Agent 走既有设置入口，一次解决冲突并镜像两处旧状态。"""
        ing = getattr(self.app, "ingest", None)
        for agent, on in updates.items():
            src = source_id(f"agent:{agent}")
            if ing is not None and hasattr(ing, "set_switches") and ing.get_source(src) is not None:
                ing.set_switches(src, read_enabled=on)
                continue
            res = policy.set_user_decision(self.db, agent, on, sources_db=self.agent_db)
            emit_many = getattr(ing, "_emit_many", None)
            if callable(emit_many):
                emit_many(res["touched"], "settings")

    def enable(self, agents: "list[str] | None" = None, *, hooks: bool = False, platform: str = "core",
               control_only: bool = False) -> dict:
        """用户主动开启读其他 AI 工具的会话（Q11）：agents = 要读的工具（None = 全部）；打开模块、登记并打开这些工具的数据源行，其余工具保持关。
        hooks 默认 False：往别的工具配置里装会话结束回调是另一件事，要用户明说。已有的行只改开关，不删已读到的内容。"""
        want = list(AGENTS) if agents is None else list(agents)
        bad = [a for a in want if a not in AGENTS]
        if bad:
            raise ValueError(f"agent 取 {' / '.join(AGENTS)}，不认识：{', '.join(bad)}")
        ing = getattr(self.app, "ingest", None)
        out = {"enabled": want, "hooks": bool(hooks)}
        modules = getattr(self.app, "modules", None)
        # 模块开关、数据源行、策略和旧配置镜像共用一次事务：任一写入失败整体回滚，
        # 模块事件/需求同步的副作用也只随最外层提交派发。
        with self._write_all():
            st = self.settings()
            for agent in AGENTS:
                on = agent in want
                st["agents"][agent] = on
                if ing is not None and hasattr(ing, "register_source"):
                    src = source_id(f"agent:{agent}")
                    ing.register_source(src, platform=platform, origin_kind=ORIGIN_KIND)
                    ing.set_switches(src, read_enabled=on, sync_enabled=on)
                else:
                    policy.set_user_decision(self.db, agent, on, sync_enabled=on, sources_db=self.agent_db)
            st["hooks"] = bool(hooks)
            self._save(st)
            if control_only:
                out["agents"] = self._agent_controls()
            if modules is not None:
                modules.set(MODULE, True, user=True)
        return out

    @staticmethod
    def switched_on() -> bool:
        """后台功能总开关（policies/features.toml）：agent_ingest 或各采集的 ingest 关着就不读（游标不动、hook 不卸），开回来从原处接着读。"""
        return switches.on("agent_ingest") and switches.on("ingest")

    def local(self) -> bool:
        """Core 是否读这台机器的盘：设置里明说的为准；默认只在本机核上读——桌面系统（Mac / Windows）与 Linux 独立本机核
        （core_id 在 deploy_config.SOLO_NODES，见 D3/D4 的 linux-solo），服务器不读"""
        if "PYTEST_CURRENT_TEST" in os.environ and "PAM_AGENT_HOME" not in os.environ and self.h is None:
            return False  # 测试里起的 Core 不读、不改跑测试那个人的真实 ~/.claude 等
        v = self.settings()["local"]
        return bool(v) if v is not None else (sys.platform in ("darwin", "win32") or self.cfg.core_id in SOLO_NODES)

    def on(self) -> bool:
        return self.app.modules.enabled(MODULE)

    def token(self) -> str:
        tok = self.db.kv_get(TOKEN_KEY)
        if not tok:
            tok = secrets.token_urlsafe(24)
            self.db.kv_set(TOKEN_KEY, tok)
        return tok

    def identity_secret(self) -> str:
        """本 Core 的 identity HMAC secret：由 owner Core 生成并留在本机；plan 只下发给通过 subject_nodes 验证的设备。"""
        return aggregate.identity_secret(self.db)

    def aggregate(self, params: dict) -> dict:
        """匿名会话计量聚合（agents.ingest.aggregate）：校验、暂存与完成切换都走 aggregate.apply。"""
        return aggregate.apply(self.db, params, expected_device=None)

    @property
    def hook_dir(self) -> Path:
        return self.cfg.data_dir / "agent-hooks"

    # ---------- 写入 ----------
    def sink(self, rows: list[dict], platform: str = "core") -> int:
        """只要新增条数的调用方用这个（数据源页计数、测试）。返回 0 既可能是没受理，也可能是受理了但全是重复：
        要分清就用 accept()。"""
        return self.accept(rows, platform).added

    def accept(self, rows: list[dict], platform: str = "core", *, source: str | None = None, device_id: str | None = None,  # default-ok: 空批次要显式带来源，缺省=未知来源（按未归属处理，不放宽）
               conn=None) -> Accept:
        """observation 批量写入的受理入口（Scanner / publish / 工具链都走这里）：返回受理结果，不是新增条数。
        source 显式给出时按它做受理判断。一批可能一条观察都没有（只有 pending 变了的空批次），来源不能从 rows 反推。
        conn 给了就并进调用方的写事务（Scanner 用它把观察、解析状态和水位一起提交）。"""
        ing = getattr(self.app, "ingest", None)
        if ing is None or not hasattr(ing, "accept_observations"):  # 启动依赖是明确的：缺 ingest 服务不算已受理
            raise RuntimeError("agent_ingest 需要 ingest 服务（app.ingest）才能受理观察")
        groups: dict[str, list[dict]] = {}
        for r in rows:
            if r.get("text"):
                groups.setdefault(source_id(r["source"]), []).append(r)
        if source:  # 显式来源按摄取的数据源 id 归一（agent:claude → agent.claude_code）
            groups.setdefault(source_id(source), [])
        if len(groups) > 1:  # 混合来源：每个来源各自的受理结果，不能用总数让调用方丢掉被停的那部分
            out = Accept("committed", 0)
            for src, items in groups.items():
                a = self._accept_group(ing, src, items, platform, device_id, conn)
                out = Accept("deferred" if (out.deferred or a.deferred) else "committed", out.added + a.added, out.reason or a.reason)
            return out
        if not groups:
            return Accept("committed", 0)
        (src, items), = groups.items()
        return self._accept_group(ing, src, items, platform, device_id, conn)

    def _accept_group(self, ing, src: str, items: list[dict], platform: str, device_id: str | None, conn) -> Accept:
        """一个来源的一批：登记来源行后交给摄取写入原语（批次上限 200 条，同一事务由调用方决定）"""
        ing.register_source(src, platform=platform, origin_kind=ORIGIN_KIND)
        did = device_id or next((r.get("device_id") for r in items if r.get("device_id")), None)
        out = Accept("committed", 0)
        for i in range(0, max(len(items), 1), 200):
            a = ing.accept_observations(src, [_item(r) for r in items[i:i + 200]], device_id=did, conn=conn)
            out = Accept("deferred" if (out.deferred or a.deferred) else "committed", out.added + a.added, out.reason or a.reason)
        return out

    def publish_rows(self, rows: list[dict]) -> dict:
        """已解析好的观察批（agents.ingest.publish）：accepted 只从实际受理结果来，不是 len(rows)。
        混合来源的请求给每个来源的明确结果（sources），不让总新增数掩盖被停的那部分。"""
        ing = getattr(self.app, "ingest", None)
        if ing is None or not hasattr(ing, "accept_observations"):
            raise RuntimeError("agent_ingest 需要 ingest 服务（app.ingest）才能受理观察")
        groups: dict[str, list[dict]] = {}
        for r in rows:
            groups.setdefault(source_id(r["source"]), []).append(r)
        added = accepted = 0
        detail: dict[str, dict] = {}
        for src, items in groups.items():
            a = self._accept_group(ing, src, items, "core", None, None)
            added += a.added
            accepted += len(items) if a.committed else 0
            detail[src] = {"accepted": len(items) if a.committed else 0, "added": a.added}
            if a.deferred:
                detail[src]["deferred"] = a.reason
        out: dict = {"accepted": accepted, "added": added}
        if len(groups) > 1:
            out["sources"] = detail
        return out

    def observation_counts(self) -> dict[str, dict[str, int]]:
        try:
            rows = self.agent_db.all("SELECT source, kind, COUNT(*) AS n FROM agent_observations WHERE source GLOB 'agent.*' GROUP BY source, kind")
        except sqlite3.OperationalError as e:
            if not missing_table(e):
                raise
            return {}
        out: dict[str, dict[str, int]] = {}
        for r in rows:
            counts = out.setdefault(agent_of(r["source"]), {})
            counts[r["kind"]] = counts.get(r["kind"], 0) + r["n"]
        return out

    # ---------- hook ----------
    def hook_url(self) -> str:
        return f"http://127.0.0.1:{self.port or self.cfg.gw_port}{HOOK_PATH}"

    def apply_hooks(self) -> list[dict]:
        """按设置装 / 卸三家的 hook；只动这台机器上用过的 agent。
        要装时一律走 install（幂等 ensure）：只补缺的事件键，已有条目一条不动——老用户升级、新版多了钩子键时，
        原来那几条（我们装的、用户自己加的）都留着，不会被「当作没装 → 全量 uninstall」静默拆掉。
        只有显式关掉（设置里 hooks: false / 模块关 / 不在本机）、用户不再读这个工具、或这个工具已经不在这台机器上时才拆。"""
        want = self.on() and self.local() and self.hooks_wanted()
        decisions = policy.safe_evaluate_db(self.db, sources_db=self.agent_db)
        out = []
        if want and any(decisions.get(t, {}).get("read") and inject.present(t, self.h) for t in inject.TARGETS):
            inject.write_scripts(self.hook_dir, self.hook_url(), self.token())
        for t in inject.TARGETS:
            dec = decisions.get(t, {"read": False, "status": "blocked"})
            if want and dec["read"] and inject.present(t, self.h):
                out.append(inject.install(t, self.hook_dir, self.h, self.plat))
            elif want and dec["status"] == "blocked" and _hook_installed(t, self.h):
                # 设置 / 策略读不出来时只停读取，不把用户已有 hook 静默拆掉（与 hooks_wanted 的保守口径一致）。
                out.append({"target": t, "changed": False, "kept": True})
            else:
                out.append(inject.uninstall(t, self.h))
        return out

    def hooks_status(self) -> dict:
        return {t: {"present": inject.present(t, self.h), "installed": inject.installed(t, self.h), "config": str(inject.config_path(t, self.h))}
                for t in inject.TARGETS}

    async def h_hook(self, req: "web.Request") -> "web.Response":
        from aiohttp import web

        if not trust.allows(None, "this_machine", origin=trust.origin_of(req, self.app), page_ok=False):
            return web.json_response({"error": {"code": "denied", "message": "只接受本机 agent 的 hook"}}, status=403)
        tok = self.db.kv_get(TOKEN_KEY) or ""
        if not tok or not hmac.compare_digest(req.headers.get("X-Familiar-Hook-Token", ""), tok):
            return web.json_response({"error": {"code": "unauthorized", "message": "hook 令牌不对"}}, status=401)
        raw = await read_capped(req.content, MAX_HOOK_BODY)
        if len(raw) > MAX_HOOK_BODY:
            return web.json_response({"error": {"code": "too_large", "message": "hook 内容太大"}}, status=413)
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        agent = req.query.get("agent", "")
        if agent not in inject.TARGETS:
            return web.json_response({"error": {"code": "bad_request", "message": "agent 不认识"}}, status=400)
        task = asyncio.create_task(self.on_hook(agent, req.query.get("event", ""), body if isinstance(body, dict) else {}))
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)
        return web.json_response({"ok": True})

    async def on_hook(self, agent: str, event: str, body: dict) -> dict:
        """会话结束：读到最新、收尾这一会话（出 agent.project），发 agents.session_ended 给主动产出当「新材料」触发"""
        path = str(body.get("transcript_path") or body.get("transcriptPath") or "")
        src = owner(path, self.plat, self.h) if path else None
        if src is None or src.agent != agent:
            path = ""  # 只认发现表会产出的路径，hook 内容不能让 Core 去读任意文件
        sid = str(body.get("session_id") or body.get("conversation_id") or body.get("sessionId") or "")
        if not (self.on() and self.local() and self.agent_on(agent) and self.switched_on()):
            return {"observations": 0}
        async with self._lock:
            n = await bg.current().thread(self.scanner.session_end, agent, path or None, sid or None, kind="agent_ingest", name="agent_ingest.session_end")
        self.bus.emit(SESSION_ENDED, {"agent": agent, "session_id": sid, "event": event, "observations": n})
        return {"observations": n}

    # ---------- 后台 ----------
    async def scan_once(self, ids: list[str] | None = None, paths: set[str] | None = None, budget_s: float | None = SCAN_BUDGET_S,
                        quick: bool = False) -> dict:
        async with self._lock:
            stats = await self.app.job_manager.thread(self.scanner.scan, ids, budget_s, paths, quick,
                                                      kind="agent_ingest")  # 整盘读其他 agent 的会话：会跑很久，登记线程
        if paths is None:
            self.last_scan = {**stats, "at": time.time()}
        return stats

    async def hot_quick_scan(self) -> dict:
        """冷启动极速首拍（2026-12-15 / WP-1 1.4）：Core 一启动就只读最近 7 天、最多 15 个会话，1~2 秒出真实计数。
        为什么要有它：常规那一拍要等 START_DELAY_S（20 秒）才开始回填，导览第 1 步「设置 › 数据源」在这 20 秒里
        看不到任何真实 Agent，只能显示预制演示态；先拍这一下，第 1 步就有真数据。
        静默降级：关着 / 不在本机 / 总开关关 / 磁盘低水位 / 没有任何数据 / 读盘出错，一律什么都不做、不抛异常，
        不阻塞启动（这是 spawn 出去的独立任务），失败也不影响 20 秒后的常规回填。返回统计（测试与日志用）。"""
        t0 = time.monotonic()
        try:
            if not (self.on() and self.local() and self.switched_on()) or diskspace.blocked(self.app, "bulk_ingest"):
                return {"skipped": "off"}
            paths = await self.app.job_manager.thread(self.scanner.recent_paths, HOT_QUICK_DAYS, HOT_QUICK_SESSIONS, HOT_QUICK_WALK_S,
                                                      kind="agent_ingest")
            if not paths:
                return {"paths": 0, "elapsed_s": round(time.monotonic() - t0, 2)}
            stats = await self.scan_once(paths=set(paths), budget_s=HOT_QUICK_BUDGET_S, quick=True)
            dt = round(time.monotonic() - t0, 2)
            log.info("agent_ingest 极速首拍：%d 个会话文件、新 %d 个、%d 条观察，用时 %.2fs", len(paths), stats.get("changed", 0),
                     stats.get("observations", 0), dt)
            if stats.get("observations"):
                # 首屏（home.first_screen）收到就重拉：来源和条数变了（与 first_screen 自己去抖后发的同一个事件）
                self.bus.emit(HOME_UPDATED, {"change": "sources"})
            return {**stats, "paths": len(paths), "elapsed_s": dt}
        except Exception:  # 首拍失败不影响启动，也不影响 20 秒后的常规回填
            log.warning("agent_ingest 极速首拍失败（忽略，留给常规回填）", exc_info=True)
            return {"error": True, "elapsed_s": round(time.monotonic() - t0, 2)}

    def toolchain_rows(self) -> int:
        return self.sink(toolchain.rows({a: v for a, v in toolchain.collect(self.h).items() if self.agent_on(a)}))

    def watch_roots(self) -> list[Path]:
        out = []
        for s in SOURCES:
            if not self.agent_on(s.agent):
                continue
            for r in roots(s, self.plat, self.h):
                d = r.parent if s.fmt == "sqlite" else r
                if d.is_dir():
                    out.append(d)
        return out

    async def _watch(self, stop: asyncio.Event) -> None:
        """FSEvents（Mac）/ ReadDirectoryChangesW（Windows）：经 watchfiles（可选依赖）；没装就靠 HOT_EVERY_S 的 stat 轮询"""
        try:
            from watchfiles import awatch
        except ImportError:
            return
        dirs = self.watch_roots()
        if not dirs:
            return
        try:
            async for changes in awatch(*dirs, stop_event=stop, debounce=2000, recursive=True):
                for _, p in changes:
                    p = re.sub(r"-(wal|shm|journal)$", "", p)
                    if owner(p, self.plat, self.h) is not None:
                        self._changed.add(p)
                if self._changed:
                    self._wake.set()
        except (OSError, RuntimeError) as e:
            log.warning("agent_ingest：文件监听停了（%s），改用轮询", type(e).__name__)

    def _hot(self) -> set[str]:
        cutoff = time.time() - 2 * 3600
        return {r["path"].split("#")[0] for r in self.agent_db.all("SELECT path FROM agent_ingest_files WHERE mtime > ? AND path NOT LIKE '%#%' AND path NOT LIKE 'node:%'", (cutoff,))}

    # ---------- 拍式循环（登记名 agent_ingest）----------
    def start(self, jm, stop: asyncio.Event, port: int | None = None):
        """登记到任务管理器：先立刻 spawn 一次极速首拍（最近 7 天 Top 15 会话，1~2 秒，失败静默），
        再等 START_DELAY_S 开始常规那一拍；每拍做「hook 对账 + 读变化的 / 整盘扫一遍」，之后等 HOT_EVERY_S（扫了一半按历史回读的建议）或被 _wake 叫醒。"""
        self.port, self._stop = port, stop
        self._watcher: asyncio.Task | None = None
        self._last_full = self._last_tool = 0.0
        self._hooks_applied: tuple | None = None
        # 极速首拍：不占 beat 的 first_delay_s（那个 20 秒留给全量回填），启动就走；独立任务，不阻塞 serve。
        # quiet=True：命令行 / 没有事件循环时直接跳过（那两种场景没人等首屏）。
        bg.spawn(self.hot_quick_scan(), name="agent_ingest.hot_quick_scan", quiet=True)
        return jm.loop("agent_ingest", self.beat, every_s=HOT_EVERY_S, first_delay_s=START_DELAY_S, stop=stop, wake=self._wake, on_exit=self._exit)

    async def beat(self) -> float:
        """一拍。出错：交给登记记一笔，下一拍再来。返回下一拍等多久。"""
        try:
            active = self.on() and self.local()
            key = (active, self.settings()["hooks"], tuple(sorted(self.settings()["agents"].items())))
            if key != self._hooks_applied:
                await self.app.job_manager.thread(self.apply_hooks, kind="agent_ingest")
                self._hooks_applied = key
            if active and self.switched_on() and not diskspace.blocked(self.app, "bulk_ingest"):  # 低水位 / 总开关关着：这一轮不读，游标不动（hook 不卸），开回来接着读
                if self._watcher is None:
                    self._watcher = bg.spawn(self._watch(self._stop), name="agent_ingest.watch")
                now = time.time()
                if now - self._last_tool > TOOLCHAIN_EVERY_S:
                    await self.app.job_manager.thread(self.toolchain_rows, kind="agent_ingest")
                    self._last_tool = now
                if now - self._last_full > FULL_EVERY_S or self.last_scan.get("partial"):
                    await self.scan_once()
                    self._last_full = now if not self.last_scan.get("partial") else self._last_full
                else:
                    paths, self._changed = (self._changed or set()), set()
                    if not paths and (self._watcher.done()):
                        paths = await self.app.job_manager.thread(self._hot, kind="agent_ingest")
                    if paths:
                        await self.scan_once(paths=paths)
        finally:
            self._wake.clear()
        return history.advice(self.app)["wait_ms"] / 1000 if self.last_scan.get("partial") else HOT_EVERY_S

    def _exit(self) -> None:
        if self._watcher:
            self._watcher.cancel()
            self._watcher = None

    # ---------- 状态 ----------
    def _read_stats(self, key, compute):
        """仅在重叠调用期间用同一只读连接比较 data_version，不占读池或写锁（pam.db 与 agent_sessions.db 任一变都刷新）。"""
        pool = self.db._readers
        if pool is None or self.db.in_write() or getattr(self.db._tl, "snap", None) is not None:
            return compute()
        with self._probe_lock:
            self._probe_users += 1
        try:
            try:
                with self._probe_lock:
                    if self._probe is None:
                        uri = self.db.path.absolute().as_uri() + "?mode=ro"
                        self._probe = sqlite3.connect(uri, uri=True, timeout=0, check_same_thread=False)
                    version = self._probe.execute("PRAGMA data_version").fetchone()[0]
                    apath = getattr(self.agent_db, "path", None)
                    aversion = None
                    if apath is not None and apath.exists() and str(apath) != str(self.db.path):
                        if getattr(self, "_probe_agent", None) is None:
                            self._probe_agent = sqlite3.connect(apath.absolute().as_uri() + "?mode=ro", uri=True, timeout=0, check_same_thread=False)
                        aversion = self._probe_agent.execute("PRAGMA data_version").fetchone()[0]
            except sqlite3.OperationalError:
                return compute()
            return self._stats.run((key, pool, version, aversion), compute)
        finally:
            with self._probe_lock:
                self._probe_users -= 1
                if not self._probe_users and self._probe is not None:
                    self._probe.close()
                    self._probe = None
                    pa = getattr(self, "_probe_agent", None)
                    if pa is not None:
                        pa.close()
                        self._probe_agent = None

    def list_progress(self, keys: set[tuple[str, str | None]]) -> dict:
        return self._read_stats(frozenset(keys), lambda: self.remote.progress_many(keys))

    def _status_counts(self):
        return self.scanner.counts(), self.observation_counts(), self.remote.progress_many({(agent, None) for agent in AGENTS})

    def _agent_controls(self) -> list[dict]:
        """只读取有效策略。设置回执在同一写事务中取值，不借统计读槽。"""
        decisions = policy.safe_evaluate_db(self.db, sources_db=self.agent_db)
        return [{"agent": a, "name": NAMES.get(a, a), "enabled": bool(decisions[a]["read"]), "source_policy": decisions[a]}
                for a in AGENTS]

    def status(self) -> dict:
        counts, obs, progress = self._read_stats("status", self._status_counts)
        with self.db.snapshot():
            s = self.settings()
            local = self.local()
            agents = self._agent_controls()
        for row in agents:
            agent = row["agent"]
            srcs = [x for x in SOURCES if x.agent == agent]
            found = [str(r) for x in srcs for r in roots(x, self.plat, self.h) if r.exists()] if local else []
            current = progress[agent, None]
            row.update({"found": found, "files": (counts.get(agent) or {}).get("files", 0), "observations": dict(obs.get(agent, {})),
                        "last_read_at": (counts.get(agent) or {}).get("last_read_at"), "progress": dict(current),
                        "progress_text": self.remote.progress_text(current)})
        return {"local": local, "hooks": {"enabled": s["hooks"], "targets": self.hooks_status()}, "agents": agents,
                "last_scan": self.last_scan, "home": str(self.h or home()),
                "source_policy": {"unresolved": [],
                                  "blocked": [row["agent"] for row in agents if row["source_policy"]["status"] == "blocked"]}}


def routes(app) -> "list[Route]":
    from ..base.rpc_base import Field, RpcError, Schema, need

    def svc() -> AgentIngest:
        return app.agent_ingest

    async def status(p: dict, conn: "Conn | None") -> dict:
        # 按工具分组的进度、文件计数、观察计数：放登记线程，不占事件循环
        return await bg.current().thread(svc().status, kind="agent_ingest_view", name="agents.ingest.status")

    async def set_(p: dict, conn: "Conn | None") -> dict:
        control_only = p.get("control_only", False)
        if not isinstance(control_only, bool):
            raise RpcError("bad_request", "control_only 取 true / false")
        if "hooks" in p and not isinstance(p["hooks"], bool):
            raise RpcError("bad_request", "hooks 取 true / false")
        if p.get("local") is not None and not isinstance(p["local"], bool):
            raise RpcError("bad_request", "local 取 true / false / null（自动）")
        if "agents" in p:
            if not isinstance(p["agents"], dict) or any(k not in AGENTS or not isinstance(v, bool) for k, v in p["agents"].items()):
                raise RpcError("bad_request", f"agents 是 {{agent: true/false}}，agent 取 {' / '.join(AGENTS)}")

        def update() -> dict:
            ai = svc()
            with ai._write_all():
                s = ai.settings()
                s.update({k: p[k] for k in ("hooks", "local") if k in p})
                if "agents" in p:
                    s["agents"].update(p["agents"])
                    ai.apply_agent_settings(p["agents"])
                ai._save(s)
                out = {"agents": ai._agent_controls()} if control_only else {}
            out["applied"] = ai.apply_hooks()
            return out

        app.bus.bind_loop()
        out = await bg.current().thread(update, kind="agent_ingest", name="agent_ingest.set")
        if control_only:
            return {"agents": out["agents"], "applied": out["applied"]}
        return {**await status({}, conn), "applied": out["applied"]}

    async def enable(p: dict, conn: "Conn | None") -> dict:
        """首次引导 / 设置里「读其他 AI 工具的会话」：agents 给数组 = 只读这几个，省略或 "all" = 全部；hooks 默认不装"""
        a = p.get("agents", "all")
        if a == "all":
            a = None
        elif not isinstance(a, list) or not all(isinstance(x, str) for x in a):
            raise RpcError("bad_request", f"agents 取 \"all\" 或数组（agent 取 {' / '.join(AGENTS)}）")
        if "hooks" in p and not isinstance(p["hooks"], bool):
            raise RpcError("bad_request", "hooks 取 true / false")
        control_only = p.get("control_only", False)
        if not isinstance(control_only, bool):
            raise RpcError("bad_request", "control_only 取 true / false")
        app.bus.bind_loop()
        try:
            out = await bg.current().thread(lambda: svc().enable(a, hooks=bool(p.get("hooks", False)), control_only=control_only),
                                            kind="agent_ingest", name="agent_ingest.enable")
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None
        hooks = await bg.current().thread(svc().apply_hooks, kind="agent_ingest", name="agent_ingest.apply_hooks")
        if control_only:
            return {"agents": out["agents"], "enabled": out["enabled"], "hooks": out["hooks"], "applied": hooks}
        full = await status({}, conn)
        return {"local": full["local"], "agents": full["agents"], "last_scan": full["last_scan"], "home": full["home"],
                "enabled": out["enabled"], "hooks": out["hooks"], "applied": hooks}

    async def scan(p: dict, conn: "Conn | None") -> dict:
        if not svc().local():
            raise RpcError("unavailable", "这台 Familiar 不读本机的 agent 会话（不是这台电脑上的 Familiar）；由节点推送")
        ids = None
        if p.get("agent"):
            ids = [s.id for s in SOURCES if s.agent == p["agent"]]
            if not ids:
                raise RpcError("bad_request", f"agent 取 {' / '.join(AGENTS)}")
        return await svc().scan_once(ids)

    def node(p: dict, conn: "Conn | None") -> str:
        need(p, "device_id")
        nid = str(p["device_id"])
        if conn is not None and nid not in trust.subject_nodes(conn):  # 登录时带的设备 id 就是认证主体（Windows 壳不单独 node.register）
            raise RpcError("forbidden", f"设备 {nid} 不是这条连接登记的节点")
        return nid

    def remote_call(fn):
        async def call(p: dict, conn: "Conn | None") -> dict:
            nid = node(p, conn)
            try:
                return await bg.current().thread(fn, p, nid, kind="agent_ingest", name="agent_ingest.remote_call")
            except ValueError as e:
                raise RpcError("bad_request", str(e)) from None
            except LookupError as e:
                raise RpcError("not_found", str(e)) from None
        return call

    async def plan(p: dict, conn: "Conn | None") -> dict:
        """agents.ingest.plan 的既有响应加上 identity_secret（只下发给通过 subject_nodes 的当前设备）。"""
        nid = node(p, conn)
        try:
            out = await bg.current().thread(lambda: svc().remote.plan(p, nid), kind="agent_ingest",
                                            name="agent_ingest.plan")
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None
        except LookupError as e:
            raise RpcError("not_found", str(e)) from None
        if not isinstance(out, dict):
            return out
        return {**out, "identity_secret": svc().identity_secret()}

    aggregate_schema = Schema(fields={
        "device_id": Field("json", required=True),
        "year": Field("json", required=True),
        "timezone": Field("json", required=True),
        "parser_version": Field("json", required=True),
        "generation": Field("json", required=True),
        "complete": Field("json", required=True),
        "coverage": Field("json", required=True),
        "sessions": Field("json", required=True),
    }, strict=True)

    async def aggregate_call(p: dict, conn: "Conn | None") -> dict:
        nid = node(p, conn)
        request = {
            "device_id": p["device_id"],
            "year": p["year"],
            "timezone": p["timezone"],
            "parser_version": p["parser_version"],
            "generation": p["generation"],
            "complete": p["complete"],
            "coverage": p["coverage"],
            "sessions": p["sessions"],
        }
        try:
            result = await bg.current().thread(lambda: aggregate.apply(svc().db, request, expected_device=nid),
                                               kind="agent_ingest", name="agents.ingest.aggregate")
            return {
                "ok": result["ok"],
                "device_id": result["device_id"],
                "year": result["year"],
                "generation": result["generation"],
                "complete": result["complete"],
                "accepted": result["accepted"],
                "added": result["added"],
                "staged": result["staged"],
                "active": result["active"],
                "sources": result["sources"],
                "active_generations": result["active_generations"],
                "idempotent": result["idempotent"],
            }
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None

    async def publish(p: dict, conn: "Conn | None") -> dict:
        need(p, "device_id", "items")
        nid, items = node(p, conn), p["items"]
        if not isinstance(items, list) or len(items) > MAX_PUBLISH:
            raise RpcError("bad_request", f"items 是数组，单次最多 {MAX_PUBLISH} 条")
        rows = []
        for it in items:
            src = str(it.get("source") or "") if isinstance(it, dict) else ""
            if not isinstance(it, dict) or it.get("kind") not in KINDS or not src.startswith(("agent:", "agent.")) or agent_of(src) not in AGENTS \
                    or not isinstance(it.get("text"), str) or not (it.get("content_hash") or it.get("dedup_key")):
                raise RpcError("bad_request", "每条要有 source（agent.<agent> 或 agent:<agent>）、kind（agent.*）、text、content_hash 或 dedup_key")
            rows.append({**it, "device_id": nid})
        res = svc().publish_rows(rows)
        if "sources" in res:
            return {"accepted": res.get("accepted", 0), "added": res.get("added", 0), "sources": res["sources"]}
        return {"accepted": res.get("accepted", 0), "added": res.get("added", 0)}

    return [
        Route("agents.ingest.status", status, owner="U11-ingest", kind="read", audience="client"),
        Route("agents.ingest.set", set_, owner="U11-ingest", kind="write", audience="client"),
        Route("agents.ingest.enable", enable, owner="U11-ingest", kind="write", audience="client"),
        Route("agents.ingest.scan", scan, owner="U11-ingest", kind="write", audience="internal", category="ops"),
        Route("agents.ingest.publish", publish, owner="U11-ingest", kind="write", audience="internal", category="ops"),
            Route("agents.ingest.aggregate", aggregate_call, owner="U11-ingest", kind="write", audience="client",
                  params_schema=aggregate_schema),
            Route("agents.ingest.plan", plan, owner="U11-ingest", kind="read"),
            Route("agents.ingest.diff", remote_call(lambda p, nid: svc().remote.diff(p, nid)), owner="U11-ingest", kind="write"),
            Route("agents.ingest.push", remote_call(lambda p, nid: svc().remote.push(p, nid)), owner="U11-ingest", kind="write")]


__all__ = ["AgentIngest", "routes", "SESSION_ENDED", "HOOK_PATH", "BY_ID"]


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("agent_ingest.start", "U11-ingest", "background", lambda app, ctx: app.agent_ingest.start(ctx.jm, ctx.stop, ctx.port), kind="loop", needs_gateway=True)]
