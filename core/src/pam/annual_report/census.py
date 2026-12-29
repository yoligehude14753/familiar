# 年度报告扫描层（census）：多进程扫盘 → 聚合出唯一一份 census JSON。
# 口径（**CONTRACT v3.3 §1 全部条款** + CONTRACT.md 里没被 v3.3 覆盖的部分，逐条对齐；别的模块只按这里的键名取值）：
#   - 顶层 `censused_with` = 采集与清洗口径的版本号（`CENSUS_VERSION`，**不是** `schema`）：rpc 复用落盘 census 前
#     拿它跟自己那一份比，不一致就自动重扫（判据函数 `census_is_current`）。判据变了这里要 +1，见下方常量上的注释；
#   - 并行：ProcessPoolExecutor(min(4, cpu_count))，按源分块；子进程只回传 Session（user_texts 已截断）；
#   - 只算目标年：行内事件时间按 tz 的本地年过滤（在 parsers 里做），这里只负责聚合；
#   - tokens.total = input + cached_input + cache_write + output（input 已是不含缓存的输入）；
#     v3.3 六项自洽（input_ratio + output_ratio ≡ 1）：
#       input_ratio     = (input + cached_input + cache_write) / total
#       output_ratio    = output / total
#       cache_hit_ratio = cached_input / max(1, input + cached_input + cache_write)
#       new_input_ratio = input / total（没命中缓存的新输入）
#     read_ratio / write_ratio 是 v1 老键，**留着仅作对齐**（P1 展示一律用上面四个新键）；
#   - cost：raw_cost_usd = usd + cache_savings_usd（全是无缓存原价）；by_model **只放真实有价模型**
#     （价目表里查不到 / 0 价的模型 token 照常计入 tokens.total、usd 按 0 处理，且不进榜）；
#     notes 不许出现「含估算来源 / 含代理价」这类防御性标签（v3.3 §0.3 去防御化）；
#   - 展示名与计价**分开**：聚合 / 榜位用 `normalize_model()` 的规范化名（未知模型归 "unknown"，且不进 models 榜），
#     计价仍交给 `PriceBook.priced / price_for_usage` 查表（未知模型自然 0 价，§8.2）；
#   - 顶层 `prompt_pool`：最多 200 条清洗去重的真人原话（≤120 字），给 P4 的高频 Prompt 当原料，
#     纯文本池，不参与任何比率 / 计数，空盘给 []；**只留人话**：跨 Agent 注入前缀（Another Claude session
#     sent a message: / Message Type: / Sender: / Background (from / <system-reminder> / tool_result）、
#     含 shell 命令或代码块的句子、以 / 或 ~/ 开头的路径行、纯英文 tool schema 行、长度 >120 字的整段，
#     一律整条扔掉（themes 侧还会再过一遍，这里先挡掉明显垃圾）；
#     **模板句也整条扔掉**（v5 U2，判据 = `privacy.is_instruction_like`，唯一真相源）：子任务派单
#     （`[子任务] …`）、系统提示（`[系统]` / `<system-reminder>` / `System:`）、工具调用壳
#     （`"type": "tool_use"` / `tool_result`）、英文自述模板（`You are …`）、以及「你不用 / 你不能 / 你必须 /
#     你的任务 / 请不要」这类成段规约（>40 字）—— 那是宿主写给执行者的，不是他说的。同一把尺子也挡
#     凌晨原话 / 关键词语料 / 项目首句 / 平均字数四处入池口（否则他会听到别人的派单被当成自己的原话）；
#   - human / spawned 按 Session.human 聚合；spawned = total - human；
#   - 活跃天数与连续段只数目标年热力图上有对话的本地日；本人发言日另记在 human_activity；
#   - busiest_day = 目标年内 token 最多的本地日，并列取更早的；**带 sessions**（v3.3 §4 的 burst_sprinter 要用）；
#   - latest_night 只取 human 会话（spawned / sdk-cli 一律排除）本地 00:00–05:00 的最晚一条，
#     按原话的本地时分比较，时分相同时取时间戳更晚的一条；
#   - **夜间口径 = 本地 00:00–05:00**（v3.3 §2.1 的 night_share 定义；旧的 05:30 边界已改成 05:00），
#     night_share / night_sessions 同一把尺子；
#   - activity 新增指标：weekend_share / weekend_days / night_sessions / median_active_day_sessions /
#     subagent_ratio，以及 heatmap_quantiles = [p25, p50, p75, p90]（**只对 tokens>0 的日期**取分位，
#     一天独大的盘面 P50 会远小于峰值；渲染按它分 4 档，**不许**再用 tokens/maxTok 线性分档）；
#   - channels：只在能高置信区分（≥2 类非零）时输出，否则 []（判据归 channels.summarize，这里只做过滤）；
#   - projects 的项目口径（根因 B）：来源目录 basename / git 根只是工作区归组，**不再自动成为项目身份**；
#     cwd 家目录 / 临时目录 / 隐藏目录 / 哈希名这些黑名单也不再决定真假。项目身份只来自可追溯显式来源：
#     产品项目注册（`.familiar/project.json` / `pam.db.projects` active 行）、用户登记（work_graph
#     `made_by='user'` 且绑定目录）、工具原生同时给出 project id + name 的元数据；`history_projects` 的模型推断
#     不算。`projects.count` = 有依据的规范 project_id 数；同名不同 ID 各自一行，同一 ID 跨来源 / 子目录合并。
#     显式项目不做名称长短 / 占位词 / 次数 / token 大小筛除；`projects.top` 行带 `project_id` 与 `provenance`。
#   - 没有显式身份的会话是零散活动：照常计 tokens / cost / 天数 / 对话 / 原话池 / 真实主题，但不进项目榜。
#     `projects.excluded` = 未归显式项目的会话条数，`projects.unnamed` = 零散记录按工作区归组的组数（不是项目数），
#     `projects.passersby` 保留该键恒为 0。完全没有显式项目且有零散记录时，`projects.top` 只放**一行**不具名聚合
#     （`unnamed: true`，带 `agents` 前 2 个 + `unnamed_label = UNNAMED_PROJECT_LABEL`）；`name` 是给素材的
#     自然说法（单一 Agent ≥ 60% → `{Agent 名} 里的日常`，否则 `这一年的随手记录`），绝不把目录名当项目名。
#     `activity.busiest_day.project` / `activity.latest_night.project` 只有显式项目用权威项目名；零散记录用
#     `UNNAMED_PROJECT_LABEL` 并标 `project_unnamed: true`。
#   - 项目身份 / 登记指纹版本：`projects.identity_schema` = PROJECT_IDENTITY_SCHEMA，旧结构 census 自动失效
#     （census_is_current）；`projects.registry_fingerprint` 记显式登记快照，用户改名后下次 generate 自动重算；
#     latest 仍只读落盘成品，重算只发生在生成 / 重扫路径。
#   - 四重护栏（CONTRACT v4.2 §6.2，P0-2 / P0-3）：①源开关走**黑名单**——`ctx.sources_disabled` 是 parser 的
#     `source.id`（`agent.claude_code → claude`，由 familiar_context 归一），**未在 ingest_sources 登记的解析器默认放行**；
#     `ctx.ingest_all_off` 为真时除 `familiar` 外全跳过；②`blocked_folders.json` 命中的目录**整条 Session 跳过**
#     （cwd / 仓库根 / 会话文件路径任一命中：不计 token 与费用、不进 corpus / prompt_pool / latest_night /
#     excluded_cwds / project_labels，条数记 `scan.blocked_sessions`）；③遗忘词经 `ctx.scrub` 按句过滤
#     （prompt_pool / projects[].quotes / latest_night.text / corpus 四个入池口）；④sensitive 记忆在收集期就不进
#     `ctx.claims`。`ctx=None`（独立 CLI / 评测仓）时四条全部不设：不放宽也不收紧。
#   - 零值隐藏（v3.3 §0.2）：agents / models / projects.top / channels / badges 里「所有度量都是 0」的行一律剔除；
#   - 除零一律显式给 0；返回值在出口处把非有限浮点归零（to_json 的 allow_nan=False 兜底）。
#   - activity.avg_user_chars 是**新增键**（human 会话用户原话平均字数，B1 的 longform 特征直接吃真实值），
#     不影响契约既有键；凌晨原话与关键词都先剔代码块 / 堆栈 / URL / 绝对路径 / 标签，再过 privacy.clean。
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import contextvars
import hashlib
import json
import logging
import math
import multiprocessing
import os
import re
import sqlite3
import threading
import time
import unicodedata
from dataclasses import replace
import zlib
from collections import Counter
from concurrent.futures import (FIRST_COMPLETED, CancelledError as _FutureCancelledError,
                                ProcessPoolExecutor, wait as _wait_futures)
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..agent_ingest import agent_of
from ..agent_ingest import aggregate as ingest_aggregate
from ..agent_ingest import sources as ingest_sources
from ..base import clock, oscompat
from . import archetypes, badges, billing, channels, persona_v3, privacy, scan_cache
from .familiar_context import validate_context
from .semantics import normalize_report_copy
from .parsers import OWN_SOURCE, common as parser_common, familiar as familiar_parser, familiar_db_path, iter_files, parse_file
from .pricing import PriceBook, agent_brand_id, is_long_context, model_brand_id, normalize_model, round_money
from .types import (PROJECT_IDENTITY_KINDS, PROJECT_IDENTITY_SCHEMA, ProjectIdentity, Session, Usage, UsageEvidence,
                    UsageSlice,
                    cutoff_metadata, day_key, iso, local_dt, merge_usage_snapshots, to_json, usage_of)

log = logging.getLogger("pam.annual_report.census")

SCHEMA = "pam.annual_report.census/1"
# 采集与清洗口径的版本号（**不是** SCHEMA：SCHEMA 是键的形状，这里说的是「这份数据的内容是按哪一套判据筛出来的」）。
#
# 含义：任何会改变 `sessions` / `prompt_pool` / `quotes` / `projects` 内容的判据变更，都要把这个数 +1 ——
#   入池口 / 过滤条件 / 清洗规则 / 占位名与噪声目录的词表 / 夜间与周末边界 / 摘录条数与字数上限，
#   凡是「同一份盘面按新口径重扫会得到不同内容」的改动都算。**只加不影响内容的键**（纯展示字段、取证计数）不算。
# 为什么要它：落盘的 census 是**上一套口径**的产物，复用缓存就复用它的过滤结果。隐私相关的判据改完之后
#   （比如 v5 U2 的「模板句不进原话池」），老用户的 state.json 里那份旧 census 会把模板句原样带回来 ——
#   靠人记得传 force=True 不是办法，所以老 census 与这个数不一致时由 rpc 自动重扫（见 census_is_current）。
# 版本史（每次 +1 记一行说清改了什么判据）：
#   1 —— 起版：v5 U2 的模板句过滤（`privacy.is_instruction_like` 挡掉 `[子任务] …` / `[系统]` / tool schema
#        等宿主写给执行者的句子）进原话池判据；此前落盘的 census 都是「模板句可能在池里」的旧口径。
#   2 —— 以 human_turns 统计本人发言的会话、天数和消息数。
#   3 —— Cursor 的 transcript 和 IDE 聊天库中同一次会话只计一份。
#   4 —— 使用统一网络策略，隐藏共享地址及 Tailnet 域名。
#   5 —— DSH 同时报告读写缓存时，按逐轮总量判断输入是否已包含缓存读。
#   6 —— 外部 Agent 读取改走唯一逻辑读取策略（同逻辑 Agent / 两 Cursor parser 联合开关，冲突 fail-closed）；
#        项目身份必须来自显式登记 / 原生元数据（工作目录 basename / git 根不再自动成为项目）。
#        账单四维 / 成本 / 价格快照收口到 billing.py；切片带来源字段证据（reported/available），
#        旧缓存不再被当成“来源明确报了 0”。
#   7 —— 文件级权限过滤前移到发现后、解析/缓存前；census 绑定 privacy_fingerprint；
#        project.json 文件登记进入主题/项目指纹；work_graph.main 与设备边界进入身份；scan_usage 按逐轮证据判定完整性。
#   8/9 —— 逐条用户原话时间、隐私与身份收口的历史版本。
#   10 —— 排除当前年报控制输入及其后续用户文本；省略号/占位/派单信封在截断前剔除；
#         原话时间逐事件配对后才选凌晨；Prompt 按原始消息事件计数。旧 census 必须重扫，不能复活旧引文。
#   17 —— Codex 迟到 last 补齐首轮与嵌套缓存回执计量修正；旧落盘 census 可能含修复前计量，必须重扫。
#   19 —— Codex 按轮识别重复的用量快照，不再漏算跨轮相同用量。
#   20 —— 远端会话与水位来自同一只读快照（读失败 fail closed），覆盖不完整时费用不宣告完整；
#        远端数据版本号进入水位，未完整/未计价账单不再使用四项合计公式。
#   19 —— 纳入远端 Agent 会话与设备开关，仅计上报的远端用量。
#   20 —— 排除图片附件、外部发送者信封与 harness 注入时间戳，重扫旧原话池。
#   21 —— 连续活跃与热力图同源，年度最晚按本地时分取值，统一展示品牌与中文标点。
#   22 —— 原话、主题和夜间样本排除机器标识，旧盘面不能重新交付含编号的引文。
#   23 —— 排除后台回执和定时任务，剥离时间采样后保留同条真人原话。
#   24 —— persona_signals["local_model_sessions_all"] 统计全天涉及本地模型的会话，旧缓存须重扫。
CENSUS_VERSION = 24
MAX_WORKERS = 4  # 契约 §4.4：默认 min(4, cpu_count)
SERIAL_FILE_LIMIT = 8  # 小盘面（测试 / 空盘）不起进程池，直接串行跑同一套代码
CHUNK_FACTOR = 4
CHUNK_MAX_FILES = 64  # 小归档也有独立解压和入库成本
CHUNK_MAX_BYTES = 64 << 20  # 压缩文件按盘上字节，超过上限的文件独占一批
BATCH_TIMEOUT_S = 180.0  # 整个池连续没有完成批次的秒数
POOL_POLL_S = 1.0  # 等待进程池时每秒检查一次取消 / 超时
SCAN_LOCK_FILE = ".scan.lock"  # 同一数据目录（annual_report）的跨进程 / 跨线程扫描锁
SCAN_LOCK_POLL_S = 0.05  # 等锁时的取消检查间隔（避免忙等，也保证取消及时响应）
SCAN_LOCK_TIMEOUT_S = 180.0  # 等锁上限（秒）；超时抛 TimeoutError，不无限等待

NIGHT_END_MINUTES = 5 * 60  # 夜间窗口 00:00–05:00（含 05:00 那一分钟）：v3.3 §2.1 口径，旧的 05:30 边界已改
WEEKEND_WEEKDAY_FROM = 5  # date.weekday() >= 5 即周六 / 周日（weekend_share / weekend_days 的口径）
QUANTILES = (0.25, 0.5, 0.75, 0.9)  # heatmap_quantiles 的四档：p25 / p50 / p75 / p90
LATEST_NIGHT_CHARS = 120  # 凌晨原话 ≤ 120 字（契约 §5.8）
MAX_SESSION_MINUTES = 24 * 60  # 单个会话超过一天算数据噪声（跨天聚合 / 时间戳错行），封顶 1440 分钟
KEYWORD_TOP = 12  # keywords.top 取 12
PHRASE_TOP = 3  # keywords.phrases 取 3
PROMPT_POOL_MAX = 200  # prompt_pool 最多 200 条真人原话（P4 高频 Prompt 的原料，只做文本池不参与任何比率）
PROJECT_TOP = 5  # projects.top 最多 5 条（§5.10）
# v4.2 §6.4：每个 Top 项目与最忙日实采 6–10 条真实用户首句，只喂 semantics 归纳项目名，落盘前剥掉。
PROJECT_QUOTE_MAX = 10
PROJECT_QUOTE_CHARS = 120
SEMANTIC_QUOTE_TOP = 8  # 只有前 8 个项目值得花模型预算去命名（再多就是噪声）
# 历史常量（保留导出给只读夹具 / 外部引用）：新口径不再用次数 / token 占比判真假，显式项目 1 次也保留。
MIN_PROJECT_SESSIONS = 3
PASSERBY_TOKEN_SHARE = 0.02
# G2：具名项目一个都没有时的**聚合展示行**（不是把占位名放回来）。用户全年只在一个通用目录
# （字面叫 `project`）里干活时，`projects.top` 不能空着让下游（semantics / themes / 卡片）一起裸奔。
UNNAMED_ROLLUP_AGENT = "{agent} 里的日常"   # 单一 Agent 占绝对多数时的说法
UNNAMED_ROLLUP_PLAIN = "这一年的随手记录"    # 认不出单一主力时的说法（同样不含任何占位词）
UNNAMED_ROLLUP_AGENTS = 2                  # 这一行只带占多数的前 2 个 Agent id
ROLLUP_AGENT_MAJORITY = 0.6                # 「绝对多数」的门槛：单一 Agent ≥ 60% 的 Session 才敢拿它的名字说话
MODEL_TOP = 10  # models 列表最多 10 条（契约未定上限，取最近似「总览」的规模）
AGENT_UNKNOWN = "unknown"
PROJECT_UNKNOWN = "unknown"
# G2 收口：具名项目一个都不剩的盘面（`projects.top` 只留一行 `unnamed: true` 聚合）在**项目语义位**上
# 一律叫这个名字 —— `activity.busiest_day.project` / `activity.latest_night.project` / 模板的项目位 /
# 叙事切片的项目段，用的都是这一份。全仓只此一份：别的模块 import 它、模板读 `projects.top[].unnamed_label`
# 落盘后的那句，谁都不许再写一份同义文案（`privacy.PLACEHOLDER_PROJECT_NAME` 只服务「有具名项目、
# 恰好这一条没名字」的旧盘面，两回事）。
UNNAMED_PROJECT_LABEL = "零散记录/未归到具名项目"

# ---- 项目聚合的噪声口径（v3.3 修订）：这些目录不是「项目」，整条会话不进 by_project，只记 projects.excluded。
# 临时 / 缓存目录前缀（macOS 的 /tmp 其实就是 /private/tmp，两个都认）
PROJECT_NOISE_PREFIXES = ("/tmp", "/private/tmp", "/var/tmp", "/private/var", "/var/folders", "/dev/shm")
# 依赖 / 构建产物目录名：出现任意一层就不是人写的项目（dist / build 底下的纯产物目录同理）
PROJECT_NOISE_SEGMENTS = frozenset({"node_modules", "__pycache__", "site-packages", "dist", "build",
                                    ".git", ".venv", ".cache", ".tox", ".mypy_cache", ".pytest_cache",
                                    ".next", ".nuxt", ".gradle", ".cargo"})
# 家目录的父目录：`/Users/<用户名>`、`/home/<用户名>` 这种形状才算「家目录本身」
HOME_PARENTS = frozenset({"Users", "home"})


# ---------------------------------------------------------------- 时区 / 时间


def _system_tz_name() -> str:
    """系统本地时区名（zoneinfo 认的名字，如 Asia/Shanghai）：/etc/localtime 的符号链接优先，认不出给 UTC。"""
    env_tz = (os.environ.get("TZ") or "").strip()
    if env_tz:
        return env_tz
    try:
        resolved = Path("/etc/localtime").resolve()
    except OSError as exc:  # 没有 /etc/localtime 的精简镜像
        log.debug("读不了 /etc/localtime，按时区变量兜底：%s", exc)
        return "UTC"
    parts = resolved.parts
    if "zoneinfo" in parts:
        index = parts.index("zoneinfo")
        name = "/".join(parts[index + 1:])
        if name:
            return name
    return "UTC"


def _zone(name: str | None) -> tuple[tzinfo, str]:
    """时区名 → (tzinfo, 名字)：认不出就退回系统时区，再不行退回 UTC，绝不抛。"""
    if name:
        try:
            return ZoneInfo(name), name
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            log.debug("时区名认不出，改用系统时区：%r（%s）", name, exc)
    fallback = _system_tz_name()
    try:
        return ZoneInfo(fallback), fallback
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        log.debug("系统时区 %r 也认不出，按 UTC 算：%s", fallback, exc)
        return timezone.utc, "UTC"


def _minutes_of_day(ts: float, zone: tzinfo) -> int:
    """epoch 秒 → 本地「当天第几分钟」（0..1439），凌晨窗口与 hourly 桶都按它判。"""
    dt = local_dt(ts, zone)
    return dt.hour * 60 + dt.minute


def _is_night(ts: float, zone: tzinfo) -> bool:
    """本地 00:00–05:00（含 05:00 那一分钟）算夜间：v3.3 §2.1 的 night_share 口径（旧边界是 05:30）。"""
    return _minutes_of_day(ts, zone) <= NIGHT_END_MINUTES


def _is_weekend(moment: datetime) -> bool:
    """本地时间落在周六 / 周日（weekend_share / weekend_days 的口径：按会话开始的本地日判）。"""
    return moment.weekday() >= WEEKEND_WEEKDAY_FROM


def _year_bounds(year: int, zone: tzinfo) -> tuple[float, float]:
    """目标年的 [since, until) epoch 边界：1-1 00:00:00 本地 → 次年 1-1 00:00:00 本地。"""
    since = datetime(year, 1, 1, tzinfo=zone).timestamp()
    until = datetime(year + 1, 1, 1, tzinfo=zone).timestamp()
    return since, until


def _year_days(year: int) -> list[str]:
    """目标年逐日键（365 / 366 条）：热力图固定全年逐日，缺的日子补 0。"""
    day = date(year, 1, 1)
    end = date(year, 12, 31)
    out: list[str] = []
    while day <= end:
        out.append(day.isoformat())
        day += timedelta(days=1)
    return out


# ---------------------------------------------------------------- 并行扫盘


class _ScopedCache(str):
    """携带屏蔽目录 / 强制绕过开关的缓存库路径（仍是 str，进程池可按五元组 job 正常序列化）。"""

    def __new__(cls, value: str, blocked: tuple[str, ...] = (), bypass_cache: bool = False):
        obj = super().__new__(cls, value)
        obj.blocked = tuple(blocked)
        obj.bypass_cache = bool(bypass_cache)
        return obj

    def __reduce__(self):
        return (_ScopedCache, (str(self), self.blocked, self.bypass_cache))


_BYPASS_SCAN_CACHE: ContextVar[bool] = ContextVar("pam_annual_report_bypass_scan_cache", default=False)


@contextmanager
def bypass_scan_cache(enabled: bool = True):
    """在当前执行上下文里强制绕过 scan_cache 旧缓存读取（force 重扫用，由 runner 调用）。"""
    token = _BYPASS_SCAN_CACHE.set(bool(enabled))
    try:
        yield
    finally:
        _BYPASS_SCAN_CACHE.reset(token)


def bypass_cache_enabled() -> bool:
    """当前上下文是否处于强制绕过解析缓存的扫描里。"""
    return bool(_BYPASS_SCAN_CACHE.get())


def _parse_chunk(job: tuple) -> tuple[list[Session], dict[str, int]]:
    """子进程的活：一个（源, 一批文件, 缓存库）→ (Session 列表, 这一批的缓存命中计数)。

    v4.2 §1.2：解析层统一返回 `list[Session]`（一个文件可以产出多条 Session）。
    v4.2 §6.1：每个文件先问 `scan_cache`——(source_id, path, size, mtime_ns, year) 没变就直接读回上一次的
    解析结果，二次扫描从分钟级压到秒级；缓存库路径按字符串传进子进程（连接不许跨进程共享）。

    命中的计数**必须在子进程里取差值再交回**：`scan_cache.stats()` 是进程内计数器，父进程读到的是 0
    （进程池里的命中全发生在子进程里，第一版就踩了这个坑，`scan.cache_hit` 永远是 0）。
    """
    source, paths, year, tz_name, cache = job[:5]
    exclude = job[5] if len(job) > 5 else None
    bypass_cache = bool(getattr(cache, "bypass_cache", False))
    zone, _ = _zone(tz_name)
    blocked = tuple(getattr(cache, "blocked", ()) or ())
    before = scan_cache.stats()
    out: list[Session] = []

    def _safe_rows(rows: list[Session]) -> list[Session]:
        return [session for session in rows
                if not _session_blocked(session, _tidy_cwd(session.cwd), _tidy_cwd(session.cwd), blocked)]

    def _all_safe(rows: list[Session]) -> bool:
        return len(_safe_rows(rows)) == len(rows)

    sid = str(getattr(source, "id", "") or "")
    scope_key = hashlib.sha256(json.dumps(sorted({_scope_path_identity(x) for x in blocked})).encode("utf-8")).hexdigest()[:16] if blocked else ""
    cache_sid = f"{sid}|scope:{scope_key}" if blocked else sid
    for raw in paths:
        path = Path(raw)
        if sid == "familiar":
            # 活跃 pam.db 的主库 size/mtime 看不到 WAL 里的新消息，也不能命中未按本轮边界过滤的旧样本。
            out.extend(familiar_parser.parse_scoped(
                source, path, year=year, tz=zone, exclude=exclude if isinstance(exclude, dict) else None))
            continue
        def parse(_p=path, _s=source):
            return parse_file(_s, _p, year=year, tz=zone)
        if blocked:
            # 缓存键绑定当前隐私范围：过滤后的安全子集不能在被解除屏蔽后用普通 key 当成完整文件命中。
            out.extend(scan_cache.get_or_parse(
                cache, source_id=cache_sid, path=path, year=year,
                parse=parse, keep=_all_safe, sanitize=_safe_rows, bypass_cache=bypass_cache))
        else:
            out.extend(scan_cache.get_or_parse(
                cache, source_id=str(getattr(source, "id", "") or ""), path=path, year=year,
                parse=parse, bypass_cache=bypass_cache))
    after = scan_cache.stats()
    delta = {key: int(after.get(key, 0)) - int(before.get(key, 0)) for key in ("hit", "miss", "skip")}
    return out, delta


def _chunks(files: Sequence[tuple[Any, Path]], workers: int, year: int, tz_name: str,
            cache: str | None = None, exclude: dict[str, Any] | None = None) -> list[tuple]:
    """同源内顺序切批。双上限避免文件数增加时把数 GB 压进同一个 future。"""
    grouped: dict[str, tuple[Any, list[Path]]] = {}
    for source, path in files:
        key = str(getattr(source, "id", "") or "")
        grouped.setdefault(key, (source, []))[1].append(path)
    size = min(CHUNK_MAX_FILES, max(1, math.ceil(len(files) / max(1, workers * CHUNK_FACTOR))))
    jobs: list[tuple] = []
    for source, paths in grouped.values():
        batch: list[str] = []
        weight = 0
        for path in paths:
            try:
                nbytes = path.stat().st_size if size > 1 else 0
            except OSError:
                # 发现后移动或不可访问的路径仍交给原解析器处理，不与其它文件合批。
                nbytes = CHUNK_MAX_BYTES
            if not batch or len(batch) >= size or weight >= CHUNK_MAX_BYTES or weight + nbytes > CHUNK_MAX_BYTES:
                batch = []
                weight = 0
                job = (source, batch, year, tz_name, cache)
                jobs.append((*job, exclude) if exclude is not None else job)
            batch.append(str(path))
            weight += nbytes
    return jobs


