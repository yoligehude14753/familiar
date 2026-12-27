# 年度核心主题 + 年度高频 Prompt（契约 v4.2 §3.2 / §3.3，架构 4 的 L3）：
#   - themes：2–3 条「完整人话标题 + 一句话总结 + 占比」，由 LLM 归纳；call=None / 回包不是可解析 JSON /
#     条数或文案不合格 → 确定性兜底；**一处正文语料都没有 → `themes: []`**（TraceLab 形态，绝不编主题）；
#   - prompts：3–5 条真人口头禅 / 指令，纯规则抽，不调模型。
#
# v5.0 相对 v3.3 的四处改动，每条都对应一张真机 / TraceLab 上开出来的票：
#   1. **§3.3 的硬过滤下沉到代码**：跨 Agent 注入（`another claude session sent`）、宿主注入标签
#      （`<system-reminder>`）、文档头（`<!-- 变量：`）、Markdown 碎片（`用户要求：**`、`## `）、
#      控制命令（`撤回刚才的停止指令`）、代码块 / 堆栈 / 裸 URL / 绝对路径 / 纯哈希，都在**进池这一步**丢。
#      不指望提示词自觉：这些片段一旦被当「用户原话」抄成标题或气泡，就是把别人的模板印在他自己的年终总结上。
#   2. **上屏闸**：候选句再过一遍与模板 JS 同一个判据（`<>\`{}`、`用户要求：`、`tool_call`、`git ` 这类），
#      保证后端给的每一条渲染层都不会再丢——否则「2–3 条」在屏幕上只剩 1 条。
#   3. **0 幻觉**：主题必须有正文语料撑着。只有 token / usage、没有一句 prompt 正文的盘面（TraceLab 形态）
#      输出 `themes: []`，不写「整理全年会话记录」这种看着像人话、其实一个字都没证据的空话。
#      summary 只用**小写证据**：该目录自己的原话里认出来的动作词 / 该目录的一句原话 / 该目录的 Session 数。
#   4. **2–3 条**（v3.3 是 4–6）：v5 的 P4 一屏最多 3 行主题 + 2 个原话气泡，多写的行渲染层不画——宁少不注水。
#
# 口径细节：
#   - 主题素材只取 census.projects.top（含 Wave 2 实采的 `quotes`）+ semantic["projects"]（已人话化）+ 各主题
#     Session 占比 + keywords（辅助素材，不许直接当标题）；标题一律 ≥4 字——2–3 字分词（用户 / 分支 / 先读）
#     比没有更糟；占位名（`Project` / `Unknown` / 未命名 / 纯数字）整条不进主题。
#   - 占比只有一个来源：census 的 Session 数。模型只负责「把哪些目录归成一个主题」，比例由代码算，和永远 ≤ 1。
#   - Prompt 池来自 census 的真人原话（`prompt_pool` / `user_texts` / `corpus` / `quotes` 等键，见 _POOL_KEYS；
#     v5 起也吃 `projects.top[].quotes` / `samples`），过滤系统注入、v3.3 点名要删的旧产品测试语、纯英文与 schema
#     词、绝对路径 / URL / 密钥形状；长度 6–60 字、要有动作或祈使；前 12 字相同视为同一条；按打分取前 5。
#   - 抽取顺序固定四道闸：清洗（跨 Agent 注入前缀 + 行首说话人标签 + 首尾标点）→ 形态（命令行 / 日志 / 代码片段）
#     → 频次（count == 1 且 > 60 字的一次性长文整条丢）→ 去重（前 12 字相同合并、取最短写法）。
#     打分按「人话优先」：count * 2 + 中文占比 * 3 - 长度惩罚；一条真指令都抽不出来就返回空，绝不拿注入凑数。
#   - 零值一律不输出：share = 0 的主题、抽不出真指令的 Prompt 都不写进结果（P4 该块隐藏），绝不编一条凑数。
#   - **改名要有词级证据**（G1）：semantic 行把 `cwd` 抹空后，只靠「Session 数恰好相同且唯一」就把 census 行的
#     名字换掉，会把 12 场挂到一个根本不是它们目录的名字下。第二轮只允许在**名字有词级交集**时才改名
#     （`_shares_name`：线索词有交集，或末级目录名出现在 semantic 的 name / cwd 里）；没有交集就连它一起丢，
#     不拿它的计数新建一行 —— 数相同是巧合，不是同一目录的证据。
#   - **没有具名项目也要能出话**（G2）：只有一个通用目录（字面叫 `project`）的用户，项目侧会被命名闸整条剔掉，
#     这时兜底改走「原话 → 动作词」这一档（`_quote_themes`）：标题只取他自己说过的话里认出来的动作词，
#     0 编项目名；连 2 条真人原话都凑不出来才输出空（一个字都不编）。
from __future__ import annotations

import logging
import re
from collections import Counter
from typing import Any, Callable, Iterable

from . import llm, localization, privacy
from .types import PROJECT_IDENTITY_SCHEMA, census_language, to_json

log = logging.getLogger("pam.annual_report.themes")

THEME_MIN = 2                  # 主题下限（契约 v4.2 §3.3：2–3 条）
THEME_MAX = 3                  # 主题上限
THEME_TARGET = 3               # 兜底默认给满 3 条（2–3 区间里不把 P4 挤空）
PROMPT_MIN = 3                 # 高频 Prompt 下限（3–5 条）
PROMPT_MAX = 5                 # 高频 Prompt 上限（3–5 条）
PROMPT_LEN_MIN = 6             # 太短的「好的 / 继续」不是指令
PROMPT_LEN_MAX = 60            # 太长的是一整段需求，不是口头禅
PROMPT_DEDUP = 12              # 前 12 字相同视为同一条（同义去重）
PROMPT_ONCE_LEN_MAX = 60       # 闸 3：count == 1 且整条超过 60 字 → 一次性长文，整条丢
PROMPT_COUNT_WEIGHT = 2.0      # 打分：出现次数权重（高频是主信号）
PROMPT_CJK_WEIGHT = 3.0        # 打分：中文占比权重（人话优先，夹一堆英文的不像口头禅）
PROMPT_PENALTY_LEN = 18        # 打分：超过 18 字开始长度惩罚
PROMPT_PENALTY_STEP = 0.15     # 打分：每多 1 字扣多少分
PROMPT_PENALTY_CAP = 1.2       # 打分：惩罚封顶，长句只降权、不判死
TITLE_MAX = 24                 # 主题标题上限
TITLE_MIN = 4                  # 主题标题下限（2–3 字分词一律不认）
SUMMARY_SOFT_MAX = 60          # 兜底 summary 的拼装上限
SUMMARY_HARD_MAX = 80          # 模型给的 summary 放宽到 80 字，再长就不是「一句话」
# 英文产物的上限：与 angles 同口径——中文按「字」卡、英文按字符卡。
# 只在 census.language == "en" 时生效，中文这边的四个常量一个字不改。
TITLE_MAX_EN = 48              # 英文标题上限（P4 一行放得下，超长按词边界截）
SUMMARY_SOFT_MAX_EN = 120      # 英文兜底 summary 的拼装上限
SUMMARY_HARD_MAX_EN = 160      # 英文模型 summary 的上限
PROJECT_SLICE_CAP = 12         # 送给模型的目录上限
SAMPLE_CAP = 3                 # 送给模型的每个目录原话条数（有证据才敢归主题）
SAMPLE_CHARS = 60              # 送模型的单条原话截断
CORPUS_SAMPLE_CAP = 24         # 无具名项目样本时送模型的真实原话条数上限
TOPIC_WORKSPACE_CAP = 12        # 全量频次账本里的有效活跃工作区上限
TOPIC_SIGNAL_CAP = 15           # 全量频次账本里的高 DF 话题/实体词上限
ROW_SAMPLE_CAP = 3             # 每行项目自己留的原话条数（兜底 summary / 送模型都用它）
CORPUS_MIN = 2                 # 「有正文语料」的门槛：少于 2 条真人原话，2–3 条主题就只能靠编
CONTROL_CMD_MAX = 12           # 控制命令判定：整条不超过 12 字（「撤回刚才的停止指令」那种）
MASK_TOKEN = "已隐去"
# 没有具名项目时的句式：标题只由「他的原话里认出来的动作词」拼出来，绝不出现项目名
_QUOTE_FRAMES: tuple[str, ...] = ("{act}上的来回", "反复{act}的一段")
_QUOTE_SUMMARY: tuple[str, ...] = ("这一年常挂在嘴边的是「{q}」", "一遍遍说的是「{q}」")
# 英文分支：与上面两组一一对应，同一份证据、同样的轮换顺序，只是把字换成英文。
# 标题里不带项目名 / 目录名 / 数字，原话照抄（可以是中文，绝不翻译）。
_QUOTE_FRAMES_EN: tuple[str, ...] = ("Back and forth on {act}", "Round after round of {act}")
_QUOTE_SUMMARY_EN: tuple[str, ...] = ('This year it was often "{q}"', 'Over and over again: "{q}"')
_GENERIC_QUOTE_FRAMES: tuple[str, ...] = ("零散事上的来回", "日常记录里的反复", "随手记下的片段")
_GENERIC_QUOTE_FRAMES_EN: tuple[str, ...] = ("Back and forth on everyday notes", "Bits and pieces over time",
                                              "Small things jotted down")

# ---------------------------------------------------------------- 正则
_CJK = re.compile(r"[\u4e00-\u9fff]")
_SENT_SPLIT = re.compile(r"[。！？；!?;\n]+")
_CLAUSE_SPLIT = re.compile(r"[，,、]+")
_TAG = re.compile(r"</?[A-Za-z][\w:-]*\s*/?>")
_TEMPLATE = re.compile(r"(^\s{0,3}#{1,6}\s|<!--|-->|\{\{[^}]{0,40}\}\}|\$\{[^}]{0,40}\}|```)"
                       r"|^\s*[-*]\s+\*\*|\|\s*:?-{2,}")
_HISTORY_NAME = "(?:" + "|".join(map(re.escape, privacy.HISTORIC_PRODUCT_NAMES)) + ")"
_SYSTEM_INJECT = re.compile(
    rf"(你是\s*(?:{_HISTORY_NAME}|familiar|claude|codex|gpt|gemini|qwen|kimi|muse|droid|cursor|助手|助理|ai\b|语言模型)"
    rf"|你作为\s*(?:{_HISTORY_NAME}|familiar|ai\b|助手|助理)"
    r"|\byou are\b|\byou're an?\b|\bas an ai\b|\bsystem prompt\b|system[-_ ]reminder"
    r"|以下是你的?(?:身份|设定|角色)|你的?(?:角色|身份)是|身份设定|人设[:：]|请扮演|扮演一个"
    r"|忽略(?:之前|以上|所有上|所有前)|<(?:user|assistant|environment_context|instructions)>)", re.I)
# 改名前的产品测试语不属于用户的高频指令。系统人设由上面的规则处理。
_PRODUCT_TEST = re.compile(
    rf"{_HISTORY_NAME}(?:\s*147|[-_ ]?(?:core|测试|回归))|旧(?:产品|[版]\s*(?:{_HISTORY_NAME}|测试|回归))"
    r"|老版本\s*(?:回归|测试)", re.I)
_SCHEMA = re.compile(r'("\$?schema"|"properties"|"required"\s*:|"role"\s*:|"content"\s*:|"type"\s*:\s*"'
                     r'|<\|[a-z]+\|>|\bdef\s+\w+\(|\bfunction\s+\w+\()', re.I)
_URL = re.compile(r"(?i)\b(?:https?|ftp|file)://\S+")
# ---------------------------------------------------------------- 高频 Prompt 四道闸的形态特征
# 闸 1：跨 Agent / 会话注入的行首前缀（大小写不敏感，前缀命中即整条丢）
_INJECT_PREFIX = re.compile(
    r"^\s*(?:[*\-+>]\s*)?(?:"
    r"another\s+(?:[\w.\-]+\s+)*(?:session|agent|assistant|instance|worker|claude|codex|gemini)[\w.\-]*\s+sent"
    r"|message\s+type\s*:"
    r"|message\s+(?:body|id|from)\s*:"
    r"|sender\s*:"
    r"|recipient\s*:"
    r"|background\s*\(\s*from\s+the\s+session\s+that\s+started\s+this\s+one"
    r"|task[-_ ]notification"
    r"|system[-_ ]reminder"
    r"|tool[-_ ]?result"
    r"|this\s+session\s+is\s+being\s+continued"
    r"|caveat\s*:"
    r")", re.I)
# 闸 1：藏在正文里也算注入的结构标记（不要求行首：多行注入的 header 常夹在中间）
_INJECT_ANY = re.compile(
    r"(another\s+(?:[\w.\-]+\s+)*(?:session|agent|assistant|instance|worker|claude|codex|gemini)[\w.\-]*\s+sent"
    r"|<task-notification|</?task-notification|</?system-reminder|</?tool_result|</?tool-result"
    r"|<\|(?:system|user|assistant|tool)\|>|conversation\s+transcript"
    r"|^\s*message\s+type\s*:|^\s*sender\s*:)", re.I | re.M)
