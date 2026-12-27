# 配置：读取 <data_dir>/config.toml（不存在就写默认），token 只从文件读取、绝不打印。
# 用法：cfg = load_config(data_dir)；cfg.model_for("ideas_judge")；cfg.effort_for("chat")
# 数据目录优先级：参数 > 环境变量 PAM_HOME > ~/.pam。单个设置项可用 PAM__<SECTION>__<KEY> 覆盖（env_overrides）。依赖：标准库 tomllib
from __future__ import annotations

import base64
import functools
import hashlib
import json
import logging
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..base import respath
from ..guard import subproc
from ..guard.egress import check_proxy
from . import profile_seed

# 名册条目的 kind（proto/CONTRACT.md「登录」roster）：客户端只看它判断 hello.route，不认具体主机
KINDS = ("lan", "tailscale", "public", "relay", "local")
DEFAULT_INCLUDE_MACHINE_STATUS = True
# 块 5（锁定决策 2A）：exec.run「每条都先问」的唯一来源。兜底值、迁移写入的值、CLI 补写的值都取这三个常量，别再各写一份字面量。
PERMISSIONS_SECTION = "permissions"
EXEC_ASK_ALL_KEY = "exec_ask_all"
EXEC_ASK_ALL_DEFAULT = True
EXEC_ASK_ALL_LINE = f'{EXEC_ASK_ALL_KEY} = true  # 每条终端命令都先弹窗确认（安全升级写入；改成 false 才回到「只问危险命令」）'

# ---------- 双层权限的下层：Agent 执行模式（W02 / P16） ----------
# 铁律：上层「软件权限与安全底线」（OS 能力 / 数据源开关 / credpaths / 对外发送与付款审批 / C1 外泄闸）严格大于这一层，
# 任何模式下都不放开；这一层只管 Agent 对本机文件读写与命令行执行的自主范围。
EXECUTION_MODES = ("read_only", "workspace", "full")
EXECUTION_MODE_KEY = "execution_mode"
EXECUTION_MODE_DEFAULT = "workspace"
EXECUTION_MODE_LINE = f'{EXECUTION_MODE_KEY} = "workspace"  # read_only | workspace | full：仅可查看 / 工作区内修改（默认）/ 完全权限'
# read_only 档拒绝写动作时给模型和用户看的那句话（三端同一句，改文案只改这里）
READ_ONLY_REFUSAL = "当前为仅可查看模式，请切到工作区内修改或完全权限"

# 模型角色（逆向 D/G3：主聊天强模型；compaction / memory flush 专用；管线 writer 与独立 judge）
ROLES = ("chat", "subagent", "tasks", "goals", "compaction", "flush", "feed_writer", "feed_judge", "ideas_writer", "ideas_judge",
         "memory_writer", "memory_judge", "proactive_writer", "proactive_judge", "heartbeat",
         "relationships_writer", "relationships_judge", "alignment_writer", "alignment_judge", "studying_writer", "studying_judge",
         "skills_writer", "skills_judge", "diary_writer")
# 默认模型：heyi 本地部署的 Qwen3.8-Flash（Strata，reasoning 模型，必须关 thinking），所有角色都用它（角色名 = 别名，provider 的 upstream 可映射到引擎里的真实名字）；
# 新数据目录默认没有 provider：服务器由 pam.conf.deploy_config 按节点渲染，用户机器由 Core 启动后自己找到在跑的引擎并登记成用户来源（pam/model/engines.py），其余在 设置 › 模型 里加。
# 开发机的冒烟脚本设 PAM_DEV_PROVIDERS=1，新数据目录换上 DEV_PROVIDERS_TOML（本机 SSH 隧道 18792 → model-relay 18790）。
# fallback 默认还是 Qwen 自己（管线步骤换温度 + JSON schema 约束从头重做）；claude-opus-5.5 只作可选项，要用就写进 fallback。
QWEN = "qwen3.8-flash-next-gyro-gyro-s"
STRONG = "claude-opus-5.5"
# 用户在 设置 › 模型 里加的来源（R24，pam.model_sources）：每个来源一个别名 src:<id>，按 Config.sources 排顺序；
# "platform" 代表 config.toml 里原来的 providers + [models]（heyi/daheng Strata 那一组），排在哪儿就在哪儿兜底
SRC_PREFIX = "src:"
PLATFORM = "platform"
# 平台组停用、用户来源又都用不了（共享被踢 / 撤销 …）时 Config.sources 的唯一一项：没有 provider 服务它，调用直接报 no_source，不退回平台
NO_SOURCE = SRC_PREFIX + "-none"

DEV_PROVIDERS_TOML = f"""\
[[providers]]
name = "heyi-qwen-tunnel"
base_url = "http://127.0.0.1:18792/v1"
token_file = ""
models = ["{QWEN}"]

[[providers]]
name = "model-relay"
base_url = "http://127.0.0.1:18790/v1"
token_file = "~/.yoli/model-relay.token"
models = ["*"]
"""

