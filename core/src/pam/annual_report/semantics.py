# 语义 Summary（CONTRACT v3.3 §5 + v4.2 §3）：把 census 里人看不懂的目录名与首句，换成一眼秒懂的项目名 / 任务名。
# v4.2 的三级命名漏斗（契约 §3 / 架构 4）：L1 = FamiliarContext 里用户自己的项目名（最高优先，模型不许覆盖）；
#   L2 = census 实采的每个项目 6–10 条真人首句 + 仓库名归纳；L3 = 没有正文语料时只认仓库名，一个字都不编。
# 口径：
#   - 送模型的素材只三样：Top 6 目录的「目录名」（**绝不送 cwd**——路径里就带用户名）+ 每个目录 3–5 条用户首句，
#     再加最忙日 / 最晚凌晨的日期、时刻与那一块的原话；素材里没有的东西（公司、行业、技术栈）一律不许补；
#   - `call=None` 或模型失败 → 确定性兜底：`privacy.project_name` 的人话化（去 `_` / `-`、丢纯哈希段、首字母大写）
#     再并进从首句里数出来的高频动作词（familiar + 发版 → `Familiar 发版相关`），quote 走 `privacy.clean` 后截 60 字；
#   - 模型回包逐条过闸：名字要像人话中文、8–16 字量级、不含用户名 / 绝对路径 / `Project A` / 内部键名 / 禁用词；
#     quote 必须是素材里的原话照抄（对不上就不采信）。过不了闸的那一条单独退回兜底，不连坐整份结果；
#   - 输出里 `cwd` 原样留着当键（渲染不展示），家目录用户名绝不进任何展示字段。
#
# v5 G2（轻度单工具用户不许裸奔）：只有一个通用目录（字面叫 `project`）的用户，项目侧会被命名闸整条剔掉，
#   `projects` 允许为空；这时「有没有证据」不能只数项目首句 —— `census.prompt_pool` 里 ≥2 条真人原话同样算证据
#   （他把主题命名交给模型那一层），模型被问过且回了可解析 JSON 就记 `engine = llm`，不再整份掉 `offline`。
from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import unicodedata
from typing import Any, Callable

from . import localization, privacy
from . import llm
from .types import PROJECT_IDENTITY_SCHEMA, census_language, to_json

log = logging.getLogger("pam.annual_report.semantics")

PROJECT_CAP = 6          # 只给 Top 6 个目录（CONTRACT v3.3 §5）
QUOTES_MAX = 10          # 每个项目最多送 10 条（再多只是同一件事的重复，白烧 token）
SAMPLES_PER_PROJECT = QUOTES_MAX  # 送模型的单项目首句上限（Wave 2 的 projects.top[].quotes 按这个上限采）
CONTROL_CMD_MAX = 12     # 控制命令判定：整条不超过 12 字（「撤回刚才的停止指令」那种），长的留给动作词闸
PIN_CONFIDENCE = 3       # L1 名字命中素材的门槛：拉丁词 ≥3 个字母 / 中文 ≥2 个字
DAY_SAMPLES = 3          # 最忙日最多 3 条，凌晨只取入选事件
SAMPLE_CHARS = 80        # 送模型的单条首句截断
QUOTE_CHARS = 60         # 展示用原话截断（CONTRACT v3.3 §5）
NAME_CAP = 24            # 名字上限：8–16 字 + 英文产品名，留一档容错
NAME_MIN = 4             # 短于这个长度基本是分词碎片，不认
BASE_CAP = 18            # 兜底底名上限，给「与发版相关」留位置
NAME_TARGET = 22         # 兜底名字的目标长度：先试两个动作词，超了就减到一个
POOL_MIN = 2             # 原话池门槛：少于 2 条真人原话撑不起「把主题命名交给模型」（G2 的第二个证据来源）
POOL_MAX = 40            # 送模型的原话池上限（再多只是同一件事的重复，白烧 token）

LAST_RESORT = "一项不便署名的活儿"
HOME_FALLBACK = "家里的零散折腾"  # 家目录本身（basename 就是用户名）不能拿来当名字
DEFAULT_BUSIEST = "当天的事"
DEFAULT_NIGHT = "凌晨的事"

# ---- 英文实例（`census.language == "en"`）的并行系统文案 ----
# 中文常量一个字不改：英文只在 `build()` / `prompt()` 里按 census.language 选，中文实例行为保持原样。
# 英文名字按**字符**卡（中文按字卡），上限对齐主题标题的 24 字：兜底名不把 P4 标题撑到被截成半句。
NAME_CAP_EN = 56             # 模型名上限（英文 2–8 个词；留一档给产品名）
NAME_TARGET_EN = 24          # 兜底名目标长度：最多一个动作词 + 底名，保证主题标题不被截成半句
BASE_CAP_EN = 20             # 英文底名上限：给动作词 / 「tinkering」留位置
LAST_RESORT_EN = "An unnamed piece of work"
HOME_FALLBACK_EN = "Home-directory tinkering"  # 家目录本身（basename 就是用户名）不能拿来当名字
_WIDE_SKIP = frozenset({HOME_FALLBACK, HOME_FALLBACK_EN})  # 本身就是宽说法的底名，不再接尾巴
DEFAULT_BUSIEST_EN = "The day's work"
DEFAULT_NIGHT_EN = "Late-night work"
# 动作词的中文标签 → 英文标签（顺序、命中词表与 `_ACTIONS` 完全一致，不另开第二套识别逻辑）
_ACTION_LABELS_EN = {
    "发版": "release", "文档": "docs", "重构": "refactor", "排障": "debug", "测试": "tests",
    "部署": "deploy", "数据": "data", "改页面": "frontend", "接模型": "model",
}

# CONTRACT §0.4 的禁用词 + §0.3 去防御化时要删掉的措辞：任何展示字段出现即作废
BANNED = (
    "AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式",  # annual-words: ignore 过滤表/反例必须列举这些词，否则模型不知道要避开
    "含估算来源", "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour",  # annual-words: ignore 过滤表/反例必须列举这些词，否则模型不知道要避开
    "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单",  # annual-words: ignore v4.2 §3.2 新增禁用词，过滤表必须列举
    "会话",  # annual-words: ignore v4.2 §3.2：展示文本一律改 Session 或人话（对话 / 场），过滤表必须列举
    "某个凌晨的一次求助",  # §0.3 明令删掉的防御化措辞
)

# 首句里认「动作」的词表：(人话动作名, 命中词)。用来给兜底名字补一个动宾结构。
_ACTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("发版", ("发版", "发布", "打包", "上线", "release", "ship", "publish")),
    ("文档", ("文档", "说明", "readme", "手册", "writing")),
    ("重构", ("重构", "refactor", "拆分", "清理")),
    ("排障", ("报错", "报错日志", "异常", "崩溃", "失败", "bug", "traceback", "修复")),
    ("测试", ("测试", "单测", "用例", "pytest", "test")),
    ("部署", ("部署", "docker", "服务器", "deploy", "ci")),
    ("数据", ("数据", "统计", "报表", "指标", "分析")),
    ("改页面", ("页面", "样式", "css", "前端", "组件", "布局")),
    ("接模型", ("模型", "提示词", "prompt", "llm", "推理")),
)

_CJK = re.compile(r"[\u4e00-\u9fff]")
# 点号键名：两边至少一边带下划线才算内部键（`Familiar.io` 这种产品名不算）
_KEY_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*")
_PROJECT_CODE = re.compile(r"(?i)\bproject\s*[A-Z0-9]\b")
_MATERIAL_ID_RE = re.compile(r"(?i)(?<![A-Za-z0-9])(?:p|d|n)[1-9]\d*(?![A-Za-z0-9])")
_BAD_CHARS = re.compile(r"[/\\@<>|]")
# 目录名里的纯结构词（worktree / 仓库 / 临时目录这类）：对「在做什么」没有一丝信息量，人话化前先摘掉
_STRUCTURAL_SEGS = frozenset({"wt", "worktree", "repo", "git", "tmp", "temp", "checkout", "clone", "master", "main"})
# 同一仓库的多级子目录：短名前缀多出来的这一段里要有这些结构词，才敢判定「是同一仓库的子目录」
_SUBDIR_MARKERS = frozenset({"wt", "worktree", "worktrees", "tmp", "temp", "checkout", "clone", "bak", "copy"})

# ---- 契约 v4.2 §3.3：进提示词的正文先过硬过滤 ----
# 这些片段在真机语料里到处都是：`Another Claude session sent a message: …` 是别的 Agent 的派单、
# `<system-reminder>…` 与 `<!-- 变量：…` 是宿主 / 文档注入、`用户要求：**…` 是被截断的派单标题、
# `## …` 是文档标题。它们进了项目名或原话，就是把别人的模板印在用户自己的年终总结上——所以在这层丢，不指望模型自觉。
_INJECT_ANY = re.compile(
    r"(?i)(another\s+(?:[\w.\-]+\s+)?(?:claude|codex|gemini|agent|assistant|session|instance|worker)\s+sent\s+a\s+message"
    r"|<\s*/?\s*(?:system-reminder|task-notification|tool_result|tool-result)\b"
    r"|<!--\s*(?:出处|变量|annual-words)"
    r"|conversation\s+transcript|^\s*message\s+type\s*:|^\s*sender\s*:"
    r"|background\s*\(\s*from\s+the\s+session)", re.I | re.M)
_MD_FRAGMENT = re.compile(
    r"(?m)(?:用户要求\s*[:：]\s*\*\*|^\s{0,3}#{1,6}\s|\*\*|\|\s*:?-{2,}|^\s*[-*+]\s+\*\*|```|~~~|^\s*\|)")
_CONTROL_CMD = re.compile(r"^\s*(?:撤回|撤销|取消|停止|中断|暂停|重来|恢复|别停|停一下|先停|放弃|跳过|重置)")
_CODE_SHAPE = re.compile(
    r"(?m)(?:^\s{0,4}(?:[{}\[<]|def\s|class\s|import\s|from\s+\w+\s+import|function\s|const\s|let\s|var\s|fn\s|pub\s+fn)"
    r"|\$\(|\|\s*[a-z]+\s|&&|\bgit\s+(?:diff|status|log|commit|push|clone)\b)")