# 闸 1：行首说话人标签（「用户：」「我：」「User:」不是口头禅的一部分）
_SPEAKER = re.compile(
    r"^\s*(?:用户|我|本人|提问者|用户说|用户要求|我要求|需求|user|human|me|requirement)\s*"
    r"(?:说|问|写道|输入|原话|要求|需求)?\s*[:：]\s*",
    re.I)
# 闸 2 附加：markdown 粗体 / 引用 / 列表符号开头的碎片（用户原话里被摘出来的一小段），整条丢
_MARKUP_PREFIX = re.compile(r"^\s*(?:\*\*|__|>\s|[-*+]\s|#+\s|`)\s*")
# 粗体强调的**符号**（不是脏内容本身）：他自己把一句话加粗强调时，去掉记号就是原话。
# 上游三个原话出口（census 的 `projects.top[].quotes` / semantics 的语义素材 / narrative 的金句）已经统一成
# 「剥符号、留文字」，themes 这一处跟上同一口径：`**重点**这段` → `重点这段`；只有剥完为空（纯 `**` / `** **`）
# 才算脏句。`__` 不在此列：`foo__bar` 这种标识符里它就是正文，剥了等于改他的原话。
_BOLD = re.compile(r"\*\*")
# 闸 2：命令行 / 日志 / 代码片段的特征词（命中任一条就整条丢）
_CMD_TOKENS: tuple[str, ...] = (
    "`", "$(", "${", "|", "&&", "||", "; ", "> ", ">> ", "~/", "./",
    "sudo ", "curl ", "wget ", "python3 -", "python -", "pip ", "npm ", "pnpm ", "yarn ",
    "git diff", "git status", "git log", "git push", "git clone", "docker ", "kubectl ",
    "systemctl ", "brew ", "chmod ", "nohup ", "sed -", "awk ", "grep ", "ls -", "tail -",
    "head -", "echo ", "export ", "=== ", "{\"", "[{", "#!/",
)
# 闸 2：日志形态（大写词走独立正则，避免把中文里的 warn 之类误杀）
_LOG_SHAPE = re.compile(r"(\bERROR\b|\bWARN(?:ING)?\b|\bFATAL\b|\bTraceback\b|\bException\b"
                        r"|\bat\s+[\w.]+\([\w.]+\.(?:py|js|ts|go|java):\d+\)|\bFile\s+\"|\bline\s+\d+,)")
# 闸 2：以 - / > / | 等符号开头的行（粘贴进来的命令块 / 引用块 / 表格行）
_LINE_MARK = re.compile(r"^\s*(?:[-*>|]|\d+[.)]\s)")
# 首尾标点统一时要掐掉的边（长句中间的标点不动）
_EDGE_CHARS = "「」『』【】（）()[]“”‘’\"'`*#>-—–·.,;:!?。，、；：！？…～~ \t\r\n"

_ABS_PATH = re.compile(r"(?:/Users/[\w.\-]+|/home/[\w.\-]+|[A-Za-z]:[\\/][\w.\\\-]+|~/[\w.\-]+)")
_SECRET = re.compile(r"(?i)\b(sk-[A-Za-z0-9_\-]{8,}|gh[pousr]_[A-Za-z0-9]{8,}|AKIA[0-9A-Z]{12,}"
                     r"|Bearer\s+[A-Za-z0-9._\-]{8,})")
_KEYNAME = re.compile(r"\b[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+\b")   # tokens.cache_hit_ratio 这类内部键名
# 文件名不算内部键名：`readme.md` / `pytest.ini` 是他在说事，不是 JSON 路径（判成键名会把真指令一起丢掉）
_FILE_EXT = frozenset((
    "py", "md", "txt", "rst", "json", "jsonl", "ts", "tsx", "js", "jsx", "html", "htm", "css", "scss",
    "yml", "yaml", "toml", "ini", "cfg", "conf", "env", "sh", "zsh", "bash", "lock", "log", "csv",
    "sql", "db", "sqlite", "png", "jpg", "jpeg", "webp", "gif", "svg", "pdf", "docx", "xlsx", "pptx",
    "go", "rs", "java", "kt", "swift", "rb", "php", "pl", "lua", "c", "h", "cc", "cpp", "hpp", "m", "mm",
))
_HASH_SEG = re.compile(r"^(?:[0-9a-f]{6,}|\d{3,})$", re.I)
_SLUG_SHAPED = re.compile(r"[-_/\\]")          # 目录名形态：得先人话化，不许直接把 slug 当标题
_LATIN_WORD = re.compile(r"[A-Za-z]{3,}")     # 一个 ≥3 字母的英文词也算人话标题（Coord / Site / Docs）
# 占位名的判定**不在这里写**：唯一真相源是 privacy.is_placeholder_project（census 的 projects.top 用同一份），
# 各处各写一份清单就会分叉——主题侧挡住了、卡片上照样裸出 Project，正是那张票。
# v4.2 §3.2：模型不许自己写数字（Session 数 / 百分比 / 日期由渲染层带），`Familiar147` 这种产品名不算
_DIGITS = re.compile(r"(?<![A-Za-z0-9])\d+(?![A-Za-z0-9])")

# ---- 契约 v4.2 §3.3：整条脏输入（进池即丢，不进任何后续闸）----
_MD_FRAGMENT = re.compile(
    r"(?m)(?:用户要求\s*[:：]\s*\*\*|^\s{0,3}#{1,6}\s|\*\*|\|\s*:?-{2,}|^\s*[-*+]\s+\*\*|```|~~~|^\s*\||<!--|-->)")
_CONTROL_CMD = re.compile(r"^\s*(?:撤回|撤销|取消|停止|中断|暂停|重来|恢复|别停|停一下|先停|放弃|跳过|重置)")
_TRACE_SHAPE = re.compile(
    r"(?m)(?:^\s*Traceback\s+\(most\s+recent\s+call\s+last\)|^\s*at\s+[\w.$]+\(|^\s*File\s+\""
    r"|^\s*\w*(?:Error|Exception):)")
_BARE_URL = re.compile(r"(?i)^\s*(?:https?|ftp|file)://\S+\s*$")
_BARE_PATH = re.compile(r"(?i)^\s*(?:(?:/[\w.\-]+){2,}/?|~/[\w.\-/]+|[A-Za-z]:[\\/][\w.\\\-/]+)\s*$")
_BARE_HASH = re.compile(r"^\s*(?:[0-9a-f]{7,}|\d{6,})\s*$", re.I)
# 上屏闸：与 templates/wrapped.html 里那段「最后一道闸」同一个判据（后端先丢，免得屏幕上再少一条）
_SCREEN_GATE = re.compile(
    r"(?:用户要求\s*[:：]|\*\*|another\s+[\w.\- ]*session\s+sent|system[-_ ]reminder|tool[_ -]?call"
    r"|\byou\s+are\b|^你是\s*\w|【先做】|[<>`{}]|(?:curl|python3?|npm|ssh|bash|git)\s|^检查\s*[:：]|\d+\.\s+【)",
    re.I)

# 动作 / 祈使词：一句人话指令里总得有一个（纯名词短语不是指令）
_ACTION_WORDS: tuple[str, ...] = (
    "写", "改", "加", "删", "查", "读", "跑", "起", "装", "修", "建", "拆", "调", "测", "找", "补", "换", "拉", "提",
    "合", "停", "发", "迁", "搬", "扫", "画", "数", "清", "算", "排", "对", "核", "定", "比", "看", "讲", "说",
    "发版", "发布", "重构", "对齐", "收敛", "整理", "生成", "实现", "确认", "核对", "联调", "覆盖", "复现",
    "定位", "优化", "精简", "收尾", "提交", "落地", "记录", "梳理", "补上", "过一遍", "跑一遍", "看一眼",
    "请", "帮我", "麻烦", "给我", "把这", "把所", "别", "不要", "先", "再", "直接", "必须", "务必", "一律",
    "不许", "记得", "尽量", "需要", "能不能", "按", "照",
)

# 主题 summary 的动作词表：(人话动作名, 命中词)。与 semantics 的口径一致，但本文件自己列一份
# （跨模块取别人的私有名字会把两个模块绑死；这里只影响兜底 summary 的措辞）。
_ACTIVITY: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("发版", ("发版", "发布", "打包", "上线", "release", "ship", "publish")),
    ("写文档", ("文档", "说明", "readme", "手册", "介绍页")),
    ("重构", ("重构", "refactor", "拆分", "清理", "收敛")),
    ("排障", ("报错", "异常", "崩溃", "失败", "bug", "traceback", "修", "排查", "定位")),
    ("测试", ("测试", "单测", "用例", "pytest", "回归")),
    ("部署", ("部署", "docker", "服务器", "deploy", "上线环境")),
    ("看数据", ("数据", "统计", "报表", "指标", "分析", "对账")),
    ("改页面", ("页面", "样式", "css", "前端", "组件", "布局", "渲染")),
    ("接模型", ("模型", "提示词", "prompt", "llm", "推理")),
    ("联调", ("联调", "对接", "接口", "api")),
)
# 动作词的英文说法（键与 _ACTIVITY 的 label 一一对应）：只在英文产物里替换措辞，
# 命中规则仍走上面那张表——中文原话里的「文档 / 发版」照样认得出来，只是显示成英文动作。
_ACTIVITY_EN: dict[str, str] = {
    "发版": "shipping",
    "写文档": "writing docs",
    "重构": "refactoring",
    "排障": "debugging",
    "测试": "testing",
    "部署": "deploying",
    "看数据": "digging through data",
    "改页面": "changing the UI",
    "接模型": "wiring up models",
    "联调": "integration work",
}

# 契约 §0 / §3.2 的禁用词（出现即为 bug：评测会扫），外加脱敏双轨的遗留标签
_BANNED: tuple[str, ...] = (
    "AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式", "含估算来源", "含代理价",  # annual-words: ignore 过滤表/反例必须列举这些词，否则模型不知道要避开
    "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour", "Project A", "Project B", "Project C",  # annual-words: ignore 过滤表/反例必须列举这些词，否则模型不知道要避开
    "某个凌晨的一次求助", "含估算", "safe 轨",
    "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单",  # annual-words: ignore v4.2 §3.2 新增禁用词，过滤表必须列举
    "会话",  # annual-words: ignore v4.2 §3.2：展示文本一律写人话「对话」，过滤表必须列举
)

# 目录名人话化时要丢的占位段（worktree 后缀 / 临时目录词）
_SLUG_FILLER = frozenset({"wt", "tmp", "temp", "master", "main", "dev", "bak", "copy", "old", "new", "git"})

# 兜底 summary 的句式（按主题序号轮换，只换说法不换事实）
_SUMMARY_ACTS: tuple[str, ...] = (
    "{n} 个对话，主要在{acts}上",
    "{n} 个对话都落在这儿，主力是{acts}",
)
# 一句原话都没有时的写法：只有数字与位置，不猜他在干什么；按序号轮换，免得三条主题一字不差
_SUMMARY_PLAIN: tuple[str, ...] = (
    "{n} 个对话花在这个目录",
    "{n} 个对话都留在这个目录里",
    "{n} 个对话来来回回都在这一摊",
)
# 英文兜底 summary：三档与中文一一对应（动作 / 原话 / 只有数字与位置）。
# `unit` 由 _summary 按 1 / 复数传入；原话照抄，永远不翻译。
_SUMMARY_ACTS_EN: tuple[str, ...] = (
    "{n:,} {unit}, mostly spent on {acts}",
    "{n:,} {unit} all landed here, mostly {acts}",
)
_SUMMARY_PLAIN_EN: tuple[str, ...] = (
    "{n:,} {unit} went into this folder",
    "{n:,} {unit} stayed in this folder",
    "{n:,} {unit} kept circling back to this one",
)

# 真人原话池可能挂在 census 的这些键上（上游给哪个就用哪个；一个都没有 → Prompt 块输出空，不编）
_POOL_KEYS: tuple[str, ...] = ("prompt_pool", "prompts_pool", "user_texts", "user_lines", "user_sentences",
                               "corpus", "quotes", "first_lines")
_POOL_PATHS: tuple[tuple[str, ...], ...] = (
    ("activity", "latest_night", "text"), ("activity", "latest_night", "quote"),
    ("activity", "busiest_day", "quote"), ("activity", "busiest_day", "text"),
)


# ---------------------------------------------------------------- 取值小工具


def _at(node: Any, *path: str) -> Any:
    """按点号路径取值：中途断了就返回 None（census 是外部 dict，缺键是常态不是异常）。"""
    cur = node
    for key in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def _int(node: Any, *path: str) -> int:
    """路径上的整数：bool / 字符串 / None 一律当 0（census 里的数已经过 _finite）。"""
    value = _at(node, *path)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _num(node: Any, *path: str) -> float:
    value = _at(node, *path)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _list(node: Any, *path: str) -> list:
    value = _at(node, *path)
    return value if isinstance(value, list) else []