DEFAULT_TOML = f"""\
# personal-ai-muse Agent Core 配置
# 模型 provider：按顺序尝试；每个写成 [[providers]] 段（name / base_url / token_file / models），models 列出它服务的模型名，"*" 表示任意模型。
# token_file 为空 = 不带 Authorization；token 只从文件读取，不写进本文件。新装默认没有：在 设置 › 模型 里填 API key 或共享算力口令。
# 可选 concurrency = 这个后端同时接几个请求（模型门按它排队）；不写按算力类别取 policies/runs.toml [model] 的默认。
# 同一物理引擎的多个名称可填写相同的 resource_id 和 max_inflight（1 到 64）。两项需一起填写，当前 Core 内共享硬上限。
# 每分钟请求数 / 字数限额不在这里配：写在 policies/model_limits.toml（按来源 id 一段，rpm / tpm，0 = 不限）。
providers = []

[relay]
connect_timeout_s = 10
read_timeout_s = 120
total_timeout_s = 300
max_retries = 2
# 还有备用路时：发出请求后这么久没收到第一块就换下一条路（本机 Strata 被停到一半、排队卡住）；只剩一条路时不限，由 read_timeout_s 管
first_token_timeout_s = 60
# 用户当面等着、只剩一条路时：这么久没收到第一块（连同限流等待、连接重试）就照实报模型不可用；0 = 不限
solo_first_token_timeout_s = 30

[models]
# 按角色配；默认全部用 Qwen3.8-Flash
chat = "{QWEN}"
subagent = "{QWEN}"
tasks = "{QWEN}"
goals = "{QWEN}"
compaction = "{QWEN}"
flush = "{QWEN}"
feed_writer = "{QWEN}"
feed_judge = "{QWEN}"
ideas_writer = "{QWEN}"
ideas_judge = "{QWEN}"
memory_writer = "{QWEN}"
memory_judge = "{QWEN}"
proactive_writer = "{QWEN}"
proactive_judge = "{QWEN}"
heartbeat = "{QWEN}"
relationships_writer = "{QWEN}"
relationships_judge = "{QWEN}"
alignment_writer = "{QWEN}"
alignment_judge = "{QWEN}"
studying_writer = "{QWEN}"
studying_judge = "{QWEN}"
skills_writer = "{QWEN}"
skills_judge = "{QWEN}"
diary_writer = "{QWEN}"
# 主模型失败后依次尝试。默认同一个 Qwen：传输层换 provider，管线步骤用 retry_temperature + 更强约束从头重做一次。
# 想让强模型兜底就改成 fallback = ["{STRONG}"]（走 model-relay，需要 token）；deepseek-v4.1-flash 会被渠道拦截，不要加
fallback = ["{QWEN}"]
# 管线步骤重做时用的温度
retry_temperature = 0.2

[models.role_fallback]

[models.effort]
# reasoning_effort：low / medium / high；只发给没有 model_options 的模型（Qwen 已关 thinking，不发）。
# 对话、子 agent、定时任务另按 设置 › 模型 的「思考模式」开关（默认开）改写思考字段，见 policies/trace.toml [thinking]
chat = "high"
subagent = "medium"

# 按模型名追加到请求体的字段。Qwen3.8-Flash 是 reasoning 模型：不关 thinking 时 content 可能为 null、JSON 被挤爆
[model_options."{QWEN}"]
chat_template_kwargs = {{ enable_thinking = false }}

# 管线步骤怎么交结构化结果：json_schema = 上游按 response_format 语法约束输出（heyi Strata 实测支持，研究工具轮之后单独交 JSON）；
# 没列的模型用 tool = 调 pam.finish_step 工具
[structured_output]
"{QWEN}" = "json_schema"

[agent]
max_steps = 64
memory_top_k = 10
# 发送审批卡等待上限（秒）；0 = 用 policies/approvals.toml timeout_s（默认 600，可热改；付款卡只读 payment_timeout_s）
approval_timeout_s = 0
tool_timeout_s = 180
exec_timeout_s = 60
# 过滤 relay 混进正文开头的英文元叙述句（如 "I should look this up before answering."）
strip_meta_preamble = true

[browser]
# 每个浏览器任务的 Chromium 进程树资源限额（systemd-run --user --scope）；空串 = 不限。环境变量 PAM_RESOURCE_LIMITS=0 整体关掉（macOS / 无 systemd 自动跳过）
memory_max = "2G"
cpu_quota = "200%"
tasks_max = 200
# 云浏览器经 [llm] 的出口代理出去（国内服务器打不开 reddit / google 这类站点时开）；国内站点和 [llm] 的直连名单仍直连。
# 只在 Linux bwrap 沙箱里生效：宿主侧闸门逐个检查目标，内网 / 回环地址照样拒；[llm] 没配出口代理时这项不起作用
via_egress = false

[exec]
# exec 工具每条命令的资源限额，同上。撞了内存或任务数限额时，工具结果里带 limit_note 说明撞的是哪项。
# 2G / 256 的依据（2026-11-11，1080p60 10bit HEVC 素材，ffmpeg 4.4）：灵感库剪片脚本限 2 线程逐段预裁再拼，55 秒成片峰值 646M / 21 个任务；
# 不带 -threads 的单段转码在 16 核机器上要 1.6G / 179 个任务，旧值 1G / 100 下必被杀。128 核上同一条命令要 3.1G / 222 个任务，仍会撞限额，靠 limit_note 让模型加 -threads。
memory_max = "2G"
cpu_quota = "100%"
tasks_max = 256

[search]
# 外部搜索后端，只有一种策略（竞速）：同时发，排在前面的给出结果就用，靠后的先回来且相关结果够 min_good 条时最多等前面的到 prefer_wait_s 秒。
# grok = 主搜索：配了 grok_url + key 就走原生 HTTP（Grok2API 的异步任务：交任务 → 轮询 → 取结果），没配再退回本机脚本（script）；
# searxng / tavily / brave = 只读 HTTP 后端，配置即生效（searxng_url / *_token_file），没配就零开销跳过、不算故障也不进冷却；
# bing = 抓 Bing 结果页（不要 key，先直连、不通再走 [llm] 的出口代理，结果按搜索词做相关性过滤），永远兜底。
# 按质量优先排：全部后端失败才报错。删掉不用的名字即可，写错名字启动就报错
backends = ["grok", "searxng", "tavily", "brave", "bing"]
# grok 原生 HTTP 的交任务地址（如 https://grok.example/v1/search/jobs）；留空 = 不走 HTTP，只看下面的 script。
# 一般写 familiar.env 的 PAM_GROK_SEARCH_URL（也可临时给同名的进程环境变量）；这里只是不想动数据目录时的捷径
grok_url = ""
# grok 的 API key：**不要在本文件写明文**。key 放 familiar.env 的 PAM_GROK_API_KEY（也可临时给同名进程环境变量，或写成 key 文件路径），
# 或写这个 grok_token_file 指向的 0600 文件；两处都有时文件路径这项优先
grok_token_file = ""
# grok 脚本路径：留空 = 不用 grok。环境变量 PAM_SEARCH_SCRIPT（或 PAM_GROK_SEARCH_SCRIPT）优先于这里，也可用 PAM__SEARCH__SCRIPT 覆盖
script = ""
python = "python3"
# SearXNG 实例地址（要开 format=json）；留空 = 不用 searxng。一般写 familiar.env 的 PAM_SEARXNG_URL
searxng_url = ""
# tavily / brave 的 API key：同样不要在本文件写明文。key 放 familiar.env 的 PAM_TAVILY_API_KEY / PAM_BRAVE_API_KEY（或写成 key 文件路径），
# 也可以写这两个 *_token_file 指向的 0600 文件；留空 = 不用它
tavily_token_file = ""
brave_token_file = ""
# 合并后最多几条（每个后端也按这个数取）
max_results = 8
# 每个后端单独超时（秒），到点放弃这个后端、用其余的。每项都要小于 [agent] tool_timeout_s，否则 agent 工具会先超时
grok_timeout_s = 30
# grok 交的任务排队这么久还没开始处理就放弃（公共服务队列不动时不干等总超时）；0 = 不看
grok_queue_timeout_s = 8
bing_timeout_s = 12
# searxng / tavily / brave 这几个只读 HTTP 后端共用的超时（秒）：一次建连一个总超时，拿不到就当这一路失败、进熔断冷却
http_timeout_s = 12
# race：靠后的后端先给出够数的相关结果后，最多等到发起后这么多秒。grok 正常时 10–25 秒出结果、质量比关键词兜底好得多；
# 卡在排队时 grok_queue_timeout_s 已让它提早出局，所以这里等得久不会拖慢 grok 不可用的情况
prefer_wait_s = 25
min_good = 3
# 熔断：后端失败 / 超时后先冷却 cooldown_s 秒，连续失败翻倍，最多 cooldown_max_s；限流（202 / 429）直接冷却 rate_limit_cooldown_s。全在冷却时照样试
cooldown_s = 60
cooldown_max_s = 900
rate_limit_cooldown_s = 1800

[feed]
# 什么时候写新一期不在这里定：有新内容、用户不在前台才写（prompts/policies/feed.toml [refresh]）
max_units = 6
# aha-radar 来源适配器，留空=关闭，例如 "http://127.0.0.1:8900"
aha_radar_url = ""
include_machine_status = false

[ideas]
max_ideas = 3
# 研究 lane 里是否跑一次 web 发现搜索（慢，约 20–60s）
web_discovery = false

[locale]
# 本实例服务的语言版本：zh（cn 渠道）/ en（global 渠道）；agent 回复、斜杠命令与后台管线产出都用它
language = "zh"

[auth]
# 免口令登录（新装默认 false，Q10：首次必须设口令或用配对码 / 加入链接；没有这一项的旧 config.toml 读成 true，升级用户不变；各档的新装值见 profiles/*.toml [defaults.auth]）。
# true = 只有两种情况 POST /v1/auth/login 不要口令（/v1/health 对这次请求回 auto_login:true）：
#   ① Core 本机直接发来的（回环，不经公网入口、中继 / Noise 隧道、本机反代）：本机命令行、ssh 隧道上的脚本；
#   ② 这台 Core 还没有主人（没设口令、没登记过设备）时，局域网 / tailnet 直连来的首台设备。
# 其余新设备（含局域网、tailnet）要口令、加入链接 / 配对，或在已登录设备上确认。false = 连本机回环也要口令（先 pam owner set-passphrase）。
# 安装包下载（/v1/app/*）不看这个开关，一直公开：包里没有令牌和密钥。
auto_login = false
# 设口令时同时生成恢复码并强提示保存（忘口令、所有设备丢失时用它重设口令）；false = 只在设置里手动生成
recovery_on_set = true
# 口令限速的全局阈值：不管来源是谁，global_fail_window_s 秒内口令失败合计达到 global_fail_limit 次，就整体收紧 global_fail_lock_s 秒：
# 陌生来源的口令登录暂停、只能在已登录设备上确认；本机、近 30 天登录成功过的来源、已登录的设备不受影响。0 = 用默认（20 次 / 600 秒 / 首次 900 秒、再触发 3600 秒）
global_fail_limit = 20
global_fail_window_s = 600
global_fail_lock_s = 0

[inspiration]
# 灵感库目录来源（docs/design/inspiration-external.md）：auto（默认）= 源码目录里有 core/catalog/inspiration 就读它（开发 / 服务器部署），
# 没有（安装包、Mac / Windows 应用）就走 remote；local = 只读 core/catalog/inspiration；
# remote = 从外置站点拉 index.json，包和媒体按需下载、校验 sha256 后缓存到 <PAM_HOME>/inspiration-cache/，离线用缓存；
# 缓存也没有时用安装包自带的目录（pam/data/inspiration-seed），所以新装的 Familiar 灵感库不是空的。
# 站点地址：index_url 写了就用它；没写，auto 读 <PAM_HOME>/familiar.env 的 PAM_INSPIRATION_URL（配置表），显式 remote 读 <PAM_HOME>/inspiration-site/index.json；
# https 地址要带令牌时写 token_file。refresh_s = 隔多久重新同步；retry_s = 同步失败后隔多久再试。
source = "auto"
index_url = ""
token_file = ""
refresh_s = 300
retry_s = 30
timeout_s = 10

[sources]
# 数据源默认（B36 / Q8）：新来源第一次登记时「读取 / 持续同步」是开还是关。新装写 false：数据源全部默认关，用户在首次引导或 设置 › 数据源 里逐源打开；
# 只对「新登记」的来源生效，已有的行（用户当时的开关）不动。没有这一段的旧 config.toml 读成 true（旧行为：登记即开），升级用户不会被静默改
default_read = false
default_sync = false
# 录音 / 视频转文字（D-SRC-09）：没选过时的默认。新装 false：用户在 设置 › 数据源 明确打开才收；旧配置没有这行 = true（旧行为）
media_text_default = false

[permissions]
# 新装默认「询问」（B10 / Q5 / Q7）。exec_ask_all 是块 5 的收口项（锁定决策 2A）：文件里写 true，缺这一段 / 缺这一个键也读成 true
# （升级用户不再保留「不问」的旧行为，只对显式写 false 的人保留）；其余项仍按旧行为读，升级用户不会被静默改。
# exec_ask_all：「每条命令都先问」的历史开关。这块语义已由 execution_mode 接管（P16）：workspace / full 只问危险命令，
# read_only 不给跑写命令；只有把沙箱显式关掉（PAM_EXEC_BWRAP=0）时才回到「每条都问」——沙箱不在就别静默执行。
exec_ask_all = true
# execution_mode：Agent 执行模式（W02 / P16 双层权限的下层）——read_only 只读、workspace 工作区内免逐条确认（默认）、
# full 完全权限。它只管文件读写与命令的自主范围；credpaths、对外发送 / 付款审批、C1 外泄闸、OS 能力开关在任何模式下都照旧生效。
execution_mode = "workspace"
# images_cloud_default：云端模型读图（截图 / 照片交给云）没选过时的默认：ask = 先不发，在 设置 › 数据源 选「允许」后才发；allow = 旧行为
images_cloud_default = "ask"
# 分享链接（Q23）：share_link_ask = 模型调 artifact.share 生成公网只读链接前先出卡确认；share_link_ttl_days = 新生成的链接多少天后自动失效（0 = 不过期）。旧配置没有这两项 = false / 0
share_link_ask = true
share_link_ttl_days = 7
# skill_install_ask：模型自己从灵感库装 skill（会往工作区写文件并启用）前先出卡确认；旧配置没有这一项 = false
skill_install_ask = true
# calendar_write_ask：模型改你设置里连的 CalDAV 日历（新建 / 改 / 删日程、改提醒）前先出卡确认；手机系统日历另走手机上的三档。旧配置没有这一项 = false
calendar_write_ask = true
# voice_model_ask：首次听写要下载约 76MB 的服务器识别模型：先在端上问一次（同意后才下，记在 Core 里）；旧配置没有这一项 = false（照旧用到就下）
voice_model_ask = true

[modules]
# 功能模块开关（pam/modules/REGISTRY.toml 列出全部 id 与默认值，说明见 docs/design/modules.md）。
# 不写 = 用注册表默认；设置 › 开发者选项 › 功能模块 里改的值存在数据库里，优先于这里。旧写法 [features] diaries 仍然有效
# 读其他 AI 工具的会话（agent_ingest）新装默认开（Q11 / D5）：开的是**只读扫描**——读各家会话文件、形成「工具链」观察，
# 不改任何工具的配置（往 .claude / .codex / .cursor 里装会话结束回调另算，恒默认不装，要用户在设置里明说）；
# 它关着时 hooks 回调、history 回路（跟上你在做的事、拉成目标）也不会读会话（history_loop.readable 看这个模块）。旧 config.toml 没有这行 = 注册表默认（开），不变
agent_ingest = true
# 日记定时生成默认关、由用户在设置里明确打开（D-PRO-31）；人物关系页（第三方人物建档）默认关，用户启用 people 功能后才建（D-PRO-29）。旧 config.toml 没有这两行 = 注册表默认（日记关、人物关系开）
diaries = false
relationships = false
# 操作电脑（computer_use）与消息巡检（im_patrol）新装默认关，首次用到时由用户在设置里打开（D-ASK-06 ①，Q5/Q7）。旧 config.toml 没有这两行 = 注册表默认（开），不变
computer_use = false
im_patrol = false
# feed = true
# [modules.tools]  工具级开关：键是显示名（file.write）或组名（file），false = 不下发、调用当未知工具
# "file.write" = false

[gateway]
# pam serve：只监听 127.0.0.1、tailnet 与局域网地址（0.0.0.0 / :: 拒绝）；端口见 proto/CONTRACT.md
hosts = ["127.0.0.1"]
port = 18810
# 局域网私网地址动态监听（entry/lan_listener.py）：true 时每 15 秒探测本机 RFC1918 出口地址（排除回环、公网、169.254/16、100.64/10
# 与 docker0 / veth / utun 等虚拟网卡），在同一个端口上动态启停 TCPSite，名册随之多一条 kind = "lan" 的入口。
# 绝不监听 0.0.0.0 / ::（check_host 直接拒绝），也不改 hosts 里写死的地址。独立本机核（mac-solo / win-solo / linux-solo）由部署配置写 true。
lan_auto = false
core_id = "local"
# 上报给客户端的角色。Core 是单核（主备层已删除），自己就是唯一的主核：primary。
# 早先版本默认写的 "local" 会让客户端显示「现在由这台 Mac 回答」，读配置时按 primary 上报（F68）
role = "primary"
# 名册里给客户端的地址；留空 = http://<hosts[0]>:<port>
public_url = ""
# public_url 的类型（lan / tailscale / public）：客户端据此上报走的哪条路；留空 = 地址是 IP 按网段判断，是域名按 public
public_url_kind = ""
# 公网入口（Cloudflare Tunnel、edge 反向隧道等，都指向 127.0.0.1:<internet_port>），多条用逗号分隔；名册里排在局域网地址后面，客户端同时探、谁快用谁。
# 从这个端口或带 CF-Connecting-IP 头进来的请求一律不走免登录。自己加反代也要指向这个端口。留空 = 不开公网
internet_url = ""
# 国内入口（区域 cn）：国内云主机上转发回来的入口，多条用逗号分隔，不必同时写进 internet_url（读配置时自动并入，Core 照样在 internet_port 上接）。
# 名册里排在局域网 / tailnet 后面、https 公网入口前面，条目带 region = "cn"；http://公网IP:端口 形式的只下发给钉着 Core 公钥走 Noise 的端（auth.NOISE_ENTRY_PLATFORMS）。
# 部署脚本从组配置 HA_CN_HOST / HA_CN_PORT 渲染（core/src/pam/conf/deploy_config.py --cn-url），不要只改线上文件。留空 = 没有
cn_url = ""
internet_port = 18811
# 中继（Cloudflare Worker + Durable Object，只转发 Noise 密文）：relay_url 留空 = 不连中继；
# relay_token_file 里是中继给这台 Core 的连接令牌（ops/relay_token.sh 生成）。连上后名册多一条 <relay_url>/h/<host_id>
# 只给没有 https 公网入口的机器用：internet_url 里有 https 入口时这两项不起作用（不连中继、名册不列），见 docs/network-policy.md §1
relay_url = ""
relay_token_file = ""
# 中继地址和 /join 登记口令不在这里：<数据目录>/familiar.env 的 PAM_RELAY_URL / PAM_RELAY_JOIN_TOKEN（docs/config-table.md）
# 没配 relay_url、也没有 https 公网入口时，启动后自动登记并连上推荐中继，手机在外面也能连回来（self_relay.py）；
# 用户在 设置 › 设备 关掉后不再自动开。false = 不自动（测试、只想局域网用的部署）。
# 新数据目录的值按配置档写（profiles/*.toml [defaults.gateway]）：个人档（open / 官方）一律 true（首启一屏明示、可一键关，
# 加入链接要能在外面打开），只有治理变体 internal 的 gov 保持 false（windows/test/variant.test.mjs、macos/scripts/test_variant.sh 要它恒 false）；
# 没有这一项的旧配置读成 true
relay_auto = true
# 连中继走哪条出口：空 = 自动（跟模型出口代理 [llm] 同一个，出口不通时回退直连；没配 = 直连）；"direct" = 一定直连；或代理 URL。
# 国内服务器直连 Cloudflare 常整条卡住（11-06 heyi 实测），经境外出口机（ops/egress_tunnel.sh）出去稳得多
relay_proxy = ""
# web 前端静态目录；相对路径相对仓库根（core/ 的上一级）
web_dir = "web/dist"
access_ttl_s = 43200
refresh_ttl_s = 7776000
# hello 带 last_seq 时最多补推多少条（更早的让客户端全量拉）
replay_max = 5000

[engines]
# 本机 / 局域网推理引擎的自动发现与登记（pam/model/engines.py）：没有可用模型来源时后台找引擎并接上（pam serve 启动时和之后每 30 秒一次）；
# 网页、手机、Mac 的 models.autosetup 与 agent 的 setup 工具触发的那次也是它。false = 都不做；用户手动「接上」某个引擎不受影响
autosetup = true

[net]
# docs/archive/network-optimization.md。delta 合并窗口：首块立即推，之后每窗口最多一帧（0 = 每个模型 chunk 一帧，旧行为）
delta_coalesce_ms = 40
# 服务端 WS 心跳（秒，ws_liveness.py）：连接空闲这么久 Core 发一次 ping；0 = 关
ws_heartbeat_s = 20
# ping 发出后等回音多久（秒）；0 = 和 ws_heartbeat_s 一样。等不到：web 等端关连接、释放节点通道；手机 / Mac 记成睡眠（见下一项）
ws_pong_timeout_s = 0
# 手机 / Mac 被系统挂起（进程冻结、合盖）回不了 pong 时，连接最多留多久（秒）：期间当离线看，醒了接着用原连接，不用重连；0 = 不留，照样关
ws_sleep_max_s = 1800
# 模型多路径：同一模型有多个 provider 时并发探测 /models，按实测延迟排序；结果有效期（秒）、单次探测超时（秒）
probe_ttl_s = 30
probe_timeout_s = 2
# 事件循环卡顿探针（loop_monitor.py）：每 100 ms 醒一次，晚醒超过这么多毫秒记一次 warning，次数见 /v1/health 的 loop_lag_count；0 = 关
loop_lag_warn_ms = 300
# 卡住超过这么多毫秒时从守护线程记下事件循环线程的栈（warning「事件循环已卡住」），/v1/health 报 loop_stall_stacks；0 = 关。运行中改阈值和名额用 policies/runs.toml [loop_stall]
loop_stall_stack_ms = 500

[schedule]
# Muse：Ideas 每天、记忆整理每小时（有新信号时）、Heartbeat 周期未取证（这里 30 分钟）、主动推送每小时
ideas = "daily@07:30"
memory = "hourly@05"
proactive = "hourly@20"
heartbeat = "interval@30m"
# 逆向 H5/H6：人物关系页每小时（有新对话时）、夜间复盘每晚、夜间学习每天夜间、skill 审计每天
relationships = "hourly@35"
alignment = "daily@03:10"
studying = "daily@02:20"
skill_audit = "daily@04:40"
# 日记（照 Today：generatedAt 都是北京 22:00）
diary = "daily@22:00"
# 记忆页「我了解的你」画像（G5，每晚，在夜间复盘之后）
memory_portrait = "daily@03:30"
# 主动推送和巡检的安静时段、每天上限、类别在 policies/proactive.toml（docs/design/proactive.md），不在这里
tick_s = 15
# 留空=本机时区
timezone = ""
"""