def _collect(files: Sequence[tuple[Any, Path]], *, year: int, tz_name: str, workers: int,
             progress: Callable[[str], None] | None, cache: str | None = None,
             cache_stats: dict[str, int] | None = None, ctx: Any = None,  # default-ok: 独立模式无宿主上下文，None=不设额外护栏
             blocked: tuple[str, ...] = (), exclude: dict[str, Any] | None = None,
             cancel_check: Callable[[], bool] | None = None,
             skip_device_sources: frozenset[tuple[str, str]] = frozenset(),  # default-ok: 空元组=无屏蔽目录
             remote_snapshot: Any = None,
             remote_snapshot_out: dict[str, Any] | None = None,
             bypass_cache: bool = False) -> list[Session]:
    """跨批次合并扫描结果，按常规采集的规则优先采用本年度已解析的 Cursor transcript 与远端入库会话。"""
    sessions = _parse_batches(files, year=year, tz_name=tz_name, workers=workers, progress=progress,
                              cache=cache, cache_stats=cache_stats, blocked=blocked, exclude=exclude,
                              cancel_check=cancel_check, bypass_cache=bypass_cache)
    # 只用本轮获准读取的 pam.db。远端水位不能使用本地文件 stat 缓存。
    # 全关（ingest_all_off）时连远端快照都不读：关闭源不是失败源，不能因为坏库 / 缺库把年报整轮挡掉。
    db = next((path for src, path in files if getattr(src, "id", "") == OWN_SOURCE.id), None)
    all_off = bool(getattr(ctx, "ingest_all_off", False))
    device_off = _device_off_pairs(ctx)
    snapshot = None if all_off else remote_snapshot
    if snapshot is None and db is not None and not all_off:
        snapshot = familiar_parser.read_remote_snapshot(
            db, year=year, tz=_zone(tz_name)[0], disabled=_disabled_parser_ids(ctx),
            device_off=device_off,
            local={(s.agent, s.session_id) for s in sessions},
            skip_device_sources=skip_device_sources,
            agent_db=familiar_parser.familiar_agent_db_path(Path(db).parent))
    if remote_snapshot_out is not None:
        remote_snapshot_out["snapshot"] = snapshot
    if snapshot is not None and not all_off:
        remote_rows = _snapshot_field(snapshot, "sessions", snapshot)
        if isinstance(remote_rows, (list, tuple)):
            sessions.extend(row for row in remote_rows if (row.source, _remote_device(row)) not in device_off)
    transcripts = {s.session_id for s in sessions if s.source == "cursor" and s.session_id}
    seen_workbuddy: set[str] = set()
    result = []
    for session in sessions:
        if blocked and _session_blocked(session, session.cwd, session.cwd, blocked):
            session.privacy_blocked = True
            result.append(session)
            continue
        if session.source == "cursor_db" and session.session_id in transcripts:
            continue
        if session.source == "workbuddy" and not session.slices:
            if session.session_id in seen_workbuddy:
                continue
            seen_workbuddy.add(session.session_id)
        result.append(session)
    return _unique_receipts(result)


def _snapshot_field(snapshot: Any, key: str, default: Any = None) -> Any:
    if snapshot is None:
        return default
    if isinstance(snapshot, Mapping):
        return snapshot.get(key, default)
    return getattr(snapshot, key, default)


def _unique_receipts(sessions: list[Session]) -> list[Session]:
    """Assign copies after scoped cache reads, never strip receipts from the file cache."""
    ordered = sorted(sessions, key=lambda item: (not item.human, item.started_at, item.ended_at, item.path, item.cwd))
    snapshots = {}
    parents = {}
    for session in ordered:
        if session.privacy_blocked:
            continue
        if session.source == "claude":
            for piece in session.slices:
                key = piece.replay_key
                if key:
                    snapshots[key] = (merge_usage_snapshots(snapshots[key], piece.usage)
                                      if key in snapshots else piece.usage)
        elif session.source == "codex":
            for piece in session.slices:
                if piece.replay_key:
                    parent = piece.replay_key.partition(":")[0]
                    if parent:
                        parents[hashlib.sha256(session.session_id.encode()).hexdigest()] = parent
                    break
    seen = set()
    kept = []
    for session in ordered:
        if session.privacy_blocked:
            kept.append(session)
            continue
        if session.source == "codex":
            root = hashlib.sha256(session.session_id.encode()).hexdigest()
            visited = set()
            while root in parents and root not in visited:
                visited.add(root)
                root = parents[root]
        unique = []
        changed = False
        for piece in session.slices:
            key = piece.replay_key
            if key and session.source == "codex":
                key = root + piece.replay_key.partition(":")[2]
            if key in seen:
                changed = True
                continue
            if key:
                seen.add(key)
            if key in snapshots and snapshots[key] is not piece.usage:
                usage = snapshots[key]
                piece = replace(piece, usage=usage, long_context=is_long_context(piece.model, usage))
                changed = True
            unique.append(piece)
        if changed:
            if not unique and not session.usage_missing and not session.zero_usage_evidence:
                continue
            session.slices = tuple(unique)
            session.usage = usage_of(unique)
        kept.append(session)
    return kept


_POOL_LOCK = threading.Lock()  # 无法使用目录文件锁时的进程内退路


def _worker_init() -> None:
    """降低扫描子进程调度优先级，保证扫盘期间 Core 主事件循环与健康检查保持响应。"""
    nice = getattr(os, "nice", None)
    if callable(nice):
        try:
            nice(10)
        except OSError:
            pass


def _scan_cancelled(cancel_check: Callable[[], bool] | None = None) -> bool:
    """当前扫描是否已被发起方取消：census 的请求 token + 调用方传入的 cancel_check 回调。"""
    if _request_cancelled():
        return True
    if cancel_check is not None:
        try:
            return bool(cancel_check())
        except (AttributeError, TypeError, ValueError, KeyError, IndexError, OSError, RuntimeError,
                UnicodeError, LookupError, ArithmeticError, ImportError) as exc:  # 回调坏掉不能反过来打断扫描
            log.debug("cancel_check 判定失败，按未取消继续：%s", exc)
            return False
    return False


def _abort_pool(pool: ProcessPoolExecutor) -> None:
    """取消 / 超时 / 异常：不等待进程池收尾，立刻取消未开始任务并回收仍存活的子进程。"""
    from ..base import oscompat

    raw = getattr(pool, "_processes", None)
    procs = list(raw.values()) if isinstance(raw, dict) else []
    try:
        pool.shutdown(wait=False, cancel_futures=True)
    except (OSError, RuntimeError, ValueError) as exc:
        log.debug("进程池 shutdown(wait=False) 失败，继续回收子进程：%s", exc)
    raw_after = getattr(pool, "_processes", None)
    if isinstance(raw_after, dict):
        for proc in raw_after.values():
            if proc not in procs:
                procs.append(proc)
    pids = []
    for proc in procs:
        try:
            if proc.is_alive() and proc.pid:
                pids.append(int(proc.pid))
        except (OSError, RuntimeError, ValueError):
            pass
    if pids:
        try:
            oscompat.stop_trees(pids, grace_s=1.5)
        except (OSError, RuntimeError, ValueError):
            pass
    for proc in procs:
        try:
            proc.join(timeout=1.0)
        except (OSError, RuntimeError, ValueError):
            pass


@contextlib.contextmanager
def _scan_lock(cache: str | None, cancel_check: Callable[[], bool] | None = None) -> Iterator[None]:
    """整个解析周期独占同目录的执行权。无明确数据目录或只读时只做进程内互斥。"""
    with contextlib.ExitStack() as cleanup:
        lock_file = None
        if cache or os.environ.get("PAM_HOME"):
            path = (Path(cache) if cache else scan_cache.cache_path()).expanduser().with_name(SCAN_LOCK_FILE)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                lock_file = cleanup.enter_context(path.open("a+b"))
            except OSError as exc:
                log.debug("扫描锁文件不可用，退回进程内串行：%s", exc)
        deadline = time.monotonic() + SCAN_LOCK_TIMEOUT_S
        while True:
            if _scan_cancelled(cancel_check):
                raise _FutureCancelledError("annual report scan cancelled")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"census scan lock timeout after {SCAN_LOCK_TIMEOUT_S}s")
            pause = min(SCAN_LOCK_POLL_S, remaining)
            if lock_file is None:
                if _POOL_LOCK.acquire(timeout=pause):
                    cleanup.callback(_POOL_LOCK.release)
                    break
                continue
            try:
                if oscompat.lock_nb(lock_file.fileno()):
                    cleanup.callback(oscompat.unlock, lock_file.fileno())
                    break
            except OSError as exc:
                log.debug("扫描文件锁不可用，退回进程内串行：%s", exc)
                lock_file = None
                continue
            time.sleep(pause)
        if _scan_cancelled(cancel_check):
            raise _FutureCancelledError("annual report scan cancelled")
        yield


def _parse_batches(files: Sequence[tuple[Any, Path]], *, year: int, tz_name: str, workers: int,
                   progress: Callable[[str], None] | None, cache: str | None,
                   cache_stats: dict[str, int] | None,
                   blocked: tuple[str, ...] = (), exclude: dict[str, Any] | None = None,  # default-ok: 空元组=无屏蔽目录
                   cancel_check: Callable[[], bool] | None = None,
                   bypass_cache: bool = False) -> list[Session]:
    """扫盘入口：空盘立即返回；其余整次持扫描锁（按目录独立），覆盖串行 / spawn / 异常回退到收尾。"""
    if not files and not (cache and blocked):
        return []
    with _scan_lock(cache, cancel_check):
        if cache and blocked:
            # 等旧扫描退出后再清理，避免旧工作者在清理后写回已屏蔽的内容。
            scan_cache.clear(cache)
        return _parse_batches_owned(files, year=year, tz_name=tz_name, workers=workers, progress=progress,
                                    cache=cache, cache_stats=cache_stats, blocked=blocked, exclude=exclude,
                                    cancel_check=cancel_check, bypass_cache=bypass_cache)


def _parse_batches_owned(files: Sequence[tuple[Any, Path]], *, year: int, tz_name: str, workers: int,
                         progress: Callable[[str], None] | None, cache: str | None,
                         cache_stats: dict[str, int] | None,
                         blocked: tuple[str, ...] = (), exclude: dict[str, Any] | None = None,  # default-ok: 空元组=无屏蔽目录
                         cancel_check: Callable[[], bool] | None = None,
                         bypass_cache: bool = False) -> list[Session]:
    """扫盘主循环：spawn 进程池并行，池起不来（受限沙箱 / 无 /dev/shm）就退回串行同一套代码。

    强制 `spawn`：Linux 多线程进程（SQLite 连接 / 后台线程）下 `fork()` 会继承 SQLite 内部锁造成死锁。
    进程池等待期间每秒轮询取消与全池无进展超时；取消 / 超时立刻回收子进程，绝不把取消吞成半份假结果。
    `cache_stats` 传进来就把这一轮各批次的缓存命中累加进去（`scan.cache_hit / cache_miss` 的取证口径）。
    """
    scoped = (_ScopedCache(cache, blocked, bypass_cache)
              if cache is not None and (blocked or bypass_cache) else cache)
    jobs = _chunks(files, workers, year, tz_name, scoped, exclude)
    sessions: list[Session] = []
    if not jobs:
        return sessions
    total = len(jobs)
    tally = cache_stats if cache_stats is not None else {}

    def confirm(delta: dict[str, int], index: int) -> None:
        for key, value in delta.items():
            tally[key] = int(tally.get(key, 0)) + int(value)
        token = _REQUEST_TOKEN.get()
        if token is not None:
            token.advance(0, index)

    if cache is not None:
        scan_cache.prepare_cache(cache)

    def run_serial(reason: str = "") -> list[Session]:
        sessions.clear()
        tally.clear()
        for index, job in enumerate(jobs, 1):
            if _scan_cancelled(cancel_check):
                raise _FutureCancelledError("annual report scan cancelled")
            rows, delta = _parse_chunk(job)
            sessions.extend(rows)
            confirm(delta, index)
            if progress:
                if reason:
                    progress(f"解析 {index}/{total} 批（{reason}，{len(sessions)} 条 Session）")
                else:
                    progress(f"解析 {index}/{total} 批（{len(sessions)} 条 Session）")
        if _scan_cancelled(cancel_check):
            raise _FutureCancelledError("annual report scan cancelled")
        return sessions

    if workers <= 1 or len(files) <= SERIAL_FILE_LIMIT:
        return run_serial()

    mp_ctx = multiprocessing.get_context("spawn")
    try:
        pool = ProcessPoolExecutor(max_workers=workers, mp_context=mp_ctx, initializer=_worker_init)
    except (OSError, RuntimeError, ValueError) as exc:  # 进程池受限：同一条代码路径串行跑完，不降级到假数据
        log.debug("进程池起不来，退回串行扫盘：%s", exc)
        return run_serial("串行")

    ok = False
    try:
        next_submit = 0
        pending: dict[Any, int] = {}
        # 已解析的 Session 本就需要保留到聚合。按原下标存放，完成顺序只影响调度和进度。
        batches: list[list[Session]] = [[] for _ in jobs]
        done = row_count = 0
        last_batch_at = time.monotonic()
        while done < total:
            if _scan_cancelled(cancel_check):
                _abort_pool(pool)
                pool = None
                raise _FutureCancelledError("annual report scan cancelled")
            while next_submit < total and len(pending) < workers:
                if _scan_cancelled(cancel_check):
                    _abort_pool(pool)
                    pool = None
                    raise _FutureCancelledError("annual report scan cancelled")
                fut = pool.submit(_parse_chunk, jobs[next_submit])
                pending[fut] = next_submit
                next_submit += 1
            finished, _ = _wait_futures(pending, timeout=POOL_POLL_S, return_when=FIRST_COMPLETED)
            if not finished and time.monotonic() - last_batch_at > BATCH_TIMEOUT_S:
                log.warning("扫描超时：%.1fs 无批次完成，已完成 %d/%d，未完成批次 %s",
                            BATCH_TIMEOUT_S, done, total,
                            [(i, getattr(jobs[i][0], "id", ""), len(jobs[i][1])) for i in pending.values()])
                raise TimeoutError(f"census batch timeout after {BATCH_TIMEOUT_S}s")
            for fut in finished:
                idx = pending.pop(fut)
                rows, delta = fut.result()
                last_batch_at = time.monotonic()
                batches[idx] = rows
                done += 1
                row_count += len(rows)
                confirm(delta, done)
                if progress:
                    progress(f"解析 {done}/{total} 批（{row_count} 条 Session）")
        if _scan_cancelled(cancel_check):
            raise _FutureCancelledError("annual report scan cancelled")
        ok = True
        return [row for batch in batches for row in batch]
    except (_FutureCancelledError, TimeoutError):
        raise
    except (OSError, RuntimeError, ValueError) as exc:  # 进程池受限：同一条代码路径串行跑完，不降级到假数据
        if pool is not None:
            _abort_pool(pool)
            pool = None
        if _scan_cancelled(cancel_check):
            raise _FutureCancelledError("annual report scan cancelled") from exc
        log.debug("进程池执行失败，退回串行扫盘：%s", exc)
        return run_serial("串行")
    finally:
        if pool is not None:
            if ok:
                try:
                    pool.shutdown(wait=True, cancel_futures=True)
                except (OSError, RuntimeError, ValueError) as exc:
                    log.debug("进程池正常收尾失败：%s", exc)
            else:
                _abort_pool(pool)


def _filter_discovered_files(files: Sequence[tuple[Any, Path]], ctx: Any) -> tuple[
        list[tuple[Any, Path]], int, int]:
    """发现文件后立刻按已知来源/路径权限过滤；只有解析后才知道的 cwd 留给聚合阶段检查。"""
    disabled = _disabled_parser_ids(ctx)
    all_off = bool(getattr(ctx, "ingest_all_off", False)) if ctx is not None else False
    blocked = tuple(str(x) for x in (getattr(ctx, "blocked_dirs", ()) or ())) if ctx is not None else ()
    allowed: list[tuple[Any, Path]] = []
    skipped = blocked_files = 0
    for source, path in files:
        sid = str(getattr(source, "id", "") or "")
        if _source_off(sid, disabled, all_off):
            skipped += 1
            continue
        if blocked and _under_blocked(str(path), blocked):
            blocked_files += 1
            continue
        allowed.append((source, path))
    return allowed, skipped, blocked_files


def _discovery_blocked_units(home: Path, blocked: tuple[str, ...], disabled: frozenset[str], *, all_off: bool = False) -> int:
    """被发现的已屏蔽子树/数据库数量（仅用路径结构与 realpath 剪枝，不进入目录或读取元数据）。"""
    if not blocked:
        return 0
    def canon(value: Any) -> str:
        try:
            return os.path.realpath(str(value)).casefold().rstrip("/") or "/"
        except OSError:
            return _tidy_cwd(str(value)).casefold().rstrip("/") or "/"
    blocked_ids = [canon(item) for item in blocked if canon(item) and canon(item) != "/"]
    if not blocked_ids:
        return 0
    units = 0
    seen: set[tuple[str, str]] = set()
    for src in (*ingest_sources.SOURCES, OWN_SOURCE):
        if all_off and src.id != OWN_SOURCE.id:
            continue
        if _source_off(str(src.id), disabled, False):
            continue
        roots = ([familiar_db_path(home)] if src.id == OWN_SOURCE.id else ingest_sources.roots(src, h=home))
        for root in roots:
            if root is None:
                continue
            r = canon(root)
            if not r or r == "/":
                continue
            for b in blocked_ids:
                if b != r and not b.startswith(r + "/"):
                    continue
                key = (r, b)
                if key not in seen:
                    seen.add(key)
                    units += 1
    return units


# ---------------------------------------------------------------- 名称


def _cache_target(progress: Callable[[str], None] | None = None) -> Path | None:
    """增量缓存库的落点（v4.2 §6.1）：`<data_dir>/annual_report/scan_cache.sqlite`。

    建不出来的情况（数据目录只读、磁盘满）一律当作「这次不用缓存」直接返回 None——缓存是提速手段，
    它不可用的时候扫描照常跑完，只是慢一点。
    """
    try:
        path = scan_cache.cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    except OSError as exc:
        if progress:
            progress(f"增量缓存不可用，这次全量解析：{exc}")
        log.debug("增量缓存目录建不出来，本次不启用：%s", exc)
        return None


def _agent_names() -> dict[str, str]:
    """源 id / agent key → 展示名（Claude Code / Codex …），从发现表读，读不到就美化 key。"""
    names: dict[str, str] = {}
    for source in getattr(ingest_sources, "SOURCES", ()):
        display = str(getattr(source, "name", "") or "")
        if not display:
            continue
        names.setdefault(str(getattr(source, "agent", "") or ""), display)
        names.setdefault(str(getattr(source, "id", "") or ""), display)
    return names


def _pretty(key: str) -> str:
    """认不出的 id → 展示名：`codex_cli` → `Codex Cli`。"""
    return (key or AGENT_UNKNOWN).replace("_", " ").replace("-", " ").title()


def _model_name(book: PriceBook, canonical: str) -> str:
    """canonical 模型 id → 展示名：统一走产品 model_display 规范（经 PriceBook.display_name）。"""
    return book.display_name(canonical)


def _tidy_cwd(cwd: str) -> str:
    """cwd 归一化：反斜杠统一、去尾分隔符、折叠多余斜杠（projects.count 的口径）。"""
    text = str(cwd or "").strip().strip("\"'").replace("\\", "/")
    while "//" in text:
        text = text.replace("//", "/")
    if not text:
        return ""
    if text == "/":
        return "/"
    trimmed = text.rstrip("/")
    if re.match(r"^[A-Za-z]:$", trimmed):
        return trimmed + "/"
    return trimmed or "/"


def _lexical_path_identity(raw: Any) -> str:
    """关闭来源根的权限身份：只做词法 readlink 解析实际链目标，不 stat/realpath 进入关闭树。"""
    text = _tidy_cwd(str(raw or ""))
    if not text:
        return ""
    try:
        from .parsers import _lex_resolve_symlinks
        real = _lex_resolve_symlinks(text, ())
    except (OSError, ValueError, TypeError, KeyError, ImportError):
        real = text
    return (real.casefold().rstrip("/") or "/") + "|lex"


def _path_route_identity(raw: Any) -> str:
    """路径上每一段软链的原始前缀→目标链（readlink 词法，不 stat）：最终 inode 不变但改经关闭目录时指纹必须变化。"""
    text = _tidy_cwd(str(raw or ""))
    if not text.startswith("/"):
        return ""
    import posixpath
    cur = text
    hops: list[tuple[str, str]] = []
    for _ in range(40):
        parts = [x for x in cur.split("/") if x]
        changed = False
        for i in range(len(parts)):
            prefix = "/" + "/".join(parts[:i + 1])
            try:
                target = os.readlink(prefix)
            except OSError:
                continue
            parent = "/" + "/".join(parts[:i])
            joined = target if target.startswith("/") else os.path.join(parent or "/", target)
            rest = "/".join(parts[i + 1:])
            cur = posixpath.normpath(joined + (("/" + rest) if rest else ""))
            hops.append((prefix, target))
            changed = True
            break
        if not changed:
            break
    return json.dumps(hops, ensure_ascii=False, separators=(",", ":")) if hops else ""


def _scope_path_identity(raw: Any) -> str:
    """路径身份（仅用于权限比较与指纹）：解析符号链接/真实目录身份，保留根 `/`，大小写等价。"""
    text = _tidy_cwd(str(raw or ""))
    if not text:
        return ""
    try:
        real = os.path.realpath(os.path.expanduser(text))
    except OSError:
        real = text
    # 身份同时包含当前真实路径与 inode 稳定性：目录整体移入屏蔽目录时 inode 不变，但真实路径必须使旧复用失效。
    real_cf = real.casefold().rstrip("/") or "/"
    if real == "/":
        return "/"
    try:
        st = os.stat(real)
        return f"{real_cf}|inode:{st.st_dev}:{st.st_ino}"
    except OSError:
        return real_cf


# ---------------------------------------------------------------- 项目噪声判据


# 纯哈希目录名：6 位以上的十六进制串（必须含数字，否则 `facade` / `beefcake` 这种真词会被误伤）
_HEX_NAME = re.compile(r"[0-9a-fA-F]{6,}")


def _home_names(home: Path | None = None) -> set[str]:
    """这台机器的用户名候选：`Path.home().name`、`PAM_AGENT_HOME` 反推的末级目录名、显式扫描的家目录名。

    取不到（容器 / 服务账号没有家目录）不算错误，只是少一个候选。
    """
    names: set[str] = set()
    try:
        names.add(str(Path.home().name or ""))
    except (RuntimeError, OSError) as exc:  # HOME 未设 / 家目录不存在
        log.debug("取不到 Path.home()，用户名候选只按环境变量判：%s", exc)
    env_home = (os.environ.get("PAM_AGENT_HOME") or "").strip()
    if env_home:
        names.add(Path(env_home).name)
    if home is not None:
        names.add(Path(home).name)
    return {name for name in names if name}


def _home_dirs(home: Path | None = None) -> set[str]:
    """家目录本身的归一化路径（cwd 落在这里的会话整条不算项目）：
    `Path.home()` / `PAM_AGENT_HOME` / 显式传入的扫描家目录，三者都认。"""
    candidates: list[str] = []
    try:
        candidates.append(str(Path.home()))
    except (RuntimeError, OSError) as exc:
        log.debug("取不到 Path.home()，家目录只按环境变量判：%s", exc)
    env_home = (os.environ.get("PAM_AGENT_HOME") or "").strip()
    if env_home:
        candidates.append(env_home)
    if home is not None:
        candidates.append(str(home))
    return {tidy for tidy in (_tidy_cwd(candidate) for candidate in candidates) if tidy}


def _hash_like(name: str) -> bool:
    """目录名是不是纯数字 / 纯哈希（`2026` 这种按日期建的临时目录、`9f3a1c2d` 这种哈希目录）：
    纯数字只要全是数字；哈希要 6 位以上十六进制且含数字（免得把 `facade` 这种真词当哈希）。"""
    text = (name or "").strip()
    if not text:
        return False
    if text.isdigit():
        return True
    return len(text) >= 6 and bool(_HEX_NAME.fullmatch(text)) and any(ch.isdigit() for ch in text)


_GIT_ROOT_CACHE: dict[str, str] = {}
GIT_MARKERS = (".git",)
GIT_ROOT_MAX_DEPTH = 8  # 从 cwd 往上最多看 8 层（再往上就是家目录 / 根，不该有仓库）


def _git_root(cwd: str, home_dirs: set[str]) -> str:
    """cwd → 它所在仓库的根（含 `.git` 的那一层）；不在仓库里就返回空串（调用方按 cwd 自己算）。

    为什么要它：同一个仓库的 `core/`、`web/`、`ops/` 在会话记录里是三个不同 cwd，各算一个项目会把
    「323 个项目」这种虚高数端到用户脸上。往上找 `.git`（目录或文件都算，worktree 的 `.git` 是文件）
    是仓库归属唯一稳的判据；找不到就老实承认它不是仓库，别拿目录名瞎猜。
    """
    text = _tidy_cwd(cwd)
    if not text or text == "/":
        return ""
    hit = _GIT_ROOT_CACHE.get(text)
    if hit is not None:
        return hit
    found = ""
    here = Path(text)
    for _ in range(GIT_ROOT_MAX_DEPTH):
        parent = here.parent
        if parent == here or str(parent) in home_dirs or str(here) == "/":
            break
        if any((here / marker).exists() for marker in GIT_MARKERS):
            found = str(here)
            break
        here = parent
    _GIT_ROOT_CACHE[text] = found
    return found


def _under_blocked(path: str, blocked: tuple[str, ...]) -> bool:
    """目录是否命中 blocked_folders：原路径与真实路径、大小写、软链别名/根目录使用同一判定。"""
    raw = _tidy_cwd(str(path or ""))
    if not raw or not blocked:
        return False
    raw_cf = raw.casefold()
    try:
        real = os.path.realpath(os.path.expanduser(raw)).casefold().rstrip("/") or "/"
    except OSError:
        real = raw_cf
    forms = {raw_cf.rstrip("/") or "/", real}
    for item in blocked:
        one = _tidy_cwd(str(item or ""))
        if not one:
            continue
        base_forms = {one.casefold().rstrip("/") or "/"}
        # 先看配置原文；命中直接返回，避免对已屏蔽目录做 realpath/stat 元数据访问。
        if any(base == "/" or f == base or f.startswith(base + "/") for base in base_forms for f in forms):
            return True
        try:
            base_forms.add(os.path.realpath(os.path.expanduser(one)).casefold().rstrip("/") or "/")
        except OSError:
            pass
        if any(base == "/" or f == base or f.startswith(base + "/") for base in base_forms for f in forms):
            return True
    return False


_SCRUB_CURRENT = object()


def _text_times(session: Session) -> list[float | None]:
    """逐条原话的真实活动时间；旧来源没有时间时返回 None（对解禁墓碑按未知历史时间保守挡）。"""
    texts = list(getattr(session, "user_texts", ()) or ())
    times = list(getattr(session, "user_times", ()) or ())
    if len(times) >= len(texts):
        return [float(x) if isinstance(x, (int, float)) else None for x in times[:len(texts)]]
    return [None] * len(texts)


def _text_event_ids(session: Session) -> list[str]:
    """与 `user_texts` 对齐的稳定事件键（只留在内部计数里，绝不进 HTML）。

    Familiar 使用消息主键派生的 `_msg_key`；其它来源用已去重样本的会话内位置。
    """
    texts = list(getattr(session, "user_texts", ()) or ())
    ids = list(getattr(session, "_user_event_ids", ()) or ())
    if len(ids) >= len(texts):
        return [str(x) or f"index:{i}" for i, x in enumerate(ids[:len(texts)])]
    seed = f"{getattr(session, 'source', '')}|{getattr(session, 'agent', '')}|{getattr(session, 'session_id', '')}|{getattr(session, 'path', '')}"
    return [f"{seed}|{i}" for i in range(len(texts))]


