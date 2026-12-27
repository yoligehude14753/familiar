# 配置写错时把关（docs/design/config-check.md；定稿 D33 附表 A 的范围）：load_config 读完 config.toml 和 PAM__ 覆盖后先过这里。
#   甲类（回退默认会放宽安全或把东西放错地方）：抛 ConfigError，点名文件 / 变量、段、键、原值和期望写法；命令行一行原因退出 78，不打栈。
#   乙类（类型不对、越界、互相矛盾）：这个键删掉、用默认值，记一条警告。丙类（不认识的段 / 键 / 模块 / PAM__ 名字）：忽略并警告。
#   警告进 WARNINGS（/v1/health 的 config_warnings、pam doctor），每条日志只记一次。
#   现读的段（[free_compute]、[compute_share]）走 read_section：文件改坏了用上一次读成功的值并警告，不静默当空。
from __future__ import annotations

import contextvars
import logging
import os
import time
import tomllib
from pathlib import Path

log = logging.getLogger("pam.config")
EXIT_CODE = 78  # sysexits EX_CONFIG：systemd 单元可设 RestartPreventExitStatus=78，不反复重启


class ConfigError(ValueError):
    """甲类写错：Core 不启动。"""


RUNTIME: list[str] = []  # 运行中才发现的（现读段读不了、参数文件时间表写错）；启动时的那批在 Config.config_warnings
_said: set[str] = set()
# validate 期间收警告的清单：按线程 / 任务各一份（ContextVar）。以前是模块全局，另一个线程正在 validate（后台重读配置、上一个用例没收干净的线程）时，
# 这边的 warn() 会被它的清单吞掉、进不了 RUNTIME（U-15：test_live_section_keeps_last_good_when_file_breaks 偶发的根因）
_sink: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("pam_config_sink", default=None)


def warn(msg: str) -> None:
    sink = _sink.get()
    if sink is None:
        sink = RUNTIME
    if msg not in sink:
        sink.append(msg)
    if msg not in _said:
        _said.add(msg)
        log.warning("%s", msg)


def warnings(cfg=None) -> list[str]:
    """/v1/health 的 config_warnings、pam doctor：启动时的 + 运行中发现的。"""
    return [*(getattr(cfg, "config_warnings", None) or []), *RUNTIME]