@dataclass(frozen=True)
class ModelResource:
    """同一物理引擎的所有别名共用一份并发上限，标识和额度须同时配置。
    resource_id 为非空且无前后空格的稳定标识；max_inflight 为 1..64 的整数（config.toml 与 UI 来源共用同一口径）。"""
    resource_id: str
    max_inflight: int


@dataclass(frozen=True)
class ModelResourceLease:
    """固定共享模型资源的 Core authority 或成员配置。公钥均为 base64url X25519 pins。"""

    resource_id: str
    capacity: int
    role: str
    authority_core_id: str
    authority_url: str = ""
    authority_public_key: str = ""
    peers: dict[str, str] = field(default_factory=dict)


@dataclass
class Provider:
    name: str
    base_url: str
    token_file: Path | None = None
    models: list[str] = field(default_factory=lambda: ["*"])
    upstream: dict[str, str] = field(default_factory=dict)  # 别名 -> 上游真实模型名（用户来源 src:<id> 用，R24）
    user: bool = False  # 设置 › 模型 里用户自己加的来源（pam.model_sources），不是 config.toml / deploy_config 生成的
    proxy: str = ""  # 出口代理（pam.egress）：空 = 自动（海外走 [llm] egress_proxy，国内 / 本机直连）；"direct" = 不走；"egress" = 一定走；或代理 URL
    # 共享算力来源（pam.share_receive）用：sign(method, url, body) -> 额外请求头（设备签名）；cool(status, 错误体) -> 冷却秒数或 None（按普通错误处理）
    sign: Callable[[str, str, bytes], dict] | None = field(default=None, compare=False, repr=False)
    cool: Callable[[int, str], float | None] | None = field(default=None, compare=False, repr=False)
    friend: bool = field(default=False, compare=False)  # 朋友分享的算力（共享来源里非官方免费的）：后台（主动 / 定时）默认不走，用户在 设置 › 模型 给这个来源开了「后台也用」才走（H-02 / D-PRO-22）
    since: float = field(default=0.0, compare=False)  # 共享来源兑换的时间（epoch 秒）：在这之前就开始的回合不改走它
    concurrency: int | None = field(default=None, compare=False)  # 这个后端同时撑得住几个请求（模型门的名额，pam.model_gate）；None = 按算力类别取 policies/runs.toml 的默认
    pref_concurrency: int | None = field(default=None, compare=False)  # 设置 › 模型 里平台组那一行设的「同时能处理几个请求」，比 config.toml 的 concurrency 优先
    auto_concurrency: int | None = field(default=None, compare=False)  # 引擎自报开了几路（llama.cpp /props total_slots、Strata /v1/status concurrency.serving）：只是事实，不当上限
    rpm: int = field(default=0, compare=False)  # 每分钟最多几个请求（模型门 Lane 的 AsyncLimiter）；0 = 不限。只是运行时载体，数值来自 policies/model_limits.toml 按来源 id 查
    tpm: int = field(default=0, compare=False)  # 每分钟最多多少字数（token，按估算扣）；0 = 不限
    engine_gpus: str | None = field(default=None, compare=False)  # 引擎自报跑在哪几张显卡上（Strata machine.gpu.name）：最佳并发按它的显存带宽估（model_gate.best_estimate）
    engine_ctx: int | None = field(default=None, compare=False)  # 引擎自报单个请求能用的上下文（token）：生效窗口取它和档位的小者（model_profile.context_window）
    resource: ModelResource | None = None  # 未指定物理引擎时保留后端原有的软并发策略

    def serves(self, model: str) -> bool:
        if model.startswith(SRC_PREFIX):  # 用户来源的别名只由它自己的 provider 服务，"*"（model-relay）不接
            return model in self.models
        return "*" in self.models or model in self.models

    def upstream_model(self, model: str) -> str:
        return self.upstream.get(model, model)

    def read_token(self) -> str | None:
        """token_file 为空返回 None（不带鉴权）。调用方不得打印返回值。"""
        if not self.token_file:
            return None
        try:
            return self.token_file.read_text(encoding="utf-8").strip() or None
        except OSError:
            return None