def _scrubbed(text: Any, ctx: Any, *, at: Any = _SCRUB_CURRENT) -> str:
    """遗忘词过滤（契约 §6.2 护栏③，P0-3）：命中遗忘词的**整句**丢掉，其余原样。

    `ctx` 没给 `scrub()`（独立模式 / 评测仓，`ctx=None`）就原样返回 —— 不放宽也不收紧。
    `scrub()` 返回空串表示这一句（或这段）全被遗忘词吃掉，调用方按「这条不入选」处理。
    """
    if not isinstance(text, str) or not text:
        return ""
    fn = getattr(ctx, "scrub", None)
    if not callable(fn):
        return text
    try:
        if at is _SCRUB_CURRENT:
            out = fn(text)
        else:
            try:
                out = fn(text, at=at)
            except TypeError:
                out = fn(text)
    except (AttributeError, TypeError, ValueError) as e:  # 上下文形状不对：宁可原样，也不许把整次扫描打断
        log.debug("遗忘词过滤失败，原样保留：%s", e)
        return text
    return out if isinstance(out, str) else ""


def _push_quotes(bucket: list[str], texts: Iterable[str], ctx: Any, *, times: Sequence[float] | None = None) -> None:
    """往一个项目的语义素材桶里塞首句：清洗 → 遗忘词过滤（护栏③）→ 去重 → 限长（6–10 条足够语义归纳）。"""
    if len(bucket) >= PROJECT_QUOTE_MAX:
        return
    for idx, raw in enumerate(texts):
        # v5 U2：模板句 / 系统提示 / 工具壳整条不进 —— 语义那一步会把它们抄成项目名再上屏。
        # 判据看**原始形态**（`_strip_noise` 会先把 `<system-reminder>` 这类信封标签剔掉，之后就认不出来了）。
        raw_text = _strip_harness_injected(raw)
        if not raw_text or privacy.MACHINE_TOKEN.search(raw_text) or privacy.is_non_evidence_text(raw_text):
            continue
        at = times[idx] if times and idx < len(times) else _SCRUB_CURRENT
        text = normalize_report_copy(_scrubbed(_collapse(privacy.clean(_strip_noise(raw_text))), ctx, at=at))
        if not text or len(text) < 4 or text in bucket:
            continue
        bucket.append(text[:PROJECT_QUOTE_CHARS])
        if len(bucket) >= PROJECT_QUOTE_MAX:
            return


def _project_dir_noise(cwd: str, home_dirs: set[str], home_names: set[str]) -> bool:
    """这个 cwd 算不算「不是项目」（v3.3 修订的项目口径）：命中任意一条就整条不计项目。

    1) cwd 为空或 `/`：没有归属，谈不上项目；
    2) 家目录本身：绝对路径等于 Path.home() / PAM_AGENT_HOME，或是 `/Users/<用户名>`、`/home/<用户名>` 这个形状；
    3) 临时目录前缀：/tmp、/private/var、/var/folders 之类（家目录里的真项目不受影响）；
    4) 依赖 / 构建产物：任意一层叫 node_modules / __pycache__ / dist / build / site-packages / .git / .venv …；
    5) 末级目录以 `.` 开头（.cache / .venv / .git / .claude …）；
    6) 末级目录名是纯数字 / 纯哈希。
    """
    text = _tidy_cwd(cwd)
    if not text or text == "/":
        return True
    if text in home_dirs:
        return True
    parts = [part for part in text.split("/") if part]
    if not parts:
        return True
    last = parts[-1]
    # 家目录本身：/Users/<用户名>、/home/<用户名>（用户名从 Path.home() / PAM_AGENT_HOME 反推）
    if len(parts) >= 2 and parts[-2] in HOME_PARENTS and last in home_names:
        return True
    for prefix in PROJECT_NOISE_PREFIXES:
        if text == prefix or text.startswith(prefix + "/"):
            return True
    if any(part in PROJECT_NOISE_SEGMENTS for part in parts):
        return True
    if last.startswith("."):
        return True
    return _hash_like(last)


# ---------------------------------------------------------------- 显式项目身份登记 / 解析

def _norm_project_path(raw: Any) -> str:
    """项目根 / cwd 比较用规范形：只收绝对路径；归一斜杠、去尾分隔符，不改大小写（命中时 casefold）。"""
    text = _tidy_cwd(str(raw or ""))
    if not text:
        return ""
    if text.startswith("/") or re.match(r"^[A-Za-z]:/", text):
        return text
    return ""


def _norm_project_root(raw: Any) -> str:
    """登记根键的规范形：保留 `node:<device>:` 设备边界，只对后面的本地路径做规范化。"""
    text = str(raw or "").strip().strip("\"'")
    if not text:
        return ""
    match = re.match(r"^node:([^:]+):(.*)$", text)
    if match:
        path = _norm_project_root(match.group(2))
        return f"node:{match.group(1)}:{path}" if path else ""
    path = _norm_project_path(text)
    if re.match(r"^[A-Za-z]:/", path):
        return path[0].upper() + ":" + path[2:].casefold().rstrip("/")
    return path


def _path_under(child: str, root: str) -> bool:
    """child 是否等于 root 或在 root 下面（按路径段，`/a/atlas2` 不算 `/a/atlas` 的子目录）。"""
    a, b = _norm_project_root(child), _norm_project_root(root)
    if not a or not b:
        return False
    low_a, low_b = a.casefold(), b.casefold()
    return low_a == low_b or low_a.startswith(low_b.rstrip("/") + "/")