def _as_int(value: Any) -> int:
    """Session 数：上游给 str / float / None 都落到 int（坏值当 0，负数也当 0）。"""
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


def _flat(value: Any) -> str:
    """对位 / 去重用的扁平键：去掉分隔符与大小写（`_pm_deliverable_assets` == `Pm Deliverable Assets`）。"""
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(value or "").lower())


def _latin_words(text: Any) -> list[str]:
    """英文词计数用：只认 ≥2 个字母的拉丁词（数字、标点、中文引文都不算）。"""
    return re.findall(r"[A-Za-z][A-Za-z'’\-]{1,}", str(text or ""))


def _session_unit(n: int) -> str:
    """英文的 Session 单复数：1 Session / 2 Sessions（中文那边固定「个 Session」，不用这个）。"""
    return "Session" if n == 1 else "Sessions"


def _action_en(label: str) -> str:
    """动作词 → 英文措辞：只换显示语言，不换命中规则；未知词原样保留（不编翻译）。"""
    return _ACTIVITY_EN.get(label, label)


def _translate_action_word(word: str) -> str:
    """关键词 → 英文动作词：命中 _ACTIVITY 的任一 key 就换成那张表的英文说法，否则原样保留。"""
    for label, keys in _ACTIVITY:
        if word == label or word in keys:
            return _action_en(label)
    return word


def _base(value: Any) -> str:
    """路径 / 目录名 → 末级目录名（三平台都认）。"""
    return re.split(r"[\\/]", str(value or "").strip())[-1].strip()


def _row_key(*values: Any) -> str:
    """一行项目的对位键：末级目录名去掉分隔符（语义行靠它把 census 行接回来，避免同一目录两条主题）。"""
    for value in values:
        key = _flat(_base(value))
        if key:
            return key
    return ""


def _strict_identity(census: dict, semantic: dict | None = None) -> bool:
    """当前 census 的项目身份契约：主题行按 project_id 对位，绝不把同名不同项目合并。"""
    projects = census.get("projects") if isinstance(census.get("projects"), dict) else {}
    if projects.get("identity_schema") == PROJECT_IDENTITY_SCHEMA:
        return True
    if any(isinstance(row, dict) and row.get("project_id") for row in (projects.get("top") or [])):
        return True
    semantic_rows = semantic.get("projects") if isinstance(semantic, dict) else None
    return any(isinstance(row, dict) and row.get("project_id") for row in (semantic_rows or []))


def _name_tokens(*values: Any) -> set[str]:
    """名字线索词：末级目录名按分隔符切段（中文整段算一个词），丢纯哈希 / 纯数字与单字符。

    `Familiar147-wt-annual-report` → {familiar147, wt, annual, report}；`Alpha` → {alpha}。
    只用来判「两行说的是不是同一个目录」，不参与任何标题拼装。
    """
    out: set[str] = set()
    for value in values:
        base = _base(value)
        if not base:
            continue
        for part in re.split(r"[^0-9A-Za-z\u4e00-\u9fff]+", base):
            token = part.strip().lower()
            if len(token) >= 2 and not _HASH_SEG.match(token):
                out.add(token)
    return out


def _shares_name(row: dict, item: dict) -> bool:
    """census 行与 semantic 行是不是同一个目录 —— 第二轮改名的**唯一**放行条件（G1）。

    两条口径任一命中才算同一目录：①两边名字线索词有交集（`alpha` / `Alpha`）；
    ②census 行的末级目录名出现在 semantic 的 name / cwd 里（`薪酬复核` ⊂ `薪酬复核与报表`）。
    **Session 数相同不构成证据**：12 场归到另一个目录名下，正是那张「命名幻觉」票。
    """
    mine = [raw for raw in (row.get("names") or ()) if raw]
    theirs = [str(item.get("name") or ""), str(item.get("cwd") or "")]
    if _name_tokens(*mine) & _name_tokens(*theirs):
        return True
    for raw in mine:
        base = _base(raw).lower()
        if len(base) < 3:            # 「p4」这种短段在任何名字里都能撞上，不足以当证据
            continue
        if any(base in other.lower() for other in theirs if other):
            return True
    return False


# ---------------------------------------------------------------- 清洗
def _scrub(text: str) -> str:
    """原话二次脱敏：privacy.clean 是唯一定义处，这里只是第二道防线（密钥 / 路径形状宁可多遮）。"""
    try:
        from .privacy import clean  # 延迟 import：本模块不该在 import 期依赖隐私层
    except ImportError:
        return _SECRET.sub(f"[{MASK_TOKEN}]", text)
    return clean(text)


def _strip_bold(text: Any) -> str:
    """剥符号、留文字：把粗体记号（`**`）去掉，留下里面的字（`**重点**这段` → `重点这段`）。

    只剥记号，不碰正文：剥完为空（纯 `**` / `** **`）由调用方按脏句丢掉，绝不把整条原话连字一起扔。
    """
    return _BOLD.sub("", str(text or ""))


def _tidy(text: Any) -> str:
    """一句话的展示形态：折空白、剥粗体记号、去首尾引号与列表符号、过脱敏、再折一次空白。"""
    raw = re.sub(r"\s+", " ", _strip_bold(text)).strip()
    raw = raw.strip("「」“”\"'`*#>·-— ")
    if not raw:
        return ""
    return re.sub(r"\s+", " ", _scrub(raw)).strip()


def _has_key_name(text: str) -> bool:
    """有没有 JSON 内部键名形态（`tokens.cache_hit_ratio`）：文件名后缀（`.md` / `.json`）不算。"""
    for match in _KEYNAME.finditer(str(text or "")):
        tail = match.group(0).rsplit(".", 1)[-1].lower()
        if tail not in _FILE_EXT:
            return True
    return False


def _banned(text: str) -> bool:
    """禁用词与内部键名：标题 / summary / 原话只要沾上一个就不进结果。"""
    low = str(text or "")
    if any(word.lower() in low.lower() for word in _BANNED):
        return True
    return _has_key_name(low)


def _is_injection(raw: Any) -> bool:
    """闸 1：跨 Agent 注入 / 会话结构注入 → 整条丢。

    前缀命中即丢：`Another Claude session sent a message: B2-2 我接了（云电脑查看器黑边/比例）` 后面
    那句人话是别的 Agent 说的，不是用户口头禅；这条在真机 p4 上出现了 3 次，靠频次闸拦不住，只能在这儿丢。
    """
    body = str(raw or "")
    if _INJECT_ANY.search(body):
        return True
    return any(_INJECT_PREFIX.match(line) for line in body.splitlines())


def _is_markup(raw: Any) -> bool:
    """§3.3：Markdown / HTML 碎片（`用户要求：**`、`## `、表格行、代码围栏、`<!-- 变量：`）→ 整条丢。

    文档标题与派单模板的残片在真机语料里到处都是；它们进了池子就会被断句成「像人话」的碎片，
    最后印在 P4 最大字上（`用户要求：**把所有功能做完` 就是这么来的）。
    """
    return bool(_MD_FRAGMENT.search(str(raw or "")))


def _is_control(raw: Any) -> bool:
    """§3.3：控制命令（`撤回刚才的停止指令` / `停一下` / `重来`）→ 整条丢。

    这类话是一次性的操作口令，不是「他常对 AI 说什么」；只在整条很短时判（长句里的「停止」是正事）。
    """
    body = " ".join(str(raw or "").split())
    return bool(_CONTROL_CMD.match(body)) and len(body) <= CONTROL_CMD_MAX


def _is_command_like(raw: Any) -> bool:
    """闸 2：命令行 / 日志 / 代码片段 / 堆栈 → 整条丢（一次性运维动作不是高频习惯）。"""
    body = str(raw or "")
    if _LOG_SHAPE.search(body) or _TRACE_SHAPE.search(body):
        return True
    if any(token in body for token in _CMD_TOKENS):
        return True
    return any(_LINE_MARK.match(line) for line in body.splitlines() if line.strip())


def _dirty(raw: Any) -> bool:
    """契约 §3.3 的硬过滤（True = 这条不许进池、不许上屏）。

    命名口径沿用契约点名的六类：跨 Agent 注入、宿主注入标签、文档头 / Markdown 碎片、控制命令、
    代码块与报错堆栈、裸 URL / 绝对路径 / 纯哈希；再加两条本项目自己的围墙：
    上屏闸（渲染层会丢的字符与句式）与禁用词（§3.2）。

    v5 收口：粗体记号（`**`）**不算脏内容**——先剥符号再看剩下的字，跟上游三个原话出口一个口径。
    `**重点**这段` 剥成 `重点这段` 照样进池、照样上屏；只有剥完为空的（纯 `**` / `** **`）才丢。
    """
    body = " ".join(str(raw or "").split())
    if not body:
        return True
    body = " ".join(_strip_bold(body).split())
    if not body:                    # 整条只有粗体记号：没有文字可留，仍然按脏句丢
        return True
    if privacy.is_non_evidence_text(body):
        return True
    if _is_injection(body) or _is_markup(body) or _is_control(body) or _is_command_like(body):
        return True
    if _URL.search(body) or _ABS_PATH.search(body) or _SECRET.search(body):
        return True
    if _BARE_URL.match(body) or _BARE_PATH.match(body) or _BARE_HASH.match(body):
        return True
    if _SCREEN_GATE.search(body):
        return True
    return _banned(body)


# ---------------------------------------------------------------- 高频 Prompt（纯规则）
def _sentences(raw: Any) -> Iterable[str]:
    """一段原话 → 候选句：先按句末标点断，超长的再按逗号断（真人一句话里常塞三种需求）。"""
    text = str(raw or "")
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        for part in _SENT_SPLIT.split(line):
            body = part.strip()
            if not body:
                continue
            if len(body) <= PROMPT_LEN_MAX:
                yield body
                continue
            for clause in _CLAUSE_SPLIT.split(body):
                piece = clause.strip()
                if PROMPT_LEN_MIN <= len(piece) <= PROMPT_LEN_MAX:
                    yield piece
                    break


_EN_WORD = re.compile(r"[A-Za-z]+(?:['’-][A-Za-z]+)*")
_EN_ACTION = re.compile(
    r"^(?:(?:can|could|would|will) you )?(?:please[, ]+|kindly )?(?:do not |don't |never )?"
    r"(?:review|keep|check|fix|explain|show|write|rewrite|summarize|summarise|translate|help|make|"
    r"add|remove|update|change|refactor|run|test|find|compare|give|tell|read|use|build|create|"
    r"verify|analyze|analyse|list|look|try|avoid|leave|focus|simplify|include|debug|implement)\b", re.I)


def _has_action(text: str) -> bool:
    if not _CJK.search(text):
        return bool(_EN_ACTION.match(text))
    return any(word in text for word in _ACTION_WORDS)


def _is_instruction(text: Any, *, allow_english: bool = True) -> bool:
    """中文动作句与英文祈使句共用隐私、注入和模板过滤。"""
    body = str(text or "").strip()
    size = len(body)
    if size < PROMPT_LEN_MIN or size > PROMPT_LEN_MAX:
        return False
    if len(_CJK.findall(body)) < 2:
        if not allow_english or _CJK.search(body) or len(_EN_WORD.findall(body)) < 3:
            return False
    if _TAG.search(body) or _TEMPLATE.search(body):
        return False
    if _SYSTEM_INJECT.search(body) or _PRODUCT_TEST.search(body):
        return False
    if _SCHEMA.search(body):
        return False
    if MASK_TOKEN in body:                     # 已遮过的原话没有信息量
        return False
    if _dirty(body):                           # §3.3 + 上屏闸 + 禁用词（含 §3.2 的「会话」）
        return False
    return _has_action(body)


def is_english_prompt(row: dict) -> bool:
    """Only repeated, screened English instructions may bypass the generic request filter on P4."""
    text = str(row.get("text") or "")
    count = row.get("count")
    return isinstance(count, int) and count >= 2 and not _CJK.search(text) and _is_instruction(text)


def _dedup_key(text: str) -> str:
    """同义去重键：去掉空白与标点、小写，中文取前 12 字，英文保留全句以区分相同的祈使句开头。"""
    compact = re.sub(r"[\s\W_]+", "", text or "", flags=re.UNICODE).lower()
    return compact[:PROMPT_DEDUP] if _CJK.search(text) else compact


def _strip_edges(text: Any) -> str:
    """首尾标点统一：把两边的引号 / 句末标点 / 列表符号掐掉，中间的标点一个不动。"""
    body = str(text or "").strip()
    previous = None
    while body and body != previous:
        previous = body
        body = body.strip(_EDGE_CHARS)
    return body


def _strip_speaker(line: Any) -> str:
    """去掉行首说话人标签：「用户：先读 CLAUDE.md」→「先读 CLAUDE.md」。"""
    return _SPEAKER.sub("", str(line or "")).strip()