@dataclass
class Config:
    data_dir: Path
    providers: list[Provider] = field(default_factory=list)
    resource_leases: dict[str, ModelResourceLease] = field(default_factory=dict)
    connect_timeout_s: float = 10
    read_timeout_s: float = 120
    total_timeout_s: float = 300
    max_retries: int = 2
    egress_proxy: str = ""  # [llm] egress_proxy：海外模型服务商的出口代理（http:// 或 socks5h://），空 = 全部直连
    egress_direct: list[str] = field(default_factory=list)  # [llm] egress_direct：再追加直连的域名后缀
    first_token_timeout_s: float = 60
    solo_first_token_timeout_s: float = 30
    models: dict[str, str] = field(default_factory=dict)
    fallback: list[str] = field(default_factory=list)
    role_fallback: dict[str, list[str]] = field(default_factory=dict)
    effort: dict[str, str] = field(default_factory=dict)
    model_options: dict[str, dict] = field(default_factory=dict)
    image_limits: dict[str, dict] = field(default_factory=dict)  # [image_limits."<模型>"]：覆盖 policies/vision.toml 的图片尺寸上限
    structured_output: dict[str, str] = field(default_factory=dict)
    # 设置 › 模型 每个来源的开关（model_sources.sync 按 kv 写入；键 = src:<id> 或 "platform"）：思考模式（没有 = policies/trace.toml 默认开）、
    # 识图（没有 = 自动判断，true / false = 用户手动定，盖过测试结果和自报）
    thinking_pref: dict[str, bool] = field(default_factory=dict)
    vision_pref: dict[str, bool] = field(default_factory=dict)
    bg_share_pref: dict[str, bool] = field(default_factory=dict)  # 设置 › 模型 手动开的「后台也用这个朋友的算力」（按来源别名）；没开 = 后台（主动、定时、工作流…）不走朋友分享的来源，即使共享算力功能是开的
    bg_first_pref: dict[str, bool] = field(default_factory=dict)  # 设置 › 模型 手动开的「后台也优先用它」：后台候选里它排第一时不被「自己的 > 朋友的 > 付费的」挤到后面（仍过后台付费开关与每日上限）
    schema_degrade_pref: dict[str, bool] = field(default_factory=dict)  # 设置 › 模型 手动开的「不支持 json_schema 也照用」：结构化任务改用 finish_step 工具 / 提示词里写明 JSON 结构 + 本地校验 + 失败时换回退模型重问（见 kind_call.ask_json）
    system_fold_pref: dict[str, bool] = field(default_factory=dict)  # 设置 › 模型 手动开的「系统提示并入首条用户消息」：有的中转 / 网关会丢掉 role=system（见 model/system_fold.py）
    retry_temperature: float = 0.2
    max_steps: int = 64
    memory_top_k: int = 10
    approval_timeout_s: float = 0  # 0 = 读 policy
    tool_timeout_s: float = 180
    exec_timeout_s: float = 60
    browser_limits: dict = field(default_factory=dict)  # [browser] memory_max/cpu_quota/tasks_max（pam.rlimits）
    exec_limits: dict = field(default_factory=dict)  # [exec] 同上
    browser_via_egress: bool = False  # [browser] via_egress：云浏览器走 [llm] egress_proxy（pam.browser.egress_relay）
    vnc_password: str = ""  # [browser] vnc_password：x11vnc 口令（最多 8 位），空 = 每个窗口随机生成
    min_disk_gb: float = 20  # [system] min_disk_gb：根分区或数据目录所在的盘剩余低于它就不开新窗口、不起新 exec（环境变量 PAM_MIN_DISK_GB 覆盖默认）
    strip_meta_preamble: bool = True
    search_backends: list[str] = field(default_factory=lambda: ["grok", "searxng", "tavily", "brave", "bing"])
    search_script: Path | None = None  # grok 脚本；None = 没配，grok 后端跳过（见 web._make_provider）
    search_python: str = "python3"
    search_grok_url: str = ""  # grok 原生 HTTP 的交任务地址；空 = 不走 HTTP（见 web._make_provider）
    search_grok_token_file: str = ""  # default-ok: key 只从文件或环境变量读（config.search_key），空 = 该后端跳过；空串不是密钥
    search_searxng_url: str = ""  # SearXNG 实例地址；空 = 不用 searxng
    search_tavily_token_file: str = ""  # default-ok: 同 grok，只登记文件路径，空 = 该后端跳过（key 本身在 config.search_key 里读）
    search_brave_token_file: str = ""  # default-ok: 同 grok，只登记文件路径，空 = 该后端跳过（key 本身在 config.search_key 里读）
    search_max_results: int = 8
    search_grok_timeout_s: float = 30
    search_grok_queue_timeout_s: float = 8
    search_bing_timeout_s: float = 12
    search_http_timeout_s: float = 12  # searxng / tavily / brave 共用的超时
    search_prefer_wait_s: float = 25
    search_min_good: int = 3
    search_cooldown_s: float = 60
    search_cooldown_max_s: float = 900
    search_rate_limit_cooldown_s: float = 1800
    feed_max_units: int = 6
    aha_radar_url: str = ""
    include_machine_status: bool = DEFAULT_INCLUDE_MACHINE_STATUS
    ideas_max: int = 3
    ideas_web_discovery: bool = False
    ideas_schedule: str = "daily@07:30"
    memory_schedule: str = "hourly@05"
    proactive_schedule: str = "hourly@20"
    heartbeat_schedule: str = "interval@30m"
    relationships_schedule: str = "hourly@35"
    alignment_schedule: str = "daily@03:10"
    studying_schedule: str = "daily@02:20"
    skill_audit_schedule: str = "daily@04:40"
    diary_schedule: str = "daily@22:00"
    memory_portrait_schedule: str = "daily@03:30"
    tick_s: float = 15
    timezone: str = ""
    gw_hosts: list[str] = field(default_factory=lambda: ["127.0.0.1"])
    gw_port: int = 18810
    lan_auto: bool = False  # [gateway] lan_auto：动态探测并监听本机私网地址（RFC1918），名册多一条 kind:"lan"（entry/lan_listener.py）
    core_id: str = "local"
    core_role: str = "primary"
    public_url: str = ""
    public_url_kind: str = ""
    internet_url: str = ""
    cn_url: str = ""  # [gateway] cn_url：区域 cn 的入口（逗号分隔），读配置时已并入 internet_url
    internet_port: int = 18811
    relay_url: str = ""
    relay_token_file: str = ""
    engine_autosetup: bool = True  # [engines] autosetup：引擎自动发现与登记（含 models.autosetup）
    relay_auto: bool = True  # [gateway] relay_auto：没配中继、没有 https 入口时启动自动连推荐中继（self_relay.auto_enable）
    relay_proxy: str = ""  # [gateway] relay_proxy：空 = 自动（跟 [llm] egress_proxy，不通回退直连）；"direct"；或代理 URL
    web_dir: str = "web/dist"
    access_ttl_s: float = 43200
    refresh_ttl_s: float = 7776000
    replay_max: int = 5000
    language: str = "zh"
    delta_coalesce_ms: float = 40
    ws_heartbeat_s: float = 20
    ws_pong_timeout_s: float = 0
    ws_sleep_max_s: float = 1800
    probe_ttl_s: float = 30
    probe_timeout_s: float = 2
    loop_lag_warn_ms: float = 300
    loop_stall_stack_ms: float = 500
    auto_login: bool = True
    recovery_on_set: bool = True  # [auth] 设口令时生成恢复码并强提示保存
    global_fail_limit: int = 20  # [auth] 口令失败全局阈值（auth_security.py）
    global_fail_window_s: float = 600
    global_fail_lock_s: int = 0
    source_default_read: bool = True  # [sources] default_read：新登记的数据源读取默认开不开；数据类兜底保留旧行为 True，新数据目录的 config.toml 写 false（B36）
    source_default_sync: bool = True  # [sources] default_sync：同上，持续同步
    media_text_default: bool = True  # [sources] media_text_default：录音 / 视频转文字没选过时开不开；旧行为 True，新装写 false（B36 D-SRC-09）
    exec_ask_all: bool = True  # [permissions] exec_ask_all：exec.run 每条都先问；兜底值就是 true（块 5 收口：desktop 直接构造 App 也吃到，不靠 CLI 迁移），只有文件里显式 false 才回到「只问危险清单」
    # [permissions] execution_mode：Agent 执行模式（W02 / P16 双层权限的下层），read_only / workspace / full；运行时由
    # permissions.execution_mode.set 改（写了配置文件 + 就地生效），读了就改这里，不用重启
    execution_mode: str = EXECUTION_MODE_DEFAULT
    share_link_ask: bool = False  # [permissions] share_link_ask：模型生成公网分享链接前先问；旧行为 False，新装写 true（B10 / Q23）
    voice_model_ask: bool = False  # [permissions] voice_model_ask：首次听写下载识别模型前先问；旧行为 False，新装写 true（B36 D19 / D-PRO-11）
    calendar_write_ask: bool = False  # [permissions] calendar_write_ask：模型写 CalDAV 日历前先问；旧行为 False，新装写 true（B10 C22）
    skill_install_ask: bool = False  # [permissions] skill_install_ask：模型自助 skill_install 前先问；旧行为 False，新装写 true（B10 / D-PAY-17）
    share_link_ttl_days: float = 0  # [permissions] share_link_ttl_days：新链接几天后失效，0 = 不过期；新装写 7
    images_cloud_default: str = "allow"  # [permissions] images_cloud_default：云端读图没选过时 ask / allow；同上，新装写 ask（B10）
    modules: dict = field(default_factory=dict)  # [modules] <id> = true|false（pam.modules）
    tool_switches: dict = field(default_factory=dict)  # [modules.tools] <显示名或组名> = true|false（工具级开关 D4）
    desktop_runtime: str = "cloud"  # local 的产物独立保存，不受云端副本快照覆盖
    inspiration_source: str = "auto"  # [inspiration]：auto = 有 core/catalog/inspiration 读它、没有走 remote；local = 只读仓库内目录；remote = 外置站点
    inspiration_index_url: str = ""  # 空 = auto 读 familiar.env 的 PAM_INSPIRATION_URL，显式 remote 读 <data_dir>/inspiration-site/index.json
    inspiration_retry_s: float = 30  # 同步失败后隔多久再试
    inspiration_token_file: str = ""
    inspiration_refresh_s: float = 300
    inspiration_timeout_s: float = 10
    # 来源顺序（R24.4）：空 = 没有用户来源，行为同早先版本；否则是 ["src:<id>", ..., "platform"] 的某种排列，不含 "platform" = 平台组停用
    sources: list[str] = field(default_factory=list)
    disabled_models: set[str] = field(default_factory=set)  # 用户在 设置 › 模型 里关掉的来源别名（src:<id>）：点名调用也不能用它（models.test 除外）
    # [apns]：iPhone 推送（pam.apns）key_file / key_id / team_id / topic；密钥文件不入仓，没配就不推 iPhone
    apns: dict = field(default_factory=dict)
    config_warnings: list[str] = field(default_factory=list)  # 读配置时发现的写错 / 不认识的项（pam.config_check），/v1/health 与 pam doctor 列出

    @property
    def db_path(self) -> Path:
        return self.data_dir / "pam.db"

    @property
    def agent_db_path(self) -> Path:
        return self.data_dir / "agent_sessions.db"

    @property
    def workspace(self) -> Path:
        return self.data_dir / ("local-workspace" if self.desktop_runtime == "local" else "workspace")

    def base_model_for(self, role: str) -> str:
        """config.toml [models] 里这个角色的模型（平台组），不看用户来源。"""
        return self.models.get(role) or self.models.get("chat") or STRONG

    def chain_for(self, role: str) -> list[str]:
        """按来源顺序展开成模型候选：src:<id> 原样，platform = 本角色模型 + role_fallback + fallback。没有用户来源时就是 platform。"""
        out: list[str] = []
        for s in self.sources or [PLATFORM]:
            items = [self.base_model_for(role), *self.role_fallback.get(role, []), *self.fallback] if s == PLATFORM else [s]
            out += [m for m in items if m not in out]
        return out

    def model_for(self, role: str) -> str:
        if self.sources:
            chain = self.chain_for(role)
            if chain:
                return chain[0]
        return self.base_model_for(role)

    def upstream_of(self, model: str) -> str:
        """别名 src:<id> -> 上游真实模型名（给人看、记用量）；不是别名原样返回。"""
        for p in self.providers:
            if model in p.upstream:
                return p.upstream[model]
        return model

    def is_disabled(self, model: str) -> bool:
        """这个模型别名所在的来源被用户关了：停用的用户来源，或平台组停用时的平台模型。NO_SOURCE 占位不算。"""
        if model in self.disabled_models:
            return True
        return bool(self.sources) and PLATFORM not in self.sources and not model.startswith(SRC_PREFIX)

    def platform_on(self) -> bool:
        return not self.sources or PLATFORM in self.sources

    def structured_mode(self, model: str) -> str:
        return self.structured_output.get(model, "tool")

    def effort_for(self, role: str) -> str | None:
        return self.effort.get(role) or None

    def providers_for(self, model: str) -> list[Provider]:
        on = self.platform_on()  # 平台组停用时，平台 provider 一条也不给（不偷偷走平台，R24.2）
        return [p for p in self.providers if p.serves(model) and (p.user or on)]

    @property
    def relay_active(self) -> bool:
        """连不连中继：配了 relay_url + relay_token_file，且没有 https 公网入口。中继也在 Cloudflare 上，有 https 入口时它不是一条独立的路，
        只多一个与共享算力中继共用免费额度、会被拖垮的环节（11-11 I1：额度耗尽后中继握手全 1101）。"""
        return bool(self.relay_url and self.relay_token_file) and not any(u.startswith("https://") for u in self.internet_url.split(","))

    @property
    def cn_urls(self) -> list[str]:
        """[gateway] cn_url 里的入口（区域 cn），已去重保序。"""
        return [u for u in self.cn_url.split(",") if u]

    @property
    def relay_urls(self) -> list[str]:
        """带 token 的 provider（model-relay）地址；feed 机器状态与 doctor 用。用户来源不算（地址是用户的，不进机器状态）。"""
        plat = [p for p in self.providers if not p.user]
        return [p.base_url for p in plat if p.token_file] or [p.base_url for p in plat]