def num(lo: float, hi: float, *, integer: bool = False, zero: bool = False):
    """数值范围（含两端）；zero=True 时 0 另算合法（「0 = 关 / 用别处的值」）。integer=True 时只认整数，64.9 算写错、不截断。"""
    def chk(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or (integer and not isinstance(v, int)):
            return "整数" if integer else "数字"
        if (zero and v == 0) or lo <= v <= hi:
            return None
        return (f"0 或 {lo:g}–{hi:g}" if zero else f"{lo:g}–{hi:g}") + " 之间的" + ("整数" if integer else "数")
    return chk


def boolean(v):
    """开关项不在这里判对错，交给 config._check_bool：true/false、0/1、"true/yes/on/1"、"false/no/off/0" 都认，认不出的报错、Core 不启动并点名。
    在这里按写错退回默认，会把写成字符串的「关」变回默认的「开」（如免登录 auto_login）。"""
    return None


def hm(v):
    from ..base.schedule import _hm

    try:
        return None if isinstance(v, str) and _hm(v) else "HH:MM（如 08:00）"
    except ValueError:
        return "HH:MM（如 08:00）"


def schedule(v):
    from ..base.schedule import validate

    try:
        if isinstance(v, str):
            validate(v)
            return None
    except ValueError:  # ScheduleError 是 ValueError
        pass
    return "时间表写法，如 daily@07:30、hourly@05、interval@30m"


def timezone(v):
    if not isinstance(v, str):
        return "IANA 时区名（如 Asia/Shanghai），或留空用本机时区"
    if not v:
        return None
    from zoneinfo import ZoneInfo

    try:
        ZoneInfo(v)
        return None
    except (ValueError, KeyError, OSError):
        return "IANA 时区名（如 Asia/Shanghai），或留空用本机时区"


def or_empty(chk):
    """空串另算合法（「空 = 不限」）。"""
    return lambda v: None if v == "" else chk(v)


def text(v):
    return None if isinstance(v, str) else "字符串"


def str_list(v):
    return None if isinstance(v, list) and all(isinstance(x, str) for x in v) else "字符串数组"


ANY = lambda v: None  # noqa: E731

# 乙类：写错用默认。键名 -> 检查函数（回 None = 合法，否则回期望的写法）
SOFT: dict[str, dict] = {
    "relay": {"connect_timeout_s": num(1, 60), "read_timeout_s": num(10, 600), "total_timeout_s": num(30, 3600),
              "max_retries": num(0, 5, integer=True), "first_token_timeout_s": num(5, 600), "solo_first_token_timeout_s": num(5, 600, zero=True), "urls": str_list, "token_file": text},
    "agent": {"max_steps": num(1, 256, integer=True), "memory_top_k": num(0, 50, integer=True),
              "tool_timeout_s": num(30, 3600), "exec_timeout_s": num(5, 600),
              "strip_meta_preamble": boolean},
    "browser": {"memory_max": text, "cpu_quota": text, "tasks_max": or_empty(num(10, 10000, integer=True)), "vnc_password": text, "via_egress": ANY},
    "exec": {"memory_max": text, "cpu_quota": text, "tasks_max": or_empty(num(10, 10000, integer=True))},
    "search": {"backends": ANY, "script": text, "python": text, "max_results": num(1, 20, integer=True),
               # 可选搜索通道（WP5）：地址和 key 也能写 familiar.env，这里只是不想动数据目录时的捷径；key 本身不写明文
               "grok_url": text, "grok_token_file": text, "searxng_url": text, "tavily_token_file": text, "brave_token_file": text,
               "grok_timeout_s": num(1, 120), "grok_queue_timeout_s": num(0, 120), "bing_timeout_s": num(1, 120),
               "http_timeout_s": num(1, 120),
               "prefer_wait_s": num(0, 120), "min_good": num(1, 20, integer=True),
               "cooldown_s": num(0, 3600), "cooldown_max_s": num(0, 86400), "rate_limit_cooldown_s": num(0, 86400)},
    "feed": {"morning": hm, "midday": hm, "evening": hm, "max_units": num(1, 10, integer=True), "aha_radar_url": text,
             "include_machine_status": boolean},
    "ideas": {"max_ideas": num(1, 20, integer=True), "web_discovery": boolean},
    "locale": {"language": ANY},
    "auth": {"auto_login": boolean, "recovery_on_set": boolean, "global_fail_limit": num(3, 100000, integer=True),
             "global_fail_window_s": num(30, 86400), "global_fail_lock_s": num(60, 86400, zero=True)},
    "inspiration": {"source": ANY, "index_url": text, "token_file": text, "refresh_s": num(30, 86400), "retry_s": num(5, 3600), "timeout_s": num(1, 60)},
    "gateway": {"hosts": ANY, "port": ANY, "internet_port": ANY, "core_id": text, "role": ANY, "public_url": text, "public_url_kind": text,
                "internet_url": text, "cn_url": text, "relay_url": text, "relay_token_file": text, "relay_auto": ANY, "relay_proxy": ANY, "web_dir": text,
                "lan_auto": boolean,  # 动态监听本机私网地址（entry/lan_listener.py）：不登记在这里的话写成 true 会被当拼错的键告警
                "access_ttl_s": num(300, 86400), "refresh_ttl_s": num(86400, 31536000), "replay_max": num(100, 100000, integer=True)},
    "engines": {"autosetup": boolean},
    "sources": {"default_read": boolean, "default_sync": boolean, "media_text_default": boolean},
    "permissions": {"exec_ask_all": boolean, "images_cloud_default": text, "share_link_ask": boolean, "skill_install_ask": boolean, "calendar_write_ask": boolean, "voice_model_ask": boolean, "share_link_ttl_days": num(0, 3650)},
    "net": {"delta_coalesce_ms": num(0, 1000), "ws_heartbeat_s": num(5, 120, zero=True), "ws_pong_timeout_s": num(0, 300),
            "ws_sleep_max_s": num(0, 86400), "probe_ttl_s": num(5, 600), "probe_timeout_s": num(0.5, 30),
            "loop_lag_warn_ms": num(50, 10000, zero=True), "loop_stall_stack_ms": num(50, 60000, zero=True)},
    "schedule": {**{k: schedule for k in ("ideas", "memory", "proactive", "heartbeat", "relationships", "alignment", "studying",
                                          "skill_audit", "diary", "memory_portrait")},
                 "tick_s": num(1, 300), "timezone": timezone},
    "llm": {"egress_proxy": ANY, "egress_direct": str_list},
    "system": {"min_disk_gb": num(1, 1000)},
    "desktop": {"runtime": ANY, "mode": ANY, "node_id": text, "cloud_urls": str_list, "node_key_file": text, "pinned_keys": ANY,
                "idle_seconds": num(60, 86400)},
    "apns": {"key_file": text, "key_id": text, "team_id": text, "topic": text},
}
# 甲类：写错不启动
HARD: dict[str, dict] = {
    "agent": {"approval_timeout_s": num(60, 3600, zero=True)},
    "gateway": {"port": num(1024, 65535, integer=True), "internet_port": num(1024, 65535, integer=True)},
}
# 键随用户填的名字变（模型名、角色名、模块编号），只查段在不在
FREE = {"providers", "models", "model_options", "structured_output", "image_limits", "modules", "features",
        "free_compute", "compute_share", "hybrid", "resource_lease"}
# 整段取消的功能：配置里还写着时点名说明，不当拼写错误
REMOVED_SECTIONS = {"channels": "消息频道已移除，删掉 config.toml 里的 [channels] 这一段"}
# 已移除的键：配置里还写着就警告一次并忽略，说明怎么改（不自动替用户改文件；也不拒绝启动——升级后的用户没有办法先改配置）
RETIRED = {("search", "strategy"): "联网搜索只有竞速一种策略，删掉这一行",
           ("search", "tavily_timeout_s"): "tavily 的单独超时已移除：跟 searxng / brave 一起用 [search] http_timeout_s，删掉这一行",
           ("search", "duckduckgo_timeout_s"): "duckduckgo 后端已移除，删掉这一行",
           ("proactive", "waking_hours"): "改写 ~/.pam/design/policies/proactive.toml 的 quiet_hours.start / quiet_hours.end（取补集），删掉这一行",
           ("proactive", "max_per_day"): "每天条数上限已取消，没有对应键，删掉这一行",
           ("features", "diaries"): "改写成 [modules] diaries = true|false，删掉这一行",
           ("schedule", "heartbeat_hours"): "巡检不再分时段，没有对应键，删掉这一行",
           ("agent", "standing_context_chars"): "常驻文件已不设总字数上限、每轮全文注入，删掉这一行",
           ("agent", "compaction_chars"): "压缩改按占模型窗口的比例触发（policies/context.toml [compaction] trigger_ratio），删掉这一行",
           ("agent", "compaction_keep_recent"): "压缩后保留多少原文改在 policies/context.toml [compaction] keep_recent_tokens 里设，删掉这一行"}
# 挪了位置的键：地址与口令改写在 <数据目录>/familiar.env（配置表 docs/config-table.md），config.toml 里的不再读取；升级时启动会把旧值迁一次进去（见 conf/familiar_env.py 的迁移入口），这里只警告
MOVED = {("gateway", "relay_suggest"): "PAM_RELAY_URL", ("gateway", "relay_join_token"): "PAM_RELAY_JOIN_TOKEN"}
# 两个键有大小关系：不满足时这几个键都用默认（不夹到边界）
RELATIONS = [
    (("relay", "total_timeout_s"), ("relay", "read_timeout_s"), lambda a, b: a >= b, "{a} 要不小于 {b}"),
    (("search", "min_good"), ("search", "max_results"), lambda a, b: a <= b, "{a} 要不大于 {b}"),
    (("search", "cooldown_max_s"), ("search", "cooldown_s"), lambda a, b: a >= b, "{a} 要不小于 {b}"),
    (("agent", "tool_timeout_s"), ("agent", "exec_timeout_s"), lambda a, b: a >= b + 10, "{a} 要比 {b} 至少大 10 秒"),
    *[(("search", k), ("agent", "tool_timeout_s"), lambda a, b: a < b, "{a} 要小于 {b}")
      for k in ("grok_timeout_s", "bing_timeout_s", "http_timeout_s", "prefer_wait_s")],
]


def _where(sec: str, key: str, environ) -> str:
    name = f"PAM__{sec.upper()}__{key.upper()}"
    return f"环境变量 {name}" if any(k.upper() == name for k in environ) else f"config.toml [{sec}] {key}"


def _module_ids() -> set[str]:
    try:
        from ..modules import load_registry

        return {s.id for s in load_registry()}
    except Exception:  # noqa: BLE001 —— 注册表读不了就不查模块编号
        return set()


def validate(raw: dict, default: dict, environ=None) -> tuple[dict, list[str]]:
    """查一遍 raw（config.toml + PAM__ 覆盖后的 dict）：甲类抛 ConfigError；乙类写错的键删掉（读取时退回默认）并警告；丙类警告。
    返回 (新 dict, 警告)，不改传入的。"""
    mine: list[str] = []
    token = _sink.set(mine)
    try:
        out = _validate(raw, default, os.environ if environ is None else environ)
        return out, mine
    finally:
        _sink.reset(token)


def _validate(raw: dict, default: dict, env) -> dict:
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in raw.items()}
    for sec, rules in HARD.items():
        for key, chk in rules.items():
            if key in out.get(sec, {}) and (why := chk(out[sec][key])):
                raise ConfigError(f"配置写错了：{_where(sec, key, env)} = {out[sec][key]!r}，应为 {why}。改好后重新启动。")
    for (sec, key), how in RETIRED.items():
        if isinstance(raw.get(sec), dict) and key in raw[sec]:
            # 不拒绝启动：OTA 升级后旧 config.toml 还留着这些键，Core 起不来用户整个 App 打不开（sunny 0.4.0 升级实测），
            # 而且界面看不到原因。已移除的键本来就不再读取，忽略并警告一次，说明怎么改。
            warn(f"{_where(sec, key, env)} 这个键已移除、不再生效，已忽略：{how}")
            out[sec] = {k: v for k, v in out[sec].items() if k != key}
            raw = {**raw, sec: out[sec]}  # 后面的「不认识的键」检查不再重复报它
    for sec, val in raw.items():
        for (msec, mkey), new in MOVED.items():
            if sec == msec and isinstance(val, dict) and mkey in val:
                warn(f"config.toml [{sec}] {mkey} 已挪到 <数据目录>/familiar.env 的 {new}：升级时已把旧值迁过去，这一行不再读取，可以删掉")
                out[sec].pop(mkey, None)
        if sec in FREE:
            continue
        if sec in REMOVED_SECTIONS:
            warn(f"config.toml 里的 [{sec}] 已不再生效：{REMOVED_SECTIONS[sec]}")
            continue
        if sec not in SOFT:
            if not (isinstance(val, dict) and val and all(_where(sec, k, env).startswith("环境变量") for k in val)):  # 环境变量拼错由 _check_env 报
                warn(f"config.toml 里的 [{sec}] 不是 Familiar 认识的配置段，已忽略（拼写对吗？）")
            continue
        if not isinstance(val, dict):
            warn(f"config.toml 里的 {sec} 应是一个 [{sec}] 段，已忽略")
            out.pop(sec, None)
            continue
        for key, v in val.items():
            if (sec, key) in MOVED:
                continue
            chk = SOFT[sec].get(key) or HARD.get(sec, {}).get(key)
            if chk is None:
                if not _where(sec, key, env).startswith("环境变量"):
                    warn(f"config.toml [{sec}] {key} 不是 Familiar 认识的配置项，已忽略（拼写对吗？）")
                continue
            if why := chk(v):
                dv = default.get(sec, {}).get(key)
                warn(f"{_where(sec, key, env)} = {v!r} 写错了，应为 {why}；已按默认值 {dv!r} 运行" if dv is not None
                     else f"{_where(sec, key, env)} = {v!r} 写错了，应为 {why}；已忽略")
                out[sec].pop(key, None)
    for (s1, k1), (s2, k2), ok, rel in RELATIONS:
        a = out.get(s1, {}).get(k1, default.get(s1, {}).get(k1))
        b = out.get(s2, {}).get(k2, default.get(s2, {}).get(k2))
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not ok(a, b):
            warn("config.toml " + rel.format(a=f"[{s1}] {k1} = {a!r}", b=f"[{s2}] {k2} = {b!r}") + "；这两项已按默认值运行")
            for s, k in ((s1, k1), (s2, k2)):
                out.get(s, {}).pop(k, None)
    for eff_role, eff in list((out.get("models", {}).get("effort") or {}).items()):
        if eff not in ("low", "medium", "high"):
            warn(f"config.toml [models.effort] {eff_role} = {eff!r} 写错了，应为 low / medium / high 之一；已忽略")
            out["models"] = {**out["models"], "effort": {k: v for k, v in out["models"]["effort"].items() if k != eff_role}}
    for mdl, mode in list((out.get("structured_output") or {}).items()):
        if mode not in ("json_schema", "tool"):
            warn(f"config.toml [structured_output] {mdl!r} = {mode!r} 写错了，应为 json_schema / tool 之一；已按 tool 运行")
            out["structured_output"] = {k: v for k, v in out["structured_output"].items() if k != mdl}
    if isinstance(out.get("modules"), dict) and (ids := _module_ids()):
        for mid in out["modules"]:
            if mid != "tools" and mid not in ids:
                warn(f"config.toml [modules] {mid} 不是已登记的功能模块，已忽略（pam/modules/REGISTRY.toml 列出全部编号）")
    if isinstance(out.get("providers"), list):
        provs = []
        resource_limits: dict[str, int] = {}
        seen_names: dict[str, dict] = {}
        for i, p in enumerate(out["providers"]):
            if not isinstance(p, dict) or not isinstance(p.get("base_url"), str) or not p["base_url"].startswith(("http://", "https://")):
                name = p.get("name") if isinstance(p, dict) else None
                raise ConfigError(f"配置写错了：config.toml 第 {i + 1} 个 [[providers]]（{name or '没写 name'}）的 base_url "
                                  f"{'没写' if not isinstance(p, dict) or 'base_url' not in p else repr(p['base_url'])}，应为 http:// 或 https:// 地址。改好后重新启动。")
            p = dict(p)
            if "concurrency" in p and (why := num(1, 64, integer=True)(p["concurrency"])):
                warn(f"config.toml [[providers]] {p.get('name') or i} concurrency = {p['concurrency']!r} 写错了，应为 {why}；已按算力类别的默认名额运行")
                p.pop("concurrency")
            name = str(p.get("name") or f"p{i}")
            where = f"config.toml 第 {i + 1} 个 [[providers]]（{name or '没写 name'}）"
            explicit = "resource_id" in p or "max_inflight" in p
            if explicit:
                if "resource_id" not in p or "max_inflight" not in p:
                    missing = "resource_id" if "resource_id" not in p else "max_inflight"
                    raise ConfigError(f"配置写错了：{where} 的 resource_id 与 max_inflight 必须全写或全不写（缺少 {missing}）。改好后重新启动。")
                rid, limit = p["resource_id"], p["max_inflight"]
                if not isinstance(rid, str) or not rid or rid != rid.strip():
                    raise ConfigError(f"配置写错了：{where} 的 resource_id = {rid!r}，应为非空且无前后空格的字符串。改好后重新启动。")
                if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 64:
                    raise ConfigError(f"配置写错了：{where} 的 max_inflight = {limit!r}，应为 1–64 之间的整数。改好后重新启动。")
                if rid in resource_limits and resource_limits[rid] != limit:
                    raise ConfigError(f"配置写错了：{where} 的 resource_id = {rid!r} 写 max_inflight = {limit!r}，"
                                      f"与同一资源的 {resource_limits[rid]!r} 不一致；同一 resource_id 的所有别名必须写相同的上限。改好后重新启动。")
                resource_limits[rid] = limit
            prev = seen_names.setdefault(name, p)
            if (explicit or "resource_id" in prev) and p != prev:
                raise ConfigError(f"配置写错了：{where} 的名称 {name!r} 重复，且显式资源配置与同名条目冲突。改好后重新启动。")
            provs.append(p)
        out["providers"] = provs
    _check_env(env, default)
    return out