# 闸 2 的补漏（v4.2 §3.3）：命令行整行（`sed -n 1,20p 那条日志贴给我` 这种既是命令又夹着人话的写法），
# 纯代码 / 堆栈之外的运维动作同样不是「他这一年干了什么」的证据
_SHELL_CMD = re.compile(
    r"(?im)^\s*(?:sudo|curl|wget|git|npm|pnpm|yarn|npx|pip|pip3|python|python3|node|bash|zsh|sh|sed|awk|grep|"
    r"ls|cat|tail|head|echo|export|cd|rm|cp|mv|mkdir|chmod|chown|docker|kubectl|ssh|scp|rsync|brew|make|"
    r"pytest|ruff|mypy|ffmpeg|systemctl)\s+[-./~$'\"A-Za-z0-9]"
    r"|&&|\|\||\$\(|2>&1|>>|^\s*[$#>]\s")
_TRACE_SHAPE = re.compile(
    r"(?m)(?:^\s*Traceback\s+\(most\s+recent\s+call\s+last\)|^\s*at\s+[\w.$]+\(|^\s*File\s+\""
    r"|^\s*\w*(?:Error|Exception):)")
_BARE_URL = re.compile(r"(?i)^\s*(?:https?|ftp|file)://\S+\s*$")
_BARE_PATH = re.compile(r"(?i)^\s*(?:(?:/[\w.\-]+){2,}/?|~/[\w.\-/]+|[A-Za-z]:[\\/][\w.\\\-/]+)\s*$")
_BARE_HASH = re.compile(r"^\s*(?:[0-9a-f]{7,}|\d{6,})\s*$", re.I)
_PROJECT_COUNT_RE = re.compile(r"(?i)([0-9]+|[一二两三四五六七八九十]+)\s*(?:个)?\s*项目|\b([0-9]+|one|two|three|four|five|six|seven|eight|nine|ten)\s+projects?\b")
_ZH_COUNT = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_EN_COUNT = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_PLACEHOLDER_TOKEN = re.compile(
    r"(?i)(?:[\[【<（(][^\]】>）)]*?"
    r"(?:已?隐去|已?脱敏|已?遮蔽|已?隐藏|已?移除|redacted|masked|hidden|removed|omitted|password\s+removed|code\s+removed)"
    r"[^\]】>）)]*?[\]】>）)])"
    r"|(?:已隐去|已脱敏|已遮蔽|已隐藏|已移除|\bredacted\b|\bmasked\b|\bremoved\b|\bomitted\b)"
)


# ---------------------------------------------------------------- 小工具


def _home_name() -> str:
    """当前用户的家目录名（= 用户名）：判据只有 privacy 那一份（`home_user`），这里不抄第二份。"""
    return privacy.home_user()


def _base_of(raw: Any) -> str:
    """cwd → 末级目录名：三平台都认（/Users/x/proj、C:\\work\\proj、尾部带斜杠）。"""
    p = str(raw or "").strip().strip("\"'").replace("\\", "/").rstrip("/")
    return p.rsplit("/", 1)[-1].strip() if p else ""


def _clip(text: Any, limit: int = QUOTE_CHARS) -> str:
    """压空白 + 截断：截了就补一个省略号，但整串仍不超过 limit 个字。"""
    t = " ".join(str(text or "").split())
    if len(t) <= limit:
        return t
    return t[: max(0, limit - 1)].rstrip() + "…"


def _as_int(value: Any) -> int:
    """会话数：模型 / census 给的可能是 str / float / None，一律落到 int（坏值当 0）。"""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


