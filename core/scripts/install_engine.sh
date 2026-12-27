#!/usr/bin/env bash
# 本机自动装推理引擎（user journey 3.27，情况 C：有机器、没装引擎）。装 Strata（Qwen3.8-Flash-Next 系列的 MoE 引擎），按平台走：
#   Linux x86_64（NVIDIA CUDA / AMD HIP）、Linux ARM64（DGX Spark，GB10）：装 Terminal → strata install 拉引擎 / 依赖 / 权重（只装不启动）→ systemd user 单元跑 strata serve
#   macOS arm64（Metal，macOS 15+）：装 Terminal → strata launch 拉 Metal 引擎和权重并后台起服务（上游的 Mac 路径）→ launchd 登录项（strata launch --preset）
#   Intel Arc（Linux，SYCL）：上游不替你下权重，只认已有的 GGUF 文件夹 → 这里只出 ok=false 和原因，不装；Intel Mac、Windows ARM 不支持，同样 ok=false
#   Windows x64 不走本脚本：core/src/pam/model/engine_win.py（同一套 plan 字段和 STEP 协议，PowerShell + HKCU Run 键）
# 步骤（Linux）：
#   1. 读显卡 / 显存（nvidia-smi、/sys/class/drm）、内存、磁盘，按 Strata 官方 setup 的推荐规则（内存 + 显存分档，见 PLAN 表；Mac 照 mac_fit.py 的统一内存规则）选一个模型
#   2. 装 Strata Terminal（官方一行安装脚本，装进 ~/.local/share/strata，不要 root）→ 下载引擎、依赖和权重
#   3. 写启动项：Linux 是 systemd user 单元 ${UNIT}（日志写文件、Restart=always、开 batch MTP）+ loginctl enable-linger；没有 systemd 退到 strata runtime start
#   4. 等 http://127.0.0.1:${PORT}/v1/models 有响应（首次加载 Strata 自己说 1–3 分钟，最多等 ENGINE_WAIT_S）
# 用法：bash install_engine.sh [--dry-run] [--plan] [--port 18099] [--model <PLAN 里的 id>] [--yes] [--allow-untested]
#   --dry-run  只打印每一步要做什么（含选中的模型、预计下载量和时间），什么都不改；没有 GPU 也能跑
#   --plan     只输出一行 JSON（proto/CONTRACT.md「装推理引擎」）：选中的模型、下载量、预计分钟数和一句给人看的 text（App 原样显示，不自己算）
#   --yes      真装时不再二次确认（App 代用户 ssh 执行、Core 在本机后台执行时传）
#   --allow-untested  Mac 内存 16–31 GB：Strata 官方没实测过，默认不装；带这个开关才装
# 进度：stdout 每步一行 STEP:start:<id> / STEP:done:<id> / STEP:fail:<id>:<说明>，id：detect plan terminal model unit wait（同 install_core.sh 的约定）；
#   失败时 STEP:fail 前多一行 FAILURE:<JSON>{step, class, next}：class 是 network / disk / permission / gpu_unsupported / os_version / memory / memory_untested / manual_model / startup / unknown，
#   next 是「接下来怎么办」的一句话；老客户端不认 FAILURE 行也没关系，STEP:fail 的说明里已带原因。
# PROGRESS 契约（另一侧是 core/src/pam/model/engine_win.py 的 Installer.progress：同一份契约的两个实现，字段名与取值口径必须一字不差，
#   test_engine_win.py 和 core/tests/test_install_engine_progress.py 各断言一次）：
#   PROGRESS:<JSON>{stage, step_index, step_total, done_gb, total_gb, mbps, eta_min, percent, text}
#   stage：detect / plan / download（terminal 段：装 Terminal、拉引擎包）/ model（拉权重）/ unit / wait / done；
#   step_index / step_total：这一步在六步里的第几步（1 起算，和 STEP 的 id 一一对应：detect 1 … wait 6）；
#   不知道的字段就不写这个键（不拿 0 假装有值），text 是一句拼好的中文，客户端原样显示、不自己算。
#   terminal 段每 ENGINE_DL_PROGRESS_S（默认 1）秒一行（同一秒内不重复刷；done_gb 和速度都没变就每 60 秒才补一行心跳，
#     不再每秒写一行 0.0 GB / 0.0 MB/s 把日志刷成 94 KB），只有 done_gb / mbps：
#     这一段拿不到总量（Terminal 包多大是上游的事），所以不写 total_gb / eta_min / percent；
#   model 段每 ENGINE_PROGRESS_S（默认 4，3–5 秒一次）一行，带 total_gb（plan 的估算）、percent、eta_min；
#   两段的「已下多少」都走 watch_kb：Strata 数据目录 / 状态目录、HF_HOME、Hugging Face / ModelScope / Strata 三处默认缓存，
#     存在才算、同一个目录和嵌在别的目录里的子目录都不重复算（du 一个父目录已经把子目录算进去了）。
#   strata 自己的输出（含 Terminal 安装脚本的输出）写进 ${STATE_DIR}/logs/install.log，失败时取最后一条报错进 STEP:fail。
# 卸载标记：装完（以及装 Terminal 之后就先写一份）在 ${DATA_DIR}/familiar-install.json 记下「这是 Familiar 装的」：是不是 Familiar 全新装的 Terminal、启动项种类和名字、端口、profile。
#   npx @yoliyoli/familiar uninstall 只按这份标记清启动项、以及（仅当 Terminal 是 Familiar 全新装的）Strata 目录和权重；用户原来就有的 Strata 和模型不动。
# 环境变量：STRATA_FEED（装 Terminal 的发布目录，默认官方 GitHub Releases；不做镜像）、ENGINE_UNIT（默认 strata.service）、ENGINE_PORT、ENGINE_WAIT_S（默认 1800）、
#   ENGINE_PARALLEL（Linux 默认 4；Mac 内存 < 64 GB 默认 2，否则 4）、ENGINE_CONTEXT（Linux 默认 131072：Core 长对话要约 8 万 token，Strata 按显存默认的 32K / 64K 不够；
#   Mac 上游只测到 32K，内存 < 64 GB 默认 32768，否则 65536）、
#   ENGINE_SOURCE（auto / huggingface / modelscope；auto 先试 huggingface.co，连不上用 ModelScope）、
#   ENGINE_DL_MBPS（估算用的下载速度，默认 16.7 MB/s ≈ 每分钟 1 GB，用户实测的量级）、ENGINE_PREP_MIN（装依赖、准备模型、首次加载，默认 8 分钟）
# 测试钩子（只给 e2e/own_machine/test_install_engine.sh 用；设了 ENGINE_NVIDIA_SMI_OUT 或 ENGINE_UNAME_S 就进入「钩子模式」：不碰真显卡 / 真 sysfs，不探 127.0.0.1:端口）：
#   ENGINE_NVIDIA_SMI_OUT（替代 nvidia-smi 输出；GB10 的显存列可以是 [N/A]）、ENGINE_NVIDIA_SMI_USAGE_OUT（替代显存占用查询输出，每行「used_mb, free_mb」；不设时在非钩子模式调 nvidia-smi 查真实占用）、ENGINE_AMD_OUT / ENGINE_INTEL_OUT（替代 AMD / Intel 显卡扫描，每行「名称, 显存MB」）、
#   ENGINE_DRM_DIR（替代 /sys/class/drm，测 sysfs 扫描）、ENGINE_UNAME_S / ENGINE_UNAME_M（Linux / Darwin、x86_64 / arm64 / aarch64；钩子模式默认 Linux x86_64）、
#   ENGINE_MACOS_VER（sw_vers）、ENGINE_CHIP（Mac 芯片名）、ENGINE_MEM_GB（替代内存 GB）、ENGINE_DF_KB（替代可用磁盘 KB）、
#   ENGINE_FAKE_INSTALL=1（跳过真下载，用 PATH 里假的 strata）、ENGINE_NO_SYSTEMD=1（当作没有 systemd，走 strata runtime start）、
#   ENGINE_PROGRESS_S（model 段进度行间隔，默认 4）、ENGINE_DL_PROGRESS_S（terminal 段进度行间隔，默认 1）、
#   ENGINE_STALL_S（连续多少秒一个字节都没长就判卡死快失败；terminal 段默认 120、model 段默认 300）、
#   --watch-json（只打印 watch_kb 会统计哪些目录、合计多少 KB，去重后的结果；tests/test_install_engine_progress.py 用它验多目录不重复计数）
# 不做的事：不选多卡拆分（Strata 自己按 --yes 的推荐来）、不碰已经在跑的引擎（检测到 ${PORT} 已有 /v1/models 就直接 done）、不动 ~/.pam、不装小模型（装不了就说装不了，走云 API / 朋友共享）。
set -euo pipefail

PORT="${ENGINE_PORT:-18099}"
UNIT="${ENGINE_UNIT:-strata.service}"
WAIT_S="${ENGINE_WAIT_S:-1800}"
SOURCE="${ENGINE_SOURCE:-auto}"
DL_MBPS="${ENGINE_DL_MBPS:-16.7}"
PREP_MIN="${ENGINE_PREP_MIN:-8}"
# 落盘统计的间隔：model 段（权重）3–5 秒一次 —— 每 10 秒一次的时候前端那几分钟看不到任何变化；
# terminal 段（Terminal 包）1 秒一次、但同一秒内不重复刷（下载只有几十 MB，快了就一行都来不及出）
PROGRESS_S="${ENGINE_PROGRESS_S:-4}"
DL_PROGRESS_S="${ENGINE_DL_PROGRESS_S:-1}"
FEED="${STRATA_FEED:-https://github.com/Niko1221/Strata/releases/latest/download}"
DATA_DIR="${STRATA_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/strata}"
BIN_DIR="${STRATA_BIN_DIR:-$HOME/.local/bin}"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/strata"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/strata"
LOG="$STATE_DIR/logs/install.log"   # strata 和 Terminal 安装脚本自己的输出（stdout 只留 STEP / PROGRESS / FAILURE 协议行）
UNIT_DIR="$HOME/.config/systemd/user"
MAC_LABEL="uk.yoliyoli.pam-engine"
MAC_PLIST="$HOME/Library/LaunchAgents/${MAC_LABEL}.plist"
# 写 launchd plist 的唯一 bash 原语（FIX-MAC-AGENT）：写之前校验路径、原子写、只动自家 label。
# 本机核那份 plist 的真源在 macos/scripts/install_core.py；这里不许再手拼 XML 直接往 LaunchAgents 里写
# （一份指向不存在程序的 plist 就是一台永远起不来的机器）。打包时随 core/scripts/ 一起拷（package_core.sh）。
LAUNCHD_LIB=""
for _cand in "$(cd "$(dirname "$0")" && pwd)/lib/launchd_agent.sh" \
             "$(cd "$(dirname "$0")" && pwd)/Core/core/scripts/lib/launchd_agent.sh" \
             "$(cd "$(dirname "$0")" && pwd)/../core/scripts/lib/launchd_agent.sh"; do
  if [ -f "$_cand" ]; then LAUNCHD_LIB="$_cand"; break; fi