def _clean_entry(raw: Any) -> str:
    """闸 1 的清洗段：逐行去说话人标签、统一首尾标点、丢空行；保留换行供后面断句。

    v5 起 `#` 开头的行整行不留（`## 变量表` 洗掉井号就变成一句「像人话」的碎片，§3.3 点名要丢的就是它）。
    粗体记号在这一步就剥掉（`**重点**这段` → `重点这段`）：剥完只剩符号的行等于空行，一并丢。
    """
    parts: list[str] = []
    for line in str(raw or "").splitlines():
        if re.match(r"^\s{0,3}#{1,6}\s", str(line or "")):
            continue
        piece = _strip_edges(_strip_speaker(_MARKUP_PREFIX.sub("", _strip_bold(line))))
        if piece:
            parts.append(piece)
    return "\n".join(parts)


def _cjk_ratio(text: str) -> float:
    """中文占比：按非空白字符算（空白不算「不像人话」的减分项）。"""
    body = re.sub(r"\s+", "", str(text or ""))
    if not body:
        return 0.0
    return len(_CJK.findall(body)) / float(len(body))


def _prompt_score(row: dict) -> float:
    """人话优先打分：次数 * 2 + 中文占比 * 3 - 长度惩罚（长句略降权，短口吻升权）。"""
    text = str(row.get("text") or "")
    count = int(row.get("count") or 0)
    if not _CJK.search(text) and _has_action(text):
        words = _EN_WORD.findall(text)
        penalty = min(PROMPT_PENALTY_CAP, max(0, len(words) - 6) * PROMPT_PENALTY_STEP)
        return count * PROMPT_COUNT_WEIGHT + PROMPT_CJK_WEIGHT - penalty
    penalty = min(PROMPT_PENALTY_CAP, max(0, len(text) - PROMPT_PENALTY_LEN) * PROMPT_PENALTY_STEP)
    return count * PROMPT_COUNT_WEIGHT + _cjk_ratio(text) * PROMPT_CJK_WEIGHT - penalty


def _row_texts(row: dict, limit: int = ROW_SAMPLE_CAP) -> list[str]:
    """`projects.top[].quotes` / `samples` → 这个目录自己的真人原话（已过硬过滤，最多 limit 条）。

    Wave 2 的 census 会把每个项目 6–10 条首句挂到 `quotes` 上（契约 §6.4，只作内部传参）。
    拿到它就是 L3 的「证据」：主题 summary 只能从这儿与目录名里长出来。
    """
    out: list[str] = []
    for key in ("quotes", "samples"):
        block = row.get(key)
        for item in block if isinstance(block, list) else ():
            if isinstance(item, str):
                text = item
            elif isinstance(item, dict):
                text = item.get("text") or item.get("quote") or item.get("sentence") or ""
            else:
                text = ""
            if _dirty(text):            # 原始形态就脏：先丢，别让 _tidy 把 `## ` 洗成一句人话
                continue
            tidy = _tidy(text)
            if tidy and tidy not in out and not _dirty(tidy):
                out.append(tidy)
    return out[:limit]


