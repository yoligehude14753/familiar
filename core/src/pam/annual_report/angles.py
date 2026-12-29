# P5 收官海报的视角层 v5.0（CONTRACT v4.2 §3.1 / §6.2）：按用户行为特征**确定性**匹配 1 套视觉皮肤，
# 再写 3 句带依据的短评 + 1 个专属年度称号（card_badge）+ 1 句他自己的原话（golden_quote）。
# 口径：
#   - `match()` 纯代码判定，判据取 `badges.evaluate(census)`（B-badges 维护的同一份口径）；
#     那个模块没落地 / 回包不合形时，用本文件的最小自算兜底（阈值照 §4 的表，只算分流要用的 8 项）。
#     顺序按 16 位真实画像校准过（不是 §7 字面的 hype 优先）：roast(高强度派活) → hype → diagnosis →
#     roast(其余触发) → magazine；理由与两轮校准的实测分布写在 `match()` 的 docstring 里。
#   - `skin` **只控视觉皮肤，绝不上屏**：四套皮肤名（及其旧的中文叫法）不许当标题、不许进任何一句文案；
#     皮肤只决定三句短评的语气外壳与三条事实轴的先后顺序。
#   - `card_badge` 是**这个人专属**的 6–12 字年度称号：数字与行为全部取自 census（census 里取不到的项
#     一个字都不编），拿不到数字就退到本皮肤那一档不带数字的备用称号；不许是四套皮肤名，也不许是通用词。
#   - `golden_quote` 必须是他**自己的原话**：从 `prompt_pool` / `user_texts` / 凌晨那句里逐字截取，
#     ≤40 字。池子里**没有**够用的原话时（16 份实测里 10 份是这样：池子只剩系统提示词 / 工具回显 /
#     被清洗掉），改用**他自己数据里的事实句**兜底（`activity.latest_night` / `busiest_day` 这类），
#     并在 `golden_quote_source` 上标 `fact`——渲染层据此换引号样式，事实句绝不许装成他说的话；
#     连一格事实都没有（空盘）才留空串，渲染层据此整块隐藏（不留空壳）。
#   - `insights` 恰好 3 条，每条带 `evidence`（census 点号路径，且落在 `narrative.evidence_index` 白名单内），
#     三条不许雷同；模型中有一句不合格就只换那一句，不做局部修补。
#   - Familiar 画像（`FamiliarContext`，§6.2）是**软依赖**：懒 import + 调用方注入（`context=`），
#     传 None / 模块不在 / 取数异常时退化成纯 census 口径，绝不抛；`portrait` 里的原始敏感内容不许上屏
#     （先过 `context.scrub()`，再过隐私清洗，再做敏感键过滤，最后才允许进句子）。
#   - 画面外的话一律不写：禁用词（§3.2）、JSON 键名、油腻鸡汤、用户没提供过的项目与数字，命中即作废。
from __future__ import annotations

import json
import logging
import math
import re
from typing import Any, Callable

from .census import UNNAMED_PROJECT_LABEL
from .persona_v3 import fullwidth_len
from .privacy import MACHINE_TOKEN
from .semantics import BROKEN_PATH, normalize_report_copy, report_metric_error
from . import billing
from .narrative import (
    _join_busiest_date as _month_day_label,
    _mask_verbatim_quote_spans as _mask_verbatim_quotes,
    _theme_verified_texts as _theme_verified_spans,
    _verbatim_quotes as _census_verbatim_quotes,
    bill_claim_ok as _bill_claim_ok,
    evidence_index as _narrative_evidence_index,
    fact_claim_reason as _fact_claim_reason,
    language_allow_terms as _language_allow_terms,
    _project_count_claims as _project_counts_in_text,
    project_count_claim_ok as _project_count_claim_ok,
    _row_mentions,
)
from . import llm, localization
from .types import PROJECT_IDENTITY_SCHEMA, census_language, human_tokens, human_usd, pct, to_json

log = logging.getLogger("pam.annual_report.angles")

# 四套视觉皮肤（顺序即 `match()` 的判定顺序，别调整：渲染与评测按这个顺序列皮肤）
SKINS: tuple[str, ...] = ("diagnosis", "roast", "hype", "magazine")
DEFAULT_SKIN = "magazine"

# 别名：`ANGLES` / `DEFAULT_ANGLE` 与 `SKINS` / `DEFAULT_SKIN` 指向同一对象；rpc 的视角顺序与单测按这两个名字读取
ANGLES = SKINS
DEFAULT_ANGLE = DEFAULT_SKIN

# 后台 Session 占比过这条线 = 「活主要丢给子 Agent 干」，判 roast 而不是 hype（见 match() 的顺序）
HOT_DELEGATION_RATIO = 0.50

# hype 的投入门槛（v4.2 校准）。原来直接卡 `big_spender` **高档**（§4：≥10B token 或原始成本 ≥$10,000），
# 在 16 人真实盘面（tokens_total 1e9–2e12、cache_hit_ratio 0.5–0.99、subagent_ratio 0–0.95）里
# 过了那条线的又几乎全被前面两条分支先吃掉（占比 ≥0.50 → roast；凌晨有 03:00–05:30 记录 → diagnosis），
# 于是 hype 实测 0/16、magazine 9/16 成了兜底大坑。改成「中高档投入 + 一条效率/密度的高档证据」：
# 门槛落在 16 人量级的中位偏下，可达但不轻易命中（实测分布见 test_angles_fields.py 的 16 组盘面）。
HYPE_SPEND_FLOOR = 3e9        # 全年 token ≥30 亿
HYPE_COST_FLOOR = 9_000.0     # 或原始成本（未打折）≥$9,000（与上面那条同一量级：$3/1M 混合价下 3e9 token ≈ $9,000）
# 金句来源：`user` = 逐字引自他自己的原话池；`fact` = 池子里没有合格原话，用他数据里的事实句兜底；
# 空串 = 连事实都没有（空盘），渲染层整块隐藏。
QUOTE_SOURCE_USER = "user"
QUOTE_SOURCE_FACT = "fact"
GOLDEN_QUOTE_SOURCES: tuple[str, ...] = (QUOTE_SOURCE_USER, QUOTE_SOURCE_FACT)

INSIGHT_COUNT = 3          # 每屏固定 3 句（§3.1）
INSIGHT_CAP = 60           # 单句上限（人话短句，超过就是模型在堆字）
BADGE_MIN = 6              # 称号下限（§3.1：6–12 字）
BADGE_MAX = 12             # 称号上限
QUOTE_MIN = 3              # 金句下限（§3.1 只卡上限 40；下限压到 3 字，否则「又崩了」「跑通了」这类真实短原话会被整句丢掉，卡面引语位长期空着）
QUOTE_MAX = 40             # 金句上限（§3.1）
POOL_MAX = 200             # 原话池最多取多少条来挑金句（census 侧本身已限 200）
# P6 岁末来信（v3）：放开长度限制，中文去空白硬上限 1800 字、英文 ≤600 words；
# 段间空行由 _clean_letter 归一为 \n\n，1–14 小段完整保留（至少 30 中文字 / 15 英文词）。
LETTER_MAX_ZH = 1800
LETTER_MAX_EN_WORDS = 600
LETTER_MIN_ZH = 30
LETTER_MIN_EN_WORDS = 15
LETTER_MAX_PARAGRAPHS = 14
# 卡面开头摘录（letter_preview）：从长信开头自然截取 2–4 短行，中文 ≤72 字 / 英文 ≤28 词。
LETTER_PREVIEW_MIN_LINES = 2
LETTER_PREVIEW_MAX_LINES = 4
# 405px 卡片等比缩放。信纸正文宽 281px、字号 16px，给标点避头尾和英文换词留余量。
LETTER_PREVIEW_LINE_WIDTH = 16
LETTER_PREVIEW_MAX_ZH = 72
LETTER_PREVIEW_MAX_EN_WORDS = 28
LETTER_SALUTATION = {"zh": "见字好，", "en": "Dear you,"}
LETTER_QUOTE_LIMIT = 16    # 送给模型的真实原话最多 16 条（契约 16–20）
PAGES_QUOTE_LIMIT = 8      # 前四页上下文里补充的高质量真实原话最多 8 条
PROMPT_FILE = "steps/annual_report_angles"
DEFAULT_ASSISTANT_NAME = "mili"  # 离线 / 测试 / 还没起名时的小助手称呼

# 2–4 字无实义废词（按去掉标点空白后的形式比对）：只当空气跳过，不喂给 P5 来信。
_LOW_VALUE_QUOTES = frozenset({
    "测试", "继续", "没有", "更新了", "好了", "好了继续", "好的", "嗯", "哦", "行",
    "谢谢", "收到", "明白", "可以", "在吗", "你好", "开始", "完成", "试试", "算了",
})
_QUOTE_COMPACT_RE = re.compile(r"[\s，,。.！!？?、；;：:~～\"'“”‘’「」『』]+")

# 英文产物（census.language == "en"）的字数上限：中文按「字」卡，英文按字符卡。
# 这些只在英文分支生效，中文的 INSIGHT_CAP / BADGE_MIN / BADGE_MAX / QUOTE_MAX 一个字不改。
INSIGHT_CAP_EN = 180
BADGE_MIN_EN = 8
BADGE_MAX_EN = 48
QUOTE_MAX_EN = 140
# 英文称号的通用词（与中文 GENERIC_BADGES 同一个口径：套在谁身上都行的不算专属）
GENERIC_BADGES_EN: tuple[str, ...] = (
    "the year in review", "the year in record", "ai user", "power user", "record keeper",
    "the person of the year", "annual report",
)

# §3.2 的禁用词黑名单 + §3.1 明令不许当称号的旧叫法：任何展示字段命中即作废
BANNED: tuple[str, ...] = (
    "AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式",
    "含估算来源", "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour",
    "某个凌晨的一次求助", "某个凌晨的一次", "Project A",
    "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单", "会话",
)  # annual-words: ignore 过滤表本体：§3.2 的黑名单必须整份列举，只用于拦文案、不上屏

# 四套皮肤的名字与它们旧的中文叫法：`card_badge` / 任何一句文案都不许出现（skin 只控视觉，不上屏）
SKIN_WORDS: tuple[str, ...] = (
    "diagnosis", "roast", "hype", "magazine",
    "确诊", "锐评", "夸夸", "损友", "病历", "人物志",
    # 「侧写」单独两字**不算**皮肤词：契约 §3.1 规定的默认副标题就是「你的 2026 AI 年度侧写」，
    # 把「侧写」写进黑名单会让副标题自己过不了本模块的闸（F10 实测就是这个自相矛盾）。
    # 真正要禁的是那张旧卡片的完整名字，它已经在 BANNED 里（《人物》侧写）。
)

# 通用词：能套在任何人身上的称号不算「这个人专属」（§3.1）
GENERIC_BADGES: tuple[str, ...] = (
    "年度人物", "年度报告", "年度总结", "年度用户", "AI 用户", "资深用户", "重度用户",
    "你这个人", "这一年", "记录者",
)

# 油腻鸡汤与网络烂梗：金句里出现就不叫金句了
GUSHING: tuple[str, ...] = (
    "感谢不平凡的你", "致敬努力的自己", "未来的你会感谢", "继续发光", "活成自己喜欢的样子",
    "感谢现在的你", "你值得拥有", "闪闪发光", "yyds", "绝绝子", "栓Q", "遥遥领先",
    "破防", "情绪价值", "向上的力量",
)

# 键名形状：`tokens.cache_hit_ratio` 这种点号路径，或 `cache_hit_ratio` 这种 snake_case，都不许进文案
_KEY_NAME = re.compile(
    r"(?<![A-Za-z0-9_])(?:tokens|cost|sessions|scan|activity|projects|models|agents|keywords"
    r"|archetype|badges|privacy|angles?|insights|golden_quote|verdict_title|card_badge|subtitle|skin)\.[A-Za-z0-9_.]+"
    r"|[a-z][a-z0-9]*(?:_[a-z0-9]+)+"
    rf"|(?ai:{MACHINE_TOKEN.pattern})"
)

# ---------------------------------------------------------------- 洞察句的文案闸（v5 收口）
# 三条判据都写在能看见的地方，都能单独解释、单独测（落点见 `_insight` / `_space_units` / `_copy_reason`）：
#   ① 起句不许是口头禅；② 数字与单位 / 名词之间要有一格空格；③ 句末不许夸张收尾。
# ① 与 ③ 命中 = **整句换掉**（换成同槽位的确定性句），不做删词 / 拼接式修补：删掉「算你会过」再拼回去的
# 句子既不是他说的话、也不是我们的模板，最难解释，下一轮也最容易再漏。② 是排版归一而不是判据：
# 只加空格、不改字、不动数字，所以幂等，改完照旧要过数字对账。
#
# 为什么是这几个起句词：它们是模型写「人话」时最常拿来开头的语气铺垫，落在一条要发朋友圈的短句上，
# 读者记住的是口气，不是他这一年干了什么。`算你会过` 本身是我们账目那句外壳的**收尾**（见 _FRAME），
# 外壳是我们的；模型把它挪到句首（`算你会过：$76,092 账单…`）就是在替我们说话，所以这里按起句拦。
VERBAL_OPENERS: tuple[str, ...] = (
    "算你会过", "说白了", "讲真", "说真的", "不是我说", "说句实话", "老实说", "老实讲",
    "讲道理", "有一说一", "不得不说", "懂的都懂", "按理说", "怎么说呢",
)
# 为什么是这几个收尾词：它们都是纯情绪感叹词，挂在句末就把一条事实句变成一句吆喝；四套皮肤的语气体例
# （主诉 / 锐评 / 战报 / 杂志）靠的是**事实的排法**，不是感叹词。判据只看最后一个短句的结尾
# （见 `_copy_reason` 的 `_tail_clause`），句中被复述的原话不受影响。
HYPE_CLOSERS: tuple[str, ...] = (
    "离谱", "绝了", "顶不住", "扛不住", "绷不住", "笑死", "上头", "炸裂", "封神", "麻了",
)

# 数字贴边：数字 / % / K·M·B 后面紧跟一个汉字（`$76,092账单` / `91.8%的缓存` / `2,358场`）。
# 中文排版里这一格空格决定「票据感」还是「糊成一团」，所以它是一条**归一**规则，不是拦句规则。
_UNIT_GAP_CJK = re.compile(r"(?<=[0-9%KMB])(?=[\u3400-\u4dbf\u4e00-\u9fff])")
# 卡上会印的英文单位（token / Session）同样要空格：`12token` → `12 token`。只认这张闭表，
# 不去猜别的英文词——`GPT5pro` 这类名字不许被我们的排版规则拆开。
_UNIT_GAP_EN = re.compile(r"(?<=[0-9])(?=(?:tokens?|sessions?)\b)")
_SPACE_RUN = re.compile(r"[ ]{2,}")
# 断句：句末判据只看最后一个短句（`…，省得离谱` 里的 `省得离谱`）
_CLAUSE_END = re.compile(r"[，。；：！？…—,;:!?]+")
# 句末可能挂的语气助词：剥掉再判，`离谱啊` 与 `离谱` 是同一件事
_TAIL_PARTICLES = ("了", "啊", "吧", "呢", "嘛", "呀", "哦", "哈")

# 数字形状：$1,234.56 / 99.6% / 2.45B / 101 / 2026-12-10 里的三段数字都吃得下（与叙事层同一套正则）
_NUM_RE = re.compile(r"\$?\d+(?:,\d{3})*(?:\.\d+)?(?:[ ]*(?:%|[KMB]))?")
_SCALAR_RE = re.compile(r"^(-?\d+(?:\.\d+)?)(%|[KMB])?$")

# 绝对路径 / Key / 卡号 / 邮箱：原话与画像标签里出现就整条丢掉，绝不带上屏
_SECRET_RE = re.compile(
    r"(?:/Users/[\w.\-]+|/home/[\w.\-]+|[A-Za-z]:\\\\?[\w.\\\-]+)"
    r"|(?:sk-[A-Za-z0-9\-_]{8,}|ghp_[A-Za-z0-9]{8,}|AKIA[0-9A-Z]{8,})"
    r"|(?:\b\d{16,19}\b)"
    r"|(?:[\w.+\-]+@[\w\-]+\.[\w.\-]+)"
)

# 岁末短来信（letter）的护栏：
#   - 脱敏占位 / 省略号：`…`、`...`、`[已隐去]` 等不许进信；
#   - 无熬夜记录时的熬夜词（中文 + 英文）；
#   - markdown 标题 / 列表 / 代码围栏（信里不许有标题、清单、markdown）。
_LETTER_ELLIPSIS_RE = re.compile(r"…|\.{3,}")
_LETTER_REDACTION_RE = re.compile(
    r"\[(?:已隐去|已脱敏|已遮蔽|已隐藏|已省略|省略|redacted|masked|hidden|omitted)\]",
    re.I,
)
_LETTER_BILL_CAVEAT = re.compile(
    r"(?:只|仅)(?:有)?上报(?:了)?(?:一)?部分|(?:只|仅)(?:有)?(?:一)?部分(?:分项)?上报"
    r"|部分(?:分项|用量|费用|数据|记录)?(?:尚|仍)?未(?:完整)?上报|账单(?:并)?不完整|未完整上报"
    r"|账单(?:只|仅)(?:含|包括|记录了?|覆盖了?)(?:一)?部分"
)
_LETTER_AGENT = re.compile(r"(?<![a-z0-9_])agents?(?![a-z0-9_])", re.I)
_LETTER_PAIRS = {"(": ")", "（": "）", "[": "]", "【": "】", "{": "}", "《": "》",
                 "“": "”", "「": "」", "『": "』", "‘": "’"}


def _broken_fragment(text: str) -> bool:
    """清洗可能只删掉一侧括号。整条舍弃，不能补字改写用户原话。"""
    if BROKEN_PATH.search(text):
        return True
    pending = []
    for i, ch in enumerate(text):
        if ch == '"' and (not pending or pending[-1] != ch):
            pending.append(ch)
        elif ch in _LETTER_PAIRS:
            pending.append(_LETTER_PAIRS[ch])
        elif ch == "’" and i and text[i - 1].isascii() and text[i - 1].isalpha():
            if not pending or pending[-1] != ch or text[i + 1:i + 2].isalpha():
                continue  # 英文缩写和所有格
            pending.pop()
        elif ch == '"' or ch in _LETTER_PAIRS.values():
            if not pending or pending.pop() != ch:
                return True
    return bool(pending)


def _letter_source_ok(text: str) -> bool:
    return (bool(text.strip()) and not MACHINE_TOKEN.search(text)
            and not _broken_fragment(text) and not _LETTER_BILL_CAVEAT.search(text))


_LETTER_NIGHT_WORDS_ZH: tuple[str, ...] = ("熬夜", "凌晨", "深夜", "通宵", "半夜", "夜间")
_LETTER_NIGHT_RE_EN = re.compile(
    r"(?i)\b(?:late[\s-]?night|3\s*a\.?m\.?|midnight|overnight|after\s+midnight)\b"
)
_LETTER_CLAUSE_SPLIT_RE = re.compile(r"[。！？；，、,!?;:\n]")
_ZH_NIGHT_NEGATION_RE = re.compile(
    r"(?:没有|没|无|未|不曾|从未|从不|不再|不|零|几乎没有|很少|极少|少有)"
    r"(?:怎么|有|曾|再|在|到|要|会|用|需要|必要|留下|记录|出现|经历|发现|见到|见|"
    r"任何|什么|的|太|去)*\s*$"
)
_EN_NIGHT_NEG_DET_RE = re.compile(
    r"(?i)\b(?:no|zero|without(?:\s+any)?|not\s+(?:a\s+single|any|one))\b"
    r"(?:\s+(?:logged|recorded|real|true|actual|single|any)){0,2}\s*$"
)
_EN_NIGHT_ABSENCE_TAIL_RE = re.compile(
    r"(?i)^(?:\s+(?:sessions?|records?|activity|work|chats?|hours?|logs?|entries?|runs?|days?)){0,2}"
    r"(?:\s+(?:were|was|are|is)?\s*(?:logged|recorded|found|detected|present|noted|on\s+record|at\s+all|ever|this\s+year|in\s+\d{4}))*"
    r"\s*(?:$|[.,!?;:)—\-])"
)
_EN_NIGHT_NEG_VERB_RE = re.compile(
    r"(?i)\b(?:never|rarely|seldom|hardly(?:\s+ever)?|"
    r"(?:did|do|does|have|has|had|was|were|would|could)(?:n't|\s+not))\b"
    r"(?:\s+(?:ever|really|actually))?"
    r"\s+(?:had|have|logged|log|recorded|record|worked|work|coded|code|chatted|chat|"
    r"stayed\s+up|stay\s+up|been\s+up|been\s+active|kept|keep)"
    r"(?:\s+(?:any|a|at|in|during|until|past|to|after|for|working|coding)){0,2}\s*$"
)
_EN_NIGHT_ZERO_RE = re.compile(
    r"(?i)^\s*(?:sessions?|records?|activity|hours?|share|ratio)?\s*"
    r"(?:is|was|were|at|=|:)?\s*0(?:\.0+)?\s*(?:[%％]|sessions?|records?)"
)
_ZH_NIGHT_RE = re.compile("|".join(re.escape(word) for word in _LETTER_NIGHT_WORDS_ZH))
_ZH_NIGHT_ZERO_RE = re.compile(
    r"^\s*(?:的)?(?:占比|比例|份额|百分比|share|ratio)?\s*"
    r"(?:为|是|达到|有|占|=|:|：)?\s*0(?:\.0+)?\s*[%％]"
)


def _letter_night_claim_present(text: Any) -> bool:
    """是否出现未被否定的夜间 / 熬夜说法；明确否定声明不算主张。"""
    value = str(text or "")
    if not value:
        return False
    for match in _ZH_NIGHT_RE.finditer(value):
        start = match.start()
        boundary = 0
        for sep in _LETTER_CLAUSE_SPLIT_RE.finditer(value, 0, start):
            boundary = sep.end()
        prefix = value[boundary:start]
        if _ZH_NIGHT_ZERO_RE.match(value[match.end():]):
            continue
        if not _ZH_NIGHT_NEGATION_RE.search(prefix):
            return True
    for match in _LETTER_NIGHT_RE_EN.finditer(value):
        start = match.start()
        boundary = 0
        for sep in _LETTER_CLAUSE_SPLIT_RE.finditer(value, 0, start):
            boundary = sep.end()
        prefix = value[boundary:start]
        suffix = value[match.end():]
        if _EN_NIGHT_ZERO_RE.match(suffix):
            continue
        if _EN_NIGHT_NEG_VERB_RE.search(prefix):
            continue
        if _EN_NIGHT_NEG_DET_RE.search(prefix) and _EN_NIGHT_ABSENCE_TAIL_RE.match(suffix):
            continue
        return True
    return False
_LETTER_MARKDOWN_RE = re.compile(r"(?m)^\s*(?:#{1,6}\s|```|~~~|[-*•]\s|\d+[.)]\s)")

# 视角模板里允许引用的 evidence 兜底键：一句备用句没有具体依据时，至少挂一条真实存在的路径
_LAST_RESORT: tuple[str, ...] = ("sessions.total", "tokens.total", "scan.sessions", "activity.days_active")

# 三个事实轴（节律 / 工具 / 账目）在第几句：先说什么也是语气的一部分（先看病、先看钱、先看战果、先看节律）
_LAYOUT: dict[str, tuple[str, str, str]] = {
    "diagnosis": ("rhythm", "tools", "money"),
    "roast": ("money", "rhythm", "tools"),
    "hype": ("money", "rhythm", "tools"),
    "magazine": ("rhythm", "money", "tools"),
}

# 每条轴的句式外壳：(前缀, 后缀)。三段话共用同一份事实，四套皮肤靠外壳区分语气。
_FRAME: dict[str, dict[str, tuple[str, str]]] = {
    "diagnosis": {"rhythm": ("主诉：", "。"), "tools": ("用药记录：", "。"), "money": ("费用：", "。")},
    "roast": {"rhythm": ("", "，这强度我服。"), "tools": ("模型与工具：", "，倒没什么可挑的。"),
              "money": ("", "，算你会过。")},
    "hype": {"rhythm": ("远征记录：", "。"), "tools": ("阵中主力：", "。"), "money": ("战果：", "。")},
    "magazine": {"rhythm": ("", "。"), "tools": ("模型与工具：", "。"), "money": ("账面：", "。")},
}