done
[ -z "$LAUNCHD_LIB" ] || . "$LAUNCHD_LIB"
unset _cand
PRESET="familiar-engine"
MARKER="$DATA_DIR/familiar-install.json"

DRY_RUN=0; PLAN_ONLY=0; YES=0; WATCH_JSON=0; WANT_MODEL=""; ALLOW_UNTESTED="${ENGINE_ALLOW_UNTESTED:-0}"

# ---- 模型表：照 Strata setup.py 的 MODELS（download_gb / ram_gb / arena_gb）与推荐规则（MEMORY_TIERS、tools/strata_mcp.py recommend）----
# 列：id | --family | --model | 显示名 | 模型下载 GB | 要的内存 GB（mem_total=1 时是内存 + 显存合计）| 专家常驻 GB（arena）| mem_total
# Strata 升级改了档位或大小，只改这张表和 plan_pick / mac_pick；App 端只读 --plan 的输出。
PLAN_TABLE='
qwen-iq3s|qwen|IQ3_S|Qwen3.8-Flash-Next IQ3_S|83.6|62|50.3|0
qwen-iq3xxs|qwen|IQ3_XXS|Qwen3.8-Flash-Next IQ3_XXS|75.8|60|42.9|0
swift-iq2xs|swift|IQ2_XS|Swift 1.5 IQ2_XS（Qwen3.8-Flash-Next 微调，思考更短）|68.0|48|35.5|0
qwen-q2|qwen|Q2_0|Qwen3.8-Flash-Next Q2_0|66.4|48|34.0|0
coder-iq1m|coder|IQ1_M|Qwen3.8-Flash-Next Coder IQ1_M（一半专家，偏代码和工具）|58.4|32|23.4|0
gyro-m|gyro|Gyro-M|Qwen3.8-Flash-Next Gyro-M|92.0|35|32.1|1
gyro-s|gyro|Gyro-S|Qwen3.8-Flash-Next Gyro-S（最省内存）|58.5|27.6|25.8|1
'
# 模型之外还要下的（Linux）：MTP 草稿层约 5.2 GB、读图编码器 0.9 GB、引擎 0.9 GB、Python 依赖和 CUDA 库约 3 GB（最后一项没实测）
EXTRA_DL_GB=10
# 磁盘余量照 Strata setup：MTP 5.2 + 读图 1 + 工作余量 8；内存不够时 Strata 走 low-RAM 模式，再把专家（arena）拷一份到硬盘
DISK_MARGIN_GB=15
# Mac：Metal 引擎约 5.5 MB（可忽略）、读图编码器 0.9 GB、DFlash2 草稿 1.2 GB（IQ3_S 没有）；Terminal 的 strata launch --plan 实测给出的分项。磁盘余量：Strata 的 Mac 重打包工作区 6 GB + 2
MAC_PICTURE_GB=0.9
MAC_DRAFT_GB=1.2
MAC_DISK_MARGIN_GB=8
# Mac 上游规则（strata_control/mac_fit.py）：shard1_gb 是 GPU 要映射的那份；加 OVERHEAD 8 GB 后和 Metal 能常驻的内存比，放不下就从固态硬盘流式读专家（引擎自己决定）
MAC_OVERHEAD_GB=8
MAC_MIN_RAM_GB=16      # 低于它上游自己说放不下
MAC_TESTED_RAM_GB=32   # 上游文档只在 32 GB 及以上的 Mac 上实测过
plan_ids() { printf '%s\n' "$PLAN_TABLE" | awk -F'|' 'NF>1{printf "%s%s", (n++?" / ":""), $1}'; }
plan_row() {  # id → 整行
  printf '%s\n' "$PLAN_TABLE" | awk -F'|' -v id="$1" 'NF>1 && $1==id{print; exit}'
}
plan_pick() {  # 内存 GB、最大单卡显存 GB → id；都放不下输出空。同 Strata recommend()：先按内存 + 显存 - 5 分档，再按内存，最后 Gyro
  awk -v r="$1" -v v="$2" 'BEGIN{
    t = r + v - 5; low = r - 6 + (v - 6 > 0 ? v - 6 : 0)
    if (t >= 62) id = "qwen-iq3s"; else if (t >= 46) id = "qwen-iq3xxs"; else if (t >= 38) id = "swift-iq2xs"
    else if (r >= 60) id = "qwen-iq3xxs"; else if (r >= 44) id = "qwen-q2"; else if (r >= 28) id = "coder-iq1m"
    else if (low >= 23.4) id = "coder-iq1m"; else if (r + v >= 39) id = "gyro-m"; else if (r + v >= 31.6) id = "gyro-s"
    print id }'
}
mac_budget() {  # 统一内存 GB → Metal 能常驻的 GB（mac_fit.gpu_budget_gb）
  awk -v r="$1" 'BEGIN{ g = 1.073741824; ws = r * 0.75 * g; if (r >= 64) { m = r * g * 0.7; ws = (ws < m ? ws : m) } printf "%.1f", ws }'
}
mac_shard1() {  # id → GPU 要映射的 GB（mac_fit.MAC_MODELS）
  case "$1" in qwen-q2) echo 37.6 ;; qwen-iq3xxs) echo 47.0 ;; qwen-iq3s) echo 54.8 ;; *) echo 0 ;; esac
}
mac_streams() {  # id、内存 GB → 1 = 放不下，专家从固态硬盘流式读
  awk -v s="$(mac_shard1 "$1")" -v b="$(mac_budget "$2")" -v o="$MAC_OVERHEAD_GB" 'BEGIN{print (s + o > b ? 1 : 0)}'
}
mac_pick() {  # 统一内存 GB → id（mac_fit.recommend_model：IQ3_S 常驻就它，否则 IQ3_XXS、Q2_0，都放不下 Q2_0 流式）
  local m
  for m in qwen-iq3s qwen-iq3xxs; do
    if [ "$(mac_streams "$m" "$1")" = 0 ]; then echo "$m"; return; fi
  done
  echo qwen-q2
}

usage() {
  cat <<EOF
用法：install_engine.sh [--dry-run] [--plan] [--port N] [--model ID] [--yes] [--allow-untested]
  --dry-run   只打印步骤，不改机器
  --plan      只输出一行 JSON（选中的模型、预计下载量和时间）
  --watch-json 只输出一行 JSON：进度统计会算哪些目录、合计多少 KB（调试 / 测试用）
  --port N    引擎端口（默认 ${PORT}）
  --model ID  指定模型（默认按内存 + 显存选）：$(plan_ids)
  --yes       不二次确认
  --allow-untested  Mac 内存 16–31 GB 也装（Strata 官方没在这么小的 Mac 上实测过）
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --plan) PLAN_ONLY=1; shift ;;
    --watch-json) WATCH_JSON=1; shift ;;
    --yes) YES=1; shift ;;
    --allow-untested) ALLOW_UNTESTED=1; shift ;;
    --port) PORT="${2:-}"; shift 2 ;;
    --port=*) PORT="${1#--port=}"; shift ;;
    --model) WANT_MODEL="${2:-}"; shift 2 ;;
    --model=*) WANT_MODEL="${1#--model=}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数：$1" >&2; usage >&2; exit 2 ;;
  esac