def resolve_data_dir(data_dir: str | os.PathLike | None = None) -> Path:
    raw = data_dir or os.environ.get("PAM_HOME") or "~/.pam"
    return Path(raw).expanduser().resolve()


def _check_lang(v: str) -> str:
    from ..base.locale import check

    return check(v)


_TRUE_WORDS = frozenset({"true", "yes", "on", "1"})
_FALSE_WORDS = frozenset({"false", "no", "off", "0"})


def _check_bool(v, where: str) -> bool:
    """开关项：true/false 之外，字符串 "false"/"no"/"off"/"0"（环境变量 False、no 解析不成 TOML 时就是这种）按关、
    "true"/"yes"/"on"/"1" 按开，0/1 也认；认不出的报错，不按 Python 真值当开（"false" 曾被当成开启免登录）。"""
    if isinstance(v, bool):
        return v
    if isinstance(v, int) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        w = v.strip().lower()
        if w in _TRUE_WORDS:
            return True
        if w in _FALSE_WORDS:
            return False
    raise ValueError(f"{where} 只能写 true 或 false，收到 {v!r}")


def _check_choice(v, choices: tuple, where: str) -> str:
    w = str(v).strip().lower()
    if w not in choices:
        raise ValueError(f"{where} 只能写 {' / '.join(choices)}，收到 {v!r}")
    return w


def register_config_keys(config_check) -> None:
    """把本模块新加的配置键登记进 config_check 的已知键表（那一版表在 conf/config_check.py：不归这块改）。
    不登记的话，写对了的 execution_mode 也会让每个用户的 config_warnings / pam doctor 多一条
    「不是 Familiar 认识的配置项，已忽略」——它其实照常生效，这条警告是假消息。幂等，重复调用无副作用。"""
    sect = config_check.SOFT.setdefault(PERMISSIONS_SECTION, {})
    sect.setdefault(EXECUTION_MODE_KEY, config_check.text)


def _search_script(configured) -> Path | None:
    """grok 搜索脚本路径：环境变量 PAM_SEARCH_SCRIPT / PAM_GROK_SEARCH_SCRIPT > config.toml [search] script；都没写 = None（不用 grok）。"""
    v = os.environ.get("PAM_SEARCH_SCRIPT") or os.environ.get("PAM_GROK_SEARCH_SCRIPT") or str(configured or "")
    return Path(v.strip()).expanduser() if v.strip() else None


def _env_name(name: str, data_dir=None) -> str:
    """一个搜索后端变量的值：familiar.env（配置表登记的地址与口令都从这里读）> 进程环境变量（运维 / 容器的一次性覆盖）> 空串。
    和仓库其他地址 / 口令一个口径：文件里写了就用；没写才看进程环境变量。见 docs/config-table.md。"""
    if data_dir is not None:
        from . import familiar_env

        try:
            v = (familiar_env.get(name, data_dir) or "").strip()
        except (OSError, ValueError, KeyError):
            v = ""
        if v:
            return v
    return (os.environ.get(name) or "").strip()


def _search_url(configured, env: str, data_dir=None) -> str:
    """搜索后端地址（grok 的交任务地址、SearXNG 实例地址）：familiar.env > 进程环境变量 > config.toml [search]，去掉末尾的 /。
    空串 = 没配，该后端零开销跳过（不算故障、不进冷却，见 tools/web/backend.py::_make_provider）。"""
    return (_env_name(env, data_dir) or str(configured or "")).strip().rstrip("/")


def search_key(token_file, *envs: str, data_dir=None) -> str:
    """搜索后端的 API key（grok / tavily / brave）：familiar.env > 进程环境变量（直接是 key，也认写成 key 文件路径）
    > config.toml [search] 里登记的 *_token_file 路径。返回空串 = 没配（该后端跳过）。
    凭据不落 config.toml 明文；调用方不得打印返回值。"""
    for n in envs:
        v = _env_name(n, data_dir)
        if v:
            try:
                p = Path(v).expanduser()
                if "\n" not in v and p.is_file():
                    return p.read_text(encoding="utf-8").strip()
            except OSError:
                pass
            return v
    f = str(token_file or "").strip()
    if not f:
        return ""
    try:
        return Path(f).expanduser().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


# 配置项的检查登记口：key -> fn(names) -> (未登记的名字, 可用名单)。上层模块加载时登记（键 "search.backends" 由 search_providers 登记）；
# 同键重复登记就覆盖；没登记 = 不校验、不抛错
_CHECKS: dict[str, Callable[[list[str]], tuple[list[str], list[str]]]] = {}


def register_check(key: str, fn: Callable[[list[str]], tuple[list[str], list[str]]] | None) -> None:
    """登记 key 的检查；fn=None 撤销（测试夹具复位）。"""
    if fn is None:
        _CHECKS.pop(key, None)
    else:
        _CHECKS[key] = fn


def _check_backends(v) -> list[str]:
    """[search] backends：支持任意已注册的提供者名称，写错名字直接报错（不静默忽略）；去重保序。
    """
    names = [str(x).strip() for x in (v if isinstance(v, list) else [v])]
    check = _CHECKS.get("search.backends")
    bad, avail = check(names) if check else ([], [])
    if bad:
        available = ", ".join(avail)
        raise ValueError(
            f"[search] backends 包含未注册的提供者 {bad!r}。"
            f"可用提供者: {available}。"
            f"提示：检查拼写（如 'gork' -> 'grok'）"
        )
    return list(dict.fromkeys(names))


def _merge_urls(*vals) -> str:
    """逗号分隔的地址列表合并：去空白、去尾斜杠、去重保序（[gateway] internet_url + cn_url）。"""
    seen: list[str] = []
    for v in vals:
        for u in str(v or "").split(","):
            u = u.strip().rstrip("/")
            if u and u not in seen:
                seen.append(u)
    return ",".join(seen)


def _relay_proxy(v: str) -> str:
    v = check_proxy(v, "[gateway] relay_proxy")
    if v == "egress":
        raise ValueError("[gateway] relay_proxy 写空（自动跟 [llm] egress_proxy）、direct 或代理地址")
    return v


def _standalone_role(v: str) -> str:
    """[gateway] role：早先版本默认写的 "local" 会让客户端一直显示「云端连不上，由这台 Mac 回答」（F68）；单核一律当 primary。"""
    return "primary" if v == "local" else v


ENV_PREFIX = "PAM__"