# 英文版四套外壳：语气与中文逐皮肤对应，事实、数字、名词一个不动，只换语言与句式。
_EN_FRAME: dict[str, dict[str, tuple[str, str]]] = {
    "diagnosis": {"rhythm": ("Presenting: ", "."), "tools": ("Chart: ", "."), "money": ("Cost: ", ".")},
    "roast": {"rhythm": ("", ", I'll give you that."), "tools": ("Model & tools: ", ", nothing to pick on."),
              "money": ("", ", you knew how to spend.")},
    "hype": {"rhythm": ("Expedition log: ", "."), "tools": ("In the ranks: ", "."),
             "money": ("Spoils: ", ".")},
    "magazine": {"rhythm": ("", "."), "tools": ("Model & tools: ", "."), "money": ("The ledger: ", ".")},
}


# 某条轴一句可说的事实都没有时的备用句：模板里挂一个真实数字（全年 Session 数或 token），
# 这样「非空盘面的每条 insight 都得能回指 census」这条门槛照样过得去。四套皮肤各写三句，互不重复。
_SPARE: dict[str, dict[str, str]] = {
    "diagnosis": {"rhythm": "节律这一格没有留下可读的体征，全年 {anchor}。",
                  "tools": "工具那一栏空着，只留下 {anchor}。",
                  "money": "账面没有数字，全年 {anchor} 还摆在那儿。"},
    "roast": {"rhythm": "作息这块我本来想损两句，全年 {anchor} 摆在那儿，算了。",
              "tools": "工具那一栏没什么可挑的，全年 {anchor} 是真的。",
              "money": "账面上没数字，想损都没落点，全年 {anchor} 先记着。"},
    "hype": {"rhythm": "远征记录：这一段的战报还没写，全年 {anchor} 已经过境。",
             "tools": "阵中主力那一栏是空的，全年 {anchor} 照样打完了。",
             "money": "战果：这一仗还没结算，全年 {anchor} 先记在账上。"},
    "magazine": {"rhythm": "这一年的节律没有留下记录，全年 {anchor}。",
                 "tools": "工具那一栏是空白，全年 {anchor}。",
                 "money": "账面上没有留下数字，全年 {anchor}。"},
}

# 连那个数字都取不到（空盘）时的无数字版本：一句 0 都不写（§0 铁律 2 零值隐藏）
_SPARE_PLAIN: dict[str, dict[str, str]] = {
    "diagnosis": {"rhythm": "节律这一格没有留下可读的体征。",
                  "tools": "工具那一栏是空的。",
                  "money": "账面这一栏没有数字。"},
    "roast": {"rhythm": "作息这块，我连损两句的落点都没找到。",
              "tools": "工具那一栏，挑不出刺。",
              "money": "账面是空的，今天先放过你。"},
    "hype": {"rhythm": "远征记录：这一段还没有战报。",
             "tools": "阵中主力：这一栏还是空白。",
             "money": "战果：这一仗还没结算。"},
    "magazine": {"rhythm": "这一年的节律没有留下记录。",
                 "tools": "工具那一栏是空白。",
                 "money": "账面上没有留下数字。"},
}

# 空盘的三句话：只说「没有记录」，一个数字都不编，也不提皮肤名
_EMPTY_INSIGHTS: dict[str, tuple[str, str, str]] = {
    "diagnosis": ("体征：这一年没有留下可读的节律样本。", "工具：没有可读的使用记录。",
                  "结论：样本太少，先不下判断。"),
    "roast": ("翻遍账本，这一年几乎没留下什么。", "想损两句，都找不到落点。", "这一局，先记你平手。"),
    "hype": ("远征还没出发，地图是空的。", "阵中无人，粮草也没动过。", "等下一次开火再写战报。"),
    "magazine": ("这一年的记录几乎是空白。", "这一篇先留一页空白。", "等记录回来再写。"),
}

# 没有数字可挂的专属称号（空盘 / 极稀疏盘面）：仍然分皮肤，但都不许是皮肤名
_BADGE_PLAIN: dict[str, str] = {
    "diagnosis": "记录还在积攒体征",
    "roast": "想损也找不到落点",
    "hype": "远征还没出发",
    "magazine": "记录还在积攒",
}

# ---------------------------------------------------------------- 英文模板（census.language == "en"）
# 与上面四组中文模板一一对应：同一份 facts、同样的轴顺序与皮肤语气，只是把字换成英文。
# 中文模板一个字不动；英文分支只在 `census_language(census) == "en"` 时被选中。
_EN_SPARE: dict[str, dict[str, str]] = {
    "diagnosis": {"rhythm": "No readable rhythm this year; {anchor} in total.",
                  "tools": "The tools column is blank; all that is left is {anchor}.",
                  "money": "No figure on the ledger; {anchor} still stands."},
    "roast": {"rhythm": "I wanted a joke about the hours, but {anchor} says enough.",
              "tools": "Nothing to pick on in the tools column; {anchor} is real.",
              "money": "No number on the ledger, so no punchline; {anchor} will do."},
    "hype": {"rhythm": "Expedition log: no report from this stretch yet; {anchor} already crossed the year.",
             "tools": "The ranks are empty; {anchor} still made the crossing.",
             "money": "Spoils: this one is not settled; {anchor} stays on the ledger."},
    "magazine": {"rhythm": "The rhythm left no record this year; {anchor} in all.",
                 "tools": "The tools column is blank; {anchor} in all.",
                 "money": "No figure remains on the ledger; {anchor} in all."},
}

_EN_SPARE_PLAIN: dict[str, dict[str, str]] = {
    "diagnosis": {"rhythm": "No readable rhythm was left this year.",
                  "tools": "The tools column is empty.",
                  "money": "The ledger carries no figure."},
    "roast": {"rhythm": "I could not even find a place to start.",
              "tools": "Nothing in the tools column to pick on.",
              "money": "An empty ledger; I'll let this one go."},
    "hype": {"rhythm": "Expedition log: no report from this stretch.",
             "tools": "The ranks are empty for now.",
             "money": "Spoils: this one is not settled."},
    "magazine": {"rhythm": "The rhythm left no record this year.",
                 "tools": "The tools column is blank.",
                 "money": "No figure remains on the ledger."},
}

# 部分账单：已有已知用量或已计价小计时，绝不再说「账面上没有留下数字」。
# 这是跨皮肤统一的中性备用句，只借 sessions.total 作锚点，不把小计写成全年精确值。
_PARTIAL_MONEY_SPARE: dict[str, str] = {
    "zh": "全年共 {anchor}。",
    "en": "You had {anchor} this year.",
}
_PARTIAL_MONEY_SPARE_PLAIN: dict[str, str] = {
    "zh": "各项用量见年报首页。",
    "en": "See the first page for your usage breakdown.",
}

_EN_EMPTY_INSIGHTS: dict[str, tuple[str, str, str]] = {
    "diagnosis": ("Signs: this year left no readable rhythm sample.", "Tools: no usable record.",
                  "Conclusion: too little to judge."),
    "roast": ("I went through the ledger; almost nothing was there.",
              "I looked for a punchline and found none.", "This round, we call it even."),
    "hype": ("The expedition never left; the map is empty.",
             "No one in the ranks, no supplies moved.", "The next report waits for the next launch."),
    "magazine": ("The record for this year is almost blank.",
                 "This page is left empty for now.", "It waits for the record to return."),
}

_EN_BADGE_PLAIN: dict[str, str] = {
    "diagnosis": "still gathering signs",
    "roast": "no punchline found",
    "hype": "the expedition waits",
    "magazine": "the record is thin",
}


# 画像标签的敏感键：命中就整棵子树跳过（`portrait` 里的细节可能带身份信息，一律不上屏）
_SENSITIVE_KEY_MARKERS: tuple[str, ...] = (
    "secret", "token", "password", "passwd", "phone", "mobile", "email", "mail", "address", "addr",
    "id_card", "idcard", "identity", "real_name", "salary", "birth", "health", "medical",
    "身份证", "手机", "邮箱", "住址", "地址", "密码", "密钥", "薪资", "工资", "健康", "病历",
    "敏感", "sensitive", "private",
)

# 原话池：census 里可能放真人原话的几个键（与 themes 的口径一致，但本文件自己列一份，别跨模块取私有名）
_POOL_KEYS: tuple[str, ...] = ("prompt_pool", "prompts_pool", "user_texts", "user_lines", "user_sentences",
                              "corpus", "quotes", "first_prompts", "sample_prompts")

# badges 由 B-badges 维护；尚未落地时 evaluate 是 None，视角匹配走下面的最小自算兜底
try:
    from .badges import evaluate as _badges_evaluate
except ImportError:  # 模块还没落地（本分支在 B-badges 合并前是常态）
    _badges_evaluate = None

# 给模型看的 evidence 键目录只挑常用前缀（全量太长，模型反而记不住）
_PROMPT_PREFIXES = ("tokens.", "cost.", "activity.", "models.count", "agents.count", "projects.", "sessions.")


# ---------------------------------------------------------------- census 读数
def _at(node: Any, *path: str) -> Any:
    """按属性路径取值；任一层缺失返回 None（不抛）。"""
    cur: Any = node
    for part in path:
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _opt_num(node: Any, *path: str) -> float | None:
    """取数值：bool / None / 字符串 / NaN 一律当「取不到」（不拿 0 顶上，与 badges 同口径）。"""
    value = _at(node, *path)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _num(node: Any, *path: str) -> float:
    """取数值，取不到当 0（只用于「有没有」这类判断，不用于展示）。"""
    value = _opt_num(node, *path)
    return 0.0 if value is None else value


def _int(node: Any, *path: str) -> int:
    """取整数口径：取不到当 0，浮点截断。"""
    return int(_num(node, *path))


def _pluck(node, *path):
    """按路径取列表：中间任一段不是 dict / 取不到 / 不是 list 都回空列表（调用方不用自己判空）。"""
    cursor = node
    for key in path:
        if not isinstance(cursor, dict):
            return []
        cursor = cursor.get(key)
        if cursor is None:
            return []
    return cursor if isinstance(cursor, list) else []


def _is_empty(census: dict) -> bool:
    """空盘判定：契约的 empty 标记，或 Session 与 token 双双为 0（早于 v3.3 的 census 没有 empty 键时也认）。"""
    if census.get("empty"):
        return True
    return _num(census, "sessions", "total") <= 0 and _num(census, "tokens", "total") <= 0


# ---------------------------------------------------------------- 证据白名单
def evidence_index(census: dict) -> set[str]:
    """允许被引用的点号路径白名单。

    **不另立一套口径**：直接转发 narrative.evidence_index（同一份 census 的证据语义只该有一处定义，
    P5 的 insights 与 P1–P4 的 verdicts 通过同一套校验；judge 也只认这一份）。
    """
    return _narrative_evidence_index(census if isinstance(census, dict) else {})


def _evidence(census: dict, *candidates: str) -> list[str]:
    """从候选键里挑真在白名单内的（保序去重）；一条都不在就回空列表，由调用方补兜底键。"""
    allowed = evidence_index(census)
    bill = billing.present(census.get("tokens"), census.get("cost"), lang=census_language(census),
                           year=census.get("year"))
    out: list[str] = []
    for key in dict.fromkeys(str(k) for k in candidates):
        if key not in allowed:
            continue
        if key.startswith("tokens.") and not bill.get("available"):
            continue
        if key.startswith("cost.") and not (bill.get("cost") or {}).get("available"):
            continue
        out.append(key)
    return out


# ---------------------------------------------------------------- 皮肤匹配
def _hit(verdicts: dict, badge_id: str) -> bool:
    """这条标签命中了吗（badges.evaluate 与自算兜底回的是同一种形状）。"""
    row = verdicts.get(badge_id) if isinstance(verdicts, dict) else None
    return bool(isinstance(row, dict) and row.get("hit"))


def _high(verdicts: dict, badge_id: str) -> bool:
    """命中且在高档（§7 的 hype 判据要的是「高档」而不是「命中」）。"""
    row = verdicts.get(badge_id) if isinstance(verdicts, dict) else None
    return bool(isinstance(row, dict) and row.get("hit") and row.get("tier") == "high")


def _verdicts(census: dict) -> dict:
    """标签判定：优先用 badges.evaluate；那个模块没落地 / 回包不合形时用最小自算兜底。"""
    if _badges_evaluate is not None:
        try:
            raw = _badges_evaluate(census)
        except (TypeError, ValueError, KeyError, AttributeError, IndexError, RuntimeError) as error:
            log.warning("badges.evaluate 判定失败，皮肤匹配改用自算兜底：%r", error)
        else:
            if isinstance(raw, dict) and raw:
                return raw
            log.warning("badges.evaluate 回了不合形的判定（%r），皮肤匹配改用自算兜底", type(raw).__name__)
    return _fallback_verdicts(census)


def _deep_night(local_time: str) -> bool:
    """有没有落在 03:00–05:30 的真人记录（§4 night_owl 的高档判据）。"""
    hour, _, minute = (local_time or "").partition(":")
    if not hour.isdigit() or not minute.isdigit():
        return False
    return 180 <= int(hour) * 60 + int(minute) <= 330


def _active_agents(census: dict) -> float | None:
    """≥5 个 Session 的 Agent 数（§4 multi_agent 口径）；Agent 块取不到时退化成出现过的款数。"""
    agents = census.get("agents")
    if isinstance(agents, list) and agents:
        counts = [_opt_num(agent, "sessions") for agent in agents if isinstance(agent, dict)]
        known = [count for count in counts if count is not None]
        if known:
            return float(sum(1 for count in known if count >= 5))
        return float(len(agents))
    scanned = _pluck(census, "scan", "agents")
    return float(len(scanned)) if scanned else None


def _fallback_verdicts(census: dict) -> dict[str, dict]:
    """最小自算兜底：**只在 badges 模块缺失 / 回包不合形时**用，阈值一个字不改地照 §4 的表。

    只算分流要用的 8 项（grinder / night_owl / big_spender / multi_agent / orchestrator /
    cache_saver / weekend_worker / burst_sprinter），口径与 badges.evaluate 一致：
    指标取不到就不判（hit=False），绝不拿 0 顶上。
    """
    days = _opt_num(census, "activity", "days_active")
    streak = _opt_num(census, "activity", "streak_days")
    night_share = _opt_num(census, "activity", "night_share")
    night_sessions = _opt_num(census, "activity", "night_sessions")
    session_total = _opt_num(census, "sessions", "total")
    if night_sessions is None and night_share is not None and session_total:
        night_sessions = float(round(night_share * session_total))
    latest = _at(census, "activity", "latest_night")
    night_time = str(latest.get("local_time") or "") if isinstance(latest, dict) else ""

    bill = billing.present(census.get("tokens"), census.get("cost"), lang=census_language(census),
                           year=census.get("year"))
    tokens_total = (float(bill["total"]["value"]) if bill["total"]["available"]
                    and bill["total"]["value"] is not None else None)
    cost_view = bill["cost"]
    rview = bill.get("ratios") or {}
    savings = float((cost_view.get("cache_savings") or {}).get("value") or 0.0) if cost_view.get("available") else None
    raw_cost = float((cost_view.get("raw_cost") or {}).get("value") or 0.0) if cost_view.get("available") else None
    cache_hit = (float(rview.get("cache_hit_ratio") or 0.0) if bill.get("ratios") else None)
    subagent_sessions = _opt_num(census, "activity", "subagent_sessions")
    if subagent_sessions is None:
        subagent_sessions = _opt_num(census, "sessions", "spawned")
    subagent_ratio = _opt_num(census, "activity", "subagent_ratio")
    if subagent_ratio is None and subagent_sessions is not None and session_total:
        subagent_ratio = subagent_sessions / session_total

    weekend_share = _opt_num(census, "activity", "weekend_share")
    weekend_days = _opt_num(census, "activity", "weekend_days")
    median_day = _opt_num(census, "activity", "median_active_day_sessions")
    busiest_sessions = _opt_num(census, "activity", "busiest_day", "sessions")
    burst_ratio = None
    if busiest_sessions is not None and median_day:
        burst_ratio = busiest_sessions / median_day

    def verdict(hit: bool, tier: str, metric: float | None) -> dict:
        return {"hit": bool(hit), "tier": tier if hit else "", "metric": float(metric or 0.0)}

    grinder_mid = (days is not None and days >= 60) or (streak is not None and streak >= 7)
    grinder_high = (days is not None and days >= 150) or (streak is not None and streak >= 14)
    night_mid = night_share is not None and night_share >= 0.10 and (night_sessions or 0) >= 10
    night_high = night_share is not None and night_share >= 0.15 and _deep_night(night_time)
    spender_mid = (tokens_total is not None and tokens_total >= 1e8) or (raw_cost is not None and raw_cost >= 500)
    spender_high = (tokens_total is not None and tokens_total >= 1e10) or (raw_cost is not None and raw_cost >= 10_000)
    agents = _active_agents(census)
    cache_saved = cache_hit is not None and cache_hit >= 0.70 and (savings or 0.0) >= 500
    weekend_hit = weekend_share is not None and weekend_share >= 0.28 and (weekend_days or 0) >= 12
    burst_hit = burst_ratio is not None and burst_ratio >= 8.0 and (busiest_sessions or 0.0) >= 30

    return {
        "grinder": verdict(grinder_mid, "high" if grinder_high else "mid", days if days is not None else streak),
        "night_owl": verdict(night_mid or night_high, "high" if night_high else "mid", night_share),
        "big_spender": verdict(spender_mid, "high" if spender_high else "mid", tokens_total),
        "multi_agent": verdict(agents is not None and agents >= 3, "high" if (agents or 0.0) >= 6 else "mid", agents),
        "orchestrator": verdict(subagent_ratio is not None and subagent_ratio >= 0.25
                                and (subagent_sessions or 0.0) >= 50, "mid", subagent_ratio),
        "cache_saver": verdict(cache_saved, "mid", cache_hit),
        "weekend_worker": verdict(weekend_hit, "mid", weekend_share),
        "burst_sprinter": verdict(burst_hit, "mid", burst_ratio),
    }