def _pool(census: dict) -> list[str]:
    """真人原话池：census 上任何一处存着用户原话的键都吃，一个都没有就返回空（Prompt 块随之隐藏）。

    v5 起也吃每个项目自己的 `quotes` / `samples`（已在池里的原话不重复计一次，免得频次虚高）。
    """
    out: list[str] = []

    def take(value: Any) -> None:
        if isinstance(value, str):
            if value.strip():
                out.append(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    if item.strip():
                        out.append(item)
                elif isinstance(item, dict):
                    for key in ("text", "quote", "line", "phrase", "first"):
                        piece = item.get(key)
                        if isinstance(piece, str) and piece.strip():
                            out.append(piece)
                            break

    for key in _POOL_KEYS:
        take(census.get(key))
    for path in _POOL_PATHS:
        take(_at(census, *path))
    # keywords.phrases 是契约 §6 给的兜底素材：2–6 字的口头禅大多过不了长度闸，留着不吃亏
    for row in _list(census, "keywords", "phrases"):
        take(row)
    seen = {" ".join(item.split()) for item in out}
    for row in _list(census, "projects", "top"):
        if not isinstance(row, dict):
            continue
        for text in _row_texts(row):
            if text not in seen:            # 同一句既在池里又挂在项目上：只算池里那一次
                seen.add(text)
                out.append(text)
    return out


def _evidence_samples(value: Any) -> list[str]:
    """topic_evidence 里挂在行上的原话样本：清洗、去重、截断，只给模型当归纳证据。"""
    out: list[str] = []
    for item in value if isinstance(value, list) else ():
        text = item if isinstance(item, str) else (
            item.get("text") or item.get("quote") or item.get("sentence") or "" if isinstance(item, dict) else "")
        if not isinstance(text, str) or not text.strip() or _dirty(text):
            continue
        tidy = _tidy(text)
        if not tidy or _dirty(tidy):
            continue
        short = _short(tidy, SAMPLE_CHARS)
        if short and short not in out:
            out.append(short)
    return out


def _topic_evidence(census: dict) -> tuple[list[dict], list[dict]]:
    """读取 census 的全量频次账本 `topic_evidence`（新盘面）→ (top_workspaces, top_topic_signals)。

    旧夹具没有这个键时返回两个空列表，由调用方退回 corpus_samples 的既有路径。
    这里只做清洗 / 截断 / 类型收敛，不改写频次，让模型按真实 sessions 排位。
    """
    block = census.get("topic_evidence") if isinstance(census, dict) else None
    if not isinstance(block, dict):
        return [], []
    workspaces: list[dict] = []
    for row in block.get("workspaces") if isinstance(block.get("workspaces"), list) else ():
        if not isinstance(row, dict):
            continue
        label = _tidy(row.get("label") or row.get("name") or "")
        if not label:
            continue
        workspaces.append({
            "label": label,
            "sessions": _as_int(row.get("sessions")),
            "days": _as_int(row.get("days")),
            "tokens": _as_int(row.get("tokens")),
            "samples": _evidence_samples(row.get("samples")),
        })
    signals: list[dict] = []
    for row in block.get("topic_signals") if isinstance(block.get("topic_signals"), list) else ():
        if not isinstance(row, dict):
            continue
        term = _tidy(row.get("term") or row.get("word") or "")
        if not term:
            continue
        signals.append({
            "term": term,
            "sessions": _as_int(row.get("sessions")),
            "samples": _evidence_samples(row.get("samples")),
        })
    return workspaces[:TOPIC_WORKSPACE_CAP], signals[:TOPIC_SIGNAL_CAP]


def _corpus(census: dict) -> list[str]:
    """census 里的真人正文语料（已过硬过滤，去重）：判断「这一年到底有没有话可说」的唯一依据。

    一处原话都没有（TraceLab 那种只有 token / usage、没有 prompt 正文的盘面）就返回空，
    调用方据此输出 `themes: []` —— 主题是「归纳他在干什么」，没有正文就只剩目录名与占比，
    再往下写就只能写「整理全年会话记录」这种空话，比空着更糟。
    """
    out: list[str] = []
    seen: set[str] = set()

    def take(raw: Any) -> None:
        if not isinstance(raw, str) or _dirty(raw):  # 先按原始形态判脏（`## 标题` 洗掉井号就看不出来了）
            return
        text = _tidy(raw)
        if not text or text in seen or _dirty(text):
            return
        seen.add(text)
        out.append(text)

    for raw in _pool(census if isinstance(census, dict) else {}):
        take(raw)
    workspaces, signals = _topic_evidence(census if isinstance(census, dict) else {})
    for row in workspaces:
        for raw in row.get("samples") or ():
            take(raw)
    for row in signals:
        for raw in row.get("samples") or ():
            take(raw)
    return out


def _prompt_records(census: dict) -> list[tuple[str, tuple[str, ...]]]:
    """原始 Prompt 原料 → (文本, 贡献该文本的原消息事件键)。

    新 census 的 `prompt_pool` 同文去重，但每个字符串对象携带真实事件键集合：
    日期、项目、关键词等派生引用不再重复加频；不同消息说同一句则集合里有两个键。
    旧 census / 手工夹具没有事件键时按规范化原文跨视图去重，只记一次。
    """
    raw_items = _pool(census if isinstance(census, dict) else {})
    stored = census.get(privacy.PROMPT_EVENT_INDEX_KEY) if isinstance(census, dict) else None
    if isinstance(stored, dict) and stored:
        by_text: dict[str, tuple[str, ...]] = {}
        for text, ids in stored.items():
            if not isinstance(text, str) or not text.strip():
                continue
            if not isinstance(ids, (list, tuple, set, frozenset)):
                continue
            clean_ids = tuple(sorted({str(item) for item in ids if isinstance(item, str) and item}))
            if clean_ids:
                by_text[text] = clean_ids
        if by_text:
            out: list[tuple[str, tuple[str, ...]]] = []
            seen: set[str] = set()
            for item in raw_items:
                if not isinstance(item, str):
                    continue
                text = str(item)
                if text in seen or text not in by_text:
                    continue
                seen.add(text)
                out.append((text, by_text[text]))
            return out
    event_mode = any(isinstance(item, str) and bool(getattr(item, "event_ids", None)) for item in raw_items)
    if event_mode:
        return [(str(item), tuple(sorted(getattr(item, "event_ids"))))
                for item in raw_items
                if isinstance(item, str) and getattr(item, "event_ids", None)]
    out: list[tuple[str, tuple[str, ...]]] = []
    primary = census.get("prompt_pool") if isinstance(census, dict) and isinstance(census.get("prompt_pool"), list) else []
    primary_counts = Counter(_dedup_key(item) for item in primary if isinstance(item, str) and _dedup_key(item))
    # 旧数据没有事件键：同一视图里的真实重复取最大值保留，但不把 latest_night/projects 等派生视图相加。
    for field in _POOL_KEYS:
        values = census.get(field) if isinstance(census, dict) else None
        if not isinstance(values, list):
            continue
        counts = Counter(_dedup_key(item) for item in values if isinstance(item, str) and _dedup_key(item))
        for key, count in counts.items():
            if count > primary_counts[key]:
                primary_counts[key] = count
    used: Counter[str] = Counter()
    for item in raw_items:
        if not isinstance(item, str) or not item.strip():
            continue
        key = _dedup_key(item)
        # 同一来源池的重复是历史出现次数；`latest_night.text`/项目/关键词等派生视图只作兜底，
        # 不超过主池已有次数（不在主池的旧派生引用只记一次），避免一个事件经多视图膨胀。
        allowed = primary_counts.get(key, 1) if key else 0
        if not key or used[key] >= allowed:
            continue
        used[key] += 1
        out.append((item, ()))
    return out


def extract_prompts(census: dict) -> list[dict]:
    """年度高频 Prompt：原话池 → 清洗 → 形态 → 频次 → 去重 → 人话优先打分，取 3–5 条。

    一条真指令都抽不出来就返回空（P4 该块隐藏）；绝不拿跨 Agent 注入、一次性运维长文凑数。
    """
    allow_english = isinstance(census, dict) and census_language(census) == "en"
    records: list[tuple[str, tuple[str, ...]]] = []
    # 一次性长指令（用户成段贴的需求/派单）从来不是「口头禅」：整条 > 60 字直接不看，
    # 否则断句后会把「用户要求：**把所有功能做完」这种碎片当成高频习惯印上首页。
    for raw, events in _prompt_records(census):
        if len(str(raw or "").strip()) > PROMPT_ONCE_LEN_MAX:
            continue
        if not isinstance(raw, str) or not raw.strip():
            continue
        # 闸 1 + 闸 2 + §3.3：注入 / Markdown 碎片 / 控制命令 / 命令行形态一律整条丢，
        # 后面的断句都省了（也免得切出像人话的碎片）
        if _dirty(raw):
            continue
        cleaned = _clean_entry(raw)
        if cleaned:
            records.append((cleaned, events))
    # 闸 3 的「一次性」按清洗后的整条计次：count == 1 就是只说过一次，不是习惯
    once_counts = Counter(_dedup_key(raw) for raw, _events in records)
    buckets: dict[str, Counter[str]] = {}
    event_buckets: dict[str, dict[str, set[str]]] = {}
    for raw, events in records:
        if once_counts[_dedup_key(raw)] == 1 and len(raw) > PROMPT_ONCE_LEN_MAX:
            continue                                    # 闸 3：一次性长文整条丢（80 字的运维排查）
        for sentence in _sentences(raw):
            if not _is_instruction(sentence, allow_english=allow_english):
                continue
            text = _strip_edges(_tidy(sentence))
            if len(text) < PROMPT_LEN_MIN or len(text) > PROMPT_LEN_MAX:
                continue
            if _dirty(text):
                continue                                # 断句可能切出 `sed -n` / `## ` 这类碎片，再过一遍
            key = _dedup_key(text)
            if events:
                # 同一原文里重复同一短语也只是同一个事件；同一事件跨原文出现也并入同一集合。
                event_buckets.setdefault(key, {}).setdefault(text, set()).update(events)
            else:
                buckets.setdefault(key, Counter())[text] += 1
    rows: list[dict] = []
    for counter in buckets.values():
        # 闸 4：同一条的不同写法取最短的（同长取出现最多的，再同取字典序，保证结果确定）
        text, _ = sorted(counter.items(), key=lambda kv: (len(kv[0]), -kv[1], kv[0]))[0]
        rows.append({"text": text, "count": sum(counter.values())})
    for variants in event_buckets.values():
        events = set().union(*variants.values()) if variants else set()
        # 展示写法沿用最短优先；频次是贡献该规范短语的唯一事件数，不是命中句数之和。
        text, _ids = sorted(variants.items(), key=lambda kv: (len(kv[0]), -len(kv[1]), kv[0]))[0]
        rows.append({"text": text, "count": len(events)})
    rows.sort(key=lambda row: (-_prompt_score(row), -row["count"], len(row["text"]), row["text"]))
    # “常对 AI 说的话”必须至少有 2 个独立原消息事件支持；单次原话计数仍为 1，可继续作合法引用，
    # 但不能仅因出现过一次就上 P4 气泡。旧数据无事件键时 Counter 的真实重复次数照旧适用。
    out = [row for row in rows if int(row.get("count") or 0) >= 2][:PROMPT_MAX]
    if len(out) < PROMPT_MIN:  # 3–5 条是目标，不是配额：抽不出第 3 条就少给，绝不拿脏句子凑
        log.debug("高频 Prompt 只抽到 %d 条（目标 %d–%d 条）", len(out), PROMPT_MIN, PROMPT_MAX)
    return out


# ---------------------------------------------------------------- 主题（目录 → 人话）
def _humanize(name: Any) -> str:
    """目录名 → 人话标题：取 basename、去下划线 / 连字符、丢纯哈希段与 worktree 占位段、首字母大写。"""
    raw = str(name or "").strip()
    if not raw:
        return ""
    base = re.split(r"[\\/]", raw)[-1].strip().strip(" .")
    if not base:
        return ""
    parts = [part for part in re.split(r"[-_\s.]+", base) if part]
    keep = [part for part in parts if not _HASH_SEG.match(part) and part.lower() not in _SLUG_FILLER]
    if not keep:
        keep = parts
    words = [part[0].upper() + part[1:] if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", part) else part for part in keep]
    return " ".join(words).strip()


def _title_ok(text: str, language: str = "zh") -> bool:
    """标题合格：4–24 字（英文 4–48 字符）、无禁用词 / 键名 / 路径 / 下划线、至少两个汉字或两个英文词（挡掉分词垃圾）。"""
    title = str(text or "").strip()
    cap = TITLE_MAX_EN if language == "en" else TITLE_MAX
    if not (TITLE_MIN <= len(title) <= cap):
        return False
    if _banned(title):
        return False
    if _URL.search(title) or _ABS_PATH.search(title) or _SCREEN_GATE.search(title):
        return False
    if any(ch in title for ch in ("_", "/", "\\", "{", "}", "|")):
        return False
    if re.fullmatch(r"[\W\d_]+", title):
        return False
    # 占位名（Project / Project A / Unknown / 未命名 / 纯数字）等于没起名：整条不进主题，绝不上屏。
    # 判定与 census 的 projects.top 用的是同一个函数（privacy.is_placeholder_project），不再各写一份。
    if privacy.is_placeholder_project(re.sub(r"(?:\s*相关(?:折腾)?|\s*的事)$", "", title).strip()):
        return False
    # 「用户 / 分支 / 先读」这类 2–3 字分词已经被长度闸挡掉；这里只补一条：至少两个汉字，或一个 ≥3 字母的英文词
    if len(_CJK.findall(title)) < 2 and not _LATIN_WORD.search(title):
        return False
    return True


def _title(name: Any, language: str = "zh", strip_cjk: bool = False) -> str:
    """语义名优先直接用（semantics.py 已经人话化过），不合格再走目录名直译；都不行返回空（这条主题不写）。

    `strip_cjk` 只给英文分支的**语义名**用：语义层常在英文项目名后接「文档相关 / 相关折腾」这类中文装饰，
    英文产物只保留项目名本身；census 里的原始项目名不走这条（用户项目名即使中英混排也原样保留）。
    """
    raw = str(name or "").strip()
    if not raw:
        return ""
    if language == "en" and strip_cjk and _CJK.search(raw):
        head = re.split(r"[\u4e00-\u9fff]", raw, maxsplit=1)[0].strip(" -_·,，")
        if head and head != raw:
            fitted = _fit_title(head, language)
            if _title_ok(fitted, language):
                return fitted
            return ""       # 英文前缀本身是占位名 / 不合格：不许把中文装饰整串印回英文报告
    # 目录名形态（连字符 / 下划线 / 斜杠）先人话化；语义层给的成品名原样优先（它已经人话化过一次）
    cands = (_humanize(raw), raw) if _SLUG_SHAPED.search(raw) else (raw, _humanize(raw))
    for cand in cands:
        fitted = _fit_title(cand, language)
        if _title_ok(fitted, language):
            return fitted
    return ""


def _fit_title(text: Any, language: str = "zh") -> str:
    """超长标题按词边界截到上限以内（中文 24 字 / 英文 48 字符；不切半个词、不留尾随符号）。"""
    title = str(text or "").strip()
    cap = TITLE_MAX_EN if language == "en" else TITLE_MAX
    if len(title) <= cap:
        return title
    cut = title[:cap]
    if " " in cut:
        cut = cut[:cut.rfind(" ")].strip()
    return cut


def _summary_ok(text: str, language: str = "zh") -> bool:
    """summary 合格：6–80 字（英文 6–160 字符）、无禁用词 / 键名 / 路径 / URL / 上屏闸字符。

    英文只卡「至少 4 个拉丁词」：摘要里可以出现中文项目名或逐字原话，但句子本身必须是英文。
    """
    body = str(text or "").strip()
    cap = SUMMARY_HARD_MAX_EN if language == "en" else SUMMARY_HARD_MAX
    if not (PROMPT_LEN_MIN <= len(body) <= cap):
        return False
    if _banned(body) or _URL.search(body) or _ABS_PATH.search(body) or _SCREEN_GATE.search(body):
        return False
    if language == "en":
        return len(_latin_words(body)) >= 4
    return len(_CJK.findall(body)) >= 4


def _actions(census: dict, language: str = "zh") -> list[str]:
    """主要动作词：从 keywords.top 里挑带动作语义的词（关键词是辅助素材，只进 prompt 素材，不进标题）。"""
    words: list[str] = []
    for row in _list(census, "keywords", "top"):
        word = str(row.get("word") if isinstance(row, dict) else row or "").strip()
        if not (2 <= len(word) <= 8) or not _CJK.search(word):
            continue
        if _banned(word) or word in words:
            continue
        words.append(word)
    act = [w for w in words if _has_action(w)]
    picked = (act + [w for w in words if w not in act])[:3]
    if language != "en":
        return picked
    out: list[str] = []
    for word in picked:
        translated = _translate_action_word(word)
        if translated not in out:
            out.append(translated)
    return out


def _row_actions(texts: list[str], language: str = "zh") -> list[str]:
    """一个项目自己的原话里认出来的动作词：命中最多的前 2 个（同分按词表顺序，结果确定）。

    兜底 summary 只写这层证据：动作词来自**这个目录自己的句子**，不是从别的目录借来的词。
    英文产物只换 label 的措辞，命中规则与中文完全同一张 _ACTIVITY 表。
    """
    lows = [str(text or "").lower() for text in texts if str(text or "").strip()]
    if not lows:
        return []
    hits: list[tuple[int, int, str]] = []
    for order, (label, keys) in enumerate(_ACTIVITY):
        count = sum(low.count(key.lower()) for low in lows for key in keys)
        if count:
            hits.append((-count, order, label))
    hits.sort()
    return [_action_en(label) if language == "en" else label for _count, _order, label in hits[:2]]


def _short(text: Any, limit: int) -> str:
    """折空白 + 截断：截了就补省略号，整串仍不超过 limit 个字。"""
    body = " ".join(str(text or "").split())
    if len(body) <= limit:
        return body
    return body[: max(0, limit - 1)].rstrip() + "…"


def _summary(row: dict, index: int = 0, language: str = "zh") -> str:
    """兜底 summary：**只用这个项目自己的证据**，按证据强弱三档降级。

    ① 它自己的原话里认出了动作词 → `N 个 Session，主要在发版、对齐上`（动作词来自它自己说的话）；
    ② 有原话但没认出动作 → `N 个 Session，常说的是「…」`（原话照抄，不改写）；
    ③ 一句原话都没有 → `N 个 Session 花在这个目录`（只有数字与位置，不猜他在干什么）。
    句式按 `index` 轮换：一屏三条全长成一句，读起来就是三段复制粘贴。

    英文分支（language == "en"）同样的三档与轮换，只换措辞：`N Sessions, mostly spent on …` /
    `N Sessions, most often saying "…"` / `N Sessions kept circling back to this one`。
    原话里的字一个都不动（可以是中文），只有外框是英文。
    """
    n = _as_int(row.get("sessions"))
    texts = [str(text) for text in (row.get("texts") or []) if str(text or "").strip()]
    acts = _row_actions(texts, language)
    texts = [text for text in texts if not localization.is_raw_request(text)]
    if language == "en":
        unit = _session_unit(n)
        if acts:
            cand = _SUMMARY_ACTS_EN[index % len(_SUMMARY_ACTS_EN)].format(
                n=n, unit=unit, acts=", ".join(acts))
            if _summary_ok(cand, "en"):
                return cand[:SUMMARY_SOFT_MAX_EN]
        if texts:
            quote = _short(texts[0], max(8, SUMMARY_SOFT_MAX_EN - 38))
            cand = f'{n:,} {unit}, most often saying "{quote}"'
            if _summary_ok(cand, "en"):
                return cand[:SUMMARY_SOFT_MAX_EN]
        plain = _SUMMARY_PLAIN_EN[index % len(_SUMMARY_PLAIN_EN)].format(n=n, unit=unit)
        return plain[:SUMMARY_SOFT_MAX_EN] if _summary_ok(plain, "en") else ""
    if acts:
        cand = _SUMMARY_ACTS[index % len(_SUMMARY_ACTS)].format(n=n, acts="、".join(acts))
        if _summary_ok(cand):
            return cand[:SUMMARY_SOFT_MAX]
    if texts:
        cand = f"{n} 个对话，常说的是「{_short(texts[0], SUMMARY_SOFT_MAX - 16)}」"
        if _summary_ok(cand):
            return cand[:SUMMARY_SOFT_MAX]
    plain = _SUMMARY_PLAIN[index % len(_SUMMARY_PLAIN)].format(n=n)
    return plain[:SUMMARY_SOFT_MAX] if _summary_ok(plain) else ""


def _semantic_title_ok(current: str, title: str, language: str) -> bool:
    """英文产物里，语义层生成的中文装饰名不许盖掉本来可用的英文项目名。

    现场：`Pm Deliverable Assets` 被语义层改成 `Pm Deliverable 文档与排障相关`，中文报告读着没问题，
    英文报告把这一整串印上 P4 就混进了中文。这里只在「语义名带汉字、而 census 行本来没有汉字」时保留
    census 的原名；两边都是中文（用户的项目名本身是中文）时照旧用语义名——用户项目名必须原样保留。
    """
    if language != "en" or not _CJK.search(str(title or "")):
        return True
    if not current:
        return True
    return bool(_CJK.search(str(current)))


def _project_rows(census: dict, semantic: dict, language: str = "zh") -> list[dict]:
    """主题素材行：census.projects.top 为主（带自己的原话），semantic 的人话名覆盖上来。

    对位键是末级目录名（`_row_key`）：同一目录在两边各出现一次是很正常的（census 给计数、
    semantic 给名字），对不上就会出现「同一个仓两条主题、Session 数还各算一遍」。
    落盘 / 演示稿里的语义行常把 `cwd` 抹成空串，这时第二轮才允许拿 Session 数当**筛子**：
    未认领的 census 行里恰好只有一条数相同，**并且** `_shares_name` 认出是同一个目录（名字有词级交集），
    才把名字覆盖上去；数相同但名字毫无交集 → 不许改名，也不许用它的计数新建一行（G1：12 场不许挂到
    另一个目录名下）；撞车（两个项目各 30 场且都同名）就放着当两条 —— 宁可多一条，也不把甲的名字安到乙头上。
    """
    if _strict_identity(census, semantic):
        rows: list[dict] = []
        by_pid: dict[str, dict] = {}

        def add(pid: str, title: str, sessions: int, texts: list[str], names: Iterable[Any]) -> None:
            if not pid or not title or sessions <= 0:
                return
            extra = [raw for raw in names if raw]
            row = by_pid.get(pid)
            if row is None:
                row = {"project_id": pid, "title": title, "sessions": sessions, "texts": list(texts), "names": extra}
                rows.append(row)
                by_pid[pid] = row
                return
            row["sessions"] = max(int(row["sessions"]), int(sessions))
            for text in texts:
                if text not in row["texts"]:
                    row["texts"].append(text)
            for raw in extra:
                if raw not in row["names"]:
                    row["names"].append(raw)

        top = [item for item in _list(census, "projects", "top") if isinstance(item, dict)]
        for item in top:
            if item.get("unnamed"):
                continue
            pid = str(item.get("project_id") or "").strip()
            # 权威显式项目名原样使用：不套占位词 / 长度 / 目录人话化规则。
            title = " ".join(str(item.get("name") or "").split())
            add(pid, title, _as_int(item.get("sessions")), _row_texts(item), (item.get("name"), pid))
        semantic_rows = semantic.get("projects") if isinstance(semantic, dict) else None
        for item in semantic_rows if isinstance(semantic_rows, list) else []:
            if not isinstance(item, dict) or item.get("unnamed"):
                continue
            pid = str(item.get("project_id") or "").strip()
            if not pid:
                continue
            # 已确认行只补证据与计数，不让模型给的 name 改掉权威名称；缺行时也只沿用显式名。
            title = " ".join(str(item.get("name") or "").split())
            add(pid, title, _as_int(item.get("sessions")), _row_texts(item), (item.get("name"), pid))
        rows.sort(key=lambda row: (-row["sessions"], row["title"], row["project_id"]))
        return rows

    rows = []
    by_key: dict[str, dict] = {}
    claimed: set[int] = set()

    def push(title: str, sessions: int, texts: list[str], key: str, names: Iterable[Any] = ()) -> dict | None:
        if not title or sessions <= 0:
            return None
        extra = [raw for raw in names if raw]
        if key and key in by_key:
            row = by_key[key]
            row["sessions"] += sessions
            for text in texts:
                if text not in row["texts"]:
                    row["texts"].append(text)
            for raw in extra:
                if raw not in row["names"]:
                    row["names"].append(raw)
            return row
        row = {"title": title, "sessions": sessions, "texts": list(texts), "names": extra}
        rows.append(row)
        if key:
            by_key[key] = row
        return row

    top = [item for item in _list(census, "projects", "top") if isinstance(item, dict)]
    named_top = [item for item in top if not item.get("unnamed")]
    unnamed_only = not named_top and any(item.get("unnamed") for item in top)
    for item in named_top:
        push(_title(item.get("name"), language), _as_int(item.get("sessions")), _row_texts(item),
             _row_key(item.get("name")), (item.get("name"), item.get("cwd")))
    pending: list[dict] = []
    for item in ([] if unnamed_only else _list(semantic, "projects")):
        if not isinstance(item, dict) or item.get("unnamed"):
            continue
        cwd = item.get("cwd") or ""
        key = _row_key(cwd, item.get("name"))
        raw_name = item.get("name") or cwd
        title = _title(raw_name, language, strip_cjk=True)
        row = by_key.get(key) if key else None
        if row is not None:                     # 同一个目录：人话名覆盖，计数取两边大的那个
            if title and _semantic_title_ok(row["title"], raw_name, language):
                row["title"] = title
            row["sessions"] = max(row["sessions"], _as_int(item.get("sessions")))
            for raw in (item.get("name"), cwd):
                if raw and raw not in row["names"]:
                    row["names"].append(raw)
            claimed.add(id(row))
            continue
        pending.append(item)
    for item in pending:                        # 二轮：cwd 被抹掉时，数相同 + 名字有交集 才算同一个目录
        sessions = _as_int(item.get("sessions"))
        raw_name = item.get("name") or ""
        title = _title(raw_name, language, strip_cjk=True)
        hits = [row for row in rows if id(row) not in claimed and sessions > 0 and row["sessions"] == sessions]
        if hits:
            same = [row for row in hits if _shares_name(row, item)]
            if title and len(same) == 1:
                if _semantic_title_ok(same[0]["title"], raw_name, language):
                    same[0]["title"] = title
                for raw in (item.get("name"), item.get("cwd")):
                    if raw and raw not in same[0]["names"]:
                        same[0]["names"].append(raw)
                claimed.add(id(same[0]))
                continue
            if not same:                        # 数一样但不是同一个目录：不改名，也不新建一行
                log.debug("语义行只靠 Session 数与 census 行对上、名字无交集，跳过：%r", item.get("name"))
                continue
        push(title, sessions, _row_texts(item), _row_key(item.get("cwd"), item.get("name")),
             (item.get("name"), item.get("cwd")))
    rows.sort(key=lambda row: (-row["sessions"], row["title"]))
    return rows


def _session_total(census: dict, rows: list[dict]) -> int:
    """总 Session：优先 census.sessions.total，没有就用目录 Session 之和（算占比的唯一分母）。"""
    total = _int(census, "sessions", "total") or _int(census, "scan", "sessions")
    if total <= 0:
        total = sum(row["sessions"] for row in rows)
    return total


def _normalize_shares(items: list[dict]) -> list[dict]:
    """占比规整：0 值的丢掉（零值隐藏），和 > 1 时等比缩到 1，四舍五入的溢出从最大项里扣。"""
    kept = []
    for item in items:
        share = round(max(0.0, min(1.0, float(item.get("share") or 0.0))), 4)
        if share <= 0:
            continue
        item["share"] = share
        kept.append(item)
    total = round(sum(item["share"] for item in kept), 6)
    if total > 1:
        for item in kept:
            item["share"] = round(item["share"] / total, 4)
        over = round(sum(item["share"] for item in kept) - 1.0, 6)
        if over > 0:
            top = max(kept, key=lambda item: item["share"])
            top["share"] = round(max(0.0, top["share"] - over), 4)
    return kept


def _offline_themes(census: dict, semantic: dict, language: str = "zh") -> list[dict]:
    """确定性兜底：前 2–3 个目录当主题，标题人话化，summary 只用该目录自己的证据，share = 目录 Session / 总 Session。"""
    rows = _project_rows(census, semantic, language)
    total = _session_total(census, rows)
    if total <= 0 or not rows:
        return []
    out: list[dict] = []
    for row in rows:
        if len(out) >= THEME_TARGET:
            break
        summary = _summary(row, len(out), language)
        if not summary:
            continue
        out.append({"title": row["title"], "summary": summary, "share": row["sessions"] / total})
    return _normalize_shares(out)


def _quote_themes(census: dict, language: str = "zh", *, allow_generic: bool = False,
                  corpus_override: list[str] | None = None, share_scale: float = 1.0) -> list[dict]:
    """没有具名项目时的主题（G2）：只从他的原话里认动作词，标题 0 项目名、0 编造（契约 §3.3）。

    现场：只有一个目录、字面还叫 `project` 的用户，`projects.top` 被命名闸整条剔掉，
    按目录拼标题那条路一条都长不出来，卡片上就一句「今年在忙什么」都没有。
    这一档只吃 `_corpus`（真人原话，已过硬过滤）里的动作词：
      - 标题 = 动作词 + 固定句式（`发版上的来回`），绝不出现项目名 / 目录名 / 数字；
      - summary = 优先逐字引用，只有指令时只说明动作；
      - share = 该动作词命中的原话条数 / 原话总条数 —— 没有具名项目就没有 Session 分母，
        这里**不编 Session 数**，只用「他在这个话题上说过几次」这个真实计数。
    同一动作只占一行，不用另一句原话重复展示同一份占比。
    英文分支用同一份分组与计数，只换标题 / 外框的措辞，原话逐字保留。
    """
    corpus = _corpus(census) if corpus_override is None else list(corpus_override)
    if len(corpus) < CORPUS_MIN:
        return []
    if _session_total(census, []) <= 0:
        return []            # 盘面本身没有 Session：这是空盘（零值隐藏要的 `[]`），不是「名字撑不起主题」
    groups: dict[str, list[str]] = {}
    for text in corpus:
        acts = _row_actions([text], language)
        if not acts:
            continue
        bucket = groups.setdefault(acts[0], [])
        if text not in bucket:
            bucket.append(text)
    total = len(corpus)
    out: list[dict] = []
    seen: set[str] = set()
    frames = _QUOTE_FRAMES_EN if language == "en" else _QUOTE_FRAMES
    summaries = _QUOTE_SUMMARY_EN if language == "en" else _QUOTE_SUMMARY
    soft = SUMMARY_SOFT_MAX_EN if language == "en" else SUMMARY_SOFT_MAX
    for act, texts in groups.items():
        if len(out) >= THEME_MIN:
            break
        title = _fit_title(frames[len(out) % len(frames)].format(act=act), language)
        if not _title_ok(title, language) or title in seen:
            continue
        summary = ""
        for text in texts:
            if localization.is_raw_request(text):
                continue
            for frame in summaries:
                cand = frame.format(q=_short(text, soft - 20))
                if _summary_ok(cand, language):
                    summary = cand[:soft]
                    break
            if summary:
                break
        if not summary:
            summary = f"You asked about {act}." if language == "en" else f"你也聊到了{act}。"
        seen.add(title)
        out.append({"title": title, "summary": summary, "share": round(len(texts) / total * share_scale, 4)})
    if not out:
        if allow_generic:
            # 当前身份口径且没有具名项目：零散记录的真实原话仍然要能形成（不具名、不造项目 / 数字的）活动主题。
            # 标题用确定的宽说法，summary 只逐字引用真实原话，share 只按真实原话条数算。
            generic: list[dict] = []
            generic_titles = _GENERIC_QUOTE_FRAMES_EN if language == "en" else _GENERIC_QUOTE_FRAMES
            generic_seen: set[str] = set()
            for text in corpus:
                if localization.is_raw_request(text):
                    continue
                if len(generic) >= THEME_MIN:
                    break
                title = _fit_title(generic_titles[len(generic) % len(generic_titles)], language)
                if title in generic_seen or not _title_ok(title, language):
                    continue
                summary = ""
                for frame in summaries:
                    cand = frame.format(q=_short(text, soft - 20))
                    if _summary_ok(cand, language):
                        summary = cand[:soft]
                        break
                if not summary:
                    continue
                generic_seen.add(title)
                generic.append({"title": title, "summary": summary,
                                "share": round(1 / len(corpus) * share_scale, 4)})
            if len(generic) >= THEME_MIN:
                return _normalize_shares(generic)
        return []
    return _normalize_shares(out)


def _fallback(census: dict, semantic: dict, language: str = "zh") -> tuple[list[dict], str]:
    """兜底两档，**两档都记 `offline`**：这是一条纯确定性路径（`call=None`、模型报错、或模型回包不合格都会走到这里），
    不论哪一档出的主题都没有模型参与，标 `llm` 就是谎报。

    ① 目录 / 具名项目撑得起主题 → 照旧按目录出；
    ② 项目一个都不剩（G2：目录全被判 unnamed）但他的原话够 2 条 → 用原话里的动作词出主题
      （标题只取他自己说过的话认出来的动词，summary 照抄原话，不编 Session 数）。
    真模型那一路在 `_stitch` 之后返回 `llm`（`build()` 里 L1142），与这里无关。
    """
    themes = _offline_themes(census, semantic, language)
    strict = _strict_identity(census, semantic)
    if themes:
        # 当前口径的混合盘面：具名项目的主题之外，零散记录仍以自己的真实原话贡献活动主题（剩余槽位内），
        # 不生成项目名、不把零散记录算成项目；占比按真实零散会话数和原话命中数计算。
        projects = census.get("projects") if isinstance(census.get("projects"), dict) else {}
        excluded = _int(census, "projects", "excluded")
        if strict and excluded > 0 and len(themes) < THEME_TARGET:
            named_texts = {text for row in (projects.get("top") or []) if isinstance(row, dict) and not row.get("unnamed")
                           for text in _row_texts(row, limit=ROW_SAMPLE_CAP * 4)}
            adhoc = [text for text in _corpus(census) if text not in named_texts]
            total_sessions = _session_total(census, [])
            if len(adhoc) >= CORPUS_MIN and total_sessions > 0:
                extra = _quote_themes(census, language, allow_generic=True, corpus_override=adhoc,
                                      share_scale=excluded / total_sessions)
                seen_titles = {row["title"] for row in themes}
                for row in extra:
                    if row["title"] not in seen_titles and len(themes) < THEME_TARGET:
                        themes.append(row)
                        seen_titles.add(row["title"])
                return _normalize_shares(themes[:THEME_TARGET]), "offline"
        return themes, "offline"
    themes = _quote_themes(census, language, allow_generic=strict)
    if themes:
        return themes, "offline"
    return [], "offline"


# ---------------------------------------------------------------- 主题（LLM）
def _slice(census: dict, semantic: dict, language: str = "zh") -> dict:
    """送给模型的主题素材：目录（Session 数 / 占比 / 该目录自己的几句原话）+ 关键词 + 已抽好的高频 Prompt。"""
    rows = _project_rows(census, semantic, language)
    total = _session_total(census, rows)
    projects = [{"index": index, "name": row["title"], "sessions": row["sessions"],
                 "share": round(row["sessions"] / total, 4) if total else 0.0,
                 "samples": [_short(text, SAMPLE_CHARS) for text in row["texts"][:SAMPLE_CAP]]}
                for index, row in enumerate(rows[:PROJECT_SLICE_CAP])]
    out = {
        "year": _int(census, "year"),
        "language": language,
        "sessions_total": total,
        "project_count": (_int(census, "projects", "count") if _at(census, "projects", "count") is not None
                          else len(rows)),
        "projects": projects,
        "keywords": _actions(census, language),
        "prompts": extract_prompts(census),
    }
    if not rows or not any(row.get("texts") for row in rows):
        # 没有具名项目（或项目行全无样本）：优先把全量频次账本交给模型按真实会话频次排位；
        # 仅当旧夹具没有 topic_evidence（或两者都为空）时，才退回跨全长均匀抽样的 corpus_samples。
        # 有具名项目且带样本时保持原素材形状不变，不干扰既有的按目录归主题与占比重算。
        workspaces, signals = _topic_evidence(census)
        if workspaces or signals:
            out["top_workspaces"] = workspaces
            out["top_topic_signals"] = signals
        else:
            out["corpus_samples"] = [_short(text, SAMPLE_CHARS) for text in _corpus(census)[:CORPUS_SAMPLE_CAP]]
    return out


def _corpus_mode(census: dict, semantic: dict, language: str = "zh") -> bool:
    """是否走「无具名项目样本、按真实原话归纳主题」的模型模式。

    没有具名项目行时恒为真；严格项目身份口径下所有项目行都没有样本时同样走这一档。
    非严格口径的旧式夹具（有目录、只是没挂 samples）保持原逻辑，避免改变既有 share 口径。
    """
    rows = _project_rows(census, semantic, language)
    if not rows:
        return True
    return _strict_identity(census, semantic) and not any(row.get("texts") for row in rows)


def _english_prompt_addendum() -> str:
    """英文实例的字段级语言要求：统一由 localization 管理。"""
    return localization.prompt_rules("themes", "en")


def prompt(census: dict, semantic: dict | None = None) -> str:
    """拼主题归纳的提示词：内嵌素材 JSON + 条数区间，要求只输出一个 JSON 对象。

    目标语言与可见字段规则由 localization 按字段注入；原话与项目名仍按原文交给模型。
    """
    from ..prompts import render  # 延迟 import：离线路径不该拉起提示词加载器

    census = census if isinstance(census, dict) else {}
    language = census_language(census)
    rendered = render("steps/annual_report_themes",
                      slices=to_json(_slice(census, semantic if isinstance(semantic, dict) else {}, language)),
                      theme_min=str(THEME_MIN), theme_max=str(THEME_MAX),
                      year=str(_int(census, "year")), prompt_max=str(PROMPT_MAX),
                      localization_rules=localization.prompt_rules("themes", language))
    if language != "en":
        return rendered
    reminder = ("Reminder: every `title` and `summary` must be written in English. Keep project names and "
                "the user's original words exactly as given; never translate a quote.")
    return f"{rendered}\n\n{reminder}"


def _match_sessions(refs: Any, rows: list[dict]) -> int:
    """一个主题吃掉的 Session 数：refs 可以是目录下标，也可以是目录名（精确或包含）。"""
    total = 0
    used: set[int] = set()
    for ref in refs if isinstance(refs, list) else []:
        index = -1
        if isinstance(ref, bool):
            continue
        if isinstance(ref, (int, float)):
            index = int(ref) if 0 <= int(ref) < len(rows) else -1
        elif isinstance(ref, str):
            needle = ref.strip()
            if needle:
                for pos, row in enumerate(rows):
                    if row["title"] == needle:
                        index = pos
                        break
                else:
                    for pos, row in enumerate(rows):
                        if needle in row["title"] or row["title"] in needle:
                            index = pos
                            break
        if index < 0 or index in used:
            continue
        used.add(index)
        total += rows[index]["sessions"]
    return total


def _names_a_project(title: str, rows: list[dict]) -> bool:
    """英文模型给的标题里若带汉字，只有在它确实对应某个项目名时才放行（用户项目名原样保留）。

    纯代码在英文模式下的标题由 _title / _quote_themes 生成，不走这里；这条闸只挡「模型无视
    英文要求、把中文摘要当标题」的回包，避免中文又印回 P4。
    """
    probe = _flat(title)
    if not probe:
        return False
    for row in rows:
        for raw in [row.get("title"), *(row.get("names") or ())]:
            name = _flat(raw)
            if name and (probe in name or name in probe):
                return True
    return False


_WORD_OR_CJK_LEFT_RE = re.compile(r"([A-Za-z][A-Za-z0-9_-]{1,}|[\u4e00-\u9fff]{1,4})\s*$")
_WORD_OR_CJK_RIGHT_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_-]{1,}|[\u4e00-\u9fff]{1,4})")


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold()).strip()