# 只替换独立品牌词，保留路径、域名和内部标识；千位分隔符和英文逗号不动。
_LEGACY_PRODUCT_NAMES = tuple(json.loads((Path(__file__).resolve().parents[1] / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"])
_PRODUCT_ALIAS = re.compile(r"(?<![A-Za-z0-9_./@+\\-])(?:" + "|".join(re.escape(n) for n in _LEGACY_PRODUCT_NAMES) + r")(?=\.(?:\s|$)|[^A-Za-z0-9_./@+\\-]|$)", re.I)
_COPY_CJK = r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]"
_CJK_COMMA = re.compile(rf"(?<={_COPY_CJK})[ \t]*,[ \t]*|[ \t]*,[ \t]*(?={_COPY_CJK})")
BROKEN_PATH = re.compile(r"(?:[）)]|\.{3,}|…)\s*[/\\]")
# 能统计的是对话数，不能由此推断被拆分的问题数。
_FRACTION = r"(?:\d+(?:\.\d+)?[%％]|[一二三四五六七八九十]+分之[一二三四五六七八九十]+|一半|[一二三四五六七八九]成)"
_QUESTION_SHARE = re.compile(
    rf"{_FRACTION}\s*的?\s*(?:用户|你提出的|你问的)?(?:问题|提问|请求)"
    rf"|(?:问题|提问|请求)(?:中|里|的|有|占|约|大概|大约|[，,\s])*{_FRACTION}"
    r"|(?:\d+(?:\.\d+)?%|quarter|half|third)\s+of\s+(?:your\s+|the\s+|all\s+)?(?:questions|requests|prompts)\b", re.I)
_RECENT_CLOCK = re.compile(
    r"(?:最近一次|最后一次|最近那次|most recent|last time)[^。！？\n]{0,24}\d{1,2}[:：]\d{2}", re.I)
_TIME_SHARE = re.compile(
    rf"{_FRACTION}\s*的?\s*(?:全部|总共|总)?(?:活跃|使用|工作|在线|对话|聊天)?(?:总)?(?:时间|时长|天数|日子)"
    rf"|(?:时间|时长|天数|活跃日)(?:[中里的有占比了约是为到达用在周末，,：:\s]|大概|大约)*{_FRACTION}"
    r"|(?:\d+(?:\.\d+)?%|quarter|half|third)\s+of\s+(?:your\s+|the\s+|all\s+)?"
    r"(?:(?:active|working|online|chat|conversation)\s+)?(?:time|hours|duration|days)\b"
    r"|\b(?:time|hours|duration|active days)\b[^.,;!?%]{0,24}\d+(?:\.\d+)?%", re.I)


def report_metric_error(text: str) -> str:
    """数字即使在事实清单里，也不能更换分母或将年度最晚写成最近一次。"""
    if _QUESTION_SHARE.search(text):
        return "subagent_share"
    if _RECENT_CLOCK.search(text):
        return "night_clock"
    for sentence in re.split(r"[。！？；!?\n;]|\.(?!\d)", text):
        if re.search(r"周末|weekends?\b", sentence, re.I) and _TIME_SHARE.search(sentence):
            return "weekend_share"
    return ""


def normalize_report_copy(text: str, *, language: str = "zh") -> str:
    """英文中的汉字可能来自真实专名，不能把名称里的半角逗号换成全角。"""
    text = _PRODUCT_ALIAS.sub("Familiar", text)
    return text if language == "en" else _CJK_COMMA.sub("，", text)


def _normalize(value: Any) -> str:
    """展示文案的归一化：压空白 → privacy.scrub_text（值级脱敏 + 用户名换「我」）→ 去首尾引号与标点。"""
    t = normalize_report_copy(privacy.scrub_text(" ".join(str(value or "").split())))
    return t.strip(" \t\"'`“”‘’·-—:：,，.。!！?？").strip()


def _banned(text: str) -> bool:
    """有没有踩禁用词（中英混排，一律小写比）。"""
    low = str(text or "").lower()
    return any(word.lower() in low for word in BANNED)


def _sample_ok(text: str) -> bool:
    """一条真人首句能不能进素材（契约 v4.2 §3.3 的硬过滤，代码里做，不靠提示词）。

    挡掉：纯省略号 / 纯标点、脱敏占位、跨 Agent 注入 / 宿主注入标签、Markdown 碎片（`## `、裸 `**`、`用户要求：**`）、
    控制命令（`撤回刚才的停止指令` 这类）、纯代码块 / 报错堆栈 / 只有一条 URL / 绝对路径 / 纯哈希。
    这些进了素材就会被抄成项目名或「原创原话」——宁可从素材里缺席，也不要一键上屏别人的模板。
    v5 U2 再加一条**与采集端同一个判据**：`privacy.is_instruction_like`（子任务派单 / 系统提示 / 工具调用壳 /
    英文自述模板 / 成段规约口气）。`_quote_pool` / `_project_texts` / `_row_quotes` 都走这里，所以 census
    漏过来的模板句（老盘面的缓存、外部拼的 census）在这层还会被挡一次，不必各自再写一份。
    """
    body = " ".join(str(text or "").split())
    if not body:
        return False
    if _only_punctuation(body) or _redaction_placeholder(body):
        return False
    if privacy.is_instruction_like(body):
        return False
    if (_INJECT_ANY.search(body) or _MD_FRAGMENT.search(body) or _SHELL_CMD.search(body)
            or _CODE_SHAPE.search(body) or _TRACE_SHAPE.search(body)):
        return False
    if _BARE_URL.match(body) or _BARE_PATH.match(body) or _BARE_HASH.match(body):
        return False
    return not (_CONTROL_CMD.match(body) and len(body) <= CONTROL_CMD_MAX)


def _only_punctuation(text: str) -> bool:
    """整串只有标点 / 符号 / 空白（含 `…`、`...`、`。。。`、`---`）→ 不是可核实的原话。"""
    body = " ".join(str(text or "").split())
    return bool(body) and all(unicodedata.category(ch)[0] in "PSZ" for ch in body)


def _redaction_placeholder(text: str) -> bool:
    """整串只由脱敏占位与标点组成（`[已隐去]`、`（已隐去的密码）`、`(password removed)` 等）。"""
    body = " ".join(str(text or "").split())
    if not body:
        return False
    rest = _PLACEHOLDER_TOKEN.sub(" ", body)
    return rest != body and (not rest.strip() or _only_punctuation(rest))


def _has_key_name(text: str) -> bool:
    """有没有 JSON 内部键名（tokens.cache_hit_ratio）：点号两侧至少一边带下划线才算。"""
    return any("_" in m.group(0) for m in _KEY_NAME.finditer(str(text or "")))


def _generic_name(text: str) -> bool:
    """是不是「等于没起名」的占位（Project / Unknown / 项目 1 / 杂项 / 未命名 …）。

    判定**只有一份**：`privacy.is_placeholder_project`（census 的 `projects.top` 与主题标题共用它，
    两边分叉的话一边拦住、另一边照旧裸出 `Project`——这正是 16 人画廊里看到的那类残留）。
    这里只多一步「去掉『相关折腾 / 的事』尾巴」的文本归一，再交公共判定。
    """
    body = str(text or "").strip()
    body = re.sub(r"(?:\s*相关(?:折腾)?|\s*的事)$", "", body)
    body = re.sub(r"(?i)\s+tinkering$", "", body)  # 英文兜底尾巴：只去尾巴，不改用户名字
    return privacy.is_placeholder_project(body)


def _material_id_echo(value: Any) -> bool:
    """模型是否把素材里的对位编号（p1 / d1 / n1 之类）当成名字抄了回来。"""
    text = _normalize(value)
    return bool(text and _MATERIAL_ID_RE.search(text))


def _name_ok(text: str, language: str = "zh", *, allow_latin: bool = False) -> bool:
    """一个名字够不够当「人话项目名」：长度、中文、无路径、无用户名、无键名、无禁用词、无 Project A。

    `allow_latin=True` 只给语料里权威登记过的拉丁项目名（Atlas / Phoenix 这类）开口子。
    """
    if language == "en":
        return _name_ok_en(text)
    if not text or not (NAME_MIN <= len(text) <= NAME_CAP):
        return False
    if not _CJK.search(text):  # 纯英文 / 纯分词碎片不是人话
        if not (allow_latin and _HINT_LATIN.search(text)):
            return False
    if _BAD_CHARS.search(text) or _has_key_name(text) or _PROJECT_CODE.search(text):
        return False
    if _banned(text) or _generic_name(text):
        return False
    home = _home_name()
    return not (home and home.lower() in text.lower())


def _name_ok_en(text: str) -> bool:
    """英文实例的模型名 / 兜底名：不要求汉字（否则英文全被挡），其余闸门一条不少。

    允许两种写法：至少一个 ≥3 字母的拉丁词，或一段 ≥2 字的中文——用户自己的中文项目名
    必须能原样保留下来（「不得简单过滤所有中文」）。长度按字符卡，不按汉字数卡。
    """
    if not text or not (3 <= len(text) <= NAME_CAP_EN):
        return False
    if not (_HINT_LATIN.search(text) or _HINT_CJK.search(text)):
        return False
    if _BAD_CHARS.search(text) or _has_key_name(text) or _PROJECT_CODE.search(text):
        return False
    if _banned(text) or _generic_name(text):
        return False
    home = _home_name()
    return not (home and home.lower() in text.lower())


def _accept_name(value: Any, cap: int | None = None, *, language: str = "zh",
                 authoritative: Any = ()) -> str:
    """模型给的名字 → 可用的名字；过不了闸返回空串（调用方退回兜底）。

    `language="en"` 时长上限换成 `NAME_CAP_EN`（英文名字按字符卡），其余判据与中文同一套：
    用户名 / 绝对路径 / 键名 / Project A / 禁用词 / 占位名一律照挡。
    中文实例里，`authoritative` 给出的权威拉丁项目名可以逐字采用。
    """
    limit = cap if cap is not None else (NAME_CAP_EN if language == "en" else NAME_CAP)
    plain = privacy.clean(" ".join(str(value or "").split()))
    home = _home_name()
    if home and len(home) >= 3 and home.lower() in plain.lower():
        return ""  # 名字里点到用户名：整条不采信（不许靠「抹掉」把半句话糊过去）
    t = _normalize(plain)
    if not t:
        return ""
    if len(t) > limit:  # 兜底名字自带上限，模型名字超了就整条不认（宁可平，不要半句）
        return ""
    allowed = {_normalize(item).casefold() for item in (authoritative or ())
               if isinstance(item, str) and _normalize(item)}
    if _MATERIAL_ID_RE.search(t) and t.casefold() not in allowed:
        return ""
    if language == "en" and localization._CJK_RUN.search(t) and not localization.field_language_ok(
            t, language, allowed_terms=authoritative):
        return ""
    return t if _name_ok(t, language, allow_latin=t.casefold() in allowed) else ""


L1_MIN = 2   # L1 名字最短 2 个字符：用户可能就把那个活叫「AI」或「BI」，不拿中文门槛挡他


def _accept_l1(value: Any, cap: int = NAME_CAP) -> str:
    """L1 名字（用户自己在 work_graph / 目标里给这个活起的名字）→ 能上屏的名字。

    与模型名的区别只有一条：**不要求中文**（他可能就叫它 `Familiar` / `Pam`）——
    这条口径是契约 §3 / 架构 4 的「L1 最高优先」得以成立的前提：用户自己的叫法不许被中文闸挡掉。
    仍然挡：用户名 / 绝对路径 / 内部键名 / `Project A` / 禁用词 / 占位名（`Project`、`Unknown`、`杂项`）。
    """
    plain = privacy.clean(" ".join(str(value or "").split()))
    home = _home_name()
    if home and len(home) >= 3 and home.lower() in plain.lower():
        return ""
    t = _normalize(plain)
    if not (L1_MIN <= len(t) <= cap):
        return ""
    if _BAD_CHARS.search(t) or _has_key_name(t) or _PROJECT_CODE.search(t) or _banned(t) or _generic_name(t):
        return ""
    return t if (_CJK.search(t) or _HINT_LATIN.search(t)) else ""


# ---------------------------------------------------------------- L1：FamiliarContext（W07 并行实现）
# 软依赖：`familiar_context` 与本模块并行开发，还没落地时 import 就当没有 L1（L2 / L3 照跑）。
# 只认契约 §6.2 的公开面 `project_names()` / `scrub()` / `allows_path()`，不看别人的私有字段。
try:  # pragma: no cover - 取决于并行 Worker 是否已落盘
    from .familiar_context import FamiliarContext
except (ImportError, AttributeError, TypeError, RuntimeError, OSError, ValueError):  # pragma: no cover
    FamiliarContext = None  # type: ignore[assignment,misc]


def _ctx_call(context: Any, method: str, *args: Any) -> Any:
    """调 FamiliarContext 的一个方法：没这个方法 / 取数报错 / 形状不对一律返回 None（L1 静默缺位）。"""
    if context is None:
        return None
    func = getattr(context, method, None)
    if not callable(func):
        return None
    try:
        return func(*args)
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError, KeyError):
        log.debug("FamiliarContext.%s 取数失败，这次当作没有 L1", method)
        return None


def _ctx_scrub(context: Any, text: Any) -> str:
    """④ 遗忘词：命中的展示文本一律清掉（`scrub` 是 W07 的单一实现处，这里只调不抄第二份）。"""
    body = " ".join(str(text or "").split())
    if context is None:
        return body
    out = _ctx_call(context, "scrub", body)
    return body if not isinstance(out, str) else " ".join(out.split())


def _context_names(context: Any) -> tuple[str, ...]:
    """L1 / 保留视图：优先只取确认项目（history_projects 的模型推断不算）；原 fake context 退回 project_names。"""
    raw = _ctx_call(context, "confirmed_project_names")
    if raw is None:
        raw = _ctx_call(context, "project_names")
    out: list[str] = []
    for item in raw if isinstance(raw, (list, tuple)) else ():
        name = _normalize(_ctx_scrub(context, item))
        if name and name not in out:
            out.append(name)
    return tuple(out)


_HINT_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9]{2,}")
_HINT_CJK = re.compile(r"[\u4e00-\u9fff]{2,}")


def _hint_tokens(name: str) -> tuple[str, ...]:
    """L1 名字拆成线索词：≥3 个字母的拉丁词 + ≥2 个字的中文段（更短的会错配到别人的活上）。"""
    body = str(name or "")
    latin = [m.group(0).lower() for m in _HINT_LATIN.finditer(body)]
    return tuple(latin + [m.group(0) for m in _HINT_CJK.finditer(body)])


def _row_haystack(entry: dict) -> str:
    """一行素材能被 L1 名字命中的全部写法：目录名 / 展示名 / cwd / 去掉分隔符的整串。"""
    parts = [entry.get("token") or "", entry.get("label") or "", entry.get("cwd") or ""]
    flat = re.sub(r"[\s_\-.·/\\]+", "", " ".join(parts)).lower()
    return (" ".join(p for p in parts if p) + " " + flat).lower()


def _hint_score(name: str, entry: dict) -> int:
    """L1 名字与一行素材的匹配强度：命中线索词的最长长度；0 = 没关系。"""
    hay = _row_haystack(entry)
    best = 0
    for token in _hint_tokens(name):
        if len(token) >= PIN_CONFIDENCE and token in hay:
            best = max(best, len(token))
    return best


def _l1_assign(names: tuple[str, ...], entries: list[dict]) -> dict[int, str]:
    """L1 名字 → 素材行下标，按命中长度贪心一对一（宁可漏配，也不把名字安到别人的项目上）。"""
    pairs: list[tuple[int, int, int, str]] = []
    for pos, name in enumerate(names):
        for index, entry in enumerate(entries):
            score = _hint_score(name, entry)
            if score:
                pairs.append((-score, pos, index, name))
    out: dict[int, str] = {}
    used: set[int] = set()
    taken: set[int] = set()
    for _neg, pos, index, name in sorted(pairs):
        if pos in used or index in taken:
            continue
        used.add(pos)
        taken.add(index)
        out[index] = name
    return out


# ---------------------------------------------------------------- 人话化


def _shrink(text: str, cap: int = BASE_CAP) -> str:
    """按整词收短：词多就用空格接，接不下就停（不切半个词，`Pm Deliverable Assets` → `Pm Deliverable`）。"""
    out = ""
    for word in str(text or "").split():
        cand = f"{out} {word}".strip()
        if len(cand) > cap and out:
            break
        out = cand
    return out[:cap].strip()