done
[[ "$PORT" =~ ^[0-9]+$ ]] && [ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || { echo "端口不对：$PORT" >&2; exit 2; }

# ---- 失败分类：strata / curl 的报错文本 → class；class → 「接下来怎么办」。Windows 版（engine_win.py）用同一套词表，test_engine_win.py 守着两边一致 ----
classify() {
  local t; t="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  case "$t" in
    *"no space left"*|*"not enough free disk"*|*"not enough disk"*|*"disk full"*|*"磁盘"*) echo disk ;;
    *"permission denied"*|*"eacces"*|*"operation not permitted"*|*"read-only file system"*|*"权限"*) echo permission ;;
    *"could not resolve"*|*"name or service not known"*|*"timed out"*|*"timeout"*|*"connection refused"*|*"connection reset"*|*"network is unreachable"*|*"ssl error"*|*"ssl:"*|*"sslerror"*|*"certificate"*|*"curl: ("*|*"failed to connect"*|*"temporary failure"*|*"http error"*|*"http 403"*|*"http 429"*|*"403 forbidden"*|*"429 too many"*|*"rate limit"*|*"download failed"*|*"urlopen"*|*"connectionerror"*|*"proxy"*) echo network ;;
    *"needs macos"*|*"macos 15"*|*"or newer"*|*"windows 10"*|*"glibc"*|*"os version"*|*"too old"*) echo os_version ;;
    *"intel cpu"*|*"apple silicon"*|*"no supported gpu"*|*"no nvidia"*|*"no cuda"*|*"unsupported gpu"*|*"compute capability"*|*"not supported"*|*"no gpu"*|*"driver"*) echo gpu_unsupported ;;
    *"out of memory"*|*"not enough memory"*|*"oom-kill"*|*"oom kill"*|*"cannot allocate"*) echo memory ;;
    *) echo unknown ;;
  esac
}
next_for() {  # class → 下一步（不含时间估计）
  case "$1" in
    network) echo "检查这台机器能不能访问 github.com（Strata 的安装包只从 GitHub 下）和 huggingface.co / modelscope.cn；通了再点重试，会接着已下好的部分继续" ;;
    disk) echo "清出磁盘空间后重试（安装位置 ${DATA_DIR} 所在的盘要留足计划里写的容量）；也可以把 STRATA_DATA_DIR 指到更大的盘" ;;
    permission) echo "安装只写你自己的用户目录（~/.local、~/.config，Mac 还有 ~/Library）；检查这些目录的所有者和写权限，不要用 sudo 重试" ;;
    gpu_unsupported) echo "改用云 API 的模型来源，或让朋友共享的机器给你算力链接" ;;
    os_version) echo "升级系统后重试（Mac 要 macOS 15 或更新：系统设置 → 通用 → 软件更新）" ;;
    memory) echo "换个小一点的模型，或改用云 API 的模型来源；也可以让朋友共享的机器给你算力链接" ;;
    memory_untested) echo "官方没在这么小的内存上实测过，装了可能很慢甚至起不来。想自己试可以点「仍然安装」（命令行：install_engine.sh --allow-untested）；日常用建议走云 API 或朋友共享的算力链接" ;;
    manual_model) echo "Intel Arc 要先自己准备好 GGUF 权重文件夹，再在终端运行 strata launch --model-path <文件夹>；不想折腾就走云 API 或朋友共享的算力链接" ;;
    startup) echo "看 ${STATE_DIR}/logs/serve.log 找引擎为什么没起来；常见是显存或内存被别的程序占着，关掉再重试" ;;
    *) echo "完整日志在 ${STATE_DIR}/logs/install.log；到这台机器上手动运行 strata install（Mac 是 strata launch）看具体报错" ;;
  esac
}

STEP_CUR=""
say() { [ "$PLAN_ONLY" = 1 ] || echo "$@"; }
json_str() { local s="$1"; s="${s//\\/\\\\}"; s="${s//\"/\\\"}"; s="${s//$'\n'/ }"; printf '"%s"' "$s"; }
die_c() {  # class 说明
  local cls="$1"; shift
  echo "FAILURE:{\"step\":$(json_str "${STEP_CUR:-detect}"),\"class\":$(json_str "$cls"),\"next\":$(json_str "$(next_for "$cls")")}"
  echo "STEP:fail:${STEP_CUR:-detect}:$*"; echo "错误：$*" >&2; exit 1
}
die() { die_c "$(classify "$*")" "$*"; }
# terminal 段专用：curl 被 RST / 超时 / 握手失败时，把「哪里被挡、接下来怎么办」写成人话（P11 的第一段就是这里卡 7 分钟）
die_net_curl() {  # 说明
  local msg="$*" low why
  low="$(printf '%s' "$msg" | tr '[:upper:]' '[:lower:]')"
  case "$low" in
    *"curl: (56)"*|*"curl: (28)"*|*"curl: (7)"*|*"curl: (35)"*|*"recv failure"*|*"connection reset"*|*"connection was reset"*|*"gnutls"*|*"openssl ssl"*|*"ssl connect"*|*"timed out"*|*"timeout"*)
      case "$FEED" in
        *github*) why="访问 GitHub Releases（objects.githubusercontent.com）被网络重置，请检查这台机器的代理，或把 STRATA_FEED 配成国内镜像后点重试" ;;
        *) why="连不上下载源 ${FEED}（连接被重置或超时），检查这台机器的网络 / 代理，或换一个 STRATA_FEED 镜像后点重试" ;;
      esac
      echo "FAILURE:{\"step\":$(json_str "${STEP_CUR:-terminal}"),\"class\":\"network\",\"next\":$(json_str "$why")}"
      echo "STEP:fail:${STEP_CUR:-terminal}:${msg}。${why}"
      echo "错误：${msg}（${why}）" >&2
      exit 1 ;;
  esac
  die_c "$(classify "$msg")" "$msg"
}
warn() { say "  警告：$*"; }
run() { if [ "$DRY_RUN" = 1 ]; then say "  [dry-run] $*"; else "$@"; fi; }
step() { STEP_CUR="$1"; say "STEP:start:$1"; say "==> [$1] $2"; }
done_() { say "STEP:done:$1"; }
calc() { awk "BEGIN{print ($*)}"; }
ceil() { awk -v x="$1" 'BEGIN{n=int(x); print (x>n ? n+1 : n)}'; }

# ---- PROGRESS 行：字段契约见文件头「PROGRESS 契约」（和 engine_win.py 的 Installer.progress 一字不差）----
# 六步的 id 与序号：detect 1 / plan 2 / terminal 3 / model 4 / unit 5 / wait 6
STEPS_TOTAL=6
step_index() {
  case "$1" in
    detect) echo 1 ;; plan) echo 2 ;; terminal) echo 3 ;; model) echo 4 ;; unit) echo 5 ;; wait) echo 6 ;; *) echo "" ;;
  esac
}
stage_of() {  # 步骤 id → stage：terminal 段下载的是 Terminal 包，对前端就是 download
  case "$1" in terminal) echo download ;; *) echo "$1" ;; esac
}
progress() {  # stage [键 值]...：只写传进来的键（不知道的值不拿 0 顶替）
  local stage="$1" json; shift
  json="{\"stage\":$(json_str "$stage")"
  while [ $# -ge 2 ]; do
    case "$1" in
      text) json="${json},\"text\":$(json_str "$2")" ;;
      done_gb|total_gb|mbps|eta_min|percent|step_index|step_total) json="${json},\"$1\":$2" ;;
      *) : ;;
    esac
    shift 2
  done
  say "PROGRESS:${json}}"
}