def _metric(verdicts: dict, badge_id: str) -> float:
    """这条标签的实测指标值（badges.evaluate 与自算兜底都给真值；拿不到当 0）。"""
    row = verdicts.get(badge_id) if isinstance(verdicts, dict) else None
    value = row.get("metric") if isinstance(row, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _subagent_ratio(census: dict, verdicts: dict) -> float:
    """后台（子 Agent）Session 占比：先读 activity.subagent_ratio，缺了按 spawned / total 推，
    再缺就用 orchestrator 判定的 metric（badges 与自算兜底都把同一个数写在这里）。
    """
    ratio = _opt_num(census, "activity", "subagent_ratio")
    if ratio is None:
        spawned = _opt_num(census, "sessions", "spawned")
        total = _opt_num(census, "sessions", "total")
        if spawned is not None and total:
            ratio = spawned / total
    return ratio if ratio is not None else _metric(verdicts, "orchestrator")


def _spent_enough(census: dict) -> bool:
    """这一年砸得够不够多（hype 的投入门槛）：token 与原始成本两条线各认一条，取不到就不认。

    口径与 `badges._rule_big_spender` 同一个数（tokens.total / raw_cost_usd），只是把门槛从 §4 的
    「高档」（10B / $10k）挪到 `HYPE_SPEND_FLOOR` / `HYPE_COST_FLOOR`：10B 那条线在 16 人真实盘面里
    只有个位数能过，过了的又都被 roast / diagnosis 先吃掉（见 `match()` 的 docstring）。
    """
    bill = billing.present(census.get("tokens"), census.get("cost"), lang=census_language(census),
                           year=census.get("year"))
    tokens_total = (float(bill["total"]["value"]) if bill["total"]["available"]
                    and bill["total"]["value"] is not None else None)
    cost_view = bill["cost"]
    raw_cost = float((cost_view.get("raw_cost") or {}).get("value") or 0.0) if cost_view.get("available") else None
    if tokens_total is not None and tokens_total >= HYPE_SPEND_FLOOR:
        return True
    return raw_cost is not None and raw_cost >= HYPE_COST_FLOOR


def _hype(census: dict, verdicts: dict, ratio: float) -> bool:
    """`hype` 判据（v4.2 校准）：大额投入 ∧ 效率或密度的高档证据 ∧ 主力自己出手 ∧ 夜里没留下痕迹。

    四条缺一不可：
      1. 投入够大（`HYPE_SPEND_FLOOR` / `HYPE_COST_FLOOR`，中高档而不是 §4 高档那堵 10B 的墙）；
      2. 有硬证据支撑「战果」这个说法：`cache_saver` 命中（缓存命中 ≥70% 且省下 ≥$500）**或**
         `grinder` 高档（≥150 天 / 连肝 ≥14 天）——只有「花了钱」一条不算战果；
      3. 后台占比 < `HOT_DELEGATION_RATIO`：一半以上的活丢给子 Agent 的，该说的是 roast 那句吐槽；
      4. `night_owl` 只挡**高档**：真的昼夜颠倒（夜里占到高档）该由 diagnosis 说，留给它；
         但「夜里只干一成多」这种常见节奏不算节律异常，不挡 hype —— 否则 16 人真实画廊里
         三个又花钱又自己出手的人全被挤成 magazine，hype 一个都出不来。
    """
    if ratio >= HOT_DELEGATION_RATIO or _high(verdicts, "night_owl"):
        return False
    if not _spent_enough(census):
        return False
    return _hit(verdicts, "cache_saver") or _high(verdicts, "grinder")


def match(census: dict) -> str:
    """选视觉皮肤：第一个命中的胜出，全不中落回 magazine（纯代码、确定性、同输入同输出）。

    v3.3 §7 原本把 hype 排在最前；16 位真实用户批量出卡后实测 hype 抢走 7 个、roast 一次都没独立成立
    （四皮肤覆盖判红）。原因是「重度用量 + 疯狂派活」这类盘面先被判成大额战绩，可它最该被说的是
    老朋友吐槽那一句。所以顺序按真实画像校准成：

    1. `roast`（高强度派活）：orchestrator 命中 **且** 后台 Session 占比 ≥ 0.50
       （一半以上的活丢给了子 Agent —— 这是最该被吐槽的特征，不给 hype 当战绩）；
    2. `hype`：`_hype()` 的四条（投入中高档 + cache_saver / grinder 高档 **且** 占比 < 0.50
       **且** night_owl 不命中）；
    3. `diagnosis`：night_owl 命中 **且**（multi_agent 命中 或 grinder 命中）—— 节律异常最具体；
    4. `roast`（其余触发）：orchestrator / burst_sprinter / weekend_worker 任一命中；
    5. `magazine`：其余（轻中度、规律作息、均衡型）。

    hype 与 diagnosis 的位置对调 + 投入门槛下调是 v4.2 的第二处校准：原来 hype 排在 diagnosis 后面还要求
    `big_spender` **高档**（≥10B token 或原始成本 ≥$10,000），16 份实测盘面里 hype 命中 0、magazine 兜了 9 个。
    现在把「夜里还有活（night_owl 命中）」这一档明确让给 diagnosis，其余够重、够省、还自己出手的人判 hype：
    同一份盘面既能说战果也能说病灶时，病灶更具体；只有夜里没留下痕迹的大额盘面才说战果。
    """
    census = census if isinstance(census, dict) else {}
    verdicts = _verdicts(census)
    ratio = _subagent_ratio(census, verdicts)
    if _hit(verdicts, "orchestrator") and ratio >= HOT_DELEGATION_RATIO:
        return "roast"
    if _hype(census, verdicts, ratio):
        return "hype"
    # diagnosis 要的是「节律真的歪了」，所以 night_owl 必须**高档**：
    # 用 `_hit` 的话，夜里只干 13% 的人也算「夜猫子」，于是三个又烧钱又自己出手的重度用户
    # 全被 diagnosis 抢走、hype 一个都出不来（16 人真实画廊实测：hype 0 / magazine 9）。
    if _high(verdicts, "night_owl") and (_hit(verdicts, "multi_agent") or _hit(verdicts, "grinder")):
        return "diagnosis"
    if _hit(verdicts, "orchestrator") or _hit(verdicts, "burst_sprinter") or _hit(verdicts, "weekend_worker"):
        return "roast"
    return DEFAULT_SKIN


def _norm_skin(skin: Any, census: dict) -> str:
    """皮肤名归一：不认识的一律按 census 重新匹配（「换个皮肤」可能传任意字符串进来）。"""
    name = str(skin or "").strip().lower()
    if name in SKINS:
        return name
    if name:
        log.warning("未知皮肤 %r，按 census 重新匹配", skin)
    return match(census)


# 私有别名：`_norm_angle` 与 `_norm_skin` 是同一函数对象；仓内未发现调用者
_norm_angle = _norm_skin


# ---------------------------------------------------------------- Familiar 画像（§6.2 软依赖）
def _privacy(text: str) -> str:
    """隐私清洗：privacy 模块不在时退回本地的路径 / Key / 卡号 / 邮箱遮挡。"""
    raw = str(text or "")
    try:
        from .privacy import clean  # 延迟 import：visibility 层不该在 import 期被拉起
    except ImportError:
        log.debug("privacy 未落地，画像标签只用本地兜底规则遮路径与密钥形状")
        return _SECRET_RE.sub("", raw)
    try:
        cleaned = clean(raw)
    except (TypeError, ValueError, KeyError, AttributeError, IndexError, RuntimeError) as error:
        log.warning("privacy.clean 失败，这一句按空处理：%r", error)
        return ""
    return str(cleaned or "")


def _ctx_scrub(context: Any, text: str) -> str:
    """过一道 `FamiliarContext.scrub()`：遗忘词 / 敏感记忆命中会被清成空串，那就当这一句没有。"""
    value = str(text or "")
    scrub = getattr(context, "scrub", None)
    if callable(scrub):
        try:
            cleaned = scrub(value)
        except (TypeError, ValueError, KeyError, AttributeError, IndexError, RuntimeError) as error:
            log.warning("FamiliarContext.scrub 失败，这一句按空处理：%r", error)
            return ""
        value = str(cleaned or "")
    if not value.strip():
        return ""
    return _privacy(value)


def _ctx_one(context: Any, item: Any) -> str:
    """一条画像标签 → 可上屏的短名词：去数字、去连接符、限长、过禁用词 / 键名 / 密钥形状。"""
    if isinstance(item, dict):
        item = item.get("name") or item.get("title") or item.get("text") or item.get("label") or ""
    text = normalize_report_copy(_ctx_scrub(context, str(item or "")))
    if not text:
        return ""
    # 数字一律去掉：称号与洞察里不许出现 census 之外的数字（画面上每个数都要能回指 census）
    text = re.sub(r"[\d_\-–—·]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" -_·:：,，。;；!！?？")
    if not (2 <= len(text) <= 18) or _broken_fragment(text):
        return ""
    low = text.lower()
    if any(word.lower() in low for word in BANNED) or any(word.lower() in low for word in GUSHING):
        return ""
    if _KEY_NAME.search(text) or _SECRET_RE.search(text):
        return ""
    return text


def _ctx_texts(context: Any, raw: Any) -> tuple[str, ...]:
    """一串画像条目 → 去重后的短标签（最多 4 条，前几条更可信）。"""
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    out: list[str] = []
    for item in items:
        text = _ctx_one(context, item)
        if text:
            out.append(text)
    return tuple(dict.fromkeys(out))[:4]


def _ctx_projects(context: Any) -> tuple[str, ...]:
    """已确认项目名：优先 `confirmed_project_names()`（不把 history_projects 推断当项目）。"""
    getter = getattr(context, "confirmed_project_names", None)
    if not callable(getter):
        getter = getattr(context, "project_names", None)
    if callable(getter):
        try:
            names = getter()
        except (TypeError, ValueError, KeyError, AttributeError, IndexError, RuntimeError) as error:
            log.warning("FamiliarContext.project_names 失败，退回 projects 块：%r", error)
        else:
            if isinstance(names, (list, tuple)):
                return tuple(str(name) for name in names)
    rows = getattr(context, "projects", ()) or ()
    out: list[str] = []
    for row in rows if isinstance(rows, (list, tuple)) else ():
        if isinstance(row, dict) and row.get("name"):
            out.append(str(row["name"]))
    return tuple(out)


def _ctx_portrait(portrait: Any) -> tuple[str, ...]:
    """`portrait` 里的短标签：敏感键整棵跳过（身份 / 联系方式 / 健康一律不上屏），最多取 6 条。"""
    out: list[str] = []

    def walk(node: Any, depth: int) -> None:
        if depth > 3 or len(out) >= 6:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                name = str(key).lower()
                if any(marker in name for marker in _SENSITIVE_KEY_MARKERS):
                    continue
                walk(value, depth + 1)
        elif isinstance(node, (list, tuple)):
            for value in list(node)[:8]:
                walk(value, depth + 1)
        elif isinstance(node, str):
            out.append(node)

    walk(portrait, 0)
    return tuple(out)


def _context_signals(context: Any) -> dict[str, tuple[str, ...]]:
    """把 `FamiliarContext`（§6.2）折成可上屏的短标签；传 None / 空上下文 / 取数异常一律回空。

    四重护栏在这里落地：① 已清空（`is_empty()`）就当没有；② 遗忘词与敏感记忆先过 `scrub()`；
    ③ `portrait` 的敏感键整棵跳过；④ 每条标签再过隐私清洗与禁用词 / 键名 / 密钥形状过滤。
    """
    blank: dict[str, tuple[str, ...]] = {"traits": (), "goals": (), "projects": (), "claims": ()}
    if context is None:
        return blank
    try:
        is_empty = getattr(context, "is_empty", None)
        if callable(is_empty) and is_empty():
            return blank
        goals = _ctx_texts(context, getattr(context, "goals", ()) or ())
        claims = _ctx_texts(context, getattr(context, "claims", ()) or ())
        projects = _ctx_texts(context, _ctx_projects(context))
        traits = _ctx_texts(context, _ctx_portrait(getattr(context, "portrait", {}) or {}))
    except (TypeError, ValueError, KeyError, AttributeError, IndexError, RuntimeError) as error:
        log.warning("Familiar 画像读取失败，本次按纯 census 口径出卡：%r", error)
        return blank
    return {"traits": traits, "goals": goals, "projects": projects, "claims": claims}


# ---------------------------------------------------------------- 岁末短来信的原话池 / 具名项目
_PLACEHOLDER_ONLY_RE = re.compile(
    r"^(?:…+|\.{3,}|\[(?:已隐去|已脱敏|已遮蔽|已隐藏|已省略|省略|redacted|masked|hidden|omitted)\]|"
    r"已隐去|已脱敏|已隐藏|已省略)$",
    re.I,
)


def _non_evidence(text: str) -> bool:
    """复用 privacy 的唯一占位 / 模板判据；privacy 不在时退回本地占位正则。"""
    try:
        from .privacy import is_non_evidence_text
    except ImportError:
        return bool(_PLACEHOLDER_ONLY_RE.fullmatch(text.strip()))
    try:
        return bool(is_non_evidence_text(text))
    except (TypeError, ValueError, KeyError, AttributeError, IndexError, RuntimeError):
        return bool(_PLACEHOLDER_ONLY_RE.fullmatch(text.strip()))


def _low_value_quote(text: str) -> bool:
    """2–4 字无实义废词 / 纯标点：不当作“真实原话”喂给 P5。"""
    compact = _QUOTE_COMPACT_RE.sub("", str(text or ""))
    return not compact or compact in _LOW_VALUE_QUOTES


def _letter_quotes(census: dict, ctx: dict[str, tuple[str, ...]] | None,
                   context: Any = None, limit: int = LETTER_QUOTE_LIMIT) -> list[str]:
    """给岁末短来信用的**真实用户原话**池：过滤脱敏占位、模板信封、密钥 / 键名、无实义废词，最多 limit 条。"""
    raw: list[str] = []
    for key in _POOL_KEYS:
        for item in _pluck(census, key):
            if isinstance(item, str):
                raw.append(item)
    latest = _at(census, "activity", "latest_night")
    if isinstance(latest, dict) and latest.get("text"):
        raw.append(str(latest["text"]))

    out: list[str] = []
    for item in raw:
        text = " ".join(str(item or "").split())
        if not text:
            continue
        stripped = text.strip("“”\"'「」『』 ")
        if not stripped or _PLACEHOLDER_ONLY_RE.fullmatch(stripped):
            continue
        if _non_evidence(text) or _KEY_NAME.search(text) or _SECRET_RE.search(text):
            continue
        if context is not None:
            text = _ctx_scrub(context, text)
        elif ctx:
            text = _ctx_scrub_for_pool(text)
        else:
            text = _privacy(text)
        text = " ".join(str(text or "").split())
        stripped = text.strip("“”\"'「」『』 ")
        if not text or not stripped or _PLACEHOLDER_ONLY_RE.fullmatch(stripped):
            continue
        if census_language(census) != "en":
            text = normalize_report_copy(text)
        if _non_evidence(text) or _low_value_quote(text) or not _letter_source_ok(text):
            continue
        if text not in out:
            out.append(text)
    return out[:limit]


def _named_project_names(census: dict, semantic: dict | None = None,
                         context: Any = None) -> list[str]:
    """census 里真实出现过的具名项目（非 unnamed / 非占位名 / 遗忘词清洗后），最多 8 个。"""
    if not isinstance(census, dict):
        return []
    projects_block = census.get("projects") if isinstance(census.get("projects"), dict) else {}
    count = _int(census, "projects", "count")
    if "count" in projects_block and count <= 0:
        return []
    strict = _strict_identity(census, semantic)
    out: list[str] = []
    for row in _pluck(census, "projects", "top"):
        if not isinstance(row, dict) or row.get("unnamed"):
            continue
        raw = " ".join(str(row.get("name") or "").split())
        if not raw:
            continue
        if strict:
            name = _ctx_scrub(context, raw)
        else:
            name = _ctx_scrub(context, _clean_name(raw, strip_digits=False))
        name = normalize_report_copy(name, language=census_language(census))
        if not _letter_source_ok(name) or _placeholder_name(name):
            continue
        if name not in out:
            out.append(name)
    return out[:8]


# ---------------------------------------------------------------- 事实（数字只格式化一次）
def _clean_name(raw: Any, *, strip_digits: bool) -> str:
    """名字只当名词用：超长的、命中禁用词或键名形状的一律弃用（这个名字就干脆不进句子）。

    `strip_digits=True` 只给 semantic 的人话名用：那份名字是模型写的，里面的数字不保证能在 census
    找到出处（judge_l2 按「句中每个数字都要回指 census」判），所以连数字和残余连接符一起去掉。
    census 自己的名字（模型 / Agent / 项目标签）原样保留——它们的数字本来就在 census 里，照抄不算编。
    """
    text = str(raw or "").strip()
    if strip_digits:
        # `GPT-5 Codex` → `GPT Codex`：数字与连接符一起换空格，避免留下 `GPT- Codex` 这种半截
        text = re.sub(r"[\d_\-–—·]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" -_·:：,，")
    if not text or len(text) > 64:
        return ""
    low = text.lower()
    if any(word.lower() in low for word in BANNED) or _KEY_NAME.search(text):
        return ""
    return text


def _placeholder_name(text: Any) -> bool:
    """这个名字是不是「等于没起名」（`Default Workspace` / `Project` / `unknown` 这一族）？

    判定只问 `privacy.is_placeholder_project`——那是 census 的 `projects.top` 与主题标题闸共用的
    唯一真相源，本文件不另列清单（列第二份就是分叉，一边挡住、另一边照样裸出一个默认目录名）。
    为什么要在这里再问一次：Familiar 画像的 `project_names()` 是一条**绕过 census 的命名入口**，
    census 侧的命名闸管不到它；不问，画像里一个 `Default Workspace` 就能当成「今年在忙的项目」上卡。
    privacy 不在 / 取数异常 → 放行（与画像层其余软依赖同口径：宁少一个名词，不因一个模块缺位丢光画像）。
    """
    body = str(text or "").strip()
    if not body:
        return False
    try:
        from .privacy import is_placeholder_project  # 延迟 import：与 `_privacy` 同一个理由
    except ImportError:
        log.debug("privacy 未落地，画像项目名不判占位（本文件不另列清单）")
        return False
    try:
        return bool(is_placeholder_project(body))
    except (TypeError, ValueError, KeyError, AttributeError, IndexError, RuntimeError) as error:
        log.warning("占位名判定失败，这个名字按真名字用：%r", error)
        return False


def _semantic_project(semantic: dict, census: dict) -> str:
    """semantics.py 的第一个项目名（人话名，§5）；census 里压根没有项目时回空串（不硬塞别人的盘面）。"""
    if _int(census, "projects", "count") <= 0:
        return ""
    rows = semantic.get("projects") if isinstance(semantic, dict) else None
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and not row.get("unnamed"):
            name = _clean_name(row.get("name"), strip_digits=True)
            if name and not _placeholder_name(name):
                return name
    return ""


def _census_project(census: dict, *, strict: bool = False) -> str:
    """census.projects.top 的第一个名字（semantic 缺席时的兜底，仍是真实目录名的人话化）。

    占位名一律跳过：正常盘面上 census 已把它们剔干净了，但直调本模块的评测 / 老夹具可能递一份
    没洗过的 census，那时也要按同一条口径把 `Default Workspace` 这种默认目录名挡在外面。
    """
    for row in _pluck(census, "projects", "top"):
        if isinstance(row, dict) and not row.get("unnamed"):
            if strict:
                # 当前 census 的显式项目名是权威事实：不做占位词 / 长度 / 禁用词黑名单；只有遗忘词在 _facts 里再 scrub。
                raw = " ".join(str(row.get("name") or "").split())
                if raw:
                    return raw
                continue
            name = _clean_name(row.get("name"), strip_digits=False)
            if name and not _placeholder_name(name):
                return name
    return ""


def _strict_identity(census: dict, semantic: dict | None = None) -> bool:
    """当前 census 的结构化项目身份契约是否生效。"""
    projects = census.get("projects") if isinstance(census.get("projects"), dict) else {}
    if projects.get("identity_schema") == PROJECT_IDENTITY_SCHEMA:
        return True
    if any(isinstance(row, dict) and row.get("project_id") for row in (projects.get("top") or [])):
        return True
    rows = semantic.get("projects") if isinstance(semantic, dict) else None
    return any(isinstance(row, dict) and row.get("project_id") for row in (rows or []))


def _facts(census: dict, semantic: dict, ctx: dict[str, tuple[str, ...]] | None,
           context: Any = None) -> dict[str, Any]:
    """把 census（+ Familiar 画像）折成模板要用的字符串 + 可用标志：数字只在这里格式化一次。

    值为 0 / 取不到的项，字符串留空、标志为 False，句子里就不会出现 `0` 或 `0%`（§0 铁律 2）。
    画像只贡献**名词**（项目名 / 目标 / 特质），不贡献任何数字。
    """
    ctx = ctx if isinstance(ctx, dict) else {"traits": (), "goals": (), "projects": (), "claims": ()}
    bill = billing.present(census.get("tokens"), census.get("cost"), lang=census_language(census),
                           year=census.get("year"))
    total = float(bill["total"]["value"] or 0.0) if bill["total"]["available"] else 0.0
    cost_view = bill["cost"]
    known_cost = cost_view.get("known_subtotal")
    full_cost = (cost_view.get("available") is True
                 and cost_view.get("amount") is not None
                 and known_cost is not None)
    usd = float(known_cost or 0.0) if full_cost else 0.0
    rview = bill.get("ratios") or {}
    cache = float(rview.get("cache_hit_ratio") or 0.0) if bill.get("ratios") else 0.0
    usd_display = (str(cost_view.get("display") or "").strip()
                   if full_cost and usd > 0 else "")
    if usd_display == "—":
        usd_display = ""
    known_usage = any(
        isinstance(row, dict) and row.get("id") != "total"
        and (row.get("reported") or row.get("derived")
             or (isinstance(row.get("known_sum"), (int, float))
                 and not isinstance(row.get("known_sum"), bool) and row["known_sum"] > 0))
        for row in (bill.get("rows") or [])
    )
    priced_subtotal = bool(cost_view.get("has_priced_usage")) or (
        isinstance(known_cost, (int, float)) and not isinstance(known_cost, bool)
        and str(cost_view.get("known_subtotal_display") or "").strip() not in ("", "—")
    )
    partial_bill_known = (not bool(bill.get("available")) and (known_usage or priced_subtotal))
    night_share = _num(census, "activity", "night_share")
    days = _int(census, "activity", "days_active")
    streak = _int(census, "activity", "streak_days")
    weekend_share = _num(census, "activity", "weekend_share")
    spawned = _int(census, "sessions", "spawned")
    session_total = _int(census, "sessions", "total")
    night_sessions = _opt_num(census, "activity", "night_sessions")
    if night_sessions is None and night_share > 0 and session_total > 0:
        night_sessions = float(round(night_share * session_total))
    subagent_ratio = _opt_num(census, "activity", "subagent_ratio")
    if subagent_ratio is None and spawned > 0 and session_total > 0:
        subagent_ratio = spawned / session_total
    first_day = str(_at(census, "activity", "first_day") or "").strip()
    last_day = str(_at(census, "activity", "last_day") or "").strip()
    busiest = _at(census, "activity", "busiest_day")
    busiest_date = str(busiest.get("date") or "").strip() if isinstance(busiest, dict) else ""
    busiest_sessions = _int(census, "activity", "busiest_day", "sessions")
    busiest_tokens_raw = _num(census, "activity", "busiest_day", "tokens")
    has_prompt_text = bool(_letter_quotes(census, ctx, context, limit=1))
    avg_user_chars_value: float | None = None
    for path in (("activity", "avg_user_chars"), ("keywords", "avg_user_chars"),
                 ("sessions", "avg_user_chars")):
        value = _opt_num(census, *path)
        if value is not None and value > 0:
            avg_user_chars_value = value
            break
    avg_user_chars_display = ""
    if has_prompt_text and avg_user_chars_value is not None:
        avg_user_chars_display = f"{avg_user_chars_value:.2f}".rstrip("0").rstrip(".")
    keywords_list: list[str] = []
    if has_prompt_text:
        for item in _pluck(census, "keywords", "top"):
            if isinstance(item, dict):
                word = " ".join(str(item.get("word") or "").split())
            elif isinstance(item, str):
                word = " ".join(item.split())
            else:
                continue
            if (not _letter_source_ok(word) or _PLACEHOLDER_ONLY_RE.fullmatch(word) or _non_evidence(word)
                    or _KEY_NAME.search(word) or word in keywords_list):
                continue
            keywords_list.append(word)
            if len(keywords_list) >= 8:
                break

    latest = _at(census, "activity", "latest_night")
    night_time = str(latest.get("local_time") or "") if isinstance(latest, dict) else ""

    models = [row for row in _pluck(census, "models") if isinstance(row, dict)]
    top_model = models[0] if models else {}
    model_name = _clean_name(top_model.get("name") or top_model.get("id"), strip_digits=False)
    model_share = 0.0
    share_cost = bill.get("cost") or {}
    shares_available = (
        bill.get("available") is True
        and bool((bill.get("total") or {}).get("available"))
        and str(share_cost.get("status") or "") != "unpriced"
        and int(share_cost.get("unpriced_tokens") or 0) == 0
    )
    if models and shares_available:
        model_share = float(top_model.get("share") or 0.0)
        if model_share <= 0 and total > 0:
            model_share = _num(top_model, "tokens") / total  # census 没给份额就按 token 占比算一次
    model_sessions = _int(top_model, "sessions")

    agents = [row for row in _pluck(census, "agents") if isinstance(row, dict)]
    top_agent = max(agents, key=lambda row: _num(row, "sessions"), default={}) if agents else {}
    agent_name = _clean_name(top_agent.get("name") or top_agent.get("id"), strip_digits=False)
    agent_sessions = _int(top_agent, "sessions")  # 与 P2 同一行的全部对话，含派生对话。

    strict = _strict_identity(census, semantic)
    if strict:
        # 五屏 / 海报只用 census 的显式项目事实；画像里的 history / goal / 模型推断不能另造一个项目名。
        project = _census_project(census, strict=True)
    else:
        # 只读夹具的原有口径：画像里的用户命名优先；英文句子引用统计中的具名项目。
        project = next((name for name in ctx["projects"] if not _placeholder_name(name)), "")
        if not project and census_language(census) != "en":
            project = _semantic_project(semantic, census)
        project = project or _census_project(census)
    # 旧统计里的名称也必须遵守当前的遗忘设置，离线卡片和在线提示共用这一份。
    project = normalize_report_copy(_ctx_scrub(context, project), language=census_language(census))
    named_projects = _named_project_names(census, semantic, context)
    if not _letter_source_ok(project):
        project = next(iter(named_projects), "")
    census_projects_count = _int(census, "projects", "count")
    if (not named_projects and project and census_projects_count > 0
            and project not in named_projects):
        named_projects.append(project)
    named_projects_count = (
        (census_projects_count if census_projects_count > 0 else len(named_projects))
        if named_projects else 0
    )

    facts: dict[str, Any] = {
        "tokens": human_tokens(int(total)) if total > 0 else "",
        "usd": usd_display if usd > 0 else "",
        "cache": pct(cache) if cache > 0 else "",
        "night": pct(night_share) if night_share > 0 else "",
        "days": str(days) if days > 0 else "",
        "streak": str(streak) if streak > 0 else "",
        "weekend": pct(weekend_share) if weekend_share > 0 else "",
        "spawned": f"{spawned:,}" if spawned > 0 else "",
        "sessions_total": f"{session_total:,}" if session_total > 0 else "",
        "night_time": night_time.strip() if isinstance(night_time, str) else "",
        "project": project,
        "model": model_name,
        "model_share": pct(model_share, 0) if model_share > 0 else "",
        "model_sessions": f"{model_sessions:,}" if model_sessions > 0 else "",
        "agent": agent_name,
        "agent_sessions": f"{agent_sessions:,}" if agent_sessions > 0 else "",
        "agents": str(len(agents)) if agents else "",
        # 岁末短来信需要的完整事实（数字 / 日期 / 比例 / 标志都来自 census，缺的留空或 false）
        "days_active": str(days) if days > 0 else "",
        "streak_days": str(streak) if streak > 0 else "",
        "first_day": first_day,
        "last_day": last_day,
        "night_pct": pct(night_share) if night_share > 0 else "",
        "night_sessions": f"{int(night_sessions):,}" if night_sessions and night_sessions > 0 else "",
        "weekend_pct": pct(weekend_share) if weekend_share > 0 else "",
        "subagent_pct": pct(subagent_ratio) if subagent_ratio and subagent_ratio > 0 else "",
        "busiest_date": busiest_date,
        "busiest_sessions": f"{busiest_sessions:,}" if busiest_sessions > 0 else "",
        "busiest_tokens": (human_tokens(int(busiest_tokens_raw))
                           if busiest_tokens_raw > 0 and bill["total"].get("available") else ""),
        "busiest_day": (f"{busiest_date}，{busiest_sessions:,} 个对话"
                        if busiest_date and busiest_sessions > 0
                        else busiest_date if busiest_date
                        else f"{busiest_sessions:,} 个对话" if busiest_sessions > 0 else ""),
        "latest_night": night_time.strip() if isinstance(night_time, str) else "",
        "has_prompt_text": has_prompt_text,
        "avg_user_chars": avg_user_chars_display,
        "keywords": keywords_list,
        "projects": named_projects,
        "named_projects_count": named_projects_count,
        # Familiar 画像贡献的三个名词槽（称号与洞察各用其一，保证「有画像」与「没画像」两种产物不同）
        "goal": ctx["goals"][0] if ctx["goals"] else "",
        "trait": ctx["traits"][0] if ctx["traits"] else "",
        "claim": ctx["claims"][0] if ctx["claims"] else "",
        "bill_partial_known": "true" if partial_bill_known else "",
    }
    facts["flags"] = {key: bool(value) for key, value in facts.items()}
    return facts


# ---------------------------------------------------------------- 三条事实轴（拼句与依据）
# 一条轴 = 若干可拆的段：(短句, 依据候选)。拼句时可以整段丢掉，所以每段自带自己的依据。
_Bit = tuple[str, tuple[str, ...]]


def _rhythm_bits(facts: dict) -> list[_Bit]:
    """节律段：几段可选短句（各自带 evidence 候选），缺什么就不说，绝不拿 0 顶上。"""
    flags = facts["flags"]
    bits: list[_Bit] = []
    if flags["days"] and facts["days"] == facts["streak"]:
        # 活跃天数正好等于最长连续天数：一天都没断，说一遍就够，不重复同一格数字
        bits.append((f"全年 {facts['days']} 天有记录，一天没断",
                     ("activity.days_active", "activity.streak_days")))
    elif flags["days"]:
        bits.append((f"全年 {facts['days']} 天有记录", ("activity.days_active",)))
    if flags["streak"] and not (flags["days"] and facts["days"] == facts["streak"]):
        bits.append((f"最长连着 {facts['streak']} 天没断", ("activity.streak_days",)))
    if flags["night_time"]:
        bits.append((f"最晚一次记在 {facts['night_time']}", ("activity.latest_night.local_time",)))
    elif flags["night"]:
        bits.append((f"夜里的活占 {facts['night']}", ("activity.night_share",)))
    if not bits and flags["weekend"]:
        bits.append((f"{facts['weekend']} 的对话落在周末", ("activity.weekend_share",)))
    return bits


def _tools_bits(facts: dict) -> list[_Bit]:
    """工具段：主力模型 / Agent、常去的项目、Familiar 记着的目标、后台派了多少活（都是真有的数）。"""
    flags = facts["flags"]
    bits: list[_Bit] = []
    if flags["model_share"] and flags["model"]:
        bits.append((f"主力模型 {facts['model']} 占全年 Token 的 {facts['model_share']}",
                     ("models.count", "tokens.total")))
    elif flags["model_sessions"] and flags["model"]:
        bits.append((f"主力模型 {facts['model']} 用在 {facts['model_sessions']} 个对话",
                     ("models.count", "sessions.total")))
    elif flags["agent_sessions"]:
        bits.append((f"{facts['agent']} 上开了 {facts['agent_sessions']} 个对话",
                     ("agents.count", "sessions.total")))
    if flags["project"]:
        bits.append((f"做{facts['project']}", ("projects.count", "projects.top.count")))
    if flags["goal"] and len(bits) < 2:
        bits.append((f"今年惦记的是{facts['goal']}",
                     ("projects.count", "sessions.total", "activity.days_active")))
    if flags["spawned"] and len(bits) < 2:
        bits.append((f"后台派的对话有 {facts['spawned']} 个", ("sessions.spawned",)))
    return bits


def _money_bits(facts: dict) -> list[_Bit]:
    """账目段：账单 / 缓存命中率 / 全年 token（前两项都取不到时才说 token）。

    缓存那一句只说**命中率**，不再把「省下多少钱」当主角（§3.2：卡 1 撤掉缓存省下的强展示，
    P5 跟着一个口径，免得同一份数据的两种说法在前后的屏上打架）。
    """
    flags = facts["flags"]
    bits: list[_Bit] = []
    if flags["usd"]:
        bits.append((f"全年折合 {facts['usd']}", ("cost.usd",)))
    if flags["cache"]:
        bits.append((f"缓存命中 {facts['cache']}", ("tokens.cache_hit_ratio",)))
    if not bits and flags["tokens"]:
        bits.append((f"{facts['tokens']} token 走过账", ("tokens.total",)))
    return bits


# ---------------------------------------------------------------- 三条事实轴的英文短句（同一份 facts）
def _en_count(count: str, singular: str, plural: str = "") -> str:
    """英文数量 + 名词：`1 day` / `280 days`（数字本身原样来自 facts，不换算）。"""
    return f"{count} {singular if count == '1' else (plural or singular + 's')}"


def _rhythm_bits_en(facts: dict) -> list[_Bit]:
    """节律段英文版：与 `_rhythm_bits` 同口径，缺什么就不说，绝不拿 0 顶上。"""
    flags = facts["flags"]
    bits: list[_Bit] = []
    if flags["days"] and facts["days"] == facts["streak"]:
        bits.append((f"{_en_count(facts['days'], 'active day')}, not one gap",
                     ("activity.days_active", "activity.streak_days")))
    elif flags["days"]:
        bits.append((f"{_en_count(facts['days'], 'active day')} on record", ("activity.days_active",)))
    if flags["streak"] and not (flags["days"] and facts["days"] == facts["streak"]):
        bits.append((f"a {facts['streak']}-day streak at the longest", ("activity.streak_days",)))
    if flags["night_time"]:
        bits.append((f"your latest late-night message at {facts['night_time']}", ("activity.latest_night.local_time",)))
    elif flags["night"]:
        bits.append((f"{facts['night']} of the work after dark", ("activity.night_share",)))
    if not bits and flags["weekend"]:
        bits.append((f"{facts['weekend']} of sessions on weekends", ("activity.weekend_share",)))
    return bits


def _tools_bits_en(facts: dict) -> list[_Bit]:
    """工具段英文版：主力模型 / Agent、常去的项目、Familiar 记着的目标、后台派活。"""
    flags = facts["flags"]
    bits: list[_Bit] = []
    model, agent = facts["model"], facts["agent"]
    project, goal = facts["project"], facts["goal"]
    if flags["model_share"] and model:
        bits.append((f"Top model {model} took {facts['model_share']} of the year's tokens",
                     ("models.count", "tokens.total")))
    elif flags["model_sessions"] and model:
        bits.append((f"Top model {model} was used in {_en_count(facts['model_sessions'], 'session')}",
                     ("models.count", "sessions.total")))
    elif flags["agent_sessions"] and agent:
        bits.append((f"{_en_count(facts['agent_sessions'], 'session')} on {agent}",
                     ("agents.count", "sessions.total")))
    if project:
        bits.append((f"most work in {project}", ("projects.count", "projects.top.count")))
    if goal and len(bits) < 2:
        bits.append((f"the year aimed at {goal}",
                     ("projects.count", "sessions.total", "activity.days_active")))
    if flags["spawned"] and len(bits) < 2:
        bits.append((f"{_en_count(facts['spawned'], 'session')} handed to the background",
                     ("sessions.spawned",)))
    return bits


def _money_bits_en(facts: dict) -> list[_Bit]:
    """账目段英文版：账单 / 缓存命中率 / 全年 token（前两项都取不到时才说 token）。"""
    flags = facts["flags"]
    bits: list[_Bit] = []
    if flags["usd"]:
        bits.append((f"the year came to {facts['usd']}", ("cost.usd",)))
    if flags["cache"]:
        bits.append((f"cache hit {facts['cache']}", ("tokens.cache_hit_ratio",)))
    if not bits and flags["tokens"]:
        bits.append((f"{facts['tokens']} tokens through the ledger", ("tokens.total",)))
    return bits


def _axis_text(axis: str, facts: dict, skin: str, language: str = "zh") -> tuple[str, list[str]]:
    """把一条轴拼成一句话（套该皮肤的外壳）；这条轴一句可说的事实都没有时返回空串。

    真实盘面的模型名 / 项目名比夹具长得多（`Gemini 3 Pro Preview`、`Vendor Scripts 相关折腾`），
    全段拼上会顶到单句上限，于是一句带数字的话被换成不带数字的备用句——judge_l2 会判它
    「无法回指 census」。所以超长时**从后往前整段丢**（先丢项目、后台数量这类补充信息），
    保住带主数字的那一段；只剩一段还超长就交给 `_text_ok` 裁决。
    """
    if language == "en":
        builders = {"rhythm": _rhythm_bits_en, "tools": _tools_bits_en, "money": _money_bits_en}
        frames, cap, joiner = _EN_FRAME, INSIGHT_CAP_EN, ", "
    else:
        builders = {"rhythm": _rhythm_bits, "tools": _tools_bits, "money": _money_bits}
        frames, cap, joiner = _FRAME, INSIGHT_CAP, "，"
    bits = builders[axis](facts)
    if not bits:
        return "", []
    prefix, suffix = frames[skin][axis]
    while bits:
        text = prefix + joiner.join(bit for bit, _ in bits) + suffix
        if language == "en" and text[:1].islower():
            text = text[:1].upper() + text[1:]
        if len(text) <= cap or len(bits) == 1:
            return text, [key for _, keys in bits for key in keys]
        bits = bits[:-1]
    return "", []


# ---------------------------------------------------------------- 文案过闸
def _norm_num(token: str) -> str:
    """数字归一：去掉 $ 千分位空格与全角百分号，K/M/B 统一大写。"""
    value = str(token).strip().replace("$", "").replace(",", "").replace(" ", "").replace("％", "%")
    if value and value[-1] in "kKmMbB":
        value = value[:-1] + value[-1].upper()
    return value


def _num_forms(value: Any) -> set[str]:
    """一个标量在文案里可能出现的全部数字写法（整数 / 千分位 / human_tokens / pct / human_usd）。

    口径与 narrative 的数字对账一致（那边是同一套写法，只是它另带一份 values 列表给容差用）：
    这里算的是「允许写出什么字样」，所以必须把四种人话格式都算进去。
    """
    if isinstance(value, bool) or value is None:
        return set()
    out: set[str] = set()
    if isinstance(value, int):
        out.update({f"{value}", f"{value:,}", human_tokens(value)})
    elif isinstance(value, float):
        out.update({f"{value:g}", f"{value:.2f}", f"{value:.1f}", pct(value, 0), pct(value, 1)})
        out.update({f"{value:,.2f}", f"{value:,.0f}", human_usd(value)})
        if abs(value) >= 1000:
            out.add(human_tokens(int(value)))
    elif isinstance(value, str):
        out.update(_NUM_RE.findall(value))
        # 日期串（2026-12-10）里的年 / 月 / 日也要能用：「最晚一次记在 03:42」这种句子就是靠它站住
        for part in re.findall(r"\d+", value):
            out.add(part.lstrip("0") or "0")
    return {_norm_num(item) for item in out}


def _number_of(token: str):
    """数字写法 → (值, 单位后缀)；认不出给 None。

    angles 只做「这句里的数字能不能在 census 里找到」的粗校验，所以自己写一份最朴素的：
    掐掉千分位逗号与空格，认 `1,234 / 2.45B / 99.7% / $1,234`，单位后缀原样带出。
    """
    text = str(token or "").replace(",", "").replace(" ", "")
    match = re.match(r"^[^0-9+\-]*([+\-]?\d+(?:\.\d+)?)\s*([a-zA-Z%$]*)", text)
    if not match:
        return None
    return float(match.group(1)), (match.group(2) or "")


def _pool(census: dict) -> tuple[set[str], list[float]]:
    """一次算好两份视图：允许出现的数字写法 + 数值列表（给取整容差比对用）。

    两份都只来自 census 自己的标量与列表条数，所以模型编的数字过不去，写成人话格式的数字过得去。
    """
    allowed: set[str] = {"0"}  # 0 永远能说（没有就是没有，这是诚实口径）
    values: list[float] = [0.0]

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            allowed.update(_num_forms(len(node)))
            values.append(float(len(node)))
            for value in node:
                walk(value)
        elif isinstance(node, bool) or node is None:
            return
        elif isinstance(node, (int, float)):
            allowed.update(_num_forms(node))
            values.append(float(node))
        elif isinstance(node, str):
            allowed.update(_num_forms(node))
            for token in _NUM_RE.findall(node):
                parsed = _number_of(token)
                if parsed is None:
                    continue
                number, unit = parsed
                values.append(number)
                if unit == "%":
                    values.append(number / 100.0)
                elif unit == "B":
                    values.append(number * 1e9)
                elif unit == "M":
                    values.append(number * 1e6)
                elif unit == "K":
                    values.append(number * 1e3)

    walk(census if isinstance(census, dict) else {})
    return allowed, values


def _numbers_ok(text: str, pool: tuple[set[str], list[float]]) -> bool:
    """句中的每个数字都得能回到 census 上：精确写法优先，退一步允许 0.5% 的取整误差（模型会四舍五入）。"""
    allowed, values = pool
    for token in _NUM_RE.findall(str(text or "")):
        if _norm_num(token) in allowed:
            continue
        parsed = _number_of(token)
        if parsed is None:
            return False
        number, unit = parsed
        candidates = [number]
        if unit == "%":
            candidates = [number, number / 100.0]
        elif unit == "B":
            candidates = [number * 1e9]
        elif unit == "M":
            candidates = [number * 1e6]
        elif unit == "K":
            candidates = [number * 1e3]
        if not any(abs(candidate - real) <= max(0.005 * abs(real), 0.51)
                   for candidate in candidates for real in values):
            return False
    return True


def _angle_language_terms(census: dict, facts: dict) -> tuple[str, ...]:
    names = (facts.get("project"), facts.get("model"), facts.get("agent"))
    if census_language(census) != "en":
        names += (facts.get("goal"), facts.get("trait"), facts.get("claim"))
    return _language_allow_terms(census, *names)


def _text_ok(text: Any, pool: tuple[set[str], list[float]], cap: int,
             language: str = "zh", *, census: dict | None = None,
             allowed_terms: tuple[str, ...] = (), quote_pool: list[str] | tuple[str, ...] | None = None) -> bool:
    """一句展示文案能不能上屏：字段语言、长度、内容约束与数字回指逐项校验。"""
    value = str(text or "").strip()
    if not value or len(value) > cap:
        return False
    low = value.lower()
    if any(word.lower() in low for word in BANNED):
        return False
    if any(word.lower() in low for word in GUSHING):
        return False
    if any(word.lower() in low for word in SKIN_WORDS):
        return False
    if _KEY_NAME.search(value):
        return False
    if language == "en" and census and quote_pool is None:
        quote_pool = _census_verbatim_quotes(census, language=language)
    if not localization.field_language_ok(value, language, allowed_terms=allowed_terms, quote_pool=quote_pool or ()):
        return False
    if census is not None:
        return not _fact_claim_reason(value, census, quote_pool=quote_pool)
    return _numbers_ok(value, pool)


# ---------------------------------------------------------------- 洞察句的收口（①口头禅 ②空格 ③夸张收尾）
def _space_units(text: str, *, strip: bool = True) -> str:
    """数字与单位 / 名词之间的排版归一：`$76,092账单` → `$76,092 账单`、`91.8%的缓存` → `91.8% 的缓存`。

    只做两件事：汉字贴边补一格空格、卡上会印的英文单位（token / Session）贴边补一格空格，
    再把连续空格压回一格。不删字、不改数字、不动标点，所以幂等（跑两遍结果一样），
    也绝不救活一条本该被换掉的句子——它只管排版，内容判据在后面 `_copy_reason`。
    """
    value = _UNIT_GAP_CJK.sub(" ", str(text or ""))
    value = _UNIT_GAP_EN.sub(" ", value)
    value = _SPACE_RUN.sub(" ", value)
    return value.strip() if strip else value


def _tail_clause(text: str) -> str:
    """最后一个短句（句末判据只看它）：`…，省得离谱` → `省得离谱`；没有标点就是整句。"""
    parts = [part.strip() for part in _CLAUSE_END.split(str(text or "")) if part.strip()]
    return parts[-1] if parts else ""


def _copy_reason(text: str) -> str:
    """洞察句的两条内容判据：回空串 = 合法；回非空 = 不合法原因（调用方据此**整句换掉**）。

    - 起句判据只认句子开头（`算你会过：…` / `说白了，…`）：外壳自己的收尾（`…，算你会过。`）
      是 `_FRAME` 写的，不属于这一档，所以按前缀判、不按包含判；
    - 收尾判据只看最后一个短句的结尾，先剥掉语气助词（`离谱啊` / `顶不住了`），再比 `HYPE_CLOSERS`；
    - 两条都只读句子本身，不看 census，所以能单独解释、也能单独测。
    """
    value = str(text or "").strip()
    head = value.lstrip("「『【（(〔《\"'“”‘’ ").strip()
    for word in VERBAL_OPENERS:
        if head.startswith(word):
            return f"口头禅起句：{word}"
    tail = _tail_clause(value)
    while tail and tail[-1] in _TAIL_PARTICLES:
        tail = tail[:-1].strip()
    for word in HYPE_CLOSERS:
        if tail.endswith(word):
            return f"夸张收尾：{word}"
    return ""


def _insight(text: Any, language: str = "zh", *,
             allowed_terms: tuple[str, ...] = (), quote_pool: list[str] | tuple[str, ...] = ()) -> tuple[str, str]:
    """洞察句的唯一收口（三句全走这里）：回（排版归一后的句子, 不合法原因）。

    顺序是「先归一、再判」：`$76,092账单…省得离谱` 要先被排成 `$76,092 账单…省得离谱`，
    判据看到的才是最终上屏的那一行；原因非空时调用方**整句换掉**成同槽位的确定性句，
    不做局部修补（改一半的句子最难解释，也最容易在下一轮再漏）。
    """
    raw = str(text or "")
    if language == "en" and quote_pool:
        # 数字与单位之间的排版空格不能写进原话（例如 V8版本）。
        normalized = localization.format_prose(
            raw, lambda part: _space_units(normalize_report_copy(part), strip=False)).strip()
    else:
        normalized = _space_units(normalize_report_copy(raw))
    reason = _copy_reason(normalized)
    if not reason and localization.is_raw_request(normalized):
        reason = "提问或操作指令"
    if not reason and not localization.field_language_ok(
            normalized, language, allowed_terms=allowed_terms, quote_pool=quote_pool):
        reason = f"字段语言不符：{localization.normalize_language(language)}"
    return normalized, reason


def _quote_ok(text: Any, language: str = "zh") -> bool:
    """原话能不能当金句：中文 6–40 字 / 英文 6–140 字符、无禁用词 / 鸡汤 / 键名 / 路径密钥。

    **不做数字对账**：这是他自己说过的话，逐字引用（句中数字本来就不必出现在 census 的统计里）。
    英文模式下原话可能是中文（真人原引文必须原样保留），所以语言只放宽长度，不按字符集筛。
    """
    value = str(text or "").strip()
    cap = QUOTE_MAX_EN if language == "en" else QUOTE_MAX
    if not (QUOTE_MIN <= len(value) <= cap) or localization.is_raw_request(value):
        return False
    low = value.lower()
    if any(word.lower() in low for word in BANNED) or any(word.lower() in low for word in GUSHING):
        return False
    if _KEY_NAME.search(value) or _SECRET_RE.search(value):
        return False
    return True


# ---------------------------------------------------------------- 岁末短来信（方案 B）
def _letter_copy(text: str, language: str = "zh") -> str:
    return localization.format_prose(text, lambda part: _format_letter_prose(part, language))


def _format_letter_prose(text: str, language: str) -> str:
    text = re.sub(r"\bsubagent (?:conversations|sessions)\b",
                  lambda m: ("Background" if m[0][0].isupper() else "background") + " helper sessions",
                  text, flags=re.I)
    # 模型偶尔把「12 月 29 日」写成「12 29 日」。只补日期单位，不改年份、版本号和「日志」等名词。
    return re.sub(r"(?<![\d.])(0?[1-9]|1[0-2])\s+(0?[1-9]|[12]\d|3[01])\s*日(?![志期程常记报])",
                  r"\1 月 \2 日", normalize_report_copy(text, language=language))


def _clean_letter(raw: Any, language: str = "zh") -> str:
    """规整模型来信：CRLF→LF、3+ 换行压成 \n\n、去首尾引号 / 空白，**保留多段的 \n\n**。"""
    if not isinstance(raw, str):
        return ""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u2028", "\n").replace("\u2029", "\n")
    # 不做全局「会话→对话」改写：用户原话里的「会话」必须逐字保留；模型自写的禁用词由过闸拒绝。
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)*", "\n\n", text)
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z0-9_-]*\s*\n?", "", text)
        text = re.sub(r"\n?```\s*$", "", text)
        text = text.strip()
    pairs = {'"': '"', "'": "'", "“": "”", "‘": "’", "「": "」", "『": "』"}
    while (len(text) >= 2 and text[0] in pairs and text[-1] == pairs[text[0]]
           and not _broken_fragment(text[1:-1])):
        text = text[1:-1].strip()
    text = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)*", "\n\n", text)
    return _letter_copy(text.strip(), language)