# 出处：nanoMuse nanomuse/config.py `NANOMUSE_<SECTION>_<KEY>` 环境变量覆盖（GPL-3.0-or-later，commit f86708a）；
# 改为双下划线分隔（PAM__AGENT__MAX_STEPS），免得和 PAM_BROWSER_MODE 这类已有变量撞名
def env_overrides(raw: dict, default: dict | None = None, environ: dict | None = None) -> dict:
    """PAM__<SECTION>__<KEY>=值 覆盖 config.toml 里 [section] key（测试 / CI / 容器改一个值不用落文件）。返回新 dict，不改 raw。
    文件或默认配置里原值是字符串的按字符串；其余按 TOML 字面量解析（30、true、["a","b"]），解析不了当字符串。
    只认单层表，[[providers]] 这类数组表不管。"""
    env = os.environ if environ is None else environ
    default = default or {}
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in raw.items()}
    for name, value in env.items():
        if not name.startswith(ENV_PREFIX) or "__" not in name[len(ENV_PREFIX):]:
            continue
        sec, _, key = name[len(ENV_PREFIX):].lower().partition("__")
        if not sec or not key or not isinstance(out.get(sec, {}), dict) or not isinstance(default.get(sec, {}), dict):
            continue
        table = out.setdefault(sec, {})
        if isinstance(table.get(key, default.get(sec, {}).get(key)), str):
            table[key] = value
            continue
        try:
            table[key] = tomllib.loads(f"v = {value}")["v"]
        except tomllib.TOMLDecodeError:
            table[key] = value
    return out


def default_toml() -> str:
    """新数据目录写进去的 config.toml：默认不带任何 provider；PAM_DEV_PROVIDERS=1 时换成开发机自己的模型隧道。"""
    if os.environ.get("PAM_DEV_PROVIDERS") == "1":
        return DEFAULT_TOML.replace("providers = []\n", DEV_PROVIDERS_TOML, 1)
    return DEFAULT_TOML


def fresh_toml() -> str:
    """新数据目录的 config.toml 全文：default_toml() 叠上随包配置档的 seed（core/BUILD_INFO.json，没有就是 DEFAULT_TOML 本身 = open 档的值）。"""
    return profile_seed.seed_config_text(default_toml())


def _toml_header(line: str) -> str | None:
    """这一行是不是段头（`[permissions]`、`[permissions]  # 权限`、`  [permissions]` 都算）；是就返回段名。值是字符串的行不算。"""
    body = line.split("#", 1)[0].strip()
    if len(body) >= 3 and body[0] == "[" and body[-1] == "]":
        return body[1:-1].strip()
    return None


def _mode_line(mode: str) -> str:
    """写进 config.toml 的那一行 execution_mode（带枚举说明，用户手改时看得懂）。"""
    return f'{EXECUTION_MODE_KEY} = "{mode}"  # read_only | workspace | full：仅可查看 / 工作区内修改（默认）/ 完全权限'


def _write_section_key(path, section: str, key: str, line: str, *, overwrite: bool) -> dict:
    """在 config.toml 的 [section] 段里放一行 `key = …`：缺这一行就补，overwrite=True 时原地换掉（保留行尾注释与缩进）。

    写法约束（迁移与运行时改设置共用这一条）：幂等（第二次调用 written=False 且文件字节不变）、原子（同目录临时文件 + fsync + os.replace，
    不留下半截配置）、只动这一段内的这一行（别的段、注释、行尾符 CRLF、文件权限都保持原样）。
    返回 {"present": 文件里本来有没有这个键, "written": 这次有没有写, "error": 失败原因或 None}——形状与原来的 migrate_exec_ask_all 一致，调用方不必改。"""
    out = {"present": False, "written": False, "error": None}
    path = Path(path)
    try:  # 按字节读再自己解码：read_text 的通用换行会把 CRLF 折成 LF，写回去就把用户文件的行尾符改了
        raw = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        out["error"] = "config.toml 不存在"
        return out
    except (OSError, UnicodeDecodeError) as e:
        out["error"] = f"读不了 config.toml：{e}"
        return out
    try:
        data = tomllib.loads(raw)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 写坏的配置由 config_check 报原因，这里不替它改文件
        out["error"] = f"config.toml 解析失败（{type(e).__name__}）"
        return out
    sect = data.get(section)
    if isinstance(sect, dict) and key in sect:
        out["present"] = True
        if not overwrite:  # 用户显式写过这一项：原样保留（迁移只补缺，不改用户的选择）
            return out
    newline = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    head = next((i for i, ln in enumerate(lines) if _toml_header(ln) == section), None)
    wrote = False
    if head is not None and overwrite:  # 已在段里：原地换掉那一行，保留缩进与行尾注释
        rx = re.compile(rf"^(\s*){re.escape(key)}\s*=")
        for i in range(head + 1, len(lines)):
            if _toml_header(lines[i]) is not None:  # 这一段结束了，没有这个键
                break
            m = rx.match(lines[i])
            if m is None:
                continue
            kept = lines[i].split("#", 1)[1].strip() if "#" in lines[i] else ""
            lines[i] = f"{m.group(1)}{line.split('#', 1)[0].rstrip()}" + (f"  # {kept}" if kept else "")
            wrote = True
            break
    if not wrote:
        if out["present"]:  # 用户显式写过、又不要覆盖：原样保留
            return out
        if head is None:  # 没有这一段：文件末尾补一段（前面留一行空，不粘在上一段的值后面）
            while lines and not lines[-1].strip():
                lines.pop()
            if lines:
                lines.append("")
            lines += [f"[{section}]", line]
        else:  # 有段缺键：插在这一段最后一行内容之后；空段就紧跟段头
            end = head + 1
            while end < len(lines) and _toml_header(lines[end]) is None:
                end += 1
            last = head
            for i in range(head + 1, end):
                if lines[i].strip() and not lines[i].lstrip().startswith("#"):
                    last = i
            lines.insert(last + 1, line)
            if last + 2 < len(lines) and _toml_header(lines[last + 2]) is not None:
                lines.insert(last + 2, "")  # 和下一个段之间留一行空，别让键贴在下一段的段头上
    text = newline.join(lines) + newline
    tmp = path.with_name(path.name + ".migrate")
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        try:  # 保持原文件权限（config.toml 是 600）：临时文件是新建的，默认 umask 不一定一样
            os.chmod(tmp, path.stat().st_mode & 0o7777)
        except OSError:  # best-effort: 临时文件清理失败不影响迁移结果
            pass
        os.replace(tmp, path)  # 原子替换：Cored 正在读也不会读到写一半的文件
        out["written"] = True
        try:  # 目录项也落盘（断电后不留 .migrate 残骸）；平台不支持就跳过
            fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:  # best-effort: 临时文件清理失败不影响迁移结果
            pass
    except OSError as e:  # best-effort: 迁移失败写进 out["error"]，由 config_check 报给用户
        out["error"] = f"写不了 config.toml：{e}"
        try:
            tmp.unlink()
        except OSError:
            pass
    return out


def migrate_exec_ask_all(config_path) -> dict:
    """旧配置的显式迁移（块 5 / 锁定决策 2A）：读 config.toml 的 [permissions] 段，**没有这一段、或有段但没这个键，都写 exec_ask_all = true**。

    为什么既改兜底值又要在文件里写：兜底值只解决「读的时候按什么算」（desktop 直接构造 App、测试、脚本都靠它）；
    文件里写下来是为了让 设置 › 权限 里显示的就是实际行为。用户自己把值写成 false 的那种文件（显式选择）原样保留，迁移不动它。
    返回 {"present", "written", "error"}；写失败不影响启动（读的时候兜底值同样是 true）。"""
    return _write_section_key(config_path, PERMISSIONS_SECTION, EXEC_ASK_ALL_KEY, EXEC_ASK_ALL_LINE, overwrite=False)


def migrate_execution_mode(config_path) -> dict:
    """旧配置补 [permissions] execution_mode = "workspace"（W02 / P16）：缺这个键按 workspace 算，但设置页要显示实际行为，
    所以在文件里写下来。用户显式写过（read_only / full）的原样保留，迁移不动。返回同 _write_section_key。"""
    return _write_section_key(config_path, PERMISSIONS_SECTION, EXECUTION_MODE_KEY, EXECUTION_MODE_LINE, overwrite=False)


def set_execution_mode(data_dir, mode: str) -> dict:
    """运行时改 Agent 执行模式（permissions.execution_mode.set 的唯一落盘口）：先校验枚举，再原地改写 config.toml 那一行。
    调用方拿到 written/error 后自己决定要不要就地改内存里的 cfg（core/src/pam/entry/approvals_rpc.py 里改完立即生效）。"""
    m = str(mode or "").strip().lower()
    if m not in EXECUTION_MODES:
        raise ValueError(f"[permissions] {EXECUTION_MODE_KEY} 只能写 {' / '.join(EXECUTION_MODES)}，收到 {mode!r}")
    out = _write_section_key(Path(data_dir) / "config.toml", PERMISSIONS_SECTION, EXECUTION_MODE_KEY, _mode_line(m), overwrite=True)
    out["execution_mode"] = m
    return out


def execution_mode(cfg) -> str:
    """现在生效的 Agent 执行模式（双层权限的下层）：read_only / workspace / full。缺省、写坏都按 workspace。"""
    m = str(getattr(cfg, EXECUTION_MODE_KEY, EXECUTION_MODE_DEFAULT) or "").strip().lower()
    return m if m in EXECUTION_MODES else EXECUTION_MODE_DEFAULT


def audit_mode(app, tool: str, action: str, detail: str = "") -> None:
    """full（完全权限）下的每一次文件写 / 命令执行落一行审计：模式、工具、动作、对象。
    记在 pam.permissions 这个 logger 上（与 pam.sentinel 的审批审计分开），不记文件内容、不记命令输出、不记任何 token。"""
    logging.getLogger("pam.permissions").info("execution_mode=%s tool=%s action=%s %s",
                                             execution_mode(getattr(app, "cfg", None)), tool, action, str(detail)[:400])


def permissions_migration(data_dir) -> dict:
    """启动时跑一次（CLI 与任何直接构造 App 的入口都可调用）：补 exec_ask_all（块 5）与 execution_mode（W02 / P16）两行。
    失败只记日志，读配置的兜底值同样是 true / workspace。
    返回值的顶层就是 exec_ask_all 那段的结果（present / written / error，老的调用方 / 用例照旧读），execution_mode 那段落在一个同名键下。"""
    path = Path(data_dir) / "config.toml"
    try:
        out = migrate_exec_ask_all(path)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 原 best-effort 捕获，收窄后保持静默
        logging.getLogger("pam.config").warning("exec_ask_all 迁移没做成：%r", e)
        out = {"present": False, "written": False, "error": repr(e)}
    try:
        out[EXECUTION_MODE_KEY] = migrate_execution_mode(path)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:
        logging.getLogger("pam.config").warning("execution_mode 迁移没做成：%r", e)
        out[EXECUTION_MODE_KEY] = {"present": False, "written": False, "error": repr(e)}
    return out


