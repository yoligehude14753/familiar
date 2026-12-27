# 功能模块开关（docs/design/modules.md）：REGISTRY.toml 登记每个可选功能拥有什么；Core 各处只问 app.modules.enabled(id) / owner_of_*()。
# 生效顺序（来源分层，layered_value 一处算）：注册表 default < config.toml [modules] < 无限制模式派生层 < 用户选择（kv modules.overrides，modules.set 写，带代次）。
# 派生层不落库，由 policies/edition.toml 现值算出：无限制模式开着时高敏手机能力（注册表 sensitive）和它们依赖的模块算开；
# 打开无限制模式之前做的用户选择在它开着期间被盖住（一次开全，用户 11-30），关掉后原样回来。
# 无限制模式的切换（edition.set、直接改文件、哪个进程都一样）由 sync_edition 比较「上次记下的值」（kv modules.edition_seen）发现，只结算一次。
# 关掉模块不删数据：RPC 回 module_disabled、工具不下发、提示块不拼、作业不调度（tasks 行不动）、HTTP 404；打开立刻恢复，不用重启。
# 已下线的模块（RETIRED_MODULES，D7：日记）注册表里留着只为旧库/旧端读得懂：永远 hidden、用户打不开，老库残留的开关初始化时清掉。
# 工具级开关（D4，同一套）：config.toml [modules.tools] → kv modules.tool_overrides（modules.set {"tool": ...} 写）；键是显示名（file.write）或组名（file）。
# 用法：app.modules.enabled("feed")；app.modules.owner_of_rpc("feed.list") -> "feed"；app.modules.set("feed", False) -> {"changed": [...]}；app.modules.set_tool("file.write", False)
from __future__ import annotations

import copy
import json
import logging
import sqlite3
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from .. import edition
from ..base import respath
from ..conf import group_variant

if TYPE_CHECKING:
    from ..app import App
    from ..base.toolfail import Fail

log = logging.getLogger("pam.modules")

REGISTRY = respath.pkg_file("modules", "REGISTRY.toml")
KV_KEY = "modules.overrides"  # 用户选择的值 {id: bool}（格式和改造前一样，旧版本读得懂）
EPOCHS_KEY = "modules.choice_epochs"  # 每条用户选择是在第几代无限制模式里做的 {id: int}；没有记录的（改造前的旧条目）算第 0 代
EDITION_MARK_KEY = "modules.edition_seen"  # 各进程共用的「上次结算过的无限制模式」{"unrestricted": bool, "epoch": int}；epoch 每次从关切到开加一
TOOL_KV_KEY = "modules.tool_overrides"  # 工具级开关的运行时覆盖：{显示名或组名: bool}
# 已下线的功能模块（D7 彻底封死日记）：注册表里留着只为旧库/旧端读得懂，界面不给看、用户也打不开；
# 老库里残留的用户选择在 Modules 初始化时清掉，按注册表默认（关）算——这就是 NEW-07「老机升级漏日记」的根。
RETIRED_MODULES = frozenset({"diaries"})
EVENT = "modules.updated"
OWN_KEYS = ("rpc", "tools", "jobs", "job_ids", "http", "prompts", "search", "proactive", "events")
CLIENT_KEYS = ("nav", "cards", "routes")
GROUPS = ("main", "assistant", "background", "sources", "models", "security", "appearance")  # 用途组（用户 11-12 定的 B 方案，设置根页同一套）：主功能 / 助理能力 / 后台与主动 / 数据来源 / 模型与算力 / 安全与隐私 / 外观与人格
EXPERIMENT = "experiment"  # 默认关的都在折叠的「实验」组（T-524）：不在支持范围内，打开前端上先确认
CACHE_S = 1.0  # 覆盖值的进程内缓存：daemon / serve 两个进程各自读 kv，最多晚 1 秒看到对方的修改
STOP_ACTIONS = frozenset({"stop", "cancel", "kill"})  # 方法名最后一段是这些的（browser.stop、phone.tasks.stop、workflows.stop…）模块关着也放行
# 通用入口按用途归模块（DEC-20，T-108）
ACCOUNTS_DEVICE_WRITES = frozenset({"contacts.create", "contacts.update", "contacts.delete"})
# 高敏手机能力 → 它管的设备命令 / 手机上报的数据源 / Core 工具动作：单一事实来源是 sensitive.toml，各处闸门都问 sensitive_owner(kind, name)。
# 关模块时 Core 自己停掉在跑的手机任务（modules/halt.py），resume 只由 Core 直接发给手机（phone_use），不经工具层。
SENSITIVE_TABLE = respath.pkg_file("modules", "sensitive.toml")
SENSITIVE_KINDS = {"command": "commands", "source": "sources", "tool": "tools"}


def load_sensitive(path: Path = SENSITIVE_TABLE) -> dict[str, dict[str, tuple[str, ...]]]:
    """{模块 id: {"commands": (...), "sources": (...), "tools": (...)}}；同一个名字登记给两个模块直接报错（归属必须唯一）。"""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    table: dict[str, dict[str, tuple[str, ...]]] = {}
    seen: dict[tuple[str, str], str] = {}
    for module_id, entry in raw.items():
        table[module_id] = {key: tuple(entry.get(key, ())) for key in SENSITIVE_KINDS.values()}
        for key, names in table[module_id].items():
            for entry_name in names:
                if (key, entry_name) in seen:
                    raise ValueError(f"sensitive.toml：{key} {entry_name} 同时登记给了 {seen[(key, entry_name)]} 和 {module_id}")
                seen[(key, entry_name)] = module_id
    return table