def _night_recorded(census: dict | None) -> bool:
    """census 里是否真的留下了夜间记录（night_share / night_sessions > 0 或 latest_night 存在）。"""
    if not isinstance(census, dict):
        return False
    if (_opt_num(census, "activity", "night_share") or 0.0) > 0:
        return True
    if (_opt_num(census, "activity", "night_sessions") or 0.0) > 0:
        return True
    latest = _at(census, "activity", "latest_night")
    return bool(isinstance(latest, dict) and any(
        str(latest.get(key) or "").strip() for key in ("local_time", "date", "text")))


def _letter_number_pool(census: dict) -> tuple[set[str], list[float]]:
    """岁末短来信可用的真实数字池：覆盖 census 全量实测数字 + 常见四舍五入百分比 + 模型/原话自带版本号。"""
    tokens, floats = _pool(census)
    act = census.get("activity") if isinstance(census.get("activity"), dict) else {}
    busiest = act.get("busiest_day") if isinstance(act.get("busiest_day"), dict) else {}
    latest = act.get("latest_night") if isinstance(act.get("latest_night"), dict) else {}
    for raw in (
        act.get("night_sessions"), act.get("weekend_days"), act.get("median_active_day_sessions"),
        busiest.get("sessions"), busiest.get("turns"), busiest.get("tokens"),
        census.get("year"),
    ):
        if raw is not None and not isinstance(raw, bool):
            tokens |= _num_forms(raw)
            if isinstance(raw, (int, float)):
                floats.append(float(raw))
    # 日期与时刻拆分后的月/日/时/分（如 12 月 18 日、04:58、3 点 42）
    for dt in (act.get("first_day"), act.get("last_day"), act.get("streak_start"),
               act.get("streak_end"), busiest.get("date"), latest.get("date")):
        for m in re.findall(r"\d+", str(dt or "")):
            tokens.add(m.lstrip("0") or "0")
            floats.append(float(int(m)))
    for tm in (latest.get("local_time"),):
        for m in re.findall(r"\d+", str(tm or "")):
            tokens.add(m.lstrip("0") or "0")
            floats.append(float(int(m)))
    # 比例允许自然口语取整（如 16.3% → 16%、61.2% → 61%）
    for ratio in (act.get("night_share"), act.get("weekend_share"), act.get("subagent_ratio")):
        if isinstance(ratio, (int, float)) and not isinstance(ratio, bool) and ratio > 0:
            pct = float(ratio) * 100.0
            for v in (round(pct, 1), round(pct)):
                tokens.add(f"{v:g}")
                tokens.add(f"{v:g}%")
                floats.append(float(v))
    # 模型名 / Agent 名 / 原话池里自带的数字与版本号（如 4090、5.5、4.1、720p）
    text_sources: list[str] = []
    for key in ("models", "agents"):
        rows = census.get(key)
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    text_sources.append(str(row.get("name") or ""))
                    if isinstance(row.get("sessions"), (int, float)):
                        tokens |= _num_forms(row["sessions"])
                        floats.append(float(row["sessions"]))
    projs = census.get("projects")
    if isinstance(projs, dict) and isinstance(projs.get("top"), list):
        for row in projs["top"]:
            if isinstance(row, dict):
                text_sources.append(str(row.get("name") or ""))
                if isinstance(row.get("sessions"), (int, float)):
                    tokens |= _num_forms(row["sessions"])
                    floats.append(float(row["sessions"]))
    for entry in (census.get("prompt_pool") or [])[:40]:
        raw_t = entry.get("text") if isinstance(entry, dict) else entry
        if isinstance(raw_t, str):
            text_sources.append(raw_t)
    if isinstance(latest.get("text"), str):
        text_sources.append(latest["text"])
    for blob in text_sources:
        for tok in _NUM_RE.findall(blob):
            tokens.add(_norm_num(tok))
            n = _number_of(tok)
            if n is not None:
                floats.append(float(n[0]))
    # 极小口语量词（如「少改 1 版」「歇 2 天」「碰了 3 次」）
    for small in (1, 2, 3):
        tokens.add(str(small))
        floats.append(float(small))
    return tokens, floats


def _letter_numbers_ok(text: str, census: dict) -> bool:
    """校验来信里出现的阿拉伯数字都能回指 census / 真实原话池，拒绝凭空编造的大数字。"""
    tokens, floats = _letter_number_pool(census)
    return _numbers_ok(text, (tokens, floats))


_EN_MONTHS: tuple[str, ...] = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)
_EN_MONTHS_SHORT: tuple[str, ...] = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


def _report_date_parts(census: dict | None) -> tuple[int, int, int]:
    """真实年报日期：优先 census.generated_at，其次 census.year；取不到的段记 0。"""
    data = census if isinstance(census, dict) else {}
    raw = str(data.get("generated_at") or "").strip()
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", raw)
    if match:
        return int(match.group(1)), int(match.group(2)), int(match.group(3))
    year = _int(data, "year")
    return (year if 0 < year < 10000 else 0), 0, 0


def _report_date_label(census: dict | None, language: str = "zh") -> str:
    year, month, day = _report_date_parts(census)
    if not year:
        return ""
    if language == "en":
        month_name = _EN_MONTHS_SHORT[month - 1] if 1 <= month <= 12 else ""
        if day and month_name:
            return f"{month_name} {day}, {year}"
        if month_name:
            return f"{month_name} {year}"
        return str(year)
    if month and day:
        return f"{year} 年 {month} 月 {day} 日"
    if month:
        return f"{year} 年 {month} 月"
    return f"{year} 年"


def _letter_signoff(census: dict | None, language: str = "zh",
                    assistant_name: str = DEFAULT_ASSISTANT_NAME) -> str:
    name = _assistant_label(assistant_name)
    year, month, _day = _report_date_parts(census)
    if language == "en":
        month_name = _EN_MONTHS[month - 1] if 1 <= month <= 12 else ""
        date = f"{month_name} {year}".strip() if year else ""
    else:
        date = f"{year}年{month}月" if year and month else (f"{year}年" if year else "")
    return f"{name}\n{date}".strip()