def _humanize(token: str, language: str = "zh") -> str:
    """目录名 → 人话底名：走 privacy.project_name（去 `_` / `-` / `.`、丢纯哈希与纯数字段、首字母大写），
    再按整词收短到 BASE_CAP。`familiar_core` → `Familiar Core`；`_pm_deliverable_assets` → `Pm Deliverable`。"""
    raw = str(token or "")
    parts = [seg for seg in re.split(r"[_\-.·\s]+", raw) if seg]
    kept = [seg for seg in parts if seg.lower() not in _STRUCTURAL_SEGS] or parts
    cap = BASE_CAP_EN if language == "en" else BASE_CAP
    fallback = "Unnamed directory" if language == "en" else "某个目录"
    return _shrink(privacy.project_name(" ".join(kept)), cap) or fallback


def _action_words(texts: list[str], language: str = "zh") -> list[str]:
    """从首句里数动作词：命中最多的前 2 个（同分按词表顺序，结果确定）。没有命中返回空列表。

    识别词表只有 `_ACTIONS` 一份；英文实例只是把标签换成 `_ACTION_LABELS_EN`，不另写一套匹配。
    """
    hits: list[tuple[int, int, str]] = []
    for order, (label, keys) in enumerate(_ACTIONS):
        low_texts = [str(t).lower() for t in texts]
        count = sum(low.count(key.lower()) for low in low_texts for key in keys)
        if count:
            hits.append((-count, order, label))
    hits.sort()
    labels = [label for _count, _order, label in hits[:2]]
    if language == "en":
        return [_ACTION_LABELS_EN.get(label, label) for label in labels]
    return labels


# 已经是「一整句话」的底名（占位名聚合出来的那行，例如「Claude Code 里的日常」「这一年的随手记录」）：
# 再叠「相关折腾」会变成「Claude Code 里的日常 相关折腾」，读起来像把两句话粘在一起。
_COMPLETE_BASES = ("里的日常", "随手记录")


def _fallback_name(base: str, texts: list[str], *, complete: bool = False,
                   language: str = "zh") -> str:
    """兜底名字：人话底名 + 高频动作词（`Familiar` + 发版 → `Familiar 发版相关`）；没动作词就给一个宽的说法。

    `complete=True`（或底名本身就是一句完整的话）时不再加尾巴：那行的名字是数据层给的整句，
    加「相关折腾」只会让卡片上出现「X 里的日常 相关折腾」这种粘在一起的读法。
    英文实例只换尾巴与动作词（`Familiar Core release` / `Diary tinkering`），底名里的用户原名一个字不动。
    """
    if complete or any(mark in base for mark in _COMPLETE_BASES):
        return base
    if language == "en":
        return _fallback_name_en(base, texts)
    acts = _action_words(texts)
    if acts:
        both = f"{base} {'与'.join(acts)}相关"
        if len(both) <= NAME_TARGET:
            return both
        one = f"{base} {acts[0]}相关"
        if len(one) <= NAME_TARGET:
            return one
        # 挤不下：把底名再收短，给动作词腾出位置（长目录名不该把动作词挤没）
        tight = f"{_shrink(base, NAME_TARGET - 6)} {acts[0]}相关"
        if len(tight) <= NAME_CAP:
            return tight
    if base in _WIDE_SKIP:  # 已经是宽说法（家目录）：别再叠一层
        return base
    wide = f"{base} 相关折腾"
    if len(wide) <= NAME_TARGET:
        return wide
    return f"{_shrink(base, NAME_CAP - 6)} 相关折腾"  # 兜底名必须是中文人话，纯英文底名不加尾巴会被闸挡掉


def _fallback_name_en(base: str, texts: list[str]) -> str:
    """英文兜底名：`{底名} {动作词}`（两个动作词放不下就只留一个），没有动作词用 `tinkering`。

    目标长度压到 24 字符：宁可少一个动作词，也不让 P4 标题被截成 `... release &` 这种半句。
    底名一律保留材料里的人话原名（用户的中文项目名也照留），只补英文的说明尾巴。
    """
    acts = _action_words(texts, language="en")
    if acts:
        both = f"{base} {' & '.join(acts)}"
        if len(both) <= NAME_TARGET_EN:
            return both
        one = f"{base} {acts[0]}"
        if len(one) <= NAME_TARGET_EN:
            return one
        # 挤不下：把底名再收短，给动作词腾出位置（长目录名不该把动作词挤没）
        tight = f"{_shrink(base, NAME_TARGET_EN - len(acts[0]) - 1)} {acts[0]}"
        if len(tight) <= NAME_TARGET_EN:
            return tight
    if base in _WIDE_SKIP:  # 已经是宽说法（家目录）：别再叠一层
        return base
    wide = f"{base} tinkering"
    if len(wide) <= NAME_TARGET_EN:
        return wide
    return f"{_shrink(base, NAME_TARGET_EN - len(' tinkering'))} tinkering"


def _base_name(cwd: str, token: str, language: str = "zh") -> str:
    """底名：`privacy.project_name(cwd)` 的人话化；家目录本身给固定说法，绝不回用户名。"""
    home = _home_name()
    raw = _base_of(cwd) or _base_of(token) or str(token or "")
    fallback = HOME_FALLBACK_EN if language == "en" else HOME_FALLBACK
    if not raw:
        return fallback
    parts = [seg for seg in re.split(r"[_\-.·\s]+", raw) if seg]
    if home:  # 目录名里正好有用户名的那一段：整段摘掉，不换成「我」留半个名字
        parts = [seg for seg in parts if seg.lower() != home.lower()]
    if not parts:  # 整个目录名就是用户名（家目录本身）
        return fallback
    return _humanize(" ".join(parts), language) or fallback


# ---------------------------------------------------------------- git 根归并（契约 v4.2 §3 第 4 条）


def _norm_path(raw: Any) -> str:
    """绝对路径归一化（`/Users/x/a/`、`C:\\a\\b` 都认）；相对路径 / 空串 → 空（拿不到就不比）。"""
    p = str(raw or "").strip().strip("\"'").replace("\\", "/").rstrip("/")
    if p.startswith("/") or re.match(r"^[A-Za-z]:/", p):
        return p
    return ""


def _path_inside(child: str, parent: str) -> bool:
    """child 是不是 parent 的子目录：按路径段比（`/a/site` 不算 `/a/site-old` 的父目录）。"""
    a, b = _norm_path(child), _norm_path(parent)
    if not a or not b or a == b:
        return False
    return a.startswith(b + "/")


def _slug_tokens(text: Any) -> tuple[str, ...]:
    """目录名 → 小写词段（`Familiar147-wt-annual-report` → (familiar147, wt, annual, report)）。"""
    return tuple(seg.lower() for seg in re.split(r"[_\-.·\s]+", str(text or "")) if seg)


def _family_prefix(short: tuple[str, ...], long: tuple[str, ...]) -> bool:
    """同一仓库的多级子目录：短名是长名的词前缀，且多出来的那段里有 worktree / tmp 这类结构词。"""
    if not short or len(short) >= len(long) or long[: len(short)] != short:
        return False
    return any(token in _SUBDIR_MARKERS for token in long[len(short):])


def _same_repo(a: dict, b: dict) -> bool:
    """两行素材是不是同一个仓库（cwd 有父子关系，或目录名是同一个仓 + worktree 后缀）。"""
    if _path_inside(a["cwd"], b["cwd"]) or _path_inside(b["cwd"], a["cwd"]):
        return True
    ta, tb = _slug_tokens(a["token"] or a["label"]), _slug_tokens(b["token"] or b["label"])
    return _family_prefix(ta, tb) or _family_prefix(tb, ta)