def _check_env(env, default: dict) -> None:
    from .config import ENV_PREFIX

    for name in env:
        if not name.upper().startswith(ENV_PREFIX):
            continue
        sec, _, key = name[len(ENV_PREFIX):].lower().partition("__")
        if sec in FREE and key:
            continue
        if not sec or not key or sec not in SOFT or (key not in SOFT[sec] and key not in HARD.get(sec, {})):
            warn(f"环境变量 {name} 不对应任何配置项，已忽略（写法 PAM__<段>__<键>，如 PAM__AGENT__MAX_STEPS）")


def parse_file(path: Path) -> dict:
    """读 config.toml；语法错抛 ConfigError，点名文件和行号。"""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"配置写错了：{path} {e}。改好后重新启动。") from None
    except UnicodeDecodeError:
        raise ConfigError(f"配置写错了：{path} 不是 UTF-8 文本。改好后重新启动。") from None


_last_good: dict[tuple[Path, str], tuple[tuple[int, int, int], dict, int]] = {}
# 缓存认「文件没变」靠 (mtime_ns, size, inode)，但文件系统的时间戳有粗细（Linux 内核按 ~4 ms 一跳，exFAT 2 s、HFS+ 1 s）：
# 读缓存那一刻文件刚写完不久时，紧接着再写一个同样大小的内容，时间戳可能和上一次一模一样，缓存会把旧值当新的（用户改了配置不生效）。
# 做法同 git 的 racily-clean：缓存时文件的 mtime 离「读它的那一刻」不到 RACY_NS，就不信这条缓存，下次照样重读；够老了才信。
RACY_NS = 3_000_000_000