# ---- 落盘统计：下载到底落在哪个目录，逐目录 du -sk 相加 ----
# 存在才算（变量没设、目录还没建都跳过，不报错）；同一个目录（HF_HOME 指到 ~/.cache/huggingface 这种，软链解到同一份 inode）
# 和嵌在别的目录里的子目录（du 父目录时已经算过一遍）都只算一次，否则「已下多少」会凭空翻倍。
watch_dirs() {
  local d rp i j n keep
  local cand; cand=()
  for d in "$DATA_DIR" "$STATE_DIR" "${HF_HOME:-}" "$HOME/.cache/huggingface" "$HOME/.cache/modelscope" "$HOME/.cache/strata"; do
    [ -n "$d" ] && [ -d "$d" ] || continue
    rp="$(cd "$d" 2>/dev/null && pwd -P)" || continue    # pwd -P：软链解到真身，同一份 inode 只有一个真路径
    [ -n "$rp" ] || continue
    keep=1
    i=0
    while [ "$i" -lt "${#cand[@]}" ]; do
      [ "${cand[$i]}" = "$rp" ] && keep=0
      i=$((i + 1))
    done
    [ "$keep" = 1 ] && cand+=("$rp")
  done
  i=0
  n="${#cand[@]}"
  while [ "$i" -lt "$n" ]; do
    keep=1
    j=0
    while [ "$j" -lt "$n" ]; do
      if [ "$j" != "$i" ]; then case "${cand[$i]}" in "${cand[$j]}"/*) keep=0 ;; esac; fi
      j=$((j + 1))
    done
    [ "$keep" = 1 ] && printf '%s\n' "${cand[$i]}"
    i=$((i + 1))
  done
}
watch_kb() {  # 上面这些目录的字节合计（KB）；下载中文件被改名之类 du 会报错，那一条当 0，别让统计把安装搞挂
  local dirs kb
  dirs="$(watch_dirs)"
  [ -n "$dirs" ] || { echo 0; return 0; }
  kb="$(printf '%s\n' "$dirs" | while IFS= read -r d; do du -sk "$d" 2>/dev/null || true; done | awk '{s += $1} END{printf "%d", s + 0}')"
  echo "${kb:-0}"
}

# ---- 盯一个后台下载的落盘增长，按 tick 秒刷一行 PROGRESS ----
# $1 pid  $2 stage  $3 间隔秒  $4 总量 GB（空 = 这一段不知道总量：只写 done_gb / mbps）  $5 额外要加的分钟数（装依赖 / 准备模型）
# 返回 1 = 连续 STALL_S 秒一个字节都没长（卡死）：调用方据此快失败，不要干等到 wait_s。
# 卡死阈值：terminal 段默认 120 s（install.sh 才 1 KB，连不上 2 分钟就是真连不上），model 段默认 300 s（HF 校验、排队可能慢）。
watch_dl() {
  local pid="$1" stage="$2" tick="$3" total="${4:-}" extra="${5:-0}"
  local idx base kb now_s last_s="" dt done_gb mbps left eta pct text what stall_s last_kb last_change last_text="" last_emit=0
  local ts; ts=(); local ks; ks=()
  idx="$(step_index "$STEP_CUR")"
  base="$(watch_kb)"; ts=("$(date +%s)"); ks=("$base")
  stall_s="${ENGINE_STALL_S:-}"; [ -n "$stall_s" ] || if [ "$stage" = download ]; then stall_s=120; else stall_s=300; fi
  last_kb="$base"; last_change="$(date +%s)"
  while kill -0 "$pid" 2>/dev/null; do
    sleep "$tick"
    kill -0 "$pid" 2>/dev/null || break
    now_s="$(date +%s)"
    [ "$now_s" = "$last_s" ] && continue                 # 同一秒内不重复刷（间隔设成小数时也不会刷爆日志）
    last_s="$now_s"
    kb="$(watch_kb)"
    # 卡顿判定只看「有没有新字节」：没有新字节又过了 stall_s 秒，就不是慢，是卡死了
    if [ "$kb" = "$last_kb" ]; then
      if [ $(( now_s - last_change )) -ge "$stall_s" ]; then
        progress "$stage" step_index "$idx" step_total "$STEPS_TOTAL" done_gb "$(awk -v k="$kb" -v b="$base" 'BEGIN{x = (k - b) * 1024 / 1e9; printf "%.1f", (x > 0 ? x : 0)}')" \
          text "$(( now_s - last_change )) 秒没有任何字节增长，下载卡住了（不是慢：换网络 / 检查代理或 STRATA_FEED 镜像后再点重试）"
        return 1
      fi
    else
      last_kb="$kb"; last_change="$now_s"
    fi
    ts+=("$now_s"); ks+=("$kb")
    [ "${#ts[@]}" -gt 7 ] && { ts=("${ts[@]:1}"); ks=("${ks[@]:1}"); }   # 速度按最近约 6 个间隔算
    dt=$(( now_s - ts[0] )); [ "$dt" -gt 0 ] || dt=1
    done_gb="$(awk -v k="$kb" -v b="$base" 'BEGIN{x = (k - b) * 1024 / 1e9; printf "%.1f", (x > 0 ? x : 0)}')"
    mbps="$(awk -v k="$kb" -v o="${ks[0]}" -v t="$dt" 'BEGIN{x = (k - o) * 1024 / 1e6 / t; printf "%.1f", (x > 0 ? x : 0)}')"
    if [ -z "$total" ]; then
      what=""; [ "$stage" = download ] && what=" Strata Terminal 和引擎包"
      text="正在下载${what}，已下 ${done_gb} GB，当前 ${mbps} MB/s（这一段上游没给总大小，先不报还要多久）"
      # 同一个 done_gb + 同一个速度不重复刷（原来是每秒一行，94 KB 的 0.0 GB / 0.0 MB/s 垃圾就是这么来的）：
      # 内容没变就只在每 60 秒补一行心跳，证明还活着
      if [ "$text" = "$last_text" ] && [ $(( now_s - last_emit )) -lt 60 ]; then continue; fi
      last_text="$text"; last_emit="$now_s"
      progress "$stage" step_index "$idx" step_total "$STEPS_TOTAL" done_gb "$done_gb" mbps "$mbps" text "$text"
      continue
    fi
    left="$(awk -v a="$total" -v d="$done_gb" 'BEGIN{x = a - d; print (x > 0 ? x : 0)}')"
    pct="$(awk -v d="$done_gb" -v a="$total" 'BEGIN{p = (a > 0 ? d * 100 / a : 0); printf "%d", (p > 100 ? 100 : p)}')"
    if [ "$(calc "$left <= $total * 0.03")" = 1 ]; then
      text="已下 ${done_gb} GB，下载基本完成，正在装依赖和准备模型，还要约 ${extra} 分钟"
      eta="$extra"
    elif [ "$(calc "$mbps < 0.5")" = 1 ]; then
      eta=$(( $(ceil "$(calc "$left * 1000 / $DL_MBPS / 60")") + extra ))
      text="已下 ${done_gb} / $(ceil "$total") GB，这会儿没在下载（在解压或校验），按每分钟 1 GB 算还要约 ${eta} 分钟"
    else
      eta=$(( $(ceil "$(calc "$left * 1000 / $mbps / 60")") + extra ))
      text="已下 ${done_gb} / $(ceil "$total") GB，当前 ${mbps} MB/s，还要约 ${eta} 分钟"
    fi
    if [ "$text" = "$last_text" ] && [ $(( now_s - last_emit )) -lt 60 ]; then continue; fi
    last_text="$text"; last_emit="$now_s"
    progress "$stage" step_index "$idx" step_total "$STEPS_TOTAL" done_gb "$done_gb" total_gb "$total" mbps "$mbps" eta_min "$eta" percent "$pct" text "$text"
  done
  return 0
}

if [ "$WATCH_JSON" = 1 ]; then  # --watch-json：只回答「进度统计会算哪些目录、合计多少」，什么都不改
  _dirs="$(watch_dirs)"; _list=""; _sep=""
  while IFS= read -r _d; do
    [ -n "$_d" ] || continue
    _list="${_list}${_sep}$(json_str "$_d")"; _sep=","
  done <<EOF
$_dirs
EOF
  printf '{"kb":%s,"dirs":[%s]}\n' "$(watch_kb)" "$_list"
  exit 0
fi

# ---- detect：平台 / GPU / 显存 / 内存 / 磁盘 / 已有引擎 ----
step detect "检测系统、显卡、显存、内存、磁盘"
HOOKED=0; [ -n "${ENGINE_NVIDIA_SMI_OUT+x}${ENGINE_UNAME_S+x}" ] && HOOKED=1
OS_NAME="${ENGINE_UNAME_S:-}"; ARCH="${ENGINE_UNAME_M:-}"
if [ -z "$OS_NAME" ]; then if [ "$HOOKED" = 1 ]; then OS_NAME=Linux; else OS_NAME="$(uname -s)"; fi; fi
if [ -z "$ARCH" ]; then if [ "$HOOKED" = 1 ]; then ARCH=x86_64; else ARCH="$(uname -m)"; fi; fi
case "$ARCH" in aarch64|arm64) ARCH=arm64 ;; amd64|x86_64) ARCH=x86_64 ;; esac
IS_MAC=0; [ "$OS_NAME" = Darwin ] && IS_MAC=1
CHIP=""; MACOS_VER=""
if [ "$IS_MAC" = 1 ]; then
  # Rosetta 下的 shell 报 x86_64，真实芯片看 hw.optional.arm64（mac_fit.mac_info 同样的坑）
  if [ "$HOOKED" = 0 ] && [ "$ARCH" = x86_64 ] && [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = 1 ]; then ARCH=arm64; fi
  if [ -n "${ENGINE_CHIP+x}" ]; then CHIP="$ENGINE_CHIP"; else CHIP="$(sysctl -n machdep.cpu.brand_string 2>/dev/null || echo "")"; fi
  if [ -n "${ENGINE_MACOS_VER+x}" ]; then MACOS_VER="$ENGINE_MACOS_VER"; else MACOS_VER="$(sw_vers -productVersion 2>/dev/null || echo "")"; fi
fi
case "$OS_NAME" in Darwin) PLAT_OS=macos ;; Linux) PLAT_OS=linux ;; *) PLAT_OS="$(printf '%s' "$OS_NAME" | tr '[:upper:]' '[:lower:]')" ;; esac
PLATFORM="${PLAT_OS}-${ARCH}"

GPU_NAME=""; VRAM_MB=0; GPU_COUNT=0; VENDOR=""; BACKEND=""; UNIFIED=0; BAD_GPU=""
VRAM_USED_MB=0; VRAM_FREE_MB=0; HAVE_VRAM_USAGE=0
take_gpus() {  # 每行「名称, 显存MB」→ 累加到 GPU_NAME / VRAM_MB / GPU_COUNT；显存不是数字且名称含 GB10（DGX Spark，统一内存）也算一张卡
  local l n m
  while IFS= read -r l; do
    [ -n "${l// /}" ] || continue
    n="${l%,*}"; m="${l##*,}"; n="${n#"${n%%[![:space:]]*}"}"; n="${n%"${n##*[![:space:]]}"}"; m="${m// /}"
    if ! [[ "$m" =~ ^[0-9]+$ ]]; then
      case "$n" in *GB10*) m=0; UNIFIED=1 ;; *) continue ;; esac
    fi
    GPU_COUNT=$((GPU_COUNT + 1))
    if [ "$m" -gt "$VRAM_MB" ] || [ -z "$GPU_NAME" ]; then VRAM_MB="$m"; GPU_NAME="$n"; fi
  done <<< "$1"
}
drm_scan() {  # $1 = PCI 厂商号（1002 AMD / 8086 Intel）→ 每行「名称, 显存MB」
  local base="${ENGINE_DRM_DIR:-/sys/class/drm}" d c v name bytes slot
  for d in "$base"/card[0-9]*/device; do
    [ -r "$d/vendor" ] || continue
    c="$(basename "$(dirname "$d")")"; case "$c" in card*-*) continue ;; esac   # card0-DP-1 这类是接口，不是卡
    v="$(tr -d '[:space:]' < "$d/vendor" 2>/dev/null || true)"; [ "$v" = "0x$1" ] || continue
    name=""; [ -r "$d/product_name" ] && name="$(head -1 "$d/product_name" 2>/dev/null || true)"
    if [ -z "$name" ] && command -v lspci >/dev/null 2>&1 && [ "$HOOKED" = 0 ]; then
      slot="$(basename "$(readlink -f "$d" 2>/dev/null || echo "")")"
      [ -n "$slot" ] && name="$(lspci -s "$slot" 2>/dev/null | head -1 | sed -e 's/^[^ ]* [^:]*: //' -e 's/ (rev .*//' || true)"
    fi
    [ -n "$name" ] || name="GPU $1"
    bytes=0; [ -r "$d/mem_info_vram_total" ] && bytes="$(tr -d '[:space:]' < "$d/mem_info_vram_total" 2>/dev/null || echo 0)"
    [[ "$bytes" =~ ^[0-9]+$ ]] || bytes=0
    echo "${name}, $(( bytes / 1048576 ))"
  done
}
lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
amd_supported() {  # 名称 → 0 = Strata 上游支持的 AMD 卡：RX 6000 / 7000 / 9000、Radeon PRO / AI PRO、Instinct、Strix Halo（Radeon 8060S / Ryzen AI Max）
  lower "$1" | grep -Eq 'rx *[679][0-9]{3}|radeon pro|ai pro|instinct|8060s|ryzen ai max|strix halo|r9700|w7[0-9]{3}'
}
intel_arc() {  # 名称 → 0 = Arc 独显（核显 UHD / Iris 不算）
  lower "$1" | grep -Eq 'arc|battlemage|alchemist|dg2|bmg'
}