def _merge_rows(rows: list[dict]) -> list[dict]:
    """census.projects.top → 归并后的素材行：同一仓库的多级子目录算 1 个项目，Session 数相加。

    `projects.count` 虚高（真盘面 323）是 census 侧的事（Wave 2 修）；这里不重复它的活，只保证
    归纳项目名时不会把同一个仓的根目录与子目录当成两个不同的活。顺序照 census 给的原序，不改。
    """
    # 当前结构化 census：按显式 project_id 聚合，绝不按同名 / 目录名 / 路径相似度把两个项目并成一个。
    if any(isinstance(row, dict) and row.get("project_id") for row in rows):
        grouped: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for row in rows:
            if not isinstance(row, dict) or not row.get("project_id") or row.get("unnamed"):
                continue
            pid = str(row["project_id"]).strip()
            label = str(row.get("name") or "").strip()
            if not pid or not label:
                continue
            if pid not in grouped:
                grouped[pid] = {"project_id": pid, "cwd": "", "token": label, "label": label,
                                "sessions": _as_int(row.get("sessions")), "unnamed": False, "unnamed_label": "",
                                "provenance": row.get("provenance") if isinstance(row.get("provenance"), dict) else {},
                                "row": row, "rows": [row]}
                order.append(pid)
            else:
                entry = grouped[pid]
                entry["sessions"] += _as_int(row.get("sessions"))
                entry["rows"].append(row)
            grouped[pid]["owners"] = [pid, label]
        return [grouped[pid] for pid in order]

    # 旧形状夹具（没有 project_id）：保留历史目录归并仅用于读取原 census 的只读展示；当前 census 永远走上面。
    entries: list[dict] = []
    for row in rows:
        cwd = str(row.get("cwd") or "")
        token = _base_of(cwd) or str(row.get("name") or "")
        label = str(row.get("name") or "")
        owners = [k for k in dict.fromkeys((cwd, token, label, _base_of(cwd))) if k]
        entries.append({"cwd": cwd, "token": token, "label": label, "sessions": _as_int(row.get("sessions")),
                        "unnamed": bool(row.get("unnamed")),
                        "unnamed_label": str(row.get("unnamed_label") or ""),
                        "row": row, "owners": owners})
    parent = list(range(len(entries)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for i in range(len(entries)):
        for j in range(i + 1, len(entries)):
            if find(i) != find(j) and _same_repo(entries[i], entries[j]):
                parent[find(j)] = find(i)
    groups: dict[int, list[dict]] = {}
    for index, entry in enumerate(entries):
        groups.setdefault(find(index), []).append(entry)
    merged: list[dict] = []
    for members in groups.values():
        # 代表行取路径最短的那个（仓库根）：名字、cwd 都以它为准，子目录只贡献 Session 数与首句
        base = min(members, key=lambda e: (len(e["cwd"]) if e["cwd"] else 10 ** 6, len(e["token"]), e["token"]))
        owners: list[str] = []
        for member in members:
            owners += [k for k in member["owners"] if k not in owners]
        merged.append({"cwd": base["cwd"], "token": base["token"], "label": base["label"],
                       "sessions": sum(m["sessions"] for m in members), "owners": owners,
                       "unnamed": any(m.get("unnamed") for m in members),
                       "unnamed_label": next((m.get("unnamed_label") for m in members
                                              if m.get("unnamed") and m.get("unnamed_label")), ""),
                       "rows": [m["row"] for m in members]})
    return merged


# ---------------------------------------------------------------- 素材


def _sample_text(item: Any) -> str:
    """一条素材 → 原话：str 直接用；dict 认 text / quote / sentence / texts[0] 这些常见写法。"""
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        for key in ("text", "quote", "sentence", "first", "message"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value
        for key in ("texts", "samples", "user_texts"):
            value = item.get(key)
            if isinstance(value, list):
                first = next((x for x in value if isinstance(x, str) and x.strip()), "")
                if first:
                    return first
    return ""


def _sample_owner(item: Any) -> tuple[str, str]:
    """一条素材 → (它属于哪个项目, 日期)：census 的 samples / quotes 两种写法都认，取不到就给空串。"""
    if not isinstance(item, dict):
        return "", ""
    owner = item.get("cwd") or item.get("project") or item.get("dir") or ""
    date = item.get("date") or item.get("day") or ""
    return str(owner or ""), str(date or "")


def _dataset_samples(census: dict) -> list[dict]:
    """census 里全盘的首句池：`activity.samples` / `activity.quotes` / 顶层 `samples` / `quotes` 四处的并集。

    形状一律归成 {"owner", "date", "text"}；同一句（同属主 + 同文本）只留第一次出现的；
    §3.3 点名的脏输入（注入 / Markdown 碎片 / 控制命令 / 代码与报错 / URL / 路径 / 纯哈希）在这里就丢。
    """
    raw: list[Any] = []
    activity = census.get("activity")
    for holder in (activity, census):
        if not isinstance(holder, dict):
            continue
        for key in ("samples", "quotes"):
            block = holder.get(key)
            if isinstance(block, list):
                raw.extend(block)
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in raw:
        text = privacy.clean(_sample_text(item))
        text = " ".join(text.split())
        if not text or not _sample_ok(text):
            continue
        owner, date = _sample_owner(item)
        key = (owner.lower(), text)
        if key in seen:
            continue
        seen.add(key)
        out.append({"owner": owner, "date": date, "text": text})
    return out


def _matches_owner(owner: str, keys: set[str]) -> bool:
    """素材的属主和这个目录对不对得上：cwd 全等、末级目录名相等、或去掉分隔符后相等都算。"""
    if not owner:
        return False
    low = owner.strip().lower()
    base = _base_of(owner).lower()
    flat = re.sub(r"[\s_\-.·]+", "", low)
    return low in keys or base in keys or flat in {re.sub(r"[\s_\-.·]+", "", k) for k in keys if k}


def _top_rows(census: dict) -> list[dict]:
    """census.projects.top 的行（形状不对就当空）。"""
    projects = census.get("projects")
    rows = projects.get("top") if isinstance(projects, dict) else None
    return [row for row in (rows or []) if isinstance(row, dict)]


def _row_quotes(row: dict) -> list[str]:
    """`projects.top[].quotes`（Wave 2 实采的每项目 6–10 条真人首句）→ 原话列表；没有就退老键 `samples`。

    两种写法都认（list[str] / list[{text|quote}]），已有的不重复收。
    """
    out: list[str] = []
    for key in ("quotes", "samples"):
        block = row.get(key)
        if not isinstance(block, list):
            continue
        for item in block:
            text = " ".join(privacy.clean(_sample_text(item)).split())
            if text and text not in out:
                out.append(text)
    return out


def _quote_pool(census: dict) -> list[str]:
    """census 顶层的真人原话池（`prompt_pool` / `corpus`）：G2 里**唯一**还站得住的证据。

    现场：用户全年只在一个通用目录（字面叫 `project`）里干活，项目侧被命名闸整条剔掉，
    素材里"项目首句"一条都没有 —— 但他真的说过的话还在。≥ `POOL_MIN` 条就够把主题命名交给模型
    （`_has_evidence` 的第二个来源），项目列表允许为空。
    §3.3 点名的脏输入（注入 / 模板碎片 / 控制命令 / 命令行 / URL / 路径 / 纯哈希）在这里一律丢。
    """
    out: list[str] = []
    seen: set[str] = set()
    for key in ("prompt_pool", "corpus"):
        block = census.get(key)
        for item in block if isinstance(block, list) else ():
            text = " ".join(privacy.clean(_sample_text(item)).split())
            if not text or text in seen or not _sample_ok(text):
                continue
            seen.add(text)
            out.append(text)
            if len(out) >= POOL_MAX:
                return out
    return out


def _project_texts(entry: dict, dataset: list[dict]) -> list[str]:
    """这个项目的首句池：`quotes` / `samples` 实采优先，再补全盘 samples 里属主对得上的；最多 SAMPLES_PER_PROJECT 条。"""
    keys = {k.lower() for k in entry["owners"]} | {_base_of(k).lower() for k in entry["owners"]}
    texts: list[str] = []
    seen: set[str] = set()

    def push(text: str) -> None:
        t = " ".join(str(text or "").split())
        if not t or t in seen or not _sample_ok(t):
            return
        seen.add(t)
        texts.append(t)

    for row in entry["rows"]:
        for text in _row_quotes(row):
            push(text)
    for item in dataset:
        if _matches_owner(item["owner"], keys):
            push(item["text"])
    return texts[:SAMPLES_PER_PROJECT]


def _prompt_dir(base: str, cwd: str, language: str = "zh") -> str:
    """送模型看的目录名：只有末级目录名，家目录 / 占位名换成说明词——cwd 里带着用户名，绝不外送。

    占位名（`unknown` / `Project` / 纯数字）必须先换掉：喂给模型什么，它就抄什么，
    `Unknown` 上屏正是这条链路上最容易复现的幻觉。英文实例的说明词也跟着目标语言走。
    """
    home = _home_name()
    unnamed = "(unnamed directory)" if language == "en" else "（未命名目录）"
    if not base or (home and base.lower() == home.lower()):
        return "(home directory / scattered)" if language == "en" else "（家目录 / 散落各处）"
    if _generic_name(base) or _BARE_HASH.match(base):
        return unnamed
    return privacy.scrub_text(base) or unnamed


def _day_texts(block: dict, date: str, dataset: list[dict], *, night: bool) -> list[str]:
    """凌晨只采信入选事件的原话。最忙日才可补同日样本。"""
    texts: list[str] = []
    seen: set[str] = set()

    def push(raw: Any) -> None:
        t = " ".join(privacy.clean(_sample_text(raw)).split())
        if t and t not in seen and _sample_ok(t):
            seen.add(t)
            texts.append(t)

    if night:
        push(block.get("text"))
        return texts
    for key in ("text", "quote", "quotes", "samples"):
        value = block.get(key)
        if isinstance(value, list):
            for item in value:
                push(item)
        elif value:
            push(value)
    if date:
        for item in dataset:
            if item["date"] == date:
                push(item["text"])
    return texts[:DAY_SAMPLES]


def _day_block(census: dict, key: str, dataset: list[dict]) -> dict | None:
    """`activity.busiest_day` / `activity.latest_night` → 素材块；没可核实的日期就当没有。

    日期本身是可核实的时间事实：即使原话全是省略号 / 纯标点 / 脱敏占位（已过滤）或项目名为空，
    也保留日期块与空引语，绝不把占位当原话，也不为了凑引语而编。
    """
    activity = census.get("activity")
    block = activity.get(key) if isinstance(activity, dict) else None
    if not isinstance(block, dict):
        return None
    date = str(block.get("date") or "").strip()
    if not date:
        return None
    texts = _day_texts(block, date, dataset, night=key == "latest_night")
    project = "" if block.get("project_unnamed") else str(block.get("project") or "").strip()
    # 兜底原话留全文（不在这儿截）：它还要过「必须能在素材里逐字找到」那道闸，截断会自己把自己判掉
    row: dict[str, Any] = {"id": "d1" if key == "busiest_day" else "n1", "date": date,
                           "texts": texts, "project": project, "fallback_quote": texts[0] if texts else ""}
    if key == "latest_night":
        row["local_time"] = str(block.get("local_time") or "").strip()
    return row


def _material(census: dict, context: Any = None) -> dict:
    """census → 送模型的素材 + 每一条的确定性兜底（cwd 留在素材里当键，绝不进 payload）。

    素材行一律先过 `_merge_rows`（同一仓库的多级子目录算 1 个项目）：不合并就会出现
    `Familiar147-wt-annual-report` 与 `Familiar147` 两条主题抢同一个仓库，Session 数还各算一遍。
    L1（用户自己起的项目名）在这里就钉进每一行：命中的行写 `l1`，模型后面给什么都不许覆盖它。
    """
    dataset = _dataset_samples(census)
    # 聚合行只是零散记录的兜底名，不是可命名项目；原话仍由 quote_pool 进入素材。
    strict = _strict_identity(census)
    entries = [entry for entry in _merge_rows(_top_rows(census)) if not entry.get("unnamed")]
    if strict:
        entries = [entry for entry in entries if entry.get("project_id") and entry.get("label")]
    entries = entries[:PROJECT_CAP]
    language = census_language(census)
    pinned = (_l1_assign(_context_names(context), entries)
              if (entries and context is not None and not strict) else {})
    projects: list[dict] = []
    for index, entry in enumerate(entries, start=1):
        cwd = str(entry.get("cwd") or "")
        token = str(entry.get("token") or "") or _base_of(cwd) or str(entry.get("label") or "")
        texts = _project_texts(entry, dataset)
        if strict:
            label = str(entry.get("label") or "").strip()
            projects.append({"id": f"p{index}", "project_id": str(entry["project_id"]), "cwd": "",
                             "dir": label, "token": label, "label": label, "authoritative_name": label,
                             "sessions": _as_int(entry.get("sessions")), "texts": texts,
                             "provenance": entry.get("provenance") or {}, "l1": "",
                             "fallback_name": label})
            continue
        base = _base_name(cwd, token, language)
        projects.append({"id": f"p{index}", "cwd": cwd, "dir": _prompt_dir(token, cwd, language),
                         "token": token, "label": str(entry.get("label") or ""),
                         "sessions": _as_int(entry.get("sessions")), "texts": texts,
                         "l1": _accept_l1(pinned.get(index - 1)) if pinned else "",
                         "fallback_name": _fallback_name(base, texts,
                                                         complete=False,
                                                         language=language)})
    year = _as_int(census.get("year"))
    projects_meta = census.get("projects") if isinstance(census.get("projects"), dict) else {}
    project_count = (_as_int(projects_meta.get("count"))
                     if "count" in projects_meta else len(projects))
    authoritative_names = tuple(dict.fromkeys(
        str(row.get("name") or "").strip()
        for row in _top_rows(census)
        if not row.get("unnamed") and str(row.get("name") or "").strip()
    ))
    return {"year": year, "language": language, "projects": projects, "quote_pool": _quote_pool(census),
            "strict": strict, "project_count": project_count,
            "authoritative_names": authoritative_names,
            "busiest_day": _day_block(census, "busiest_day", dataset),
            "latest_night": _day_block(census, "latest_night", dataset)}


def _payload(material: dict) -> dict:
    """真正送进 Prompt 的 JSON：只有 id / 目录名 / 会话数 / 截断后的首句，没有 cwd、没有兜底文案。"""
    strict = bool(material.get("strict"))
    project_payload: list[dict[str, Any]] = []
    for row in material["projects"]:
        item: dict[str, Any] = {"id": row["id"], "sessions": row["sessions"],
                                "samples": [_clip(text, SAMPLE_CHARS) for text in row["texts"]]}
        if strict:
            item["name"] = row["authoritative_name"]
        else:
            item["dir"] = row["dir"]
        project_payload.append(item)
    out: dict[str, Any] = {"year": material["year"], "language": material.get("language") or "zh",
                           "projects": project_payload}
    if strict:
        out["project_identity_policy"] = "confirmed_identities_only"
    # 没有具名项目可命名时（G2），把他自己的原话送进去：这是唯一还站得住的素材，不送等于让模型空手猜。
    pool = material.get("quote_pool") or ()
    if not material["projects"] and pool:
        out["quotes"] = [_clip(text, SAMPLE_CHARS) for text in pool]
    for key in ("busiest_day", "latest_night"):
        block = material.get(key)
        if not block:
            continue
        item: dict[str, Any] = {"id": block["id"], "date": block["date"]}
        if key == "latest_night":
            item["local_time"] = block.get("local_time") or ""
        item["samples"] = [_clip(text, SAMPLE_CHARS) for text in block["texts"]]
        out[key] = item
    return out


# ---------------------------------------------------------------- 模型


def _english_prompt_addendum() -> str:
    """英文实例的字段级语言要求：统一由 localization 管理。"""
    return localization.prompt_rules("semantics", "en")


def prompt(material: dict) -> str:
    """渲染语义命名 Prompt：素材 JSON + 年份 + Top 上限 + 每目录首句条数。"""
    from ..prompts import render  # 延迟 import：避免 import 本模块就把提示词加载器拉起来

    text = render("steps/annual_report_semantic", material=normalize_report_copy(to_json(_payload(material))),
                  year=str(material["year"] or ""), max_projects=str(PROJECT_CAP),
                  samples=str(SAMPLES_PER_PROJECT),
                  localization_rules=localization.prompt_rules(
                      "semantics", material.get("language") or "zh"))
    if material.get("language") != "en":
        return text
    reminder = ("Reminder: every project / day / night name must be written in English; `quote` stays "
                "verbatim from `samples` and is never translated. Never echo material IDs such as "
                "p1, d1 or n1 as names; write a natural activity name instead (for example "
                "'Wrapping up a release', not 'd1').")
    return f"{text}\n\n{reminder}"


def _load_json(text: Any) -> dict | None:
    """模型回包 → 阶段有效 dict（dict / 正文 / 围栏 / 配平对象都认；截断不拼补）。"""
    return llm.parse_stage_json(text, "semantics")


def _has_evidence(material: dict) -> bool:
    """素材里有没有用户原话（L2 的唯一证据）：项目首句、最忙日、最晚凌晨、原话池任一处有就行。

    一处都没有就是 L3（只剩目录名）：这时问模型等于请它编一个名字，所以直接不问，
    名字一律走 `_fallback_name` 的确定性路线——「一个字都不编」在代码里就是这一句。
    v5 G2 补的第四处：项目侧被命名闸整条剔掉的轻度用户，素材里没有项目首句，但 `prompt_pool` 里
    有 ≥ `POOL_MIN` 条真人原话 —— 那也是证据（他的主题命名交给模型，项目列表允许为空）。
    """
    def usable(texts: Any) -> bool:
        if not isinstance(texts, (list, tuple)):
            return False
        for raw in texts:
            if not isinstance(raw, str):
                continue
            body = " ".join(privacy.clean(raw).split())
            if body and _sample_ok(body):
                return True
        return False

    if any(usable(row.get("texts")) for row in material.get("projects") or ()):
        return True
    if any(usable((material.get(key) or {}).get("texts")) for key in ("busiest_day", "latest_night")):
        return True
    pool = material.get("quote_pool") or ()
    return sum(1 for raw in pool if isinstance(raw, str)
               and _sample_ok(" ".join(privacy.clean(raw).split()))) >= POOL_MIN


def _repair_prompt(material: dict) -> str:
    """一次短格式修复：只复用脱敏事实与必需结构，不带上一轮原文 / 错误文本。"""
    facts = normalize_report_copy(to_json(_payload(material)))
    if material.get("language") == "en":
        return (
            "The previous reply did not contain a complete usable JSON object. "
            "Reply now with exactly one complete JSON object only: no explanation, reasoning, or code fences.\n"
            "Use only this desensitized material:\n"
            f"{facts}\n"
            "Required shape: "
            '{"projects":[{"id":"p1","name":"..."}],'
            '"busiest_day":{"name":"...","quote":"..."},'
            '"latest_night":{"name":"...","quote":"..."}}\n'
            "Include only blocks present in the material. A quote must be copied verbatim from that block's samples; "
            "omit an unusable quote, and never use ellipsis, punctuation-only text, or redaction placeholders. "
            "Never echo material IDs such as p1, d1 or n1 as names; write a natural activity name instead."
        )
    return (
        "上一次回复没有形成完整可用的 JSON 对象。现在只返回一个完整、配平的 JSON 对象："
        "不要解释、思考过程或代码围栏。\n"
        "只依据下面这份已脱敏事实：\n"
        f"{facts}\n"
        "必需结构："
        '{"projects":[{"id":"p1","name":"..."}],'
        '"busiest_day":{"name":"...","quote":"..."},'
        '"latest_night":{"name":"...","quote":"..."}}\n'
        "只写素材中存在的 projects / busiest_day / latest_night；quote 必须逐字取自对应 samples，"
        "不能用省略号、纯标点或脱敏占位代替；没有合格原话就省略 quote。"
        "不要把素材里的编号（p1、d1、n1）当成名字；名字要写自然语言，例：不要写 d1，要写 赶发版前的一次收尾。"
    )


def _run_stage(call: Callable[[str], Any] | None, material: dict) -> tuple[dict | None, dict]:
    """执行本阶段（结构失败时至多两次聚焦修复）并返回 `(payload, diagnostic)`，不触碰其他阶段。"""
    if not _has_evidence(material):  # L3：一处可用正文语料都没有 → 连模型都不问（问了也只能得到编造）
        log.debug("素材里没有合格用户原话，直接走 L3（只认仓库名）")
        return None, llm.skipped_stage_diagnostic("semantics", "no_material")
    if call is None:
        return None, llm.skipped_stage_diagnostic("semantics", "not_configured")

    state: dict[str, Any] = {
        "attempted": False, "finish_reason": None, "body_length": 0,
        "parse_result": "not_attempted", "fallback_reason": None,
    }

    def attempt(prompt_text: str, *, repair: bool) -> tuple[dict | None, str | None]:
        state["attempted"] = True
        try:
            raw = llm.invoke_stage_call(call, prompt_text, retry=repair)
        except (TypeError, ValueError, KeyError, IndexError, AttributeError, RuntimeError, OSError, StopIteration) as exc:
            state["finish_reason"] = llm.call_finish_reason(call)
            state["body_length"] = 0
            state["parse_result"] = "not_attempted"
            reason = "privacy_denied" if llm.is_privacy_error(exc) else "service_error"
            state["fallback_reason"] = reason
            if reason == "privacy_denied":
                log.warning("语义命名被隐私护栏拒绝，退回兜底")
            else:
                log.warning("语义命名调用失败（%s），退回兜底", type(exc).__name__)
            return None, reason
        state["finish_reason"] = llm.call_finish_reason(call)
        state["body_length"] = llm.stage_body_length(raw)
        error_kind = llm.call_error_kind(call) if raw is None else None
        if error_kind:
            state["parse_result"] = "not_attempted"
            reason = "privacy_denied" if "privacy" in error_kind.lower() else "service_error"
            state["fallback_reason"] = reason
            if reason == "privacy_denied":
                log.warning("语义命名被隐私护栏拒绝，退回兜底")
            else:
                log.warning("语义命名调用失败（%s），退回兜底", error_kind)
            return None, reason
        detail = llm.stage_parse_detail(raw, "semantics")
        state["parse_result"] = detail["parse_result"]
        data, reason = detail["data"], detail["fallback_reason"]
        # G2 边界：没有具名项目、只靠 ≥2 条原话追问时，明确的空项目应答
        # `{"projects":[]}` 仍算可解析回复（engine 记 llm），不放宽其他空壳 / 错类型。
        if (data is None and reason == "schema_mismatch" and not material.get("projects")
                and len(material.get("quote_pool") or ()) >= POOL_MIN):
            parsed_empty = raw if isinstance(raw, dict) else llm.parse_json(raw)
            if parsed_empty == {"projects": []}:
                state["parse_result"] = "ok"
                state["fallback_reason"] = None
                return parsed_empty, None
        if (data is None and state["finish_reason"] == "length"
                and state["parse_result"] in {"empty_body", "invalid_json"}):
            state["parse_result"] = "truncated"
            reason = "truncated"
        state["fallback_reason"] = reason
        return data, reason

    data, reason = attempt(prompt(material), repair=False)
    recoverable = {"empty_body", "truncated", "invalid_json", "schema_mismatch"}
    repair_round = 0
    while data is None and reason in recoverable and repair_round < 2:
        repair_round += 1
        data, reason = attempt(_repair_prompt(material), repair=True)
    if data is None:
        log.warning("语义命名回包不可用（%s），退回兜底", reason or "unknown")
    return data, llm.make_stage_diagnostic(
        "semantics",
        attempted=state["attempted"],
        finish_reason=state["finish_reason"],
        body_length=state["body_length"],
        parse_result=state["parse_result"],
        fallback_reason=state["fallback_reason"],
    )


def _ask(call: Callable[[str], Any], material: dict) -> dict | None:
    """问一次阶段模型（含结构失败时的聚焦修复）并只返回 payload；诊断由 `_run_stage` 提供。"""
    payload, _diagnostic = _run_stage(call, material)
    return payload


def _pick_project(payload: dict | None, pid: str, index: int, valid_ids: set[str]) -> str:
    """从回包里取某个目录的名字。

    先按 `id` 对位（素材里发了 `p1..pN`，回包只给 `id + name` 是合理的省 token 写法）；
    回包完全不用我们这套 id 时按顺序对位；用的是我们这套 id 却漏了某一条，就空着让它走兜底，
    免得整体错位把别人的名字安到这个目录头上。
    """
    if not isinstance(payload, dict):
        return ""
    items = payload.get("projects")
    if not isinstance(items, list):
        return ""
    rows = [item for item in items if isinstance(item, dict)]
    for item in rows:
        if str(item.get("id") or "").strip().lower() == pid:
            name = item.get("name")
            return name if isinstance(name, str) else ""
    got_ids = {str(item.get("id") or "").strip().lower() for item in rows} - {""}
    if got_ids & valid_ids:  # 用的是我们的 id 体系，只是这条没给
        return ""
    if index >= len(rows):
        return ""
    name = rows[index].get("name")
    return name if isinstance(name, str) else ""


def _pick_field(payload: dict | None, key: str, field: str) -> str:
    """从回包里取 `busiest_day.name` / `latest_night.quote` 这类块字段。"""
    if not isinstance(payload, dict):
        return ""
    block = payload.get(key)
    if not isinstance(block, dict):
        return ""
    value = block.get(field)
    return value if isinstance(value, str) else ""


# ---------------------------------------------------------------- 装配


def _label_map(rows: list[dict], names: list[str]) -> dict[str, str]:
    """census 里的项目标识（cwd / 末级目录名 / 展示名）→ 语义名：最忙日与凌晨块靠它反查。"""
    out: dict[str, str] = {}
    for row, name in zip(rows, names):
        for raw in (row.get("project_id"), row.get("cwd"), row.get("token"), row.get("label"),
                    row.get("authoritative_name")):
            key = str(raw or "").strip().lower()
            if not key:
                continue
            out.setdefault(key, name)
            base = _base_of(key).lower()
            if base:
                out.setdefault(base, name)
    return out


def _strict_identity(census: dict) -> bool:
    """当前 census 的项目身份契约是否生效：真实扫描产物带 identity_schema；带 project_id 的行同样走严格口径。

    没有该标记的旧形状单测 / 历史 census 只是旧只读素材夹具，保留原命名读取；生产路径的 census 由
    `census.scan` 一律写入 `identity_schema`，不会走旧路径。
    """
    projects = census.get("projects") if isinstance(census.get("projects"), dict) else {}
    if projects.get("identity_schema") == PROJECT_IDENTITY_SCHEMA:
        return True
    return any(isinstance(row, dict) and (row.get("project_id") or row.get("provenance"))
               for row in (projects.get("top") or []))


def _day_fallback_name(block: dict, label_map: dict[str, str], default: str,
                       language: str = "zh") -> str:
    """当天 / 那一夜的名字兜底：能对上语义项目名就用它，否则用目录名的人话化，再否则给个宽的说法。

    英文实例只换说明尾巴（`Pm Deliverable work`），项目原名照抄——中文项目名不翻译、不过滤。
    """
    project = str(block.get("project") or "").strip()
    if project:
        mapped = label_map.get(project.lower()) or label_map.get(_base_of(project).lower())
        if mapped:
            return mapped
        human = _humanize(_base_of(project) or project, language)
        if language == "en":
            cand = f"{human} work"
            if len(cand) > NAME_TARGET_EN:
                cand = f"{_shrink(human, NAME_TARGET_EN - len(' work'))} work"
            if len(cand) <= NAME_CAP_EN:
                return cand
        else:
            cand = f"{human} 的事"
            if len(cand) <= NAME_CAP:
                return cand
    return default


def _accept_quote(value: Any, texts: list[str]) -> str:
    """模型给的原话 → 可用原话：必须能在素材原话里逐字找到，且不踩禁用词 / 不带路径；否则不采信。"""
    raw = " ".join(str(value or "").split())
    t = _normalize(value)  # 归一化里已过 privacy.clean：路径 / 密钥 / 邮箱都被换掉了
    if not t or _banned(t) or _BAD_CHARS.search(t):
        return ""
    if not re.match(r"^(?:请)?帮我|^帮我们|^帮忙", t) and localization.is_raw_request(t):
        return ""
    pool = [" ".join(_normalize(text).split()) for text in texts]
    pool = [text for text in dict.fromkeys(pool) if text]
    outer = raw.strip(" \t\"'`“”‘’「」『』")
    if outer.endswith("...") or outer.endswith("…"):
        if outer.endswith("....") or outer.endswith("……"):
            return ""
        ellipsis = "..." if outer.endswith("...") else "…"
        prefix = " ".join(_normalize(outer[:-len(ellipsis)].rstrip()).split())
        if len(prefix) < 16:
            return ""
        matches = [text for text in pool
                   if text.startswith(prefix) or prefix in text]
        if len(matches) == 1:
            return matches[0]
        return ""
    if not any(t in text for text in pool):
        return ""
    return _clip(t)


def _day_out(block: dict | None, payload: dict | None, key: str, label_map: dict[str, str],
             default: str, context: Any = None, language: str = "zh", *,
             authoritative: Any = ()) -> dict | None:
    """最忙日 / 最晚凌晨的输出块：模型的名字与原话过闸，过不了就整条用兜底。"""
    if not block:
        return None
    if language == "en" and block.get("project"):
        # 真实项目可能只出现在当天的记录中。保留确定性的英文任务名（如“私人事务 work”）。
        authoritative = (*authoritative, block["project"], f"{block['project']} work")
    name = (_accept_name(_pick_field(payload, key, "name"), language=language, authoritative=authoritative)
            or _accept_name(_day_fallback_name(block, label_map, default, language), language=language,
                            authoritative=authoritative)
            or default)
    quote = (_accept_quote(_pick_field(payload, key, "quote"), block["texts"])
             or _accept_quote(block.get("fallback_quote"), block["texts"])
             or "")  # 兜底原话也过同一道闸：带禁用词就宁可空着
    if context is not None:  # 遗忘词：命中就整句不要（`scrub` 是 W07 的单一实现处）
        name = _ctx_scrub(context, name) or default
        quote = _ctx_scrub(context, quote) if quote else ""
    out: dict[str, Any] = {"date": block["date"]}
    if key == "latest_night":
        out["local_time"] = block.get("local_time") or ""
        if not block["texts"]:
            name = default
    out["name"] = name
    out["quote"] = normalize_report_copy(_clip(quote)) if quote else ""
    return out


def _day_live(payload: dict | None, language: str = "zh", *, authoritative: Any = ()) -> bool:
    """模型到底有没有给出能用的日 / 那一夜的名字（只用来打 engine 标记，不参与装配）。"""
    if not isinstance(payload, dict):
        return False
    return any(bool(_accept_name(_pick_field(payload, key, "name"), language=language,
                                 authoritative=authoritative))
               for key in ("busiest_day", "latest_night"))


def _slot_report(material: dict, payload: dict | None, out: dict, context: Any = None) -> dict:
    """统计模型字段里真正被采纳的槽数与结构问题（诊断用；不改变装配结果）。"""
    language = material.get("language") or "zh"
    report = {"expected": 0, "accepted": 0, "structural_issue": False}
    if not isinstance(payload, dict):
        return report
    rows = material.get("projects") or []
    authoritative = tuple(material.get("authoritative_names") or ()) + tuple(
        str(row.get("authoritative_name") or "") for row in rows if isinstance(row, dict))
    if not material.get("strict"):
        raw_projects = payload.get("projects")
        if "projects" in payload and not isinstance(raw_projects, list):
            report["structural_issue"] = True
        if isinstance(raw_projects, list):
            for item in raw_projects:
                if not isinstance(item, dict):
                    report["structural_issue"] = True
                elif "name" in item and not isinstance(item.get("name"), str):
                    report["structural_issue"] = True
        valid_ids = {row["id"] for row in rows}
        for index, row in enumerate(rows):
            pinned = row.get("l1") or ""
            if pinned:
                continue
            raw_name = _pick_project(payload, row["id"], index, valid_ids)
            suggested = _accept_name(raw_name, language=language, authoritative=authoritative)
            if not suggested and _material_id_echo(raw_name):
                continue
            report["expected"] += 1
            if not suggested:
                continue
            final = suggested
            if context is not None:
                final = _ctx_scrub(context, suggested) or (
                    LAST_RESORT_EN if language == "en" else LAST_RESORT)
            if index < len(out.get("projects") or ()) and out["projects"][index].get("name") == final:
                report["accepted"] += 1

    for key in ("busiest_day", "latest_night"):
        block = material.get(key)
        if not block:
            continue
        if key in payload and payload.get(key) is not None and not isinstance(payload.get(key), dict):
            report["structural_issue"] = True
        incoming = payload.get(key)
        if isinstance(incoming, dict):
            for field in ("name", "quote"):
                if field in incoming and not isinstance(incoming.get(field), str):
                    report["structural_issue"] = True
        if not block.get("texts") and not block.get("project"):
            continue
        out_block = out.get(key) or {}
        default = (DEFAULT_BUSIEST_EN if key == "busiest_day" else DEFAULT_NIGHT_EN) if language == "en" else (
            DEFAULT_BUSIEST if key == "busiest_day" else DEFAULT_NIGHT)
        raw_name = _pick_field(payload, key, "name")
        suggested = _accept_name(raw_name, language=language, authoritative=authoritative)
        if not (not suggested and _material_id_echo(raw_name)):
            report["expected"] += 1
            if suggested:
                final = _ctx_scrub(context, suggested) or default if context is not None else suggested
                if out_block.get("name") == final:
                    report["accepted"] += 1
        if block.get("texts"):
            report["expected"] += 1
            quote = _accept_quote(_pick_field(payload, key, "quote"), block["texts"])
            if quote:
                if context is not None:
                    quote = _ctx_scrub(context, quote) or ""
                if quote and out_block.get("quote") == _clip(quote):
                    report["accepted"] += 1
    return report


def _assemble(material: dict, payload: dict | None, context: Any = None) -> dict:
    """素材 + 模型回包 → CONTRACT §5 的输出结构（回包为空就是纯兜底那份）。

    优先级固定为 **L1 → L2（模型）→ L3（兜底）**：L1 命中的行，模型给什么都不采信；
    逐条过闸：某一条名字不合格只丢那一条、用兜底名补上，不连坐整份结果。
    `context` 不为空时，展示文本最后再过一遍 `scrub`（遗忘词）——清空了就退回兜底名，绝不半句上屏。
    """
    rows = material["projects"]
    language = material.get("language") or "zh"
    last_resort = LAST_RESORT_EN if language == "en" else LAST_RESORT
    authoritative = tuple(material.get("authoritative_names") or ()) + tuple(
        str(row.get("authoritative_name") or "") for row in rows if isinstance(row, dict))
    if material.get("strict"):
        # 当前结构化事实：项目身份 / 名字 / 计数全部来自 census，模型回包里的 projects 字段一概不采信。
        projects: list[dict[str, Any]] = []
        names: list[str] = []
        for row in rows:
            name = normalize_report_copy(str(row.get("authoritative_name") or "").strip())
            if context is not None:
                name = _ctx_scrub(context, name) or last_resort
            projects.append({"project_id": row["project_id"], "cwd": "", "name": name,
                             "sessions": _as_int(row.get("sessions")),
                             "provenance": row.get("provenance") or {}})
            names.append(name)
        label_map = _label_map(rows, names)
        engine = "llm" if _day_live(payload, language, authoritative=authoritative) else "offline"
        if engine == "offline" and payload is not None and not rows and material.get("quote_pool"):
            engine = "llm"
        busiest_default = DEFAULT_BUSIEST_EN if language == "en" else DEFAULT_BUSIEST
        night_default = DEFAULT_NIGHT_EN if language == "en" else DEFAULT_NIGHT
        project_count = (_as_int(material.get("project_count"))
                         if "project_count" in material else len(rows))
        def safe_activity(out: dict | None, block: dict | None, key: str, default: str) -> dict | None:
            if not out:
                return out
            name = str(out.get("name") or "")
            match = _PROJECT_COUNT_RE.search(name)
            bad = False
            if match:
                token = (match.group(1) or match.group(2) or "").strip().lower()
                claimed = int(token) if token.isdigit() else _ZH_COUNT.get(token, _EN_COUNT.get(token))
                bad = claimed is not None and claimed != project_count
            if project_count == 0 and re.search(r"项目|\bprojects?\b", name, re.I):
                bad = True
            if bad:
                fallback = (_accept_name(_day_fallback_name(block or {}, label_map, default, language),
                                         language=language, authoritative=authoritative)
                            or default)
                if context is not None:
                    fallback = _ctx_scrub(context, fallback) or default
                out["name"] = fallback
            return out
        return {
            "projects": projects,
            "busiest_day": safe_activity(_day_out(material["busiest_day"], payload, "busiest_day", label_map,
                                                  busiest_default, context, language,
                                                  authoritative=authoritative),
                                         material["busiest_day"], "busiest_day", busiest_default),
            "latest_night": safe_activity(_day_out(material["latest_night"], payload, "latest_night", label_map,
                                                   night_default, context, language,
                                                   authoritative=authoritative),
                                          material["latest_night"], "latest_night", night_default),
            "engine": engine,
        }
    valid_ids = {row["id"] for row in rows}
    names: list[str] = []
    live = 0
    for index, row in enumerate(rows):
        suggested = _accept_name(_pick_project(payload, row["id"], index, valid_ids), language=language,
                                 authoritative=authoritative)
        pinned = row.get("l1") or ""
        if suggested and not pinned:
            live += 1
        fallback = _accept_name(row["fallback_name"], language=language,
                                authoritative=authoritative) or last_resort
        name = pinned or suggested or fallback or last_resort
        if context is not None:
            name = _ctx_scrub(context, name) or last_resort
        names.append(name)
    projects = [{"cwd": row["cwd"], "name": name, "sessions": row["sessions"]}
                for row, name in zip(rows, names)]
    label_map = _label_map(rows, names)
    engine = "llm" if (live or _day_live(payload, language, authoritative=authoritative)) else "offline"
    if engine == "offline" and payload is not None and not rows and material.get("quote_pool"):
        # G2：没有具名项目可命名、但有真人原话的那一档，模型被问过也回了可解析的回包 ——
        # 记成 offline 会让整份语义素材被判成「什么都没拿到」，卡片上就一句「今年在忙什么」都没有。
        engine = "llm"
    busiest_default = DEFAULT_BUSIEST_EN if language == "en" else DEFAULT_BUSIEST
    night_default = DEFAULT_NIGHT_EN if language == "en" else DEFAULT_NIGHT
    return {
        "projects": projects,
        "busiest_day": _day_out(material["busiest_day"], payload, "busiest_day", label_map,
                                busiest_default, context, language, authoritative=authoritative),
        "latest_night": _day_out(material["latest_night"], payload, "latest_night", label_map,
                                 night_default, context, language, authoritative=authoritative),
        "engine": engine,
    }


def _payload_material_id_echo(payload: dict | None, material: dict) -> bool:
    """回包里是否有把素材编号（p1 / d1 / n1）直接当名字输出的情况。"""
    if not isinstance(payload, dict):
        return False
    rows = material.get("projects") or []
    valid_ids = {row["id"] for row in rows}
    for index, row in enumerate(rows):
        if row.get("l1"):
            continue
        if _material_id_echo(_pick_project(payload, row["id"], index, valid_ids)):
            return True
    for key in ("busiest_day", "latest_night"):
        if material.get(key) and _material_id_echo(_pick_field(payload, key, "name")):
            return True
    return False


# ---------------------------------------------------------------- 对外


def build(census: dict, call: Callable[[str], Any] | None = None, context: Any = None) -> dict:
    """产出 CONTRACT v3.3 §5 的语义 Summary。

    - `projects`：Top 6 目录 → `{cwd, name, sessions}`（`name` 是人话项目名，`cwd` 原样留着当键，渲染不展示）；
    - `busiest_day` / `latest_night`：`{date[, local_time], name, quote}`，没有就给 None；
    - `engine`：`llm` = 至少一条名字真来自模型，或**没有具名项目但有原话、模型已被问过**（G2 那一档）；
      `offline` = 全走确定性兜底（交付报告看这个字段）；
    - `call=None` → 确定性兜底；`call` 是「Prompt 文本 → 回包原文或调用方已解好的 dict」，回包解不开 /
      某一条名字过不了闸只丢那一条；空盘直接返回空结构（连模型都不问）。
    - `context`：`familiar_context.collect(app)` 的产物（契约 §6.2）。给了就走三级命名漏斗的 L1，
      不给（或取数为空）就当没有 L1，照 L2 / L3 跑——所以老调用点 `build(census, call=…)` 行为不变。
    - 确有可用材料但本阶段回包为空 / 截断 / 无法解析出阶段结构时，至多补一次短格式请求（关闭底层重试）；
      已解析对象逐槽合并，事实不符或坏槽单独兜底，不触碰其他阶段。
    - 返回仍是同一映射形状；阶段摘要挂在 `StageDocument` 属性上，用 `llm.stage_diagnostic(doc)` 或
      `llm.take_stage_diagnostic(doc)` 读取，不进入公开 dict / HTML。
    """
    census = census if isinstance(census, dict) else {}
    material = _material(census, context)
    if (not material["projects"] and not material["busiest_day"] and not material["latest_night"]
            and not material.get("quote_pool")):
        out = {"projects": [], "busiest_day": None, "latest_night": None, "engine": "offline"}
        return llm.attach_stage_diagnostic(
            out, llm.skipped_stage_diagnostic("semantics", "no_material"))
    payload, diagnostic = _run_stage(call, material)
    out = _assemble(material, payload, context)
    if (payload is not None and call is not None
            and diagnostic.get("parse_result") == "ok"
            and _payload_material_id_echo(payload, material)):
        try:
            raw = llm.invoke_stage_call(call, _repair_prompt(material), retry=True)
        except (TypeError, ValueError, KeyError, IndexError, AttributeError, RuntimeError,
                OSError, StopIteration) as error:
            log.warning("语义命名编号回显修复调用失败（%s），保留可用部分", type(error).__name__)
        else:
            error_kind = llm.call_error_kind(call) if raw is None else None
            if not error_kind:
                detail = llm.stage_parse_detail(raw, "semantics")
                repaired = detail.get("data") if isinstance(detail.get("data"), dict) else None
                if repaired is not None:
                    payload = repaired
                    diagnostic["finish_reason"] = llm.call_finish_reason(call)
                    diagnostic["body_length"] = llm.stage_body_length(raw)
                    diagnostic["parse_result"] = str(detail.get("parse_result") or "ok")
                    out = _assemble(material, payload, context)
    if payload is not None and diagnostic.get("parse_result") == "ok":
        report = _slot_report(material, payload, out, context)
        diagnostic["accepted_slots"] = report["accepted"]
        if report["structural_issue"]:
            diagnostic["fallback_reason"] = "schema_mismatch"
        elif report["accepted"] < report["expected"]:
            diagnostic["fallback_reason"] = "fact_rejected"
        else:
            diagnostic["fallback_reason"] = None
    return llm.attach_stage_diagnostic(out, diagnostic)