def read_section(data_dir, section: str) -> dict:
    """现读的段：按 mtime / 大小 / inode 缓存（刚写完不久的文件不缓存，见 RACY_NS）；文件读不了或这一段不是表时用上一次读成功的值并警告（G-D33-09），从没读成功过才当空。"""
    p = Path(data_dir) / "config.toml"
    k = (p, section)
    try:
        st = p.stat()
        mt = (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        _last_good.pop(k, None)
        return {}  # 文件不在：就是没配
    hit = _last_good.get(k)
    if hit and hit[0] == mt and hit[2] - mt[0] >= RACY_NS:
        return hit[1]
    read_ns = time.time_ns()
    try:
        sec = tomllib.loads(p.read_text(encoding="utf-8")).get(section, {})
        if not isinstance(sec, dict):
            raise ValueError(f"{section} 应是一个 [{section}] 段")
    except (OSError, ValueError, UnicodeDecodeError) as e:  # TOMLDecodeError 是 ValueError
        keep = hit[1] if hit else {}
        warn(f"config.toml 现在读不了（{e}）：[{section}] 继续用上一次读到的设置" + ("" if hit else "（之前也没读到，按没配处理）"))
        return keep
    _last_good[k] = (mt, sec, read_ns)
    return sec


def policy_num(value, default: float, where: str, lo: float = 0, hi: float = float("inf")) -> float:
    """参数文件里的正数（时限、名额）：不是数、不大于 lo 或超过 hi 就用默认并警告。"""
    if not isinstance(value, bool) and isinstance(value, (int, float)) and lo < value <= hi:
        return float(value)
    warn(f"{where} = {value!r} 写错了，应为大于 {lo:g} 的数；已按默认 {default:g} 运行")
    return float(default)


def policy_schedule(value, default: str, where: str) -> str:
    """参数文件里的时间表（policies/*.toml 的 *.schedule）：写错用默认并警告，不让建作业时抛错（G-D33-07）。"""
    if schedule(value) is None:
        return str(value)
    warn(f"{where} = {value!r} 写错了，应为时间表写法（如 daily@07:30、interval@20m）；已按默认 {default} 运行")
    return default


def rate_limits(source_id: str) -> tuple[int, int]:
    """policies/model_limits.toml 里这个来源 id 的 (rpm, tpm)；不写 / 0 = 不限。写错（负数、非整数）警告并按不限。"""
    from ..base import design

    sec = design.policy("model_limits").data.get(str(source_id))
    if not isinstance(sec, dict):
        return 0, 0
    out = []
    for k in ("rpm", "tpm"):
        v = sec.get(k, 0)
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            warn(f"model_limits.toml [{source_id}] {k} = {v!r} 写错了，应为非负整数（0 = 不限）；已按不限运行")
            v = 0
        out.append(v)
    return out[0], out[1]