if [ "$IS_MAC" = 1 ]; then
  GPU_NAME="$CHIP"; GPU_COUNT=1; VENDOR=apple; BACKEND=metal; UNIFIED=1
else
  smi_out=""
  if [ -n "${ENGINE_NVIDIA_SMI_OUT+x}" ]; then smi_out="$ENGINE_NVIDIA_SMI_OUT"
  elif command -v nvidia-smi >/dev/null 2>&1; then smi_out="$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>/dev/null || true)"; fi
  take_gpus "$smi_out"
  usage_out=""
  if [ -n "${ENGINE_NVIDIA_SMI_USAGE_OUT+x}" ]; then usage_out="$ENGINE_NVIDIA_SMI_USAGE_OUT"
  elif [ -n "${ENGINE_NVIDIA_SMI_OUT+x}" ]; then usage_out=""
  elif command -v nvidia-smi >/dev/null 2>&1; then
    usage_out="$(nvidia-smi --query-gpu=memory.used,memory.free --format=csv,noheader,nounits 2>/dev/null || true)"
  fi
  if [ -n "$usage_out" ]; then
    while IFS=',' read -r usage_u usage_f; do
      usage_u="${usage_u// /}"; usage_f="${usage_f// /}"
      [[ "$usage_u" =~ ^[0-9]+$ ]] || continue
      [[ "$usage_f" =~ ^[0-9]+$ ]] || continue
      VRAM_USED_MB=$((VRAM_USED_MB + usage_u))
      VRAM_FREE_MB=$((VRAM_FREE_MB + usage_f))
      HAVE_VRAM_USAGE=1
    done <<< "$usage_out"
  fi
  if [ "$GPU_COUNT" -gt 0 ]; then VENDOR=nvidia; BACKEND=cuda
  elif [ "$PLAT_OS" = linux ]; then
    if [ -n "${ENGINE_AMD_OUT+x}" ]; then amd_out="$ENGINE_AMD_OUT"; elif [ "$HOOKED" = 1 ] && [ -z "${ENGINE_DRM_DIR+x}" ]; then amd_out=""; else amd_out="$(drm_scan 1002 || true)"; fi
    ok_lines=""
    while IFS= read -r l; do
      [ -n "${l// /}" ] || continue
      # 不支持的 AMD 卡（RX 580、Radeon 780M 这类核显）记真名：plan 的 gpu 字段和 reason 都要点名（取第一张，别被后面那张覆盖掉）
      if amd_supported "${l%,*}"; then ok_lines="${ok_lines}${l}"$'\n'; else BAD_GPU="${BAD_GPU:-${l%,*}}"; fi
    done <<< "$amd_out"
    take_gpus "$ok_lines"
    if [ "$GPU_COUNT" -gt 0 ]; then VENDOR=amd; BACKEND=hip
    else
      if [ -n "${ENGINE_INTEL_OUT+x}" ]; then intel_out="$ENGINE_INTEL_OUT"; elif [ "$HOOKED" = 1 ] && [ -z "${ENGINE_DRM_DIR+x}" ]; then intel_out=""; else intel_out="$(drm_scan 8086 || true)"; fi
      ok_lines=""
      while IFS= read -r l; do
        [ -n "${l// /}" ] || continue
        # Intel 核显（UHD / Iris）不是 Arc：Strata 在 Linux 上只支持 Arc，plan 里照样报出真名
        if intel_arc "${l%,*}"; then ok_lines="${ok_lines}${l}"$'\n'; else BAD_GPU="${BAD_GPU:-${l%,*}}"; fi
      done <<< "$intel_out"
      take_gpus "$ok_lines"
      if [ "$GPU_COUNT" -gt 0 ]; then VENDOR=intel; BACKEND=sycl; fi
    fi
  fi
fi
VRAM_GB=$(( (VRAM_MB + 512) / 1024 ))
VRAM_USED_GB=""; VRAM_FREE_GB=""; VRAM_BUSY=false; VRAM_WARNING=""
if [ "$HAVE_VRAM_USAGE" = 1 ]; then
  VRAM_USED_GB="$(awk -v mb="$VRAM_USED_MB" 'BEGIN{printf "%.1f", mb / 1024}')"
  VRAM_FREE_GB="$(awk -v mb="$VRAM_FREE_MB" 'BEGIN{printf "%.1f", mb / 1024}')"
fi
if [ -n "${ENGINE_MEM_GB+x}" ]; then MEM_GB="$ENGINE_MEM_GB"
elif [ "$IS_MAC" = 1 ]; then MEM_GB="$(sysctl -n hw.memsize 2>/dev/null | awk '{printf "%d", $1/1073741824 + 0.5}' || true)"
else MEM_GB="$(awk '/^MemTotal:/{printf "%d", $2/1048576 + 0.5}' /proc/meminfo 2>/dev/null || true)"; fi
[[ "$MEM_GB" =~ ^[0-9]+$ ]] || MEM_GB=0
if [ -n "${ENGINE_DF_KB+x}" ]; then disk_kb="$ENGINE_DF_KB"
else disk_kb="$(df -Pk "$HOME" 2>/dev/null | awk 'NR==2{print $4}' || true)"; fi
[[ "$disk_kb" =~ ^[0-9]+$ ]] || disk_kb=0
DISK_GB=$(( disk_kb / 1048576 ))
if [ "$IS_MAC" = 1 ]; then
  say "  系统：${PLATFORM}，macOS ${MACOS_VER:-?}，芯片 ${CHIP:-?}；统一内存：${MEM_GB} GB；可用磁盘：${DISK_GB} GB"
else
  vram_txt=""; [ "$VRAM_GB" -gt 0 ] && vram_txt=" ${VRAM_GB} GB"
  [ "$UNIFIED" = 1 ] && vram_txt="${vram_txt}（统一内存）"
  bad_txt=""; [ "$GPU_COUNT" = 0 ] && [ -n "$BAD_GPU" ] && bad_txt="（检测到 ${BAD_GPU}，不在 Strata 支持的清单里）"
  say "  系统：${PLATFORM}；显卡：${GPU_COUNT} 张${GPU_NAME:+，最大 ${GPU_NAME}${vram_txt}}${VENDOR:+（${VENDOR}）}${bad_txt}；内存：${MEM_GB} GB；可用磁盘：${DISK_GB} GB"
fi
ALREADY=0
if [ "$DRY_RUN" = 0 ] && [ "$HOOKED" = 0 ] && command -v curl >/dev/null 2>&1 \
   && curl -fsS --noproxy '*' --max-time 3 "http://127.0.0.1:${PORT}/v1/models" >/dev/null 2>&1; then ALREADY=1; fi
done_ detect

# ---- plan：判平台能不能跑、选模型、估时间 ----
step plan "按平台、内存和显存选模型"
REASON=""; CLASS=""; NEXT=""; MODEL_ID=""
plan_fail() { REASON="$1"; CLASS="$2"; NEXT="${3:-$(next_for "$2")}"; MODEL_ID=""; }
FLOW=install; SERVICE=systemd
if [ "$IS_MAC" = 1 ]; then FLOW=launch; SERVICE=launchd; elif [ "${ENGINE_NO_SYSTEMD:-0}" = 1 ] || { ! command -v systemctl >/dev/null 2>&1 && [ "$DRY_RUN" = 0 ] && [ "$HOOKED" = 0 ]; }; then SERVICE=runtime; fi

# 先挡掉整个平台都不支持的（上游：Linux x86_64 / DGX Spark ARM64 / macOS arm64 15+ / Windows x64；Intel Mac、Windows ARM、其他 ARM Linux 都没有）
if [ "$IS_MAC" = 1 ]; then
  macos_major="${MACOS_VER%%.*}"; [[ "$macos_major" =~ ^[0-9]+$ ]] || macos_major=0
  if [ "$ARCH" != arm64 ]; then
    plan_fail "这台 Mac 是 Intel 芯片：Strata 的 Metal 引擎只支持 Apple 芯片（M1 及以上）" gpu_unsupported
  elif [ "$macos_major" -lt 15 ]; then
    plan_fail "macOS ${MACOS_VER:-?} 太旧：Strata 的 Metal 引擎要 macOS 15 或更新" os_version
  elif [ "$MEM_GB" -lt "$MAC_MIN_RAM_GB" ]; then
    plan_fail "这台 Mac 统一内存只有 ${MEM_GB} GB：Strata 的模型至少要 ${MAC_MIN_RAM_GB} GB 才放得下" memory
  elif [ "$MEM_GB" -lt "$MAC_TESTED_RAM_GB" ] && [ "$ALLOW_UNTESTED" != 1 ]; then
    plan_fail "这台 Mac 统一内存 ${MEM_GB} GB：Strata 官方只在 ${MAC_TESTED_RAM_GB} GB 及以上的 Mac 上实测过，更小的会很慢，甚至起不来" memory_untested
  fi
elif [ "$PLAT_OS" != linux ]; then
  plan_fail "不支持的系统 ${OS_NAME}：Strata 只支持 Linux、macOS（Apple 芯片）和 Windows" gpu_unsupported
elif [ "$ARCH" != x86_64 ] && ! { [ "$ARCH" = arm64 ] && [ "$VENDOR" = nvidia ] && [ "$UNIFIED" = 1 ]; }; then
  plan_fail "Linux ${ARCH} 上 Strata 只支持 DGX Spark（GB10）；这台机器没检测到" gpu_unsupported
fi