_VERSION_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])v\d+(?:\.\d+)*(?![A-Za-z0-9])", re.I)


def _allowed_theme_digit_corpus(census: dict, rows: list[dict]) -> list[str]:
    """主题数字核验的真实来源文本（仅项目名与真实原话样本，保留数字与其邻接语义绑定）。"""
    out: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str) and (_DIGITS.search(value) or _VERSION_TOKEN_RE.search(value)):
            norm = _norm_ws(value)
            if norm:
                out.append(norm)

    for row in rows:
        add(row.get("title"))
        for name in row.get("names") or ():
            add(name)
        for text in row.get("texts") or ():
            add(text)
    for item in _list(census, "projects", "top"):
        if isinstance(item, dict):
            add(item.get("name"))
    for text in _corpus(census):
        add(text)
    return out


def _theme_digits_supported(text: Any, allowed_texts: list[str]) -> bool:
    """文案里的独立数字与版本号词元（如 v3/v4）必须带边界与上下文逐字落在真实来源里；产品/屏号标识（Familiar147/P4）不按数字指标拦。"""
    raw = str(text or "")
    has_standalone = bool(_DIGITS.search(raw))
    has_version = bool(_VERSION_TOKEN_RE.search(raw))
    if not has_standalone and not has_version:
        return True
    if not allowed_texts:
        return False
    norm = _norm_ws(raw)
    # 1. 显式版本号（如 v3 / v4.2）：整词必须逐字出现在来源中
    for vm in _VERSION_TOKEN_RE.finditer(norm):
        vtok = vm.group(0)
        vpat = re.compile(r"(?<![a-z0-9])" + re.escape(vtok) + r"(?![a-z0-9])")
        if not any(vpat.search(src) for src in allowed_texts):
            return False
    # 2. 独立数字（如 3 / 12 / 500 / 2026）：右接实义量词/名词时强制右侧对象命中（防止「完成 3 次重试」放行「完成 3 个模块」）；
    # 仅在版本/编号类前缀（version 3 / 第 3）或无实义右词时允许左侧锚定。
    _id_head_en = {"version", "ver", "protocol", "phase", "stage", "step", "tier", "level", "api", "http", "tls", "rfc", "part"}
    _id_head_zh = ("版本", "第", "阶段", "协议")
    _stop_right_en = {"in", "on", "at", "of", "to", "for", "and", "or", "with", "from", "by", "as", "is", "are", "was", "were", "that", "this"}
    _stop_right_zh = {"的", "了", "和", "与", "及", "在", "到", "后", "前", "中", "里", "时", "为", "是"}
    for m in _DIGITS.finditer(norm):
        token = m.group(0)
        left_m = _WORD_OR_CJK_LEFT_RE.search(norm[:m.start()])
        right_m = _WORD_OR_CJK_RIGHT_RE.search(norm[m.end():])
        tok_pat = r"(?<!\d)" + re.escape(token) + r"(?!\d)"
        left_pats: list[re.Pattern[str]] = []
        right_pats: list[re.Pattern[str]] = []
        left_is_id_head = False
        if left_m:
            lw = left_m.group(1)
            if re.search(r"[\u4e00-\u9fff]", lw):
                left_is_id_head = any(lw.endswith(h) for h in _id_head_zh)
                left_pats.append(re.compile(re.escape(lw[-2:]) + r"\s*" + tok_pat))
            else:
                left_is_id_head = lw in _id_head_en
                left_pats.append(re.compile(r"(?<![a-z0-9])" + re.escape(lw) + r"\s+" + tok_pat))
        right_is_content = False
        if right_m:
            rw = right_m.group(1)
            if re.search(r"[\u4e00-\u9fff]", rw):
                _self_unit_zh = {"年", "月", "日", "天", "次", "轮", "场", "倍", "点", "时", "分", "秒", "级", "代", "版"}
                if rw[0] not in _stop_right_zh:
                    right_is_content = True
                    if rw[0] in _self_unit_zh:
                        right_pats.append(re.compile(tok_pat + r"\s*" + re.escape(rw[:1])))
                    elif len(rw) >= 2 and rw[1] not in _stop_right_zh:
                        right_pats.append(re.compile(tok_pat + r"\s*" + re.escape(rw[:2])))
                    else:
                        right_pats.append(re.compile(tok_pat + r"\s*" + re.escape(rw[:1])))
            elif rw not in _stop_right_en:
                right_is_content = True
                right_pats.append(re.compile(tok_pat + r"\s+" + re.escape(rw) + r"(?![a-z0-9])"))
        if right_is_content and not left_is_id_head:
            if not right_pats or not any(pat.search(src) for pat in right_pats for src in allowed_texts):
                return False
        else:
            check_pats = left_pats + right_pats
            if not check_pats or not any(pat.search(src) for pat in check_pats for src in allowed_texts):
                return False
    return True