SENSITIVE = load_sensitive()
# 设备命令 → 模块（从 sensitive.toml 生成），和 Android 端 PhoneModules.commandModules 逐条一致（tests/test_phone_modules.py 核对）
PHONE_COMMAND_MODULE = {command: module_id for module_id, entry in SENSITIVE.items() for command in entry["commands"]}


def sensitive_owner(kind: str, name: str) -> str | None:
    """kind = command（设备命令）/ source（device.data.publish 的来源）/ tool（工具显示名「工具.动作」）：归哪个高敏模块，不归返回 None。
    tool 的登记项以 "." 结尾时按前缀认（phone.task. 管 phone.task.tap）。"""
    key = SENSITIVE_KINDS[kind]
    for module_id, entry in SENSITIVE.items():
        names = entry[key]
        if kind == "tool" and _match(names, name):
            return module_id
        if kind != "tool" and name in names:
            return module_id
    return None


DEVICE_NEUTRAL = frozenset({"notify", "device.info", "echo"})
DEVICE_PLATFORM = {"macos": "computer_use", "windows": "computer_use", "linux": "computer_use", "android": "phone"}
MAC_COMMANDS = frozenset({"computer", "system", "window", "fs", "file"})
LOCAL_COMMANDS = MAC_COMMANDS
MESSAGE_CHANNEL = {"email": "mail_send", "sms": "phone_sms"}
MAIL_SEND_ACTIONS = frozenset({"draft", "send", "reply", "forward"})
MAIL_SEND_COMMANDS = frozenset({"email.send"})


def grant_channel(a: dict) -> str:
    """这次放权的渠道：给了 channel 用它；只给收件人且全是邮箱地址就是 email；其余空。"""
    ch = str(a.get("channel") or "").strip().lower()
    ch = {"mail": "email"}.get(ch, ch)
    rec = a.get("recipient")
    if ch or not rec:
        return ch
    recs = rec if isinstance(rec, list) else str(rec).replace(";", ",").split(",")
    recs = [str(r).strip() for r in recs if str(r).strip()]
    return "email" if recs and all("@" in r for r in recs) else ""


@dataclass(frozen=True)
class Spec:
    id: str
    name_zh: str
    name_en: str
    summary_zh: str = ""
    summary_en: str = ""
    core: bool = False
    default: bool = True
    requires: tuple[str, ...] = ()
    platforms: tuple[str, ...] = ()  # 只在这些端上有用（android / macos / windows / linux / web）；空 = 各端都有
    hidden: bool = False  # 功能没做完：关着时不进 public()（用户和助理都看不到、改不了），已经开着的（老用户配置过）照常显示，能关；代码和数据保留，config.toml [modules] 照样能开
    group: str = "appearance"  # 功能开关页的用途组（GROUPS）；默认关的一律是 experiment，不看这里（sensitive 的除外）
    sensitive: bool = False  # 高敏手机能力：默认关但不是实验项，照 group 显示；无限制模式开着时由派生层打开（Modules.derived_ids、layered_value）
    edition: str = "any"  # 只在哪一版里登记（standard / enterprise）；"any" = 两版都有。standard 下企业版条目整条不进清单
    owns: dict = field(default_factory=dict)
    client: dict = field(default_factory=dict)


def load_registry(path: Path = REGISTRY) -> list[Spec]:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    out = []
    for m in raw.get("module", []):
        scope = str(m.get("edition") or "any")  # 登记表的版本门控（WP-01）：standard 下 edition = "enterprise" 的条目整条剔除
        if not edition.allows(scope):
            continue  # 不进清单 = 不进 modules.list = 前端没有入口、界面上没有文案；代码也不装配
        owns = {k: tuple(m.get("owns", {}).get(k, ())) for k in OWN_KEYS}
        client = {k: tuple(m.get("client", {}).get(k, ())) for k in CLIENT_KEYS}
        default, sensitive = bool(m.get("default", True)), bool(m.get("sensitive", False))
        if sensitive and default:
            raise ValueError(f"模块 {m['id']}：sensitive = true 要和 default = false 一起写")
        out.append(Spec(id=m["id"], name_zh=m["name_zh"], name_en=m["name_en"], summary_zh=m.get("summary_zh", ""), summary_en=m.get("summary_en", ""),
                        core=bool(m.get("core", False)), default=default, requires=tuple(m.get("requires", ())),
                        platforms=tuple(m.get("platforms", ())), hidden=bool(m.get("hidden", False)), edition=scope, owns=owns, client=client,
                        sensitive=sensitive, group=str(m.get("group") or "appearance") if default or sensitive else EXPERIMENT))
    # 构建变体门控（PAM_GROUP=0，conf/group_variant.py）：Group 那 5 个模块整条不进清单 ——
    # modules.list 里没有，前端就没有入口和文案；它们的 RPC / HTTP / 事件也不装配（那三处的门控在各自的装配口）。
    return group_variant.filter_specs(out)


def _unrestricted() -> bool:
    from ..conf import edition as edition_switch  # 注意：这个是「无限制模式」开关，不是 pam.edition（版本门控），两者无关

    return edition_switch.unrestricted()