if [ -z "$CLASS" ]; then
  if [ "$GPU_COUNT" = 0 ]; then
    if [ -n "$BAD_GPU" ]; then plan_fail "这台电脑的显卡 ${BAD_GPU} 不在 Strata 支持的清单里（NVIDIA、AMD RX 6000 / 7000 / 9000 与 Radeon PRO / Instinct / Strix Halo、Intel Arc）" gpu_unsupported
    else plan_fail "没检测到 Strata 支持的显卡（NVIDIA、AMD 或 Intel Arc；nvidia-smi 没有输出）" gpu_unsupported; fi
  elif [ "$VENDOR" = intel ]; then
    plan_fail "检测到 Intel Arc（${GPU_NAME}）：Strata 在 Arc 上不替你下载权重，要你自己准备好 GGUF 文件夹（strata launch --model-path），这里不能一键装" manual_model
  elif [ -n "$WANT_MODEL" ]; then
    if [ -n "$(plan_row "$WANT_MODEL")" ]; then MODEL_ID="$WANT_MODEL"; else plan_fail "不认识的模型 ${WANT_MODEL}（可选：$(plan_ids)）" unknown "换成可选的模型 id 重试"; fi
  elif [ "$IS_MAC" = 1 ]; then
    MODEL_ID="$(mac_pick "$MEM_GB")"
  else
    MODEL_ID="$(plan_pick "$MEM_GB" "$VRAM_GB")"
    [ -n "$MODEL_ID" ] || plan_fail "内存 ${MEM_GB} GB、显存 ${VRAM_GB} GB 太少：Strata 最小的模型也要内存加显存约 32 GB（或 32 GB 内存）" memory
  fi
fi
CONTEXT="${ENGINE_CONTEXT:-}"; PARALLEL="${ENGINE_PARALLEL:-}"
if [ "$IS_MAC" = 1 ]; then
  [ -n "$CONTEXT" ] || { if [ "$MEM_GB" -ge 64 ]; then CONTEXT=65536; else CONTEXT=32768; fi; }
  [ -n "$PARALLEL" ] || { if [ "$MEM_GB" -ge 64 ]; then PARALLEL=4; else PARALLEL=2; fi; }
else
  [ -n "$CONTEXT" ] || CONTEXT=131072
  [ -n "$PARALLEL" ] || PARALLEL=4
fi
LABEL=""; FAMILY=""; SMODEL=""; DL_GB=0; NEED_GB=0; ARENA_GB=0; MEMTOT=0
TOTAL_GB=0; DISK_NEED=0; DL_MIN=0; MINUTES=0; LOW_RAM=0; TEXT=""
if [ -n "$MODEL_ID" ]; then
  IFS='|' read -r _ FAMILY SMODEL LABEL DL_GB NEED_GB ARENA_GB MEMTOT <<< "$(plan_row "$MODEL_ID")"
  if [ "$IS_MAC" = 1 ]; then
    LOW_RAM="$(mac_streams "$MODEL_ID" "$MEM_GB")"
    extra="$MAC_PICTURE_GB"; [ "$MODEL_ID" = qwen-iq3s ] || extra="$(calc "$extra + $MAC_DRAFT_GB")"
    TOTAL_GB="$(calc "$DL_GB + $extra")"
    DISK_NEED="$(ceil "$(calc "$TOTAL_GB + $MAC_DISK_MARGIN_GB")")"
  else
    have="$MEM_GB"; [ "$MEMTOT" = 1 ] && have=$((MEM_GB + VRAM_GB))
    [ "$(calc "$have < $NEED_GB")" = 1 ] && LOW_RAM=1
    TOTAL_GB="$(calc "$DL_GB + $EXTRA_DL_GB")"
    DISK_NEED="$(ceil "$(calc "$DL_GB + $DISK_MARGIN_GB + ($LOW_RAM && !$MEMTOT ? $ARENA_GB + 1 : 0)")")"
  fi
  DL_MIN="$(ceil "$(calc "$TOTAL_GB * 1000 / $DL_MBPS / 60")")"
  MINUTES=$((DL_MIN + PREP_MIN))
  per_min="$(awk -v s="$DL_MBPS" 'BEGIN{printf "%.1f", s * 60 / 1000}')"
  if [ "$IS_MAC" = 1 ]; then
    TEXT="在这台 Mac 上装 Strata 和 ${LABEL}（Metal 加速）：要下载约 $(ceil "$TOTAL_GB") GB，按每分钟约 ${per_min} GB 算要 ${DL_MIN} 分钟；准备模型和首次加载再约 ${PREP_MIN} 分钟，合计约 ${MINUTES} 分钟。磁盘要留 ${DISK_NEED} GB。"
    [ "$LOW_RAM" = 1 ] && TEXT="${TEXT}统一内存 ${MEM_GB} GB 放不下整个模型，Strata 会从固态硬盘读一部分专家，回答会慢一些。"
    [ "$MEM_GB" -lt "$MAC_TESTED_RAM_GB" ] && TEXT="${TEXT}Strata 官方没在这么小的内存上实测过。"
    [ "$CONTEXT" -lt 65536 ] && TEXT="${TEXT}上下文先设 $((CONTEXT / 1024))K（Strata 在 Mac 上只实测到 32K），很长的对话会被截短。"
  else
    TEXT="装 Strata 和 ${LABEL}：要下载约 $(ceil "$TOTAL_GB") GB，按每分钟约 ${per_min} GB 算要 ${DL_MIN} 分钟；装依赖、准备模型和首次加载再约 ${PREP_MIN} 分钟，合计约 ${MINUTES} 分钟。磁盘要留 ${DISK_NEED} GB。"
    [ "$LOW_RAM" = 1 ] && TEXT="${TEXT}内存 ${MEM_GB} GB 比这个模型要的 ${NEED_GB} GB 少，Strata 会从硬盘读一部分专家，回答会慢一些。"
    [ "$VRAM_GB" -lt 12 ] && [ "$UNIFIED" = 0 ] && TEXT="${TEXT}显存不到 12 GB：能跑，但大部分专家在 CPU 上算，比较慢。"
    [ "$VENDOR" = amd ] && TEXT="${TEXT}AMD 显卡走 HIP 引擎。"
  fi
  # 实机显存占用：显卡已经被别的服务（例如已在跑的 vLLM）占满时，计划不能只说「能装」，要把现状和下一步说清楚
  if [ "$HAVE_VRAM_USAGE" = 1 ] && [ "$IS_MAC" = 0 ] && [ "$VRAM_MB" -gt 0 ]; then
    vram_total_mb=$((VRAM_USED_MB + VRAM_FREE_MB))
    if [ "$vram_total_mb" -gt 0 ]; then
      vram_total_gb="$(awk -v mb="$vram_total_mb" 'BEGIN{printf "%.1f", mb / 1024}')"
      vram_pct="$(awk -v u="$VRAM_USED_MB" -v t="$vram_total_mb" 'BEGIN{printf "%d", (t > 0 ? u * 100 / t : 0)}')"
      vram_plan_need="$(awk -v dl="$DL_GB" -v v="$VRAM_GB" 'BEGIN{printf "%.1f", (dl < v ? dl : v)}')"
      if [ "$vram_pct" -gt 70 ] || [ "$(calc "$VRAM_FREE_GB < $vram_plan_need * 0.5")" = 1 ]; then
        VRAM_BUSY=true
        VRAM_WARNING="当前 GPU 显存已被占用 ${VRAM_USED_GB} / ${vram_total_gb} GB（${vram_pct}%），只剩 ${VRAM_FREE_GB} GB；要装的 ${LABEL} 约需 $(ceil "$TOTAL_GB") GB 显存。建议直接连接正在运行的引擎，或先停掉占用显存的引擎再安装这个 $(ceil "$TOTAL_GB") GB 的模型。"
        TEXT="${TEXT}${VRAM_WARNING}"
      fi
    fi
  fi
  if [ "$DISK_GB" -lt "$DISK_NEED" ]; then plan_fail "磁盘只剩 ${DISK_GB} GB，装 ${LABEL} 要约 ${DISK_NEED} GB" disk; fi
fi
if [ "$PLAN_ONLY" = 1 ]; then
  ok=false; [ -n "$MODEL_ID" ] && ok=true
  [ "$ok" = true ] || TEXT=""
  # gpu 一律报真名：支持的卡用 GPU_NAME，检测到但装不了的（Intel 核显、Radeon 核显、别的架构上的集显）用 BAD_GPU；无头无显卡云机两个都空才留空
  GPU_REPORT="${GPU_NAME:-$BAD_GPU}"
  printf '{"ok":%s,"model":%s,"label":%s,"family":%s,"strata_model":%s,"download_gb":%s,"disk_need_gb":%s,"download_minutes":%s,"prepare_minutes":%s,"minutes":%s,"gpu":%s,"gpu_count":%s,"vram_gb":%s,"mem_gb":%s,"disk_free_gb":%s,"low_ram":%s,"port":%s,"already_running":%s,"text":%s,"reason":%s,"platform":%s,"backend":%s,"gpu_vendor":%s,"unified_memory":%s,"context":%s,"service":%s,"class":%s,"next":%s' \
    "$ok" "$(json_str "$MODEL_ID")" "$(json_str "$LABEL")" "$(json_str "$FAMILY")" "$(json_str "$SMODEL")" "$(ceil "$TOTAL_GB")" "$DISK_NEED" "$DL_MIN" "$PREP_MIN" "$MINUTES" \
    "$(json_str "$GPU_REPORT")" "$GPU_COUNT" "$VRAM_GB" "$MEM_GB" "$DISK_GB" "$([ "$LOW_RAM" = 1 ] && echo true || echo false)" "$PORT" \
    "$([ "$ALREADY" = 1 ] && echo true || echo false)" "$(json_str "$TEXT")" "$(json_str "$REASON")" \
    "$(json_str "$PLATFORM")" "$(json_str "$BACKEND")" "$(json_str "$VENDOR")" "$([ "$UNIFIED" = 1 ] && echo true || echo false)" "$CONTEXT" "$(json_str "$SERVICE")" \
    "$(json_str "$CLASS")" "$(json_str "$NEXT")"
  printf ',"vram_used_gb":%s,"vram_free_gb":%s,"vram_busy":%s,"vram_warning":%s}\n' \
    "${VRAM_USED_GB:-null}" "${VRAM_FREE_GB:-null}" "$VRAM_BUSY" "$(json_str "$VRAM_WARNING")"
  exit 0