def private_umask() -> None:
    """Core 进程新建的文件只给本人读写（目录 700、文件 600）：库、日志、工作区、改写配置时的临时文件都跟着它。pam 命令一启动就设。"""
    if os.name != "nt":
        os.umask(0o077)


def secure_data_dir(root: Path) -> None:
    """已有的数据目录收紧成只给本人：目录 700，config.toml（含 [free_compute] code、vnc_password 等密钥）、库文件、*.token / *.env 600。
    早先版本按 umask 022 建的（同机其他用户可读）在这里改掉；数据目录被设成家目录或根目录时不动它本身。"""
    if os.name == "nt" or not root.is_dir():
        return
    try:
        if root not in (Path.home().resolve(), Path("/")) and root.stat().st_mode & 0o077:
            root.chmod(0o700)
        for p in [root / "config.toml", *(f for pat in ("*.db", "*.db-wal", "*.db-shm", "*.token", "*.env") for f in root.glob(pat))]:
            if p.is_file() and p.stat().st_mode & 0o077:
                p.chmod(0o600)
    except OSError:  # 不是本人的目录（只读挂载等）：照常启动
        logging.getLogger("pam.config").warning("数据目录 %s 的权限没能收紧", root)


def _min_disk_gb(system: dict, warns: list) -> float:
    """[system] min_disk_gb（文件里的值已由 config_check 校验过 1–1000）；没写时取环境变量 PAM_MIN_DISK_GB，默认 20。
    环境变量不经文件校验：写错（非数字、负数、>1000）不让 Core 起不来，也不静默当 0 / 负数（磁盘检查会形同虚设）：记一条配置提示，用默认值。"""
    if "min_disk_gb" in system:
        return float(system["min_disk_gb"])
    raw = (os.environ.get("PAM_MIN_DISK_GB") or "").strip()  # systemd 写 Environment=PAM_MIN_DISK_GB= 空值时退回默认
    if not raw:
        return 20.0
    try:
        v = float(raw)
    except ValueError:
        v = float("nan")
    if not 0 <= v <= 1000:  # 0 = 不做磁盘下限检查（测试夹具这样设）
        warns.append(f"环境变量 PAM_MIN_DISK_GB={raw!r} 不是 0–1000 之间的数字，已改用默认 20 GB")
        return 20.0
    return v


_RESOURCE_CORE_ID = re.compile(r"[a-z2-7]{16}")