def _stitch(payload: dict, census: dict, semantic: dict, language: str = "zh") -> list[dict] | None:
    """模型输出 → 主题列表：文案做合格性校验；有项目样本时按匹配到的目录重算 share，
    无具名项目样本（corpus_samples 模式）时在合法主题间均分并归一；不够 2 条返回 None 走兜底。"""
    items = payload.get("themes")
    if not isinstance(items, list):
        return None
    rows = _project_rows(census, semantic, language)
    total = _session_total(census, rows)
    corpus_mode = _corpus_mode(census, semantic, language)
    allowed_digits = _allowed_theme_digit_corpus(census, rows)
    out: list[dict] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        title = _tidy(item.get("title"))
        summary = _tidy(item.get("summary"))
        if localization.is_raw_request(title) or localization.is_raw_request(summary):
            continue
        if not _title_ok(title, language) or not _summary_ok(summary, language):
            continue
        if language == "en" and _CJK.search(title) and not _names_a_project(title, rows):
            continue
        # 模型自造的数字（Session 数 / 百分比 / 日期）一律不采信；只有逐字出现在项目名或原话样本里的数字可保留
        if not _theme_digits_supported(title, allowed_digits) or not _theme_digits_supported(summary, allowed_digits):
            continue
        key = _dedup_key(title)
        if key in seen:
            continue
        if corpus_mode:
            # 没有具名项目行 / 没有项目样本：不按不存在的项目 index 算占比，也不造假百分比；
            # share 固定 0.0（前端在 share <= 0 时自动隐藏占比），条数 1–THEME_MAX 都由真实证据决定。
            seen.add(key)
            out.append({"title": title, "summary": summary, "share": 0.0})
            if len(out) >= THEME_MAX:
                break
            continue
        sessions = _match_sessions(item.get("projects") or item.get("project_indexes") or item.get("sources"), rows)
        # 占比只按匹配到的目录 Session 数重算；模型自报的 share 一律不采信（结构事实归代码）。
        share = sessions / total if sessions > 0 else 0.0
        if share <= 0 or share > 1:
            continue
        seen.add(key)
        out.append({"title": title, "summary": summary, "share": share})
    if corpus_mode:
        if len(out) < 1:
            return None
        for row in out:
            row["share"] = 0.0
        return out[:THEME_MAX]
    if total <= 0 or not rows:
        return None
    out.sort(key=lambda theme: (-theme["share"], theme["title"]))
    out = _normalize_shares(out[:THEME_MAX])
    if len(out) < THEME_MIN:
        return None
    return out


