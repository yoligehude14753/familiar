# 记忆来源分级（CORE-ARCH-3）：每条记忆带一个 provenance，读侧按它标「这条是谁给的」，写侧只做轻量边界。
# 三态（和 policies/memory.toml [provenance]、steps/memory_extract.md 的正反规则同一份口径）：
#   user_explicit         他在对话里亲口说的、明说「记住」的、在记忆页亲手改过确认过的长期事实；
#   device_observed       从手机 / 电脑上读到的客观记录（截图、短信、通知、订单、文件、浏览记录），带观测时间戳；
#   transient_third_party 别人给的、只用一次的、还没证实过的：他人的地址与身份、代收点、验证码、别人的行程，以及模型的推断。
# 写侧边界：transient_third_party 不并进 MEMORY.md / USER.md（也就不进画像），落成 demoted 并给一个短到期日——
# 条目留着当线索，检索、记忆页、这一轮都用得到，他确认之后照常升级（memory.claims.confirm 走 memory_review 那条路）。
# 不在这层做内容词表拦截：属于哪一态由抽取那一步按提示词的正反规则给 about，这里只认结构化信号，落库 + 呈现。
# 用法：classify(...) 在写入时定态（memory_source.add_claim 兜底、抽取与 note 两处显式给）；tag(row, day) 在读侧拼标签（memory.claim_line）。
from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from ..base import design
from ..store.db import now

PROVENANCE = ("user_explicit", "device_observed", "transient_third_party")
LONG_TERM = ("user_explicit", "device_observed")  # 进长期记忆的：并进 MEMORY.md / USER.md、进画像
ABOUT_VALUES = ("self", "other", "unsure")
_ABOUT_MAP = {"self": "self", "me": "self", "user": "self", "other": "other", "third_party": "other", "another": "other",
              "unsure": "unsure", "unknown": "unsure"}
# 读侧标签：给模型的协议，中英文实例各一套（和 BASIS_TAG 一样，不跟界面语言之外的东西走）
TAG = {
    "zh": {"user_explicit": "他亲口说", "device_observed": "手机读到", "transient_third_party": "他人/临时未证实"},
    "en": {"user_explicit": "he said", "device_observed": "read on his phone", "transient_third_party": "third party / one-off, unverified"},
}
def pol(key: str, default):
    return design.policy("memory").get(f"provenance.{key}", default)


def normalize_about(about: str | None = None, *, strict: bool = True) -> str | None:
    """严格解析 about：空 → None；认识的别名（me / user / third_party / another / unknown）映射到 ABOUT_VALUES；
    strict=True 时认不出的值抛 ValueError——服务 / 工具边界要拒绝（memory.note 返回 bad_about），不能静默降级成
    None 再被算成 user_explicit；纯规范化老调用方传 strict=False 保留「空 / 认不出 → None」。"""
    a = str(about).strip().lower() if about is not None else ""
    if not a:
        return None
    mapped = _ABOUT_MAP.get(a)
    if mapped not in ABOUT_VALUES:
        if not strict:
            return None
        raise ValueError(f"about 只能是 {' / '.join(ABOUT_VALUES)}（收到 {about!r}）")
    return mapped


def normalize_claim_fields(about: str | None = None, topic: str | None = None, *, strict_about: bool = False) -> tuple[str | None, str | None]:
    """共享的 claim 输入规范化（memory.note、consolidate、memory_source.add_claim 同一套规则）：
    about 去空白、小写并映射到 ABOUT_VALUES（空 / 认不出 → None；服务 / 工具边界传 strict_about=True 拒绝认不出的值）；
    topic 做 NFKC、去首尾空白、折叠空白（空 → None）。
    不在这里做内容拦截或隐私判定——规则只负责同一份字段口径，provenance.classify 仍按 about 定性。"""
    a = normalize_about(about, strict=strict_about)
    t = unicodedata.normalize("NFKC", str(topic)) if topic is not None else ""
    t = re.sub(r"\s+", " ", t).strip() or None
    return a, t


def observed(origin: str | None) -> bool:
    """材料（不是他说的话）：这类来源记的是读到的客观记录。"""
    from . import memory_infer as infer

    return not infer.is_intent(origin)


def classify(*, origin: str | None, basis: str | None = None, explicit: int | bool = 0, hypothesis: int | bool = 0,
             about: str | None = None, observed_at: float | None = None) -> str:
    """一条记忆属于哪一态（优先级从上到下，命中就停）：
    ① 他明说记住 / 在记忆页确认过 → user_explicit；
    ② 抽取那一步标了 about=other（别人的住处、身份、联系方式、行程，别人发来的一次性东西）→ transient_third_party；
    ③ 材料来源（device / screen / image / message / sms / 文件、浏览、别的工具）→ device_observed；
    ④ 只是模型的推断（hypothesis，或依据只有模型自己的说法）→ transient_third_party；
    ⑤ 其余（他聊天里说的）→ user_explicit。
    没有内容词表：认的是来源、明说与否、以及抽取那一步给的 about。

    `origin` 必填、没有默认值：来源决定这条记忆进不进长期记忆（LONG_TERM），是写侧的基本事实。
    以前它默认 None，等于「没写就按他聊天里说的（user_explicit，进 MEMORY.md / 画像）」——静默落档，
    调用方漏传时看不出来。来源确实不知道就显式传 None（= 按聊天自述算），别说成没传。"""
    about = normalize_about(about, strict=False)
    if explicit:
        return "user_explicit"
    if about == "other":
        return "transient_third_party"
    if observed(origin) or str(basis or "") in ("tool", "external"):
        return "device_observed"
    if hypothesis or str(basis or "") == "model":
        return "transient_third_party"
    return "user_explicit"


def tag(row: dict, day: str = "", lang: str = "zh") -> str:
    """读侧一行的来源标签：（他亲口说 / 手机读到 2026-11-09 / 他人临时未证实）。
    没记过 provenance 的老行返回空串——不猜胜过说错（和 _basis_tag 的取舍一致）。"""
    p = row.get("provenance")
    if p not in PROVENANCE:
        return ""
    words = TAG["en" if lang == "en" else "zh"]
    body = words[p] + (f" {day}" if p == "device_observed" and day else "")
    return f"[{body}]" if lang == "en" else f"〔{body}〕"


def day_of(row: dict, tz, fmt: str = "%Y-%m-%d") -> str:
    """这条的观测日（设备读到的用材料上的日期，不是读到它的那天）；没有时间戳返回空串。"""
    ts = row.get("observed_at") or row.get("first_seen") or row.get("created_at")
    return datetime.fromtimestamp(float(ts), tz).strftime(fmt) if ts else ""


def settle(prov: str, status: str, until: float | None, *, now_ts: float | None = None) -> tuple[str, float | None]:
    """写侧边界（轻量，不是拦写）：他人 / 一次性 / 只是推断的那一态不进长期记忆——状态落到 demoted（条目留在库里、
    检索和记忆页照常看得到），并给一个短到期日（没给过或给的更远都收到 provenance.transient_days）。
    别的态原样返回；已经在终态 / 被取代的不动。"""
    if prov not in PROVENANCE or prov in LONG_TERM:
        return status, until
    if status in ("superseded", "dropped", "retracted", "forgotten", "rejected", "expired"):
        return status, until
    t = now() if now_ts is None else float(now_ts)
    cap = t + float(pol("transient_days", 3)) * 86400
    return "demoted", min(float(until), cap) if until else cap