_LETTER_RAW_REQUEST_RE = re.compile(
    r"^(?:请(?:你|把|帮|先|将|检查|打开|执行|直接)|帮我|打开|执行|运行|恢复(?:停止|中断)|"
    r"继续[，,：:\s]*(?:恢复|执行|运行|检查)|不要联网|"
    r"please\b|(?:can|could|would|will|do|did|are) you\b\s*(?:open|run|execute|restart|resume|check)\b|"
    r"(?:open|run|execute|restart|resume|check) (?:the |my |this ))", re.I,
)


def _letter_raw_request(value: str) -> bool:
    """来信是私人长信，正常问句（哪怕以「你有没有…」「怎么…」开头）不是发号施令；只拦真正的任务指令开头。"""
    body = str(value or "").strip().lstrip("“「\\\"' ")
    if not body:
        return False
    return bool(_LETTER_RAW_REQUEST_RE.match(body))


_LETTER_STAT = re.compile(
    r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}\s*月\s*\d{1,2}\s*[日号]|\d{1,2}[:：]\d{2}|"
    + _NUM_RE.pattern
)


def _repeated_letter_stats(text: str) -> str:
    """日期和时刻各算一项。相邻段至少两项相同才判重复，允许单独回扣一天或一个数字。"""
    last: set[str] = set()
    for paragraph in text.split("\n\n"):
        current = set()
        for match in _LETTER_STAT.finditer(paragraph):
            # 年份、序号和版本号可以跨段出现，不是反复罗列的统计量。
            if re.fullmatch(r"20\d\d", match.group()) or paragraph[:match.start()].rstrip().endswith(("第", "v", "V")):
                continue
            current.add(_norm_num(match.group()).replace("：", ":").replace("号", "日"))
        shared = last & current
        if len(shared) >= 2:
            return "、".join(sorted(shared)[:5])
        last = current
    return ""


_TOOL_COUNT = (r"(\d+(?:,\d{3})*)\s*(?:[个场次]?\s*对话|sessions?\b|conversations?\b"
               r"|次(?=\s*(?:[，。；、,.!?！？]|交给|给了|由|用的?是|$)))")
_AFTER_TOOL = re.compile(r"^\s*(?:上|里)?\s*(?:共|一共)?(?:有|占了?|开了|用了|跑了|接下了?|处理了?|完成了?|ran|handled)?\s*"
                         + _TOOL_COUNT, re.I)
_TOOL_PART = re.compile(r"^\s*[上里]?\s*占了?\s*(\d+(?:,\d{3})*)\s*个(?=[，。；、\s]|$)")
_BEFORE_TOOL = re.compile(_TOOL_COUNT + r"\s*(?:交给了?|给了|由|用的?是|(?:都|全)?(?:用|放|压|落|集中|发生)?在"
                          r"|with|on|went to)\s*$", re.I)
_TOOL_ASIDE = re.compile(r"^[^，。！？；、\n（）()]*[（(]\s*" + _TOOL_COUNT + r"\s*[）)]", re.I)
_TOOL_FRACTION = re.compile(r"(?:[一二三四五六七八九十百\d]+次[里中](?:就?有)?[一二三四五六七八九十\d]+次"
                            r"|[一二三四五六七八九十\d]成(?=左右|以上|多|的|在|由|是|交给|都|\s|$))")


def _wrong_tool_count(text: str, census: dict) -> str:
    """数字池也有 human，明确归到某款工具的对话次数必须精确匹配 P2。"""
    for clause in re.split(r"[，。！？；\n]|,(?!\d)", text):
        mentions = _row_mentions(clause, census)
        for start, end, key, _, row, _ in mentions:
            if key != "agents" or "sessions" not in row:
                continue
            # 工具只提供次数。不要把模型份额、Token 比例或自行换算的成数当对话次数。
            after = clause[end:]
            match = (_AFTER_TOOL.search(after) or _TOOL_PART.search(after)
                     or _BEFORE_TOOL.search(clause[:start])
                     or (len(mentions) == 1 and _TOOL_ASIDE.search(after)))
            if _TOOL_FRACTION.search(clause) or (match and int(match[1].replace(",", "")) != _int(row, "sessions")):
                return f"{clause[start:end]} = {_int(row, 'sessions'):,}"
    return ""


def _letter_rejection_detail(text: Any, language: str = "zh", *, census: dict | None = None,
                             context: Any = None, allowed_terms: tuple[str, ...] = (),
                             quote_pool: list[str] | tuple[str, ...] | None = None) -> tuple[str, str]:
    """岁末来信过闸：返回 `(首个不通过的约束, 具体命中细节)`；通过时返回 `("", "")`。"""
    value = _clean_letter(text, language)
    if not value:
        return "length", ""
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", value) if part.strip()]
    if not (1 <= len(paragraphs) <= LETTER_MAX_PARAGRAPHS):
        return "length", f"{len(paragraphs)} paragraphs"
    if language == "en":
        words = len(value.split())
        if not (LETTER_MIN_EN_WORDS <= words <= LETTER_MAX_EN_WORDS):
            return "length", f"{words} words"
    else:
        chars = len(re.sub(r"\s+", "", value))
        if not (LETTER_MIN_ZH <= chars <= LETTER_MAX_ZH):
            return "length", f"{chars} chars"
    if _LETTER_REDACTION_RE.search(value) or (language != "en" and _LETTER_ELLIPSIS_RE.search(value)):
        return "placeholder", ""
    if _LETTER_MARKDOWN_RE.search(value):
        return "markdown", ""
    if _broken_fragment(value):
        return "fragment", ""
    if _LETTER_BILL_CAVEAT.search(value):
        return "bill_caveat", ""
    # 隐私始终核对原文，真实引用也不能夹带编号或脱敏标记。
    if MACHINE_TOKEN.search(value):
        return "privacy", ""
    spans = quote_pool
    if spans is None and isinstance(census, dict):
        spans = _verified_prompt_quotes(census, _context_signals(context), context, language=language)
    prose = localization.mask_verbatim_quotes(value, spans or ()) if language == "en" else value
    word_target = prose if language == "en" else _mask_verbatim_quotes(value, spans)
    if language == "zh" and (agent := _LETTER_AGENT.search(word_target)):
        return "banned", agent.group()
    repeated = _repeated_letter_stats(word_target)
    if repeated:
        return "repeated_stats", repeated
    low = word_target.lower()
    banned_hits: list[str] = []
    for group in (BANNED, GUSHING, SKIN_WORDS):
        for word in group:
            if word.lower() in low and word not in banned_hits:
                banned_hits.append(word)
                if len(banned_hits) >= 5:
                    break
        if len(banned_hits) >= 5:
            break
    if banned_hits:
        return "banned", "、".join(banned_hits)
    if _KEY_NAME.search(value) or _SECRET_RE.search(value):
        return "privacy", ""
    if _letter_raw_request(value):
        return "raw_request", ""
    if context is not None:
        if _ctx_scrub(context, value) != value:
            return "privacy", ""
    elif _privacy(value) != value:
        return "privacy", ""
    if language == "en" and not allowed_terms and census:
        allowed_terms = _language_allow_terms(census, language=language)
    if issue := localization.field_language_issue(prose, language, allowed_terms=allowed_terms):
        return "language", issue
    if language == "en" and _LETTER_ELLIPSIS_RE.search(prose):
        return "placeholder", ""
    if not _night_recorded(census) and _letter_night_claim_present(value):
        return "night", ""
    if isinstance(census, dict):
        if reason := report_metric_error(word_target):
            return reason, ""
        # 其他指标里出现过的数字，也不能被当作连续天数、活跃天数或最晚时刻。
        # 英文句号与并列的第二个百分比都开启新事实，避免把周末占比绑定给前一句的夜间活动。
        breaks = r"[，。！？；!?;\n]|[,.](?!\d)"
        if language == "en":
            breaks += r"|\b(?:and|but|while|whereas)\s+(?=\d+(?:\.\d+)?\s*[%％])"
        for clause in re.split(breaks, word_target, flags=re.I):
            percent = re.search(r"\d\s*[%％]", clause)
            weekend = percent and re.search(r"周末|weekend", clause, re.I)
            night = percent and re.search(r"after midnight|after dark|at night|night share|overnight", clause, re.I)
            activity = re.search(r"最长连|连续活跃|活跃天数|天有记录|天活跃|streak|active days?|\d{1,2}:\d{2}", clause, re.I)
            if (weekend or night or activity) and _fact_claim_reason(clause, census):
                return ("weekend_share" if weekend else "numbers"), ""
        wrong_count = _wrong_tool_count(word_target, census)
        if wrong_count:
            return "tool_count", wrong_count
        named = _named_project_names(census)
        census_count = _int(census, "projects", "count")
        if not named:
            if _project_claim_reason(value, language, quote_pool=spans):
                return "project_claim", ""
            if any(claimed != 0 for claimed in _project_counts_in_text(word_target)):
                return "project_claim", ""
        else:
            count = census_count if census_count > 0 else len(named)
            if _project_claim_reason(value, language, count=count, quote_pool=spans):
                return "project_claim", ""
        if not _bill_claim_ok(value, census):
            return "bill", ""
        if not _project_count_claim_ok(value, census, quote_pool=spans):
            return "project_claim", ""
        if not _letter_numbers_ok(value, census):
            pool = _letter_number_pool(census)
            bad_nums: list[str] = []
            for m in re.finditer(r"\d[\d,.]*", value):
                tok = m.group(0)
                if tok not in bad_nums and not _numbers_ok(tok, pool):
                    bad_nums.append(tok)
                    if len(bad_nums) >= 5:
                        break
            return "numbers", ", ".join(bad_nums)
    return "", ""


def _letter_rejection_reason(text: Any, language: str = "zh", *, census: dict | None = None,
                             context: Any = None, allowed_terms: tuple[str, ...] = (),
                             quote_pool: list[str] | tuple[str, ...] | None = None) -> str:
    """岁末来信过闸：返回首个不通过的约束（空串 = 通过）。

    约束名：length / language / night / project_claim / numbers / bill，以及隐私、占位、禁令词等。
    """
    reason, _detail = _letter_rejection_detail(
        text, language, census=census, context=context,
        allowed_terms=allowed_terms, quote_pool=quote_pool)
    return reason


def _letter_ok(text: Any, language: str = "zh", *, census: dict | None = None,
               context: Any = None, allowed_terms: tuple[str, ...] = (),
               quote_pool: list[str] | tuple[str, ...] | None = None) -> bool:
    """岁末来信过闸：返回是否通过（原因见 `_letter_rejection_reason`）。

    引号内经核验的原话不算英文正文，隐私、账单、数字仍检查原文。
    """
    return _letter_rejection_reason(
        text, language, census=census, context=context, allowed_terms=allowed_terms,
        quote_pool=quote_pool) == ""


def _preview_len(text: str, language: str = "zh") -> int:
    """摘录长度口径：中文按去空白字数，英文按词数。"""
    if language == "en":
        return len(str(text or "").split())
    return len(re.sub(r"\s+", "", str(text or "")))


def _preview_rows(text: str) -> int:
    """逐行算软换行。宋体的英文大写和宽字母可能占满一格，不能一律当成半角。"""
    rows = 0
    for line in text.splitlines():
        width = fullwidth_len(line) + 0.5 * len(re.findall(r"[A-Zmw@%]", line))
        rows += math.ceil(width / LETTER_PREVIEW_LINE_WIDTH)
    return rows