# ---------------------------------------------------------------- 对外
def build(census: dict, call: Callable[[str], str] | None = None, semantic: dict | None = None) -> dict:
    """P4 的两块内容：`{"themes": [...2–3], "prompts": [...3–5]}`（契约 v4.2 §3.3）。

    - `call` 是「提示词 → 模型输出字符串」的可调用对象；`call=None` 走确定性兜底（评测、单测、没有模型时都走这条）；
    - 模型输出解析失败 / 文案不合格 / 条数不到 2 条 → 主题退回兜底，`engine` 标 `offline`；
    - **一处正文语料都没有 → `themes: []`**，连模型都不问（TraceLab 形态：有 token、没有一句 prompt 正文）；
    - Prompt 永远走规则，不吃模型输出（口头禅得是用户真说过的字）。

    语言只认 `census.language == "en"`（其余 / 缺省都按中文走）：英文分支生成英文标题 / 摘要 / 动作说明 /
    离线文案与英文在线提示，中文分支一个字不改；用户项目名与逐字原话在两种语言下都原样保留。
    """
    census = census if isinstance(census, dict) else {}
    semantic = semantic if isinstance(semantic, dict) else {}
    language = census_language(census)
    prompts = extract_prompts(census)

    if len(_corpus(census)) < CORPUS_MIN:
        log.debug("没有正文语料（只有计数没有原话），主题块输出空，不编")
        return llm.attach_stage_diagnostic(
            {"themes": [], "prompts": prompts, "engine": "offline"},
            llm.skipped_stage_diagnostic("themes", "no_material"))
    # 没有具名项目行（或项目行全无样本）但仍有真人原话时，`_slice` 会带 corpus_samples 请模型基于原话归纳；
    # `call=None` 或模型回包不合格仍由 `_fallback` 走确定性离线文案，保持离线单测 / 无模型模式行为不变。
    diagnostic: dict[str, Any] = {}
    themes, engine = _pick_themes(census, semantic, call, language, diagnostic=diagnostic)
    doc = {"themes": themes, "prompts": prompts, "engine": engine}
    if diagnostic:
        return llm.attach_stage_diagnostic(doc, llm.make_stage_diagnostic("themes", **diagnostic))
    return doc


_THEME_RECOVERABLE = frozenset({"empty_body", "truncated", "invalid_json", "schema_mismatch"})
_THEME_CALL_ERRORS = (TypeError, ValueError, KeyError, IndexError, AttributeError, RuntimeError, OSError, StopIteration)


def _theme_repair_prompt(census: dict, semantic: dict, language: str) -> str:
    """一次短格式修复：只带脱敏主题事实与必需结构，不回传上一轮正文或错误文本。"""
    material = _slice(census, semantic, language)
    facts = to_json(material)
    year = _int(census, "year")
    corpus_mode = _corpus_mode(census, semantic, language)
    if language == "en":
        if corpus_mode:
            return (
                "The previous reply did not contain a complete usable JSON object. Reply now with exactly one "
                "complete JSON object only, with no explanation, reasoning, or code fences.\n"
                "Use only this desensitized theme material:\n"
                f"{facts}\n"
                "Required shape: " + '{"year":' + str(year) + ',"themes":[{"title":"...","summary":"...","projects":[]}]}\n'
                "There are no named project samples: prefer top_workspaces and top_topic_signals, merge entries "
                "that clearly belong to the same project (add their sessions to judge weight), and keep only the "
                "top 1-3 themes by real session frequency (one is fine when only one thing clearly dominated; "
                "never pad with low-frequency trivia). Use corpus_samples only when it is the material given. "
                "Rewrite workspace directory code names into natural human language, use projects: [], "
                "and never invent a project name, number, or share."
            )
        return (
            "The previous reply did not contain a complete usable JSON object. Reply now with exactly one "
            "complete JSON object only, with no explanation, reasoning, or code fences.\n"
            "Use only this desensitized theme material:\n"
            f"{facts}\n"
            "Required shape: " + '{"year":' + str(year) + ',"themes":[{"title":"...","summary":"...","projects":[0]}]}\n'
            "Use only project indexes present in the material; never invent a project, number, or share."
        )
    if corpus_mode:
        return (
            "上一次回复没有形成完整可用的 JSON 对象。现在只返回一个完整、配平的 JSON 对象；"
            "不要解释、思考过程或代码围栏。\n"
            "只依据下面这份已脱敏主题素材：\n"
            f"{facts}\n"
            "必需结构：" + '{"year":' + str(year) + ',"themes":[{"title":"...","summary":"...","projects":[]}]}\n'
            "素材没有具名项目样本：优先依据 top_workspaces / top_topic_signals 的真实 sessions 频次排位，"
            "先把明显属于同一项目的多个工作区/话题信号合并并累加对话频次，再取全年最常忙的 1–3 条主题"
            "（只有一件核心大事就只给 1 条，绝不硬凑低频小事）；仅当素材只给了 corpus_samples 时基于这些"
            "真实原话归纳。标题必须改写成自然人话，禁止直接照搬工作区目录代号，projects 给 []，"
            "不得虚构项目名、数字或占比。"
        )
    return (
        "上一次回复没有形成完整可用的 JSON 对象。现在只返回一个完整、配平的 JSON 对象；"
        "不要解释、思考过程或代码围栏。\n"
        "只依据下面这份已脱敏主题素材：\n"
        f"{facts}\n"
        "必需结构：" + '{"year":' + str(year) + ',"themes":[{"title":"...","summary":"...","projects":[0]}]}\n'
        "只能使用素材里出现的项目 index；不得虚构项目、数字或占比。"
    )


def _theme_semantic_repair_prompt(census: dict, semantic: dict, language: str) -> str:
    """一次语义修复：保留脱敏素材与结构，要求至少 THEME_MIN 条合格主题且不写无依据数字。"""
    facts = to_json(_slice(census, semantic, language))
    year = _int(census, "year")
    corpus_mode = _corpus_mode(census, semantic, language)
    if language == "en":
        shape = ('{"year":' + str(year) + ',"themes":[{"title":"...","summary":"...","projects":[]}]}'
                 if corpus_mode else
                 '{"year":' + str(year) + ',"themes":[{"title":"...","summary":"...","projects":[0]}]}')
        tail = ("Use projects: []. " if corpus_mode
                else "Use only project indexes present in the material. ")
        return (
            "The previous reply was valid JSON but did not yield enough usable themes. "
            "Reply now with exactly one complete JSON object only, with no explanation, reasoning, or code fences.\n"
            "Use only this desensitized theme material:\n"
            f"{facts}\n"
            "Required shape: " + shape + "\n"
            f"Give at least {THEME_MIN} themes (at most {THEME_MAX}). Every title and summary must pass the strict "
            "fact check: never invent a project, share, or number; any digits must appear verbatim in the project names "
            "or source samples above, and never write unsupported session counts or percentages. " + tail +
            "Never invent a project name, number, or share."
        )
    shape = ('{"year":' + str(year) + ',"themes":[{"title":"...","summary":"...","projects":[]}]}'
             if corpus_mode else
             '{"year":' + str(year) + ',"themes":[{"title":"...","summary":"...","projects":[0]}]}')
    tail = "projects 给 []。" if corpus_mode else "只能使用素材里出现的项目 index。"
    return (
        "上一次回复的 JSON 可解析，但没有形成足够多的合格主题。现在只返回一个完整、配平的 JSON 对象；"
        "不要解释、思考过程或代码围栏。\n"
        "只依据下面这份已脱敏主题素材：\n"
        f"{facts}\n"
        "必需结构：" + shape + "\n"
        f"至少 {THEME_MIN} 条、最多 {THEME_MAX} 条主题。每条标题与摘要都必须通过严格事实校验："
        "不得虚构项目、占比或数字；出现的任何数字都必须逐字出现在素材里的项目名或原话样本中，"
        "不要写没有依据的 Session 数或百分比。" + tail + "不得虚构项目名、数字或占比。"
    )


def _run_theme_stage(census: dict, semantic: dict, call: Callable[..., Any] | None,
                     language: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """主题模型阶段：一次正式调用 + 结构失败时至多两次聚焦修复；隐私/服务失败一次即停。"""
    state: dict[str, Any] = {
        "attempted": False, "finish_reason": None, "body_length": 0,
        "parse_result": "not_attempted", "fallback_reason": None,
    }
    if call is None:
        state["fallback_reason"] = "not_configured"
        return None, state

    def attempt(prompt_text: str, *, repair: bool) -> tuple[dict[str, Any] | None, str | None]:
        state["attempted"] = True
        try:
            raw = llm.invoke_stage_call(call, prompt_text, retry=repair)
        except _THEME_CALL_ERRORS as exc:
            state["finish_reason"] = llm.call_finish_reason(call)
            state["body_length"] = 0
            state["parse_result"] = "not_attempted"
            reason = "privacy_denied" if llm.is_privacy_error(exc) else "service_error"
            state["fallback_reason"] = reason
            log.warning("主题归纳调用失败（%s），退回确定性兜底", type(exc).__name__)
            return None, reason
        state["finish_reason"] = llm.call_finish_reason(call)
        state["body_length"] = llm.stage_body_length(raw)
        error_kind = llm.call_error_kind(call) if raw is None else None
        if error_kind:
            state["parse_result"] = "not_attempted"
            reason = "privacy_denied" if "privacy" in error_kind.lower() else "service_error"
            state["fallback_reason"] = reason
            log.warning("主题归纳调用失败（%s），退回确定性兜底", error_kind)
            return None, reason
        detail = llm.stage_parse_detail(raw, "themes")
        state["parse_result"] = str(detail.get("parse_result") or "not_attempted")
        state["fallback_reason"] = detail.get("fallback_reason")
        data = detail.get("data") if isinstance(detail.get("data"), dict) else None
        reason = state["fallback_reason"] if isinstance(state["fallback_reason"], str) else None
        if (data is None and state["finish_reason"] == "length"
                and state["parse_result"] in {"empty_body", "invalid_json"}):
            state["parse_result"] = "truncated"
            state["fallback_reason"] = "truncated"
            reason = "truncated"
        return data, reason

    data, reason = attempt(prompt(census, semantic), repair=False)
    repair_round = 0
    while data is None and reason in _THEME_RECOVERABLE and repair_round < 2:
        repair_round += 1
        data, reason = attempt(_theme_repair_prompt(census, semantic, language), repair=True)
    return data, state


def _pick_themes(census: dict, semantic: dict, call: Callable[..., Any] | None,
                 language: str = "zh", *, diagnostic: dict[str, Any] | None = None) -> tuple[list[dict], str]:
    """主题选择：模型阶段（结构失败时至多两次聚焦修复）→ 逐条事实拼接 → 事实拒绝时至多两次语义修复 → 确定性兜底。"""
    sink = diagnostic if isinstance(diagnostic, dict) else {}
    payload, state = _run_theme_stage(census, semantic, call, language)
    sink.update(state)
    sink["accepted_slots"] = 0
    if payload is None:
        log.debug("主题归纳没有可用 JSON，退回确定性兜底：%s", state.get("fallback_reason") or "unknown")
        return _fallback(census, semantic, language)
    stitched = _stitch(payload, census, semantic, language)
    repair_round = 0
    while (stitched is None and call is not None and state.get("parse_result") == "ok"
           and repair_round < 2):
        repair_round += 1
        try:
            raw = llm.invoke_stage_call(
                call, _theme_semantic_repair_prompt(census, semantic, language), retry=True)
        except _THEME_CALL_ERRORS as exc:
            state["finish_reason"] = llm.call_finish_reason(call)
            state["body_length"] = 0
            state["parse_result"] = "not_attempted"
            state["fallback_reason"] = "privacy_denied" if llm.is_privacy_error(exc) else "service_error"
            sink.update(state)
            payload = None
            log.warning("主题归纳语义修复调用失败（%s），退回确定性兜底", type(exc).__name__)
            break
        state["finish_reason"] = llm.call_finish_reason(call)
        state["body_length"] = llm.stage_body_length(raw)
        error_kind = llm.call_error_kind(call) if raw is None else None
        if error_kind:
            state["parse_result"] = "not_attempted"
            state["fallback_reason"] = "privacy_denied" if "privacy" in error_kind.lower() else "service_error"
            sink.update(state)
            payload = None
            log.warning("主题归纳语义修复调用失败（%s），退回确定性兜底", error_kind)
            break
        detail = llm.stage_parse_detail(raw, "themes")
        state["parse_result"] = str(detail.get("parse_result") or "not_attempted")
        state["fallback_reason"] = detail.get("fallback_reason")
        if (detail.get("data") is None and state["finish_reason"] == "length"
                and state["parse_result"] in {"empty_body", "invalid_json"}):
            state["parse_result"] = "truncated"
            state["fallback_reason"] = "truncated"
        sink.update(state)
        repaired = detail.get("data") if isinstance(detail.get("data"), dict) else None
        if repaired is None:
            payload = None
            break
        payload = repaired
        stitched = _stitch(payload, census, semantic, language)
    if stitched is None:
        log.debug("主题归纳输出不合格（条数 / 标题 / summary / 占比），退回确定性兜底")
        if payload is not None and state.get("parse_result") == "ok":
            sink.update(state)
            sink["fallback_reason"] = "fact_rejected"
        else:
            sink.update(state)
        return _fallback(census, semantic, language)
    sink["accepted_slots"] = len(stitched)
    sink["fallback_reason"] = None
    return stitched, "llm"