def _sqlite_tables(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """只读库里的表 → 列名（拿不到结构就当没有这张表，不抛）。"""
    out: dict[str, list[str]] = {}
    try:
        names = [str(row[0]) for row in conn.execute("select name from sqlite_master where type='table'")]
    except (sqlite3.DatabaseError, sqlite3.InterfaceError):
        return out
    for name in names:
        quoted = '"' + name.replace('"', '""') + '"'
        try:
            out[name] = [str(row[1]) for row in conn.execute(f"pragma table_info({quoted})")]
        except (sqlite3.DatabaseError, sqlite3.InterfaceError):
            continue
    return out


def _sqlite_rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    """SELECT * 一张表 → dict 列表；坏表 / 缺列退空（登记表读不出来最多是这次没项目，不打断年报）。"""
    quoted = '"' + str(table).replace('"', '""') + '"'
    try:
        cur = conn.execute(f"select * from {quoted}")
        cols = [str(item[0]) for item in (cur.description or ())]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    except (sqlite3.DatabaseError, sqlite3.InterfaceError):
        return []


def _value_of(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row[key] is not None:
            return row[key]
    lower = {str(k).lower(): v for k, v in row.items()}
    for key in keys:
        if key.lower() in lower and lower[key.lower()] is not None:
            return lower[key.lower()]
    return None


def _resolve_own_db(own_home: Path | None, fallback_home: Path | None = None) -> Path | None:
    """Familiar 自己的库：显式 home 只认它自己的 `.pam/pam.db`；默认优先数据目录（`PAM_HOME` / `~/.pam`），
    数据目录没有库时再退到外部 Agent 家目录下的 `.pam/pam.db`（保留已有的家目录布局）。"""
    try:
        if own_home is not None:
            return familiar_db_path(own_home)
        pam_home = (os.environ.get("PAM_HOME") or "").strip()
        agent_home = (os.environ.get("PAM_AGENT_HOME") or "").strip()
        if pam_home or not agent_home or Path(agent_home).expanduser() == Path.home():
            path = familiar_db_path(None)
            if path is not None:
                return path
        if fallback_home is not None:
            candidate = Path(fallback_home) / ".pam" / "pam.db"
            return candidate if candidate.is_file() else None
        return None
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def _registry_db_path(home: Path | None) -> Path | None:
    """项目注册与用户图谱所在的 Familiar 库；默认优先 Familiar 自己的数据目录，显式 home 只认该目录。"""
    fallback = None if home is not None else Path(ingest_sources.home())
    return _resolve_own_db(home, fallback)


class _IdentityRegistry:
    """一次聚合用的显式项目登记：产品注册（DB / project.json）+ 用户 work_graph + ctx 确认项。

    只收显式权威来源；绝不从 cwd basename、git 根、history_projects 推断项目。
    """

    def __init__(self, home: Path | None = None, ctx: Any = None) -> None:  # default-ok: 缺省仅读显式登记，不生成项目身份
        self._records: dict[str, dict[str, Any]] = {}
        self._inactive: set[str] = set()
        self._fp_inputs: dict[str, dict[str, Any]] = {}
        self._file_cache: dict[str, dict[str, Any] | None] = {}
        self._file_fp: dict[str, dict[str, str]] = {}
        # 已授权会话真实 cwd 的规范化路径（保留软链名）；指纹按当前 realpath/inode 计算，
        # 软链改指到屏蔽目录等权限变化会改变指纹，绝不继续复用旧 census。
        self._scope_paths: set[str] = set()
        # Git 根是 cwd 的派生依赖：复核时由 git_bases 重新发现，不能把旧 pkey 当静态路径保留（否则 .git 消失不失效）。
        self._derived_git_paths: set[str] = set()
        self._git_bases: set[str] = set()
        self._lexical_scope_paths: set[str] = set()
        self._load_db(home)
        self._load_ctx(ctx)

    def _add(self, identity: ProjectIdentity, roots: Iterable[str], *, priority: int) -> None:
        clean_roots = {_norm_project_root(root) for root in roots}
        clean_roots.discard("")
        existing = self._records.get(identity.project_id)
        if existing is not None:
            clean_roots |= existing["roots"]
            if existing["priority"] > priority:
                existing["roots"] = clean_roots
                return
        self._records[identity.project_id] = {"identity": identity, "roots": clean_roots, "priority": priority}

    def _remember_fp(self, identity: ProjectIdentity, roots: Iterable[str], *, priority: int) -> None:
        old = self._fp_inputs.get(identity.project_id)
        if old is not None and old["priority"] > priority:
            old["roots"] = sorted(set(old["roots"]) | {_norm_project_root(r) for r in roots if _norm_project_root(r)})
            return
        self._fp_inputs[identity.project_id] = {
            "project_id": identity.project_id, "name": identity.name,
            "provenance": identity.provenance.as_dict(),
            "roots": sorted({_norm_project_root(r) for r in roots if _norm_project_root(r)}),
            "priority": priority,
        }

    def _remember_file(self, found: dict[str, Any] | None) -> None:
        """记一条显式 project.json 登记事实（只包含身份字段，不哈希文件正文）。"""
        if not found:
            return
        pid = str(found.get("project_id") or "").strip()
        root = _norm_project_root(found.get("root"))
        if not pid or not root:
            return
        inactive = bool(found.get("deleted"))
        if inactive:
            self._inactive.add(f"pam.project:{pid}")
        self._file_fp[f"{root}\0{pid}"] = {
            "root": root, "project_id": pid,
            "name": "" if inactive else str(found.get("name") or "").strip(),
            "status": "inactive" if inactive else "active",
        }

    def _load_db(self, home: Path | None) -> None:
        db = _registry_db_path(home)
        if db is None:
            return
        conn = parser_common.connect_ro(db)
        if conn is None:
            return
        try:
            tables = _sqlite_tables(conn)
            lower = {name.lower(): name for name in tables}
            proj_table = lower.get("projects")
            if proj_table is not None:
                for row in _sqlite_rows(conn, proj_table):
                    pid = str(_value_of(row, "project_id", "id") or "").strip()
                    if not pid:
                        continue
                    cid = f"pam.project:{pid}"
                    status = str(_value_of(row, "status") or "active").strip().lower()
                    deleted_at = _value_of(row, "deleted_at")
                    if status in ("deleted", "archived", "removed") or deleted_at not in (None, "", 0):
                        self._inactive.add(cid)
                        continue
                    name = str(_value_of(row, "name") or "").strip()
                    root = _norm_project_root(_value_of(row, "root"))
                    identity = parser_common.make_project_identity(
                        cid, name, kind="product_registry", source="familiar.projects",
                        field="projects.project_id+projects.name", record_id=pid)
                    if identity is None:
                        continue
                    roots = [root] if root else []
                    self._add(identity, roots, priority=100)
                    self._remember_fp(identity, roots, priority=100)

            nodes_table, links_table = lower.get("work_nodes"), lower.get("work_links")
            if nodes_table is not None and links_table is not None:
                active_nodes: set[str] = set()
                nodes: dict[str, dict[str, Any]] = {}
                for row in _sqlite_rows(conn, nodes_table):
                    nid = str(_value_of(row, "node_id", "id") or "").strip()
                    if not nid:
                        continue
                    if str(_value_of(row, "status") or "active").strip().lower() not in ("", "active"):
                        continue
                    active_nodes.add(nid)
                    if str(_value_of(row, "made_by") or "").strip().lower() != "user":
                        continue
                    name = str(_value_of(row, "name") or "").strip()
                    if name:
                        nodes[nid] = {"name": name, "roots": set()}
                choices: dict[str, list[tuple[tuple[int, int, float, str], str]]] = {}
                for row in _sqlite_rows(conn, links_table):
                    if str(_value_of(row, "child_kind") or "").strip().lower() != "dir":
                        continue
                    ended = _value_of(row, "ended_at")
                    if ended not in (None, "", 0):
                        continue
                    pid = str(_value_of(row, "parent_id") or "").strip()
                    root = _norm_project_root(_value_of(row, "child_id"))
                    if pid not in active_nodes or not root:
                        continue
                    try:
                        main = int(_value_of(row, "main") or 0)
                    except (TypeError, ValueError):
                        main = 0
                    basis = str(_value_of(row, "basis") or "model").strip().lower()
                    rank = {"user": 0, "fact": 1, "model": 2}.get(basis, 9)
                    try:
                        created = float(_value_of(row, "created_at") or 0.0)
                    except (TypeError, ValueError):
                        created = 0.0
                    choices.setdefault(root, []).append(((-main, rank, created, pid), pid))
                for root, candidates in choices.items():
                    candidates.sort(key=lambda item: item[0])
                    primary = candidates[0][1]
                    if primary in nodes:
                        nodes[primary]["roots"].add(root)
                for nid, info in nodes.items():
                    roots = sorted(info["roots"])
                    if not roots:
                        continue
                    cid = f"work_graph:{nid}"
                    identity = parser_common.make_project_identity(
                        cid, info["name"], kind="user_registered", source="work_graph.user_nodes",
                        field="work_nodes.name+work_links.child_id", record_id=nid)
                    if identity is None:
                        continue
                    self._add(identity, roots, priority=80)
                    self._remember_fp(identity, roots, priority=80)
        finally:
            try:
                conn.close()
            except (sqlite3.DatabaseError, sqlite3.InterfaceError):
                pass

    def _load_ctx(self, ctx: Any) -> None:
        raw = getattr(ctx, "confirmed_projects", ()) if ctx is not None else ()
        for item in raw if isinstance(raw, (list, tuple)) else ():
            if not isinstance(item, dict):
                continue
            pid = str(item.get("project_id") or item.get("id") or "").strip()
            name = str(item.get("name") or "").strip()
            if not pid or not name:
                continue
            raw_ref = pid.split(":", 1)[1] if ":" in pid and pid.split(":", 1)[0] in ("pam.project", "work_graph") else pid
            source = str(item.get("source") or "").strip()
            kind = str(item.get("kind") or "").strip()
            if source in ("familiar.projects", "registry") or pid.startswith("pam.project:"):
                cid = pid if pid.startswith("pam.project:") else f"pam.project:{pid}"
                kind, source, field = "product_registry", "familiar.projects", "projects.project_id+projects.name"
            elif source in ("work_graph", "work_graph.user_nodes") or pid.startswith("work_graph:"):
                cid = pid if pid.startswith("work_graph:") else f"work_graph:{pid}"
                kind, source, field = "user_registered", "work_graph.user_nodes", "work_nodes.name+work_links.child_id"
            elif kind in ("product_registry", "user_registered", "tool_native") and source:
                cid = pid
                field = str(item.get("field") or "project_identity")
            else:
                continue
            if cid in self._inactive:
                continue
            if kind not in PROJECT_IDENTITY_KINDS:
                continue
            provenance = ProjectIdentity.from_dict({**item, "project_id": cid, "provenance": {
                "kind": kind, "source": source, "field": item.get("field") or field,
                "record_id": item.get("record_id") or raw_ref,
            }})
            if provenance is None:
                continue
            roots = item.get("roots")
            if not isinstance(roots, (list, tuple, set)):
                roots = [item.get("root")]
            clean = [r for r in (_norm_project_root(x) for x in roots) if r]
            prio = 105 if kind == "product_registry" else 85
            self._add(provenance, clean, priority=prio)
            self._remember_fp(provenance, clean, priority=prio)

    def _file_project(self, cwd: str) -> dict[str, Any] | None:
        """从 cwd 往上找最近的产品项目注册文件；文件里的 project_id/name 是权威身份。"""
        norm = _norm_project_path(cwd)
        if not norm or not (norm.startswith("/") or re.match(r"^[A-Za-z]:/", norm)):
            return None
        cached = self._file_cache.get(norm, ...)
        if cached is not ...:
            return cached
        here = Path(norm)
        found: dict[str, Any] | None = None
        for _ in range(32):
            path = here / ".familiar" / "project.json"
            try:
                if path.is_file() and path.stat().st_size <= (1 << 20):
                    meta = json.loads(path.read_text(encoding="utf-8"))
                else:
                    meta = None
            except (OSError, ValueError, TypeError, UnicodeError):
                meta = None
            if isinstance(meta, dict):
                pid = str(meta.get("project_id") or "").strip()
                name = str(meta.get("name") or "").strip()
                status = str(meta.get("status") or "active").strip().lower()
                if pid and status in ("deleted", "archived", "removed"):
                    found = {"deleted": True, "root": str(here), "project_id": pid, "status": status}
                    break
                if pid and name:
                    found = {"deleted": False, "root": str(here), "project_id": pid, "name": name}
                    break
            parent = here.parent
            if parent == here:
                break
            here = parent
        self._file_cache[norm] = found
        self._remember_file(found)
        return found

    def resolve(self, session: Session, cwd: str) -> ProjectIdentity | None:
        """会话 → 显式项目身份；没有依据返回 None（零散活动，不生成项目）。"""
        norm = _norm_project_path(cwd)
        if norm:
            device = _remote_device(session)
            if not device:
                self._scope_paths.add(norm)
            on_disk = None if device else self._file_project(norm)
            if on_disk is not None:
                if on_disk.get("deleted"):
                    self._inactive.add(f"pam.project:{on_disk['project_id']}")
                    return None
                cid = f"pam.project:{on_disk['project_id']}"
                if cid in self._inactive:
                    return None
                identity = parser_common.make_project_identity(
                    cid, on_disk["name"], kind="product_registry", source="familiar.project_json",
                    field=".familiar/project.json.project_id+name", record_id=on_disk["project_id"])
                if identity is not None:
                    self._add(identity, [on_disk["root"]], priority=110)
                    return identity
            best: tuple[tuple[int, int], str] | None = None
            for cid, rec in self._records.items():
                for root in rec["roots"]:
                    candidate = f"node:{device}:{norm}" if device and root.startswith("node:") else norm
                    if device and rec["identity"].provenance.source == "familiar.project_json":
                        continue
                    if _path_under(candidate, root):
                        score = (len(root), int(rec["priority"]))
                        if best is None or score > best[0]:
                            best = (score, cid)
            if best is not None:
                return self._records[best[1]]["identity"]
        native = session.project_identity
        if native is not None:
            if native.project_id in self._inactive:
                return None
            rec = self._records.get(native.project_id)
            return rec["identity"] if rec is not None else native
        return None

    def fingerprint(self) -> str:
        payload = {
            "schema": PROJECT_IDENTITY_SCHEMA,
            "projects": [{k: v for k, v in self._fp_inputs[key].items() if k != "priority"}
                         for key in sorted(self._fp_inputs)],
            "file_projects": [self._file_fp[key] for key in sorted(self._file_fp)],
            "inactive": sorted(self._inactive),
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def scope_targets_fingerprint(self) -> str:
        """已授权会话 cwd 的当前真实目标身份指纹（仅哈希，不含路径）：软链改指屏蔽目录时使 census 复用失效。"""
        payload = [[path, _scope_path_identity(path), _path_route_identity(path)] for path in sorted(self._scope_paths)]
        payload += [[path, _lexical_path_identity(path)] for path in sorted(self._lexical_scope_paths)]
        payload.sort()
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def review(self) -> dict[str, Any]:
        """给下一次 rpc 登记复核用的紧凑候选 cwd（只继显式 project.json 路径复核，不扫描其它目录）。"""
        raw = json.dumps(sorted((set(self._file_cache) | self._scope_paths) - self._derived_git_paths), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        blob = base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode("ascii")
        bases = json.dumps(sorted(self._git_bases), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        base_blob = base64.urlsafe_b64encode(zlib.compress(bases, 9)).decode("ascii")
        lexical = json.dumps(sorted(self._lexical_scope_paths), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        lex_blob = base64.urlsafe_b64encode(zlib.compress(lexical, 9)).decode("ascii")
        return {"version": 4, "cwds": blob, "git_bases": base_blob, "lexical_paths": lex_blob,
                "targets_fingerprint": self.scope_targets_fingerprint()}


def _cached_review_cwds(cached: Any) -> list[str]:
    """从落盘 census 的私有复核事实里取候选 cwd（对外返回/渲染前由 rpc 剥掉私有键）。"""
    if not isinstance(cached, dict):
        return []
    scan = cached.get("scan") if isinstance(cached.get("scan"), dict) else {}
    meta = scan.get("source_policy") if isinstance(scan.get("source_policy"), dict) else {}
    review = meta.get("_registry_review") if isinstance(meta.get("_registry_review"), dict) else {}
    raw = review.get("cwds")
    if isinstance(raw, str):
        try:
            raw = json.loads(zlib.decompress(base64.urlsafe_b64decode(raw.encode("ascii"))).decode("utf-8"))
        except (ValueError, TypeError, UnicodeError, zlib.error):
            raw = []
    raw = raw if isinstance(raw, list) else []
    return [str(item) for item in raw if isinstance(item, str) and item.strip()]


def _cached_review_git_bases(cached: Any) -> list[str]:
    if not isinstance(cached, dict):
        return []
    scan = cached.get("scan") if isinstance(cached.get("scan"), dict) else {}
    meta = scan.get("source_policy") if isinstance(scan.get("source_policy"), dict) else {}
    review = meta.get("_registry_review") if isinstance(meta.get("_registry_review"), dict) else {}
    raw = review.get("git_bases")
    if isinstance(raw, str):
        try:
            raw = json.loads(zlib.decompress(base64.urlsafe_b64decode(raw.encode("ascii"))).decode("utf-8"))
        except (ValueError, TypeError, UnicodeError, zlib.error):
            raw = []
    return [str(item) for item in raw if isinstance(item, str) and item.strip()] if isinstance(raw, list) else []


def _cached_review_lexical_paths(cached: Any) -> list[str]:
    if not isinstance(cached, dict):
        return []
    scan = cached.get("scan") if isinstance(cached.get("scan"), dict) else {}
    meta = scan.get("source_policy") if isinstance(scan.get("source_policy"), dict) else {}
    review = meta.get("_registry_review") if isinstance(meta.get("_registry_review"), dict) else {}
    raw = review.get("lexical_paths")
    if isinstance(raw, str):
        try:
            raw = json.loads(zlib.decompress(base64.urlsafe_b64decode(raw.encode("ascii"))).decode("utf-8"))
        except (ValueError, TypeError, UnicodeError, zlib.error):
            raw = []
    return [str(item) for item in raw if isinstance(item, str) and item.strip()] if isinstance(raw, list) else []


def registry_fingerprint(*, home: Path | None = None, ctx: Any = None,  # default-ok: 缺省无宿主上下文，只哈希显式登记
                         sessions: Iterable[Session] | None = None,
                         cwds: Iterable[str] | None = None,
                         cached: dict[str, Any] | None = None) -> str:
    """当前显式项目登记（DB / ctx / 会话 cwd 可发现的 project.json）的稳定指纹。

    rpc 复用落盘 census 前调用 `registry_fingerprint(ctx=ctx, cached=census)`：这里只按上次
    扫描已授权会话的 cwd 候选重读显式 `.familiar/project.json` 的身份字段，不扫描无关用户路径；
    返回的始终是 SHA-256（原始路径/事实只进入计算，不进入返回值）。
    """
    registry = _IdentityRegistry(Path(home) if home is not None else None, ctx)
    blocked = tuple(str(x) for x in (getattr(ctx, "blocked_dirs", ()) or ())) if ctx is not None else ()

    def _safe_cwd(raw: Any) -> str:
        norm = _norm_project_root(raw)
        return norm if norm and not _under_blocked(norm, blocked) else ""

    if sessions is not None:
        for session in sessions:
            if _remote_device(session):
                continue
            cwd = _safe_cwd(getattr(session, "cwd", ""))
            if cwd:
                registry.resolve(session, cwd)
    seeds: list[str] = []
    if cwds is not None:
        seeds.extend(str(item) for item in cwds if isinstance(item, str))
    seeds.extend(_cached_review_cwds(cached))
    seen: set[str] = set()
    for raw in seeds:
        norm = _norm_project_path(raw)
        if norm:
            registry._scope_paths.add(norm)
        cwd = _safe_cwd(raw)
        if cwd and cwd not in seen:
            seen.add(cwd)
            registry._file_project(cwd)
    return registry.fingerprint()


def cwd_targets_fingerprint(*, ctx: Any = None, cached: dict[str, Any] | None = None,  # default-ok: 缺省只哈希已给候选 cwd
                            sessions: Iterable[Session] | None = None,
                            cwds: Iterable[str] | None = None) -> str:
    """rpc 复用前复核已缓存会话 cwd 的当前真实目标身份（无项目登记也生效，不读取文件内容/不扫描无关目录）。"""
    registry = _IdentityRegistry(ctx=ctx)
    _GIT_ROOT_CACHE.clear()
    seeds: list[str] = []
    git_bases: list[str] = []
    if cwds is not None:
        seeds.extend(str(item) for item in cwds if isinstance(item, str))
    seeds.extend(_cached_review_cwds(cached))
    git_bases.extend(_cached_review_git_bases(cached))
    for raw in _cached_review_lexical_paths(cached):
        norm = _norm_project_path(raw)
        if norm:
            registry._lexical_scope_paths.add(norm)
    for session in sessions or ():
        cwd = getattr(session, "cwd", "")
        if isinstance(cwd, str) and cwd:
            seeds.append(cwd)
            git_bases.append(cwd)
    for raw in seeds:
        norm = _norm_project_path(raw)
        if norm:
            registry._scope_paths.add(norm)
    # 对每个会话 cwd 重算当前 Git 根（.git 新增/删除都改变派生身份）；不把旧 Git 根当作静态路径。
    for raw in git_bases:
        norm = _norm_project_path(raw)
        if not norm:
            continue
        found = _git_root(norm, _home_dirs(None))
        if found:
            registry._scope_paths.add(_norm_project_path(found))
    return registry.scope_targets_fingerprint()


# ---------------------------------------------------------------- 关键词


_FENCE = re.compile(r"```[\s\S]*?(?:```|\Z)")
_INLINE_CODE = re.compile(r"`[^`\n]{0,300}`")
_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9._:-]*(?:\s[^<>]{0,300})?/?>")
_URL = re.compile(r"(?i)\b(?:https?|ftp|file)://[^\s<>\"'）】，。；]+")
_ABS_PATH = re.compile(r"(?<![\w.@%+\-/])/(?:[\w.@%+\-]+/){2,}[\w.@%+\-]*")
_STACK = re.compile(
    r"Traceback \(most recent call last\):[\s\S]*"  # 堆栈头之后整段都是机器话
    r"|\bFile \"[^\"]*\", line \d+[^\n]*"
    r"|\bat [\w$.<>]+\([^)]*\)"
    r"|Caused by:[^\n]*"
    r"|\b\w*(?:Error|Exception)\b[^\n]*"
    r"|(?m:^\s*[{}]{2,}[^\n]*$)"  # 裸 JSON 片段
)
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z0-9+#.\-]{1,23}")
_SENTENCE_END = re.compile(r"[，。！？；、,.!?;:\n\r\t]")

# 词头 / 词尾是这些字的两字以上 n-gram 基本都是半句话，不是词（用来压住滑窗噪声）。
_BOUNDARY_ZH = frozenset("的了是在有和就不都一个上也很到说要去会着没看好这那你们他她它吗呢吧啊呀哦嗯么什怎可请能还再些哪个然但所以为实真比时问把被给让又才只并及与或若因则否未已将")
# 长句按虚字切开再成词：这样不会出现「向量检索 / 向量检 / 量检索」这种互相重叠的一串。
_ZH_CUT = re.compile("[" + "".join(sorted(_BOUNDARY_ZH)) + "]")
# 高频虚词 / 口头填充词：整词命中就丢掉。
_STOP_ZH = frozenset({
    "我们", "你们", "他们", "她们", "这个", "那个", "这些", "那些", "现在", "可以", "帮我", "什么", "怎么", "为什",
    "因为", "所以", "但是", "如果", "就是", "其实", "真的", "比较", "东西", "时候", "问题", "没有", "自己", "已经",
    "还是", "或者", "这样", "那样", "然后", "一下", "不能", "需要", "不要", "不用", "是否", "知道", "看到", "感觉",
    "应该", "可能", "直接", "之类", "上面", "下面", "不是", "还有", "以及", "于是", "而且", "不过", "只是", "一直",
    "有点", "有点", "这里", "那里", "怎么办", "为什么", "是不是", "能不能", "能不能", "可以不", "你看", "你说",
})
_STOP_EN = frozenset({
    "the", "and", "for", "you", "are", "but", "not", "this", "that", "with", "from", "have", "has", "had", "was",
    "were", "will", "would", "can", "could", "should", "just", "like", "what", "when", "where", "which", "who",
    "how", "why", "all", "any", "our", "your", "their", "them", "then", "than", "there", "here", "into", "out",
    "about", "also", "some", "such", "only", "very", "more", "most", "much", "many", "get", "got", "let", "lets",
    "please", "help", "need", "want", "make", "made", "use", "used", "using", "does", "did", "doing", "been",
    "being", "because", "while", "after", "before", "again", "still", "even", "over", "under", "off", "yes", "ok",
})
# Agent 注入的英文模板词（系统提示 / 子 Agent 派单话术）：真实语料里它们会挤掉真正的人话关键词。
_BOILERPLATE_EN = frozenset({
    "user", "task", "tasks", "action", "actions", "perform", "performed", "result", "results", "briefly", "brief",
    "inform", "information", "instruction", "instructions", "following", "follow", "respond", "response", "message",
    "messages", "system", "prompt", "prompts", "assistant", "model", "models", "agent", "agents", "tool", "tools",
    "call", "calls", "called", "output", "input", "content", "contents", "context", "file", "files", "code", "text",
    "example", "examples", "format", "return", "returns", "required", "require", "requires", "must", "shall",
    "should", "would", "could", "will", "shall", "also", "unless", "otherwise", "instead", "however", "therefore",
    "thereby", "thus", "hence", "means", "meaning", "note", "notes", "important", "ensure", "avoid", "consider",
    "include", "includes", "including", "exclude", "based", "according", "regarding", "related", "specific",
    "specified", "given", "provided", "available", "possible", "proper", "properly", "correct", "correctly",
    "complete", "completed", "finish", "finished", "step", "steps", "first", "second", "third", "next", "last",
    "final", "finally", "start", "begin", "continue", "stop", "wait", "running", "runs", "run", "done", "sql",
    # 产品 / Agent / 工具 / 通用指令词：真实盘面里它们天然高频，留着就把「人话」挤掉（2026-12-16 真实盘面实测）
    "claude", "codex", "gpt", "gemini", "qwen", "kimi", "muse", "droid", "cursor", "antigravity", "opencode",
    *privacy.HISTORIC_PRODUCT_NAMES, "familiar", "core", "mcp", "skill", "skills", "plugin", "plugins", "repo", "git", "branch", "commit",
    "needed", "need", "needs", "send", "sent", "write", "writes", "written", "read", "reads", "update", "updates",
    "add", "adds", "added", "change", "changes", "changed", "check", "checks", "checked", "fix", "fixes", "fixed",
    "build", "builds", "built", "test", "tests", "tested", "error", "errors", "log", "logs", "path", "paths",
    "new", "old", "use", "uses", "via", "per", "etc", "note", "docs", "doc", "version", "vers", "local", "remote",
    "yes", "no", "good", "great", "nice", "thanks", "thank", "hello", "hi", "okay", "really", "maybe", "sure",
})


def _strip_noise(text: str) -> str:
    """剔掉代码块 / 行内代码 / 标签 / URL / 绝对路径 / 报错堆栈（关键词必须来自人话）。"""
    out = _FENCE.sub(" ", text or "")
    out = _INLINE_CODE.sub(" ", out)
    out = _STACK.sub(" ", out)
    out = _TAG.sub(" ", out)
    out = _URL.sub(" ", out)
    out = _ABS_PATH.sub(" ", out)
    return out


def _collapse(text: str) -> str:
    """连续空白折成一个空格并去首尾空白（原话给人看时不留换行与空档）。"""
    return re.sub(r"\s+", " ", text or "").strip()


def _prompt_ok(text: str) -> bool:
    """这句话像不像「人对 Agent 说的一句指令」（P4 高频 Prompt 的入池判据）。

    非空、含中文或英文词；纯 URL / 纯绝对路径 / 纯代码不留（那些已经在 `_strip_noise` 里被剔过一轮，
    这里再兜一道，免得渲染侧拿到一条 `https://…` 当 Prompt 展示）。
    """
    if not text.strip():
        return False
    if _URL.fullmatch(text) or _ABS_PATH.fullmatch(text):
        return False
    return bool(_CJK_RUN.search(text) or _LATIN_WORD.search(text))


# ---- prompt_pool 的垃圾判据（P4 只留人话；themes 侧还会再过一遍，这里先挡掉明显垃圾）
# 跨 Agent 注入前缀 / 系统提示与工具回执的包装（小写比对；判据只认这几个显式标记，不做模糊猜测）
_PROMPT_INJECT_MARKERS = (
    "message type:", "sender:", "background (from",  # 派单模板的字段行
    "<system-reminder>", "tool_result",  # 系统提示 / 工具回执
)
# common.clean_text 会压平换行。按 DSH 的三个字段剥前缀，不能连同后面的用户原话整行删掉。
_HARNESS_PREFIX = re.compile(
    r"^[ \t]*(?:(?:\[user\]\s+)?(?:"
    r"time sampled while preparing turn(?: \d+(?:, step \d+)?(?:: *\d{4}-\d\d-\d\d[T ][\d:.+-]+Z?(?:\[[^\]\n]+\])?|$)|$)"
    r"(?:\s+browser time zone for this request(?:: *[a-z0-9_/+:-]+\.?|$)"
    r"(?: interpret otherwise-unqualified dates and times in this zone\."
    r"| ask the user to clarify otherwise-unqualified dates and times\.)?)?"
    r"|elapsed since the preceding (?:model-visible message|step context): "
    r"(?:unavailable|\d+h(?: \d+m)?(?: \d+s)?|\d+m(?: \d+s)?|\d+s)(?:\.|(?=\s|$))"
    r")\s*)+",
    re.I | re.M,
)


def _strip_harness_injected(text: Any) -> str:
    raw = str(text or "")
    return _HARNESS_PREFIX.sub("", raw).strip()


def _night_excerpt(text: str) -> str:
    """落盘前若 120 字边界落在组合表情或附加符号中，退到整个字符之前。"""
    end = LATEST_NIGHT_CHARS
    if len(text) > end:
        while end and ("\u200d" in text[end - 1:end + 1] or unicodedata.category(text[end]).startswith("M")
                       or "\U0001f3fb" <= text[end] <= "\U0001f3ff"):
            end -= 1
    return text[:end].strip()


# shell 命令：命令词后面直接跟参数（`curl -s https://…`、`git status`、`npm run build`）
_PROMPT_SHELL_CMD = re.compile(
    r"(?i)(?<![A-Za-z0-9_\-])(?:curl|wget|git|npm|pnpm|yarn|npx|pip|pip3|python|python3|node|bash|zsh|sh|sudo|"
    r"chmod|chown|docker|kubectl|helm|ssh|scp|rsync|brew|make|cmake|cargo|pytest|ruff|mypy|grep|sed|awk|cat|ls|"
    r"cd|rm|cp|mv|mkdir|echo|export|source|tee|xargs|jq|ffmpeg|systemctl|launchctl|kill|lsof|tail|head)"
    r"\s+[-./~$'\"A-Za-z0-9]"
)
# shell 形状：管道 / 命令替换 / 重定向 / 反引号 / 提示符开头的行（人话里基本不会出现）
_PROMPT_SHELL_SHAPE = re.compile(r"&&|\|\||\$\(|2>&1|>>|^\s*[$#>]\s|`")
# 路径行：以 `/`、`~/`、`~\`、盘符或 UNC 开头（`/Users/…`、`~/work/x`）
_PROMPT_PATH_LINE = re.compile(r"^\s*(?:/|~/|~\\|[A-Za-z]:[\\/]|\\\\)")
# 只有界面占位符的行（`[Image: source: ]`、`[Request interrupted by user]`、
# `[Your previous response had no visible output. …]`）：那是客户端塞进来的附件占位 / 中断提示，不是人话
_PROMPT_PLACEHOLDER = re.compile(r"^(?:\[[^\[\]]{0,200}\]\s*)+$")
# 纯英文 tool schema 行：`"type": "object"`、`name: Bash`、`tool_use.input`
_PROMPT_SCHEMA_FIELD = re.compile(r"\"[A-Za-z_][\w\-]*\"\s*:")
_PROMPT_SCHEMA_KV = re.compile(r"[A-Za-z_][\w.\-]*\s*:\s*[A-Za-z_][\w.\-/]*")
_PROMPT_SCHEMA_PATH = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+")


def _prompt_injected(text: str) -> bool:
    """跨 Agent 注入 / 系统提示 / 工具回执：命中任一显式标记就当机器话（大小写不敏感）。"""
    low = text.lower()
    return any(marker in low for marker in _PROMPT_INJECT_MARKERS)


def _prompt_schema_line(text: str) -> bool:
    """纯英文的 tool schema 行（含中文就不算）：`"type": "object"` / `name: Bash` / `tool_use.input`。"""
    if _CJK_RUN.search(text):
        return False
    stripped = text.strip()
    if _PROMPT_SCHEMA_FIELD.search(stripped):
        return True
    if _PROMPT_SCHEMA_PATH.fullmatch(stripped):
        return True
    return bool(_PROMPT_SCHEMA_KV.fullmatch(stripped))


# 判据唯一真相源在 privacy.is_instruction_like（themes / semantics / angles 侧的池子复用同一个），
# 这里留一个本地名只是让采集端读起来是「采集端的闸」。
_is_instruction_like = privacy.is_instruction_like


def _prompt_junk(text: str) -> bool:
    """这句话该不该整条扔掉（P4 只留人话）：模板句 / 注入前缀 / shell 命令或代码块 / 路径行 / tool schema / >120 字整段。"""
    if not text:
        return True
    if len(text) > LATEST_NIGHT_CHARS:  # 一整段需求不是口头禅（不截断凑数，整条丢掉）
        return True
    if _is_instruction_like(text):  # v5 U2：子任务派单 / 系统提示 / 工具壳 / 英文自述模板 —— 不是他说的
        return True
    if _prompt_injected(text) or _strip_harness_injected(text) != text:
        return True
    if _PROMPT_PLACEHOLDER.match(text):  # 附件占位 / 中断提示（真实盘面实测：`[Image: source: ]` 会挤满池子）
        return True
    if _PROMPT_PATH_LINE.match(text):
        return True
    if "```" in text or _PROMPT_SHELL_CMD.search(text) or _PROMPT_SHELL_SHAPE.search(text):
        return True
    return _prompt_schema_line(text)


class _PromptText(str):
    """展示仍是普通字符串；仅在内存携带贡献过这句的原消息事件键，供 themes 按事件计数。"""

    def __new__(cls, value: str, event_ids: Iterable[str]):
        obj = super().__new__(cls, value)
        obj.event_ids = set(event_ids)
        return obj

    def __reduce__(self):
        return (_PromptText, (str(self), tuple(sorted(self.event_ids))))


def _push_prompt(pool: list[str], seen: dict[str, _PromptText], text: str, *, event_id: str) -> None:
    """合格原话入展示池（文本去重/上限）并在同一对象上累计真实事件键。

    同一事件经多个视图引用仍只有一个键；两个不同消息事件同文则累计两个键，展示仍只占一行。
    """
    clean = _collapse(text)
    if not clean or privacy.MACHINE_TOKEN.search(clean) or not _prompt_ok(clean) or _prompt_junk(clean):
        return
    existing = seen.get(clean)
    if existing is not None:
        if event_id:
            existing.event_ids.add(event_id)
        return
    if len(pool) >= PROMPT_POOL_MAX:
        return
    row = _PromptText(clean, (event_id,) if event_id else ())
    seen[clean] = row
    pool.append(row)


def _gram_ok(word: str) -> bool:
    """n-gram 像不像一个词：2–8 字、首尾不是虚字、不是整词停用词、不是叠字。"""
    if not (2 <= len(word) <= 8):
        return False
    if word in _STOP_ZH:
        return False
    if word[0] in _BOUNDARY_ZH or word[-1] in _BOUNDARY_ZH:
        return False
    return len(set(word)) > 1


def _words(text: str) -> Iterator[str]:
    """纯正则分词：2–8 字的中文词（先按虚字切句，超长段再按 4 字不重叠切块）+ 小写英文词。"""
    for match in _CJK_RUN.finditer(text):
        for segment in _ZH_CUT.split(match.group(0)):
            if not segment:
                continue
            if len(segment) <= 8:
                if _gram_ok(segment):
                    yield segment
                continue
            for start in range(0, len(segment), 4):
                chunk = segment[start:start + 4]
                if _gram_ok(chunk):
                    yield chunk
    for match in _LATIN_WORD.finditer(text):
        word = match.group(0).lower().strip(".-")
        if len(word) < 3 or len(word) > 8 or word.isdigit():
            continue
        if word in _STOP_EN or word in _BOILERPLATE_EN:
            continue
        yield word


def _phrase_of(text: str) -> str:
    """一句人话的口头禅/指挥句式：到第一个标点为止、2–6 字、含中文。"""
    head = _SENTENCE_END.split(text or "", 1)[0].strip()
    head = re.sub(r"\s+", "", head)[:6]
    if not (2 <= len(head) <= 6):
        return ""
    if not _CJK_RUN.search(head):
        return ""
    if head in _STOP_ZH or head in _BOUNDARY_ZH:
        return ""
    return head


def _is_cjk_word(word: str) -> bool:
    """词里有没有汉字：关键词榜优先中文（英文在真实盘面里主要是工具 schema 词）。"""
    return any("\u4e00" <= ch <= "\u9fff" for ch in word)


def _keywords(texts: Iterable[str]) -> dict[str, list[dict]]:
    """人话语料 → {top: Top12 词, phrases: Top3 口头禅}；同分按字典序，结果确定。"""
    words: Counter[str] = Counter()
    phrases: Counter[str] = Counter()
    for raw in texts:
        text = _strip_noise(raw)
        if not text.strip():
            continue
        words.update(set(_words(text)))  # 同一条消息里同一个词只记一次，长消息不刷榜
        phrase = _phrase_of(text)
        if phrase:
            phrases[phrase] += 1
    cjk = [(w, c) for w, c in words.items() if _is_cjk_word(w)]
    latin = [(w, c) for w, c in words.items() if not _is_cjk_word(w) and len(w) >= 3]
    ranked = sorted(cjk, key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))
    if len(ranked) < KEYWORD_TOP:  # 中文不够才用英文补位（真实盘面英文多是工具 schema 词）
        ranked += sorted(latin, key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))[:KEYWORD_TOP - len(ranked)]
    top = ranked[:KEYWORD_TOP]
    top3 = sorted(phrases.items(), key=lambda kv: (-kv[1], kv[0]))[:PHRASE_TOP]
    return {
        "top": [{"word": word, "count": count} for word, count in top],
        "phrases": [{"phrase": phrase, "count": count} for phrase, count in top3],
    }


# ---------------------------------------------------------------- 全量频次双路候选账本（P4 topic_evidence）

_TOPIC_WORKSPACE_TOP = 12
_TOPIC_SIGNAL_TOP = 15
_TOPIC_WORKSPACE_SAMPLES = 6
_TOPIC_SIGNAL_SAMPLES = 4
# A 路：没有业务意义的容器目录（只按工作区末级目录名判，避免误伤 tmp_path 下造出的真项目）。
_TOPIC_CONTAINER_NAMES = frozenset({
    "desktop", "downloads", "documents", "_pm_deliverable_assets",
    "default-workspace", "default_workspace", "defaultworkspace", "default workspace",
    "workspace", "tmp", "temp",
})
_TOPIC_DATE_DIR = re.compile(r"^(?:19|20)\d{2}[-_]?(?:0[1-9]|1[0-2])[-_]?(?:0[1-9]|[12]\d|3[01])(?:[-_T .].*)?$")
_TOPIC_UUID_NAME = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
# B 路：泛动作词 / 停用词（整词或粘在短语首尾时剥掉，不进话题词表）。
_TOPIC_ZH_STOP = _STOP_ZH | frozenset({
    "继续", "继续做", "好的", "测试", "用户", "内容", "文件", "项目", "任务", "分支", "先读",
    "代码", "仓库", "失败", "使用", "修改", "看看", "帮我", "现在", "一个", "这个", "那个",
    "一下", "什么", "怎么", "为什么", "可以", "需要", "没有", "问题", "已经", "然后", "但是",
    "因为", "所以", "如果", "还是", "或者", "就是", "自己", "东西", "时候", "知道", "明白",
    "谢谢", "你好", "您好", "先看", "再看", "一下", "这个", "那个", "我们", "你们", "他们",
    "改一下", "跑一下", "做一下", "看一下", "写一下", "试试", "试一下", "开始", "结束",
})
_TOPIC_ZH_ACTIONS = tuple(sorted({w for w in _TOPIC_ZH_STOP if 2 <= len(w) <= 6}, key=len, reverse=True))
_TOPIC_EN_STOP = _STOP_EN | frozenset({
    "hello", "hi", "thanks", "thank", "ok", "okay", "sure", "please", "continue", "test", "tests",
    "testing", "user", "users", "file", "files", "code", "project", "projects", "task", "tasks",
    "branch", "repo", "repos", "error", "errors", "modify", "update", "updates", "check", "checks",
    "run", "runs", "running", "fix", "fixes", "fixed", "make", "makes", "use", "uses", "used",
    "need", "needs", "wanted", "want", "like", "just", "good", "great", "nice", "read", "reads",
    "write", "writes", "open", "close", "start", "stop", "wait", "done", "next", "first", "last",
    "claude", "codex", "cursor", "grok", "hermes", "kimi", "muse", "droid", "deepseek", "openai",
    "anthropic", "gemini", "qwen", "dashscope", "dsh", "chatgpt", "gpt", "llm", "api", "json",
    "http", "https", "html", "css", "sql", "sqlite", "git", "ssh", "cli", "url",
})
_TOPIC_KNOWN_EN = frozenset({"familiar"}) | frozenset(privacy.HISTORIC_PRODUCT_NAMES)
_TOPIC_ANCESTOR_SKIP = frozenset({"_pm_deliverable_assets", "caches", "application support"})
_TOPIC_EN_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9+#]*(?:[._\-][A-Za-z0-9+#]+)*")
_TOPIC_EN_BIGRAM = re.compile(r"\b([A-Z][a-z]+)\s+([A-Z]{2,})\b")


def _topic_workspace_label(workspace: str, home_dirs: set[str]) -> str:
    """工作区路径 → 可展示的目录名；容器目录 / 家目录 / 时间戳 / 哈希 UUID / 空路径返回空串。"""
    text = _tidy_cwd(workspace)
    if not text or text == "/":
        return ""
    if text in home_dirs:
        return ""
    parts = [part for part in text.split("/") if part]
    if not parts:
        return ""
    if any(part.casefold() in _TOPIC_ANCESTOR_SKIP for part in parts):
        return ""
    # 家目录本身：/Users/<name>、/home/<name>、C:/Users/<name>
    if len(parts) >= 2 and parts[-2] in HOME_PARENTS:
        return ""
    base = parts[-1]
    low = base.casefold()
    if low in _TOPIC_CONTAINER_NAMES or low.startswith("."):
        return ""
    if _hash_like(base) or _TOPIC_UUID_NAME.match(base) or _TOPIC_DATE_DIR.match(base):
        return ""
    if privacy.is_placeholder_project(base):
        return ""
    label = normalize_report_copy(privacy.scrub_text(base).strip())
    if not label or label.casefold() in _TOPIC_CONTAINER_NAMES or privacy.is_placeholder_project(label):
        return ""
    return label


def _valid_zh_topic(term: str) -> bool:
    return (2 <= len(term) <= 6 and term not in _TOPIC_ZH_STOP
            and term[0] not in _BOUNDARY_ZH and term[-1] not in _BOUNDARY_ZH
            and len(set(term)) > 1)


def _trim_zh_actions(segment: str) -> str:
    text = segment
    changed = True
    while changed and len(text) >= 2:
        changed = False
        for action in _TOPIC_ZH_ACTIONS:
            if len(text) <= len(action) or len(action) < 2:
                continue
            if text.startswith(action):
                text = text[len(action):]
                changed = True
                break
            if text.endswith(action):
                text = text[:-len(action)]
                changed = True
                break
    return text


def _topic_zh_terms(text: str) -> Iterator[str]:
    """中文 2–6 字高区分度词项：先按虚字切句，再剥掉首尾泛动作词，长片段按 4 字块切。"""
    for match in _CJK_RUN.finditer(text):
        for segment in _ZH_CUT.split(match.group(0)):
            if len(segment) < 2:
                continue
            piece = _trim_zh_actions(segment)
            if len(piece) <= 6:
                if _valid_zh_topic(piece):
                    yield piece
                continue
            for start in range(0, len(piece), 4):
                chunk = piece[start:start + 4]
                if _valid_zh_topic(chunk):
                    yield chunk


def _topic_en_terms(text: str) -> Iterator[str]:
    """英文 / 字母数字产品技术专名：保留原大小写（Familiar / K20 / CAD / PhD / Remote AI）。"""
    for match in _TOPIC_EN_BIGRAM.finditer(text):
        term = f"{match.group(1)} {match.group(2)}"
        if term.casefold() not in _TOPIC_EN_STOP:
            yield term
    for match in _TOPIC_EN_TOKEN.finditer(text):
        token = match.group(0).strip("._-")
        if len(token) < 2 or len(token) > 24:
            continue
        low = token.casefold()
        if low in _TOPIC_EN_STOP:
            continue
        proper = any(ch.isupper() for ch in token) or any(ch.isdigit() for ch in token) or low in _TOPIC_KNOWN_EN
        if proper:
            yield token


def _topic_terms(text: str) -> set[str]:
    out: set[str] = set()
    out.update(_topic_zh_terms(text))
    out.update(_topic_en_terms(text))
    return out


def _topic_sample_text(text: str, ctx: Any, at: Any) -> str:
    """topic_evidence 样本的统一出口：privacy.scrub_text + 遗忘词过滤 + 非模板过滤。"""
    text = _strip_harness_injected(text)
    if not text or privacy.is_non_evidence_text(text):
        return ""
    sample = privacy.scrub_text(_collapse(text))
    if not sample or privacy.is_non_evidence_text(sample):
        return ""
    sample = _collapse(_scrubbed(sample, ctx, at=at))
    if not sample or privacy.is_non_evidence_text(sample):
        return ""
    return sample[:LATEST_NIGHT_CHARS].strip()


def _topic_update(safe_events: Sequence[tuple[str, Any, str]], ctx: Any, *,
                  workspace_row: dict[str, Any] | None,
                  signals: dict[str, dict[str, Any]]) -> None:
    """一场会话的清洗后真人文本 → A 路工作区首句样本 + B 路按会话去重的 DF 话题账本。"""
    session_terms: dict[str, str] = {}
    workspace_sample = ""
    for cleaned, at, _event_id in safe_events:
        sample = _topic_sample_text(cleaned, ctx, at)
        if not sample:
            continue
        if not workspace_sample:
            workspace_sample = sample
        for term in _topic_terms(sample):
            session_terms.setdefault(term, sample)  # 同一场里同一个词只取最先出现的样本句
    if workspace_row is not None and workspace_sample:
        samples = workspace_row["samples"]
        if len(samples) < _TOPIC_WORKSPACE_SAMPLES and workspace_sample not in samples:
            samples.append(workspace_sample)
    for term, sample in session_terms.items():
        row = signals.setdefault(term, {"sessions": 0, "samples": []})
        row["sessions"] += 1  # Document Frequency：每场会话只计 1 次
        if len(row["samples"]) < _TOPIC_SIGNAL_SAMPLES and sample not in row["samples"]:
            row["samples"].append(sample)


def _topic_evidence_block(workspaces: dict[str, dict[str, Any]],
                          signals: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """内部账本 → 固定契约 ``topic_evidence``（Top 12 工作区 / Top 15 话题词）。"""
    ws_rows = sorted(
        workspaces.items(),
        key=lambda kv: (-int(kv[1]["sessions"]), -len(kv[1]["days"]), -float(kv[1]["tokens"]), kv[0]),
    )[:_TOPIC_WORKSPACE_TOP]
    sig_rows = sorted(signals.items(), key=lambda kv: (-int(kv[1]["sessions"]), kv[0]))[:_TOPIC_SIGNAL_TOP]
    return {
        "workspaces": [
            {"label": label, "sessions": int(row["sessions"]), "days": len(row["days"]),
             "tokens": int(round(float(row["tokens"]))), "samples": list(row["samples"])[:_TOPIC_WORKSPACE_SAMPLES]}
            for label, row in ws_rows
        ],
        "topic_signals": [
            {"term": term, "sessions": int(row["sessions"]),
             "samples": list(row["samples"])[:_TOPIC_SIGNAL_SAMPLES]}
            for term, row in sig_rows
        ],
    }


# ---------------------------------------------------------------- 计费


class _ChannelSession:
    """喂给 channels.summarize 的轻量会话：只带渠道判定与计费要用的字段（不把 Session 全量搬来搬去）。"""

    __slots__ = ("usage", "model", "long_context", "service_tier", "usd", "source", "agent",
                 "env", "is_remote", "base_url")

    def __init__(self, session: Session, usd: Any) -> None:
        self.usage = session.measured_usage()
        self.model = session.slices[-1].model if session.slices else session.model
        self.long_context = session.long_context
        self.service_tier = session.service_tier
        self.usd = usd  # Decimal 精确金额；渠道汇总也全程 Decimal，出口统一 half-up
        self.source = session.source
        self.agent = session.agent
        self.env = getattr(session, "env", None)
        self.is_remote = channels.is_remote_session(session)
        self.base_url = getattr(session, "base_url", "")


def _has_price(book: PriceBook, canonical: str) -> bool:
    """这个 canonical 模型在价目表里是不是「真实有价」（v3.3 §1：未知 / 无价模型不进 cost.by_model）。

    定价层给了 `is_priced()` 就以它为准（A-pricing0 的口径归它）；还没这个方法就自己判：
    价目快照里查得到这一条，且 input 或 output 单价 > 0（0 价占位条目不算有价）。
    """
    probe = getattr(book, "is_priced", None)
    if callable(probe):
        try:
            return bool(probe(canonical))
        except (TypeError, ValueError, KeyError) as exc:  # 签名不一致 / 条目坏掉：退回本地判据
            log.debug("价目层 is_priced(%r) 调不通，改用本地判据：%s", canonical, exc)
    key = (canonical or "").strip()
    if not key or key == "unknown" or key.startswith("<") or "synthetic" in key.lower():
        return False
    models = getattr(book, "models", None)
    if not isinstance(models, dict) or not isinstance(models.get(key), dict):
        return False  # 快照里没这条 → 未知模型，按 0 价处理，不进榜
    price = book.priced(key)
    return bool(price.input > 0 or price.output > 0)


def _safe_ratio(numerator: float, denominator: float) -> float:
    """除零给 0（契约 §5.13：不许 NaN / Infinity）。"""
    return float(numerator) / float(denominator) if denominator else 0.0


def _quantile(values: Sequence[float], q: float) -> float:
    """线性插值分位（同 numpy 默认口径）：空列表给 0，单值就是它自己。

    热力图分档要的是「这一天在这盘面里算大算小」，所以分位只在**有量**的日期上取：
    一年只猛干一天的盘面，P50 必须远小于峰值，绝不能让 tokens/maxTok 那种线性分档把
    唯一的高峰压成「中档」。
    """
    data = sorted(float(value) for value in values)
    if not data:
        return 0.0
    if len(data) == 1:
        return data[0]
    position = (len(data) - 1) * max(0.0, min(1.0, float(q)))
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return data[int(position)]
    return data[low] + (data[high] - data[low]) * (position - low)


# ---------------------------------------------------------------- 零值隐藏（v3.3 §0.2）


# 「写成字符串的 0」也算零：渲染侧有时把度量先格式化成百分比 / 小数字符串再传出来。
_ZERO_STRINGS = frozenset({"", "0", "0.0", "0.00", "0%", "0.0%", "0.00%", "-", "—"})
# 长得像度量的字符串（`12%` / `0.5` / `1,234`）：`hide_zero` 不给 keys 时只把这些当度量。
_METRIC_TEXT = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?\s*%?")


def visible(value: Any) -> bool:
    """这个值算不算「有内容」（v3.3 §0.2 零值隐藏的唯一判据）。

    `0` / `0.0` / `0%` / 空串 / 空容器一律算没有；布尔按真假判（False 也算没有）；
    NaN / Infinity 当 0（census 出口本来就会把它们归零）。
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        number = float(value)
        return math.isfinite(number) and number != 0.0
    if isinstance(value, str):
        return value.strip() not in _ZERO_STRINGS
    if isinstance(value, (list, tuple, dict, set, frozenset)):
        return len(value) > 0
    return True


def _measures(node: Any) -> list[Any]:
    """一行里所有「能表示分量」的叶子值（数值 / 百分比字符串），嵌套容器递归取。

    只认数值与长得像数字的字符串：`id: "cache_burner"`、`name: "Claude Sonnet 4.6"` 这类身份字段
    不是度量，否则一行空数据会因为「它自己有名字」被判成非零、永远剔不掉。
    """
    if isinstance(node, dict):
        out: list[Any] = []
        for value in node.values():
            out.extend(_measures(value))
        return out
    if isinstance(node, (list, tuple)):
        out = []
        for value in node:
            out.extend(_measures(value))
        return out
    if isinstance(node, bool):
        return [node]
    if isinstance(node, (int, float)):
        return [node]
    if isinstance(node, str):
        return [node] if _METRIC_TEXT.fullmatch(node.strip()) else []
    return []


def hide_zero(rows: Iterable[Any], keys: Sequence[str] | None = None) -> list[Any]:
    """把「所有度量都是 0」的行剔掉（v3.3 §0.2）：agents / models / projects.top / channels / badges 都过一遍。

    `keys` 给了就只看这些键（缺键当 0）；没给就把整行里所有数值 / 百分比字符串叶子当度量。
    只要有一个非零度量就保留——「跑了 5 个 Session 但 0 token」的 Agent 仍然要上榜，
    要剔的只是那种一条数据都没有的空壳行。
    """
    kept: list[Any] = []
    for row in rows or ():
        if not isinstance(row, dict):
            if visible(row):
                kept.append(row)
            continue
        picked = [row.get(key) for key in keys] if keys else _measures(row)
        if any(visible(value) for value in picked):
            kept.append(row)
    return kept


# ---------------------------------------------------------------- 口径判据（落盘 census 还能不能用）


def census_is_current(census: Any, *, version: int | None = None) -> bool:
    """这份 census 还是「当前采集与清洗口径」的产物吗？—— 复用落盘缓存的**唯一判据**（rpc 调它）。

    判据只有一条：census 里带的 `censused_with`（`_aggregate` 写出时打上的 `CENSUS_VERSION`）等于当前口径。

    - 相等 → 可以复用（不重扫盘）；
    - 不相等 → 口径变过（比如这一轮把模板句挡在原话池外），**必须重扫**：旧 census 的 `prompt_pool` / `quotes`
      是上一套判据筛出来的，重放它等于把已经被判掉的句子又印回卡上；
    - **缺字段**（v5 之前落盘的 state.json 都没有这个键）→ 也按「不相等」处理（返回 False）。缺字段意味着
      「不知道它是按哪套口径筛的」，而唯一稳妥的答案就是重扫一遍；把缺少当放宽正是这次隐私残留的成因。
    - 不是 dict / `version` 显式传了别的口径（自检用）→ 按同样的比较口径判。
    """
    if not isinstance(census, dict):
        return False
    want = CENSUS_VERSION if version is None else version
    if census.get("censused_with") != want:
        return False
    projects = census.get("projects")
    if not isinstance(projects, dict) or projects.get("identity_schema") != PROJECT_IDENTITY_SCHEMA:
        return False
    return True


# ---------------------------------------------------------------- 聚合


def _rollup_name(agent_rows: Sequence[dict], session_total: int) -> tuple[str, list[str]]:
    """聚合行的说法 + 占多数的 Agent id（前 2 个）：只从真实数据里挑，绝不出现占位词。

    - 单一 Agent 占绝对多数（≥ `ROLLUP_AGENT_MAJORITY`）→ `{Agent 名} 里的日常`：这一年他基本只开那一个；
    - 否则 → `这一年的随手记录`：认不出主力就别替他指出“主要在用谁”。
    两条说法都不含 `Project` / `unknown` / `未命名目录`（认不出名字时的兜底文案本身就是一句人话）。
    """
    ranked = [row for row in agent_rows
              if isinstance(row, dict) and int(row.get("sessions") or 0) > 0]
    ids = [str(row.get("id") or "").strip() for row in ranked[:UNNAMED_ROLLUP_AGENTS]]
    ids = [key for key in ids if key]
    name = UNNAMED_ROLLUP_PLAIN
    if ranked and session_total > 0:
        top = ranked[0]
        if _safe_ratio(float(top.get("sessions") or 0), float(session_total)) >= ROLLUP_AGENT_MAJORITY:
            label = str(top.get("name") or top.get("id") or "").strip()
            cand = UNNAMED_ROLLUP_AGENT.format(agent=label) if label else ""
            if cand and _rollup_name_ok(cand):
                name = cand
    return name, ids


def _rollup_name_ok(name: str) -> bool:
    """聚合行的名字不许把占位词带回来（`Project` / `unknown` / 未命名 / `workspace` 一族都不算说法）。

    判据**只此一份**：占位名的词表在 privacy（`_PLACEHOLDER_PROJECT` + `is_placeholder_project`），
    这里既不抄表也不改口径——整名先问一次 `privacy.is_placeholder_project`，再按 privacy 自己的
    分隔符口径（空白 / `_` / `-` / `.`，即 `privacy._PROJECT_SEP`）把名字切成词、每个词问同一个函数。
    为什么要切词：聚合行的说法是 `{Agent 名} 里的日常`，某个 Agent 的名字本身就叫 `Workspace` 时，
    「Workspace 里的日常」整名不等于占位名，但名字里带着占位族词（宿主默认工作目录那一族），
    印上卡就是替他宣布「这一年没建过项目」。切词判据把它挡掉、退回「这一年的随手记录」；
    `Claude Code 里的日常` 里没有占位族词，照旧放行。
    """
    body = str(name or "").strip()
    if not body:
        return False
    if privacy.is_placeholder_project(body):
        return False
    for token in privacy._PROJECT_SEP.split(body):
        compact = token.replace(" ", "")
        if len(compact) < 2 or compact.isdigit():
            continue        # 单个字母 / 纯数字不是占位族词（`Codex 2 里的日常` 照旧放行）
        if privacy.is_placeholder_project(token):
            return False
    return True


def _unnamed_rollup(unnamed: Sequence[tuple[str, dict]], quotes: dict[str, list[str]],
                    agent_rows: Sequence[dict], session_total: int) -> dict[str, Any] | None:
    """被剔掉的没名字目录 → `projects.top` 里那一行聚合（G2）。

    只在「留下来的项目组**全部**是 unnamed、且当年真有 Session」时调用：这不是把占位名放回来，
    而是给一句他从数据里看得懂的话（`Claude Code 里的日常` / `这一年的随手记录`），
    好让 semantics / themes / 卡片还有素材能用。计数口径不变：`count` 只数具名项目，
    这一行单列在 `top` 里并带 `unnamed: true`（前端 / 渲染按它显示即可）。
    """
    if not unnamed:
        return None
    sessions = sum(int(row.get("sessions") or 0) for _key, row in unnamed)
    tokens = sum(int(row.get("tokens") or 0) for _key, row in unnamed)
    if sessions <= 0 and tokens <= 0:
        return None
    name, agents = _rollup_name(agent_rows, session_total)
    texts: list[str] = []
    for key, _row in unnamed:
        for text in quotes.get(key, ()) or ():
            if isinstance(text, str) and text and text not in texts:
                texts.append(text)
    # `unnamed_label` 是**项目语义位的展示名**（唯一常量，渲染层只读它）：`name` 留给 semantics / themes
    # 当素材，上屏的项目位一律用 `unnamed_label`，免得同一份盘面出现两种说法（v5 收口）。
    # 刻意不叫 `label`：那是 semantics 侧的既有字段名（素材行的人话名），撞名会让语义层悄悄换口径。
    return {"name": name, "sessions": sessions, "tokens": tokens,
            "quotes": texts[:PROJECT_QUOTE_MAX], "unnamed": True, "agents": agents,
            "unnamed_label": UNNAMED_PROJECT_LABEL}


def _source_off(source: str, disabled: frozenset[str], all_off: bool) -> bool:
    # 外部来源开关不影响宿主自己的记录。
    return source != OWN_SOURCE.id and (all_off or source in disabled)


def _parser_ids_for(item: Any) -> tuple[str, ...]:
    """一个来源/逻辑 Agent 标识 → 它覆盖的全部 parser source.id（两 Cursor parser 一起）。"""
    raw = str(item or "").strip()
    if not raw:
        return ()
    try:
        agent = str(agent_of(raw) or raw)
    except (AttributeError, TypeError, ValueError):
        agent = raw
    ids = [str(getattr(src, "id", "") or "")
           for src in getattr(ingest_sources, "SOURCES", ())
           if str(getattr(src, "agent", "") or "") == agent]
    return tuple(dict.fromkeys(x for x in ids if x)) or (raw,)


def _disabled_parser_ids(ctx: Any) -> frozenset[str]:
    """当前上下文的**有效**关闭来源集合：明确关闭 + 待判/不可判定的逻辑 Agent 保守排除。"""
    if ctx is None:
        return frozenset()
    raw: list[Any] = []
    for name in ("sources_disabled", "source_policy_unresolved", "source_policy_blocked"):
        value = getattr(ctx, name, ()) or ()
        if isinstance(value, (str, bytes)):
            value = (value,)
        raw.extend(value)
    out: list[str] = []
    for item in raw:
        out.extend(_parser_ids_for(item))
    return frozenset(item for item in out if item)


def _scope_list(ctx: Any, name: str, *, normalize: Callable[[Any], str] | None = None) -> Any:
    """隐私范围字段的稳定集合形；字段缺失记 None（与合法空列表区分，避免半截上下文撞空策略）。"""
    if not hasattr(ctx, name):
        return None
    value = getattr(ctx, name, None)
    if value is None:
        return None
    if isinstance(value, (str, bytes)):
        value = (value,)
    if not isinstance(value, Iterable):
        return None
    out: set[str] = set()
    try:
        items = list(value)
    except TypeError:
        return None
    for item in items:
        text = normalize(item) if normalize is not None else str(item or "").strip()
        if text:
            out.add(text)
    return sorted(out)


def privacy_scope_fingerprint(ctx: Any) -> str:
    """有效隐私范围的确定性 SHA-256（不返回、不落任何原始路径/遗忘词）。

    独立模式 ctx=None 是稳定的固定值；宿主上下文把屏蔽目录、遗忘词、启停来源、
    逻辑策略待判定/不可判定状态都绑定到指纹，范围一变旧 census 即失效。
    """
    if ctx is None:
        payload: dict[str, Any] = {"version": 3, "mode": "independent"}
    else:
        all_off = getattr(ctx, "ingest_all_off", None) if hasattr(ctx, "ingest_all_off") else None
        blocked = _scope_list(ctx, "blocked_dirs")
        # 配置里每一条原路径都保留独立身份；仅按 inode 去重会让 alias→B、B/out→A 这种嵌套别名新增限制失效。
        blocked_ids_set: set[str] = set()
        for item in blocked or ():
            lexical = _tidy_cwd(str(item or "")).casefold().rstrip("/") or "/"
            if lexical and lexical != "/" or str(item or "").strip() == "/":
                blocked_ids_set.add("raw:" + lexical)
            ident = _scope_path_identity(item)
            if ident:
                blocked_ids_set.add("id:" + ident)
        blocked_ids = sorted(blocked_ids_set)
        released_raw = getattr(ctx, "forgotten_released", ()) or ()
        released = []
        if isinstance(released_raw, Iterable) and not isinstance(released_raw, (str, bytes)):
            for item in released_raw:
                if isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[0], str):
                    try:
                        released.append([item[0], float(item[1])])
                    except (TypeError, ValueError):
                        continue
        payload = {
            "version": 3,
            "mode": "scoped",
            "blocked_dirs": blocked_ids if blocked is not None else None,
            "forgotten": _scope_list(ctx, "forgotten"),
            "forgotten_excludes": _scope_list(ctx, "forgotten_excludes"),
            "forgotten_released": sorted(released, key=lambda pair: (pair[0], pair[1])),
            "sources_disabled": _scope_list(ctx, "sources_disabled"),
            "sources_disabled_devices": sorted(_device_off_pairs(ctx)),
            "sources_enabled": _scope_list(ctx, "sources_enabled"),
            "ingest_all_off": None if all_off is None else bool(all_off),
            "source_policy_unresolved": _scope_list(ctx, "source_policy_unresolved"),
            "source_policy_blocked": _scope_list(ctx, "source_policy_blocked"),
        }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _source_policy_meta(ctx: Any) -> dict[str, Any]:
    """年报元数据：逻辑 Agent 读取策略是否有待用户确认 / 不可判定的来源（缺来源时不算完整统计）。"""
    unresolved = tuple(sorted(str(x) for x in (getattr(ctx, "source_policy_unresolved", ()) or ())))
    blocked = tuple(sorted(str(x) for x in (getattr(ctx, "source_policy_blocked", ()) or ())))
    disabled = tuple(sorted(str(x) for x in (getattr(ctx, "sources_disabled", ()) or ())))
    return {"complete": not unresolved and not blocked, "unresolved": list(unresolved), "blocked": list(blocked),
            "disabled": list(disabled)}


def _device_off_pairs(ctx: Any) -> frozenset[tuple[str, str]]:
    return frozenset((parser, device) for source, device in getattr(ctx, "sources_disabled_devices", ()) or ()
                     for parser in _parser_ids_for(source))


def _remote_device(session: Session) -> str:
    return session.path.split(":", 2)[1] if str(session.path).startswith("node:") else ""


def _session_blocked(session: Session, cwd: str, pkey: str, blocked: tuple[str, ...]) -> bool:
    if bool(getattr(session, "privacy_blocked", False)):
        return True
    device = _remote_device(session)
    if device and not blocked:
        return False
    if device:
        import posixpath
        for path in (cwd, session.path.split(":", 2)[2], *session.activity_cwds):
            if not path:
                continue
            norm = posixpath.normpath(_tidy_cwd(path.removeprefix("file://")))
            if any(_path_under(norm, root) or _path_under(f"node:{device}:{norm}", root)
                   or _tidy_cwd(root) == "/" for root in blocked):
                return True
        return False
    if blocked and not cwd and session.source in {"claude", "workbuddy"} and (
            "subagents" in Path(session.path).parts or len(session.activity_cwds) > 1):
        return True
    paths = [cwd, pkey, str(session.path or ""), *(str(x) for x in (getattr(session, "activity_cwds", ()) or ()))]
    return any(_under_blocked(path, blocked) for path in paths if path)


def _persona_signals(
        rows: list[tuple[float, float, str, str, str]],
        day_agents: dict[str, set[str]],
        day_projects: dict[str, set[str]],
        detail_hits: int,
        detail_projects: set[str],
        workflow_hits: int,
        workflow_projects: set[str],
        workflow_project_days: dict[str, set[str]],
        local_sessions_all: int,
        local_night_sessions: int,
        local_nights: set[str],
        night_local_hours: list[int]) -> dict:
    """v3 人格展示层的确定性信号（只新增字段，不改既有 census 口径）。

    rows = (started_at, ended_at, agent, project_id, model_family)：用扫描线算真实区间重叠的
    不同 Agent 峰值；单日项目 / Agent 数来自显式项目身份（不拿零散工作区充当具名项目）；
    同项目切换按时间排序后统计相邻会话的 Agent 或模型家族变化；本地深夜只认 00:00–05:00
    与本地渠道 / 本地模型词的真实交叉。收藏默认 0（当前没有已授权收藏源）。
    """
    events: list[tuple[float, int, str]] = []
    by_project: dict[str, list[tuple[float, str, str]]] = {}
    for started, ended, agent, project_id, family in rows:
        if not (math.isfinite(started) and math.isfinite(ended)):
            continue
        if started > 0 and ended > started:
            events.append((started, 1, agent))
            events.append((ended, -1, agent))
        if project_id:
            by_project.setdefault(project_id, []).append((started, agent, family))

    peak_parallel_agents = 0
    if events:
        # 同一时刻先结束再开始：首尾相接不算同时重叠。
        events.sort(key=lambda item: (item[0], item[1]))
        active: dict[str, int] = {}
        distinct = 0
        for _ts, delta, agent in events:
            count = active.get(agent, 0)
            if delta > 0:
                if count == 0:
                    distinct += 1
                active[agent] = count + 1
            else:
                if count <= 1:
                    active.pop(agent, None)
                    if count:
                        distinct -= 1
                else:
                    active[agent] = count - 1
            if distinct > peak_parallel_agents:
                peak_parallel_agents = distinct

    max_daily_projects = max((len(items) for items in day_projects.values()), default=0)
    max_daily_agents = max((len(items) for items in day_agents.values()), default=0)
    multi_agent_project_days = sum(
        1 for day, agents in day_agents.items()
        if len(agents) >= 2 and len(day_projects.get(day, ())) >= 2
    )
    same_project_tool_switches = 0
    for items in by_project.values():
        ordered = sorted(items, key=lambda item: (item[0], item[1], item[2]))
        for (_, prev_agent, prev_family), (_, cur_agent, cur_family) in zip(ordered, ordered[1:]):
            agent_changed = prev_agent != cur_agent
            family_changed = bool(prev_family and cur_family and prev_family != cur_family)
            if agent_changed or family_changed:
                same_project_tool_switches += 1

    workflow_max_project_days = max(
        (len(days) for days in workflow_project_days.values()), default=0)
    return {
        "peak_parallel_agents": int(peak_parallel_agents),
        "max_daily_projects": int(max_daily_projects),
        "max_daily_agents": int(max_daily_agents),
        "multi_agent_project_days": int(multi_agent_project_days),
        "same_project_tool_switches": int(same_project_tool_switches),
        "local_model_sessions_all": int(local_sessions_all),
        "local_model_sessions": int(local_night_sessions),
        "local_model_nights": int(len(local_nights)),
        "night_local_hours": [int(x) for x in night_local_hours],
        "detail_review_hits": int(detail_hits),
        "detail_review_projects": int(len(detail_projects)),
        "workflow_automation_hits": int(workflow_hits),
        "workflow_projects": int(len(workflow_projects)),
        "workflow_max_project_days": int(workflow_max_project_days),
        "collection_items": 0,
        "collection_plugins": 0,
    }


def _aggregate(sessions: list[Session], *, year: int, zone: tzinfo, tz_name: str, language: str,
               generated_at: str, files: int, bytes_: int, elapsed_ms: int, empty_note: str,
               home: Path | None = None,
               own_db_pinned: bool = True,
               # 独立模式（CLI / 评测仓）没有宿主上下文：None = 不设隐私护栏，「不放宽也不收紧」，不是安全默认值
               ctx: Any = None,  # default-ok: 独立模式无宿主上下文，None = 不设护栏而非安全默认值
               cache_stats: dict | None = None, coverage_complete: bool = True,
               remote_watermark: str = "", remote_read_failed: bool = False) -> dict:
    """Session 列表 → 契约 §5 的 census（键名逐字照抄，一个不多一个不少）。

    `home` 是本次扫描的家目录（只用来算「哪些 cwd 是家目录本身」这条项目噪声判据）。
    `ctx` 是 `familiar_context.collect(app)`（契约 §6.2 的四重护栏）：源开关关掉的源整条不进账、
    屏蔽目录里的会话整条不进账（token / 费用 / 语料 / 凌晨原话一起挡）、遗忘词从产物里按句过滤；
    None = 独立模式（评测仓 / CLI），不设护栏。
    """
    if ctx is not None:
        # 传进来的 ctx 必须带齐关键护栏字段；半截对象按「策略不可判定」停掉，不能软读成空清单放行。
        validate_context(ctx)
    _GIT_ROOT_CACHE.clear()
    book = PriceBook.load()
    names = _agent_names()
    home_dirs = _home_dirs(home)
    registry = _IdentityRegistry(home if own_db_pinned else None, ctx)
    # 护栏①（P0-2）：黑名单语义。`sources_disabled` 里的 id 是 **parser 的 source.id**（`familiar_context` 侧
    # 已用 agent_ingest.agent_of 归一：agent.claude_code → claude）；没登记过的解析器**默认放行** ——
    # 白名单那套「每加一家 parser 就要改一次护栏，漏了就静默清零」正是被换掉的原因。
    disabled = _disabled_parser_ids(ctx)
    all_off = bool(getattr(ctx, "ingest_all_off", False))
    # 启用来源根也属于素材依赖：根被整体迁入屏蔽目录时扫描可能 0 个文件，但恢复/迁出后必须重新统计，
    # 因此即使本次没有 session 也把启用来源根的当前真实目标纳入复核指纹。
    if home is not None or ctx is not None:
        try:
            watch_home = home if home is not None else Path(ingest_sources.home())
            for watch_src in ingest_sources.SOURCES:
                # 关闭来源的根也纳入权限依赖：它若改指启用来源的实际目标，扫描会拒绝该别名，旧缓存也必须失效；
                # 恢复原目标后同样要重新发现。只记录路径，不读取关闭来源内容（关闭根用词法 readlink 身份，不 stat）。
                watch_off = _source_off(str(watch_src.id), disabled, all_off)
                for watch_root in ingest_sources.roots(watch_src, h=watch_home):
                    norm_root = _norm_project_path(str(watch_root or ""))
                    if norm_root:
                        (registry._lexical_scope_paths if watch_off else registry._scope_paths).add(norm_root)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            pass
    source_policy = _source_policy_meta(ctx)
    blocked = tuple(str(item) for item in (getattr(ctx, "blocked_dirs", ()) or ()))
    skipped_sources = 0
    counted = 0  # 真的进了账的会话数（护栏跳过的既不算 token 也不算条数：sessions.total = human + spawned）
    blocked_sessions = 0  # 护栏②整条挡掉的会话数（取证口径，落进 scan.blocked_sessions）

    total = Usage()
    token_stats = {"estimated_tokens": 0}
    human = spawned = with_usage = estimated = 0
    excluded_projects = 0  # 没有显式项目身份的零散会话条数（projects.excluded，供对账）
    unclassified_workspaces: dict[str, dict[str, float]] = {}  # 零散记录按工作目录归组，只用于 unnamed 计数 / 聚合
    unclassified_quotes: list[str] = []  # 零散记录的真实首句（聚合行 / 主题素材；不成为项目）
    by_model: dict[str, dict[str, Any]] = {}
    by_agent: dict[str, dict[str, Any]] = {}
    by_project: dict[str, dict[str, Any]] = {}  # 规范 project_id → 聚合行（只装显式身份确认的项目）
    project_quotes: dict[str, list[str]] = {}  # 规范 project_id → 实采的真实用户首句（只喂语义，不进产物）
    project_labels: dict[str, str] = {}  # 规范 project_id → 权威显式项目名
    day_stats: dict[str, dict[str, Any]] = {}
    hourly: Counter[int] = Counter()
    night_sessions = 0
    weekend_sessions = 0
    weekend_days: set[str] = set()
    longest_minutes = 0
    speaking_sessions = human_messages = 0
    human_days: set[str] = set()
    latest_night: dict | None = None
    latest_night_rank = (-1, 0.0)
    redactions = 0
    user_chars = 0
    user_samples = 0
    corpus: list[str] = []
    prompt_pool: list[str] = []
    prompt_seen: dict[str, _PromptText] = {}
    channel_rows: list[_ChannelSession] = []
    accounted_sessions: list[Session] = []
    session_prices: list[Any] = []
    topic_workspaces: dict[str, dict[str, Any]] = {}
    topic_signals: dict[str, dict[str, Any]] = {}
    # v3 人格确定性信号累加器（只新增统计，不改动既有字段）
    persona_rows: list[tuple[float, float, str, str, str]] = []
    persona_day_agents: dict[str, set[str]] = {}
    persona_day_projects: dict[str, set[str]] = {}
    persona_detail_hits = 0
    persona_detail_projects: set[str] = set()
    persona_workflow_hits = 0
    persona_workflow_projects: set[str] = set()
    persona_workflow_project_days: dict[str, set[str]] = {}
    persona_local_sessions_all = 0
    persona_local_night_sessions = 0
    persona_local_nights: set[str] = set()
    persona_night_local_hours = [0, 0, 0, 0, 0]

    device_off = _device_off_pairs(ctx)
    for session in sessions:
        cwd = _tidy_cwd(session.cwd)
        # 项目按 git 根归并（v4.2 §6.4 / 架构 4 L2）：一个仓库的多级子目录算同一个项目，
        # 这是把虚高的「323 个项目」压回真实数量的第一步；不是仓库的目录仍按自己算。
        # 放在循环顶部是因为下面的护栏②要看它（拉黑的是仓库根时，子目录里的会话也整条不算）。
        device = _remote_device(session)
        pkey = cwd if device else _git_root(cwd, home_dirs) or cwd
        # 缓存复核要覆盖素材全部路径依赖：来源会话文件本身、cwd、Git 根（以及其它活动目录）。
        # 即使本会话稍后被隐私/来源策略跳过也保留这些原始候选，恢复授权时可重新计算真实目标指纹。
        if cwd and not device:
            registry._git_bases.add(_norm_project_path(cwd))
        pkey_norm = _norm_project_path(str(pkey or ""))
        candidates = () if device else (cwd, pkey, session.path, *session.activity_cwds)
        for raw_candidate in candidates:
            norm_candidate = _norm_project_path(str(raw_candidate or ""))
            if norm_candidate:
                registry._scope_paths.add(norm_candidate)
                if pkey and pkey != cwd and pkey_norm and norm_candidate == pkey_norm:
                    registry._derived_git_paths.add(norm_candidate)
        # 护栏①（契约 §6.2 / P0-2）：数据源页上 read_enabled=0 的源整条不进账，ingest 整体关掉时除 familiar 外全跳过；
        # Familiar 自己的库永不被这两条挡（它是宿主本体，关掉某个外部源不该把自己的年终也关掉）。
        source = str(session.source or "")
        if _source_off(source, disabled, all_off) or (source, device) in device_off:
            skipped_sources += 1
            continue
        if bool(getattr(session, "privacy_blocked", False)):
            if cwd and not device:
                registry._scope_paths.add(cwd)
            if blocked:
                blocked_sessions += 1
            continue
        # 护栏②（契约 §6.2 / P0-3）：blocked_folders.json 命中的目录是**整条 Session 的护栏**，不是只把项目名藏起来——
        # 命中（cwd / 仓库根 / 会话文件路径任意一条）就整条跳过：不计 token 与费用、不进 corpus / prompt_pool /
        # latest_night、也不进 excluded_cwds（连名字都不该出现在产物里）。
        if blocked and _session_blocked(session, cwd, pkey, blocked):
            if cwd and not device:
                # 被屏蔽素材的 cwd 仍要留作复核依据：以后解除屏蔽/恢复授权时目标指纹必须变化并触发重扫。
                registry._scope_paths.add(cwd)
            blocked_sessions += 1
            continue
        # 项目身份只看向上追溯的显式登记 / 工具原生元数据；cwd / git 根 / 目录名只用于工作区归组。
        identity = registry.resolve(session, cwd)
        project_id = identity.project_id if identity is not None else ""
        counted += 1
        if session.human_turns:
            speaking_sessions += 1
            human_messages += session.human_turns
        usage = session.measured_usage()
        total = total + usage
        agent_key = str(session.agent or session.source or AGENT_UNKNOWN)
        # 展示 / 聚合用**规范化名**（§8.2：未知模型归 "unknown"），计价另走 book.priced / price_for_usage 查表
        canonical = normalize_model(session.model or "") or "unknown"
        if session.human:
            human += 1
        else:
            spawned += 1
        if usage.total > 0:
            with_usage += 1
        if session.estimated:
            estimated += 1
            token_stats["estimated_tokens"] += session.usage.total
        # 计费：逐片（v4.2 §1.5）。整场累计 token 猜长上下文那套已经删干净——它才是 2,144 场被整体乘 2× 的根因。
        sp = book.price_session(session)
        usd = sp.usd
        usd_exact = getattr(sp, "usd_exact", None)
        if not isinstance(usd_exact, Decimal):
            usd_exact = Decimal(str(usd or 0.0))
        accounted_sessions.append(session)
        session_prices.append(sp)

        # 模型归属也逐片算：多模型会话的每一笔 token / 费用归到它当时真正跑的模型（不再整场都记成 session.model）。
        seen_models: set[str] = set()
        for piece in sp.by_slice:
            model_row = by_model.setdefault(
                piece.model, {"usd": Decimal(0), "sessions": 0.0, "tokens": 0.0})
            piece_usd = getattr(piece, "usd_exact", None)
            if not isinstance(piece_usd, Decimal):
                piece_usd = Decimal(str(piece.usd or 0.0))
            model_row["usd"] += piece_usd
            model_row["tokens"] += float(piece.tokens)
            if piece.model not in seen_models:  # 一场里同一个模型跑了几十轮也只算「用过一场」
                seen_models.add(piece.model)
                model_row["sessions"] += 1
        if not sp.by_slice:  # 老数据 / 估算会话：没有切片就退回会话级一条，别在榜上凭空消失
            model_row = by_model.setdefault(
                canonical, {"usd": Decimal(0), "sessions": 0.0, "tokens": 0.0})
            model_row["usd"] += usd_exact
            model_row["sessions"] += 1
            model_row["tokens"] += float(usage.total)
        channel_row = _ChannelSession(session, usd_exact)
        channel_rows.append(channel_row)
        agent_row = by_agent.setdefault(
            agent_key, {"sessions": 0.0, "human": 0.0, "tokens": 0.0, "usd": Decimal(0)})
        agent_row["sessions"] += 1
        agent_row["human"] += 1.0 if session.human else 0.0
        agent_row["tokens"] += float(usage.total)
        agent_row["usd"] += usd_exact

        # 项目口径（根因 B）：只有显式身份确认的会话才进 by_project；其余全部是零散活动，
        # Session / token / 费用 / 时段 / 原话池照常统计，只是不生成项目身份、不进项目数 / 项目榜。
        if identity is not None:
            project_row = by_project.setdefault(project_id, {
                "sessions": 0.0, "tokens": 0.0, "turns": 0.0, "usd": Decimal(0), "identity": identity})
            project_row["sessions"] += 1
            project_row["tokens"] += float(usage.total)
            project_row["turns"] += float(max(0, session.turns))
            project_row["usd"] += usd_exact
            project_labels[project_id] = normalize_report_copy(identity.name)
            # 语义素材（契约 §6.4）：每个显式项目实采 6–10 条有效用户首句，作为真实活动证据。
            # 只在内存里传给语义那一段，落盘前由 rpc 剥掉，绝不进 HTML 产物。
            if session.human and len(project_quotes.get(project_id, ())) < PROJECT_QUOTE_MAX:
                _push_quotes(project_quotes.setdefault(project_id, []), session.user_texts or [], ctx,
                             times=_text_times(session))
        else:
            excluded_projects += 1
            # 未登记项目的会话只按工作区归组（同仓库子目录归同一个工作区，仅用于 unnamed 对账，不是项目身份）。
            workspace_key = f"node:{device}:{cwd}" if device and cwd else pkey or cwd or ""
            workspace = unclassified_workspaces.setdefault(workspace_key, {"sessions": 0.0, "tokens": 0.0})
            workspace["sessions"] += 1
            workspace["tokens"] += float(usage.total)
            if session.human and len(unclassified_quotes) < PROJECT_QUOTE_MAX:
                _push_quotes(unclassified_quotes, session.user_texts or [], ctx,
                             times=_text_times(session))

        started = float(session.started_at or 0.0)
        workspace_label = _topic_workspace_label(pkey or cwd, home_dirs)
        topic_workspace_row: dict[str, Any] | None = None
        if workspace_label:
            topic_workspace_row = topic_workspaces.setdefault(
                workspace_label, {"sessions": 0, "days": set(), "tokens": 0.0, "samples": []})
            topic_workspace_row["sessions"] += 1
            topic_workspace_row["tokens"] += float(usage.total)
            if started > 0:
                topic_workspace_row["days"].add(day_key(started, zone))
        safe_events: list[tuple[str, float | None, str]] | None = None
        if started > 0:
            key = day_key(started, zone)
            started_dt = local_dt(started, zone)
            day = day_stats.setdefault(key, {"tokens": 0.0, "sessions": 0.0, "turns": 0.0,
                                             "projects": Counter(), "unclassified": 0.0, "agents": Counter()})
            day["tokens"] += float(usage.total)
            day["sessions"] += 1.0
            day["turns"] += float(max(0, session.turns))
            weight = float(usage.total) if usage.total else 1.0
            if project_id:
                day["projects"][project_id] += weight
            else:
                day["unclassified"] += weight  # 零散活动只参与当天总量 / 主力判断，绝不生成项目名
            day["agents"][agent_key] += float(usage.total) if usage.total else 1.0
            hourly[started_dt.hour] += 1
            if _is_night(started, zone):
                night_sessions += 1
            if _is_weekend(started_dt):  # weekend_share / weekend_days：按会话开始的本地日判周末
                weekend_sessions += 1
                weekend_days.add(key)
            if session.human_turns:
                human_days.add(key)
                # v5 U2：先按「这不是他说的话」整条挡掉（子任务派单 / 系统提示 / 工具调用壳 / 英文自述模板），
                # 再走后面那三层清洗。判据必须在 `_strip_noise` **之前**跑：那个函数会先把 `<system-reminder>`
                # 这类信封标签剔掉，洗过之后判据就认不出它是模板了。
                # 所有文本出口共用的安全样本：先剔控制/占位/派单信封，再清洗、按事件时间遗忘。
                raw_texts = list(session.user_texts or [])
                raw_times = _text_times(session)
                event_ids = _text_event_ids(session)
                safe_events = []
                for idx, raw in enumerate(raw_texts):
                    at = raw_times[idx] if idx < len(raw_times) else None
                    raw = _strip_harness_injected(raw)
                    if not raw.strip() or privacy.MACHINE_TOKEN.search(raw) or privacy.is_non_evidence_text(raw):
                        continue
                    scrubbed_raw = _scrubbed(raw, ctx, at=at)
                    if not scrubbed_raw.strip() or privacy.is_non_evidence_text(scrubbed_raw):
                        continue
                    corpus.append(normalize_report_copy(scrubbed_raw))
                    cleaned = normalize_report_copy(_collapse(privacy.clean(_strip_noise(scrubbed_raw))))
                    if not cleaned or privacy.is_non_evidence_text(cleaned):
                        continue
                    event_id = event_ids[idx] if idx < len(event_ids) else f"index:{idx}"
                    safe_events.append((cleaned, at, event_id))
                redactions += sum(text.count(privacy.MASK) for text, _at, _eid in safe_events)
                user_chars += sum(len(text) for text, _at, _eid in safe_events)
                user_samples += len(safe_events)
                for cleaned, at, event_id in safe_events:
                    phrase_source = _scrubbed(cleaned, ctx, at=at)
                    if not phrase_source or privacy.is_non_evidence_text(phrase_source):
                        continue
                    _push_prompt(prompt_pool, prompt_seen, phrase_source, event_id=event_id)
                    # 凌晨原话只看这条原话的真实发生时间；没有事件时间就不猜，不借会话开始时刻。
                    if at is None:
                        continue
                    event_dt = local_dt(at, zone)
                    minute = event_dt.hour * 60 + event_dt.minute
                    if event_dt.year != year or minute > NIGHT_END_MINUTES or (minute, at) <= latest_night_rank:
                        continue
                    latest_night_rank = (minute, at)
                    latest_night = {
                        "date": event_dt.strftime("%Y-%m-%d"),
                        "local_time": event_dt.strftime("%H:%M"),
                        "agent": names.get(agent_key, _pretty(agent_key)),
                        "agent_id": agent_key,
                        "project": "",  # 项目名在下面统一换成展示名
                        "text": _night_excerpt(phrase_source),
                        "_project_id": project_id,
                    }
        span_minutes = int((float(session.ended_at or 0.0) - started) / 60.0) if session.ended_at else 0
        longest_minutes = max(longest_minutes, min(MAX_SESSION_MINUTES, max(0, span_minutes)))
        # 全量频次账本：B 路覆盖所有计账会话（含容器目录 / 无 cwd），不受 started_at 是否为 0 影响。
        if safe_events is None and session.human and session.user_texts:
            safe_events = []
            raw_times = _text_times(session)
            for idx, raw in enumerate(session.user_texts or []):
                at = raw_times[idx] if idx < len(raw_times) else None
                raw = _strip_harness_injected(raw)
                if not raw.strip() or privacy.MACHINE_TOKEN.search(raw) or privacy.is_non_evidence_text(raw):
                    continue
                scrubbed_raw = _scrubbed(raw, ctx, at=at)
                if not scrubbed_raw.strip() or privacy.is_non_evidence_text(scrubbed_raw):
                    continue
                cleaned = normalize_report_copy(_collapse(privacy.clean(_strip_noise(scrubbed_raw))))
                if not cleaned or privacy.is_non_evidence_text(cleaned):
                    continue
                safe_events.append((cleaned, at, ""))
        # ---- v3 人格信号：只从可核实的事实计（显式项目身份 / 真人原话 / 真实时间区间）。
        session_day = day_key(started, zone) if started > 0 else ""
        model_family = model_brand_id(canonical) if canonical and canonical != "unknown" else ""
        if started > 0 and math.isfinite(started):
            persona_rows.append((started, float(session.ended_at or 0.0), agent_key, project_id, model_family))
            persona_day_agents.setdefault(session_day, set()).add(agent_key)
            if project_id:
                persona_day_projects.setdefault(session_day, set()).add(project_id)
        local_by_text = False
        if safe_events:
            for cleaned, _at, _eid in safe_events:
                detail_hit, workflow_hit, local_hit = persona_v3.scan_text_signals(cleaned)
                if detail_hit:
                    persona_detail_hits += 1
                    if project_id:
                        persona_detail_projects.add(project_id)
                if workflow_hit:
                    persona_workflow_hits += 1
                    if project_id:
                        persona_workflow_projects.add(project_id)
                        if session_day:
                            persona_workflow_project_days.setdefault(project_id, set()).add(session_day)
                if local_hit:
                    local_by_text = True
        if started > 0 and math.isfinite(started):
            # turn_context 可能在最后一次计量之后甚至跨年。夜间沿用末轮口径，全天统计任一真实本地轮次。
            if session.slices:
                any_local = False
                for piece in session.slices:
                    turn = replace(session, model=piece.model)
                    # 端点与环境是运行时元数据，不在 Session 的 dataclass 字段里。
                    turn.base_url, turn.env, turn.is_remote = channel_row.base_url, channel_row.env, channel_row.is_remote
                    is_local = channels.classify(turn) == "local"
                    any_local |= is_local
            else:
                any_local = is_local = channels.classify(session) == "local" or local_by_text
            if any_local:
                persona_local_sessions_all += 1
            if is_local and _is_night(started, zone):
                persona_local_night_sessions += 1
                persona_local_nights.add(session_day)
                hour = min(4, local_dt(started, zone).hour)
                persona_night_local_hours[hour] += 1
        if safe_events:
            _topic_update(safe_events, ctx, workspace_row=topic_workspace_row, signals=topic_signals)

    persona_signals = _persona_signals(
        persona_rows, persona_day_agents, persona_day_projects,
        persona_detail_hits, persona_detail_projects,
        persona_workflow_hits, persona_workflow_projects, persona_workflow_project_days,
        persona_local_sessions_all, persona_local_night_sessions, persona_local_nights, persona_night_local_hours)

    # ---- 项目榜：只有显式身份确认的项目才参与排序，按权威名字展示（不做 basename 人话化 / 占位词过滤 / 次数门槛）。
    project_order = sorted(by_project.items(), key=lambda kv: (-kv[1]["tokens"], -kv[1]["sessions"], kv[0]))
    masked_projects = 0

    total_tokens = total.total
    # 账单四维 / total / 比例 / 成本 / 价格来源只有一份定义，统一由 billing.py 生成。
    tokens_block, cost_block = billing.build_billing(
        _usage_billing_sessions(accounted_sessions, coverage_complete=bool(coverage_complete)),
        book, prices=session_prices, coverage_complete=bool(coverage_complete))

    def _share(value: float, base: float) -> float:
        return round(_safe_ratio(value, base), 4)

    # 条数只数「进了账」的会话：被源开关 / 拉黑目录整条挡掉的那些既不计 token 也不计条数，
    # 否则 sessions.total ≠ human + spawned，night_share / subagent_ratio 的分母也会掺进不存在的人。
    session_count = int(counted)
    sessions_block = {
        "human": int(human),
        "spawned": int(spawned),
        "total": int(session_count),
        "with_usage": int(with_usage),
        "estimated": int(estimated),
    }

    agents_block = hide_zero(
        [{"id": key, "name": names.get(key, _pretty(key)), "brand_id": agent_brand_id(key),
          "sessions": int(row["sessions"]),
          "human": int(row["human"]), "tokens": int(row["tokens"]), "usd": round_money(row["usd"]),
          "share": _share(row["tokens"], total_tokens) if total_tokens else _share(row["sessions"], session_count)}
         for key, row in sorted(by_agent.items(),
                               key=lambda kv: (-kv[1]["tokens"], -kv[1]["sessions"], kv[0])) if row["sessions"] > 0],
        # P2 两个榜画的是 token 条形：但「跑了 N 场 Session、只是没实测 token（估算 / tokens=0）」的 Agent
        # 仍是真实用过的 Agent（Cursor / Grok / Hermes 这类只有估算量的），只剔掉连会话都没有的空壳行。
        keys=("tokens", "usd", "sessions"),
    )

    # Model usage identity is independent from pricing eligibility: P2 shows every observed model
    # (including local / unpriced ones), while cost rows stay priced-only and never invent $0.00.
    model_rows: list[dict[str, Any]] = []
    for canonical, row in sorted(by_model.items(),
                                 key=lambda kv: (-kv[1]["tokens"], -kv[1]["sessions"], kv[0])):
        if canonical == "unknown":
            continue
        priced = _has_price(book, canonical)
        model_rows.append({
            "id": canonical,
            "name": _model_name(book, canonical),
            "brand_id": model_brand_id(canonical),
            "sessions": int(row["sessions"]),
            "tokens": int(row["tokens"]),
            "usd": round_money(row["usd"]) if priced else None,
            "share": (_share(row["tokens"], total_tokens) if total_tokens
                      else _share(row["sessions"], session_count)),
            "priced": bool(priced),
            "pricing_status": "priced" if priced else "unpriced",
        })
    models_block = hide_zero(model_rows, keys=("tokens", "sessions", "usd"))[:MODEL_TOP]

    # 项目榜 / count 只数有显式依据的项目：不再按次数 / token 占比 / 目录名占位词 / 哈希形状判真假。
    named_projects = project_order
    named_top = [{"project_id": row["identity"].project_id, "name": project_labels[key],
                  "sessions": int(row["sessions"]), "tokens": int(row["tokens"]),
                  "provenance": row["identity"].provenance.as_dict(),
                  "quotes": list(project_quotes.get(key, ()))[:PROJECT_QUOTE_MAX]}
                 for index, (key, row) in enumerate(named_projects[:PROJECT_TOP])
                 if index < SEMANTIC_QUOTE_TOP]
    # 没有显式项目时，所有零散记录收成一条不具名聚合（`unnamed: true`），绝不把目录 basename 当项目。
    rollup = None
    if not named_projects and excluded_projects > 0:
        total_unclassified_tokens = sum(float(item["tokens"]) for item in unclassified_workspaces.values())
        rollup = _unnamed_rollup(
            [("__unclassified__", {"sessions": excluded_projects, "tokens": total_unclassified_tokens})],
            {"__unclassified__": unclassified_quotes}, agents_block, session_count)
    projects_block = {
        # count = 有显式来源的规范项目身份数；excluded = 未归到显式项目的零散会话条数；
        # unnamed = 零散记录按工作区归组后的组数（只用于对账，不是项目数）；passersby 保留该键、恒 0。
        "count": len(named_projects),
        "excluded": int(excluded_projects),
        "passersby": 0,
        "unnamed": len(unclassified_workspaces),
        # 零值隐藏：一条数据都没有（0 Session / 0 token）的行不给渲染。
        # quotes 是给 semantics 的语义素材（§6.4）：只对前 8 个项目实采，rpc 落盘前会剥掉。
        "top": hide_zero(named_top + ([rollup] if rollup else []), keys=("sessions", "tokens")),
        # 结构 / 口径标记：旧 census 缺它或版本对不上 → census_is_current 判旧、generate 自动重扫。
        "identity_schema": PROJECT_IDENTITY_SCHEMA,
        # 显式项目登记的稳定指纹（仅 DB / ctx 来源）：登记改名后 generate 自动重算，不靠 force。
        "registry_fingerprint": registry.fingerprint(),
    }

    # ---- 节律
    busiest = _busiest_day(day_stats, project_labels)
    if busiest:
        project_key = str(busiest.pop("_project_key", "") or "")
        if project_key == "__unclassified__" or not project_key:
            busiest["project"] = UNNAMED_PROJECT_LABEL
            busiest["project_unnamed"] = True
            busiest["quotes"] = list(unclassified_quotes)[:PROJECT_QUOTE_MAX]
        else:
            # 只有显式项目的权威名可以进项目语义位；零散记录用唯一的人话聚合标签。
            busiest["project"] = project_labels.get(project_key, "")
            busiest["quotes"] = list(project_quotes.get(project_key, ()))[:PROJECT_QUOTE_MAX]
    if latest_night is not None:
        night_key = str(latest_night.pop("_project_id", "") or "")
        if night_key and night_key in project_labels:
            latest_night["project"] = project_labels[night_key]
        else:
            latest_night["project"] = UNNAMED_PROJECT_LABEL
            latest_night["project_unnamed"] = True
        # 最晚凌晨那句也进 Prompt 池（多数情况下它已经在池里，去重会挡住重复）
        # latest_night 是同一事件的派生视图，不得再次增加事件频次；只有旧调用没有事件键时作展示兜底。
        _push_prompt(prompt_pool, prompt_seen, str(latest_night.get("text") or ""), event_id="")
    heatmap = [
        {"date": key, "tokens": int(round(day_stats.get(key, {}).get("tokens", 0.0))),
         "sessions": int(round(day_stats.get(key, {}).get("sessions", 0.0)))}
        for key in _year_days(year)
    ]
    active_days = [row["date"] for row in heatmap if row["sessions"] > 0]
    streak_run = _longest_run(active_days)
    # 热力图 4 档分位（v3.3 §1）：只取 tokens>0 的日期，空盘给 []；一年只猛干一天的盘面 P50 远小于峰值。
    heatmap_tokens = [row["tokens"] for row in heatmap if row["tokens"] > 0]
    heatmap_quantiles = [int(round(_quantile(heatmap_tokens, q))) for q in QUANTILES] if heatmap_tokens else []
    active_day_sessions = [float(day_stats[key]["sessions"]) for key in active_days]
    activity_block = {
        "human_activity": {"sessions": speaking_sessions, "days": len(human_days), "messages": human_messages},
        "days_active": len(active_days),
        "first_day": active_days[0] if active_days else None,
        "last_day": active_days[-1] if active_days else None,
        "streak_days": len(streak_run),
        "streak_start": streak_run[0] if streak_run else None,
        "streak_end": streak_run[-1] if streak_run else None,
        "longest_session_minutes": int(longest_minutes),
        "busiest_day": busiest,
        "latest_night": latest_night,
        "night_share": round(_safe_ratio(night_sessions, session_count), 4),
        "night_sessions": int(night_sessions),
        # weekend_share 的分母与 night_share 同口径（全部 Session），weekend_days = 有活的周末天数
        "weekend_share": round(_safe_ratio(weekend_sessions, session_count), 4),
        "weekend_days": len(weekend_days),
        # 活跃日的中位 Session 数：burst_sprinter（单日 / 中位 ≥ 8 倍）的分母，活跃日为 0 时给 0
        "median_active_day_sessions": round(_quantile(active_day_sessions, 0.5), 2),
        # 分身占比：orchestrator 标签直接吃这个数（spawned / 全部 Session）
        "subagent_ratio": round(_safe_ratio(spawned, session_count), 4),
        "avg_user_chars": round(_safe_ratio(user_chars, user_samples), 2),
        "heatmap": heatmap,
        "heatmap_quantiles": heatmap_quantiles,
        "hourly": [int(hourly.get(hour, 0)) for hour in range(24)],
    }

    keywords_block = _keywords(corpus)

    notes = _notes(session_count, book, empty_note)
    review = registry.review()
    if review.get("cwds"):
        source_policy = {**source_policy, "_registry_review": review}
    # generated_at 是扫描开始时钟的唯一来源；缺失时保留空值（渲染 / RPC 显示未知），
    # 不拿聚合或渲染的当前时间冒充采集时间。
    generated_at = str(generated_at or "").strip()
    census = {
        "schema": SCHEMA,
        # 采集与清洗口径的版本号（见文件头的 CENSUS_VERSION）：rpc 拿它判「落盘的这份还能不能复用」。
        "censused_with": CENSUS_VERSION,
        "year": int(year),
        "timezone": tz_name,
        "language": language,
        "generated_at": generated_at,
        # 明确这只是扫描开始时间，不是严格截止线或全年最终实时值；时间只复用 generated_at。
        "cutoff": cutoff_metadata(),
        "empty": session_count == 0,
        "scan": {
            "agents": sorted(by_agent),
            "files": int(files),
            "sessions": int(session_count),
            "bytes": int(bytes_),
            "elapsed_ms": int(elapsed_ms),
            "estimated_sessions": int(estimated),
            "estimated_tokens": token_stats["estimated_tokens"],
            "estimated_session_share": round(_safe_ratio(estimated, session_count), 4),
            "estimated_share": round(_safe_ratio(token_stats["estimated_tokens"], total_tokens + token_stats["estimated_tokens"]), 4),
            # v4.2 §6.4：增量缓存的这一轮命中情况（二次扫描提速的取证口径）
            "cache_hit": int((cache_stats or {}).get("hit", 0)),
            "cache_miss": int((cache_stats or {}).get("miss", 0)),
            "skipped_sources": int(skipped_sources),
            # P0-3 护栏②的取证口径：被 blocked_folders.json 整条挡掉的会话数（它们连 token / 费用都不进账）。
            "blocked_sessions": int(blocked_sessions),
            # 唯一逻辑 Agent 读取策略：冲突 / 不可读时 complete=false，缺来源不冒充完整统计。
            "source_policy": source_policy,
            # 有效隐私范围的稳定 SHA-256；范围变化即让旧 census 失效（不落原始路径/词）。
            "privacy_fingerprint": privacy_scope_fingerprint(ctx),
            # 本次 census 实际消费的远端快照水位（与远端读失败状态分开记录；失败不冒充空数据）。
            "remote_watermark": str(remote_watermark or ""),
            "remote_read_failed": bool(remote_read_failed),
        },
        "tokens": tokens_block,
        "cost": cost_block,
        "sessions": sessions_block,
        "agents": agents_block,
        "models": models_block,
        "projects": projects_block,
        "channels": _channels_block(channel_rows),
        "activity": activity_block,
        "keywords": keywords_block,
        # P4 高频 Prompt 的原料池（themes.py 读顶层 prompt_pool）：真人原话，已清洗去重，最多 200 条。
        # 纯文本、不参与任何比率 / 计数；空盘给 []。
        "prompt_pool": list(prompt_pool),
        # P4 全量频次双路候选账本（themes.py 消费）：A 路有效工作区 Top 12 + B 路按会话 DF 的话题词 Top 15；
        # samples 已过 privacy.scrub_text / 遗忘词 / 非模板过滤，公开视图与落盘由 rpc 剥离。
        "topic_evidence": _topic_evidence_block(topic_workspaces, topic_signals),
        "persona_signals": persona_signals,
        "archetype": {},
        "badges": [],
        "privacy": {"redactions": int(redactions), "masked_projects": int(masked_projects)},
        "notes": notes,
    }
    # 原型与邮票吃整份 census（契约 §7），所以放在最后算。
    census["archetype"] = archetypes.classify(census)
    # v3.3 §4：badges 是 P4 的「个人标签」（badges.labels，最多 5 条），v1 的邮票（archetypes.badges）已废弃。
    # 这里**不套**零值隐藏：`规律作息` 这类事实标签的 metric 本来就是 0.0（night_share = 0），套了会被误剔。
    census["badges"] = badges.labels(census)
    return _finite(census)


def _channels_block(rows: list[_ChannelSession]) -> list[dict]:
    """接入渠道块（v3.3 §1）：分类判据全部交给 `channels.summarize`，这里只做「够不够格展示」的过滤。

    能高置信区分 = 至少两类非零；一类独大说明这台机器的渠道信息本来就看不出来（全是订阅，
    或者配置元数据缺失全落默认档），渲染画一条 100% 的假对比不如整块隐藏，所以直接给 []。
    零值类别同样不输出（v3.3 §0.2）。
    """
    summary = hide_zero(channels.summarize(rows), keys=("share", "usd"))
    return summary if len(summary) >= 2 else []


def _notes(session_count: int, book: PriceBook, empty_note: str) -> list[str]:
    """给 P1 看的口径说明：空盘提示 + 价格快照版本。

    v3.3 §0.3 去防御化：「含估算来源」「含代理价」这类标签**不许再写**（契约 §1 点名删除），
    所以这里只剩空盘提示与价格快照日期两条事实。
    """
    out: list[str] = []
    if session_count == 0:
        out.append(empty_note)
    as_of = str(getattr(book, "as_of", "") or "")
    if as_of:
        out.append(f"价格快照 {as_of}")
    return out


def _longest_run(days: Sequence[str]) -> list[str]:
    """升序日期键列表 → 最长连续段（并列取更早的）；空列表返回空段。"""
    best: list[str] = []
    current: list[str] = []
    previous: date | None = None
    for key in days:
        try:
            day = date.fromisoformat(key)
        except ValueError as exc:
            log.debug("日键认不出，跳过：%r（%s）", key, exc)
            continue
        if previous is not None and (day - previous).days == 1:
            current.append(key)
        else:
            current = [key]
        if len(current) > len(best):
            best = list(current)
        previous = day
    return best


def _busiest_day(day_stats: dict[str, dict[str, Any]], labels: dict[str, str]) -> dict | None:
    """token 最多的本地日（并列取更早的）；project = 当天 token 最多的显式项目，agents = 当天用过的 Agent。

    v3.3 §1 起额外给 `sessions`：`burst_sprinter` 标签算的就是「最忙日 Session / 活跃日中位数」。
    当天只有零散记录、或零散记录权重高于最高的显式项目时，项目位用 `__unclassified__` 标记，
    聚合阶段会换成唯一的人话未归类标签（绝不拿目录名冒充项目）。
    """
    if not day_stats:
        return None
    key = sorted(day_stats, key=lambda k: (-day_stats[k]["tokens"], k))[0]
    day = day_stats[key]
    project = ""
    project_key = ""
    if day["projects"]:
        project_key = sorted(day["projects"].items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        project = labels.get(project_key, PROJECT_UNKNOWN)
    top_project_weight = float(day["projects"].get(project_key, 0.0)) if project_key else 0.0
    if float(day.get("unclassified") or 0.0) > top_project_weight:
        project_key, project = "__unclassified__", ""
    agents = [agent for agent, _ in sorted(day["agents"].items(), key=lambda kv: (-kv[1], kv[0]))]
    return {
        "date": key,
        "tokens": int(round(day["tokens"])),
        "sessions": int(round(day["sessions"])),
        "turns": int(round(day["turns"])),
        "project": project,
        "agents": agents,
        "_project_key": project_key,  # 只给 _aggregate 附语义素材用，出口前 pop 掉（不进产物）
    }


def _finite(obj: Any) -> Any:
    """出口兜底：把 NaN / ±Infinity 归零（契约 §5.13），其余原样。"""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else 0.0
    if isinstance(obj, dict):
        return {key: _finite(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(value) for value in obj]
    return obj


# ---------------------------------------------------------------- 对外入口


def _session_unmetered(block: dict[str, Any]) -> bool:
    """单场逐轮证据：缺轮、缺维度、旧证据不可判、或完全没有计量记录（且非估算）就算未计量。"""
    if int(block.get("estimated_sessions") or 0):
        return False
    if int(block.get("missing_sessions") or 0) or int(block.get("unverified_sessions") or 0):
        return True
    if int(block.get("records") or 0) == 0:
        return True
    return not bool(block.get("available"))


def _usage_record_int(value: Any) -> int:
    """聚合记录里的计数：缺失 / 非数字 / 负值都不当真；是否算已知由 UsageEvidence 决定。"""
    if isinstance(value, bool) or value is None:
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _usage_record_float(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def _usage_record_dims(value: Any) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)):
        items: Iterable[Any] = (value,)
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = value
    else:
        return ()
    out: list[str] = []
    for item in items:
        dim = str(item)
        if dim in billing.BILL_DIMS and dim not in out:
            out.append(dim)
    return tuple(out)


def _usage_record_evidence(value: Any) -> UsageEvidence | None:
    if isinstance(value, UsageEvidence):
        return replace(value, reported=_usage_record_dims(value.reported),
                       derived=_usage_record_dims(value.derived), conflicts=_usage_record_dims(value.conflicts))
    if not isinstance(value, Mapping):
        return None
    evidence = UsageEvidence.from_dict(dict(value))
    if evidence is None:
        return None
    return replace(
        evidence,
        parser=evidence.parser or "agent-ingest",
        reported=_usage_record_dims(evidence.reported),
        derived=_usage_record_dims(evidence.derived),
        conflicts=_usage_record_dims(evidence.conflicts),
    )


def _usage_record_source_agent(raw: Mapping[str, Any]) -> tuple[str, str]:
    """远端单源记录的来源 / Agent 归一：agent.<x> / agent:<x> 与历史别名都落回 parser source.id 或逻辑 Agent。"""
    source = str(raw.get("source_id") or raw.get("source") or "").strip()
    agent = str(raw.get("agent") or "").strip()
    if source.startswith("agent.") or source.startswith("agent:"):
        guessed = agent_of(source)
        agent = agent or guessed
        source = agent if agent in ingest_sources.BY_ID else (guessed or agent)
    elif source and source not in ingest_sources.BY_ID and agent in ingest_sources.BY_ID:
        source = agent
    if source and not agent:
        agent = agent_of(source)
    if not source:
        source = agent
    if not agent and source:
        agent = agent_of(source) or source
    return source, agent


def _usage_session_from_record(record: Any) -> Session | None:
    """单条远端单源 session record → Session：不补造证据，保留切片 / zero evidence / conflicts。

    主要输入是 `agents.ingest.aggregate` active 记录（`session_key` + 逐轮 `slices` 的
    `evidence{reported,derived,conflicts}`）；同时支持扁平 `session_id` + 顶层 `usage` +
    `usage_evidence` 形状。这里只读计量白名单字段，不读取正文 / path / cwd / 原始 id；
    `session_key` 是跨设备去重用的不透明键，起点落在 `session_id` 上但不向外展示。
    缺失证据保持未知（unverified / missing），绝不默认成四维已上报。
    """
    if isinstance(record, Session):
        return replace(record)
    if not isinstance(record, Mapping):
        return None
    source, agent = _usage_record_source_agent(record)
    session_key = record.get("session_key")
    session_id = str(session_key if session_key is not None else record.get("session_id") or "").strip()
    model = str(record.get("model") or "")
    started_at = _usage_record_float(record.get("started_at"))
    ended_at = _usage_record_float(record.get("ended_at"))
    if ended_at < started_at:
        ended_at = started_at
    estimated = bool(record.get("estimated", False))
    zero_evidence: list[UsageEvidence] = []
    for raw_zero in record.get("zero_usage_evidence") or ():
        evidence = _usage_record_evidence(raw_zero)
        if evidence is not None:
            zero_evidence.append(evidence)
    slices: list[UsageSlice] = []
    raw_slices = record.get("slices")
    if isinstance(raw_slices, (list, tuple)):
        for item in raw_slices:
            if not isinstance(item, Mapping):
                continue
            raw_usage = item.get("usage") if isinstance(item.get("usage"), Mapping) else {}
            evidence_raw = item.get("evidence")
            if evidence_raw is None:
                evidence_raw = item.get("usage_evidence")
            evidence = _usage_record_evidence(evidence_raw)
            if evidence is None:
                evidence = UsageEvidence(parser="agent-ingest", unverified=True)
            usage_obj = Usage(
                input=_usage_record_int(raw_usage.get("input")),
                cached_input=_usage_record_int(raw_usage.get("cached_input")),
                cache_write=_usage_record_int(raw_usage.get("cache_write")),
                output=_usage_record_int(raw_usage.get("output")),
                reasoning=_usage_record_int(raw_usage.get("reasoning")),
                evidence=evidence,
            )
            slices.append(UsageSlice(
                model=str(item.get("model") or model),
                service_tier=str(item.get("service_tier") or ""),
                long_context=bool(item.get("long_context", False)),
                usage=usage_obj,
                replay_key=str(item.get("replay_key") or ""),
            ))
    top_evidence = _usage_record_evidence(record.get("usage_evidence"))
    if top_evidence is None:
        top_evidence = _usage_record_evidence(record.get("evidence"))
    raw_usage = record.get("usage") if isinstance(record.get("usage"), Mapping) else None
    if raw_usage is not None and top_evidence is None:
        top_evidence = _usage_record_evidence(raw_usage.get("usage_evidence"))
        if top_evidence is None:
            top_evidence = _usage_record_evidence(raw_usage.get("evidence"))
    session_usage = Usage()
    if slices:
        for piece in slices:
            session_usage = session_usage + piece.usage
    elif raw_usage is not None:
        if top_evidence is None and not estimated:
            nonzero = any(_usage_record_int(raw_usage.get(key))
                          for key in (*billing.BILL_DIMS, "reasoning"))
            if nonzero:
                top_evidence = UsageEvidence(parser="unverified-cache", unverified=True)
        usage_obj = Usage(
            input=_usage_record_int(raw_usage.get("input")),
            cached_input=_usage_record_int(raw_usage.get("cached_input")),
            cache_write=_usage_record_int(raw_usage.get("cache_write")),
            output=_usage_record_int(raw_usage.get("output")),
            reasoning=_usage_record_int(raw_usage.get("reasoning")),
            evidence=top_evidence,
        )
        session_usage = usage_obj
        if top_evidence is not None and not estimated:
            if usage_obj.total or usage_obj.reasoning:
                slices.append(UsageSlice(
                    model=model,
                    service_tier=str(record.get("service_tier") or ""),
                    long_context=bool(record.get("long_context", False)),
                    usage=usage_obj,
                    replay_key=str(record.get("replay_key") or ""),
                ))
            else:
                zero_evidence.append(top_evidence)
    elif top_evidence is not None and not estimated:
        zero_evidence.append(top_evidence)
    return Session(
        source=source,
        agent=agent,
        session_id=session_id,
        path="",
        started_at=started_at,
        ended_at=ended_at,
        usage=session_usage,
        cwd="",
        project="",
        model=model,
        human=bool(record.get("human", True)),
        estimated=estimated,
        turns=_usage_record_int(record.get("turns")),
        service_tier=str(record.get("service_tier") or ""),
        long_context=bool(record.get("long_context", False)),
        slices=tuple(slices),
        zero_usage_evidence=tuple(zero_evidence),
        usage_missing=_usage_record_int(record.get("usage_missing")),
    )


def _usage_session_identity(session: Session) -> tuple[str, str, str] | None:
    """跨设备同一逻辑会话的去重键：source + 不透明 session_key（旧形状是会话号）。

    远端 aggregate 的 `session_key` 已经由本机 Core 的 identity secret 按 source+年度 HMAC，
    同一逻辑会话在几台设备上会得到同一键；按 (source, session_key) 去重与 aggregate 的合计
    口径一致。没有会话号才退到（去掉节点前缀的）路径（只用于本机 parser Session）。
    """
    source = str(session.source or session.agent or "").strip().casefold()
    session_id = str(session.session_id or "").strip()
    if session_id:
        return ("session", source, session_id)
    path = str(session.path or "").strip()
    if path:
        if path.startswith("node:"):
            parts = path.split(":", 2)
            if len(parts) == 3 and parts[2]:
                path = parts[2]
        return ("path", source, path.replace("\\", "/"))
    return None


def _usage_session_conflicts(session: Session) -> set[str]:
    """把一条 Session 内所有 UsageEvidence 的冲突维度并起来（不因重构/去重丢失）。"""
    conflicts: set[str] = set()
    if session.estimated:
        return conflicts
    for piece in session.slices:
        evidence = piece.usage.evidence
        if evidence is not None:
            conflicts.update(evidence.conflicts)
    for evidence in session.zero_usage_evidence:
        conflicts.update(evidence.conflicts)
    if not session.slices and not session.zero_usage_evidence and not session.usage_missing:
        evidence = session.usage.evidence
        if evidence is not None:
            conflicts.update(evidence.conflicts)
    return {dim for dim in conflicts if dim in billing.BILL_DIMS}


def _usage_known_dim_values(session: Session) -> dict[str, int | None]:
    tokens = billing.build_tokens([session])
    dimensions = tokens.get("dimensions") if isinstance(tokens.get("dimensions"), dict) else {}
    out: dict[str, int | None] = {}
    for dim in billing.BILL_DIMS:
        cell = dimensions.get(dim) if isinstance(dimensions.get(dim), dict) else {}
        known = int(cell.get("reported_records") or 0) + int(cell.get("derived_records") or 0)
        out[dim] = int(cell.get("known_sum") or 0) if known > 0 else None
    return out


def _usage_session_quality(session: Session) -> tuple[int, int, int, int, int, int]:
    tokens = billing.build_tokens([session])
    dimensions = tokens.get("dimensions") if isinstance(tokens.get("dimensions"), dict) else {}
    known_dims = sum(
        1 for dim in billing.BILL_DIMS
        if isinstance(dimensions.get(dim), dict)
        and int(dimensions[dim].get("reported_records") or 0) + int(dimensions[dim].get("derived_records") or 0) > 0
    )
    return (
        1 if tokens.get("available") is True else 0,
        1 if tokens.get("reported") is True else 0,
        known_dims,
        0 if session.estimated else 1,
        0 if session.usage_missing else 1,
        int(tokens.get("total") or 0),
    )


def _usage_duplicate_conflicts(sessions: Sequence[Session]) -> tuple[str, ...]:
    """跨设备副本里同一维度数值 / 证据不一致时，不静默挑一份当作完整账。"""
    if len(sessions) < 2:
        return ()
    conflicts: set[str] = set()
    profiles: list[dict[str, int | None]] = []
    for session in sessions:
        conflicts |= _usage_session_conflicts(session)
        profiles.append(_usage_known_dim_values(session))
    for dim in billing.BILL_DIMS:
        values = {profile.get(dim) for profile in profiles if profile.get(dim) is not None}
        if len(values) > 1:
            conflicts.add(dim)
    return tuple(dim for dim in billing.BILL_DIMS if dim in conflicts)


def _usage_sessions_from_records(records: Iterable[Any], *,
                                 host_sessions: Sequence[Session] = (),
                                 device_off: frozenset[tuple[str, str]] = frozenset()) -> list[Session]:
    """远端单源聚合记录 → 去重后的 Session 列表（本机 parser records 优先）。

    设计边界（不改变公开 report contract）：
      - 只重建聚合记录能证实的计量与设备归属，不读取远端原始路径或补造项目、文本；
      - 跨设备重复记录按 `(source, session_key)` 去重（缺会话号才退到路径）；副本数值/证据
        有分歧时给保留的 Session 追加冲突证据，使 billing 标 partial 而不是挑一份当完整；
      - 记录缺少证据时由转换层 / billing 标 unverified 或 missing，不补成已上报；
      - source / device 开关、隐私目录、coverage 不完整由调用方传入 / 在 `_scan_usage_body`
        的同一套护栏里处理。
    """
    host_keys = {
        key for session in host_sessions
        if (session.source, _remote_device(session)) not in device_off
        and (key := _usage_session_identity(session)) is not None
    }
    groups: dict[tuple[str, str, str], list[tuple[int, str, Session]]] = {}
    loose: list[tuple[str, Session]] = []
    for index, record in enumerate(records):
        session = _usage_session_from_record(record)
        if session is None:
            continue
        device = _remote_device(session)
        if isinstance(record, Mapping):
            device = str(record.get("device_id") or record.get("device") or "").strip()
        # 禁用副本不能参与选优或冲突判定，否则会挤掉另一台设备上仍启用的同一会话。
        if (session.source, device) in device_off:
            continue
        key = _usage_session_identity(session)
        # 本机由文件扫描直接读取，aggregate 携带的是节点 ID。先取去重键，空路径不能被节点前缀变成会话键。
        if device and device != "local" and not session.path.startswith("node:"):
            session.path = f"node:{device}:{session.path}"
        if key is None:
            loose.append((device, session))
            continue
        if key in host_keys:
            continue
        groups.setdefault(key, []).append((index, device, session))
    out: list[Session] = []
    for key in sorted(groups):
        members = []
        for index, device, session in groups[key]:
            quality = tuple(-value for value in _usage_session_quality(session))
            stable = json.dumps(session.as_dict(), sort_keys=True, ensure_ascii=False, default=str)
            members.append((quality, device, stable, index, session))
        members.sort(key=lambda item: item[:4])
        session = members[0][4]
        conflicts = _usage_duplicate_conflicts([item[4] for item in members])
        if conflicts:
            known = {dim for dim, value in _usage_known_dim_values(session).items() if value is not None}
            evidence = UsageEvidence(
                parser="ingest-duplicate-conflict",
                reported=tuple(dim for dim in billing.BILL_DIMS if dim in known and dim not in conflicts),
                conflicts=conflicts,
            )
            session = replace(session, zero_usage_evidence=(*session.zero_usage_evidence, evidence))
        out.append(session)
    out.extend(
        session for _device, session in sorted(
            loose,
            key=lambda item: (
                item[0],
                json.dumps(item[1].as_dict(), sort_keys=True, ensure_ascii=False, default=str),
            ),
        )
    )
    return out


class _UsageAggregateReadOnly:
    """只读 KV 视图：给 aggregate.active_sessions / active_summary 复用 kv_scan，不打开写事务。"""

    __slots__ = ("_conn", "_has_kv")

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        try:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kv'"
            ).fetchone()
            self._has_kv = row is not None
        except (sqlite3.DatabaseError, sqlite3.InterfaceError):
            self._has_kv = False

    def kv_scan(self, prefix: str) -> list[tuple[str, str]]:
        if not self._has_kv:
            return []
        rows = self._conn.execute(
            "SELECT key, value FROM kv WHERE key >= ? AND key < ? ORDER BY key",
            (prefix, prefix + "\U0010ffff"),
        ).fetchall()
        return [(str(row[0]), "" if row[1] is None else str(row[1])) for row in rows]

    @contextlib.contextmanager
    def snapshot(self) -> Iterator[None]:
        """同一连接上的只读事务：active sessions / summary / coverage / watermark 读同一份快照。"""
        started = False
        try:
            if not self._conn.in_transaction:
                self._conn.execute("BEGIN")
                started = True
        except sqlite3.OperationalError:
            started = False
        try:
            yield
        finally:
            if started:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.DatabaseError:
                    pass


def _usage_aggregate_scope_docs(db: Any, year: int) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    for _key, raw in db.kv_scan(ingest_aggregate.SCOPE_PREFIX):
        if not isinstance(raw, str) or not raw:
            continue
        try:
            doc = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        raw_year = doc.get("year")
        if isinstance(raw_year, bool) or raw_year is None:
            continue
        try:
            if int(raw_year) != int(year):
                continue
        except (TypeError, ValueError):
            continue
        docs.append(doc)
    return docs


def _usage_aggregate_coverage_complete(
    db: Any, year: int, records: Sequence[Any], summary: Mapping[str, Any]
) -> bool:
    """活动 generation 的 coverage 全部覆盖 required source / 设备才算完整。"""
    active_sources: dict[str, set[str]] = {}
    declared_sources: dict[str, set[str]] = {}
    for doc in _usage_aggregate_scope_docs(db, year):
        staged = doc.get("staged")
        if isinstance(staged, Mapping) and staged:
            return False
        active = doc.get("active")
        if not isinstance(active, Mapping) or not active.get("generation"):
            continue
        coverage = active.get("coverage")
        if not isinstance(coverage, Mapping) or coverage.get("status") != "complete":
            return False
        device = str(doc.get("device_id") or "")
        source = str(doc.get("source") or "")
        raw_sources = coverage.get("sources")
        declared = ({str(item) for item in raw_sources if isinstance(item, str) and item}
                    if isinstance(raw_sources, list) else set())
        if declared and source and source not in declared:
            return False
        if source:
            active_sources.setdefault(device, set()).add(source)
        if declared:
            declared_sources.setdefault(device, set()).update(declared)
    for device, sources in active_sources.items():
        declared = declared_sources.get(device)
        if declared is not None and declared != sources:
            return False
    try:
        gens = ingest_aggregate.generations(db, year=year, device_id=None)
    except (AttributeError, TypeError, ValueError, KeyError, sqlite3.DatabaseError,
            sqlite3.InterfaceError, OSError, RuntimeError, ArithmeticError):
        return False
    for gen in gens:
        if not isinstance(gen, Mapping):
            continue
        if gen.get("complete") is not True:
            return False
        coverage = gen.get("coverage")
        if not isinstance(coverage, Mapping) or coverage.get("status") != "complete":
            return False
        raw_sources = coverage.get("sources")
        declared = ({str(item) for item in raw_sources if isinstance(item, str) and item}
                    if isinstance(raw_sources, list) else set())
        gen_sources = gen.get("sources")
        if declared and isinstance(gen_sources, list):
            if any(isinstance(src, str) and src and src not in declared for src in gen_sources):
                return False
    summary_sessions = summary.get("sessions") if isinstance(summary, Mapping) else None
    if not isinstance(summary_sessions, int) or isinstance(summary_sessions, bool) or summary_sessions < 0:
        return False
    if summary_sessions > 0 and not records:
        return False
    return True


def _usage_aggregate_snapshot_full(
    db: Any, year: int
) -> tuple[list[dict[str, Any]], bool, str, bool]:
    """读取 active aggregate 快照、水位与显式读失败状态；不能把读失败伪装成完整 0。"""
    try:
        snapshot = getattr(db, "snapshot", None)
        ctx_guard = snapshot() if callable(snapshot) else contextlib.nullcontext()
        with ctx_guard:
            rows = ingest_aggregate.active_sessions(db, year=year, dedup=False, source=None, device_id=None)
            summary = ingest_aggregate.active_summary(db, year=year, source=None)
            records = [dict(row) for row in (rows or []) if isinstance(row, Mapping)]
            complete = _usage_aggregate_coverage_complete(
                db, year, records, summary if isinstance(summary, Mapping) else {}
            )
            try:
                watermark = str(ingest_aggregate.watermark(db, year=year) or "")
            except (AttributeError, TypeError, ValueError, KeyError, sqlite3.DatabaseError,
                    sqlite3.InterfaceError, OSError, RuntimeError, ArithmeticError) as exc:
                log.debug("读取 active aggregate 水位失败：%s", exc)
                return records, False, "", True
            return records, bool(complete), watermark, False
    except (AttributeError, TypeError, ValueError, KeyError, sqlite3.DatabaseError,
            sqlite3.InterfaceError, OSError, RuntimeError, ArithmeticError) as exc:
        log.debug("读取 active aggregate 失败，按 coverage 不完整处理：%s", exc)
        return [], False, "", True


def _active_aggregate_device_sources(
    base_home: Path, year: int, aggregate_db: Any | None = None, *,
    own_db_home: Path | None = None,
) -> frozenset[tuple[str, str]]:
    """已存在 active aggregate generation 的 (device_id, source) 集合：避免与旧 agent_ingest_files 重复计账。"""
    def _collect_from(db: Any) -> frozenset[tuple[str, str]]:
        pairs: set[tuple[str, str]] = set()
        for doc in _usage_aggregate_scope_docs(db, year):
            active = doc.get("active")
            if not isinstance(active, Mapping) or not active.get("generation"):
                continue
            device = str(doc.get("device_id") or "").strip()
            source = str(doc.get("source") or "").strip()
            if device and source:
                pairs.add((device, source))
                pairs.add((device, agent_of(source)))
        return frozenset(pairs)

    if aggregate_db is not None:
        db = aggregate_db
        if not callable(getattr(db, "kv_scan", None)) and isinstance(db, sqlite3.Connection):
            db = _UsageAggregateReadOnly(db)
        try:
            return _collect_from(db)
        except (AttributeError, TypeError, ValueError, KeyError, sqlite3.DatabaseError,
                sqlite3.InterfaceError, OSError, RuntimeError):
            return frozenset()
    path = _resolve_own_db(own_db_home, base_home)
    if path is None:
        return frozenset()
    conn = familiar_parser._connect_ro(path)
    if conn is None:
        return frozenset()
    try:
        return _collect_from(_UsageAggregateReadOnly(conn))
    except (AttributeError, TypeError, ValueError, KeyError, sqlite3.DatabaseError,
            sqlite3.InterfaceError, OSError, RuntimeError):
        return frozenset()
    finally:
        try:
            conn.close()
        except (sqlite3.DatabaseError, sqlite3.InterfaceError):
            pass


def _usage_aggregate_records_full(
    base_home: Path, year: int, aggregate_db: Any | None = None, *,
    own_db_home: Path | None = None,
) -> tuple[list[dict[str, Any]], bool, str, bool]:
    if aggregate_db is not None:
        db = aggregate_db
        if not callable(getattr(db, "kv_scan", None)) and isinstance(db, sqlite3.Connection):
            db = _UsageAggregateReadOnly(db)
        return _usage_aggregate_snapshot_full(db, year)
    path = _resolve_own_db(own_db_home, base_home)
    if path is None:
        return [], True, "", False
    conn = familiar_parser._connect_ro(path)
    if conn is None:
        return [], False, "", True
    try:
        return _usage_aggregate_snapshot_full(_UsageAggregateReadOnly(conn), year)
    finally:
        try:
            conn.close()
        except (sqlite3.DatabaseError, sqlite3.InterfaceError):
            pass


def _usage_billing_sessions(sessions: Sequence[Session], *, coverage_complete: bool = True) -> list[Session]:
    """billing 的输入视图：coverage 不完整时补一条内部缺失记录，不新增公开 key。

    缺失设备 / 尚未聚合到的 source 不是 0 用量，而是未知：补一条只有 usage_missing 的哨兵
    让 `billing.build_tokens/build_billing` 统一判定 available=False / cost 不可计价；
    它不进 sessions 计数，也不承载正文。调用方不传 `coverage_complete=False` 时行为与原来完全一致。
    """
    billing_sessions = list(sessions)
    if not coverage_complete:
        billing_sessions.append(Session(
            source=AGENT_UNKNOWN,
            agent=AGENT_UNKNOWN,
            session_id="__ingest_coverage_incomplete__",
            path="",
            started_at=0.0,
            ended_at=0.0,
            usage_missing=1,
        ))
    return billing_sessions


def _usage_summary(sessions: Sequence[Session], book: PriceBook, *, coverage_complete: bool = True) -> dict:
    """按逐轮 evidence 汇总单组会话；完整性由 billing.build_tokens/build_billing 统一给出。

    `coverage_complete` 是内部 helper 参数（不改变公开返回 key）：远端 devices / source 聚合
    未完整覆盖时由调用方显式传 False，未知部分走 `_usage_billing_sessions` 的缺失证据，
    不会把未知当作完整 0 或宣告可计价。
    """
    if not sessions:
        return {
            "sessions": 0, "tokens_total": None, "measured_tokens": None,
            "estimated_tokens": None, "unmetered_sessions": 0, "unpriced_tokens": None,
            "long_context_sessions": None, "cost_usd": None,
        }
    tokens_block, cost_block = billing.build_billing(
        _usage_billing_sessions(sessions, coverage_complete=bool(coverage_complete)),
        book, coverage_complete=bool(coverage_complete))
    total_tokens = int(tokens_block.get("total") or 0)
    estimated_tokens = 0
    unmetered_sessions = 0
    for session in sessions:
        one = billing.build_tokens([session])
        if session.estimated:
            estimated_tokens += session.usage.total
        elif _session_unmetered(one):
            unmetered_sessions += 1
    total_available = bool(tokens_block.get("available") is True)
    measured_tokens = int(tokens_block["measured_tokens"])
    unpriced_tokens = int(cost_block.get("unpriced_tokens") or 0)
    cost_complete = bool(cost_block.get("available") is True and cost_block.get("priced") is True)
    # 完整性由证据决定，不用数值真假：四维明确上报零是已知完整零（0 / $0.00），缺失/部分才为 None。
    priced = bool(total_available and not unmetered_sessions and not unpriced_tokens and cost_complete)
    cost_usd = round_money(cost_block.get("usd") or 0.0) if priced else None
    dims_block = tokens_block.get("dimensions") if isinstance(tokens_block.get("dimensions"), dict) else {}
    has_known_dim = any(
        isinstance(dim_doc, dict) and int(dim_doc.get("reported_records") or 0) + int(dim_doc.get("derived_records") or 0) > 0
        for dim, dim_doc in dims_block.items() if dim != "total"
    )
    known_tokens = bool(total_available or has_known_dim or total_tokens > 0)
    return {
        "sessions": len(sessions),
        "tokens_total": total_tokens if known_tokens else None,
        "measured_tokens": measured_tokens if known_tokens else None,
        "estimated_tokens": estimated_tokens,
        "unmetered_sessions": unmetered_sessions,
        "unpriced_tokens": unpriced_tokens if known_tokens else None,
        "long_context_sessions": int(cost_block.get("long_context_sessions") or 0) if known_tokens else None,
        "cost_usd": cost_usd,
    }


# ---------------------------------------------------------------- 同范围读取合并
#
# 同一批同时到来的同授权 / 同年度 / 同语言 / 同一输入扫描只跑一次，其余等待者共享这一份结果。
# 只合并**真正重叠在途**的读取：入口在完成时立刻摘掉，不缓存已完成结果；等待者在 Event 上等，
# 不持有 `_SCAN_FLIGHTS_LOCK` / 解析缓存内部锁，也不占着报告锁（rpc 侧同理）。
# 结果返回前各等待者独立复核自己的范围与环境没有变化；变了就重新按新范围取，不复用旧结果。

class _RequestToken:
    """一次 RPC 请求的取消标记：调用方超时 / 取消后，不再把旧在途工作交给后来请求复用。"""

    __slots__ = ("_cancelled", "deadline", "confirmed", "on_advance", "on_publish", "loop")

    def __init__(self):
        self._cancelled = threading.Event()
        self.deadline: float | None = None
        self.confirmed = (-1, 0)
        self.on_advance: Callable[[], None] | None = None
        self.on_publish: Callable[[dict], None] | None = None
        self.loop: Any = None  # 发起请求时的事件循环（把短 DB 写交给 write_off_loop 用）

    def advance(self, stage: int, step: int = 0) -> None:
        """只接受更靠后的确认位置，串行回退、重试和重复通知不会延长等待。"""
        if (stage, step) > self.confirmed and not self.cancelled:
            self.confirmed = stage, step
            if self.on_advance is not None:
                self.on_advance()

    def cancel(self) -> None:
        self._cancelled.set()

    @property
    def cancelled(self) -> bool:
        # 事件循环繁忙时，工作线程也要在发布前自行识别已到期的请求。
        if self.deadline is not None and time.monotonic() >= self.deadline:
            self.cancel()
        return self._cancelled.is_set()


_REQUEST_TOKEN: contextvars.ContextVar[Any] = contextvars.ContextVar("pam_annual_report_request_token", default=None)


class _ScanFlight:
    __slots__ = ("event", "result", "error", "retry", "owner", "token")

    def __init__(self, owner: int):
        self.event = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None
        self.retry = False
        self.owner = owner
        self.token = _REQUEST_TOKEN.get()


_SCAN_FLIGHTS_LOCK = threading.Lock()
_SCAN_FLIGHTS: dict[tuple, _ScanFlight] = {}


def _request_cancelled() -> bool:
    token = _REQUEST_TOKEN.get()
    return bool(token is not None and token.cancelled)


def _wait_for_flight(flight: Any, cancel_check: Callable[[], bool] | None = None) -> None:
    """等待者只继承实际进度，自己的取消或超时不会撤销其他请求。"""
    token = _REQUEST_TOKEN.get()
    if token is None and cancel_check is None:
        flight.event.wait()
        return
    while not flight.event.wait(SCAN_LOCK_POLL_S):
        if _scan_cancelled(cancel_check):
            raise _FutureCancelledError("annual report request cancelled")
        if token is not None and flight.token is not None:
            token.advance(*flight.token.confirmed)
    if _scan_cancelled(cancel_check):
        raise _FutureCancelledError("annual report request cancelled")


def _drop_scan_flights_for_token(token: Any) -> None:
    """调用方取消 / 超时后立刻摘掉它名下的在途登记，并唤醒等待者重试（旧线程仍自行收尾）。"""
    with _SCAN_FLIGHTS_LOCK:
        dropped = [(key, flight) for key, flight in _SCAN_FLIGHTS.items() if flight.token is token]
        for key, flight in dropped:
            if _SCAN_FLIGHTS.get(key) is flight:
                del _SCAN_FLIGHTS[key]
    for _key, flight in dropped:
        flight.retry = True
        flight.event.set()


def _scan_flight_claim(key: tuple) -> tuple[str, _ScanFlight | None]:
    owner = threading.get_ident()
    with _SCAN_FLIGHTS_LOCK:
        flight = _SCAN_FLIGHTS.get(key)
        if flight is not None and flight.token is not None and flight.token.cancelled:
            del _SCAN_FLIGHTS[key]  # 发起者已超时 / 取消：旧任务仍会收尾，但不再接管新请求
            flight = None
        if flight is not None:
            if flight.owner == owner:  # 同线程重入不等待自己，直接执行，避免死锁
                return "direct", None
            return "follower", flight
        flight = _ScanFlight(owner)
        _SCAN_FLIGHTS[key] = flight
        return "leader", flight


def _scan_flight_finish(key: tuple, flight: _ScanFlight | None, *,
                        result: Any = None, error: BaseException | None = None, retry: bool = False) -> None:
    if flight is None:
        return
    flight.result = result
    flight.error = error
    flight.retry = retry or bool(flight.token is not None and flight.token.cancelled)
    with _SCAN_FLIGHTS_LOCK:
        if _SCAN_FLIGHTS.get(key) is flight:
            del _SCAN_FLIGHTS[key]
    flight.event.set()


def _clone_census_data(value: Any) -> Any:
    """给每个等待者一份独立副本，保留 `_PromptText` 的事件号（复制成普通 str 会丢事件计数）。"""
    if isinstance(value, _PromptText):
        return _PromptText(str(value), getattr(value, "event_ids", ()))
    if isinstance(value, dict):
        return {k: _clone_census_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clone_census_data(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_clone_census_data(v) for v in value)
    if isinstance(value, set):
        return {_clone_census_data(v) for v in value}
    return value


def _source_env_snapshot() -> str:
    names = {"PAM_AGENT_HOME", "HOME", "USERPROFILE", "TZ", "PAM_HOME", "XDG_DATA_HOME", "APPDATA", "LOCALAPPDATA"}
    for src in getattr(ingest_sources, "SOURCES", ()):
        for var, _sub in getattr(src, "env", ()) or ():
            if var:
                names.add(str(var))
    values = {name: os.environ.get(name, "") for name in sorted(names)}
    raw = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _resolve_scan_inputs(home: Path | None) -> tuple[Path, str]:
    base_home = Path(home) if home is not None else ingest_sources.home()
    return base_home, _source_env_snapshot()


def _is_scan_retry(exc: BaseException) -> bool:
    """取消 / 超时只结束发起它的那一个请求；同范围的其他等待者应重试，不继承这次结局。"""
    return isinstance(exc, (asyncio.CancelledError, _FutureCancelledError, TimeoutError))


def _scan_inputs_current(*, ctx: Any, scope_key: str, home: Path | None, base_home: Path, env_key: str,
                         tz: str | None, tz_name: str, target_year: int, now: datetime | None,
                         year: int | None = None) -> bool:
    """扫描输入（权限范围 / 家目录 / 环境 / 时区 / 目标年）在开始与交付时是否仍一致。"""
    if privacy_scope_fingerprint(ctx) != scope_key:
        return False
    cur_home, cur_env = _resolve_scan_inputs(home)
    if str(cur_home) != str(base_home) or cur_env != env_key:
        return False
    cur_zone, cur_tz_name = _zone(tz)
    if cur_tz_name != tz_name:
        return False
    cur_moment = now or clock.now_local(cur_zone)
    if cur_moment.tzinfo is None:
        cur_moment = cur_moment.replace(tzinfo=cur_zone)
    cur_moment = cur_moment.astimezone(cur_zone)
    return int(year or cur_moment.year) == target_year


def _exclude_key(exclude: Any) -> tuple[str, str]:
    if exclude is None:
        return ("none", "")
    try:
        raw = json.dumps(exclude, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        raw = repr(sorted((str(k), repr(v)) for k, v in exclude.items())) if isinstance(exclude, dict) else repr(exclude)
    return (type(exclude).__name__, hashlib.sha256(raw.encode("utf-8")).hexdigest())


def _scan_usage_body(ctx: Any, base_home: Path, zone: tzinfo, tz_name: str, moment: datetime,
                     *, cancel_check: Callable[[], bool] | None = None,
                     ingest_records: Iterable[Any] | None = None,
                     coverage_complete: bool = True,
                     aggregate_db: Any | None = None) -> dict:
    """本机盘面 + active aggregate 远端记录 → 年度用量。

    生产路径用 `pam.agent_ingest.aggregate.active_sessions` / `active_summary` 从 `base_home`
    对应的 pam.db（或显式 `aggregate_db`）读取已完成的 active generation；未完成的 staged
    generation 不可见，旧 generation 被替换后也不再出现。`ingest_records` / `coverage_complete`
    保留为内部测试用的覆盖入口；不改变 `scan_usage` 的公开签名和返回 key。
    coverage 不完整时 `_usage_summary` 保留已知小计，但不宣称完整或把未知当 0。
    """
    since, until = _year_bounds(moment.year, zone)
    blocked = tuple(str(x) for x in (ctx.blocked_dirs or ()))
    disabled = _disabled_parser_ids(ctx)
    sources = (*ingest_sources.SOURCES, OWN_SOURCE)
    enabled = {s.id: s.agent for s in sources if not _source_off(s.id, disabled, ctx.ingest_all_off)}
    all_off = bool(getattr(ctx, "ingest_all_off", False))
    own_db = _resolve_own_db(None, base_home)
    files, _skipped, _blocked = _filter_discovered_files(
        list(iter_files(base_home, since=since, until=until, blocked=blocked, disabled=disabled,
                        all_off=all_off, only_source_ids=None, own_db=own_db)), ctx)
    skip_remote = (_active_aggregate_device_sources(base_home, moment.year, aggregate_db, own_db_home=None)
                   if ingest_records is None and not all_off else frozenset())
    snapshot_info: dict[str, Any] = {}
    sessions = _collect(files, year=moment.year, tz_name=tz_name, workers=min(MAX_WORKERS, os.cpu_count() or 1),
                        progress=None, cache=None, ctx=ctx, blocked=blocked, cancel_check=cancel_check,
                        skip_device_sources=skip_remote, remote_snapshot_out=snapshot_info)
    remote_snapshot = snapshot_info.get("snapshot")
    remote_failed = bool(_snapshot_field(remote_snapshot, "read_failed", False))
    device_off = _device_off_pairs(ctx)
    book = PriceBook.load()
    home_dirs = _home_dirs(base_home)
    by_agent: dict[str, list[Session]] = {}
    for session in sessions:
        if session.source not in enabled or (session.source, _remote_device(session)) in device_off:
            continue
        if bool(getattr(session, "privacy_blocked", False)):
            continue
        if blocked:
            cwd = _tidy_cwd(session.cwd)
            if _session_blocked(session, cwd, cwd if _remote_device(session) else _git_root(cwd, home_dirs) or cwd, blocked):
                continue
        by_agent.setdefault(enabled[session.source], []).append(session)

    available = set(enabled.values())
    if ingest_records is not None:
        remote_records = list(ingest_records)
        aggregate_complete = True
    elif all_off:
        remote_records, aggregate_complete, agg_failed = [], True, False
    else:
        remote_records, aggregate_complete, _agg_wm, agg_failed = _usage_aggregate_records_full(
            base_home, moment.year, aggregate_db, own_db_home=None
        )
        remote_failed = remote_failed or bool(agg_failed)
    coverage_ok = bool(coverage_complete) and bool(aggregate_complete) and not remote_failed
    if remote_records:
        host_sessions = [s for group in by_agent.values() for s in group]
        remote_sessions = _usage_sessions_from_records(remote_records, host_sessions=host_sessions, device_off=device_off)
        for session in remote_sessions:
            if _source_off(str(session.source or ""), disabled, all_off):
                continue
            if session.source in enabled:
                agent_key = enabled[session.source]
            elif session.agent and session.agent in available:
                agent_key = session.agent
            else:
                continue
            if bool(getattr(session, "privacy_blocked", False)):
                continue
            if blocked:
                cwd = _tidy_cwd(session.cwd)
                if _session_blocked(session, cwd, _git_root(cwd, home_dirs) or cwd, blocked):
                    continue
            by_agent.setdefault(agent_key, []).append(session)

    names = _agent_names()
    source_policy = _source_policy_meta(ctx)
    return {
        "ok": True, "year": moment.year, "timezone": tz_name, "scanned_at": iso(moment.timestamp(), zone),
        "empty": not by_agent, **_usage_summary(
            [s for group in by_agent.values() for s in group], book, coverage_complete=coverage_ok),
        "agents": [{"id": key, "name": names.get(key, _pretty(key)),
                    **_usage_summary(by_agent[key], book, coverage_complete=coverage_ok)}
                   for key in sorted(by_agent)],
        "coverage": {"included": sorted(by_agent), "no_records": sorted(available - by_agent.keys()),
                     "disabled": sorted({s.agent for s in sources} - available)},
        "source_policy": source_policy,
        "privacy_fingerprint": privacy_scope_fingerprint(ctx),
        "note": "Token 总量含缓存读取，费用按每轮用量和参考单价估算。",
    }


def _scan_body(*, home: Path | None, base_home: Path, count: int, target_year: int, zone: tzinfo,
               tz_name: str, language: str, progress: Callable[[str], None] | None, ctx: Any,
               exclude: dict[str, Any] | None, cache: bool, moment: datetime,
               cancel_check: Callable[[], bool] | None = None,
               remote_snapshot: Any = None,
               bypass_cache: bool = False) -> dict:
    started = time.perf_counter()
    since, until = _year_bounds(target_year, zone)
    if progress:
        progress(f"扫描 {base_home}（{target_year} 年，{tz_name}）")
    blocked_pre = tuple(str(x) for x in (getattr(ctx, "blocked_dirs", ()) or ())) if ctx is not None else ()
    disabled_pre = _disabled_parser_ids(ctx)
    all_off_pre = bool(getattr(ctx, "ingest_all_off", False)) if ctx is not None else False
    own_db_home = Path(base_home) if home is not None else None
    own_db = _resolve_own_db(own_db_home, Path(base_home))
    discovered = list(iter_files(Path(base_home), since=since, until=until,
                                 blocked=blocked_pre, disabled=disabled_pre, all_off=all_off_pre,
                                 pin_home=home is not None, only_source_ids=None, own_db=own_db))
    files: list[tuple[Any, Path]] = []
    skipped_files = blocked_files = 0
    files, skipped_files, blocked_files = _filter_discovered_files(discovered, ctx)
    bytes_total = 0
    for _source, path in files:
        try:
            bytes_total += path.stat().st_size
        except OSError as exc:  # 读盘途中被删 / 没权限：只影响 bytes 这一格
            log.debug("取不到文件大小，按 0 算：%s（%s）", path, exc)

    cache_db = _cache_target(progress) if cache and (files or blocked_pre) else None
    scan_cache.reset_stats()
    cache_stats: dict[str, int] = {}
    blocked = tuple(str(x) for x in (getattr(ctx, "blocked_dirs", ()) or ())) if ctx is not None else ()
    skip_remote = (frozenset() if all_off_pre else
                   _active_aggregate_device_sources(Path(base_home), target_year, own_db_home=own_db_home))
    snapshot_info: dict[str, Any] = {}
    sessions = _collect(files, year=target_year, tz_name=tz_name, workers=count, progress=progress,
                        cache=str(cache_db) if cache_db is not None else None, cache_stats=cache_stats,
                        ctx=ctx, blocked=blocked, exclude=exclude, cancel_check=cancel_check,
                        skip_device_sources=skip_remote, remote_snapshot=remote_snapshot,
                        remote_snapshot_out=snapshot_info, bypass_cache=bypass_cache)
    snapshot = snapshot_info.get("snapshot")
    if all_off_pre:
        agg_records, agg_complete, agg_wm, agg_failed = [], True, "", False
    else:
        agg_records, agg_complete, agg_wm, agg_failed = _usage_aggregate_records_full(
            Path(base_home), target_year, own_db_home=own_db_home)
        if agg_records:
            device_off = _device_off_pairs(ctx)
            agg_sessions = _usage_sessions_from_records(agg_records, host_sessions=sessions, device_off=device_off)
            for agg_session in agg_sessions:
                if _source_off(str(agg_session.source or ""), disabled_pre, all_off_pre):
                    continue
                if blocked and _session_blocked(agg_session, agg_session.cwd, agg_session.cwd, blocked):
                    agg_session.privacy_blocked = True
                sessions.append(agg_session)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    remote_parts: list[str] = []
    if agg_wm:
        remote_parts.append(f"agg:{agg_wm}")
    snapshot_failed = bool(_snapshot_field(snapshot, "read_failed", False))
    if snapshot is not None:
        snap_wm = str(_snapshot_field(snapshot, "watermark", "") or "")
        if snapshot_failed:
            remote_parts.append(f"rem:{familiar_parser.REMOTE_READ_ERROR}")
        elif snap_wm:
            remote_parts.append(snap_wm if snap_wm.startswith("rem:") else f"rem:{snap_wm}")
    remote_wm = "|".join(remote_parts)
    remote_failed = bool(snapshot_failed or agg_failed)
    coverage_complete = (True if all_off_pre else bool(agg_complete)) and not snapshot_failed
    census = _aggregate(sessions, year=target_year, zone=zone, tz_name=tz_name, language=language,
                        generated_at=iso(moment.timestamp(), zone), files=len(files), bytes_=bytes_total,
                        elapsed_ms=elapsed_ms, empty_note=f"{target_year} 年没有留下任何 AI 对话记录", home=Path(base_home),
                        own_db_pinned=home is not None,
                        ctx=ctx, cache_stats=cache_stats, coverage_complete=coverage_complete,
                        remote_watermark=remote_wm, remote_read_failed=remote_failed)
    discovered_blocked = _discovery_blocked_units(Path(base_home), blocked_pre, disabled_pre, all_off=all_off_pre)
    census["scan"]["skipped_sources"] = (int(census["scan"]["skipped_sources"])
                                         + int(skipped_files)
                                         + len(disabled_pre))
    census["scan"]["blocked_sessions"] = (int(census["scan"]["blocked_sessions"])
                                          + int(blocked_files) + int(discovered_blocked))
    if progress:
        progress(f"扫完：{census['sessions']['total']} 条 Session / {census['tokens']['total']} token / "
                 f"{elapsed_ms} ms（缓存命中 {cache_stats.get('hit', 0)} / 未命中 {cache_stats.get('miss', 0)}）")
    return census


def scan_usage(ctx: Any, *, cancel_check: Callable[[], bool] | None = None) -> dict:
    """只读年度计量。复用扫描器和逐片价目，不创建解析缓存、语料池或报告状态。"""
    validate_context(ctx)
    while True:
        zone, tz_name = _zone(None)
        moment = clock.now_local(zone)
        base_home, env_key = _resolve_scan_inputs(None)
        scope_key = privacy_scope_fingerprint(ctx)
        key = ("usage", str(base_home), env_key, tz_name, int(moment.year), scope_key)
        role, flight = _scan_flight_claim(key)
        if role == "follower":
            _wait_for_flight(flight, cancel_check)
            if flight.retry:
                continue
            if flight.error is not None:
                raise flight.error
            if not _scan_inputs_current(ctx=ctx, scope_key=scope_key, home=None, base_home=base_home,
                                        env_key=env_key, tz=None, tz_name=tz_name,
                                        target_year=int(moment.year), now=None):
                continue
            return _clone_census_data(flight.result)
        if role == "direct":
            result = _scan_usage_body(ctx, base_home, zone, tz_name, moment, cancel_check=cancel_check)
            if privacy_scope_fingerprint(ctx) != scope_key:
                continue
            return result
        try:
            result = _scan_usage_body(ctx, base_home, zone, tz_name, moment, cancel_check=cancel_check)
        except BaseException as exc:
            _scan_flight_finish(key, flight, error=exc, retry=_is_scan_retry(exc))
            raise
        else:
            if _request_cancelled():
                _scan_flight_finish(key, flight, retry=True, result=result)
                return result
            if privacy_scope_fingerprint(ctx) != scope_key:
                _scan_flight_finish(key, flight, retry=True)
                continue
            _scan_flight_finish(key, flight, result=result)
            return result


def scan(*, home: Path | None = None, year: int | None = None, now: datetime | None = None,
         tz: str | None = None, language: str = "zh", workers: int | None = None,
         progress: Callable[[str], None] | None = None,
         # 独立模式（CLI / 评测仓）没有宿主上下文：None = 不设隐私护栏，「不放宽也不收紧」，不是安全默认值
         ctx: Any = None,  # default-ok: 独立模式无宿主上下文，None = 不设护栏而非安全默认值
         cache: bool = True, exclude: dict[str, Any] | None = None,
         cancel_check: Callable[[], bool] | None = None,
         remote_snapshot: Any = None,
         bypass_cache: bool = False) -> dict:
    """扫一遍盘，按契约 §5 聚合出 census JSON（键名逐字照抄，渲染与评测都按键取值）。

    home 默认 `agent_ingest.sources.home()`（尊重 PAM_AGENT_HOME）；now 默认 `base.clock.now_local()`
    （尊重 PAM_TEST_NOW）；tz 默认系统本地时区名；year 默认 now.year。
    `workers` 默认 min(4, cpu_count)；小盘面直接串行（同一条代码路径）。
    `progress` 是可选回调，收中文进度串。
    `ctx` 是 `familiar_context.collect(app)` 的结果（契约 §6.2 的四重护栏入口；None = 独立模式，不设护栏）；
    `cache` 关掉就不碰增量缓存（评测 / 自检要可复现时用）；
    `bypass_cache=True` 跳过旧缓存读取、重新解析并写回最新缓存（force=true 重扫用），默认 False 保持普通扫描行为。
    """
    if ctx is not None:
        # 独立模式显式 ctx=None 照常可跑；非 None 的上下文必须是完整隐私策略，缺字段不进入扫描（fail closed）。
        validate_context(ctx)
    count = int(workers) if workers else min(MAX_WORKERS, os.cpu_count() or 1)
    count = max(1, count)
    bypass = bool(bypass_cache or _BYPASS_SCAN_CACHE.get())
    while True:
        zone, tz_name = _zone(tz)
        moment = now or clock.now_local(zone)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=zone)
        moment = moment.astimezone(zone)
        target_year = int(year or moment.year)
        explicit_now = None if now is None else moment.isoformat()
        base_home, env_key = _resolve_scan_inputs(home)
        scope_key = privacy_scope_fingerprint(ctx)
        key = ("scan", str(base_home), env_key, target_year, tz_name, explicit_now, str(language),
               scope_key, bool(cache), _exclude_key(exclude), bypass)
        role, flight = _scan_flight_claim(key)
        if role == "follower":
            _wait_for_flight(flight, cancel_check)
            if flight.retry:
                continue
            if flight.error is not None:
                raise flight.error
            if not _scan_inputs_current(ctx=ctx, scope_key=scope_key, home=home, base_home=base_home,
                                        env_key=env_key, tz=tz, tz_name=tz_name, target_year=target_year,
                                        now=now, year=year):
                continue
            return _clone_census_data(flight.result)
        if role == "direct":
            result = _scan_body(home=home, base_home=base_home, count=count, target_year=target_year,
                                zone=zone, tz_name=tz_name, language=language, progress=progress, ctx=ctx,
                                exclude=exclude, cache=cache, moment=moment, cancel_check=cancel_check,
                                remote_snapshot=remote_snapshot, bypass_cache=bypass)
            if privacy_scope_fingerprint(ctx) != scope_key:
                continue
            return result
        try:
            result = _scan_body(home=home, base_home=base_home, count=count, target_year=target_year,
                                zone=zone, tz_name=tz_name, language=language, progress=progress, ctx=ctx,
                                exclude=exclude, cache=cache, moment=moment, cancel_check=cancel_check,
                                remote_snapshot=remote_snapshot, bypass_cache=bypass)
        except BaseException as exc:
            _scan_flight_finish(key, flight, error=exc, retry=_is_scan_retry(exc))
            raise
        else:
            if _request_cancelled():
                _scan_flight_finish(key, flight, retry=True, result=result)
                return result
            if privacy_scope_fingerprint(ctx) != scope_key:
                _scan_flight_finish(key, flight, retry=True)
                continue
            _scan_flight_finish(key, flight, result=result)
            return result


def main(argv: list[str] | None = None) -> int:
    """命令行入口：扫盘 → 写 JSON → 打印一段中文摘要（失败也走这里，exit code 见返回）。"""
    parser = argparse.ArgumentParser(prog="python -m pam.annual_report.census",
                                     description="扫本机 Agent 记录，产出年度报告 census JSON")
    parser.add_argument("--home", default=None, help="家目录（默认读 PAM_AGENT_HOME 或 ~）")
    parser.add_argument("--year", type=int, default=None, help="目标年份（默认今年）")
    parser.add_argument("--out", default=None, help="输出 JSON 路径（默认打印到 stdout）")
    parser.add_argument("--tz", default=None, help="时区名，如 Asia/Shanghai（默认系统时区）")
    parser.add_argument("--language", default="zh", help="语言：zh / en（默认 zh）")
    parser.add_argument("--workers", type=int, default=None, help="进程数（默认 min(4, cpu_count)）")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    census = scan(home=Path(args.home) if args.home else None, year=args.year, tz=args.tz,
                  language=args.language, workers=args.workers,
                  progress=lambda text: print(f"[census] {text}", flush=True))
    payload = to_json(census) + "\n"
    if args.out:
        out_path = Path(args.out)
        if out_path.parent and not out_path.parent.exists():
            out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(payload, encoding="utf-8")
        print(f"已写出：{out_path}（{len(payload)} 字节）")
    else:
        print(payload, end="")
    print(_summary(census))
    return 0


def _summary(census: dict) -> str:
    """给人看的一行摘要（数字全来自 census 本身，不另算）。"""
    sessions = census.get("sessions") or {}
    tokens = census.get("tokens") or {}
    cost_block = census.get("cost") or {}
    archetype = census.get("archetype") or {}
    return (f"{census.get('year')} 年 · {census.get('timezone')} · Session {sessions.get('total', 0)}"
            f"（真人 {sessions.get('human', 0)} / 分身 {sessions.get('spawned', 0)}）"
            f" · token {tokens.get('total', 0)} · ${cost_block.get('usd', 0)}"
            f" · {archetype.get('name') or '—'}{' · 空盘' if census.get('empty') else ''}")


if __name__ == "__main__":
    raise SystemExit(main())