def _preview_clip(text: str, language: str, cap: int) -> str:
    """把一段太长的话裁到自然边界以内：中文退到句/逗号，英文按整词且尽量退到逗号。"""
    value = " ".join(str(text or "").split()).strip()
    if not value or _preview_len(value, language) <= cap:
        return value
    if language == "en":
        words = value.split()
        cut = words[:cap]
        while cut and cut[-1].rstrip("\"'“”‘’").endswith((",", ";", ":", "，", "；", "：")):
            cut = cut[:-1]
        return " ".join(cut).rstrip(" ,;:，；：")
    out: list[str] = []
    count = 0
    for char in value:
        if not char.isspace():
            if count >= cap:
                break
            count += 1
        out.append(char)
    head = "".join(out).rstrip()
    for index in range(len(head) - 1, max(len(head) // 2, 1), -1):
        if head[index] in "。！？!?，,；;：:、":
            return head[: index + 1].strip()
    return head.strip()


def _preview_units(text: str, language: str, cap: int) -> list[str]:
    """把长信开头切成可作短行的自然单位：先按句子，太长的句子再按逗号 / 分号分句。"""
    flat = " ".join(str(text or "").replace("\n", " ").split())
    if not flat:
        return []
    if language == "en":
        # 只在句末标点后跟空白处分句：避免拆开 2.45B / 3.15 这类数字
        sentences = re.split(r"(?<=[.!?])\s+", flat)
    else:
        sentences = re.findall(r"[^。！？!?]+[。！？!?]*", flat)
    units: list[str] = []
    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        if _preview_len(sentence, language) <= cap:
            units.append(sentence)
            continue
        pieces: list[str] = []
        buffer = ""
        for index, char in enumerate(sentence):
            buffer += char
            between_digits = (
                char in ",，"
                and index > 0 and sentence[index - 1].isdigit()
                and index + 1 < len(sentence) and sentence[index + 1].isdigit()
            )
            if (char in "，,；;：:" and not between_digits) or char in "；;：:":
                if buffer.strip():
                    pieces.append(buffer.strip())
                buffer = ""
        if buffer.strip():
            pieces.append(buffer.strip())
        if len(pieces) <= 1:
            pieces = [sentence]
        for piece in pieces:
            if _preview_len(piece, language) <= cap:
                units.append(piece)
            else:
                units.append(_preview_clip(piece, language, cap))
    return [unit for unit in units if unit]


def _split_preview_line(text: str, language: str) -> tuple[str, str]:
    """一行拆成两行：只在自然逗号/分号处断，绝不从句子中间硬切。"""
    value = str(text or "").strip()
    if not value:
        return "", ""
    middle = len(value) // 2
    best = -1
    quoted = localization._quoted_segments(value) if language == "en" else ()
    for index, char in enumerate(value):
        if char in "，,；;：:" and not any(start < index < end for start, end in quoted):
            if abs(index - middle) < abs(best - middle):
                best = index
    if best >= 0:
        left, right = value[: best + 1].strip(), value[best + 1 :].strip()
        if left and right:
            return left, right
    return value, ""


def _letter_preview(letter: Any, language: str = "zh", preview: Any = None, *,
                    census: dict | None = None, context: Any = None,
                    allowed_terms: tuple[str, ...] = (),
                    quote_pool: list[str] | tuple[str, ...] | None = None) -> str:
    """卡面开头摘录：模型给的合规 preview 优先，否则从长信开头自然截 2–4 短行。

    合规 = 2–4 短行、中文 ≤72 字 / 英文 ≤28 词、逐字出现在正文开头、无占位 / 禁用词 /
    键名 / 密钥 / 隐私残留、语言正确；不合规一律丢弃并自动重截，绝不截断半句。
    """
    text = _clean_letter(letter, language)
    if not text:
        return ""
    cap = LETTER_PREVIEW_MAX_EN_WORDS if language == "en" else LETTER_PREVIEW_MAX_ZH
    raw_preview = ""
    if isinstance(preview, str) and preview.strip():
        cleaned = _letter_copy(preview, language).replace("\r\n", "\n").replace("\r", "\n")
        lines = [" ".join(part.split()) for part in cleaned.split("\n")]
        lines = [line for line in lines if line]
        candidate = "\n".join(lines)
        compact_letter = re.sub(r"\s+", "", text)
        compact_preview = re.sub(r"\s+", "", candidate)
        low = candidate.lower()
        if quote_pool is None and census is not None:
            quote_pool = _verified_prompt_quotes(census, _context_signals(context), context, language=language)
        prose = localization.mask_verbatim_quotes(candidate, quote_pool or ()) if language == "en" else candidate
        if (LETTER_PREVIEW_MIN_LINES <= len(lines) and _preview_rows(candidate) <= LETTER_PREVIEW_MAX_LINES
                and _preview_len(candidate, language) <= cap
                and compact_preview and compact_letter.startswith(compact_preview)
                and not _LETTER_REDACTION_RE.search(candidate) and not _LETTER_ELLIPSIS_RE.search(prose)
                and not _LETTER_MARKDOWN_RE.search(candidate)
                and not any(word.lower() in low for word in BANNED)
                and not any(word.lower() in low for word in GUSHING)
                and not any(word.lower() in low for word in SKIN_WORDS)
                and not _KEY_NAME.search(candidate)
                and not _SECRET_RE.search(candidate)
                and not _letter_raw_request(candidate)
                and not (context is not None and _ctx_scrub(context, candidate) != candidate)
                and (context is not None or _privacy(candidate) == candidate)
                and localization.field_language_ok(prose, language, allowed_terms=allowed_terms)
                and (_night_recorded(census) or not _letter_night_claim_present(candidate))):
            raw_preview = candidate
    if raw_preview:
        return raw_preview
    units = _preview_units(text, language, cap)
    lines: list[str] = []
    total = 0
    for unit in units:
        unit_len = _preview_len(unit, language)
        if total + unit_len > cap:
            break
        if _preview_rows("\n".join([*lines, unit])) > LETTER_PREVIEW_MAX_LINES:
            break
        lines.append(unit)
        total += unit_len
    if not lines:
        first = _preview_clip(text.split("\n\n")[0], language, cap)
        while first and _preview_rows(first) > LETTER_PREVIEW_MAX_LINES:
            first = _preview_clip(first, language, _preview_len(first, language) - 1)
        if first:
            lines = [first]
    if len(lines) == 1:
        left, right = _split_preview_line(lines[0], language)
        if right and _preview_rows(left + "\n" + right) <= LETTER_PREVIEW_MAX_LINES:
            lines = [left, right]
    return "\n".join(line.strip() for line in lines if line.strip())


def extract_letter_preview(letter: str, lang: str = "zh") -> str:
    """从长信开头自然截取 2–4 短行（中文 ≤72 字 / 英文 ≤28 词），断在句号 / 问号 / 逗号或自然边界，
    不截断半句；卡面与 narrative 兜底共用这一份口径。"""
    language = "en" if str(lang or "").strip().lower().startswith("en") else "zh"
    return _letter_preview(letter, language, None)


def _letter_meta(letter: Any, language: str = "zh", preview: Any = None, *,
                 census: dict | None = None,
                 assistant_name: str = DEFAULT_ASSISTANT_NAME,
                 **preview_kwargs: Any) -> dict[str, Any]:
    """岁末来信的产出字段：全文、卡面摘录、称呼、动态落款（真实助手名 + 真实年报日期）与日期标签。"""
    lang = "en" if language == "en" else "zh"
    text = _clean_letter(letter, lang)
    return {
        "letter": text,
        "letter_preview": _letter_preview(text, lang, preview, census=census, **preview_kwargs),
        "letter_salutation": LETTER_SALUTATION[lang],
        "letter_signoff": _letter_signoff(census, lang, assistant_name),
        "letter_date_label": _report_date_label(census, lang),
    }


# ---------------------------------------------------------------- 年度称号（6–12 字，专属）
def _badge_ok(text: Any, pool: tuple[set[str], list[float]], language: str = "zh", *,
              census: dict | None = None, allowed_terms: tuple[str, ...] = (),
              quote_pool: list[str] | tuple[str, ...] | None = None) -> bool:
    """称号过闸：中文 6–12 字 / 英文 8–48 字符、不是皮肤名 / 通用词、无禁用词 / 键名，
    且里面每个数字都能回指 census。"""
    value = str(text or "").strip()
    if localization.is_raw_request(value):
        return False
    low = value.lower()
    if language == "en":
        if not (BADGE_MIN_EN <= len(value) <= BADGE_MAX_EN):
            return False
        if low in {word.lower() for word in GENERIC_BADGES_EN}:
            return False
    else:
        if not (BADGE_MIN <= len(value) <= BADGE_MAX):
            return False
        if value in GENERIC_BADGES:
            return False
        if low in {word.lower() for word in GENERIC_BADGES}:
            return False
    return _text_ok(value, pool, BADGE_MAX_EN if language == "en" else BADGE_MAX, language,
                    census=census, allowed_terms=allowed_terms, quote_pool=quote_pool)


def _badge_candidates(skin: str, facts: dict, language: str = "zh") -> list[str]:
    """按「越具体越靠前」给出称号候选：先画像（项目 / 目标 / 特质），再 census 数字，最后不带数字的那一档。

    每一档都必须能在这个人的盘面上成立：拿不到的项直接跳过，不会退化成别人也适用的空话。
    英文分支先取本皮肤的数字，再退画像名词，保证四套皮肤的称号不会挤成同一句；仍然只写真名词 / 真数字。
    """
    flags = facts["flags"]
    out: list[str] = []
    goal, trait, project = facts["goal"], facts["trait"], facts["project"]

    if language == "en":
        # 英文先给本皮肤最有说服力的数字，再退画像名词：四套皮肤的数据盘面不同，称号才不会撞成同一句。
        claim = facts["claim"]
        if skin == "diagnosis":
            if flags["night_time"]:
                out.append(f"On call at {facts['night_time']}")
            if flags["days"]:
                out.append(f"{_en_count(facts['days'], 'day')} on watch")
            out.append("Always on the record")
        elif skin == "roast":
            if flags["spawned"]:
                out.append(f"{_en_count(facts['spawned'], 'task')} outsourced")
            if flags["sessions_total"]:
                out.append(f"{_en_count(facts['sessions_total'], 'session')} deep")
            out.append("The one who delegates")
        elif skin == "hype":
            if flags["tokens"]:
                out.append(f"A {facts['tokens']}-token expedition")
            if flags["agents"]:
                out.append(f"{_en_count(facts['agents'], 'agent')} in the field")
            out.append("A one-person expedition")
        else:
            if flags["days"]:
                out.append(f"{_en_count(facts['days'], 'day')} on record")
            if flags["tokens"]:
                out.append(f"{facts['tokens']} passing through")
            out.append("A steady year on record")
        if goal:
            out.append(f"A year aimed at {goal}")
        if trait:
            out.append(f"A {trait} year")
        if project:
            out.append(f"Based in {project}")
        if claim and len(claim) <= 20:
            out.append(f"The {claim} kind")
        out.append(_EN_BADGE_PLAIN[skin])
        return out

    # ① Familiar 画像（§6.2）：目标 / 特质 / 项目名是最能说明「这个人」的名词
    if goal:
        out.append(f"奔着{goal}的一年")
    if trait:
        out.append(f"{trait}的这一年")
    if project and len(project) <= 6:
        out.append(f"{project} 常驻")
    if flags.get("claim") and len(facts["claim"]) <= 5:
        out.append(f"{facts['claim']}的那种人")

    # ② census 行为与数字（四套皮肤各挑自己最有说服力的那一格）
    if skin == "diagnosis":
        if flags["night_time"]:
            out.append(f"凌晨 {facts['night_time']} 常驻")
        if flags["days"]:
            out.append(f"常年在线 {facts['days']} 天")
        out.append("常年在线的人")
    elif skin == "roast":
        if flags["spawned"]:
            out.append(f"后台派活 {facts['spawned']} 场")
        if flags["sessions_total"]:
            out.append(f"开了 {facts['sessions_total']} 场的人")
        out.append("把活丢给后台的人")
    elif skin == "hype":
        if flags["tokens"]:
            out.append(f"算力远征 {facts['tokens']}")
        if flags["agents"]:
            out.append(f"{facts['agents']} 个 Agent 在役")
        out.append("一个人的远征")
    else:
        if flags["days"]:
            out.append(f"{facts['days']} 天的记录簿")
        if flags["tokens"]:
            out.append(f"{facts['tokens']} 过境")
        out.append("节奏平稳的那一年")

    # ③ 连一格数字都没有：仍然给一句诚实的（不带数字，也不带皮肤名）
    out.append(_BADGE_PLAIN[skin])
    return out


def _badge(skin: str, facts: dict, pool: tuple[set[str], list[float]], language: str = "zh", *,
           census: dict | None = None, allowed_terms: tuple[str, ...] = ()) -> str:
    """这个人的专属年度称号：第一个过闸的候选胜出，全不过就用本皮肤那一档不带数字的。"""
    for candidate in _badge_candidates(skin, facts, language):
        if _badge_ok(candidate, pool, language, census=census, allowed_terms=allowed_terms):
            return candidate.strip()
    return _EN_BADGE_PLAIN[skin] if language == "en" else _BADGE_PLAIN[skin]


# ---------------------------------------------------------------- 金句（他自己的原话）
def _quote_pool(census: dict, ctx: dict[str, tuple[str, ...]] | None = None,  # default-ok: None=调用方没预算好画像信号（直调 census 的独立模式），原话仍过键名/密钥形状闸，遗忘词那道护栏在 context 上，不在这个字典上
                context: Any = None) -> list[str]:
    """census 里的真人原话池：`prompt_pool` / `user_texts` / 凌晨那句…（清洗、限长、去重、保序）。

    `context` 是 `FamiliarContext`（§6.2 护栏③）：金句是产物里**唯一逐字引用他的话**的地方，
    遗忘词 / 敏感记忆命中就得整句不进池；没给上下文对象时只走 privacy 那一层清洗。
    """
    raw: list[str] = []
    for key in _POOL_KEYS:
        for item in _pluck(census, key):
            if isinstance(item, str):
                raw.append(item)
    latest = _at(census, "activity", "latest_night")
    if isinstance(latest, dict) and latest.get("text"):
        raw.append(str(latest["text"]))

    out: list[str] = []
    for item in raw:
        text = " ".join(str(item or "").split())
        if not localization.is_personal_quote(text):
            continue
        if not text or _KEY_NAME.search(text) or _SECRET_RE.search(text):
            continue
        # 护栏③：有 FamiliarContext 就先过 scrub（遗忘词命中整句清空 = 这句不能引）
        if context is not None:
            text = _ctx_scrub(context, text)
        elif ctx:
            text = _ctx_scrub_for_pool(text)
        text = normalize_report_copy(text)
        if _letter_source_ok(text) and text not in out:
            out.append(text)
    return out[:POOL_MAX]


def _ctx_scrub_for_pool(text: str) -> str:
    """原话池的隐私兜底：只走 privacy 清洗（不在句子层面做敏感键过滤，那是画像那条路的事）。"""
    return _privacy(text)


def _trim_quote(text: Any, cap: int = QUOTE_MAX) -> str:
    """把一条原话裁到 ≤cap 字：**只从尾部裁**（并剥掉尾部标点），保证裁完仍是原文的子串。"""
    value = " ".join(str(text or "").split()).strip()
    if len(value) <= cap:
        return value.strip(" ，,。;；、")
    cut = value[:cap]
    for index in range(len(cut) - 1, max(len(cut) // 2, 1), -1):
        if cut[index] in "，。！？；、,.!?;":
            return cut[:index].strip(" ，,。;；、")
    return cut.strip(" ，,。;；、")


def _quote_score(quote: str, facts: dict, language: str = "zh") -> int:
    """挑金句的偏好分：提得到具体项目 / 模型 / 目标的更「像他说的」，长一点比短一点更像一句完整的话。"""
    score = 0
    for name in (facts.get("project"), facts.get("model"), facts.get("goal"), facts.get("agent")):
        if name and name in quote:
            score += 3
    cap = QUOTE_MAX_EN if language == "en" else QUOTE_MAX
    if 12 <= len(quote) <= cap:
        score += 2
    if quote.endswith(("。", "！", "？", "!", "?")):
        score += 1
    return score


def _fact_candidates(census: dict, language: str = "zh") -> list[tuple[str, str]]:
    """事实句候选：(句子, census 出处路径)，按「越像这个人的具体一天越靠前」排。

    只用 `activity.latest_night` / `busiest_day` / `days_active` / `streak_days` / `tokens.total` /
    `sessions.total` / `cost.usd` 这几格真有的数：取不到的一格直接跳过，一个 0 都不编（§0 铁律 2）。
    英文分支只换句式，键、数字、排列顺序与中文完全一致。
    """
    out: list[tuple[str, str]] = []
    latest = _at(census, "activity", "latest_night")
    night_time = str(latest.get("local_time") or "").strip() if isinstance(latest, dict) else ""
    if night_time:
        out.append(((f"The last entry stopped at {night_time}." if language == "en"
                     else f"最晚的一条记录停在 {night_time}。"), "activity.latest_night.local_time"))
    busiest = _at(census, "activity", "busiest_day")
    busiest_sessions = _opt_num(busiest, "sessions") if isinstance(busiest, dict) else None
    if busiest_sessions:
        out.append(((f"{int(busiest_sessions):,} sessions in a single day at most." if language == "en"
                     else f"单日最多记了 {int(busiest_sessions):,} 个对话。"),
                    "activity.busiest_day.sessions"))
    days = _opt_num(census, "activity", "days_active")
    streak = _opt_num(census, "activity", "streak_days")
    if days and streak and days == streak:
        out.append(((f"{_en_count(str(int(days)), 'active day')} straight, not one gap." if language == "en"
                     else f"全年 {int(days)} 天有记录，一天没断。"), "activity.days_active"))
    elif days:
        out.append(((f"{_en_count(str(int(days)), 'active day')} on record." if language == "en"
                     else f"全年 {int(days)} 天有记录。"), "activity.days_active"))
    if streak and not (days and days == streak):
        out.append(((f"The longest streak ran {_en_count(str(int(streak)), 'day')}." if language == "en"
                     else f"最长连着 {int(streak)} 天有记录。"), "activity.streak_days"))
    bill = billing.present(census.get("tokens"), census.get("cost"), lang=census_language(census),
                           year=census.get("year"))
    tokens_total = (float(bill["total"]["value"]) if bill["total"].get("available")
                    and bill["total"].get("value") is not None else None)
    if tokens_total:
        out.append(((f"{human_tokens(int(tokens_total))} tokens went through the year." if language == "en"
                     else f"这一年走过 {human_tokens(int(tokens_total))} token。"), "tokens.total"))
    sessions_total = _opt_num(census, "sessions", "total")
    if sessions_total:
        out.append(((f"All {int(sessions_total):,} sessions stayed on this machine." if language == "en"
                     else f"全年 {int(sessions_total):,} 个对话都留在这台机器上。"), "sessions.total"))
    cost_view = bill.get("cost") or {}
    known_cost = cost_view.get("known_subtotal")
    usd = (float(known_cost or 0.0)
           if (cost_view.get("available") is True and cost_view.get("amount") is not None
               and known_cost is not None) else None)
    if usd:
        shown = str(cost_view.get("display") or human_usd(usd)).strip()
        if shown == "—":
            shown = human_usd(usd)
        out.append(((f"The year came to {shown}." if language == "en"
                     else f"全年折合 {shown}。"), "cost.usd"))
    return out


def _fact_quote(census: dict, language: str = "zh") -> tuple[str, str]:
    """没有合格原话时的事实句兜底：回（句子, 出处路径）；一格事实都没有就回（空串, 空串）。

    这不是「金句」：它是他自己的**数据**说出来的话，不是他说的话。调用方必须把来源标成 `fact`，
    渲染层据此换引号样式（事实句绝不许冒充他的原话）。
    """
    for text, key in _fact_candidates(census, language):
        if _quote_ok(text, language):
            return text, key
    return "", ""


def _golden_quote(census: dict, facts: dict, ctx: dict[str, tuple[str, ...]] | None = None,  # default-ok: 本函数自己不读 ctx，只是原样转给 _quote_pool，None 与空字典行为等价，不是安全默认值
                  context: Any = None, language: str = "zh") -> tuple[str, str]:
    """金句 + 来源：回 `(句子, "user"|"fact"|"")`。

    - 池子里有合格原话 → 逐字引它（`user`，这条优先，事实句绝不抢）；
    - 池子里没有 → 用他自己数据里的事实句兜底（`fact`）；
    - 连事实都没有（空盘）→ `("", "")`，渲染层整块隐藏。
    英文模式只放宽长度与事实句语言：原话仍逐字保留（可能是中文），绝不翻译。
    """
    best, best_score = "", -1
    for entry in _quote_pool(census, ctx, context):
        quote = _trim_quote(entry, QUOTE_MAX_EN if language == "en" else QUOTE_MAX)
        if not localization.is_personal_quote(quote) or not _quote_ok(quote, language):
            continue
        score = _quote_score(quote, facts, language)
        if score > best_score:
            best, best_score = quote, score
    if best:
        return best, QUOTE_SOURCE_USER
    fact, _key = _fact_quote(census, language)
    return (fact, QUOTE_SOURCE_FACT) if fact else ("", "")


# ---------------------------------------------------------------- 确定性模板（每皮肤一套）
def _spare_sentence(skin: str, axis: str, facts: dict, pool: tuple[set[str], list[float]],
                    language: str = "zh", *, census: dict | None = None,
                    allowed_terms: tuple[str, ...] = ()) -> str:
    """某条轴没数据时的备用句：优先挂一个真实数字（全年 Session 数，其次 token），
    非空盘面因此照样「每条 insight 都有数字回指」；连数字都没有就走无数字版本。

    备用句是洞察句的**同槽位替换品**，所以同样过 `_insight`（排版归一 + 口头禅 / 夸张收尾判据）：
    换上去的那一句要是自己不合规，等于闸白设了一道。
    """
    anchor = ""
    if facts["sessions_total"]:
        anchor = (localization.english_count(facts["sessions_total"], "session") if language == "en"
                  else f"{facts['sessions_total']} 个对话")
    elif facts["tokens"]:
        anchor = f"{facts['tokens']} token"
    if axis == "money" and facts["flags"].get("bill_partial_known"):
        if anchor and facts.get("sessions_total"):
            candidate, reason = _insight(
                _PARTIAL_MONEY_SPARE[language].format(anchor=anchor), language,
                allowed_terms=allowed_terms,
            )
            cap = INSIGHT_CAP_EN if language == "en" else INSIGHT_CAP
            if not reason and _text_ok(candidate, pool, cap, language,
                                       census=census, allowed_terms=allowed_terms):
                return candidate
        return _space_units(_PARTIAL_MONEY_SPARE_PLAIN[language])
    if anchor:
        if language == "en":
            candidate, reason = _insight(_EN_SPARE[skin][axis].format(anchor=anchor), language,
                                         allowed_terms=allowed_terms)
            cap = INSIGHT_CAP_EN
        else:
            candidate, reason = _insight(_SPARE[skin][axis].format(anchor=anchor), language,
                                         allowed_terms=allowed_terms)
            cap = INSIGHT_CAP
        if not reason and _text_ok(candidate, pool, cap, language,
                                   census=census, allowed_terms=allowed_terms):
            return candidate
        log.debug("备用句过不了闸（%s / %s，%s），换无数字版本：%s", skin, axis, reason or "数字 / 措辞",
                  candidate)
    return _space_units((_EN_SPARE_PLAIN if language == "en" else _SPARE_PLAIN)[skin][axis])


def _subtitle(census: dict, language: str = "zh") -> str:
    """副标题（§3.1 原文）：中文「你的 {year} AI 年度侧写」；英文与 narrative 的兜底同句「Your {year} in AI」。"""
    year = _int(census, "year")
    if language == "en":
        return f"Your {year} in AI" if year else "Your year in AI"
    return f"你的 {year} AI 年度侧写" if year else "你的 AI 年度侧写"


def _offline_letter(census: dict, facts: dict, language: str = "zh") -> str:
    """确定性岁末来信：只用 census 真实数字，不编聊天 / 项目、不写熬夜幻觉、无鸡汤；
    长度与段落落在 _letter_ok 的合法区间里，并给卡面留一段自然开头。"""
    flags = facts.get("flags") if isinstance(facts.get("flags"), dict) else {}

    def fact(key: str) -> str:
        value = str(facts.get(key) or "").strip()
        return value if (not flags or flags.get(key)) else ""

    days = fact("days")
    streak = fact("streak")
    sessions = fact("sessions_total")
    tokens = fact("tokens")
    usd = fact("usd")
    project = fact("project")
    model = fact("model")
    agent = fact("agent")
    model_sessions = fact("model_sessions")
    night_time = fact("night_time")
    night_pct = fact("night_pct")
    # 叙事校验按 activity.subagent_ratio 核对百分比，只有次数的盘面不额外写比例。
    subagent_pct = fact("subagent_pct") if _opt_num(census, "activity", "subagent_ratio") else ""
    has_facts = any((days, streak, sessions, tokens, usd, project, model, agent,
                     model_sessions, night_time, night_pct))

    if language == "en":
        if not has_facts:
            return _clean_letter(
                "This year left only a few traces for us to look back on.\n\n"
                "When next year brings something you want to think through, I will be here "
                "to read it with you.")
        day_word = "1 active day" if days == "1" else f"{days} active days"
        streak_word = "1-day streak" if streak == "1" else f"{streak}-day streak"
        if days and streak and days == streak:
            first = f"There were records on {day_word}, not one gap."
        elif days and streak:
            first = f"There were records on {day_word}, with a {streak_word} at the longest."
        elif days:
            first = f"There were records on {day_word}."
        elif sessions:
            first = f"We logged {localization.english_count(sessions, 'session')} together this year."
        elif tokens:
            first = f"{localization.english_count(tokens, 'token')} went through the year."
        else:
            first = "The first trace of the year is already on record."
        paragraphs = [first]
        second: list[str] = []
        if project:
            second.append(f"Most of the work went into {project}, where you kept going back to check every step.")
        if model:
            second.append(f"The model you reached for most was {model}.")
        elif agent:
            second.append(f"{agent} was the tool you used most.")
        if second:
            paragraphs.append(" ".join(second))
        third: list[str] = []
        if subagent_pct:
            third.append(f"Background helper sessions accounted for {subagent_pct} of all conversations.")
        if night_time:
            third.append(f"The latest you wrote on any night this year was {night_time}.")
        elif night_pct:
            third.append(f"{night_pct} of the year's sessions happened after dark.")
        totals: list[str] = []
        if sessions:
            totals.append(localization.english_count(sessions, "session"))
        if tokens:
            totals.append(localization.english_count(tokens, "token"))
        if totals:
            third.append("All told, the year kept " + " and ".join(totals) + ".")
        if usd:
            third.append(f"At API rates the year came to {usd}.")
        if third:
            paragraphs.append(" ".join(third))
        paragraphs.append(
            "Which conversation would you like to pick up again? We can start there next year.")
        return _clean_letter("\n\n".join(paragraphs), language)

    if not has_facts:
        return _clean_letter(
            "这一年留下的记录不多，我们还没有太多可以一起回望的日子。\n\n"
            "新的一年，如果你愿意，我们再把日子一天一天记下来。")
    days_n = int(str(days).replace(",", "")) if str(days or "").replace(",", "").isdigit() else 0
    if days and 0 < days_n <= 2:
        first = f"这一年我们刚打过 {days} 天照面，记录还很短。"
    elif days and streak and days_n >= 3 and days == streak:
        first = f"这一年 {days} 天有记录，一天也没有断过。"
    elif days and streak:
        first = f"这一年 {days} 天有记录，最长连着 {streak} 天。"
    elif days:
        first = f"这一年 {days} 天有记录。"
    elif sessions:
        first = f"这一年一共记下 {sessions} 个对话。"
    elif tokens:
        first = f"这一年一共走过 {tokens} Token。"
    else:
        first = "这一年的第一段记录，已经留在这里。"
    paragraphs = [first]
    second: list[str] = []
    if project:
        second.append(f"很多次对话都落在 {project} 上，你在那里反复改、反复确认，直到每一步都站得住。")
    if model:
        second.append(f"陪你最多的模型是 {model}。")
    elif agent:
        second.append(f"你常用的工具是 {agent}。")
    if second:
        paragraphs.append("".join(second))
    third: list[str] = []
    if subagent_pct:
        third.append(f"后台子任务占全部对话的 {subagent_pct}。")
    if night_time:
        third.append(f"这一年里，你夜里最晚发来消息的时刻是 {night_time}。")
    elif night_pct:
        third.append(f"夜里的对话占了全年 {night_pct}，你常在安静的时候开工。")
    totals: list[str] = []
    if sessions:
        totals.append(f"{sessions} 个对话")
    if tokens:
        totals.append(f"{tokens} Token")
    if totals:
        third.append("全年一共留下 " + "、".join(totals) + "。")
    if usd:
        third.append(f"折合 API 价是 {usd}。")
    if third:
        paragraphs.append("".join(third))
    paragraphs.append(
        "今年的这些对话里，你最想接着聊哪一件？新的一年，我们可以从那里继续。")
    return _clean_letter("\n\n".join(paragraphs))


def _document(skin: str, card_badge: str, subtitle: str, golden_quote: tuple[str, str],
              insights: list[tuple[str, list[str]]], engine: str, letter: str = "",
              language: str = "zh", preview: Any = None, *,
              census: dict | None = None,
              assistant_name: str = DEFAULT_ASSISTANT_NAME) -> dict:
    """§3.1 的输出形状（唯一认的一份）：`skin` 是机器字段、`verdict_title` 与 `card_badge` 同值。

    `golden_quote` 传的是 `(句子, 来源)`：`golden_quote_source ∈ {"user","fact",""}` 告诉渲染层
    这是他自己说过的话、还是他数据里的事实句（引号样式不同），空串则是连事实都没有。
    `letter` 是 P6 岁末来信（v3），保留正文里的 `\n\n` 分段，并带卡面摘录 / 称呼 / 落款 /
    日期标签 / 导出默认隐藏标记。
    """
    quote, quote_source = golden_quote if isinstance(golden_quote, tuple) else (str(golden_quote or ""), "")
    quote = str(quote or "")
    out = {
        "skin": skin,
        "card_badge": card_badge,
        "subtitle": subtitle,
        "golden_quote": quote,
        "golden_quote_source": quote_source if quote else "",
        "verdict_title": card_badge,
        "insights": [{"text": text, "evidence": list(evidence)} for text, evidence in insights][:INSIGHT_COUNT],
        "angle": skin,          # `angle` 与 `skin` 同值；rpc / narrative 读 `angle`，新代码只读 `skin`
        "angle_title": subtitle,  # `angle_title` 与 `subtitle` 同值；rpc 的卡片标题位读这个键
        "engine": engine,
    }
    out.update(_letter_meta(letter, language, preview, census=census, assistant_name=assistant_name))
    return out


def _offline(census: dict, skin: str, semantic: dict, ctx: dict[str, tuple[str, ...]],
             context: Any = None, *, assistant_name: str = DEFAULT_ASSISTANT_NAME) -> dict:
    """确定性模板：每皮肤一套 3 句 + 称号 + 副标题 + 金句，数字全部来自 census（空盘走不带数字的版本）。

    `census.language == "en"` 时走并行的英文模板：同一份 facts、同样的轴顺序与证据，只换语言。
    中文分支保持原样。
    """
    language = census_language(census)
    if _is_empty(census):
        return _empty_bundle(census, skin, language, assistant_name=assistant_name)
    pool = _pool(census)
    facts = _facts(census, semantic, ctx, context)
    language_terms = _angle_language_terms(census, facts)
    cap = INSIGHT_CAP_EN if language == "en" else INSIGHT_CAP
    plain_spare = _EN_SPARE_PLAIN if language == "en" else _SPARE_PLAIN
    insights: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for axis in _LAYOUT[skin]:
        text, evidence = _axis_text(axis, facts, skin, language)
        # 洞察句的唯一收口：先排版归一（数字与单位间补空格），再过口头禅 / 夸张收尾两条内容判据；
        # 不合规就整句换成同槽位的备用句，不做删词式修补（口径见文件顶「洞察句的文案闸」）。
        text, reason = _insight(text, language, allowed_terms=language_terms)
        if reason:
            log.debug("皮肤 %s 的 %s 段不合文案闸（%s），整句换备用句：%s", skin, axis, reason, text)
        if (reason or not text
                or not _text_ok(text, pool, cap, language, census=census,
                                allowed_terms=language_terms) or text in seen):
            log.debug("皮肤 %s 的 %s 段没有能上屏的数据，换备用句", skin, axis)
            day_line = (f"{_en_count(facts['days'], 'active day')} on record." if language == 'en'
                        else f"全年 {facts['days']} 天有记录。")
            if (axis == 'rhythm' and facts['days'] and day_line not in seen
                    and _text_ok(day_line, pool, cap, language, census=census)):
                text, evidence = day_line, ['activity.days_active']
            else:
                text, evidence = _spare_sentence(skin, axis, facts, pool, language,
                                                 census=census, allowed_terms=language_terms), []
        if text in seen:  # 三句不许雷同：备用句也撞了就换无数字那一档
            text = _space_units(plain_spare[skin][axis])
        seen.add(text)
        if not evidence:
            if facts.get("sessions_total") and facts["sessions_total"] in text:
                evidence = ["sessions.total"]
            elif facts.get("tokens") and facts["tokens"].lower() in text.lower():
                evidence = ["tokens.total"]
        insights.append((text, _evidence(census, *(evidence or _LAST_RESORT))))
    return _document(skin, _badge(skin, facts, pool, language, census=census,
                                  allowed_terms=language_terms), _subtitle(census, language),
                     _golden_quote(census, facts, ctx, context, language), insights, "offline",
                     _offline_letter(census, facts, language), language,
                     census=census, assistant_name=assistant_name)


def _empty_bundle(census: dict, skin: str, language: str = "zh", *,
                  assistant_name: str = DEFAULT_ASSISTANT_NAME) -> dict:
    """空盘：一句数字都不给（§0 零值隐藏），四套皮肤各一套不带数字的诚实短句；金句留空（没有原话可引）。

    这三句同样过 `_insight`：**所有**洞察句一个出口、一套判据，空盘也不例外（不然「闸设了」只是三句里有两句设了）。
    英文空盘用并行的英文短句与英文称号，仍然一个数字都不编。
    """
    evidence = _evidence(census, *_LAST_RESORT)
    source = _EN_EMPTY_INSIGHTS if language == "en" else _EMPTY_INSIGHTS
    badges = _EN_BADGE_PLAIN if language == "en" else _BADGE_PLAIN
    insights = [(_insight(text, language)[0], list(evidence)) for text in source[skin]]
    return _document(skin, badges[skin], _subtitle(census, language), ("", ""), insights, "offline",
                     _offline_letter(census, {}, language), language,
                     census=census, assistant_name=assistant_name)


# ---------------------------------------------------------------- P1–P4 上下文
def _assistant_label(value: Any) -> str:
    """当前小助手的称呼：空 / 非字符串一律回到默认 mili。"""
    text = " ".join(str(value or "").split()).strip()
    return text[:40] if text else DEFAULT_ASSISTANT_NAME


def _copy_block(narrative: Any, page: str) -> dict[str, str]:
    """P1–P4 里已经写好的叙事文案（只取非空字符串字段）。"""
    block = narrative.get(page) if isinstance(narrative, dict) else None
    if not isinstance(block, dict):
        return {}
    return {str(key): str(value).strip() for key, value in block.items()
            if isinstance(value, str) and _letter_source_ok(value)}


def _model_rows(census: dict, limit: int) -> list[dict[str, Any]]:
    """模型用量排行（前 limit 条）：名字 / 对话数 / Token / 份额，有哪格写哪格。"""
    bill = billing.present(census.get("tokens"), census.get("cost"),
                           lang=census_language(census), year=census.get("year"))
    share_cost = bill.get("cost") or {}
    shares_available = (
        bill.get("available") is True
        and bool((bill.get("total") or {}).get("available"))
        and str(share_cost.get("status") or "") != "unpriced"
        and int(share_cost.get("unpriced_tokens") or 0) == 0
    )
    out: list[dict[str, Any]] = []
    for row in _pluck(census, "models"):
        if not isinstance(row, dict):
            continue
        name = " ".join(str(row.get("name") or row.get("id") or "").split())
        if not name:
            continue
        item: dict[str, Any] = {"name": name}
        sessions = _int(row, "sessions")
        if sessions > 0:
            item["sessions"] = sessions
        tokens = _num(row, "tokens")
        if tokens > 0:
            item["tokens"] = human_tokens(int(tokens))
        share = _num(row, "share")
        if shares_available and share > 0:
            item["share"] = pct(share)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def _agent_rows(census: dict, limit: int) -> list[dict[str, Any]]:
    """常用 AI 工具排行（前 limit 条）：按对话数从多到少。"""
    rows = [row for row in _pluck(census, "agents") if isinstance(row, dict)]
    rows.sort(key=lambda row: _int(row, "sessions"), reverse=True)
    out: list[dict[str, Any]] = []
    for row in rows:
        name = " ".join(str(row.get("name") or row.get("id") or "").split())
        if not name:
            continue
        item: dict[str, Any] = {"name": name}
        sessions = _int(row, "sessions")
        if sessions > 0:
            item["sessions"] = sessions
        out.append(item)
        if len(out) >= limit:
            break
    return out


def _pages_1_to_4(census: dict, facts: dict, themes: Any, narrative: Any,
                  ctx: dict[str, tuple[str, ...]], context: Any) -> dict[str, Any]:
    """把前 4 页拿到的真实数据与文案整理成人类可读的 JSON，直接喂给 P5。

    不另做「压缩」或「主题二次归纳」：P4 的 themes / prompts 原样透传，P1–P4 文案也原样带上；
    画像里被 `_ctx_one` 洗残数字的 goal / trait / claim 不进这里。
    """
    theme_rows: list[dict[str, str]] = []
    prompt_rows: list[dict[str, Any]] = []
    if isinstance(themes, dict):
        for row in themes.get("themes") or []:
            if not isinstance(row, dict):
                continue
            title = " ".join(str(row.get("title") or "").split())
            summary = " ".join(str(row.get("summary") or "").split())
            title = title if _letter_source_ok(title) else ""
            summary = summary if _letter_source_ok(summary) else ""
            if title or summary:
                item = {"title": title, "summary": summary}
                for extra in ("share",):
                    if isinstance(row.get(extra), (int, float)) and not isinstance(row.get(extra), bool):
                        item[extra] = row[extra]
                theme_rows.append(item)
        for row in themes.get("prompts") or []:
            if isinstance(row, dict):
                # 与 _theme_verified_spans 一致：英文引文池不接收旧统计字段 phrase。
                source = row.get("text") or (row.get("phrase") if census_language(census) != "en" else "")
                text = " ".join(str(source or "").split())
                count = _int(row, "count")
            elif isinstance(row, str):
                text, count = " ".join(row.split()), 0
            else:
                continue
            if not _letter_source_ok(text) or _low_value_quote(text):
                continue
            item = {"text": text}
            if count > 0:
                item["count"] = count
            prompt_rows.append(item)

    latest = _at(census, "activity", "latest_night")
    latest_night: dict[str, str] | None = None
    if isinstance(latest, dict):
        row = {str(key): str(latest.get(key)).strip() for key in ("date", "local_time", "text")
               if isinstance(latest.get(key), str) and _letter_source_ok(latest[key])}
        if row:
            latest_night = row

    projects = [str(name) for name in (facts.get("projects") or []) if str(name).strip()]
    return {
        "p1_overview": {
            "tokens_total": facts.get("tokens") or "",
            "sessions_total": facts.get("sessions_total") or "",
            "days_active": facts.get("days_active") or "",
            "top_models": _model_rows(census, 3),
            "copy": _copy_block(narrative, "p1"),
        },
        "p2_tools_models": {
            "agents": _agent_rows(census, 5),
            "models": _model_rows(census, 5),
            "copy": _copy_block(narrative, "p2"),
        },
        "p3_rhythm": {
            "days_active": facts.get("days_active") or "",
            "streak_days": facts.get("streak_days") or "",
            "busiest_day": facts.get("busiest_day") or "",
            "night_pct": facts.get("night_pct") or "",
            "latest_night": latest_night,
            "copy": _copy_block(narrative, "p3"),
        },
        "p4_focus": {
            "themes": theme_rows,
            "prompts": prompt_rows,
            "projects": projects,
            "copy": _copy_block(narrative, "p4"),
        },
        "real_quotes": _letter_quotes(census, ctx, context, limit=PAGES_QUOTE_LIMIT),
    }


# ---------------------------------------------------------------- 模型这条路
def _prompt_keys(census: dict, language: str = "zh") -> str:
    """给模型看的 evidence 目录：白名单里挑常用前缀，按字母序拼一行（太长就截断）。"""
    keys = sorted(key for key in evidence_index(census) if key.startswith(_PROMPT_PREFIXES))
    if keys:
        return "、".join(keys[:80])
    return "(empty)" if language == "en" else "（空）"


def _quote_hints(census: dict, ctx: dict[str, tuple[str, ...]], limit: int = LETTER_QUOTE_LIMIT,
                 context: Any = None, language: str = "zh") -> str:
    """给模型看的真实用户原话清单：只把过滤后的真实原话给模型（编号是给人看的，别抄进信里）。"""
    rows = [f"{index}. {text}"
            for index, text in enumerate(_letter_quotes(census, ctx, context, limit=limit), 1)]
    if rows:
        return "\n".join(rows)
    return ("(no usable quote this year: write only from facts, do not invent chat content or catchphrases)"
            if language == "en"
            else "（他今年没有留下可用的原话：只依据事实写，不要编造聊天内容或口头禅）")


def _slice(census: dict, skin: str, facts: dict) -> dict:
    """送模型的事实切片：只有格式化好的事实与「哪些能用」，模型没有别的数字来源。

    `has_prompt_text` 为 false 时，不把脱敏占位算出的假 `avg_user_chars` / 无依据的 `keywords`
    喂给模型；事实本身仍保留 `has_prompt_text: false` 让模型知道只能按节奏与工具写。
    """
    slice_facts = {key: value for key, value in facts.items() if key != "flags"}
    # 初稿和修订共用同一份日期写法，不让模型自行拼接两个 ISO 日期。
    first, last = facts.get("first_day", ""), facts.get("last_day", "")
    if census_language(census) == "zh" and first != last and first[:4] == last[:4]:
        start, end = _month_day_label(first, "zh"), _month_day_label(last, "zh")
        if start and end:
            slice_facts["date_range"] = f"{first[:4]} 年 {start}到 {end}"
    # `_ctx_one` 会把画像词里的数字一律去掉，`「12 月 3 日天津往返」` 会残成 `「月 日天津往返」`；
    # 这些画像名词只留给离线卡片，P5 来信的输入不拿残缺词误导模型。
    for key in ("goal", "trait", "claim", "bill_partial_known", "weekend"):
        slice_facts.pop(key, None)
    if not facts.get("has_prompt_text"):
        slice_facts.pop("avg_user_chars", None)
        slice_facts.pop("keywords", None)
    if census_language(census) == "en":
        # 统计词没有原话出处。只改送给模型的切片，保留原始统计和独立的引文池。
        words = [word for word in slice_facts.pop("keywords", []) if not localization.contains_han(word)]
        if words:
            slice_facts["keywords"] = words
        if count := facts.get("busiest_sessions"):
            day = facts.get("busiest_date")
            slice_facts["busiest_day"] = (f"{day}, " if day else "") + localization.english_count(count, "session")
    return {
        "year": _int(census, "year"),
        "language": census_language(census),   # 目标语言（zh / en）：只影响写法，不改事实
        "skin": skin,   # 语气档位（只影响写法，不许出现在任何一句话里）
        "facts": slice_facts,
        "definitions": {
            "streak_days": "Consecutive days with conversations on the heatmap.",
            "weekend_pct": "Weekend session share: conversations started on weekends divided by all conversations. Never describe it as active time or duration.",
            "latest_night": "Latest local clock time at night across the year, not the most recent date.",
            "subagent_pct": "Background helper sessions divided by all conversations. Use the words 'background helper sessions' in the letter. This is not a fraction of questions.",
        } if census_language(census) == "en" else {
            "streak_days": "热力图上连续有对话的最长天数。",
            "weekend_pct": "周末对话占比，按本地时间在周末开始的对话场次除以全部场次。只写对话占比，禁止写成活跃时间或时长占比。",
            "latest_night": "全年夜里最晚的发言时刻，按本地钟点比较，与日期先后无关。",
            "subagent_pct": "子任务对话数占全部对话数的比例，不能推算被拆分的问题数。",
        },
        "available": [key for key, value in facts["flags"].items()
                      if value and key in slice_facts],
    }


def _english_prompt_addendum() -> str:
    """英文实例的字段级语言要求：统一由 localization 管理。"""
    return localization.prompt_rules("angles", "en")


def prompt(census: dict, skin: str, semantic: dict | None = None,
           context: Any = None, ctx: dict[str, tuple[str, ...]] | None = None, *,  # default-ok: None=由 _context_signals(context) 现算，护栏不跳过
           themes: dict | None = None, narrative: dict | None = None,
           assistant_name: str = DEFAULT_ASSISTANT_NAME) -> str:
    """拼一次 P6 岁末长信的提示词：小助手名字 + 真实年报年份 + 前四页内容 + 真实事实切片 + 过滤后的原话 + 本地化规则。"""
    from ..prompts import fill, load  # 延迟 import：离线路径不该拉起提示词加载器

    census = census if isinstance(census, dict) else {}
    semantic = semantic if isinstance(semantic, dict) else {}
    skin = _norm_skin(skin, census)
    ctx = ctx if isinstance(ctx, dict) else _context_signals(context)
    language = census_language(census)
    cut = _slice(census, skin, _facts(census, semantic, ctx, context))
    pages = _pages_1_to_4(census, cut["facts"], themes, narrative, ctx, context)
    zh_template, _, en_template = load(PROMPT_FILE).partition("<!-- annual-letter-en -->")
    report_year = _report_date_parts(census)[0] or _int(census, "year")
    rendered = fill(en_template if language == "en" else zh_template.rstrip(), {
        "assistant_name": _assistant_label(assistant_name),
        "year": str(report_year) if report_year else "",
        "skin": skin,
        "skin_rules": "",
        "pages_1_to_4": json.dumps(pages, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True),
        "facts": to_json(cut),
        "quote_pool": _quote_hints(census, ctx, context=context, language=language),
        "evidence_keys": _prompt_keys(census, language),
        "badge_min": str(BADGE_MIN_EN if language == "en" else BADGE_MIN),
        "badge_max": str(BADGE_MAX_EN if language == "en" else BADGE_MAX),
        "quote_max": str(QUOTE_MAX_EN if language == "en" else QUOTE_MAX),
        "insight_count": str(INSIGHT_COUNT),
        "localization_rules": localization.prompt_rules("angles", language),
    })
    if language != "en":
        rendered = normalize_report_copy(rendered)
    extra_notes: list[str] = []
    if not _named_project_names(census):
        if language == "en":
            extra_notes.append(
                "Note: there are no named projects on record; do not invent project counts or write "
                "'X projects' on your own. Verbatim user quotes from quote_pool may be quoted faithfully "
                "(a quote may contain the word 'project'), but do not turn them into new project claims."
            )
        else:
            extra_notes.append(
                "注意：这份记录里没有可核实的具名项目，不要自行编造项目数量或写「X个项目」，"
                "也不要在正文里写「没有具名项目」这类元说明，直接写具体动作与原话；"
                "来自 quote_pool 的真人原话可以逐字放在引号里引用（原话里可能带「项目」二字），"
                "但不要借原话另编项目或把原话改写成项目说法。"
            )
    days_active = _int(census, "activity", "days_active")
    if 0 < days_active <= 6:
        if language == "en":
            extra_notes.append(
                f"Note: only {days_active} active day(s) are on record; keep the letter brief and grounded "
                "like someone you just met, never pretend you spent a whole year together."
            )
        else:
            extra_notes.append(
                f"注意：这份记录全年只有 {days_active} 天活跃，请保持「才刚认识 / 刚打过照面」的克制分寸，"
                "篇幅简短自然（1–3 小段、约 80–260 字即可），不要假装相伴一整年。"
            )
    if language != "en":
        return rendered if not extra_notes else f"{rendered}\n\n" + "\n".join(extra_notes)
    reminder = ("Reminder: write the `letter` in English, in 1 to 14 paragraphs separated by a blank line "
                f"(\\n\\n), at most {LETTER_MAX_EN_WORDS} words and at least {LETTER_MIN_EN_WORDS} words; "
                "optionally include `letter_preview`, a 2 to 4 line opening excerpt of at most "
                f"{LETTER_PREVIEW_MAX_EN_WORDS} words taken verbatim from the start; no title, no signature, "
                "no closing slogan, no golden quote, and no markdown. Write only from the pages, facts and real "
                "user quotes above; never mention late nights without a night record, never invent projects, "
                "chat content or catchphrases, and never turn a single dated event into a monthly habit or "
                "inflate a share like 18.9% into half.")
    tail = "\n".join([reminder, *extra_notes])
    return f"{rendered}\n\n{tail}"


def _repair_prompt(census: dict, skin: str, semantic: dict, context: Any,
                   ctx: dict[str, tuple[str, ...]], *, themes: dict | None = None,
                   narrative: dict | None = None,
                   assistant_name: str = DEFAULT_ASSISTANT_NAME) -> str:
    """Focused repair prompt: minimal JSON schema + compact facts, without repeating all four pages."""
    language = census_language(census)
    facts = _facts(census, semantic, ctx, context)
    facts_json = to_json(_slice(census, skin, facts))
    quotes = _quote_hints(census, ctx, context=context, language=language,
                          limit=min(LETTER_QUOTE_LIMIT, 6))
    report_year = _report_date_parts(census)[0] or _int(census, "year")
    year_text = str(report_year) if report_year else ""
    compact: dict[str, Any] = {"year": report_year, "language": language, "skin": skin}
    if isinstance(themes, dict):
        titles = [" ".join(str(row.get("title") or "").split())
                  for row in (themes.get("themes") or [])[:2] if isinstance(row, dict)]
        titles = [title for title in titles if _letter_source_ok(title)]
        if titles:
            compact["theme_titles"] = titles
    if isinstance(narrative, dict):
        p1 = narrative.get("p1") if isinstance(narrative.get("p1"), dict) else {}
        headline = " ".join(str(p1.get("headline") or "").split())
        if _letter_source_ok(headline):
            compact["p1_headline"] = headline
    compact_json = json.dumps(compact, ensure_ascii=False, allow_nan=False, sort_keys=True)
    if language != "en":
        facts_json = normalize_report_copy(facts_json)
        compact_json = normalize_report_copy(compact_json)
    name = _assistant_label(assistant_name)
    project_note = ""
    if not _named_project_names(census):
        project_note = (" Never invent projects or project counts; verbatim user quotes from the list below "
                        "may be quoted faithfully."
                        if language == "en" else
                        "不要自行编造项目或项目数量；下面列出的真人原话可以逐字引用，但不要借原话另编项目。")
    if language == "en":
        return (
            "The previous reply did not contain a complete usable JSON object. "
            "Reply now with exactly one complete JSON object only: no explanation, reasoning, or code fences.\n"
            f"Year: {year_text}\n"
            f"You are {name}, writing a personal year-end letter for {year_text}.\n"
            f"Compact context:\n{compact_json}\n"
            "Desensitized facts:\n"
            f"{facts_json}\n"
            "Real user quotes you may draw on (never invent chat content or catchphrases):\n"
            f"{quotes}\n"
            "Required shape: "
            '{"letter":"...","letter_preview":"..."}\n'
            f"Write a personal year-end letter in English, in 1 to 14 paragraphs separated by \\n\\n, "
            f"at most {LETTER_MAX_EN_WORDS} words and at least {LETTER_MIN_EN_WORDS} words; optionally include "
            f"`letter_preview`, a 2 to 4 line opening excerpt of at most {LETTER_PREVIEW_MAX_EN_WORDS} words "
            "taken verbatim from the start; no title, no signature, no closing slogan, no golden quote, no lists, no markdown. "
            "Use exact tool counts. Skip incomplete quotes, billing caveats and repeated statistics in adjacent paragraphs. "
            "Only use what is above; do not write a ledger of numbers, do not turn one dated event into a monthly habit, "
            "and do not inflate a share such as 18.9% into half. "
            "Never mention late nights without a night record, never invent projects when none are named, "
            f"and never use redaction placeholders.{project_note}\n"
            f"{_english_prompt_addendum()}"
        )
    return (
        "上一次回复没有形成完整可用的 JSON 对象。现在只返回一个完整、配平的 JSON 对象："
        "不要解释、思考过程或代码围栏。\n"
        f"年份：{year_text}\n"
        f"你就是 {name}，给用户写 {year_text} 年的岁末来信。\n"
        "精简上下文：\n"
        f"{compact_json}\n"
        "只依据下面这份已脱敏事实：\n"
        f"{facts_json}\n"
        "可用的真实用户原话（没有就完全不要提原话，不许编造聊天内容或口头禅）：\n"
        f"{quotes}\n"
        "必需结构："
        '{"letter":"...","letter_preview":"..."}\n'
        f"写一封 1–14 小段的岁末长信，段间用 \\n\\n；中文不超过 {LETTER_MAX_ZH} 字且至少 {LETTER_MIN_ZH} 字"
        f"（英文不超过 {LETTER_MAX_EN_WORDS} 词且至少 {LETTER_MIN_EN_WORDS} 词），"
        f"可附 letter_preview（正文开头 2–4 短行、中文不超过 {LETTER_PREVIEW_MAX_ZH} 字或英文不超过 "
        f"{LETTER_PREVIEW_MAX_EN_WORDS} 词、逐字来自正文开头、不截断半句）；"
        "不要标题、不要自己写落款、不要结尾金句、不要列清单、不要 markdown；"
        "只依据上面的事实与原话，不要硬套数字流水账，不要把单次日期事件扩写成“月度 / 经常”，"
        "不要把 18.9% 这类比例胡编成“一半”；没有熬夜记录时不许写熬夜 / 凌晨，没有具名项目时不许编项目，"
        "面向中文读者统一写「对话」，不要出现「会话」或其他内部禁用词，"  # annual-words: ignore 提示词禁词提醒
        "用「工具」或「搭档」称呼 agent。工具次数只用 agent_sessions，模型次数只用 model_sessions，"
        "两者分开写，都不能套用全年总数 sessions_total。工具只写次数，不换算成比例。不解释账单是否完整、是否上报。"
        "跳过残缺引文，括号和引号须成对，同一组统计数字只写一段。"
        f"不得用省略号、纯标点或脱敏占位。{project_note}"
    )


def _run_stage(census: dict, skin: str, semantic: dict, context: Any,
               call: Callable[[str], Any] | None, ctx: dict[str, tuple[str, ...]], *,
               themes: dict | None = None, narrative: dict | None = None,
               assistant_name: str = DEFAULT_ASSISTANT_NAME) -> tuple[dict | None, dict]:
    """执行视角阶段（结构失败时至多两次聚焦修复）并返回 `(payload, diagnostic)`，不重生成其他阶段。"""
    if _is_empty(census):
        return None, llm.skipped_stage_diagnostic("angles", "no_material")
    if call is None:
        return None, llm.skipped_stage_diagnostic("angles", "not_configured")
    state: dict[str, Any] = {
        "attempted": False, "finish_reason": None, "body_length": 0,
        "parse_result": "not_attempted", "fallback_reason": None,
    }

    def attempt(prompt_text: str, *, repair: bool) -> tuple[dict | None, str | None]:
        state["attempted"] = True
        try:
            raw = llm.invoke_stage_call(call, prompt_text, retry=repair)
        except (TypeError, ValueError, KeyError, IndexError, AttributeError, RuntimeError, OSError, StopIteration) as error:
            state["finish_reason"] = llm.call_finish_reason(call)
            state["body_length"] = 0
            state["parse_result"] = "not_attempted"
            reason = "privacy_denied" if llm.is_privacy_error(error) else "service_error"
            state["fallback_reason"] = reason
            if reason == "privacy_denied":
                log.warning("视角文案被隐私护栏拒绝，退回确定性模板")
            else:
                log.warning("视角文案调用失败（%s），退回确定性模板", type(error).__name__)
            return None, reason
        state["finish_reason"] = llm.call_finish_reason(call)
        state["body_length"] = llm.stage_body_length(raw)
        error_kind = llm.call_error_kind(call) if raw is None else None
        if error_kind:
            state["parse_result"] = "not_attempted"
            reason = "privacy_denied" if "privacy" in error_kind.lower() else "service_error"
            state["fallback_reason"] = reason
            if reason == "privacy_denied":
                log.warning("视角文案被隐私护栏拒绝，退回确定性模板")
            else:
                log.warning("视角文案调用失败（%s），退回确定性模板", error_kind)
            return None, reason
        detail = llm.stage_parse_detail(raw, "angles")
        state["parse_result"] = detail["parse_result"]
        data, reason = detail["data"], detail["fallback_reason"]
        if (data is None and state["finish_reason"] == "length"
                and state["parse_result"] in {"empty_body", "invalid_json"}):
            state["parse_result"] = "truncated"
            reason = "truncated"
        state["fallback_reason"] = reason
        return data, reason

    data, reason = attempt(prompt(census, skin, semantic, context, ctx=ctx, themes=themes,
                                   narrative=narrative, assistant_name=assistant_name), repair=False)
    recoverable = {"empty_body", "truncated", "invalid_json", "schema_mismatch"}
    repair_round = 0
    while data is None and reason in recoverable and repair_round < 2:
        repair_round += 1
        data, reason = attempt(_repair_prompt(census, skin, semantic, context, ctx, themes=themes,
                                              narrative=narrative, assistant_name=assistant_name), repair=True)
    if data is None:
        log.warning("视角文案回包不可用（%s），退回确定性模板", reason or "unknown")
    return data, llm.make_stage_diagnostic(
        "angles",
        attempted=state["attempted"],
        finish_reason=state["finish_reason"],
        body_length=state["body_length"],
        parse_result=state["parse_result"],
        fallback_reason=state["fallback_reason"],
    )


def _ask(census: dict, skin: str, semantic: dict, context: Any,
         call: Callable[[str], Any], *, themes: dict | None = None,
         narrative: dict | None = None,
         assistant_name: str = DEFAULT_ASSISTANT_NAME) -> dict | None:
    """问一次视角模型（含结构失败时的聚焦修复）并只返回 payload；诊断由 `_run_stage` 提供。"""
    ctx = _context_signals(context)
    payload, _diagnostic = _run_stage(census, skin, semantic, context, call, ctx,
                                      themes=themes, narrative=narrative, assistant_name=assistant_name)
    return payload


def _model_evidence(raw: Any, allowed_keys: set[str]) -> list[str]:
    """模型给的 evidence：可以是列表也可以是单个字符串；只留白名单内的键。"""
    items = [raw] if isinstance(raw, str) else raw if isinstance(raw, (list, tuple)) else []
    return [str(key) for key in dict.fromkeys(items) if isinstance(key, str) and key in allowed_keys]


def _pool_quote(text: str, pool: list[str], language: str = "zh") -> bool:
    """模型写的金句必须是他原话里的子串（逐字引用，不许润色、不许编）。"""
    value = str(text or "").strip()
    return (localization.is_personal_quote(value) and _quote_ok(value, language)
            and any(value in entry for entry in pool))


_NO_NAMED_PROJECT_ZH_RE = re.compile(
    r"(?:没有|没|无|未)(?:留下|被记录|记录|归到|归入|形成|出现)?(?:任何|什么)?"
    r"(?:可核实的|明确的)?具名的?项目(?:被记录|出现|可统计)?"
)
_NO_NAMED_PROJECT_EN_RE = re.compile(
    r"\b(?:no|without)\s+(?:verifiable\s+|clear\s+|any\s+)?named\s+projects?\b",
    re.I,
)
_META_PROJECT_REF_RE = re.compile(
    r"[「『“\"'‘]\s*项目\s*[」』”\"'’]\s*(?:一词|二字|这个词|这个说法|这个词儿)"
)


def _project_claim_reason(text: str, language: str = "zh", *, count: int | None = None,
                          quote_pool: list[str] | tuple[str, ...] | None = None) -> str:
    """无具名项目时不许写项目；有项目时模型写的项目数必须等于 census.projects.count。

    Verified verbatim quote spans are masked only inside quotation delimiters; unquoted text stays strict.
    """
    raw = str(text or "").strip()
    if not raw or UNNAMED_PROJECT_LABEL in raw:
        return ""
    value = _mask_verbatim_quotes(raw, quote_pool)
    if not value.strip():
        return ""
    if count is not None:
        total = int(count)
        claims = _project_counts_in_text(value)
        if total > 0:
            # 有项目：只校验模型写的数量等于 projects.count（不是榜单长度），然后放行。
            return "模型写的项目数与 census 不一致" if any(claimed != total for claimed in claims) else ""
        if any(claimed != 0 for claimed in claims):
            return "模型写的项目数与 census 不一致"
        # 零项目才继续走“无具名项目却写项目”的限制。
        return _project_claim_reason(value, language, quote_pool=quote_pool)
    if language == "en":
        cleaned = _NO_NAMED_PROJECT_EN_RE.sub(" ", value)
        if re.search(r"\bprojects?\b", cleaned, re.I):
            return "无具名项目却写项目"
        return ""
    cleaned = _NO_NAMED_PROJECT_ZH_RE.sub(" ", value)
    cleaned = _META_PROJECT_REF_RE.sub(" ", cleaned)
    if re.search(r"项目|\bprojects?\b", cleaned, re.I):
        return "无具名项目却写项目"
    return ""


def _project_evidence_keys(keys: list[str]) -> bool:
    """这句证据是否在借项目口径说话（projects.* / 最忙一天的项目位）。"""
    return any(key in {"projects.count", "projects.top.count", "projects.unnamed",
                       "projects.excluded", "projects.passersby"}
               or key.endswith((".busiest_day.project", ".latest_night.project"))
               for key in keys)


def _verified_prompt_quotes(census: dict, ctx: dict[str, tuple[str, ...]], context: Any = None,
                            themes: dict | None = None, *, language: str | None = None) -> list[str]:
    """Union of all verified verbatim user quotes handed to the angles prompt (letter quotes + census pool + themes.prompts)."""
    seen: set[str] = set()
    out: list[str] = []
    lang = language or census_language(census)
    sources: list[str] = []
    if lang != "en":
        sources.extend(_letter_quotes(census, ctx, context, limit=LETTER_QUOTE_LIMIT))
        sources.extend(_quote_pool(census, ctx, context))
    sources.extend(_census_verbatim_quotes(census, language=lang))
    sources.extend(_theme_verified_spans(themes, language=lang))
    for item in sources:
        clean = " ".join(item.split())
        if lang != "en":
            clean = normalize_report_copy(clean)
        if _letter_source_ok(clean) and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _letter_repair_guidance(reason: str, language: str, census: dict, *, detail: str = "") -> str:
    """把校验失败的具体约束翻译成一条可执行的修正要求。"""
    code = str(reason or "").strip()
    named = bool(_named_project_names(census))
    if code == "language":
        if language == "en":
            return (f"These fragments failed the English check: {detail}\n"
                    "Rewrite non-English prose in natural English. Omit unverified quotes or copy a single "
                    "contiguous excerpt from one supplied user message in paired double quotes. "
                    "Never join excerpts with ... or … inside a quote. Keep verified numbers and dates unchanged.")
        return "修正要求（language）：请严格用中文写整封信（逐字原话引用除外）。"
    if code == "night":
        if language == "en":
            return ("修正要求（night）：没有熬夜记录，不要写熬夜或凌晨"
                    "（Correction: there is no late-night record; do not mention late nights, 3am, or midnight）。")
        return "修正要求（night）：没有熬夜记录，不要写熬夜或凌晨（也不要写深夜、通宵、半夜、夜间）。"
    if code == "project_claim":
        if language == "en":
            if named:
                return ("修正要求（project_claim）：项目数量与项目名必须和事实一致，不要虚构项目。"
                        " (Correction: match the recorded projects exactly; never invent projects.)")
            return ("修正要求（project_claim）：正文不要在引号外出现「项目」二字，不要写项目或项目数量；"
                    "只写具体动作与原话。 (Correction: do not write the word 'project' outside verbatim "
                    "quotation marks and never invent project claims or counts.)")
        if named:
            return "修正要求（project_claim）：项目数量与项目名必须和事实一致，不要虚构项目。"
        return ("修正要求（project_claim）：正文不要在引号外出现「项目」二字，不要写项目或项目数量；"
                "只写具体动作与原话（引号内逐字原话可以保留）。")
    if code == "subagent_share":
        return ("Use all conversations as the denominator for subtasks. Omit claims about fractions of questions."
                if language == "en" else "子任务占比的分母是全部对话，不能推算有多少问题被拆开。")
    if code == "night_clock":
        return ("This is the latest clock time of any night this year, not the most recent message."
                if language == "en" else "写全年夜里最晚的发言时刻，不能按日期说成最近的一次。")
    if code == "weekend_share":
        return ("Write the share of conversations started on weekends. Omit claims about duration."
                if language == "en" else "改为周末开始的对话占全部对话的比例，删除关于活跃时间或时长的推断。")
    if code == "tool_count":
        return (f"Use the exact conversation count for this tool: {detail}." if language == "en"
                else f"这款工具的对话次数须与搭档页一致，正确数字为 {detail}。只写这个次数，删除自行换算的比例或成数。")
    if code == "fragment":
        return ("Omit the broken quotation. Use only complete phrases with balanced brackets and quotes."
                if language == "en" else "删掉残缺引文，跳过括号或引号不配对的片段，不要补写原话。")
    if code == "bill_caveat":
        return ("Remove billing caveats. Do not discuss reporting coverage." if language == "en"
                else "删除账单上报范围、缺失或完整性的说明，只写有依据的数字或日常细节。")
    if code == "repeated_stats":
        return (f"Adjacent paragraphs repeat {detail}. Keep these figures in one paragraph only."
                if language == "en" else f"相邻两段重复了 {detail}。把这组数字合并到一段，另一段改写具体观察或删去。")
    if code == "banned":
        hits = str(detail or "").strip()
        if language == "zh" and _LETTER_AGENT.fullmatch(hits):
            return f"把正文里的「{hits}」改成「工具」或「搭档」，保留具体工具的名称。"
        session_tip = (
            "；请用「对话」替代「会话」" if "会话" in hits else ""  # annual-words: ignore 精准修复指令
        )
        if language == "en":
            hit_en = f" ({hits})" if hits else ""
            return (f"修正要求（banned）：删除禁用词{hit_en}{session_tip}，不要写内部术语、皮肤名或鸡汤口号。"
                    f" (Correction: remove banned phrases{hit_en}; never use internal jargon, skin names, or cliches.)")
        hit_zh = f"「{hits}」" if hits else ""
        return f"修正要求（banned）：正文中出现了禁用词{hit_zh}{session_tip}，请删改这些词，统一用自然中文（例如用「对话」而不是「会话」）。"  # annual-words: ignore 精准修复指令
    if code == "numbers":
        bad_note = f"（未在事实中出现：{detail}）" if detail else ""
        if language == "en":
            bad_en = f" (unverified: {detail})" if detail else ""
            return (f"修正要求（numbers）：只使用事实中出现过的数字{bad_note}，不要编造数字、比例或日期。"
                    f" (Correction: use only numbers present in the facts{bad_en}; never invent numbers, ratios or dates.)")
        return f"修正要求（numbers）：只使用事实中出现过的数字{bad_note}，不要编造数字、比例或日期。"
    if code == "bill":
        if language == "en":
            return ("修正要求（bill）：不要写与事实不符的金额或账单完整性；账单不完整时只写已知事实。"
                    " (Correction: never claim an amount or completeness the facts do not support.)")
        return "修正要求（bill）：不要写与事实不符的金额或账单完整性；账单不完整时只写已知事实。"
    if code == "markdown":
        if language == "en":
            return ("修正要求（markdown）：不要使用标题、列表符号、加粗或代码块，只用纯自然段。"
                    " (Correction: plain paragraphs only — no headings, bullets, bold markup, or code fences.)")
        return "修正要求（markdown）：不要使用标题、列表符号、加粗或代码块，只用纯自然段。"
    if code == "placeholder":
        if language == "en":
            return "Do not use placeholders or 0% stubs. Only a verified quoted excerpt may end in an ellipsis."
        return "修正要求（placeholder）：不要使用省略号、占位符或「暂无」「0%」等占位词。"
    if code == "privacy":
        if language == "en":
            return "Omit quotes containing identifiers, hashes, JSON keys, paths or credentials."
        return "修正要求（privacy）：跳过含编号、哈希、JSON 字段名、路径或敏感凭据的引文，正文也不要写这些内容。"
    if code == "raw_request":
        if language == "en":
            return ("修正要求（raw_request）：不要以任务指令或命令句开头，用给老朋友写信的口吻开头。"
                    " (Correction: open as a personal letter, not as a task command.)")
        return "修正要求（raw_request）：不要以命令句或任务指令开头，用给老搭档写信的自然口吻开头。"
    if code in {"length", "missing_letter"}:
        if language == "en":
            return ("修正要求（length）：遵守 1–14 段与规定词数范围，返回完整可用的 letter。"
                    " (Correction: keep 1–14 paragraphs and the required word range; return a complete letter.)")
        return "修正要求（length）：遵守 1–14 段与规定字数范围，返回完整可用的 letter。"
    if language == "en":
        return f"修正要求（{code or 'copy'}）：只写有事实依据的内容，遵守全部约束。"
    return f"修正要求（{code or 'copy'}）：只写有事实依据的内容，遵守全部约束。"


def _letter_repair_prompt(census: dict, skin: str, semantic: dict, context: Any,
                          ctx: dict[str, tuple[str, ...]], *, themes: dict | None = None,
                          narrative: dict | None = None,
                          assistant_name: str = DEFAULT_ASSISTANT_NAME,
                          rejection: str = "", detail: str = "") -> str:
    """语义修复：保留完整的脱敏事实与必需结构，并明确给出上次被拒的约束。"""
    language = census_language(census)
    base = _repair_prompt(census, skin, semantic, context, ctx, themes=themes,
                          narrative=narrative, assistant_name=assistant_name)
    if language == "en":
        base = base.replace(
            "The previous reply did not contain a complete usable JSON object. ",
            "The previous reply was valid JSON but did not pass the factual / copy checks. ", 1)
    else:
        base = base.replace(
            "上一次回复没有形成完整可用的 JSON 对象。",
            "上一次回复的 JSON 可解析，但内容没有通过事实 / 措辞校验。", 1)
    guidance = _letter_repair_guidance(rejection, language, census, detail=detail)
    return f"{base}\n\n[rejection: {rejection or 'copy'}] {guidance}"


def _stitch_detail(payload: dict, census: dict, ctx: dict[str, tuple[str, ...]],
                   fallback: dict, context: Any = None,
                   semantic: dict | None = None,
                   themes: dict | None = None, *,
                   assistant_name: str = DEFAULT_ASSISTANT_NAME) -> tuple[dict, int, bool]:
    """把模型回包拼到兜底骨架上：逐句过闸，过不了的那一句换兜底句（不整份连坐）。

    回 `(结果, 被采信的字段数, 是否存在字段类型结构问题)`；英文实例走同一套闸，只换长度口径。
    """
    language = census_language(census)
    cap = INSIGHT_CAP_EN if language == "en" else INSIGHT_CAP
    pool = _pool(census)
    allowed_keys = evidence_index(census)
    quotes = _quote_pool(census, ctx, context)
    quote_pool = _verified_prompt_quotes(census, ctx, context, themes=themes)
    fact_view = _facts(census, semantic or {}, ctx, context)
    has_project = bool(fact_view["project"])
    language_terms = _angle_language_terms(census, fact_view)
    strict = _strict_identity(census, semantic)
    project_count = (_int(census, "projects", "count") if strict else None)
    out = {
        "skin": fallback["skin"],
        "card_badge": fallback["card_badge"],
        "subtitle": fallback["subtitle"],
        "golden_quote": fallback["golden_quote"],
        "golden_quote_source": fallback.get("golden_quote_source", ""),
        "verdict_title": fallback["verdict_title"],
        "insights": [dict(item) for item in fallback["insights"]],
        "angle": fallback["angle"],
        "angle_title": fallback["angle_title"],
        "engine": fallback.get("engine", "offline"),
        "letter": fallback.get("letter", ""),
        "letter_preview": fallback.get("letter_preview", ""),
        "letter_salutation": fallback.get("letter_salutation", LETTER_SALUTATION.get(language, LETTER_SALUTATION["zh"])),
        "letter_signoff": fallback.get("letter_signoff") or _letter_signoff(census, language, assistant_name),
        "letter_date_label": fallback.get("letter_date_label") or _report_date_label(census, language),
    }
    used = 0
    structural_issue = False
    for field_name in ("card_badge", "verdict_title", "golden_quote", "letter"):
        if field_name in payload and not isinstance(payload.get(field_name), str):
            structural_issue = True
    clean_letter = _clean_letter(payload.get("letter"), language)
    letter_ok = bool(clean_letter) and _letter_ok(
        clean_letter, language, census=census, context=context, allowed_terms=language_terms,
        quote_pool=quote_pool)
    if letter_ok:
        meta = _letter_meta(clean_letter, language, payload.get("letter_preview"),
                            census=census, assistant_name=assistant_name,
                            context=context, allowed_terms=language_terms, quote_pool=quote_pool)
        out.update(meta)
        out["engine"] = "llm"
        used += 1
    raw_rows = payload.get("insights")
    if "insights" in payload and not isinstance(raw_rows, list):
        structural_issue = True
    if isinstance(raw_rows, list):
        for item in raw_rows:
            if not isinstance(item, dict):
                structural_issue = True
                continue
            if "text" in item and not isinstance(item.get("text"), str):
                structural_issue = True
            if "evidence" in item and not isinstance(item.get("evidence"), (str, list, tuple)):
                structural_issue = True
    if letter_ok:
        out["card_badge"] = out["verdict_title"] = ""
        out["golden_quote"] = out["golden_quote_source"] = ""
    else:
        badge = localization.format_prose(
            str(payload.get("card_badge") or payload.get("verdict_title") or "").strip(), normalize_report_copy)
        badge_claim = (_project_claim_reason(badge, language, count=project_count,
                                             quote_pool=quote_pool) if strict
                       else ("" if has_project
                             else _project_claim_reason(badge, language, quote_pool=quote_pool)))
        if (_badge_ok(badge, pool, language, census=census, allowed_terms=language_terms,
                      quote_pool=quote_pool)
                and not badge_claim
                and _bill_claim_ok(badge, census)
                and _project_count_claim_ok(badge, census, quote_pool=quote_pool)):
            out["card_badge"] = badge
            out["verdict_title"] = badge
            used += 1
        quote = normalize_report_copy(str(payload.get("golden_quote") or "").strip())
        if _pool_quote(quote, quotes, language):
            out["golden_quote"] = quote
            out["golden_quote_source"] = QUOTE_SOURCE_USER   # 只有逐字落在原话池里的才算「他说的话」
            used += 1
    taken = {str(item.get("text") or "") for item in out["insights"]}
    rows = raw_rows
    for index, row in enumerate(rows if isinstance(rows, list) else []):
        if index >= INSIGHT_COUNT or not isinstance(row, dict):
            continue
        # 模型写的句子同样走 `_insight`：排版先归一（`$76,092账单` → `$76,092 账单`），
        # 再判口头禅起句 / 夸张收尾；命中就整句不放行，槽位留兜底句（不做删词式修补）。
        text, reason = _insight(row.get("text"), language, allowed_terms=language_terms, quote_pool=quote_pool)
        if not reason and (not has_project or strict):
            reason = _project_claim_reason(text, language,
                                           count=project_count if strict else None,
                                           quote_pool=quote_pool)
        if not reason and (not _bill_claim_ok(text, census)
                           or not _project_count_claim_ok(text, census, quote_pool=quote_pool)):
            reason = "金额 / 项目数量与结构化数据不符"
        if not reason and _fact_claim_reason(text, census, quote_pool=quote_pool):
            reason = "数字 / 单位 / 指标与结构化数据不符"
        raw_keys = _model_evidence(row.get("evidence"), allowed_keys)
        if not has_project and _project_evidence_keys(raw_keys):
            reason = reason or "无具名项目却引用项目证据"
        keys = _model_evidence(raw_keys, allowed_keys)
        if not reason and keys and _fact_claim_reason(text, census, evidence=keys,
                                                       quote_pool=quote_pool):
            reason = "证据路径与本句指标不一致"
        if (reason or not keys
                or not _text_ok(text, pool, cap, language, census=census,
                                allowed_terms=language_terms, quote_pool=quote_pool) or text in taken):
            log.debug("模型写的第 %d 句 insight 过不了闸（%s / 依据 / 数字 / 措辞 / 雷同），整句换兜底句",
                      index + 1, reason or "无原因记录")
            continue
        out["insights"][index] = {"text": text, "evidence": keys}
        taken.add(text)
        used += 1
    return out, used, structural_issue


def _stitch(payload: dict, census: dict, ctx: dict[str, tuple[str, ...]],
            fallback: dict, context: Any = None,
            semantic: dict | None = None) -> tuple[dict, int]:
    """汇总入口：只返回 `(拼装结果, 被采信槽数)`；结构问题由 `_stitch_detail` 提供。"""
    out, used, _structural = _stitch_detail(payload, census, ctx, fallback, context, semantic)
    return out, used


# ---------------------------------------------------------------- 对外
def build(census: dict, skin: str = "", call: Callable[[str], Any] | None = None,
          semantic: dict | None = None, context: Any = None, *, themes: dict | None = None,
          narrative: dict | None = None,
          assistant_name: str = DEFAULT_ASSISTANT_NAME) -> dict:
    """P5 的视角块（契约 v4.2 §3.1）：

    `{"skin","card_badge","subtitle","golden_quote","verdict_title","insights":[{"text","evidence"}×3],
      "golden_quote_source","angle","angle_title","engine"}`

    - `skin` 不在四套里（或传空）→ 按 census 重新 `match()`；它只控视觉，绝不上屏；
    - `card_badge` 是这个人专属的 6–12 字称号，`verdict_title` 与它同值；
    - `golden_quote` + `golden_quote_source`：`user` = 逐字引自他的原话，`fact` = 他数据里的事实句兜底，
      空串 = 连事实都没有（渲染层整块隐藏，事实句绝不许用引号装成他说的话）；
    - `call` 给的是「Prompt 文本 → 模型回包（字符串或 dict）」，回包解不开 / 逐句过闸全落空 → 整份退回
      确定性模板，`engine="offline"`；只要有一句被采信，`engine="llm"`（渲染文案里不出现 `engine`）；
    - `context` 是 `FamiliarContext`（§6.2 软依赖）：给了就让称号与洞察吃 portrait / goals / project_names，
      None / 空 / 取数异常一律退化成纯 census 口径，不抛；
    - 空盘不问模型：没有事实可写，编不得。
    - 非空盘回包为空 / 截断 / 无法解析出阶段结构时，至多补两次聚焦格式请求（关闭底层重试）；已解析对象
      仍逐槽过闸，坏槽退回确定性模板，不触碰其他阶段。
    - 返回仍是同一映射形状；阶段摘要挂在 `StageDocument` 属性上，用 `llm.stage_diagnostic(doc)` 或
      `llm.take_stage_diagnostic(doc)` 读取，不进入公开 dict / HTML。
    """
    census = census if isinstance(census, dict) else {}
    semantic = semantic if isinstance(semantic, dict) else {}
    skin = _norm_skin(skin, census)
    ctx = _context_signals(context)
    fallback = _offline(census, skin, semantic, ctx, context, assistant_name=assistant_name)
    if call is None or _is_empty(census):
        reason = "no_material" if _is_empty(census) else "not_configured"
        return llm.attach_stage_diagnostic(
            fallback, llm.skipped_stage_diagnostic("angles", reason))
    payload, diagnostic = _run_stage(census, skin, semantic, context, call, ctx,
                                      themes=themes, narrative=narrative, assistant_name=assistant_name)
    if payload is None:
        return llm.attach_stage_diagnostic(fallback, diagnostic)
    merged, used, structural_issue = _stitch_detail(
        payload, census, ctx, fallback, context, semantic, themes=themes,
        assistant_name=assistant_name)
    language = census_language(census)
    last_rejection = last_rejection_detail = ""
    if diagnostic.get("parse_result") == "ok" and used == 0:
        fact_view = _facts(census, semantic or {}, ctx, context)
        language_terms = _angle_language_terms(census, fact_view)
        quote_pool = _verified_prompt_quotes(census, ctx, context, themes=themes)
        repair_round = 0
        format_retry_used = False
        while used == 0 and diagnostic.get("parse_result") == "ok":
            clean_letter = _clean_letter(payload.get("letter"), language) if isinstance(payload, dict) else ""
            if clean_letter:
                rejection, rejection_detail = _letter_rejection_detail(
                    clean_letter, language, census=census, context=context,
                    allowed_terms=language_terms, quote_pool=quote_pool)
            else:
                rejection, rejection_detail = "missing_letter", ""
            # 语言诊断可能含有用户原话，只传给修复提示，不写入两处日志。
            last_rejection = rejection
            last_rejection_detail = (f"{len(rejection_detail)} chars for repair"
                                     if rejection == "language" else rejection_detail)
            # 最后一份回复也要记录它自己的拒因，不再发起修复。
            if repair_round >= 2:
                break
            repair_round += 1
            log.info("视角文案第 %d 轮未过闸（reason=%s detail=%s），发起针对性语义修复",
                     repair_round, rejection or "unknown", last_rejection_detail or "-")
            repair_prompt_text = _letter_repair_prompt(
                census, skin, semantic, context, ctx, themes=themes, narrative=narrative,
                assistant_name=assistant_name, rejection=rejection, detail=rejection_detail)
            try:
                raw = llm.invoke_stage_call(call, repair_prompt_text, retry=True)
            except (TypeError, ValueError, KeyError, IndexError, AttributeError, RuntimeError,
                    OSError, StopIteration) as error:
                diagnostic["finish_reason"] = llm.call_finish_reason(call)
                diagnostic["body_length"] = 0
                diagnostic["parse_result"] = "not_attempted"
                diagnostic["fallback_reason"] = (
                    "privacy_denied" if llm.is_privacy_error(error) else "service_error")
                log.warning("视角文案语义修复调用失败（%s），保持 fail-closed", type(error).__name__)
                break
            diagnostic["finish_reason"] = llm.call_finish_reason(call)
            diagnostic["body_length"] = llm.stage_body_length(raw)
            error_kind = llm.call_error_kind(call) if raw is None else None
            if error_kind:
                diagnostic["parse_result"] = "not_attempted"
                diagnostic["fallback_reason"] = (
                    "privacy_denied" if "privacy" in error_kind.lower() else "service_error")
                log.warning("视角文案语义修复调用失败（%s），保持 fail-closed", error_kind)
                break
            detail = llm.stage_parse_detail(raw, "angles")
            diagnostic["parse_result"] = str(detail.get("parse_result") or "not_attempted")
            repaired = detail.get("data") if isinstance(detail.get("data"), dict) else None
            if repaired is None:
                reason_code = diagnostic["parse_result"]
                if (reason_code in {"empty_body", "truncated", "invalid_json", "schema_mismatch"}
                        and not format_retry_used):
                    format_retry_used = True
                    repair_round -= 1
                    try:
                        raw = llm.invoke_stage_call(
                            call,
                            _repair_prompt(census, skin, semantic, context, ctx, themes=themes,
                                           narrative=narrative, assistant_name=assistant_name),
                            retry=True)
                    except (TypeError, ValueError, KeyError, IndexError, AttributeError,
                            RuntimeError, OSError, StopIteration) as error:
                        diagnostic["finish_reason"] = llm.call_finish_reason(call)
                        diagnostic["body_length"] = 0
                        diagnostic["parse_result"] = "not_attempted"
                        diagnostic["fallback_reason"] = (
                            "privacy_denied" if llm.is_privacy_error(error) else "service_error")
                        log.warning("视角文案语义修复的格式重试失败（%s），保持 fail-closed",
                                    type(error).__name__)
                        break
                    diagnostic["finish_reason"] = llm.call_finish_reason(call)
                    diagnostic["body_length"] = llm.stage_body_length(raw)
                    error_kind = llm.call_error_kind(call) if raw is None else None
                    if error_kind:
                        diagnostic["parse_result"] = "not_attempted"
                        diagnostic["fallback_reason"] = (
                            "privacy_denied" if "privacy" in error_kind.lower() else "service_error")
                        log.warning("视角文案语义修复的格式重试失败（%s），保持 fail-closed", error_kind)
                        break
                    detail = llm.stage_parse_detail(raw, "angles")
                    diagnostic["parse_result"] = str(detail.get("parse_result") or "not_attempted")
                    repaired = detail.get("data") if isinstance(detail.get("data"), dict) else None
                    if repaired is None:
                        diagnostic["fallback_reason"] = detail.get("fallback_reason")
                        break
                else:
                    diagnostic["fallback_reason"] = detail.get("fallback_reason")
                    break
            payload = repaired
            merged, used, structural_issue = _stitch_detail(
                payload, census, ctx, fallback, context, semantic, themes=themes,
                assistant_name=assistant_name)
    if diagnostic.get("parse_result") == "ok":
        diagnostic["accepted_slots"] = used
        payload_letter = _clean_letter(payload.get("letter"), language) if isinstance(payload, dict) else ""
        letter_accepted = bool(payload_letter) and merged.get("letter") == payload_letter
        expected = (1 if letter_accepted
                    else 1 + INSIGHT_COUNT + (1 if _quote_pool(census, ctx, context) else 0))
        if structural_issue:
            diagnostic["fallback_reason"] = "schema_mismatch"
        elif used < expected:
            diagnostic["fallback_reason"] = "fact_rejected"
        else:
            diagnostic["fallback_reason"] = None
    if not used:
        fail_why = "结构不符" if structural_issue else "事实 / 依据未通过"
        if not structural_issue and diagnostic.get("parse_result") == "ok" and last_rejection:
            fail_why += f": {last_rejection}"
            if last_rejection_detail:
                fail_why += f" ({last_rejection_detail})"
        log.warning("视角文案没有一句过闸（%s），整份退回确定性模板", fail_why)
        return llm.attach_stage_diagnostic(fallback, diagnostic)
    merged["engine"] = "llm"
    return llm.attach_stage_diagnostic(merged, diagnostic)