def _resource_lease_configs(raw: object, providers: list[Provider]) -> dict[str, ModelResourceLease]:
    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict):
        raise ValueError("config.toml [resource_lease] 必须是表")
    rows = raw.get("resources", [])
    if not isinstance(rows, list):
        raise ValueError("config.toml [[resource_lease.resources]] 必须是表数组")
    capacities = {
        provider.resource.resource_id: provider.resource.max_inflight
        for provider in providers if provider.resource is not None
    }

    def decode_public_key(value: object, where: str) -> str:
        if not isinstance(value, str):
            raise ValueError(f"{where} 必须是 base64url X25519 公钥")
        try:
            key = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        except (ValueError, TypeError):
            raise ValueError(f"{where} 不是有效的 base64url 公钥") from None
        if len(key) != 32:
            raise ValueError(f"{where} 必须解码为 32 字节 X25519 公钥")
        return base64.b32encode(hashlib.sha256(key).digest()[:10]).decode("ascii").lower()

    out: dict[str, ModelResourceLease] = {}
    allowed = {"resource_id", "role", "authority_url", "authority_core_id", "authority_public_key", "peers"}
    for index, item in enumerate(rows):
        where = f"config.toml [[resource_lease.resources]] 第 {index + 1} 项"
        if not isinstance(item, dict) or set(item) - allowed:
            unknown = sorted(set(item) - allowed) if isinstance(item, dict) else []
            raise ValueError(f"{where} 必须是表，且不能有额外字段：{unknown}")
        rid, role = item.get("resource_id"), item.get("role")
        if not isinstance(rid, str) or not rid or rid != rid.strip() or any(ch.isspace() for ch in rid):
            raise ValueError(f"{where} 的 resource_id 必须是非空且不含空格的字符串")
        if rid in out:
            raise ValueError(f"{where} 的 resource_id {rid!r} 重复")
        if rid not in capacities:
            raise ValueError(f"{where} 的 resource_id {rid!r} 必须同时出现在 [[providers]] resource_id/max_inflight")
        if role not in ("authority", "member"):
            raise ValueError(f"{where} 的 role 必须是 authority 或 member")
        peers_raw = item.get("peers", {})
        if not isinstance(peers_raw, dict):
            raise ValueError(f"{where} 的 peers 必须是 Core id 到 X25519 公钥的表")
        peers: dict[str, str] = {}
        for peer_id, public_text in peers_raw.items():
            derived = decode_public_key(public_text, f"{where}.peers[{peer_id!r}]")
            if not isinstance(peer_id, str) or not _RESOURCE_CORE_ID.fullmatch(peer_id) or derived != peer_id:
                raise ValueError(f"{where}.peers 的 Core id 与 X25519 公钥不匹配")
            peers[peer_id] = public_text
        if role == "authority":
            if any(item.get(k) for k in ("authority_url", "authority_core_id", "authority_public_key")):
                raise ValueError(f"{where} 为 authority 时不能配置 authority_url 或 authority pin")
            out[rid] = ModelResourceLease(rid, capacities[rid], role, "", peers=peers)
            continue
        if peers:
            raise ValueError(f"{where} 为 member 时不接受 peers allowlist")
        url = item.get("authority_url")
        authority_id = item.get("authority_core_id")
        public_text = item.get("authority_public_key")
        from urllib.parse import urlsplit

        parsed = urlsplit(url) if isinstance(url, str) else None
        if (parsed is None or parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise ValueError(f"{where} 的 authority_url 必须是 HTTPS URL")
        derived = decode_public_key(public_text, f"{where}.authority_public_key")
        if not isinstance(authority_id, str) or not _RESOURCE_CORE_ID.fullmatch(authority_id) or derived != authority_id:
            raise ValueError(f"{where} 的 authority_core_id 与 authority_public_key 不匹配")
        out[rid] = ModelResourceLease(
            rid, capacities[rid], role, authority_id, authority_url=url.rstrip("/"),
            authority_public_key=public_text,
        )
    return out


def load_config(data_dir: str | os.PathLike | None = None, *, write_default: bool = True) -> Config:
    root = resolve_data_dir(data_dir)
    path = root / "config.toml"
    secure_data_dir(root)
    from . import config_check

    register_config_keys(config_check)
    default = tomllib.loads(default_toml())
    if path.exists():
        raw = config_check.parse_file(path)
        default["feed"]["include_machine_status"] = DEFAULT_INCLUDE_MACHINE_STATUS
    else:
        fresh = fresh_toml()
        if write_default:
            profile_seed.write_config(path, fresh, new=True)
        raw = tomllib.loads(fresh)
    raw, warns = config_check.validate(env_overrides(raw, default), default)
    g = lambda sec: {**default.get(sec, {}), **raw.get(sec, {})}  # noqa: E731
    relay, agent, search, feed, sched = g("relay"), g("agent"), g("search"), g("feed"), g("schedule")
    if "strategy" in raw.get("search", {}):
        logging.getLogger("pam.config").info("config.toml [search] strategy = %r 已不再生效：联网搜索只有竞速一种策略", raw["search"]["strategy"])
    if "providers" in raw:
        prov_raw = raw["providers"]
    elif "urls" in raw.get("relay", {}):  # 旧配置：[relay] urls + token_file
        prov_raw = [{"name": f"relay{i}", "base_url": u, "token_file": raw["relay"].get("token_file", "~/.yoli/model-relay.token"), "models": ["*"]}
                    for i, u in enumerate(raw["relay"]["urls"])]
    else:
        prov_raw = default["providers"]
    providers = [Provider(name=str(p.get("name") or f"p{i}"), base_url=str(p["base_url"]).rstrip("/"),
                          token_file=Path(p["token_file"]).expanduser() if p.get("token_file") else None,
                          models=[str(m) for m in p.get("models") or ["*"]],
                          upstream={str(k): str(v) for k, v in (p.get("upstream") or {}).items()},  # 别名 -> 引擎里的真实模型名（install_core.sh 探测到的引擎）
                          proxy=check_proxy(str(p.get("proxy") or ""), f"[[providers]] {p.get('name') or i} proxy"),
                          concurrency=p.get("concurrency") or None,
                          resource=ModelResource(p["resource_id"], p["max_inflight"]) if "resource_id" in p else None,
                          **dict(zip(("rpm", "tpm"), config_check.rate_limits(str(p.get("name") or f"p{i}"))))) for i, p in enumerate(prov_raw)]
    llm_sec = raw.get("llm", {})
    egress_proxy = check_proxy(str(llm_sec.get("egress_proxy") or ""), "[llm] egress_proxy")
    if egress_proxy in ("direct", "egress"):
        raise ValueError("[llm] egress_proxy 要写代理地址（如 socks5h://127.0.0.1:18830），不写 = 直连")
    ideas, gw = g("ideas"), g("gateway")
    desktop_runtime = str(raw.get("desktop", {}).get("runtime", "cloud"))
    if desktop_runtime not in ("cloud", "local"):
        raise ValueError("[desktop] runtime 只能是 cloud 或 local")
    insp = raw.get("inspiration", {})
    if insp.get("source", "auto") not in ("auto", "local", "remote"):
        raise ValueError("[inspiration] source 只能是 auto、local 或 remote")
    models_raw = raw.get("models", {})
    models = {k: str(v) for k, v in models_raw.items() if isinstance(v, str)}
    for r in ROLES:  # 配置缺角色：用默认
        if r not in models:
            models[r] = default["models"][r]
    return Config(
        data_dir=root,
        providers=providers,
        resource_leases=_resource_lease_configs(raw.get("resource_lease"), providers),
        connect_timeout_s=float(relay["connect_timeout_s"]),
        read_timeout_s=float(relay["read_timeout_s"]),
        total_timeout_s=float(relay["total_timeout_s"]),
        max_retries=int(relay["max_retries"]),
        egress_proxy=egress_proxy,
        egress_direct=[str(x) for x in (llm_sec.get("egress_direct") or [])],
        first_token_timeout_s=float(relay["first_token_timeout_s"]),
        solo_first_token_timeout_s=float(relay.get("solo_first_token_timeout_s", 30)),
        models=models,
        fallback=list(models_raw.get("fallback", default["models"]["fallback"])),
        role_fallback={k: list(v) for k, v in models_raw.get("role_fallback", default["models"]["role_fallback"]).items()},
        effort={k: str(v) for k, v in models_raw.get("effort", default["models"]["effort"]).items()},
        model_options={k: dict(v) for k, v in raw.get("model_options", default.get("model_options", {})).items()},
        image_limits={k: dict(v) for k, v in (raw.get("image_limits") or {}).items() if isinstance(v, dict)},
        structured_output={k: str(v) for k, v in raw.get("structured_output", default.get("structured_output", {})).items()},
        retry_temperature=float(models_raw.get("retry_temperature", default["models"]["retry_temperature"])),
        max_steps=int(agent["max_steps"]),
        memory_top_k=int(agent["memory_top_k"]),
        approval_timeout_s=float(agent["approval_timeout_s"]),
        tool_timeout_s=float(agent["tool_timeout_s"]),
        exec_timeout_s=float(agent["exec_timeout_s"]),
        browser_limits=g("browser"),
        exec_limits=g("exec"),
        vnc_password=str(raw.get("browser", {}).get("vnc_password", "")),
        browser_via_egress=_check_bool(g("browser")["via_egress"], "[browser] via_egress"),
        min_disk_gb=_min_disk_gb(raw.get("system", {}), warns),
        strip_meta_preamble=_check_bool(agent["strip_meta_preamble"], "[agent] strip_meta_preamble"),
        search_backends=_check_backends(search["backends"]),
        search_script=_search_script(search["script"]),
        search_python=str(search["python"]),
        search_grok_url=_search_url(search.get("grok_url", ""), "PAM_GROK_SEARCH_URL", root),
        search_grok_token_file=str(search.get("grok_token_file", "") or "").strip(),
        search_searxng_url=_search_url(search.get("searxng_url", ""), "PAM_SEARXNG_URL", root),
        search_tavily_token_file=str(search.get("tavily_token_file", "") or "").strip(),
        search_brave_token_file=str(search.get("brave_token_file", "") or "").strip(),
        search_max_results=int(search["max_results"]),
        search_grok_timeout_s=float(search["grok_timeout_s"]),
        search_grok_queue_timeout_s=float(search["grok_queue_timeout_s"]),
        search_bing_timeout_s=float(search["bing_timeout_s"]),
        search_http_timeout_s=float(search.get("http_timeout_s", 12)),
        search_prefer_wait_s=float(search["prefer_wait_s"]),
        search_min_good=int(search["min_good"]),
        search_cooldown_s=float(search["cooldown_s"]),
        search_cooldown_max_s=float(search["cooldown_max_s"]),
        search_rate_limit_cooldown_s=float(search["rate_limit_cooldown_s"]),
        feed_max_units=int(feed["max_units"]),
        aha_radar_url=str(feed["aha_radar_url"]),
        include_machine_status=_check_bool(feed["include_machine_status"], "[feed] include_machine_status"),
        ideas_max=int(ideas["max_ideas"]),
        ideas_web_discovery=_check_bool(ideas["web_discovery"], "[ideas] web_discovery"),
        ideas_schedule=str(sched["ideas"]),
        memory_schedule=str(sched["memory"]),
        proactive_schedule=str(sched["proactive"]),
        heartbeat_schedule=str(sched["heartbeat"]),
        relationships_schedule=str(sched["relationships"]),
        alignment_schedule=str(sched["alignment"]),
        studying_schedule=str(sched["studying"]),
        skill_audit_schedule=str(sched["skill_audit"]),
        diary_schedule=str(sched["diary"]),
        memory_portrait_schedule=str(sched.get("memory_portrait", "daily@03:30")),
        tick_s=float(sched["tick_s"]),
        timezone=str(sched["timezone"]),
        gw_hosts=[str(h) for h in gw["hosts"]],
        gw_port=int(gw["port"]),
        lan_auto=_check_bool(gw.get("lan_auto", False), "[gateway] lan_auto"),
        core_id=str(gw["core_id"]),
        core_role=_standalone_role(str(gw["role"])),
        public_url=str(gw["public_url"]),
        public_url_kind=str(gw.get("public_url_kind", "")),
        internet_url=_merge_urls(gw.get("internet_url", ""), gw.get("cn_url", "")),
        cn_url=_merge_urls(gw.get("cn_url", "")),
        internet_port=int(gw.get("internet_port", 18811)),
        relay_url=str(gw.get("relay_url", "")).rstrip("/"),
        relay_token_file=str(gw.get("relay_token_file", "")),
        relay_auto=_check_bool(raw.get("gateway", {}).get("relay_auto", True), "[gateway] relay_auto"),  # 缺键 = 旧行为 true；新装由模板 / 种子写明
        engine_autosetup=_check_bool(raw.get("engines", {}).get("autosetup", True), "[engines] autosetup"),
        source_default_read=_check_bool(raw.get("sources", {}).get("default_read", True), "[sources] default_read"),
        source_default_sync=_check_bool(raw.get("sources", {}).get("default_sync", True), "[sources] default_sync"),
        media_text_default=_check_bool(raw.get("sources", {}).get("media_text_default", True), "[sources] media_text_default"),
        exec_ask_all=_check_bool(raw.get("permissions", {}).get("exec_ask_all", EXEC_ASK_ALL_DEFAULT), "[permissions] exec_ask_all"),
        # 缺这一段 / 缺这一个键 = workspace（P16 的默认档）；写错值直接报配置错误，别静默落到某一档权限上
        execution_mode=_check_choice(raw.get("permissions", {}).get(EXECUTION_MODE_KEY, EXECUTION_MODE_DEFAULT), EXECUTION_MODES,
                                     f"[permissions] {EXECUTION_MODE_KEY}"),
        share_link_ask=_check_bool(raw.get("permissions", {}).get("share_link_ask", False), "[permissions] share_link_ask"),
        voice_model_ask=_check_bool(raw.get("permissions", {}).get("voice_model_ask", False), "[permissions] voice_model_ask"),
        calendar_write_ask=_check_bool(raw.get("permissions", {}).get("calendar_write_ask", False), "[permissions] calendar_write_ask"),
        skill_install_ask=_check_bool(raw.get("permissions", {}).get("skill_install_ask", False), "[permissions] skill_install_ask"),
        share_link_ttl_days=float(raw.get("permissions", {}).get("share_link_ttl_days", 0) or 0),
        images_cloud_default=_check_choice(raw.get("permissions", {}).get("images_cloud_default", "allow"), ("ask", "allow"), "[permissions] images_cloud_default"),
        relay_proxy=_relay_proxy(str(gw.get("relay_proxy") or "")),
        web_dir=str(gw["web_dir"]),
        access_ttl_s=float(gw["access_ttl_s"]),
        refresh_ttl_s=float(gw["refresh_ttl_s"]),
        replay_max=int(gw["replay_max"]),
        language=_check_lang(str(g("locale").get("language", "zh"))),
        delta_coalesce_ms=float(g("net")["delta_coalesce_ms"]),
        ws_heartbeat_s=float(g("net")["ws_heartbeat_s"]),
        ws_pong_timeout_s=float(g("net").get("ws_pong_timeout_s", 0)),
        ws_sleep_max_s=float(g("net").get("ws_sleep_max_s", 1800)),
        probe_ttl_s=float(g("net")["probe_ttl_s"]),
        probe_timeout_s=float(g("net")["probe_timeout_s"]),
        loop_lag_warn_ms=float(g("net").get("loop_lag_warn_ms", 300)),
        loop_stall_stack_ms=float(g("net").get("loop_stall_stack_ms", 500)),
        auto_login=_check_bool(raw.get("auth", {}).get("auto_login", True), "[auth] auto_login"),  # 缺键 = 旧行为 true（升级用户不变）；新装由 config.toml 模板 / 配置档种子写明
        recovery_on_set=_check_bool(g("auth").get("recovery_on_set", True), "[auth] recovery_on_set"),
        global_fail_limit=int(g("auth").get("global_fail_limit", 20) or 20),
        global_fail_window_s=float(g("auth").get("global_fail_window_s", 600) or 600),
        global_fail_lock_s=int(g("auth").get("global_fail_lock_s", 0) or 0),
        modules={str(k): _check_bool(v, f"[modules] {k}") for k, v in raw.get("modules", {}).items() if not isinstance(v, dict)},
        tool_switches={str(k): _check_bool(v, f"[modules.tools] {k}") for k, v in (raw.get("modules", {}).get("tools") or {}).items()},
        desktop_runtime=desktop_runtime,
        inspiration_source=str(insp.get("source", "auto")),
        inspiration_index_url=str(insp.get("index_url", "")),
        inspiration_token_file=str(insp.get("token_file", "")),
        inspiration_refresh_s=float(insp.get("refresh_s", 300)),
        inspiration_retry_s=float(insp.get("retry_s", 30)),
        inspiration_timeout_s=float(insp.get("timeout_s", 10)),
        apns={str(k): v for k, v in (raw.get("apns") or {}).items() if isinstance(v, str)},
        config_warnings=warns,
    )


DEFAULT_URL_SCHEME = "familiar"


@functools.lru_cache(maxsize=1)
def url_scheme() -> str:
    """本 Core 所属变体的深链 scheme（加入 / 分享链接用）：随包的 core/BUILD_INFO.json 的 url_scheme，
    由构建脚本按配置档（profiles/）写入（治理版 familiar-gov）；没有该字段、没有文件、值不合法一律 familiar——正式版 / 开发 / 旧包行为不变。"""
    try:
        v = json.loads((respath.core_dir() / "BUILD_INFO.json").read_text(encoding="utf-8")).get("url_scheme")
    except (OSError, ValueError, AttributeError):
        return DEFAULT_URL_SCHEME
    return v if isinstance(v, str) and re.fullmatch(r"[a-z][a-z0-9+.-]{1,31}", v) else DEFAULT_URL_SCHEME


def profile_id() -> str:
    """本 Core 所属配置档（open / official-cn / official-global / internal）：随包 core/BUILD_INFO.json 的 profile_id，没有 = 空串（开发树）。"""
    return profile_seed.profile_id()


@functools.lru_cache(maxsize=1)
def core_version() -> dict:
    """服务版本 {version, sha}：deploy_core.sh 随包写的 core/BUILD_INFO.json；本地开发没有就用仓库 VERSION + git HEAD。
    进程内第一次算好就不变。/v1/health、core.status、导出包 manifest、问题报告都用这一处。"""
    root = respath.core_dir()  # core/
    v: dict = {}
    try:
        v = json.loads((root / "BUILD_INFO.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        try:
            v = {"version": (root.parent / "VERSION").read_text(encoding="utf-8").strip()}
            v["sha"] = subproc.run_sync(["git", "-C", str(root), "rev-parse", "--short=8", "HEAD"], timeout=3, text=True).stdout.strip()
        except (OSError, subproc.SubprocessError):
            pass
    return {"version": str(v.get("version", "")), "sha": str(v.get("sha", ""))}