fi
if [ -z "$MODEL_ID" ]; then
  echo "FAILURE:{\"step\":\"plan\",\"class\":$(json_str "${CLASS:-unknown}"),\"next\":$(json_str "${NEXT:-$(next_for "${CLASS:-unknown}")}")}"
  echo "STEP:fail:plan:$REASON"; echo "错误：$REASON" >&2; exit 1
fi
say "  选中：${LABEL}（${MODEL_ID}）。${TEXT}"
if [ "$ALREADY" = 1 ]; then
  say "  127.0.0.1:${PORT} 已经有引擎在响应 /v1/models，不重复安装"
  done_ plan; say "STEP:done:terminal"; say "STEP:done:model"; say "STEP:done:unit"; say "STEP:done:wait"; exit 0
fi
done_ plan
if [ "$DRY_RUN" = 0 ] && [ "$YES" = 0 ] && [ -t 0 ]; then
  printf '要在这台机器上安装 %s（下载约 %s GB、约 %s 分钟）吗？[y/N] ' "$LABEL" "$(ceil "$TOTAL_GB")" "$MINUTES"; read -r a; [[ "$a" =~ ^[Yy] ]] || die_c unknown "用户取消"
fi

# ---- 卸载标记 ----
OLD_FRESH=""
[ -r "$MARKER" ] && OLD_FRESH="$(grep -o '"fresh_terminal": *[a-z]*' "$MARKER" 2>/dev/null | head -1 | sed 's/.*: *//' || true)"
PRE_EXIST=0; { [ -x "$BIN_DIR/strata" ] || [ -d "$DATA_DIR" ]; } && PRE_EXIST=1
FRESH=true; [ "$PRE_EXIST" = 1 ] && FRESH=false
[ -n "$OLD_FRESH" ] && FRESH="$OLD_FRESH"      # 重跑安装：沿用第一次的归属判断
STRATA="$BIN_DIR/strata"
write_marker() {  # $1 服务种类 $2 服务名 $3 服务文件
  [ "$DRY_RUN" = 1 ] && return 0
  mkdir -p "$DATA_DIR"
  printf '{"by":"familiar","version":1,"platform":%s,"fresh_terminal":%s,"strata_bin":%s,"data_dir":%s,"state_dir":%s,"config_dir":%s,"preset":%s,"model":%s,"port":%s,"service":{"kind":%s,"name":%s,"file":%s},"installed_at":%s}\n' \
    "$(json_str "$PLATFORM")" "$FRESH" "$(json_str "$STRATA")" "$(json_str "$DATA_DIR")" "$(json_str "$STATE_DIR")" "$(json_str "$CONFIG_DIR")" \
    "$(json_str "$PRESET")" "$(json_str "$SMODEL")" "$PORT" "$(json_str "$1")" "$(json_str "$2")" "$(json_str "$3")" "$(json_str "$(date '+%F %T')")" > "$MARKER"
}

# ---- terminal：装 Strata Terminal（官方一行安装，不要 root，只写 ~/.local；包只从 GitHub 拿）----
step terminal "安装 Strata Terminal 到 ${DATA_DIR}"
if [ "${ENGINE_FAKE_INSTALL:-0}" = 1 ]; then
  say "  [fake] 跳过真下载，用 PATH 里的假 strata"; STRATA="$(command -v strata || echo "$STRATA")"
elif [ -x "$STRATA" ]; then
  say "  已有 $("$STRATA" --version 2>/dev/null || echo strata)，跳过"
else
  for c in curl tar; do command -v "$c" >/dev/null || die_c unknown "缺少 ${c}"; done
  # 一次 install.sh 要下 Terminal 包、解压、把 strata 放进 ${BIN_DIR}；原来这一段在前台跑、输出直丢 stdout，
  # 几分钟里前端只能看到一句 STEP:start:terminal。改成后台跑 + watch_dl 盯落盘：
  # 输出进 ${LOG}（和 model 段同一份，失败时取最后一条报错），stdout 只留 STEP / PROGRESS 协议行。
  # curl 必须带连接 / 总时限：原来只有一个裸 curl，被 GFW 对 objects.githubusercontent.com 的 RST / 黑洞卡了 7 分钟，
  # 前端一直显示「安装中」，用户什么都看不到。--connect-timeout 10 --max-time 30 --retry 2 --retry-delay 2
  # 让它在 40 秒内要么拿到 1 KB 的 install.sh，要么带着 curl (56) 的原文失败。
  INSTALL_CMD="curl -fsSL --connect-timeout 10 --max-time 30 --retry 2 --retry-delay 2 '${FEED}/install.sh' -o /tmp/strata-install.sh && STRATA_FEED='${FEED}' STRATA_DATA_DIR='${DATA_DIR}' STRATA_BIN_DIR='${BIN_DIR}' sh /tmp/strata-install.sh"
  if [ "$DRY_RUN" = 1 ]; then
    say "  [dry-run] sh -c \"${INSTALL_CMD}\" >>${LOG}"
    say "  [dry-run] 每 ${DL_PROGRESS_S}s 一行 PROGRESS（stage=download，只报已下和速度：这一段上游没给总大小）"
  else
    mkdir -p "$STATE_DIR/logs"
    echo "==> $(date '+%F %T') sh -c \"${INSTALL_CMD}\"" >>"$LOG"
    sh -c "$INSTALL_CMD" >>"$LOG" 2>&1 &
    pid=$!
    if ! watch_dl "$pid" "$(stage_of terminal)" "$DL_PROGRESS_S" ""; then
      kill -TERM "$pid" 2>/dev/null || true
      die_c network "下载 Strata 安装脚本卡住了：连续 ${ENGINE_STALL_S:-120} 秒没有任何字节增长。换网络、检查代理，或把 STRATA_FEED 指到国内镜像（默认从 ${FEED} 下）后再点重试"
    fi
    rc=0; wait "$pid" || rc=$?
    [ "$rc" = 0 ] || die_net_curl "装 Strata Terminal 没成功（从 ${FEED} 下载或解压失败，退出码 ${rc}）：$(tail -1 "$LOG" 2>/dev/null | cut -c1-260)"
  fi
fi
export PATH="$BIN_DIR:$PATH"
write_marker none "" ""
done_ terminal

# ---- model：拉引擎、依赖和模型 ----
step model "下载引擎和 ${LABEL}（约 $(ceil "$TOTAL_GB") GB，这一步最久）"
# 初始 PROGRESS 必须在这一步的第一条输出里：原来第一行要等一个 PROGRESS_S（10 秒）的 sleep 之后才出现，
# 前端那 10 秒是空白，用户以为点下去没反应。sleep / 统计留在后面（下载可能真在等网络 / 排队）。
if [ "$DRY_RUN" = 0 ]; then
  progress "$(stage_of model)" step_index "$(step_index model)" step_total "$STEPS_TOTAL" done_gb 0 percent 0 \
    text "开始下载模型 ${LABEL}（约 $(ceil "$TOTAL_GB") GB），先准备下载环境"
fi
if [ "$SOURCE" = auto ]; then
  if [ "$DRY_RUN" = 1 ] || curl -fsS -o /dev/null --max-time 8 https://huggingface.co 2>/dev/null; then SOURCE=huggingface; else SOURCE=modelscope; fi
fi
if [ "$FLOW" = launch ]; then
  # Mac：strata launch 先从签名 feed 下 Metal 引擎，再下权重、起服务（后台，关终端继续跑），并存成预设 ${PRESET}（登录项用它重新拉起）
  INSTALL_VERB=launch
  INSTALL_ARGS=(--family "$FAMILY" --model "$SMODEL" --context "$CONTEXT" --parallel "$PARALLEL" --port "$PORT" --access local --no-api-key --tune skip --save-preset "$PRESET" --no-tui --yes)
else
  INSTALL_VERB=install
  INSTALL_ARGS=(--family "$FAMILY" --model "$SMODEL" --context "$CONTEXT" --source "$SOURCE" --no-start --no-browser --yes)
fi
if [ "$DRY_RUN" = 1 ]; then
  say "  [dry-run] $STRATA $INSTALL_VERB ${INSTALL_ARGS[*]} >>$LOG"
  say "  [dry-run] 每 ${PROGRESS_S}s 一行 PROGRESS（stage=model）：按数据目录 / 状态目录 / HF_HOME / HF、ModelScope、Strata 三处缓存里存在的那些目录的增长量算已下多少、当前速度和还要多久"
else
  mkdir -p "$STATE_DIR/logs"
  echo "==> $(date '+%F %T') $STRATA $INSTALL_VERB ${INSTALL_ARGS[*]}" >>"$LOG"
  "$STRATA" "$INSTALL_VERB" "${INSTALL_ARGS[@]}" >>"$LOG" 2>&1 &
  pid=$!
  # 权重下到哪由 Strata 决定（数据目录 / HF_HOME / 三处默认缓存都可能），watch_dl 里用 watch_kb 把这些目录一起盯
  if ! watch_dl "$pid" "$(stage_of model)" "$PROGRESS_S" "$TOTAL_GB" "$PREP_MIN"; then
    kill -TERM "$pid" 2>/dev/null || true
    die_c network "下载模型卡住了：连续 ${ENGINE_STALL_S:-300} 秒没有任何字节增长（不是慢）。检查网络 / 代理，或换个下载源（SOURCE=huggingface/modelscope）后点重试，已经下好的部分会接着下"
  fi
  rc=0; wait "$pid" || rc=$?
  if [ "$rc" != 0 ]; then
    why="$(grep -iE 'error|fail|not enough|refus|denied|cannot|needs|unsupported|no space' "$LOG" 2>/dev/null | tail -1 | cut -c1-240 || true)"
    [ -n "$why" ] || why="$(tail -1 "$LOG" 2>/dev/null | cut -c1-240 || true)"
    die_c "$(classify "$why")" "strata ${INSTALL_VERB} 没成功（退出码 ${rc}）：${why:-没有输出}；完整日志在 ${LOG}。重试会接着已经下好的部分继续"
  fi
