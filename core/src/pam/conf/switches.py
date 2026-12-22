# 后台功能总开关（docs/design/hotcfg.md）：policies/features.toml 每个后台功能一个键（默认 true），这里登记每个键管哪些作业、工作段、常驻循环。
# 关掉 = 这个功能什么都不做：调度器不认领它的作业（到点的顺延到下一次，不补跑）、loop 不开它的圈、事件来了不起活；
# 正在跑的那一份在下一步之前停下——开工时 scope(功能) 记在 contextvar 里，后台让路口（background.step_yield / model_call）和每次模型调用（llm.chat）
# 都问 check()，关了抛 SwitchedOff（是 Yielded：一路穿过「某一步出错不挡整条」的 except Exception，到作业入口才接住，记「没事可做」）。
# 新的后台功能必须在 FEATURES 登记、在 features.toml 加键；tests/test_switches.py 扫描内置作业、预设目标工作段和 gateway 常驻循环，漏登记就失败。
# 用法：switches.on("history")；with switches.scope("feed"): ...；switches.job_feature(job_id, kind, created_by)；switches.listing()
from __future__ import annotations

import contextlib
import contextvars
from dataclasses import dataclass
from typing import Iterator

from ..base import design

DOMAIN = "features"
CURRENT: contextvars.ContextVar[str | None] = contextvars.ContextVar("pam_feature", default=None)


class Yielded(BaseException):
    """后台让路了：用户的回合在跑，这次调用不做（不在原地等的调用方收到它，留到下一次）。
    不是 Exception：一路穿过「某一步出错不挡整条」的 except Exception，到作业入口才接住。"""


class SwitchedOff(Yielded):
    """当前在跑的后台功能被总开关关了：作业入口接住，这一份不再往下做。"""

    def __init__(self, feature: str):
        super().__init__(feature)
        self.feature = feature


@dataclass(frozen=True)
class Feature:
    id: str
    name: str  # 开发者选项里显示的名字
    jobs: tuple[str, ...] = ()  # 内置作业 job_id；以 "-" 结尾按前缀（heartbeat-feed- 管早中晚三期）
    segments: tuple[str, ...] = ()  # 系统预设目标的工作段："预设:段名"
    runners: tuple[str, ...] = ()  # gateway.serve 里常驻的后台循环（变量名）
    origins: tuple[str, ...] = ()  # Familiar 自己接过来的目标（goals.loop_cfg.origin）
    entries: str = ""  # 别的入口（事件触发、RPC），写给维护的人看


FEATURES: tuple[Feature, ...] = (
    Feature("proactive", "主动消息", jobs=("heartbeat-proactive",),
            entries="proactive_triggers（来了新消息、到点的判断）、proactive_work（主动产出工单）、proactive_exits；都经 proactive_settings.enabled()"),
    Feature("patrol", "巡检（留意清单）", jobs=("heartbeat-check",)),
    Feature("im_patrol", "巡检里过消息、补漏提示", entries="im_patrol.ImPatrol.on()：patrol / on_event / notes"),
    Feature("im_read", "手机定时读聊天 App 未读", entries="RPC im_patrol.plan 回 enabled=false"),
    Feature("history", "跟上你在做的事（读 AI 工具会话、记项目、拉成目标）", segments=("projects:agent_sessions",), origins=("agent_history",),
            entries="history_loop.refill（候选补开成目标）"),
    Feature("work_graph", "事情归到更大的事下面（按项目归类）",
            entries="history_loop._one_project 顺带问的那一项（work_graph.ask_dir）、读会话那一段没会话可读时归一小批（work_graph.belong_step）；"
                    "关着时读出来也是空（work_graph.under / groups / round_lines）。挂在 history 的工作段里：history 关着也不归类"),
    Feature("goal_loops", "目标的 loop", entries="loops.tick：用户目标的圈"),
    Feature("tracking", "Familiar 自己建的跟进任务", entries="tasks：kind=agent 且 created_by=assistant 的任务"),
    Feature("goals_bookkeeping", "目标记账", jobs=("heartbeat-goals-bookkeeping",)),
    Feature("ingest", "各采集（收观察入库）", entries="ingest.put_observations（sources.publish、本机采集、导入以外的端上上报）"),
    Feature("agent_ingest", "读其他 AI 助手的会话", runners=("agent_ingest",),
            entries="AgentIngest.switched_on()：本机读盘、POST /v1/ingest/agent_hook 回调、别的电脑推来的（agents.ingest.plan/diff/push）；ingest 关着也停"),
    Feature("ingest_summarize", "摘要（观察整理成记忆条目）", jobs=("heartbeat-ingest-summarize",), entries="ingest.summarize.Summarizer.run_now（来了新观察去抖后）"),
    Feature("read_images", "读图", segments=("portrait:images",), entries="ingest.observations_to_items 跳过图片来源"),
    Feature("media_text", "录音和视频转成文字", jobs=("heartbeat-media-text",),
            entries="POST /v1/ingest/media 关着时不收（ingest/media_text.save）；作业每转一小段问一次 switches.on"),
    Feature("ingest_ttl", "观察到期清理", jobs=("heartbeat-ingest-ttl",)),
    Feature("memory", "记忆整理", jobs=("heartbeat-memory",), entries="memory.consolidate（导入后、安静时刻顺带的那次；trigger=manual 的 CLI 不管）"),
    Feature("memory_review", "画像复核", jobs=("heartbeat-memory-review",), segments=("portrait:review",)),
    Feature("memory_portrait", "记忆画像（我了解的你）", jobs=("heartbeat-memory-portrait",)),
    Feature("relationships", "人物关系页", jobs=("heartbeat-relationships",)),
    Feature("people_graph", "人多时的整理（按人计数、归圈子、认同一个人、存量重写）",
            entries="relationships.run 定时那一次跑完顺带调的 people_graph.idle_step（数来往、把现有的页重写一小批）、写手输入里的「程序查到的」"
                    "（people_graph.facts_text）、写手拿不准是不是同一个人时记的确认（people_graph.ask）；关着时名单没有计数（people_graph.stats 是空）。"
                    "挂在 heartbeat-relationships 这个作业里：relationships 关着也不做。他自己点的合并 / 拆开不受这个开关管"),
    Feature("alignment", "夜间复盘", jobs=("heartbeat-alignment",)),
    Feature("studying", "夜间学习", jobs=("heartbeat-studying",)),
    Feature("skill_audit", "技能每日检查", jobs=("heartbeat-skill-audit",)),
    Feature("diary", "日记", jobs=("heartbeat-diary",)),
    Feature("quiet_moment", "安静时刻整理", jobs=("heartbeat-quiet",)),
    Feature("feed", "动态", jobs=("heartbeat-feed-",)),
    Feature("ideas", "点子", jobs=("heartbeat-ideas",)),
    Feature("trash_purge", "回收站到期清理", jobs=("heartbeat-trash-purge",)),
    Feature("self_update", "Familiar 更新检查", jobs=("heartbeat-self-update",), entries="RPC update.core.check / apply 是用户当场点的，不归这里"),
    Feature("source_health", "来源自愈", runners=("health_loop",)),
    Feature("voice_server", "服务器语音识别",
            entries="voice/stream_asr.StreamASR.enabled()：请求路径上的闸门（voice.dictation.start、每块音频、hello_ok.voice.server），和 voice.toml [server] enabled 同时为真才收"),
)
BY_ID = {f.id: f for f in FEATURES}