def _match(patterns: tuple[str, ...], name: str) -> bool:
    return any(name.startswith(p) if p.endswith(".") else name == p for p in patterns)


def _match_tool(patterns: tuple[str, ...], name: str) -> bool:
    """tools 键：以 "." 结尾按前缀；否则是组名，管组本身和它的动作（"feed" 管 feed、feed.list）。"""
    return any(name.startswith(p) if p.endswith(".") else (name == p or name.startswith(p + ".")) for p in patterns)


_OWNER_MEMO_MAX = 8192


def _block_paths(unit_ids: tuple[str, ...]) -> set[str]:
    """prompts/REGISTRY.toml 的单元 id -> 相对 prompts/ 去掉 .md 的路径（blocks/shared/soul、feed_discuss…）。"""
    from ..base import design

    by_id = {u["id"]: u for u in design.registry()}
    return {by_id[u]["path"].removesuffix(".md") for u in unit_ids if u in by_id}


class Modules:
    def __init__(self, app: "App", db, cfg, bus, specs: list[Spec] | None = None):
        self.app, self.db, self.cfg, self.bus = app, db, cfg, bus
        self._owner_memo: dict[tuple[str, str], str | None] = {}
        self.specs = {s.id: s for s in (specs or load_registry())}
        self._cache: tuple[float, dict] = (0.0, {})
        self._tool_cache: tuple[float, dict] = (0.0, {})
        self._blocks: dict[str, set[str]] | None = None
        self._choice_epoch_cache: tuple[float, dict] = (0.0, {})
        self._edition_seen: tuple[bool, int] | None = None  # 本进程上次结算过的 (unrestricted, epoch)；None = 还没看过
        self._edition_syncing = False
        self._forget_retired()

    @property
    def specs(self) -> dict[str, Spec]:
        return self._specs

    @specs.setter
    def specs(self, value: dict[str, Spec]) -> None:
        """换注册表就丢掉归属索引（_owner 的结果只由注册表决定）。"""
        self._specs = value
        self._owner_memo = {}
        self._derived_memo: frozenset[str] | None = None

    # ---------- 开关 ----------
    def configured(self, mid: str) -> bool:
        """最底下两层：注册表默认 → config.toml [modules]。不看无限制模式（派生层在 layered_value），也不看用户选择。"""
        s = self.specs[mid]
        on = s.default
        conf = getattr(self.cfg, "modules", {}) or {}
        if mid in conf:
            on = bool(conf[mid])
        return on

    def derived_ids(self) -> frozenset[str]:
        """无限制模式开着时派生层打开的模块：高敏手机能力和它们依赖链上的非基础模块（phone）。只由注册表决定，换 specs 时重算。"""
        if self._derived_memo is None:
            ids = set(self.sensitive_ids())
            for mid in list(ids):
                ids.update(r for r in self.requirements(mid) if not self.specs[r].core)
            self._derived_memo = frozenset(ids)
        return self._derived_memo

    def choice_epochs(self) -> dict[str, int]:
        writing = self.db.in_write()
        at, val = self._choice_epoch_cache
        if not writing and time.monotonic() - at < CACHE_S:
            return val
        try:
            val = {k: int(v) for k, v in json.loads(self.db.kv_get(EPOCHS_KEY) or "{}").items()}
        except (ValueError, TypeError, AttributeError):
            val = {}
        if not writing:
            self._choice_epoch_cache = (time.monotonic(), val)
        return val

    def layered_value(self, mid: str, edition_state: tuple[bool, int]) -> bool:
        """一个模块自己的开关（不看依赖），按来源分层算：用户选择 > 无限制模式派生层 > config.toml > 注册表默认。
        唯一的例外是「一次开全」：无限制模式开着时，派生层模块上早于这一代无限制模式的用户选择被盖住（关掉无限制模式后原样回来）。"""
        unrestricted, epoch = edition_state
        derived_on = unrestricted and mid in self.derived_ids()
        user_choices = self.overrides()
        if mid in user_choices:
            covered_by_unrestricted = derived_on and self.choice_epochs().get(mid, 0) < epoch
            if not covered_by_unrestricted:
                return user_choices[mid]
        if derived_on:
            return True
        return self.configured(mid)

    # ---------- 无限制模式切换的发现与结算 ----------
    def edition_state(self) -> tuple[bool, int]:
        """当前 (unrestricted, epoch)。每次开关查询都经这里：发现 policies/edition.toml 和上次看到的不一样（edition.set、直接改文件、
        别的进程改的）就补一次结算（_sync_edition）。结算中（发 modules.updated 时观察者回头查开关）不重入。"""
        current_unrestricted = _unrestricted()
        if self._edition_seen is None:
            self._edition_seen = self._load_edition_mark(current_unrestricted)
        elif self._edition_seen[0] != current_unrestricted and not self._edition_syncing:
            self._sync_edition(current_unrestricted)
        return self._edition_seen

    def _read_edition_mark(self) -> tuple[bool, int] | None:
        try:
            raw = json.loads(self.db.kv_get(EDITION_MARK_KEY) or "null")
            return (bool(raw["unrestricted"]), int(raw["epoch"])) if isinstance(raw, dict) else None
        except (ValueError, TypeError, KeyError, AttributeError):
            return None

    def _write_edition_mark(self, mark: tuple[bool, int]) -> None:
        try:
            self.db.kv_set(EDITION_MARK_KEY, json.dumps({"unrestricted": mark[0], "epoch": mark[1]}))
        except (sqlite3.DatabaseError, TypeError, ValueError):  # 写不进库（只读库、关闭中）时本进程照旧按内存里的标记算，下次切换再写
            log.warning("记无限制模式标记失败", exc_info=True)

    def _advanced_mark(self, current_unrestricted: bool, previous: tuple[bool, int]) -> tuple[bool, int]:
        """切到 current_unrestricted 之后的标记。别的进程已经结算过这次切换（kv 里已是新值）就沿用它的代次，不重复加一。"""
        stored = self._read_edition_mark()
        # 切到开必须是更新的一代（别把自己上一轮留下的旧「开」当成别人刚结算的）；切到关不加代次，同代即可
        already_settled_elsewhere = stored is not None and stored[0] == current_unrestricted and (
            stored[1] > previous[1] if current_unrestricted else stored[1] >= previous[1])
        if already_settled_elsewhere:
            return stored
        base_epoch = max(previous[1], stored[1] if stored else 0)
        advanced = (current_unrestricted, base_epoch + 1 if current_unrestricted else base_epoch)
        self._write_edition_mark(advanced)
        return advanced

    def _load_edition_mark(self, current_unrestricted: bool) -> tuple[bool, int]:
        """本进程第一次查开关：kv 里没有标记（新装或刚升级）就记下当前值、第 0 代，旧的 modules.overrides 条目没有代次 = 第 0 代，照常生效。
        进程没跑时文件被改过（标记和现值不同）就按切换算代次；这时 App 还在启动，作业和事件由启动流程自己按新值建，不在这里结算。"""
        stored = self._read_edition_mark()
        if stored is None:
            # 不在这里落库：只读查一次开关不该给新目录写行（test_app_wiring）；第一次真正切换时 _advanced_mark 才写，各进程在那之前都按第 0 代算，结果一致
            return (current_unrestricted, 0)
        if stored[0] == current_unrestricted:
            return stored
        return self._advanced_mark(current_unrestricted, stored)

    def _sync_edition(self, current_unrestricted: bool) -> list[str]:
        """切换前的开关按旧标记算，标记推进到新值后 _settle 一次（同步作业、停掉变成关着的模块在做的事、发 modules.updated）。"""
        self._edition_syncing = True
        try:
            previous = self._edition_seen
            before = self._flags_under(previous)
            self._edition_seen = self._advanced_mark(current_unrestricted, previous)
            log.info("无限制模式变为%s（第 %d 代），结算模块开关", "开" if current_unrestricted else "关", self._edition_seen[1])
            return self._settle(before)[1]
        finally:
            self._edition_syncing = False

    def sync_edition(self) -> list[str]:
        """主动检查一次无限制模式有没有变（edition.set 写完文件后调），变了就结算；没变（重复 set 同一个值）什么都不做。返回实际变了的模块。"""
        current_unrestricted = _unrestricted()
        if self._edition_seen is None:
            self._edition_seen = self._load_edition_mark(current_unrestricted)
            return []
        if self._edition_seen[0] == current_unrestricted or self._edition_syncing:
            return []
        return self._sync_edition(current_unrestricted)

    def overrides(self) -> dict[str, bool]:
        writing = self.db.in_write()
        at, val = self._cache
        if not writing and time.monotonic() - at < CACHE_S:
            return val
        try:
            val = {k: bool(v) for k, v in json.loads(self.db.kv_get(KV_KEY) or "{}").items() if k in self.specs}
        except (ValueError, AttributeError):
            val = {}
        if not writing:
            self._cache = (time.monotonic(), val)
        return val

    def _forget_retired(self) -> None:
        """初始化时清掉已下线模块（RETIRED_MODULES）在库里残留的用户选择：modules.overrides / modules.choice_epochs。
        没有脏键不写库（全新的库构造时一行都不落，test_app_wiring 的 test_construct_does_not_seed_or_migrate）。
        两个键各自写全（字面量 + 完整一段）：表属主扫描要静态看出 kv 前缀（modules.），用变量或 helper 传参它会算成「解析不出前缀」。"""
        try:
            raw = json.loads(self.db.kv_get("modules.overrides") or "{}")
        except (ValueError, AttributeError):
            raw = {}
        if isinstance(raw, dict) and (set(raw) & RETIRED_MODULES):
            kept = {k: v for k, v in raw.items() if k not in RETIRED_MODULES}
            self.db.kv_set("modules.overrides", json.dumps(kept, sort_keys=True) if kept else None)
            self._cache = (0.0, {})
            log.info("清掉已下线模块的残留开关（modules.overrides）：%s", ", ".join(sorted(set(raw) & RETIRED_MODULES)))
        try:
            raw = json.loads(self.db.kv_get("modules.choice_epochs") or "{}")
        except (ValueError, AttributeError):
            raw = {}
        if isinstance(raw, dict) and (set(raw) & RETIRED_MODULES):
            kept = {k: v for k, v in raw.items() if k not in RETIRED_MODULES}
            self.db.kv_set("modules.choice_epochs", json.dumps(kept, sort_keys=True) if kept else None)
            self._choice_epoch_cache = (0.0, {})
            log.info("清掉已下线模块的残留开关（modules.choice_epochs）：%s", ", ".join(sorted(set(raw) & RETIRED_MODULES)))

    def wanted(self, mid: str, edition_state: tuple[bool, int] | None = None) -> bool:
        """自己的开关（不看依赖）。"""
        if self.specs[mid].core:
            return True
        return self.layered_value(mid, edition_state or self.edition_state())

    def enabled(self, mid: str) -> bool:
        """开着且依赖都开着；不认识的 id 当开着（客户端旧 id、别的会话还没登记的模块不受影响）。"""
        if group_variant.closed(mid):
            # 这一份构建里整组没有 Group（PAM_GROUP=0）：清单里已经剔掉它们（modules.list 不出现），
            # 但「不认识的 id 当开着」这条老规则不能把它们又说成开着 —— 那 5 个 id 在这个构建里恒 false。
            return False
        if mid not in self.specs:
            return True
        return self._enabled_under(mid, self.edition_state(), frozenset())

    def _enabled_under(self, mid: str, edition_state: tuple[bool, int], seen: frozenset) -> bool:
        spec = self.specs.get(mid)
        if spec is None:
            return True
        if mid in seen:  # 依赖成环：环上的不再往下查
            return True
        if not self.wanted(mid, edition_state):
            return False
        return all(self._enabled_under(r, edition_state, seen | {mid}) for r in spec.requires)

    def _flags_under(self, edition_state: tuple[bool, int]) -> dict[str, bool]:
        return {s.id: self._enabled_under(s.id, edition_state, frozenset()) for s in self.specs.values()}

    def requirements(self, mid: str) -> list[str]:
        out: list[str] = []
        todo = list(self.specs[mid].requires)
        while todo:
            cur = todo.pop()
            if cur in self.specs and cur not in out:
                out.append(cur)
                todo.extend(self.specs[cur].requires)
        return out

    def set(self, mid: str, on: bool, *, user: bool = False) -> dict:
        """写运行时覆盖（与 config.toml 一样时去掉覆盖）。打开时一并打开依赖；返回实际变了的模块。"""
        if mid not in self.specs:
            raise KeyError(f"没有模块 {mid}")
        if self.specs[mid].core:
            raise ValueError(f"{mid} 是基础功能，不能关")
        if user and on and self.locked(mid):  # 界面 / RPC 来的：没做完的功能打不开
            raise ValueError("这个功能还没做好，现在不能打开")
        with self.db.write():
            before = self.flags()
            current_epoch = self.edition_state()[1]
            user_choices = dict(self.overrides())
            epochs = dict(self.choice_epochs())
            targets = [mid] + (self.requirements(mid) if on else [])
            for m in targets:
                if not self.specs[m].core:
                    self._choose(user_choices, epochs, m, on, current_epoch)
            self.db.kv_set(KV_KEY, json.dumps(user_choices, sort_keys=True))
            self.db.kv_set(EPOCHS_KEY, json.dumps(epochs, sort_keys=True) if epochs else None)
            after, changed = self._settle(before)
        return {"id": mid, "enabled": after[mid], "changed": changed,
                "dependents_disabled": [m for m in changed if m != mid and not after[m]],
                "requirements_enabled": [m for m in changed if m != mid and after[m]]}

    def _choose(self, user_choices: dict[str, bool], epochs: dict[str, int], mid: str, on: bool, current_epoch: int) -> None:
        """记一条用户选择和它所在的无限制模式代次。普通模块和 config.toml / 注册表一样的值不存；
        派生层管的模块（高敏和 phone）选过就存：否则无限制模式开着时用户关掉的会被派生层重新打开。"""
        if self.configured(mid) == on and mid not in self.derived_ids():
            user_choices.pop(mid, None)
            epochs.pop(mid, None)
        else:
            user_choices[mid] = on
            epochs[mid] = current_epoch

    def _settle(self, before: dict[str, bool]) -> tuple[dict[str, bool], list[str]]:
        """开关写完之后（before = 写之前的 flags()）：算出实际变了的模块，缓存作废、同步作业、停掉变成关着的模块在做的事、发 modules.updated。
        这些副作用只在最外层写事务提交后执行；回滚不留下缓存或外部动作，未提交的开关也不进共享缓存。"""
        if not self.db.in_write():
            self._cache = (0.0, {})
            self._choice_epoch_cache = (0.0, {})
        after = self.flags()
        changed = [m for m in self.specs if before[m] != after[m]]
        off = [m for m in changed if not after[m]]

        def committed() -> None:
            self._cache = (0.0, {})
            self._choice_epoch_cache = (0.0, {})
            if changed:
                try:
                    self.app.tasks.sync_modules(changed)
                except (sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 已提交：同步失败不能拖累事件派发，也不能把事务说成失败
                    log.exception("同步模块作业失败：%s", changed)
                self._halt(off)

        self.db.after_commit(committed)
        if changed:
            payload = {"changed": changed, "modules": self.public()}
            self.bus.emit(EVENT, payload)
            self.db.after_commit(lambda: self._notify_children(changed))
        return after, changed

    def sensitive_ids(self) -> list[str]:
        return [s.id for s in self.specs.values() if s.sensitive]

    def reset(self) -> dict:
        """恢复默认（管理页「恢复默认」）：清掉 modules.set 写的模块与工具运行时覆盖，回到 config.toml / 注册表的值（无限制模式开着时派生层照旧）；返回实际变了的模块。"""
        with self.db.write():
            before = self.flags()
            tools_had = bool(self.tool_overrides())
            self.db.kv_set(KV_KEY, None)
            self.db.kv_set(EPOCHS_KEY, None)
            self.db.kv_set(TOOL_KV_KEY, None)
            after = self.flags()
            changed = [m for m in self.specs if before[m] != after[m]]
            off = [m for m in changed if not after[m]]

            def committed() -> None:
                self._cache = (0.0, {})
                self._choice_epoch_cache = (0.0, {})
                self._tool_cache = (0.0, {})
                if changed:
                    try:
                        self.app.tasks.sync_modules(changed)
                    except (sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 已提交：同步失败不能拖累事件派发，也不能把事务说成失败
                        log.exception("同步模块作业失败：%s", changed)
                    self._halt(off)

            self.db.after_commit(committed)
            if changed or tools_had:
                self.bus.emit(EVENT, {"changed": changed, "modules": self.public()})
            if changed:
                self.db.after_commit(lambda: self._notify_children(changed))
        return {"changed": changed, "tools_reset": tools_had}

    def _notify_children(self, changed: list[str]) -> None:
        """子开关变了，所属功能的列表要跟着刷新：「运行演示」开关改了，灵感列表里的 actions.run_demo 立刻变（端上照常收 inspiration.updated）。"""
        if "inspiration_demo_run" in changed:
            self.bus.emit("inspiration.updated", {"change": "demo_run"})

    def _halt(self, off: list[str]) -> dict:
        """变成关着的模块：它名下正在做的事立刻停（modules/halt.py，DEC-20）。"""
        if not off:
            return {}
        from .halt import halt

        return halt(self.app, off)

    # ---------- 归属 ----------
    def _owner(self, key: str, name: str) -> str | None:
        """name 归哪个模块：按注册表顺序第一个认领的。结果只取决于注册表，所以按 (key, name) 记下来，
        每轮几百次工具归属查询只在第一次线性扫模块，之后是一次字典读（换 specs 时清空，见 specs.setter）。"""
        memo = self._owner_memo
        try:
            return memo[key, name]
        except KeyError:
            pass
        m = _match_tool if key == "tools" else _match
        found = next((s.id for s in self._specs.values() if m(s.owns.get(key, ()), name)), None)
        if len(memo) >= _OWNER_MEMO_MAX:  # rpc 方法名来自客户端，不让它无界增长
            memo.clear()
        memo[key, name] = found
        return found

    def owner_of_rpc(self, method: str) -> str | None:
        return self._owner("rpc", method)

    def owner_of_tool(self, name: str) -> str | None:
        return self._owner("tools", name)

    def owner_of_job(self, kind: str, job_id: str = "") -> str | None:
        for s in self.specs.values():
            if job_id and job_id in s.owns.get("job_ids", ()):
                return s.id
        for s in self.specs.values():
            if kind in s.owns.get("jobs", ()):
                return s.id
        return None

    def owner_of_http(self, path: str) -> str | None:
        for s in self.specs.values():
            if any(path == p or path.startswith(p.rstrip("/") + "/") for p in s.owns.get("http", ())):
                return s.id
        return None

    def rpc_ok(self, method: str) -> str | None:
        """关着的模块的方法返回模块 id；开着、不归模块管、或是停止类方法（STOP_ACTIONS，永远放行）返回 None。"""
        if method.rsplit(".", 1)[-1] in STOP_ACTIONS:
            return None
        m = self.owner_of_rpc(method)
        return m if m and not self.enabled(m) else None

    def call_owner(self, name: str, args: dict | None = None) -> str | None:
        """这一次工具调用归哪个模块（DEC-20：通用入口按用途归）：给设备发命令看命令和目标设备，发消息看渠道，
        手机位置工具的围栏动作归「到某地提醒」，带设备的 file / exec 归操作电脑；其余按工具归属（owns.tools）。"""
        a = args or {}
        if name == "device.invoke":
            return self.device_owner(str(a.get("command") or ""), str(a.get("node_id") or a.get("device_id") or ""))
        if name == "mail.use" and a.get("action") in MAIL_SEND_ACTIONS:
            return "mail_send"
        if name == "permissions.grant" and grant_channel(a) == "email":
            return "mail_send"
        if name == "message.use" and a.get("action") in ("draft", "send"):
            return MESSAGE_CHANNEL.get(str(a.get("channel") or "email").strip().lower())
        action = str(a.get("action") or "")
        if (m := sensitive_owner("tool", name) or (action and sensitive_owner("tool", f"{name}.{action}"))):  # 高敏能力的零散工具动作（sensitive.toml tools）
            return m
        if name.split(".")[0] in ("file", "exec") and str(a.get("device_id") or "").strip() not in ("", "workspace"):
            return "computer_use"
        return self.owner_of_tool(name)

    def device_owner(self, command: str, node_id: str = "") -> str | None:
        """一条设备命令归哪个模块：高敏手机能力的命令归各自的模块（PHONE_COMMAND_MODULE，改手机日程在里面）；写改删通讯录归 accounts
        （读归数据来源，不拦）；剪贴板归 computer_use；其余看目标设备（没点名就看登记了这条命令的设备）：Mac / Windows / Linux 归 computer_use，安卓归 phone。
        弹通知、设备信息不归模块。"""
        if (m := sensitive_owner("command", command)):
            return m
        if command in ACCOUNTS_DEVICE_WRITES:
            return "accounts"
        if command in MAIL_SEND_COMMANDS:
            return "mail_send"
        if not command or command in DEVICE_NEUTRAL:
            return None
        if command.startswith("clipboard."):
            return "computer_use"
        from ..mesh.nodes import public_nodes_of

        nodes = public_nodes_of(self.app.nodes)
        if node_id:
            plats = {n.get("platform") for n in nodes if n["node_id"] == node_id}
        else:
            plats = {n.get("platform") for n in nodes if self.app.nodes.command(n["node_id"], command) is not None}
        owners = {DEVICE_PLATFORM.get(p) for p in plats} - {None}
        if len(owners) == 1:
            return owners.pop()
        return "computer_use" if command.split(".")[0] in MAC_COMMANDS else ("phone" if owners else None)

    def call_off(self, name: str, args: dict | None = None) -> str | None:
        """这一次调用归的模块关着就返回它的名字（给模型和卡看），否则 None。"""
        m = self.call_owner(name, args)
        return self.display_name(m) if m and m in self.specs and not self.enabled(m) else None

    def _english(self) -> bool:
        from ..base import locale as i18n

        try:
            return i18n.effective(self.app) == "en"
        except AttributeError:  # 测试里的假 app 没有 cfg
            return False

    def display_name(self, mid: str) -> str:
        """模块给用户和模型看的名字：按实例语言（locale.effective）取 name_en / name_zh。"""
        s = self.specs[mid]
        return s.name_en if self._english() else s.name_zh

    def off_fail(self, module_name: str) -> "Fail":
        """功能关着时的失败结构：分 module_off（用户能打开）/ module_hidden（这版没开放，用户打不开，R4）。
        入参是模块 id 或显示名（按实例语言取好的那个）：id 直接查 specs，查不到就当显示名反查一遍，反查不到就当 module_off 照实说。"""
        from ..base import toolfail
        from ..base.toolfail import Kind

        mid = module_name if module_name in self.specs else next((m for m in self.specs if self.display_name(m) == module_name), "")
        if not mid:
            return toolfail.make(Kind.MODULE_OFF, subject=module_name, detail=f"「{module_name}」功能已关闭")
        name = self.display_name(mid)
        return toolfail.make(Kind.MODULE_HIDDEN if self.specs[mid].hidden else Kind.MODULE_OFF, subject=name, module=mid,
                             detail=f"「{name}」功能已关闭")

    def off_result(self, module_name: str) -> dict:
        """功能关着时给模型的工具结果（结构，不再只是两句散文）：error 一句事实 + fail 结构（kind / user_action / subject）+ user_wording
        （toolfail.guidance 的唯一出口）+ hint（blocks/runtime/module_off_hint.md 按 kind 分段：能开的说去 设置 › 关于 › 开发者选项 打开，
        没做完的说这版打不开、不要说他没配置）。module_name 是 display_name 取好的名字（英文实例是 name_en），也认模块 id。"""
        from ..base import toolfail
        from ..chat.persona import segments

        f = self.off_fail(module_name)
        seg = "module_hidden" if f.kind == toolfail.Kind.MODULE_HIDDEN else "module_off"
        hint = toolfail.render_hint(segments("blocks/runtime/module_off_hint").get(seg, ""), module=f.subject)
        return toolfail.result(f, hint=hint)

    def sensitive_off(self, name: str, args: dict | None = None) -> str | None:
        """这一次调用归的是关着的高敏手机能力：返回它的名字。这类能力默认关着等用户来开，模型硬调时要告诉它是哪一项没打开，
        不能当未知工具（实验项关着仍当未知工具）。"""
        m = self.call_owner(name, args)
        return self.display_name(m) if m and m in self.specs and self.specs[m].sensitive and not self.enabled(m) else None

    def sensitive_closed(self, kind: str, name: str) -> str | None:
        """kind / name 同 sensitive_owner：归的高敏模块关着就返回模块 id，否则 None。数据层闸门（device.data.publish、读已入库数据的工具）用它。"""
        m = sensitive_owner(kind, name)
        return m if m and m in self.specs and not self.enabled(m) else None

    def device_off(self, command: str) -> dict | None:
        """手机命令下发前再查一次（outward.android、手机工具的 send）：命令归的高敏模块关着就返回给模型的结果，不发到手机；否则 None。
        按用途归属的调用在执行前已经拦过（call_off），这里兜住经别的工具间接发出的命令（calendar.use 写手机日历）。"""
        m = self.sensitive_closed("command", command)
        return self.off_result(self.display_name(m)) if m else None

    def tool_ok(self, name: str) -> bool:
        """先看所属模块，再看工具级开关（名字本身、它的组）。"""
        m = self.owner_of_tool(name)
        if m and not self.enabled(m):
            return False
        sw = self.tool_switches()
        if not sw:
            return True
        from ..base.tool_api import group_of

        return sw.get(name, True) is not False and sw.get(group_of(name), True) is not False

    # ---------- 工具级开关（D4） ----------
    def tool_overrides(self) -> dict[str, bool]:
        writing = self.db.in_write()
        at, val = self._tool_cache
        if not writing and time.monotonic() - at < CACHE_S:
            return val
        try:
            val = {str(k): bool(v) for k, v in json.loads(self.db.kv_get(TOOL_KV_KEY) or "{}").items()}
        except (ValueError, AttributeError):
            val = {}
        if not writing:
            self._tool_cache = (time.monotonic(), val)
        return val

    def tool_switches(self) -> dict[str, bool]:
        """config.toml [modules.tools] 叠运行时覆盖。"""
        return {**(getattr(self.cfg, "tool_switches", {}) or {}), **self.tool_overrides()}

    def _known_tool(self, name: str) -> bool:
        reg = self.app.tools
        for t in reg.all():
            if name == t.name or name == t.group or name in {f"{t.name}.{a}" for a in t.actions or {}}:
                return True
        return False

    def set_tool(self, name: str, on: bool) -> dict:
        """写工具级覆盖（与 config.toml 一样时去掉覆盖）；name 是显示名（file.write）或组名（file）。不认识 → KeyError。"""
        from ..base.tool_api import canonical

        name = canonical(name)
        if not self._known_tool(name):
            raise KeyError(f"没有工具 {name}")
        with self.db.write():
            before = self.tool_ok(name)
            ov = dict(self.tool_overrides())
            if (getattr(self.cfg, "tool_switches", {}) or {}).get(name, True) == on:
                ov.pop(name, None)
            else:
                ov[name] = on
            self.db.kv_set(TOOL_KV_KEY, json.dumps(ov, sort_keys=True))
            self.db.after_commit(lambda: setattr(self, "_tool_cache", (0.0, {})))
            after = self.tool_ok(name)
            if before != after:
                self.bus.emit(EVENT, {"changed": [], "tools_changed": [name], "modules": self.public()})
        return {"tool": name, "enabled": after, "changed": before != after}

    def tools_public(self) -> list[dict]:
        """modules.list 的 tools：每个工具展开到动作，[{name(显示名), group, enabled, module}]。"""
        out = []
        for t in self.app.tools.all():
            for n in ([f"{t.name}.{a}" for a in t.actions] if t.actions else [t.name]):
                out.append({"name": n, "group": t.group, "enabled": self.tool_ok(t.name) and self.tool_ok(n), "module": self.owner_of_tool(n)})
        return out

    def job_ok(self, kind: str, job_id: str = "") -> bool:
        m = self.owner_of_job(kind, job_id)
        return not m or self.enabled(m)

    def http_ok(self, path: str) -> str | None:
        m = self.owner_of_http(path)
        return m if m and not self.enabled(m) else None

    def search_ok(self, group: str) -> bool:
        m = self._owner("search", group)
        return not m or self.enabled(m)

    def proactive_ok(self, category: str) -> bool:
        m = self._owner("proactive", category)
        return not m or self.enabled(m)

    def event_ok(self, name: str) -> bool:
        if group_variant.silent(name):
            # 构建变体（PAM_GROUP=0）：这 5 个模块 owns.events 里的事件不发。清单已剔掉它们，_owner 查不到归属，
            # 所以归属由 conf/group_variant 独立算（app.bus.gate 就是本函数，事件出口只有这一个判断）。
            return False
        m = self._owner("events", name)
        return not m or self.enabled(m)

    def _block_map(self) -> dict[str, set[str]]:
        if self._blocks is None:
            self._blocks = {s.id: _block_paths(s.owns.get("prompts", ())) for s in self.specs.values()}
        return self._blocks

    def skip_blocks(self) -> set[str]:
        """关着的模块拥有的提示块，相对 blocks/（assemble 的 skip）与 blocks/turn_directives/（turn_directives 的名字）。"""
        out: set[str] = set()
        for mid, paths in self._block_map().items():
            if not self.enabled(mid):
                out |= {p.removeprefix("blocks/") for p in paths}
        return out

    def prompt_ok(self, rel: str) -> bool:
        """rel 相对 prompts/、不带 .md（feed_discuss、blocks/shared/soul）。"""
        return not any(rel in paths and not self.enabled(mid) for mid, paths in self._block_map().items())

    # ---------- 给客户端 ----------
    def locked(self, mid: str) -> bool:
        """没做完（registry hidden）而且现在关着：不给用户和助理看，也不能从界面 / 聊天里打开。已经开着的不算（别把配置过的老用户锁在外面）。
        已下线的模块（RETIRED_MODULES，如日记）永远锁着：不给看、用户也打不开，不管库里还留着什么开关。"""
        if mid in RETIRED_MODULES:
            return True
        s = self.specs[mid]
        return s.hidden and not self.enabled(mid)

    def public(self) -> dict:
        lang = getattr(self.cfg, "language", "zh")
        out = {}
        for s in self.specs.values():
            if self.locked(s.id):
                # 没做完且关着：也下发，只给最小条目。端上「表里没有的 id 当开着」是为了没有模块表的旧 Core 也能用，
                # 以前省略它会让端上把关着的模块当成开着（r2 S21-F1）；管理页按 hidden 过滤不显示
                out[s.id] = {"enabled": self.enabled(s.id), "hidden": True, "core": False, "name": s.name_en if lang == "en" else s.name_zh}
                continue
            out[s.id] = {"enabled": self.enabled(s.id), "core": s.core, "name": s.name_en if lang == "en" else s.name_zh,
                         "summary": s.summary_en if lang == "en" else s.summary_zh, "requires": list(s.requires),
                         "platforms": list(s.platforms), "default": s.default, "group": s.group, "experimental": s.group == EXPERIMENT,
                         "sensitive": s.sensitive, "client": {k: list(v) for k, v in s.client.items() if v}}
        return out

    def flags(self) -> dict[str, bool]:
        return self._flags_under(self.edition_state())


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