fi

# 引擎：Linux 的 strata install 自己会拉；上游按显卡挑包（CUDA12/13、HIP 的 rx6000/7900/9070/halo、SYCL），装完用 update --check 确认，没有才补一次 strata update（先试起一遍才切换）
PROFILE=""
if [ "$FLOW" = install ] && [ "$DRY_RUN" = 0 ]; then
  chk="$("$STRATA" update --check --json --no-control 2>/dev/null || true)"
  est="$(printf '%s' "$chk" | grep -o '"status": "[^"]*"' | head -1 | sed 's/.*: "//; s/"//' || true)"
  if [ "$est" = install ]; then
    say "  strata install 没带上引擎，补一次 strata update"
    echo "==> $(date '+%F %T') $STRATA update --yes --no-control" >>"$LOG"
    "$STRATA" update --yes --no-control >>"$LOG" 2>&1 \
      || die_c "$(classify "$(grep -iE 'error|fail|no engine|not supported|problem' "$LOG" | tail -1 | cut -c1-240)")" "引擎没装上（strata update 失败）：$(tail -1 "$LOG" | cut -c1-200)；完整日志在 ${LOG}"
  fi
elif [ "$FLOW" = install ]; then
  say "  [dry-run] $STRATA update --check --json；引擎没装就再跑 $STRATA update --yes --no-control"
fi
if [ "$FLOW" = launch ]; then
  PROFILE="preset:${PRESET}"
elif [ "$DRY_RUN" = 1 ]; then PROFILE="${DATA_DIR}/install/strata-<strata install 写出的 run config>.json"
else
  # strata install 写出的 run config：install/strata-<tag><size>.json；之前有人用 strata profile 存过的在 profiles/。取最新的
  PROFILE="$(ls -t "$DATA_DIR"/install/strata-*.json "$DATA_DIR"/profiles/*.json 2>/dev/null | head -1 || true)"
  [ -n "$PROFILE" ] || die_c unknown "strata install 跑完了，但 ${DATA_DIR} 下没有 run config；到机器上跑 strata models 看看"
fi
say "  run config：${PROFILE}"
done_ model

# ---- unit：开机 / 登录自启 ----
install_systemd() {
  # STRATA_BATCH_MTP=1：多个请求一起解码时也用 MTP 草稿层（Strata 引擎的开关，默认关；并发 > 8 时没有它会被截到 8）
  unit_text="[Unit]
Description=Strata 推理服务：${LABEL}（Familiar 自动安装）
After=network-online.target
StartLimitIntervalSec=900
StartLimitBurst=10

[Service]
Type=simple
Environment=HOME=${HOME}
Environment=PATH=${BIN_DIR}:/usr/local/bin:/usr/bin:/bin
Environment=STRATA_BATCH_MTP=1
WorkingDirectory=${HOME}
StandardOutput=append:${STATE_DIR}/logs/serve.log
StandardError=append:${STATE_DIR}/logs/serve.log
ExecStart=${STRATA} serve --profile ${PROFILE} --host 127.0.0.1 --port ${PORT} --offline --parallel ${PARALLEL} --shutdown-timeout 45
Restart=always
RestartSec=30
TimeoutStartSec=2400
TimeoutStopSec=180
KillMode=control-group

[Install]
WantedBy=default.target
"
  if [ "$DRY_RUN" = 1 ]; then
    say "  [dry-run] 写 ${UNIT_DIR}/${UNIT}："; printf '%s' "$unit_text" | sed 's/^/    /'
  else
    mkdir -p "$UNIT_DIR" "$STATE_DIR/logs"
    printf '%s' "$unit_text" > "$UNIT_DIR/$UNIT"
    write_marker systemd "$UNIT" "$UNIT_DIR/$UNIT"
  fi
  run systemctl --user daemon-reload
  run systemctl --user enable "$UNIT"
  run systemctl --user restart "$UNIT"
  run loginctl enable-linger "$USER" || warn "loginctl enable-linger 没成功：退出登录后引擎会停"
}
install_launchd() {
  # strata launch 已经把服务起在后台了；这里只补「登录时重新拉起」：launchctl 登录项跑 strata launch --preset，AbandonProcessGroup 让它起的后台服务不随这个任务结束被杀
  plist_text="<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<plist version=\"1.0\">
<dict>
  <key>Label</key><string>${MAC_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${STRATA}</string>
    <string>launch</string>
    <string>--preset</string>
    <string>${PRESET}</string>
    <string>--no-tui</string>
    <string>--yes</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key><string>${HOME}</string>
    <key>PATH</key><string>${BIN_DIR}:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>AbandonProcessGroup</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>${STATE_DIR}/logs/serve.log</string>
  <key>StandardErrorPath</key><string>${STATE_DIR}/logs/serve.log</string>
</dict>
</plist>
"
  if [ "$DRY_RUN" = 1 ]; then
    say "  [dry-run] 写 ${MAC_PLIST}："; printf '%s' "$plist_text" | sed 's/^/    /'
  else
    # 写之前校验（FIX-MAC-AGENT）：ProgramArguments[0]（strata）与它要写的日志目录、PATH 里的 bin 目录必须真的在。
    # 不在就不写，并把自家旧的登录项 bootout + 挪走 —— 一份指向不存在程序的 plist 只会让 launchd 一轮轮起不来。
    [ -n "$LAUNCHD_LIB" ] || die_c startup "缺 core/scripts/lib/launchd_agent.sh：不写 ${MAC_PLIST}（手拼一份指向不存在程序的登录项就是一台永远起不来的机器）"
    mkdir -p "$STATE_DIR/logs"
    launchd_write_plist "$MAC_PLIST" "$MAC_LABEL" "$plist_text" "$STRATA" "$BIN_DIR" "$STATE_DIR/logs" \
      || die_c startup "登录项写不下去：${MAC_PLIST}（缺 ${STRATA} / ${BIN_DIR} / ${STATE_DIR}/logs 这类路径时不留会一直重试的登记）"
    write_marker launchd "$MAC_LABEL" "$MAC_PLIST"
  fi
  uid="$(id -u)"
  run launchctl bootout "gui/${uid}/${MAC_LABEL}" 2>/dev/null || true
  run launchctl bootstrap "gui/${uid}" "$MAC_PLIST" || warn "launchctl bootstrap 没成功：重新登录后引擎不会自动拉起，手动运行 strata launch --preset ${PRESET} 即可"
}
install_runtime() {
  # 没有 systemd（容器、WSL 等）：用上游的后台形态 strata runtime start（关终端继续跑，但不跟着开机；重启后要再点一次安装）
  run "$STRATA" profile create "$PRESET" --from-config "$PROFILE" --quiet
  run "$STRATA" profile set "$PRESET" "port=${PORT}" "host=127.0.0.1" "parallel=${PARALLEL}" "offline=true" --quiet
  run "$STRATA" runtime start --profile "$PRESET" --wait "$WAIT_S" --shutdown-timeout 45 --quiet
  write_marker runtime "$PRESET" ""
}
case "$SERVICE" in
  launchd) step unit "写并登记登录项 ${MAC_PLIST}"; install_launchd ;;
  runtime) step unit "没有 systemd，用 strata runtime start 起后台服务（不跟着开机）"; install_runtime ;;
  *) step unit "写并启动 ${UNIT_DIR}/${UNIT}"
     command -v systemctl >/dev/null || [ "$DRY_RUN" = 1 ] || die_c unknown "没有 systemctl，这台机器不是 systemd；手动起：strata serve --profile ${PROFILE} --port ${PORT}"
     install_systemd ;;
esac
done_ unit

# ---- wait：等 /v1/models ----
step wait "等 http://127.0.0.1:${PORT}/v1/models 有响应（最多 ${WAIT_S}s，模型要加载）"
if [ "$DRY_RUN" = 1 ]; then
  say "  [dry-run] 每 5 s 探一次，200 即完成；超时就报 STEP:fail:wait 并提示看 ${STATE_DIR}/logs/serve.log"
else
  t=0; ok=0; next=0
  while [ "$t" -lt "$WAIT_S" ]; do
    if curl -fsS --noproxy '*' --max-time 5 "http://127.0.0.1:${PORT}/v1/models" >/dev/null 2>&1; then ok=1; break; fi
    if [ "$t" -ge "$next" ]; then
      # 这一段不下载（重心是把模型读进显存）：不写 mbps —— 没在下载时写 0 会让人以为卡住了
      progress "$(stage_of wait)" step_index "$(step_index wait)" step_total "$STEPS_TOTAL" \
        done_gb "$(ceil "$TOTAL_GB")" total_gb "$(ceil "$TOTAL_GB")" eta_min "$(( t < 180 ? (180 - t + 59) / 60 : 1 ))" percent 100 \
        text "下载和准备都好了，正在第一次加载模型（Strata 说一般 1–3 分钟），已等 ${t} 秒"
      next=$((t + PROGRESS_S * 3))
    fi
    sleep 5; t=$((t + 5))
  done
  [ "$ok" = 1 ] || die_c startup "等了 ${WAIT_S}s 引擎还没响应；看 ${STATE_DIR}/logs/serve.log"
  say "  引擎已就绪：$(curl -fsS --noproxy '*' --max-time 5 "http://127.0.0.1:${PORT}/v1/models" 2>/dev/null | head -c 300)"
fi
done_ wait
# 最后一行 stage=done：前端按 percent=100 收进度条，不用自己判断「STEP:done:wait 之后还算不算在装」
if [ "$DRY_RUN" = 0 ]; then
  progress done step_index "$STEPS_TOTAL" step_total "$STEPS_TOTAL" done_gb "$(ceil "$TOTAL_GB")" total_gb "$(ceil "$TOTAL_GB")" percent 100 text "引擎装好并已就绪"
fi
say "完成：Strata 在 http://127.0.0.1:${PORT}/v1 提供 ${LABEL}；回到 App 重新检测即可登记成模型来源"