# gateway.serve 里不算「后台功能」的常驻循环：基础设施，关了 Core 就不正常，不给总开关（tests/test_switches.py 按这张表放行）
INFRA_RUNNERS = {
    "sched": "调度器本身（各作业按上面的开关过滤）",
    "db_maint_loop": "库文件归还空闲页",
    "db_checkpoint_loop": "后台 WAL 检查点",
    "disk_watch": "磁盘水位",
    "soul_loop": "形象状态的计时",
    "policy_watch": "覆盖文件变了通知客户端",
    "loop_mon": "事件循环卡顿探针",
    "share_link": "共享算力连通道（模块 compute_share 管，是连接不是后台的活）",
    "lease_watch": "运行环境租约的心跳巡检（把连续两次没报的环境从登记里拿掉并发 lease.lost 事件，不改任务状态；收进程要另开 runtime.toml 的 lease.reap）",
    "mcp_catalog_sync": "服务页「可用」里推荐清单的刷新（启动后一次、之后 12 小时一次，随包带的基础清单离线也有；没配来源就什么都不做，不属于要用户开关的后台功能）",
    "deps_retry": "这台电脑上的 Familiar 依赖没装上时联网补装、闲了重启切过去（关了就一直停在上一版依赖）",
}


def on(fid: str) -> bool:
    """这个后台功能开着没有（policies/features.toml，叠覆盖文件，每次现读）。没登记的 id 当开着。"""
    return bool(design.policy(DOMAIN).get(fid, True))


def off(fid: str | None) -> bool:
    return bool(fid) and not on(fid)  # type: ignore[arg-type]


def job_feature(job_id: str, kind: str = "", created_by: str | None = None) -> str | None:
    """内置作业 / 任务归哪个后台功能；用户自己建的定时任务和提醒不归任何开关（None）。"""
    if kind == "agent":
        return "tracking" if created_by == "assistant" else None
    for f in FEATURES:
        for j in f.jobs:
            if job_id == j or (j.endswith("-") and job_id.startswith(j)):
                return f.id
    return None


def segment_feature(preset: str, name: str) -> str | None:
    key = f"{preset}:{name}"
    return next((f.id for f in FEATURES if key in f.segments), None)


def origin_feature(origin: str) -> str | None:
    return next((f.id for f in FEATURES if origin in f.origins), None)


def goal_feature(goal: dict, origin: str | None) -> str | None:
    """loop 的一圈归哪个开关：系统预设目标按工作段（None，段里各自看）；Familiar 接过来的按来源；其余是用户目标的 loop。"""
    if (goal.get("source") or "user_goal") == "system":
        return None
    if origin:
        return origin_feature(origin) or "goal_loops"
    return "goal_loops"


@contextlib.contextmanager
def scope(fid: str | None) -> Iterator[None]:
    """这一段代码在替哪个后台功能干活（None = 不归任何开关，比如用户的回合）；里面起的子任务跟着继承。"""
    tok = CURRENT.set(fid)
    try:
        yield
    finally:
        CURRENT.reset(tok)


def check() -> None:
    """后台的活每一步之前问：当前功能被关了就抛 SwitchedOff。"""
    fid = CURRENT.get()
    if fid and not on(fid):
        raise SwitchedOff(fid)


def current_off() -> str | None:
    fid = CURRENT.get()
    return fid if fid and not on(fid) else None


def listing() -> list[dict]:
    """开发者选项 / RPC config.overrides：每个开关现在开没开、是不是被覆盖文件改过。"""
    pol = design.policy(DOMAIN)
    over = _override_keys()
    return [{"id": f.id, "name": f.name, "enabled": bool(pol.get(f.id, True)), "overridden": f.id in over} for f in FEATURES]


def _override_keys() -> set[str]:
    import tomllib

    dd = design.design_dir()
    p = dd / "policies" / f"{DOMAIN}.toml" if dd else None
    if p is None or not p.is_file():
        return set()
    try:
        return set(tomllib.loads(p.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return set()
