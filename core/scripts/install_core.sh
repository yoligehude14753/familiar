#!/usr/bin/env bash
# 用户自己的 Linux 机器装 Core（幂等）：预检（选镜像、装 uv）→ 下载 Core 安装包 → uv sync → pam init → 探测模型引擎 → 中继注册 → claim → 启动 → 等 health。
# 模型引擎不在这里登记：Core 启动后自己找本机在跑的引擎、跑通三项真实请求后登记（pam/model/engines.py，docs/design/onboarding.md）。
# 用法：bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)"                         在服务器上直接跑，不带参数：装完打印二维码和一行链接，手机扫码或把链接粘进 Familiar
#       bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)" -- --join J-xxxxxxxx   App 里生成的加入码（App 代装时用；--dry-run 只打印步骤；--help 看参数）
#       不接中继：install_core.sh --no-relay --extra-host 192.0.2.20（局域网直连；不问问题的外壳见 ops/self_host.sh）
# 需要：Linux + systemd（--no-systemd 可不要）、curl、python3；uv 没有会自动装。公网只走中继，网关默认只听 127.0.0.1。默认数据目录 ~/.pam-own，不碰 ~/.pam。
# 安装包：发版时 ops/release_ota.sh 打的 core-src.zip（ops/package_core_src.sh），登记在发布站点的 ota-manifest.json「core-src」，
#   从 <站点>/v1/app/manifest?platform=core&channel=src 取地址和 SHA256；不依赖 git，也不要访问私有仓库。
# 国内机器（连不上 www.google.com）自动换镜像：uv 从 PyPI 镜像的 wheel 取、Python 从 npmmirror、Chromium 从 npmmirror。
# 依赖：core/scripts/uv_sync_mirrors.sh 按锁文件装，PyPI → 清华 → 阿里云依次换（国内机器先试镜像），地址在安装包的 policy deps.toml。
# 升级时新依赖装不上：退回上一版的代码和已装的环境，Core 照常运行（docs/design/deps-mirror.md）。
set -euo pipefail
unset PAM_DEV_PROVIDERS  # 开发机的模型隧道配置（config.py）不进用户机器
# 这一次安装要编进终端加入链接的算力链接码（可选）。收进局部变量后立刻 unset：本脚本不传 --share-code 时
# 常驻 Core 会继承安装环境（没有 systemd 的那条路），留着它会让之后任何一条 `pam pair` 都把这次的码串进新链接。
PAIR_SHARE_CODE="${PAM_SHARE_CODE:-}"
unset PAM_SHARE_CODE

# ---- 地址与口令：只有一个来源 <数据目录>/familiar.env（变量表见 docs/config-table.md），写了就用，没写用下面的默认值，没有谁覆盖谁 ----
# 命令行环境变量（PAM_SITE_URL / PAM_RELAY_URL / PAM_RELAY_JOIN_TOKEN / PAM_SHARE_RELAY_URL / PAM_DIST_URL / PAM_MIRROR / PAM_REPO_URL）和 --relay URL
# 只是「这一次安装」的输入：装的时候写进 familiar.env（--dry-run 不写），之后脚本和 Core 都只读文件。
# 默认值与 core/src/pam/data/config_table.json 一致（core/tests/test_config_table.py 守着）。
DEF_SITE_URL="https://familiar.yoliyoli.uk"
DEF_RELAY_URL="https://relay.yoliyoli.uk"
DEF_JOIN_TOKEN="familiar-join-v1"
DEF_SHARE_RELAY_URL="https://share.yoliyoli.uk"
DEF_DIST_URL='${PAM_SITE_URL}/v1/app'
BOOTSTRAP_DIST_URL=""  # /install may fill this from the publisher's explicit public endpoints
BOOTSTRAP_PROFILE=""
BOOTSTRAP_CORE_CHANNEL=""
PROFILE_ID="$BOOTSTRAP_PROFILE"
CORE_CHANNEL="$BOOTSTRAP_CORE_CHANNEL"
DEF_MIRROR="auto"
REPO_DIR="${PAM_REPO_DIR:-$HOME/pam-own}"
PAM_HOME_DIR="${PAM_HOME:-$HOME/.pam-own}"
PAM_PORT="${PAM_PORT:-auto}"  # auto：已装过用原端口，否则 18820 起第一个空闲的
RELAY_FLAG=""  # --relay URL：和 PAM_RELAY_URL 一样只是这一次安装的输入
UNIT="${PAM_UNIT:-pam-core-own.service}"
MIN_MEM_MB=1024
# 真装要的可用空间（MB，量数据目录所在卷）：自带的 venv（含 Playwright 依赖）约 1–2 GB、Chromium 约 190 MB
# （scripts/install_browser_linux.sh:42）、core-src.zip、SQLite / 日志的增长，再留一手 = 5 GB 的经验水位，不是实测数。
# 运维给磁盘紧的机器放行、测试固定门槛：PAM_INSTALL_MIN_FREE_MB=<整数 MB>（0 = 不挡）。--dry-run 不受它限制。
MIN_DISK_MB=5120
HEALTH_TIMEOUT_S=30
DETECT_TIMEOUT_S=3
RESERVED_NODES=" heyi daheng mac-local local "  # deploy_config 的固定节点；自有机器不能用

host_short=$(hostname -s 2>/dev/null || hostname)
host_short=$(printf '%s' "$host_short" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9-' '-' | sed 's/^-*//; s/-*$//' | cut -c1-32)
NODE_ID="${PAM_NODE_ID:-own-${host_short:-host}}"

JOIN_CODE=""
DRY_RUN=0
LOCAL_SRC=""
NO_SYSTEMD=0
SECRETS_STDIN=0
CLAIM="${PAM_CLAIM:-}"
SUDO_PW=""
FRESH=0
NO_QR=0
UPDATE=0
NO_RELAY=0
EXTRA_HOSTS=()
BACKGROUND=0
POLL_FROM=""
POLL_V2=0
ORIG_ARGS=("$@")

usage() {
  cat <<EOF
用法：install_core.sh [选项]                      不带 --join：自己向中继要加入码，装完打印二维码和 familiar://join 链接（扫码或粘贴进 Familiar）
      install_core.sh --join J-xxxxxxxx [选项]
      install_core.sh --no-relay [--extra-host 局域网地址] [选项]
  --join CODE       App 里生成的加入码（J- 开头），向中继注册这台 Core
  --no-relay        不接中继（不要加入码）：只在本机和 --extra-host 给的地址上听，App 填 http://<地址>:<端口> 直连；
                    已有的 [gateway] relay_url 清空，中继令牌文件不删
  --extra-host IP   网关除 127.0.0.1 外再听这个地址（可重复；局域网 / tailnet 地址，不接受 0.0.0.0 / ::）。
                    从这些地址来的局域网设备按 [auth] auto_login 免口令登录
  --secrets-stdin   从 stdin 读密钥：第 1 行 sudo 密码（root / 不需要就写空行），第 2 行 claim（不需要就写空行）
  --claim S         一次性 owner claim（≥16 字符）。会出现在 ps 里，优先用 --secrets-stdin 或环境变量 PAM_CLAIM
  --node-id ID      节点名（默认 own-<hostname>，当前 ${NODE_ID}）；不能是 heyi / daheng / mac-local / local
  --data-dir DIR    数据目录（默认 ~/.pam-own）
  --port N|auto     网关端口（默认 auto：已装过用原端口，否则 18820 起第一个空闲的；只听 127.0.0.1）
  --local-src DIR   直接用这个仓库目录（不下载安装包）
  --relay URL       中继地址（别名 --relay-url；写进 <数据目录>/familiar.env 的 PAM_RELAY_URL；默认 https://relay.yoliyoli.uk）
  --no-systemd      不写 systemd 单元，nohup 后台起 pam serve（pid 在 <data-dir>/pam-serve.pid）
  --dry-run         只打印将执行的步骤
  --background      交给服务器后台跑（systemd-run --user，没有就 setsid nohup），马上返回 BG:started:<方式> / BG:attached；
                    进度写进 <data-dir>/install-run/（log 是全部输出、装完写 exit = 退出码、pid），ssh 断了照装。
                    同一个加入码的安装已经在跑或跑完了就不重起（BG:attached）；换了加入码会停掉旧的、按续装记录接着装
  --poll N          看后台安装的进度：打印 log 第 N 行之后的新行（一次最多 500 行），最后一行是状态
                    BG:running / BG:exit:<退出码> / BG:dead（进程没了也没写退出码）/ BG:none（没有后台安装）
  --poll2 N         同 --poll，状态行带下次的起点：BG:running:<next> / BG:exit:<退出码>:<next>（新客户端用，不自己数行）
  --fresh           忽略步骤续装记录，重新下载/更新代码和安装依赖（不删除已有数据或中继令牌）
  --no-qr           装完不打印二维码，只打印加入链接（npx @yoliyoli/familiar install --no-qr 转过来）
  --profile ID      发行配置档（由发行方安装入口提供；已有包不能换档）
  --core-channel C  Core 安装包渠道（已有包不能换渠道）
  --update          只换新版：重新下载安装包、补依赖、重启、等 health；不改配置、模型来源、中继注册，不装云电脑依赖。
                    Core 的「更新 Core」照 <data-dir>/install.json 记下的参数加它来跑
  -h, --help        打印本说明
进度：stdout 每步一行 STEP:start:<id> / STEP:done:<id> / STEP:fail:<id>:<说明>
id：preflight download install register start detect
DETECT_RESULT:<base64> 也打到 stdout（detect 步）
环境变量：PAM_REPO_DIR（默认 ~/pam-own）PAM_UNIT（默认 pam-core-own.service）PAM_SKIP_BROWSER=1 PAM_CLAIM PAM_NODE_ID
  PAM_INSTALL_MIN_FREE_MB（真装要求的可用空间，默认 5120 MB；0 = 不挡。--dry-run 只报告、不因它失败）
  PAM_SHARE_CODE（可选，一次性输入：算力链接码，装完打印的那条终端加入链接会带上它，新设备扫一次就同时接上算力；不写进 familiar.env，也不传给常驻 Core）
地址与口令只有一个来源：<数据目录>/familiar.env（变量表 docs/config-table.md）。下面这些环境变量只是这一次安装的输入，装的时候写进 familiar.env，之后只读文件：
  PAM_SITE_URL（公开站点）PAM_RELAY_URL（中继）PAM_RELAY_JOIN_TOKEN（中继登记口令）PAM_DIST_URL（安装包站点，空格分隔多个）PAM_MIRROR=auto|cn|off  PAM_SHARE_RELAY_URL（空 = 不配共享算力通道）PAM_REPO_URL（开发联调用 git）
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --join) JOIN_CODE="${2:-}"; shift 2 ;;
    --join=*) JOIN_CODE="${1#--join=}"; shift ;;
    --secrets-stdin) SECRETS_STDIN=1; shift ;;
    --claim) CLAIM="${2:-}"; shift 2 ;;
    --node-id) NODE_ID="${2:-}"; shift 2 ;;
    --data-dir) PAM_HOME_DIR="${2:-}"; shift 2 ;;
    --port) PAM_PORT="${2:-}"; shift 2 ;;
    --local-src) LOCAL_SRC="${2:-}"; shift 2 ;;
    --profile) PROFILE_ID="${2:-}"; shift 2 ;;
    --core-channel) CORE_CHANNEL="${2:-}"; shift 2 ;;
    --relay|--relay-url) RELAY_FLAG="${2:-}"; shift 2 ;;
    --relay=*|--relay-url=*) RELAY_FLAG="${1#*=}"; shift ;;
    --no-relay) NO_RELAY=1; shift ;;
    --extra-host) EXTRA_HOSTS+=("${2:-}"); shift 2 ;;
    --extra-host=*) EXTRA_HOSTS+=("${1#--extra-host=}"); shift ;;
    --no-systemd) NO_SYSTEMD=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --background) BACKGROUND=1; shift ;;
    --poll) POLL_FROM="${2:-}"; shift 2 ;;
    --poll2) POLL_FROM="${2:-}"; POLL_V2=1; shift 2 ;;
    --fresh) FRESH=1; shift ;;
    --no-qr) NO_QR=1; shift ;;
    --update) FRESH=1; UPDATE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数：$1" >&2; usage >&2; exit 2 ;;
  esac
done

# 起 Core 的运行期 env 口径（FIX-PYCACHE-SEAL，同 macos/scripts/run_core.sh 与 windows/src/local-core.ts）：
# 字节码缓存不能写进源码 / 包内树。这条安装路用 $REPO_DIR/core/.venv 起 pam，PYTHONPATH 指着 core/src，跑一次就在
# 安装目录里生成 __pycache__/*.pyc——安装目录被运行期改写（npx 那份脚本按 sha256 校验、随包 Core 树会被升级覆盖，
# 缓存白写还占空间）。PYTHONPYCACHEPREFIX 保留缓存（二次导入照样快），只挪到数据目录下。systemd 单元与 nohup 两条起
# Core 的路都调它，别各写一份字符串。
pycache_env() { printf 'PYTHONPYCACHEPREFIX=%s/pycache' "$PAM_HOME_DIR"; }

# 进程的启动标识（Linux /proc/<pid>/stat 第 22 列 starttime，macOS ps lstart）：和 pid 一起记，pid 被别的进程复用时对不上
proc_start() {
  local s
  if [ -r "/proc/$1/stat" ]; then
    s="$(cat "/proc/$1/stat" 2>/dev/null)" || return 0
    s="${s##*) }"  # 进程名可能带空格，从最后一个 ") " 之后数：第 3 列起
    set -- $s; printf '%s\n' "${20:-}"
  else ps -o lstart= -p "$1" 2>/dev/null | tr -s ' '; fi
}
# 后台安装还活着：pid 在、且启动标识和启动时记下的一致（旧版本没记 start 文件的只看 pid）
run_alive() {
  local p s
  p="$(cat "$1/pid" 2>/dev/null)"
  [ -n "$p" ] && kill -0 "$p" 2>/dev/null || return 1
  s="$(cat "$1/start" 2>/dev/null)"
  [ -z "$s" ] || [ "$s" = "$(proc_start "$p")" ]
}

# ---- 看后台安装进度（--poll N / --poll2 N）：只读 <data-dir>/install-run/，不改任何东西 ----
# 先读 exit 再读 log：读到退出码时 log 已经写完；新行一次给不完就先报 running，下次接着给。
# 行规范（契约「安装输出」）：只按 \n 切行，\r 一律去掉；行数和输出用同一份去掉 \r 的内容，只给写完整（有 \n）的行。
# --poll2 的状态行带下次的起点（BG:running:<next> / BG:exit:<码>:<next>），客户端原样存下，不自己数行；--poll 是旧格式，给旧客户端
if [ -n "$POLL_FROM" ]; then
  [[ "$POLL_FROM" =~ ^[0-9]+$ ]] || { echo "--poll 要给已经看过的行数：${POLL_FROM}" >&2; exit 2; }
  d="$PAM_HOME_DIR/install-run"
  [ -d "$d" ] || { echo "BG:none"; exit 0; }
  x="$(cat "$d/exit" 2>/dev/null || true)"
  n=$({ tr -d '\r' < "$d/log" | wc -l; } 2>/dev/null || echo 0); n=$((n + 0))
  k=$((n - POLL_FROM)); more=0
  if [ "$k" -gt 500 ]; then k=500; more=1; fi
  [ "$k" -le 0 ] && k=0 || tr -d '\r' < "$d/log" | tail -n "+$((POLL_FROM + 1))" | head -n "$k"
  next=$((POLL_FROM + k)); tag=""
  [ "$POLL_V2" = 1 ] && tag=":${next}"
  if [ -n "$x" ] && [ "$more" = 0 ]; then echo "BG:exit:${x}${tag}"
  elif [ -n "$x" ] || [ -f "$d/exit" ] || run_alive "$d"; then echo "BG:running${tag}"
  else echo "BG:dead"; fi
  exit 0
fi

# ---- 参数校验 ----
# Reject updates to an uninstalled data directory before touching checkpoints, packages, or background state.
if [ "$UPDATE" = 1 ] && [ ! -f "$PAM_HOME_DIR/config.toml" ]; then
  echo "--update 要在已经装好的数据目录上跑（${PAM_HOME_DIR}/config.toml 不存在）" >&2
  exit 2
fi
if [ "$NO_RELAY" = 1 ]; then
  if [ -n "$JOIN_CODE" ]; then echo "--no-relay 和 --join 只能二选一" >&2; exit 2; fi
elif [ -n "$JOIN_CODE" ]; then
  if ! [[ "$JOIN_CODE" =~ ^J-[A-Za-z0-9]{4,32}$ ]]; then echo "加入码格式不对：${JOIN_CODE}（应为 J-xxxxxxxx）" >&2; exit 2; fi
fi
# 没给 --join 也没给 --no-relay：在服务器上直接跑的。register 步自己向中继要加入码，结尾用 pam pair 打印二维码和链接让设备加入（照 tailscale up --qr）
SELF_PAIR=0
if [ "$NO_RELAY" != 1 ] && [ -z "$JOIN_CODE" ]; then SELF_PAIR=1; fi
GW_HOSTS="127.0.0.1"
for h in ${EXTRA_HOSTS[@]+"${EXTRA_HOSTS[@]}"}; do
  case "$h" in 0.0.0.0|::|"[::]") echo "--extra-host 不接受 ${h}：写这台机器的局域网 / tailnet 地址" >&2; exit 2 ;; esac
  if ! [[ "$h" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ || "$h" =~ ^[0-9A-Fa-f:]*:[0-9A-Fa-f:]*$ ]]; then echo "--extra-host 要是 IP 地址：${h}" >&2; exit 2; fi
  case ",$GW_HOSTS," in *",$h,"*) ;; *) GW_HOSTS="$GW_HOSTS,$h" ;; esac
done
HOST_FLAGS="--host ${GW_HOSTS//,/ --host }"  # 地址只有数字、点、冒号（上面校验过），不加引号按空格拆词是安全的
if [ "$PAM_PORT" != auto ] && { ! [[ "$PAM_PORT" =~ ^[0-9]+$ ]] || [ "$PAM_PORT" -lt 1024 ] || [ "$PAM_PORT" -gt 65535 ]; }; then echo "--port 要是 1024–65535 或 auto：${PAM_PORT}" >&2; exit 2; fi
# ---- familiar.env：地址与口令的唯一来源 ----
FAMILIAR_ENV="$PAM_HOME_DIR/familiar.env"
EXISTING_CONFIG=0
if [ -f "$PAM_HOME_DIR/config.toml" ] || [ -f "$FAMILIAR_ENV" ]; then EXISTING_CONFIG=1; fi
# 写 familiar.env 的闸门：改名迁移读过旧文件之前一个字节都不写。安装器先写这条路正是旧地址与登记口令被默认值顶掉的原因。
WRITE_ENV=0
NO_RELAY_REQUESTED="$NO_RELAY"
# 文件里生效的值（同名多行取最后一行，两端成对引号去掉）；没写返回 1
familiar_get() {
  local k="$1" line v="" found=1
  [ -f "$FAMILIAR_ENV" ] || return 1
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    [[ "$line" =~ ^[[:space:]]*# ]] && continue
    if [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?"$k"[[:space:]]*=(.*)$ ]]; then v="${BASH_REMATCH[2]}"; found=0; fi
  done <"$FAMILIAR_ENV"
  [ "$found" = 0 ] || return 1
  v="${v#"${v%%[![:space:]]*}"}"; v="${v%"${v##*[![:space:]]}"}"
  case "$v" in \"*\") v="${v#\"}"; v="${v%\"}" ;; \'*\') v="${v#\'}"; v="${v%\'}" ;; esac
  printf '%s' "$v"
}
# 写 KEY=VALUE：生效的那行原地改（同名重复行只留这一行），没有就追加，注释和其他行原样；文件 0600，临时文件再 mv
familiar_put() {
  local k="$1" v="$2" tmp="$FAMILIAR_ENV.tmp.$$" line done=0
  mkdir -p "$PAM_HOME_DIR" && chmod 700 "$PAM_HOME_DIR" 2>/dev/null || true
  (
    umask 077
    {
      if [ -f "$FAMILIAR_ENV" ]; then
        while IFS= read -r line || [ -n "$line" ]; do
          if [[ ! "$line" =~ ^[[:space:]]*# ]] && [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?"$k"[[:space:]]*= ]]; then
            [ "$done" = 1 ] || printf '%s=%s\n' "$k" "$v"
            done=1
          else printf '%s\n' "$line"; fi
        done <"$FAMILIAR_ENV"
      fi
      [ "$done" = 1 ] || printf '%s=%s\n' "$k" "$v"
    } >"$tmp"
  ) && mv "$tmp" "$FAMILIAR_ENV" || { rm -f "$tmp"; echo "写不了 ${FAMILIAR_ENV}" >&2; exit 2; }
  chmod 600 "$FAMILIAR_ENV" 2>/dev/null || true
}
# 值的写法：地址是 http(s)://…（可以有多个，空格分隔），口令只含字母数字 . _ -；不合格直接拒绝，不写进文件
familiar_check() {
  local name="$1" val="$2" w
  case "$name" in
    PAM_RELAY_JOIN_TOKEN) [[ "$val" =~ ^[A-Za-z0-9._-]*$ ]] || { echo "${name} 只能含字母、数字和 . _ -" >&2; exit 2; } ;;
    PAM_MIRROR|PAM_REPO_URL) [[ "$val" =~ ^[^[:space:]\"\'\\$\`]*$ ]] || { echo "${name} 的值不能含空白、引号或 \$ \`" >&2; exit 2; } ;;
    *) for w in $val; do [[ "$w" =~ ^https?://[A-Za-z0-9._~:/?#@!\&\(\)*+,\;=%\$\{\}-]+$ ]] || { echo "${name} 要是 http(s):// 开头的地址（空格分隔可写多个）：${w}" >&2; exit 2; }; done ;;
  esac
}
# 解出 NAME 的值放进 FAMILIAR_VAL：这一次安装给的输入（同名环境变量，--dry-run 不写文件）> 文件里写的 > 默认值；
# 空值按配置表的 blank 规则（默认：当没写；empty：就是空）。输入只是对文件的一次改写，装完之后没有任何优先级。
familiar_resolve() {
  local name="$1" def="$2" blank="${3:-default}" v
  if [ "${!name+x}" = x ] && { [ -n "${!name}" ] || [ "$blank" = empty ]; }; then
    FAMILIAR_VAL="${!name}"; familiar_check "$name" "$FAMILIAR_VAL"
    # 更新（--update）不改配置：环境变量只是这一次的输入。WRITE_ENV=0 = 改名迁移还没读过旧文件，一个字节都不写。
    if [ "$DRY_RUN" != 1 ] && [ "$UPDATE" != 1 ] && [ "$WRITE_ENV" = 1 ]; then familiar_put "$name" "$FAMILIAR_VAL"; fi
  elif v="$(familiar_get "$name")"; then
    FAMILIAR_VAL="$v"; { [ -n "$FAMILIAR_VAL" ] || [ "$blank" = empty ]; } || FAMILIAR_VAL="$def"
  else FAMILIAR_VAL="$def"; fi
}
[ -z "$RELAY_FLAG" ] || export PAM_RELAY_URL="$RELAY_FLAG"
familiar_load_relay() {  # 中继相关（包里的默认配置补进文件后要重新取一遍）
  familiar_resolve PAM_RELAY_URL "$DEF_RELAY_URL"; RELAY_URL="${FAMILIAR_VAL%/}"
  familiar_resolve PAM_RELAY_JOIN_TOKEN "$DEF_JOIN_TOKEN"; RELAY_JOIN_TOKEN="$FAMILIAR_VAL"
  familiar_resolve PAM_SHARE_RELAY_URL "$DEF_SHARE_RELAY_URL" empty; SHARE_RELAY="$FAMILIAR_VAL"
  NO_RELAY="$NO_RELAY_REQUESTED"
  [ -n "$RELAY_URL" ] || NO_RELAY=1  # 包带地址时重新取值；仍尊重显式 --no-relay
}
familiar_load() {
  local site_explicit=0 dist_explicit=0
  if [ -n "${PAM_SITE_URL:-}" ] || [ -n "$(familiar_get PAM_SITE_URL || true)" ]; then site_explicit=1; fi
  if [ -n "${PAM_DIST_URL:-}" ] || [ -n "$(familiar_get PAM_DIST_URL || true)" ]; then dist_explicit=1; fi
  familiar_resolve PAM_SITE_URL "$DEF_SITE_URL"; SITE_URL="${FAMILIAR_VAL%/}"
  familiar_load_relay
  if [ "$dist_explicit" = 1 ]; then
    familiar_resolve PAM_DIST_URL ""; DIST_URLS="${FAMILIAR_VAL//'${PAM_SITE_URL}'/$SITE_URL}"
  elif [ "$site_explicit" = 1 ]; then
    DIST_URLS="${SITE_URL}/v1/app"
  else
    DIST_URLS=""
  fi
  [ -n "$SITE_URL" ] || DIST_URLS="$(printf '%s\n' $DIST_URLS | { grep -v '^/' || true; } | tr '\n' ' ')"  # 站点没配：去掉由站点拼出来的那一项
  familiar_resolve PAM_MIRROR "$DEF_MIRROR"; MIRROR="$FAMILIAR_VAL"
  familiar_resolve PAM_REPO_URL ""; REPO_URL="$FAMILIAR_VAL"
}
# Fresh installs can use the bundled defaults before Core starts. Core migrates existing files separately.
familiar_seed_from_package() {
  local pkg="$REPO_DIR/core/familiar.env" line k v bundled_relay resolved_relay
  # 写包内默认值也必须过 WRITE_ENV 闸门：迁移读过旧文件之前，任何写 familiar.env 的路径都不许先跑（闸门要长在每个写入者身上，不能只靠调用点）
  if [ "$DRY_RUN" = 1 ] || [ "$UPDATE" = 1 ] || [ "$EXISTING_CONFIG" = 1 ] || [ "$WRITE_ENV" != 1 ] || [ ! -f "$pkg" ]; then return 0; fi
  bundled_relay="$(FAMILIAR_ENV="$pkg" familiar_get PAM_RELAY_URL || true)"
  resolved_relay="$(familiar_get PAM_RELAY_URL || true)"
  resolved_relay="${resolved_relay:-$bundled_relay}"
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    [[ "$line" =~ ^[[:space:]]*# ]] && continue
    [[ "$line" =~ ^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*=(.*)$ ]] || continue
    k="${BASH_REMATCH[1]}"; v="${BASH_REMATCH[2]}"
    v="${v#"${v%%[![:space:]]*}"}"; v="${v%"${v##*[![:space:]]}"}"
    case "$k" in PAM_SITE_URL|PAM_RELAY_URL|PAM_RELAY_JOIN_TOKEN|PAM_SHARE_RELAY_URL|PAM_DIST_URL|PAM_MIRROR|PAM_REPO_URL) ;; *) continue ;; esac
    if [ "$k" = PAM_RELAY_JOIN_TOKEN ] && { [ -z "$bundled_relay" ] || [ "${resolved_relay%/}" != "${bundled_relay%/}" ]; }; then continue; fi
    ! familiar_get "$k" >/dev/null || continue
    familiar_check "$k" "$v"; familiar_put "$k" "$v"
  done <"$pkg"
  return 0
}
familiar_load
# An update may predate the data-directory seed. Use only the installed package's
# download endpoints, without migrating or overwriting the user's configuration.
if [ "$UPDATE" = 1 ] && [ -z "${DIST_URLS// /}" ]; then
  package_env="$REPO_DIR/core/familiar.env"
  package_site="$(FAMILIAR_ENV="$package_env" familiar_get PAM_SITE_URL || true)"
  package_dist="$(FAMILIAR_ENV="$package_env" familiar_get PAM_DIST_URL || true)"
  if [ -n "$package_dist" ]; then
    DIST_URLS="${package_dist//'${PAM_SITE_URL}'/${package_site%/}}"
  elif [ -n "$package_site" ]; then
    DIST_URLS="${package_site%/}/v1/app"
  fi
fi
if [ -z "${DIST_URLS// /}" ]; then
  DIST_URLS="${PAM_BOOTSTRAP_DIST_URL:-$BOOTSTRAP_DIST_URL}"
  familiar_check PAM_DIST_URL "$DIST_URLS"
fi
if [ -z "${DIST_URLS// /}" ]; then
  DIST_URLS="${DEF_DIST_URL//'${PAM_SITE_URL}'/$SITE_URL}"
  [ -n "$SITE_URL" ] || DIST_URLS="$(printf '%s\n' $DIST_URLS | { grep -v '^/' || true; } | tr '\n' ' ')"
fi
case "$MIRROR" in auto|cn|off) ;; *) echo "PAM_MIRROR 只能是 auto / cn / off：${MIRROR}" >&2; exit 2 ;; esac
if ! [[ "$NODE_ID" =~ ^[a-z0-9][a-z0-9-]{0,47}$ ]]; then echo "--node-id 只能是小写字母、数字、-：${NODE_ID}" >&2; exit 2; fi
case "$RESERVED_NODES" in *" $NODE_ID "*) echo "--node-id 不能用 ${NODE_ID}（是现有固定节点）" >&2; exit 2 ;; esac
if [ "$PAM_HOME_DIR" = "$HOME/.pam" ]; then echo "--data-dir 不能是 ~/.pam（那是现有 Core 的数据目录）" >&2; exit 2; fi
if [ -n "$LOCAL_SRC" ]; then
  [ -f "$LOCAL_SRC/core/pyproject.toml" ] || { echo "--local-src 不是仓库根目录（缺 core/pyproject.toml）：${LOCAL_SRC}" >&2; exit 2; }
  REPO_DIR="$(cd "$LOCAL_SRC" && pwd)"
fi

# 已安装包的身份优先；新装入口必须同时给档与渠道。不开启其他档的更新。
package_identity() {
  python3 - "$1" "${2:-}" <<'PYIDENTITY'
import json, re, sys
from pathlib import Path
p = Path(sys.argv[1])
try:
    info = json.loads(p.read_text(encoding="utf-8"))
except FileNotFoundError:
    info = {}
except (OSError, ValueError):
    sys.exit("Core 更新身份文件损坏")
if not isinstance(info, dict):
    sys.exit("Core 更新身份文件无效")
profile = info.get("profile_id", "open")
channel = info.get("core_update_channel", "src" if profile == "open" else "")
valid = lambda v: isinstance(v, str) and re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", v)
local_source = bool(sys.argv[2])
if not valid(profile) or not (valid(channel) or (local_source and channel == "")) or (profile != "open" and channel == "src"):
    sys.exit("本安装包没有独立 Core 更新渠道；请用同配置档的桌面安装包升级")
print(profile, channel)
PYIDENTITY
}
identity_file="$REPO_DIR/core/BUILD_INFO.json"
if [ -z "$LOCAL_SRC" ] && [ ! -f "$identity_file" ] && [ -n "${BASH_SOURCE[0]:-}" ]; then
  packaged_info="$(dirname "${BASH_SOURCE[0]}")/../BUILD_INFO.json"
  [ ! -f "$packaged_info" ] || identity_file="$packaged_info"
fi
if [ -f "$identity_file" ]; then
  package_ids="$(package_identity "$identity_file" "$LOCAL_SRC")" || exit 2
  read -r installed_profile installed_channel <<<"$package_ids"
  if { [ -n "$PROFILE_ID" ] && [ "$PROFILE_ID" != "$installed_profile" ]; } || { [ -n "$CORE_CHANNEL" ] && [ "$CORE_CHANNEL" != "$installed_channel" ]; }; then
    echo "安装入口与已有 Core 的配置档或更新渠道不一致，停止更新" >&2; exit 2
  fi
  PROFILE_ID="$installed_profile"; CORE_CHANNEL="$installed_channel"
elif [ -z "$PROFILE_ID" ] && [ -z "$CORE_CHANNEL" ]; then
  PROFILE_ID=open; CORE_CHANNEL=src
fi
if ! [[ "$PROFILE_ID" =~ ^[a-z][a-z0-9]*(-[a-z0-9]+)*$ ]] || { ! [[ "$CORE_CHANNEL" =~ ^[a-z][a-z0-9]*(-[a-z0-9]+)*$ ]] && { [ -z "$LOCAL_SRC" ] || [ -n "$CORE_CHANNEL" ]; }; } || { [ "$PROFILE_ID" != open ] && [ "$CORE_CHANNEL" = src ]; }; then
  echo "必须提供完整、有效且独立的 Core 配置档与更新渠道" >&2; exit 2
fi

# ---- 进度与工具函数 ----
# STEP protocol: each of 6 ids emitted once. begin/finish are internal helpers (no-op for sub-steps).

FAIL_REASON=""  # die() 设置，on_exit 用来输出结构化中文原因
STATE_FILE="$PAM_HOME_DIR/install.state"

step_done() {
  if [ "$DRY_RUN" != 1 ]; then
    checkpoint "$1"
  fi
  echo "STEP:done:$1"
  STEP_CUR=""
}
checkpoint() {
  [ "$DRY_RUN" = 1 ] || { grep -qx "done:$1" "$STATE_FILE" || printf 'done:%s\n' "$1" >> "$STATE_FILE"; }
}
already() { [ "$FRESH" != 1 ] && [ "$DRY_RUN" != 1 ] && grep -qx "done:$1" "$STATE_FILE"; }

on_exit() {
  local rc=$?
  [ "$rc" -eq 0 ] && return
  [ -z "${STEP_CUR:-}" ] && return
  local reason="${FAIL_REASON:-}"
  if [ -z "$reason" ]; then
    case "$STEP_CUR" in
      preflight) reason="预检没通过（退出码 ${rc}），点重试再查一次" ;;
      download)  reason="下载 Core 安装包失败（退出码 ${rc}），点重试会接着下" ;;
      install)   reason="安装依赖失败（退出码 ${rc}），点重试会接着装；日志在 ${INSTALL_LOG}" ;;
      register)  reason="中继注册失败（退出码 ${rc}），点重试" ;;
      start)     reason="启动服务失败（退出码 ${rc}）" ;;
      *)         reason="安装失败（${STEP_CUR}，退出码 ${rc}）" ;;
    esac
  fi
  echo "STEP:fail:${STEP_CUR}:${reason}"
  # 向中继上报错误（最多等 5 s，失败忽略）
  if [ -n "${JOIN_CODE:-}" ] && command -v curl >/dev/null 2>&1; then
    reason_escaped=$(printf '%s' "$reason" | sed 's/\\/\\\\/g; s/"/\\"/g')
    curl -fsSL --max-time 5 -X POST "${RELAY_URL}/report-error?code=${JOIN_CODE}" \
      -H "Content-Type: application/json" \
      -d "{\"reason\":\"${reason_escaped}\"}" >/dev/null 2>&1 || true
  fi
}
trap on_exit EXIT
warn() { echo "警告：$*" >&2; }
die() { FAIL_REASON="$*"; echo "错误：$*" >&2; exit 1; }
run() { if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] $*"; else "$@"; fi; }
# 直接用装好的 venv：uv run 会顺手把 dev 依赖也同步一遍（多下几十 MB，国内机器上慢）
pam() { (cd "$REPO_DIR/core" && .venv/bin/pam --data-dir "$PAM_HOME_DIR" "$@"); }
INSTALL_LOG="$PAM_HOME_DIR/logs/install.log"

# ---- 网络：可达性、失败原因、国内镜像 ----
reach() { curl -fsS -o /dev/null -m "${2:-6}" "$1" 2>/dev/null; }
host_of() { printf '%s' "$1" | sed -E 's#^[a-z]+://([^/:]+).*#\1#'; }
curl_why() {  # curl 退出码 → 给人看的原因
  case "$1" in
    6) echo "解析不了域名（DNS）" ;;
    7) echo "连接被拒绝或到不了" ;;
    28) echo "网络超时" ;;
    35|51|58|60) echo "TLS / 证书握手失败" ;;
    18|56) echo "下载到一半断了" ;;
    *) echo "curl 退出码 $1" ;;
  esac
}
CN_PYPI=(https://pypi.tuna.tsinghua.edu.cn/simple https://mirrors.aliyun.com/pypi/simple)  # 只用来装 uv（还没下安装包）；依赖的镜像以安装包里的 policy deps.toml 为准
CN_PYTHON="https://registry.npmmirror.com/-/binary/python-build-standalone"
CN_PLAYWRIGHT="https://cdn.npmmirror.com/binaries/playwright"
use_cn_mirrors() {  # $1 = 第几个 PyPI 镜像（0 清华 / 1 阿里）；用户自己设过的 UV_* / PLAYWRIGHT_* 不覆盖（除非是换源重试）
  local i="${1:-0}" pick=""
  if [ "$i" = 0 ] && [ -n "${UV_DEFAULT_INDEX:-}" ]; then pick="$UV_DEFAULT_INDEX"
  else
    for u in "${CN_PYPI[@]:$i}"; do if reach "$u/pip/" 8; then pick="$u"; break; fi; done
    [ -n "$pick" ] || pick="${CN_PYPI[$i]}"
  fi
  export UV_DEFAULT_INDEX="$pick"
  export UV_PYTHON_INSTALL_MIRROR="${UV_PYTHON_INSTALL_MIRROR:-$CN_PYTHON}"
  export PLAYWRIGHT_DOWNLOAD_HOST="${PLAYWRIGHT_DOWNLOAD_HOST:-$CN_PLAYWRIGHT}"
}
# uv 的 Linux wheel 里就是那个静态二进制：从 PyPI（或镜像）取最新正式版，校验 SHA256，解到 ~/.local/bin/uv
uv_from_pypi() {
  python3 - "$1" "$HOME/.local/bin" <<'PY'
import hashlib, io, os, platform, re, sys, urllib.parse, urllib.request, zipfile
idx, dest = sys.argv[1].rstrip("/") + "/uv/", sys.argv[2]
arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(platform.machine().lower())
if not arch:
    sys.exit(f"不支持的 CPU 架构 {platform.machine()}")
get = lambda u, t: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "curl/8"}), timeout=t).read()
best = None
for href in re.findall(r'href="([^"]+)"', get(idx, 30).decode("utf-8", "replace")):
    name = urllib.parse.unquote(href.split("#")[0].rsplit("/", 1)[-1])
    m = re.fullmatch(r"uv-(\d+(?:\.\d+)*)-py3-none-(.+)\.whl", name)
    if m and "manylinux" in m[2] and arch in m[2]:
        v = tuple(int(x) for x in m[1].split("."))
        if best is None or v > best[0]:
            best = (v, urllib.parse.urljoin(idx, href.split("#")[0]), (re.search(r"sha256=([0-9a-f]{64})", href) or [None, ""])[1])
if not best:
    sys.exit(f"{idx} 里没有 {arch} 的 uv")
data = get(best[1], 300)
if best[2] and hashlib.sha256(data).hexdigest() != best[2]:
    sys.exit("uv 下载不完整（SHA256 不对）")
z = zipfile.ZipFile(io.BytesIO(data))
member = next(n for n in z.namelist() if n.endswith("/scripts/uv"))
os.makedirs(dest, exist_ok=True)
tmp = os.path.join(dest, ".uv.part")
with open(tmp, "wb") as f:
    f.write(z.read(member))
os.chmod(tmp, 0o755)
os.replace(tmp, os.path.join(dest, "uv"))
print("  uv " + ".".join(map(str, best[0])) + " ← " + urllib.parse.urlsplit(best[1]).netloc)
PY
}
uv_from_astral() { sh -c 'curl -LsSf -m 120 https://astral.sh/uv/install.sh | sh' >/dev/null; }
port_free() { python3 -c 'import socket, sys; s = socket.socket(); s.bind(("127.0.0.1", int(sys.argv[1]))); s.close()' "$1" 2>/dev/null; }
config_port() { [ -f "$PAM_HOME_DIR/config.toml" ] && awk '/^\[gateway\]/{g=1; next} /^\[/{g=0} g && /^port *=/{gsub(/[^0-9]/, ""); print; exit}' "$PAM_HOME_DIR/config.toml"; }

# ---- 后台安装（--background）：App 只负责轮询 <data-dir>/install-run/，ssh 断了安装照跑 ----
# 密钥只经管道交给后台那一份脚本的 stdin，不落盘；后台那份就是普通的前台安装（不带 --background），输出全进 log
if [ "$BACKGROUND" = 1 ] && [ "$DRY_RUN" != 1 ]; then
  bg_fail() { echo "BG:fail:$*"; exit 1; }
  if [ "$SECRETS_STDIN" = 1 ]; then
    IFS= read -r SUDO_PW || SUDO_PW=""
    IFS= read -r stdin_claim || stdin_claim=""
    [ -z "$stdin_claim" ] || CLAIM="$stdin_claim"
  fi
  RUN_DIR="$PAM_HOME_DIR/install-run"
  mkdir -p "$RUN_DIR" && chmod 700 "$PAM_HOME_DIR" "$RUN_DIR" 2>/dev/null || bg_fail "建不了 ${RUN_DIR}"
  RUN_KEY="${JOIN_CODE:-local}"
  old_pid="$(cat "$RUN_DIR/pid" 2>/dev/null || true)"
  old_alive=0
  if [ -n "$old_pid" ] && [ ! -f "$RUN_DIR/exit" ] && run_alive "$RUN_DIR"; then old_alive=1; fi
  # 同码只接上还活着的、或成功装完的；上一次失败了（exit 非 0）就按续装记录重新跑，不接一个已经失败的安装
  if [ "$(cat "$RUN_DIR/join" 2>/dev/null || true)" = "$RUN_KEY" ] && { [ "$old_alive" = 1 ] || [ "$(cat "$RUN_DIR/exit" 2>/dev/null)" = 0 ]; }; then
    echo "BG:attached"; exit 0
  fi
  # 没有 setsid 时后台那一组不是独立进程组，按父子关系一层层停
  kill_tree() { local c; for c in $(pgrep -P "$1" 2>/dev/null); do kill_tree "$c" "$2"; done; kill "-$2" "$1" 2>/dev/null || true; }
  if [ "$old_alive" = 1 ]; then  # 上一次（别的加入码）还在跑：停掉整组，再按续装记录接着装
    kill -TERM -- "-$old_pid" 2>/dev/null || kill_tree "$old_pid" TERM
    for _ in $(seq 1 20); do kill -0 "$old_pid" 2>/dev/null || break; sleep 1; done
    kill -KILL -- "-$old_pid" 2>/dev/null || kill_tree "$old_pid" KILL
  fi
  rm -f "$RUN_DIR/exit" "$RUN_DIR/exit.part" "$RUN_DIR/log" "$RUN_DIR/pid" "$RUN_DIR/start"
  if [ -f "$0" ] && [ -r "$0" ]; then cp "$0" "$RUN_DIR/install_core.sh"
  elif [ -n "${BASH_EXECUTION_STRING:-}" ]; then printf '%s\n' "$BASH_EXECUTION_STRING" > "$RUN_DIR/install_core.sh"
  else bg_fail "--background 要用文件运行（bash install_core.sh …）"; fi
  printf '%s\n' "$RUN_KEY" > "$RUN_DIR/join"
  child_args=()
  for a in ${ORIG_ARGS[@]+"${ORIG_ARGS[@]}"}; do
    case "$a" in --background|--secrets-stdin) ;; *) child_args+=("$a") ;; esac
  done
  # claim 不经 --claim 参数（会进 ps），和 sudo 密码一起从 stdin 给
  for i in "${!child_args[@]}"; do
    if [ "${child_args[$i]}" = --claim ]; then unset 'child_args[i]'; unset "child_args[$((i + 1))]"; fi
  done
  runner='d=$1; shift; bash "$d/install_core.sh" "$@" --secrets-stdin; echo $? > "$d/exit.part"; mv -f "$d/exit.part" "$d/exit"'
  launcher=(bash -c "$runner" pam-install "$RUN_DIR" ${child_args[@]+"${child_args[@]}"})
  how=nohup
  if command -v systemd-run >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1 \
     && [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" = yes ]; then
    # 没开 linger 时 user 级 systemd 跟着登录会话走，ssh 一断 scope 也没了，那样不如 setsid nohup
    launcher=(systemd-run --user --scope --quiet --collect --unit "pam-install-$(date +%s)" "${launcher[@]}"); how=systemd
  fi
  command -v setsid >/dev/null 2>&1 && launcher=(setsid "${launcher[@]}")
  printf '%s\n%s\n' "$SUDO_PW" "$CLAIM" | nohup "${launcher[@]}" >>"$RUN_DIR/log" 2>&1 &
  echo "$!" > "$RUN_DIR/pid"
  proc_start "$!" > "$RUN_DIR/start"  # 判活时 pid 和启动标识都对上才算这一次还在跑
  echo "BG:started:${how}"
  exit 0
fi

# ---- 空间闸（tests/test_install_disk_gate.py 只把这一段源进来跑，改的时候留好这两行标记）----
# 量哪个卷：数据目录 $PAM_HOME_DIR 所在的卷——真装写进去的就是它（代码、venv、SQLite、日志、Chromium）。
# 口径：df -P 的 Available（第 4 列）= 非特权用户可用块，也就是 statvfs 的 f_bavail：已经扣掉 ext4/xfs 给 root 留的
#   保留块（默认 5%），比 f_bfree 更接近「装得下吗」；-k 固定 KB、-P 固定 POSIX 单行输出（不因长设备名换行把 NR==2 打偏）。
# 谁挡谁不挡：真装按门槛停；--dry-run 一个字节都不写，量不够只警告，绝不因此退 1（用户在磁盘紧的机器上也得能「看看会做什么」）。
# 覆盖：PAM_INSTALL_MIN_FREE_MB=<整数 MB>，0 = 不挡；读到非整数直接报错，不悄悄退回默认值（运维写错了要看得见）。
disk_free_mb() {  # $1=目录；不存在就往上找第一个存在的祖先（--dry-run 不建目录，也就不能只量叶子）
  local d="$1" kb
  while [ -n "$d" ] && [ ! -d "$d" ]; do
    [ "$d" = / ] && break
    d="$(dirname "$d")"
  done
  [ -d "$d" ] || return 0
  kb="$(df -Pk "$d" 2>/dev/null | awk 'NR==2{print $4}')" || return 0
  case "$kb" in ''|*[!0-9]*) return 0 ;; esac  # 量不出来（df 不在、路径怪）：回空，不拿 0 去误判
  printf '%s\n' "$(( kb / 1024 ))"
}

disk_gate() {  # ${1} = 量的目录（预检传 ${PAM_HOME_DIR}）
  local dir="${1:-$PAM_HOME_DIR}" min="${PAM_INSTALL_MIN_FREE_MB-$MIN_DISK_MB}" mb
  case "$min" in ''|*[!0-9]*) die "PAM_INSTALL_MIN_FREE_MB 要写整数 MB（当前：${min}）" ;; esac
  mb="$(disk_free_mb "$dir")"
  if [ -z "$mb" ]; then
    warn "量不出 ${dir} 所在卷的可用空间（df 用不了），按装得下继续"
    return 0
  fi
  echo "  可用磁盘：${mb} MB（${dir} 所在卷；门槛 ${min} MB）"
  if [ "$mb" -ge "$min" ]; then return 0; fi
  if [ "$DRY_RUN" = 1 ]; then
    warn "磁盘只剩 ${mb} MB，低于真装门槛 ${min} MB；--dry-run 不写任何东西，照常往下走"
    return 0
  fi
  die "磁盘不足 ${min} MB（当前 ${mb} MB）"
}
# ---- 空间闸 end ----

# ---- precheck ----
echo "STEP:start:preflight"; STEP_CUR=preflight; echo "==> [preflight] 预检"
if [ "$SECRETS_STDIN" = 1 ]; then
  IFS= read -r SUDO_PW || SUDO_PW=""  # 第 1 行：sudo 密码（root 用户写空行）
  IFS= read -r stdin_claim || stdin_claim=""  # 第 2 行：claim（不需要就写空行）
  [ -z "$stdin_claim" ] || CLAIM="$stdin_claim"
  exec </dev/null  # 后面的子进程不再读 stdin
fi
if [ -n "$CLAIM" ] && [ "${#CLAIM}" -lt 16 ]; then die "claim 至少 16 个字符"; fi
if [ "$DRY_RUN" != 1 ]; then
  mkdir -p "$PAM_HOME_DIR"  # 真装才开始写：数据目录（含它的父目录）由这里建，--dry-run 不碰文件系统
  if [ "$FRESH" = 1 ] || ! grep -Fxq "repo:$REPO_DIR" "$STATE_FILE" 2>/dev/null; then
    (umask 077; printf 'repo:%s\n' "$REPO_DIR" > "$STATE_FILE")
  fi
fi
export PATH="$HOME/.local/bin:$PATH"
if [ -r /etc/os-release ]; then echo "  系统：$(. /etc/os-release; echo "${PRETTY_NAME:-unknown}")"; fi
[ "$(uname -s)" = Linux ] || warn "不是 Linux，只能用来联调（--no-systemd）"
if [ -r /proc/meminfo ]; then
  mem_mb=$(( $(awk '/^MemTotal:/{print $2}' /proc/meminfo) / 1024 ))
  echo "  内存：${mem_mb} MB"
  [ "$mem_mb" -ge "$MIN_MEM_MB" ] || die "内存不足 ${MIN_MEM_MB} MB（当前 ${mem_mb} MB）"
fi
disk_gate "$PAM_HOME_DIR"
for c in curl python3; do command -v "$c" >/dev/null || die "缺少 ${c}（系统自带的软件包里就有，装上后点重试）"; done
[ -z "$REPO_URL" ] || [ -n "$LOCAL_SRC" ] || command -v git >/dev/null || die "设了 PAM_REPO_URL 但没有 git"
[ "$NO_SYSTEMD" = 1 ] || [ "$DRY_RUN" = 1 ] || command -v systemctl >/dev/null || die "没有 systemctl；联调用 --no-systemd"
if [ "$PAM_PORT" = auto ]; then
  PAM_PORT="$(config_port || true)"
  if [ -z "$PAM_PORT" ]; then
    for p in $(seq 18820 18899); do if port_free "$p"; then PAM_PORT="$p"; break; fi; done
    [ -n "$PAM_PORT" ] || die "18820–18899 的端口都被占了"
  fi
fi
if [ "$MIRROR" = auto ]; then
  if reach https://www.google.com/generate_204 5; then MIRROR=off; else MIRROR=cn; fi
fi
[ "$MIRROR" != cn ] || use_cn_mirrors 0
export UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT:-60}"
echo "  网络：$([ "$MIRROR" = cn ] && echo "国内镜像（依赖 $(host_of "$UV_DEFAULT_INDEX")、Python / Chromium npmmirror）" || echo "官方源")"
HAVE_SUDO=0
if [ -n "$SUDO_PW" ]; then
  if [ "$DRY_RUN" = 1 ]; then HAVE_SUDO=1
  elif printf '%s\n' "$SUDO_PW" | sudo -S -p '' -v 2>/dev/null; then HAVE_SUDO=1
  else warn "sudo 密码不对或没有 sudo 权限，跳过要 sudo 的步骤"; SUDO_PW=""; fi
elif sudo -n true 2>/dev/null; then HAVE_SUDO=1
fi
echo "  节点：${NODE_ID}；数据目录：${PAM_HOME_DIR}；端口：${PAM_PORT}；sudo：$([ "$HAVE_SUDO" = 1 ] && echo 有 || echo 无)"
if command -v uv >/dev/null; then
  echo "  uv：$(uv --version)"
elif [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] 没有 uv：$([ "$MIRROR" = cn ] && echo "从 ${UV_DEFAULT_INDEX} 取 uv wheel" || echo "astral.sh 安装脚本，不行再从 PyPI 取 wheel")"
else
  echo "  没有 uv，安装到 ~/.local/bin"
  if [ "$MIRROR" = cn ]; then
    uv_from_pypi "$UV_DEFAULT_INDEX" || uv_from_pypi "${CN_PYPI[1]}" || uv_from_astral \
      || die "装 uv 失败：$(host_of "$UV_DEFAULT_INDEX")、$(host_of "${CN_PYPI[1]}") 和 astral.sh 都下不下来（网络问题），网络恢复后点重试"
  else
    uv_from_astral || uv_from_pypi https://pypi.org/simple || uv_from_pypi "${CN_PYPI[0]}" \
      || die "装 uv 失败：astral.sh 和 pypi.org 都下不下来（网络问题），网络恢复后点重试"
  fi
  export PATH="$HOME/.local/bin:$PATH"
  command -v uv >/dev/null || die "uv 装完了但找不到 ~/.local/bin/uv"
  # 记下 uv 是 Familiar 自己装的：npx @yoliyoli/familiar uninstall / machine.uninstall 只在有这个标记时才删 uv 和它的缓存（用户原来就有的 uv 不碰）
  mkdir -p "$PAM_HOME_DIR" && : > "$PAM_HOME_DIR/uv-installed-by-familiar" || true
fi
step_done preflight

# ---- download：发版时打的 Core 安装包（core-src.zip）----
# 先读 <站点>/v1/app/manifest?platform=core&channel=src 拿地址和 SHA256；同一个包已经装过就不重下；下载按 SHA256 存 .part，断了续传
fetch_pkg() {
  local base origin code rc url sha ver part got errs="" net=0 dl="$PAM_HOME_DIR/dl"
  mkdir -p "$dl"
  [ -n "${DIST_URLS// /}" ] || die "没有配置安装包站点：用 PAM_DIST_URL（或 PAM_SITE_URL）指向发布安装包的站点后再运行"
  for base in $DIST_URLS; do
    base="${base%/}"; origin="$(printf '%s' "$base" | sed -E 's#^(https?://[^/]+).*#\1#')"
    rc=0; code=$(curl -sS -m 30 --retry 2 -o "$dl/manifest.json" -w '%{http_code}' "$base/manifest?platform=core&channel=${CORE_CHANNEL}" 2>/dev/null) || rc=$?
    if [ "$code" != 200 ]; then
      if [ "$code" = 404 ]; then errs+="；$(host_of "$base") 上没有 Core 安装包（404，这个版本没发布安装包）"
      elif [ "${code:-000}" = 000 ]; then net=1; errs+="；连不上 $(host_of "$base")（$(curl_why "$rc")）"
      else errs+="；$(host_of "$base") 返回 HTTP ${code}"; fi
      continue
    fi
    read -r url sha ver < <(python3 -c 'import json, sys; m = json.load(open(sys.argv[1])); print(m.get("url", "-"), m.get("sha256", "-"), m.get("version") or "-")' "$dl/manifest.json" 2>/dev/null) || true
    if ! [[ "${sha:-}" =~ ^[0-9a-f]{64}$ && "${url:-}" =~ ^/v1/app/(i/${sha:0:16}/)?[A-Za-z0-9._-]+\.zip$ ]]; then errs+="；$(host_of "$base") 的安装包清单看不懂"; continue; fi
    if [ -f "$REPO_DIR/core/pyproject.toml" ] && [ "$(cat "$REPO_DIR/.pam-dist" 2>/dev/null)" = "$sha" ]; then
      echo "  已经是这个安装包（Core ${ver}），不重下"; return 0
    fi
    part="$dl/$sha.part"
    echo "  下载 Core ${ver}：${origin}${url}"
    rc=0; code=$(curl -sS -m 900 --retry 3 --retry-delay 2 -C - -o "$part" -w '%{http_code}' "${origin}${url}") || rc=$?
    [ "$code" = 416 ] && rc=0  # 上次已经下完：服务器回 416，按 SHA256 判
    got="$(python3 -c 'import hashlib, sys; h = hashlib.sha256(); f = open(sys.argv[1], "rb"); [h.update(b) for b in iter(lambda: f.read(1 << 20), b"")]; print(h.hexdigest())' "$part" 2>/dev/null || true)"
    if [ "$got" != "$sha" ]; then
      if [ "$code" = 404 ]; then rm -f "$part"; errs+="；$(host_of "$base") 登记了 Core ${ver} 的安装包，但文件不在（404，发布方漏传了，不是你的网络）"
      elif [ "$rc" != 0 ]; then net=1; errs+="；从 $(host_of "$base") 下载中断（$(curl_why "$rc")，已下的部分留着，重试接着下）"
      else rm -f "$part"; errs+="；从 $(host_of "$base") 下到的安装包校验不对（HTTP ${code}），已删掉"; fi
      continue
    fi
    rm -rf "$REPO_DIR.new"
    python3 -m zipfile -e "$part" "$REPO_DIR.new" && [ -f "$REPO_DIR.new/core/pyproject.toml" ] \
      || { rm -rf "$REPO_DIR.new"; FAIL_REASON="解压 Core 安装包失败（磁盘满了或包坏了），点重试"; return 1; }
    package_ids="$(package_identity "$REPO_DIR.new/core/BUILD_INFO.json")" || { rm -rf "$REPO_DIR.new"; FAIL_REASON="下载包没有有效的 Core 更新身份，原安装未改变"; return 1; }
    if [ "$package_ids" != "$PROFILE_ID $CORE_CHANNEL" ]; then
      rm -rf "$REPO_DIR.new"; FAIL_REASON="下载包的配置档或更新渠道不匹配，原安装未改变"; return 1
    fi
    [ ! -d "$REPO_DIR/core/.venv" ] || mv "$REPO_DIR/core/.venv" "$REPO_DIR.new/core/.venv"  # 留着已装的依赖，uv sync 只补差
    # 上一版留到依赖装好（install 步）再删：新依赖装不上就退回去（rollback_pkg）
    if [ -d "$REPO_DIR" ]; then rm -rf "$REPO_DIR.old"; mv "$REPO_DIR" "$REPO_DIR.old"; fi
    mv "$REPO_DIR.new" "$REPO_DIR"
    printf '%s\n' "$sha" > "$REPO_DIR/.pam-dist"; rm -f "$part"
    DOWNLOAD_CHANGED=1
    return 0
  done
  if [ "$net" = 1 ]; then FAIL_REASON="拿不到 Core 安装包${errs}。网络恢复后点重试"
  else FAIL_REASON="拿不到 Core 安装包${errs}。这不是你这边的问题，我们补上安装包后点重试即可"; fi
  return 1
}
echo "STEP:start:download"; STEP_CUR=download; echo "==> [download] Core：${REPO_DIR}"
DOWNLOAD_CHANGED=0
if [ -n "$LOCAL_SRC" ]; then
  echo "  --local-src：直接用，不下载"
elif already download && [ -f "$REPO_DIR/core/pyproject.toml" ]; then
  echo "  上次已下载，跳过"
elif [ -n "$REPO_URL" ] || [ -d "$REPO_DIR/.git" ]; then  # 开发联调：git 仓库
  DOWNLOAD_CHANGED=1
  [ "$DRY_RUN" = 1 ] || printf 'repo:%s\ndone:preflight\n' "$REPO_DIR" > "$STATE_FILE"
  if [ -d "$REPO_DIR/.git" ]; then
    run git -C "$REPO_DIR" pull --ff-only || warn "git pull 没成功（离线 / 本地有改动 / 没有上游），用现有代码继续"
  else
    git_err=$(run git clone --depth 1 "https://${REPO_URL#https://}" "$REPO_DIR" 2>&1) || {
      case "$git_err" in
        *"could not read Username"*|*"Authentication failed"*|*"not found"*|*"403"*|*"404"*) die "拿不到代码：${REPO_URL} 不存在或没有访问权限（不是网络问题）" ;;
        *) die "git clone ${REPO_URL} 失败（网络问题）：$(printf '%s' "$git_err" | tail -1)" ;;
      esac
    }
  fi
elif [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] 读 ${DIST_URLS%% *}/manifest?platform=core&channel=${CORE_CHANNEL}，下载 Core 包、校验 SHA256、解到 ${REPO_DIR}"
else
  [ "$DRY_RUN" = 1 ] || printf 'repo:%s\ndone:preflight\n' "$REPO_DIR" > "$STATE_FILE"
  fetch_pkg || die "$FAIL_REASON"
fi
# ---- 改名前的配置文件 / 数据目录接管：和 Core 启动时那次是同一个入口（幂等，标记在就不做事）----
# 必须排在写包内默认值之前，也必须排在第一次写 familiar.env 之前（WRITE_ENV）：不然 <数据目录> 里改名前的配置文件里的地址与口令会被新写出来的键顶掉。
# 退出码 3 = 还有没做完的事（用户文件没动）：这轮不写包内默认值，下次启动会重试。
legacy_migrate() {
  local py="$REPO_DIR/core/.venv/bin/python"
  mkdir -p "$(dirname "$INSTALL_LOG")" 2>/dev/null || true
  if [ -x "$py" ]; then
    "$py" -m pam.conf.pre_rename_migration --data-dir "$PAM_HOME_DIR" --profile "$PROFILE_ID" >>"$INSTALL_LOG" 2>&1
  elif command -v python3 >/dev/null 2>&1; then
    PYTHONPATH="$REPO_DIR/core/src" python3 -m pam.conf.pre_rename_migration --data-dir "$PAM_HOME_DIR" --profile "$PROFILE_ID" >>"$INSTALL_LOG" 2>&1
  else
    return 1
  fi
}
MIGRATION_OK=1
if [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] 改名迁移：${PAM_HOME_DIR} 里改名前的配置文件 / 数据目录（幂等，标记在就跳过）"
else
  legacy_migrate || MIGRATION_OK=0  # 3 = 还有没做完的（用户文件没动），0 = 做完了
  [ "$MIGRATION_OK" = 1 ] || warn "改名迁移没做完：用户配置一个字节没动，这轮不写包内默认值，下次启动会重试（见 ${INSTALL_LOG}）"
fi
WRITE_ENV=1  # 迁移已经读过旧文件（并按键合并过）：这时才允许写 familiar.env
if [ -f "$FAMILIAR_ENV" ]; then EXISTING_CONFIG=1; fi  # 迁移可能刚建出当前文件名：那就不是全新安装了
if [ "$UPDATE" != 1 ] && [ "$MIGRATION_OK" = 1 ]; then
  familiar_seed_from_package; familiar_load_relay  # 包里的默认配置补进 familiar.env（登记口令等），再按文件重新取一遍值
fi
if [ "$UPDATE" != 1 ]; then familiar_load; fi  # 显式输入这时才落盘；迁移刚合并进来的用户值这时才生效（前面那次是只读的；--update 不改配置就不重取）
step_done download

# ---- build ----
# 失败按原因分：磁盘 / 权限 / 下载 Python / 下载依赖（网络）；网络问题自动换一个源再试一次（uv 缓存里下好的不重下）
sync_why() {
  local t; t="$(tail -60 "$INSTALL_LOG" 2>/dev/null)"
  if grep -qiE 'no space left|disk quota' <<<"$t"; then echo "磁盘空间不够（还剩 $(( $(df -Pk "$REPO_DIR" | awk 'NR==2{print $4}') / 1024 )) MB）"
  elif grep -qiE 'permission denied|read-only file system' <<<"$t"; then echo "没有写入权限：$(grep -iE -m1 'permission denied|read-only' <<<"$t" | cut -c1-160)"
  elif grep -qiE 'python-build-standalone|cpython-3|download.*python|no interpreter found' <<<"$t"; then echo "下载 Python 3.12 时网络出错（$(host_of "${UV_PYTHON_INSTALL_MIRROR:-https://github.com}")）"
  elif grep -qiE '连不上|下载失败|timed out|timeout|failed to (download|fetch)|connect|dns|resolve|extract archive|tls|certificate|network|reset by peer|incomplete|unexpected eof' <<<"$t"; then echo "下载依赖包时网络出错（$(grep -m1 -E '连不上|下载失败' <<<"$t" | cut -c1-80 || true)）"
  else echo "uv sync 出错：$(grep -iE -m1 'error' <<<"$t" | cut -c1-160)"; fi
}
uv_sync() {
  if [ -f "$REPO_DIR/core/scripts/uv_sync_mirrors.sh" ]; then
    PAM_DEPS_PREFER_MIRROR="$([ "$MIRROR" = cn ] && echo 1 || echo 0)" PAM_DEPS_POLICY_OVERRIDE="$PAM_HOME_DIR/design/policies/deps.toml" \
      bash "$REPO_DIR/core/scripts/uv_sync_mirrors.sh" "$REPO_DIR/core" --no-dev >>"$INSTALL_LOG" 2>&1
  else  # 旧安装包没有换源脚本
    (cd "$REPO_DIR/core" && uv sync --no-dev) >>"$INSTALL_LOG" 2>&1
  fi
}
# 新依赖装不上：已装的环境挪回上一版的代码里，换回去；下次重试重新下这个安装包。退回成功返回 0
rollback_pkg() {
  [ -d "$REPO_DIR.old/core" ] || return 1
  [ ! -d "$REPO_DIR/core/.venv" ] || mv "$REPO_DIR/core/.venv" "$REPO_DIR.old/core/.venv"
  rm -rf "$REPO_DIR.failed"; mv "$REPO_DIR" "$REPO_DIR.failed" && mv "$REPO_DIR.old" "$REPO_DIR" && rm -rf "$REPO_DIR.failed"
  [ ! -f "$STATE_FILE" ] || { grep -vx 'done:download' "$STATE_FILE" > "$STATE_FILE.tmp"; mv "$STATE_FILE.tmp" "$STATE_FILE"; }
}
install_fail() {
  if rollback_pkg; then die "安装依赖失败：$1。已退回上一版，Core 照常运行；网络恢复后点重试（已下载的不会重下）"; fi
  die "安装依赖失败：$1"
}
echo "STEP:start:install"; STEP_CUR=install; echo "==> [install] 安装依赖（uv sync）"
if [ "$DOWNLOAD_CHANGED" = 0 ] && already dependencies && [ -x "$REPO_DIR/core/.venv/bin/pam" ]; then
  echo "  上次已装好，跳过 uv sync"
elif [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] cd ${REPO_DIR}/core && uv sync --no-dev（日志 ${INSTALL_LOG}）"
else
  mkdir -p "$(dirname "$INSTALL_LOG")"
  ver=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
  case "$ver" in 3.1[2-9]) ;; *) echo "  系统 Python 是 ${ver}，要下载 Python 3.12（约 30 MB）" ;; esac
  echo "  日志 ${INSTALL_LOG}"
  if ! uv_sync; then
    why="$(sync_why)"
    case "$why" in
      下载*) install_fail "${why}，PyPI 和国内镜像都试过了" ;;
      *) install_fail "$why" ;;
    esac
  fi
  [ -x "$REPO_DIR/core/.venv/bin/pam" ] || install_fail "uv sync 后缺少 .venv/bin/pam"
  rm -rf "$REPO_DIR.old"
  checkpoint dependencies
fi

# ---- init ----
CONFIG="$PAM_HOME_DIR/config.toml"
TOKEN_FILE="$PAM_HOME_DIR/secrets/relay.token"

echo "--- pam init（${PAM_HOME_DIR}）"
if [ "$UPDATE" = 1 ]; then
  echo "  只换新版，不改配置"
elif [ -f "$CONFIG" ]; then
  echo "  已初始化，跳过"
else
  run pam init
fi

# ---- config ----

echo "--- 写 ${CONFIG}"
set_cfg_py='
import sys
from pathlib import Path
from pam.conf.deploy_config import _set_table_value
p = Path(sys.argv[1]); t = p.read_text()
relay = [("gateway", "relay_url", sys.argv[2]), ("gateway", "relay_token_file", sys.argv[3])] if sys.argv[2] else [("gateway", "relay_url", "")]
if sys.argv[7] == "1":
    relay.append(("gateway", "relay_auto", False))
for table, key, val in [("gateway", "hosts", sys.argv[6].split(",")), ("gateway", "port", int(sys.argv[4])),
                        ("gateway", "core_id", sys.argv[5]), *relay]:  # 不写 [auth] auto_login：新装由配置档种子定（默认关，Q10），重装不覆盖用户已有配置
    t = _set_table_value(t, table, key, val)
p.write_text(t)
'
CFG_RELAY="$RELAY_URL"
if [ "$NO_RELAY" = 1 ]; then CFG_RELAY=""; fi
if [ "$UPDATE" = 1 ]; then echo "  只换新版，不改配置"
elif [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] [gateway] hosts=[${GW_HOSTS}] port=${PAM_PORT} core_id=${NODE_ID} relay_url=${CFG_RELAY:-（不接中继）}"
else
  (cd "$REPO_DIR/core" && .venv/bin/python -c "$set_cfg_py" "$CONFIG" "$CFG_RELAY" "$TOKEN_FILE" "$PAM_PORT" "$NODE_ID" "$GW_HOSTS" "$NO_RELAY_REQUESTED")
fi
step_done install

# ---- detect：探测本机推理引擎，结果给进度页显示。登记由 Core 启动后自己做（pam/model/engines.py：挑模型、跑通三项真实请求才保存、之后才启动的引擎也接得上）。
# 这份脚本和安装包不是同一次发布时（安装包里还没有 engines.py），仍按旧办法把第一个在跑的引擎写成平台 provider ----
echo "STEP:start:detect"; STEP_CUR=detect
_detect_sh="$REPO_DIR/core/scripts/detect_engines.sh"
if [ -f "$_detect_sh" ]; then
  _det=$(bash "$_detect_sh" 2>/dev/null) || _det='{"engines":[],"has_nvidia":false,"gpu_info":null}'
else
  _det='{"engines":[],"has_nvidia":false,"gpu_info":null}'
fi
printf 'DETECT_RESULT:'; printf '%s' "$_det" | base64 | tr -d '\n'; printf '\n'
_eng=$(printf '%s' "$_det" | python3 -c '
import json, re, sys
for e in json.load(sys.stdin).get("engines") or []:
    m = e.get("selected_model") or (e.get("models") or [""])[0]
    m = m.get("id", "") if isinstance(m, dict) else str(m or "")
    if e.get("state") == "running" and str(e.get("base_url", "")).startswith("http") and re.fullmatch(r"[\w.:/@+-]+", m):
        print(e["base_url"], m, re.sub(r"[^a-z0-9-]", "", str(e.get("kind") or "engine").lower()) or "engine")
        break
' 2>/dev/null || true)
cfg_args=(--no-engine)
if [ -n "$_eng" ] && [ -f "$REPO_DIR/core/src/pam/model/engines.py" ]; then
  read -r e_url e_model e_kind <<<"$_eng"
  echo "  模型：这台机器上在跑 ${e_kind}（${e_url}），Core 启动后自动接上"
elif [ -n "$_eng" ]; then
  read -r e_url e_model e_kind <<<"$_eng"
  cfg_args=(--engine-url "$e_url" --engine-model "$e_model" --engine-kind "$e_kind")
  echo "  模型：用这台机器上在跑的 ${e_kind}（${e_url}，${e_model}）"
else
  echo "  模型：这台机器上没有在跑的推理引擎，模型来源先留空；装好后在 App 里填 API key、粘贴朋友分享的算力链接或装推理引擎"
fi
# 共享算力通道：和默认不同才写进 familiar.env（等于默认就别写死，默认以后变了跟着变；写成空的已在上面 familiar_resolve 时落进文件）
[ -z "$SHARE_RELAY" ] || [ "$SHARE_RELAY" = "$DEF_SHARE_RELAY_URL" ] || cfg_args+=(--share-relay "$SHARE_RELAY")
if [ "$UPDATE" = 1 ]; then echo "  只换新版，模型来源不动"
elif [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] python -m pam.conf.deploy_config ${NODE_ID} --config ${CONFIG} ${cfg_args[*]}"
else (cd "$REPO_DIR/core" && .venv/bin/python -m pam.conf.deploy_config "$NODE_ID" --config "$CONFIG" "${cfg_args[@]}" >/dev/null) || die "写模型配置失败"
fi
step_done detect

# ---- register ----
echo "STEP:start:register"; STEP_CUR=register
JOIN_FILE="$PAM_HOME_DIR/relay.join"
if [ "$NO_RELAY" = 1 ]; then
  echo "==> [register] --no-relay：不向中继注册"
else
  echo "==> [register] 向 ${RELAY_URL} 注册"
fi
if [ "$NO_RELAY" = 1 ] || [ "$UPDATE" = 1 ]; then :
elif [ "$SELF_PAIR" = 1 ] && [ -s "$TOKEN_FILE" ]; then
  echo "  已有 ${TOKEN_FILE}（这台 Core 已经在中继上），跳过注册"
elif [ -s "$TOKEN_FILE" ] && [ "$(cat "$JOIN_FILE" 2>/dev/null)" = "$JOIN_CODE" ]; then
  echo "  已有 ${TOKEN_FILE}（同一个加入码），跳过注册"
elif [ -s "$TOKEN_FILE" ] && [ ! -s "$JOIN_FILE" ]; then
  echo "  已有 ${TOKEN_FILE}（旧版本安装），跳过注册；要重配就先删掉这个文件"
elif [ "$DRY_RUN" = 1 ]; then
  [ "$SELF_PAIR" != 1 ] || echo "  [dry-run] curl -X POST '${RELAY_URL}/join' → 加入码"
  echo "  [dry-run] HOST_ID=\$(pam host-id); curl -X POST '${RELAY_URL}/register?code=${JOIN_CODE:-<加入码>}' -d '{\"host_id\":\"\$HOST_ID\"}' → ${TOKEN_FILE}（0600）"
else
  if [ "$SELF_PAIR" = 1 ]; then  # 和 App 里「生成加入码」是同一个接口（web/src/lib/ownMachine.ts join）
    JOIN_CODE=$(curl -fsSL --max-time 20 -X POST "$RELAY_URL/join" -H "X-Platform-Token: ${RELAY_JOIN_TOKEN}" \
      | python3 -c 'import json,sys; print(json.load(sys.stdin).get("code",""))' 2>/dev/null) || JOIN_CODE=""
    [[ "$JOIN_CODE" =~ ^J-[A-Za-z0-9]{4,32}$ ]] || die "向中继要加入码失败（${RELAY_URL} 连不上或请求太频繁），过一会儿再运行一次"
  fi
  HOST_ID=$(pam host-id | tail -1)
  [[ "$HOST_ID" =~ ^[a-z2-7]{16}$ ]] || die "host_id 不对：${HOST_ID}"
  echo "  host_id：${HOST_ID}"
  HOST_JSON=$(pam host-id --json 2>/dev/null || echo "")
  PUBKEY=""
  [ -z "$HOST_JSON" ] || PUBKEY=$(printf '%s' "$HOST_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("pubkey",""))')
  # 这台服务器登记过（重装 App、换设备后再装一次）：带上原来的中继令牌证明是同一台，中继允许换码重新登记；令牌只从文件读进请求体，不上命令行、不打印
  BODY=$(HOST_ID="$HOST_ID" PUBKEY="$PUBKEY" python3 -c '
import json, os, sys
b = {"host_id": os.environ["HOST_ID"]}
if os.environ["PUBKEY"]: b["pubkey"] = os.environ["PUBKEY"]
try: prev = open(sys.argv[1]).read().strip()
except OSError: prev = ""
if prev: b["prev_token"] = prev
print(json.dumps(b))' "$TOKEN_FILE")
  resp=$(printf '%s' "$BODY" | curl -sS --max-time 20 -X POST "$RELAY_URL/register?code=$JOIN_CODE" \
    -H "Content-Type: application/json" --data-binary @- -w '\n%{http_code}') || die "连不上中继（${RELAY_URL}），网络恢复后点重试"
  BODY=""
  status=${resp##*$'\n'}; resp=${resp%$'\n'*}
  case "$status" in
    200) ;;
    404|410) die "加入码已过期（30 分钟内有效），点重试会换一个新的" ;;
    409) case "$resp" in
           *claimed*) die "这台服务器在中继上登记过，但本机找不到当时的凭据（${TOKEN_FILE}），没法证明是同一台" ;;
           *) die "这个加入码已经用过了，点重试会换一个新的" ;;
         esac ;;
    429) die "向中继登记太频繁，过一分钟再点重试" ;;
    *) die "中继不接受登记（HTTP ${status}），点重试" ;;
  esac
  relay_token=$(printf '%s' "$resp" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("relay_token",""))')
  [ -n "$relay_token" ] || die "中继没返回 relay_token"
  mkdir -p "$(dirname "$TOKEN_FILE")" && chmod 700 "$(dirname "$TOKEN_FILE")"
  (umask 077; printf '%s\n' "$relay_token" > "$TOKEN_FILE")
  printf '%s\n' "$JOIN_CODE" > "$JOIN_FILE"
  relay_token="" resp=""
  echo "  relay_token 已写入 ${TOKEN_FILE}"
fi

# ---- claim ----

echo "--- 一次性 owner claim"
if [ "$UPDATE" = 1 ] || [ -z "$CLAIM" ]; then
  echo "  没给 claim，跳过"
elif [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] printf <claim> | pam owner set-claim --stdin"
else
  pam owner --help 2>/dev/null | grep -q set-claim || die "这份代码的 pam 没有 owner set-claim（需要 own-machine-claim 合入后的代码）"
  printf '%s\n' "$CLAIM" | pam owner set-claim --stdin
fi
CLAIM=""
step_done register

# ---- start ----
# 严格校验 pid 命令行确为本数据目录的 Familiar Core pam serve 进程（兼容 Linux /proc/<pid>/cmdline 与 macOS ps），防止 PID 复用或误杀另一数据目录实例。
is_pam_serve_pid() {
  python3 -c '
import os, shlex, subprocess, sys
from pathlib import Path

pid = int(sys.argv[1])
want_dir = sys.argv[2] if len(sys.argv) > 2 else ""

def norm_dir(p):
    if not p:
        return ""
    try:
        return os.path.realpath(os.path.expanduser(p))
    except OSError:
        return p.rstrip("/")

tokens = []
try:
    raw = Path("/proc/%d/cmdline" % pid).read_bytes()
    if raw:
        tokens = [p.decode("utf-8", "replace") for p in raw.split(b"\x00") if p]
except OSError:
    pass
if not tokens:
    for col in ("args=", "command="):
        try:
            out = subprocess.check_output(["ps", "-o", col, "-p", str(pid)], stderr=subprocess.DEVNULL, text=True, timeout=2).strip()
        except (OSError, subprocess.SubprocessError):
            continue
        if out:
            try:
                tokens = shlex.split(out)
            except ValueError:
                tokens = out.split()
            break
if not tokens:
    sys.exit(1)

first = os.path.basename(tokens[0]).lower()
rest = None
if first in ("pam", "run-core", "run_core.sh"):
    rest = tokens[1:]
elif first in ("sh", "bash") and len(tokens) >= 2 and os.path.basename(tokens[1]) in ("run-core", "run_core.sh"):
    rest = tokens[2:]
elif "python" in first:
    idx = 1
    while idx < len(tokens):
        t = tokens[idx]
        if t in ("-X", "-W") and idx + 1 < len(tokens):
            idx += 2
            continue
        if t.startswith("-") and t != "-m" and t != "-c" and len(t) >= 2:
            idx += 1
            continue
        break
    if idx < len(tokens):
        if tokens[idx] == "-m" and idx + 1 < len(tokens) and tokens[idx + 1] in ("pam", "pam.cli"):
            rest = tokens[idx + 2:]
        elif os.path.basename(tokens[idx]) == "pam":
            rest = tokens[idx + 1:]

if not rest:
    sys.exit(1)

subcmd = ""
explicit_dir = ""
i = 0
while i < len(rest):
    t = rest[i]
    if t == "--data-dir" and i + 1 < len(rest):
        explicit_dir = rest[i + 1]
        i += 2
        continue
    if t.startswith("--data-dir="):
        explicit_dir = t.split("=", 1)[1]
        i += 1
        continue
    if not subcmd:
        if t.startswith("-"):
            i += 1
            continue
        subcmd = t
    i += 1

if subcmd != "serve":
    sys.exit(1)
if not explicit_dir and want_dir:
    try:
        raw_env = open(f"/proc/{pid}/environ", "rb").read()
        for entry in raw_env.split(b"\x00"):
            if entry.startswith(b"PAM_HOME="):
                explicit_dir = entry.split(b"=", 1)[1].decode("utf-8", "ignore")
                break
    except OSError:
        pass
if explicit_dir and want_dir and norm_dir(explicit_dir) != norm_dir(want_dir):
    sys.exit(1)
sys.exit(0)
' "$1" "${2:-$PAM_HOME_DIR}" 2>/dev/null
}

# 以 <data-dir>/core.lock（O_RDWR 不带 O_CREAT + LOCK_EX|LOCK_NB）+ <data-dir>/core.json 探测当前数据目录持有者。
# 输出固定 4 行（kind / field1 / field2 / field3），避免空白字段被 IFS 吞掉。
probe_core_lock() {
  python3 - "$PAM_HOME_DIR" "$$" "${1:-initial}" <<'PY'
import errno, fcntl, json, os, shlex, subprocess, sys, time
from pathlib import Path

data_dir = Path(sys.argv[1])
self_pid = int(sys.argv[2])
mode = sys.argv[3] if len(sys.argv) > 3 else "initial"
lock_path = data_dir / "core.lock"
info_path = data_dir / "core.json"

def norm_dir(p):
    if not p:
        return ""
    try:
        return os.path.realpath(os.path.expanduser(p))
    except OSError:
        return p.rstrip("/")

want_dir = norm_dir(str(data_dir))

def emit(kind, a="", b="", c=""):
    clean = lambda s: str(s).replace("\r", " ").replace("\n", " ")
    print(clean(kind))
    print(clean(a))
    print(clean(b))
    print(clean(c))

def check_lock():
    try:
        fd = os.open(lock_path, os.O_RDWR)
    except FileNotFoundError:
        return "free", ""
    except OSError as e:
        return "error", str(e)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                return "held", ""
            return "error", str(e)
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        return "free", ""
    finally:
        os.close(fd)

def read_info():
    try:
        v = json.loads(info_path.read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}

def pid_exists(pid):
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False

def is_pam_serve_pid(pid):
    tokens = []
    try:
        raw = Path("/proc/%d/cmdline" % pid).read_bytes()
        if raw:
            tokens = [p.decode("utf-8", "replace") for p in raw.split(b"\x00") if p]
    except OSError:
        pass
    if not tokens:
        for col in ("args=", "command="):
            try:
                out = subprocess.check_output(["ps", "-o", col, "-p", str(pid)], stderr=subprocess.DEVNULL, text=True, timeout=2).strip()
            except (OSError, subprocess.SubprocessError):
                continue
            if out:
                try:
                    tokens = shlex.split(out)
                except ValueError:
                    tokens = out.split()
                break
    if not tokens:
        return False
    first = os.path.basename(tokens[0]).lower()
    rest = None
    if first in ("pam", "run-core", "run_core.sh"):
        rest = tokens[1:]
    elif first in ("sh", "bash") and len(tokens) >= 2 and os.path.basename(tokens[1]) in ("run-core", "run_core.sh"):
        rest = tokens[2:]
    elif "python" in first:
        idx = 1
        while idx < len(tokens):
            t = tokens[idx]
            if t in ("-X", "-W") and idx + 1 < len(tokens):
                idx += 2
                continue
            if t.startswith("-") and t != "-m" and t != "-c" and len(t) >= 2:
                idx += 1
                continue
            break
        if idx < len(tokens):
            if tokens[idx] == "-m" and idx + 1 < len(tokens) and tokens[idx + 1] in ("pam", "pam.cli"):
                rest = tokens[idx + 2:]
            elif os.path.basename(tokens[idx]) == "pam":
                rest = tokens[idx + 1:]
    if not rest:
        return False
    subcmd = ""
    explicit_dir = ""
    i = 0
    while i < len(rest):
        t = rest[i]
        if t == "--data-dir" and i + 1 < len(rest):
            explicit_dir = rest[i + 1]
            i += 2
            continue
        if t.startswith("--data-dir="):
            explicit_dir = t.split("=", 1)[1]
            i += 1
            continue
        if not subcmd:
            if t.startswith("-"):
                i += 1
                continue
            subcmd = t
        i += 1
    if subcmd != "serve":
        return False
    if not explicit_dir and want_dir:
        try:
            raw_env = open(f"/proc/{pid}/environ", "rb").read()
            for entry in raw_env.split(b"\x00"):
                if entry.startswith(b"PAM_HOME="):
                    explicit_dir = entry.split(b"=", 1)[1].decode("utf-8", "ignore")
                    break
        except OSError:
            pass
    if explicit_dir and want_dir and norm_dir(explicit_dir) != want_dir:
        return False
    return True

start = time.monotonic()
brief_deadline = start + 2.0
cli_deadline = start + 5.0

while True:
    st, err = check_lock()
    if st == "free":
        emit("free")
        sys.exit(0)
    if st == "error":
        emit("error", err)
        sys.exit(0)

    info = read_info()
    role = info.get("role") if isinstance(info.get("role"), str) else ""
    pid = info.get("pid")
    pid_ok = isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 and pid != self_pid and pid != os.getpid()
    cmd = str(info.get("cmd") or "")
    now = time.monotonic()

    if mode == "recheck":
        if (not info or role == "probe" or (pid_ok and not pid_exists(pid))) and now < brief_deadline:
            time.sleep(0.05)
            continue
        emit("held", role, pid if pid_ok else 0, cmd)
        sys.exit(0)

    if role == "serve":
        if pid_ok and pid_exists(pid) and is_pam_serve_pid(pid):
            emit("serve", pid)
            sys.exit(0)
        if now < brief_deadline:
            time.sleep(0.05)
            continue
        if pid_ok and pid_exists(pid):
            emit("mismatch", "serve", pid)
        else:
            emit("unknown", "serve", pid if pid_ok else 0)
        sys.exit(0)

    if role == "cli":
        if now < cli_deadline:
            time.sleep(0.05)
            continue
        emit("cli", pid if pid_ok else 0, cmd)
        sys.exit(0)

    if not info or role == "probe":
        if now < brief_deadline:
            time.sleep(0.05)
            continue
        emit("unknown", role, pid if pid_ok else 0)
        sys.exit(0)

    if pid_ok and not pid_exists(pid) and now < brief_deadline:
        time.sleep(0.05)
        continue
    emit("other", role, pid if pid_ok else 0, cmd)
    sys.exit(0)
PY
}

# --no-systemd 停旧前检查是否有同数据目录 / 同 MainPID 的 systemd pam-core 服务正在运行，避免杀完被 Restart=always 再次拉起撞锁。
check_systemd_conflict() {
  command -v systemctl >/dev/null 2>&1 || return 0
  python3 - "$PAM_HOME_DIR" "$UNIT" "${1:-}" <<'PY'
import os, shlex, subprocess, sys
from pathlib import Path

def norm_dir(p):
    if not p:
        return ""
    try:
        return os.path.realpath(os.path.expanduser(p))
    except OSError:
        return p.rstrip("/")

want_dir = norm_dir(sys.argv[1])
unit_arg = sys.argv[2]
old_pid = sys.argv[3] if len(sys.argv) > 3 else ""

units = []
for u in (unit_arg, "pam-core.service"):
    if u and u not in units:
        units.append(u)

def run_ctl(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
        return r.returncode, r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return 1, ""

def unit_matches(show_out):
    main_pid = ""
    env_text = ""
    exec_text = ""
    frag_path = ""
    for line in show_out.splitlines():
        k, sep, v = line.partition("=")
        if not sep:
            continue
        if k == "MainPID":
            main_pid = v.strip()
        elif k == "Environment":
            env_text += " " + v.strip()
        elif k == "ExecStart":
            exec_text += " " + v.strip()
        elif k == "FragmentPath":
            frag_path = v.strip()
    if old_pid and main_pid == old_pid:
        return True
    try:
        env_tokens = shlex.split(env_text)
    except ValueError:
        env_tokens = env_text.split()
    for tok in env_tokens:
        if tok.startswith("PAM_HOME=") and norm_dir(tok.split("=", 1)[1]) == want_dir:
            return True
    try:
        exec_tokens = shlex.split(exec_text)
    except ValueError:
        exec_tokens = exec_text.split()
    for i, tok in enumerate(exec_tokens):
        if tok == "--data-dir" and i + 1 < len(exec_tokens):
            if norm_dir(exec_tokens[i + 1]) == want_dir:
                return True
        elif tok.startswith("--data-dir="):
            if norm_dir(tok.split("=", 1)[1]) == want_dir:
                return True
    if frag_path:
        try:
            for raw in Path(frag_path).read_text(encoding="utf-8", errors="replace").splitlines():
                s = raw.strip()
                if s.startswith("Environment="):
                    v = s.split("=", 1)[1].strip().strip('"').strip("'")
                    if v.startswith("PAM_HOME=") and norm_dir(v.split("=", 1)[1]) == want_dir:
                        return True
        except OSError:
            pass
    return False

for scope, prefix in (("user", ["systemctl", "--user"]), ("system", ["systemctl"])):
    for u in units:
        _, state = run_ctl([*prefix, "is-active", u])
        if state not in ("active", "activating", "reloading"):
            continue
        _, show_out = run_ctl([*prefix, "show", "-p", "MainPID", "-p", "Environment", "-p", "ExecStart", "-p", "FragmentPath", u])
        if unit_matches(show_out):
            print(scope)
            print(u)
            print(state)
            sys.exit(0)
PY
}

pid_alive() {
  kill -0 "$1" 2>/dev/null || return 1
  local st=""
  if [ -r "/proc/$1/stat" ]; then
    st="$(cat "/proc/$1/stat" 2>/dev/null || true)"
    if [ -z "$st" ]; then kill -0 "$1" 2>/dev/null || return 1; else
      st="${st##*) }"
      case "$st" in Z*) return 1 ;; esac
    fi
  elif command -v ps >/dev/null 2>&1; then
    st="$(ps -o stat= -p "$1" 2>/dev/null | tr -d '[:space:]' || true)"
    if [ -z "$st" ]; then kill -0 "$1" 2>/dev/null || return 1; else
      case "$st" in Z*) return 1 ;; esac
    fi
  fi
  return 0
}

check_core_json_for_pid() {
  python3 -c '
import json, sys
from pathlib import Path

p = Path(sys.argv[1])
want_pid = int(sys.argv[2])
try:
    raw = p.read_text(encoding="utf-8")
except FileNotFoundError:
    sys.exit(0)
except OSError as e:
    print("读取 core.json 失败：%s" % (e,))
    sys.exit(1)
try:
    v = json.loads(raw)
except ValueError:
    print("core.json 尚未写入完整")
    sys.exit(1)
if not isinstance(v, dict):
    print("core.json 格式无效")
    sys.exit(1)
pid = v.get("pid")
if not (isinstance(pid, int) and not isinstance(pid, bool) and pid > 0):
    print("core.json 缺少有效 pid")
    sys.exit(1)
if pid != want_pid:
    print("core.json 当前 pid（%d）不是新进程（%d）" % (pid, want_pid))
    sys.exit(1)
if (v.get("role") == "serve" or "ready" in v) and v.get("ready") is not True:
    print("core.json 显示新进程（%d）尚未 ready" % (want_pid,))
    sys.exit(1)
sys.exit(0)
' "$1" "$2"
}

check_health_json() {
  python3 -c '
import json, sys

expect_ver, expect_sha, has_bi = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
start_ms = int(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4].isdigit() else 0
raw = sys.stdin.read()
try:
    body = json.loads(raw)
except ValueError:
    print("health 返回不是合法 JSON")
    sys.exit(1)
if not isinstance(body, dict) or body.get("ok") is not True:
    val = body.get("ok") if isinstance(body, dict) else type(body).__name__
    print("health ok 不是 true（收到 %r）" % (val,))
    sys.exit(1)
if has_bi and (expect_ver or expect_sha):
    cv = body.get("core_version")
    if not isinstance(cv, dict):
        print("health 缺少 core_version 字段")
        sys.exit(1)
    got_ver = str(cv.get("version") or "")
    got_sha = str(cv.get("sha") or "")
    if expect_ver and got_ver != expect_ver:
        print("运行中版本不一致（收到 %s，期望 %s）" % (got_ver or "空", expect_ver))
        sys.exit(1)
    if expect_sha and got_sha != expect_sha:
        print("运行中提交不一致（收到 %s，期望 %s）" % (got_sha or "空", expect_sha))
        sys.exit(1)
if start_ms > 0 and "started_at" in body and body["started_at"] is not None:
    sa = body["started_at"]
    if isinstance(sa, bool) or not isinstance(sa, (int, float)):
        print("health started_at 格式无效（收到 %r）" % (sa,))
        sys.exit(1)
    if int(sa) < start_ms:
        print("端口上响应的是更早启动的旧实例（started_at=%d，本次启动=%d）" % (int(sa), start_ms))
        sys.exit(1)
sys.exit(0)
' "$1" "$2" "$3" "${4:-0}"
}

UNIT_DIR="$HOME/.config/systemd/user"
PID_FILE="$PAM_HOME_DIR/pam-serve.pid"
SERVE_LOG="$PAM_HOME_DIR/logs/serve.out"
NEW_PID=""
START_MS=0
if [ "$NO_SYSTEMD" = 1 ]; then
  echo "STEP:start:start"; STEP_CUR=start; echo "==> [start] 后台起 pam serve（pid ${PID_FILE}，日志 ${SERVE_LOG}）"
  if [ "$DRY_RUN" = 1 ]; then
    echo "  [dry-run] 有旧 pid 先停；nohup pam serve ${HOST_FLAGS} --port ${PAM_PORT} &"
  else
    OLD_PID=""
    lock_kind="" lock_a="" lock_b="" lock_c=""
    {
      IFS= read -r lock_kind || lock_kind=""
      IFS= read -r lock_a || lock_a=""
      IFS= read -r lock_b || lock_b=""
      IFS= read -r lock_c || lock_c=""
    } < <(probe_core_lock initial)
    case "$lock_kind" in
      serve)
        OLD_PID="$lock_a"
        ;;
      free)
        # 锁未被持有时绝不采信残余 core.json（防 PID 复用误杀），仅回落到 PID_FILE 且校验确为 pam serve 进程
        if [ -s "$PID_FILE" ]; then
          pid_cand="$(tr -d '[:space:]' < "$PID_FILE" 2>/dev/null || true)"
          if [[ "$pid_cand" =~ ^[1-9][0-9]*$ ]] && [ "$pid_cand" != "$$" ] && pid_alive "$pid_cand"; then
            if is_pam_serve_pid "$pid_cand"; then
              OLD_PID="$pid_cand"
            else
              warn "忽略 ${PID_FILE} 中的非 pam serve 进程 ${pid_cand}（疑似 PID 复用）"
            fi
          fi
        fi
        ;;
      cli)
        die "另一条 pam 命令（${lock_b:+pam ${lock_b}，}pid ${lock_a:-?}）仍在占用数据目录，请等它结束后再试"
        ;;
      other)
        die "数据目录正被非 pam serve 进程占用（role=${lock_a:-未知}，pid=${lock_b:-?}），请先停掉原进程再试"
        ;;
      mismatch)
        die "数据目录锁（${PAM_HOME_DIR}/core.lock）正被占用，但 core.json 中的 pid（${lock_b:-?}）不是运行中的 pam serve 进程，为防误杀已中止，请先手动停掉占用进程"
        ;;
      unknown)
        die "数据目录锁（${PAM_HOME_DIR}/core.lock）正被占用，但无法从 core.json 识别运行中的 pam serve（role=${lock_a:-未知}，pid=${lock_b:-?}），请先停掉占用进程再试"
        ;;
      error)
        die "探测数据目录锁（${PAM_HOME_DIR}/core.lock）失败：${lock_a:-未知错误}"
        ;;
      *)
        die "探测数据目录锁（${PAM_HOME_DIR}/core.lock）返回异常结果"
        ;;
    esac
    sd_scope="" sd_unit="" sd_state=""
    {
      IFS= read -r sd_scope || sd_scope=""
      IFS= read -r sd_unit || sd_unit=""
      IFS= read -r sd_state || sd_state=""
    } < <(check_systemd_conflict "$OLD_PID")
    if [ -n "$sd_unit" ]; then
      if [ "$sd_scope" = user ]; then
        die "检测到 systemd 用户服务 ${sd_unit} 正在运行（状态 ${sd_state}），直接用 --no-systemd 停旧进程会被 Restart=always 再次拉起导致锁冲突；请先运行 systemctl --user stop ${sd_unit} && systemctl --user disable ${sd_unit}，或去掉 --no-systemd 更新"
      else
        die "检测到 systemd 系统服务 ${sd_unit} 正在运行（状态 ${sd_state}），直接用 --no-systemd 停旧进程会被 Restart=always 再次拉起导致锁冲突；请先运行 sudo systemctl stop ${sd_unit} && sudo systemctl disable ${sd_unit}，或去掉 --no-systemd 更新"
      fi
    fi
    if [ -n "$OLD_PID" ]; then
      is_pam_serve_pid "$OLD_PID" || die "进程 ${OLD_PID} 不是运行中的 pam serve，为防误杀已中止"
      # 等旧 pid 真退了再起：旧写法只等 5 s 就起新进程，旧的还占着端口时新进程绑不上、实际还是旧进程在服务，脚本却报已启动。
      # Core 自己的关停上限是 15 s（pam/runtime/shutdown.py），这里等 20 s，还在就 KILL；KILL 也结束不了就停下，不起新进程。
      echo "  停掉旧进程 ${OLD_PID}"
      kill "$OLD_PID" 2>/dev/null || true
      for _ in $(seq 40); do pid_alive "$OLD_PID" || break; sleep 0.5; done
      if pid_alive "$OLD_PID"; then
        echo "  旧进程 ${OLD_PID} 20 s 没退，强制结束"
        kill -9 "$OLD_PID" 2>/dev/null || true
        for _ in 1 2 3 4 5 6; do pid_alive "$OLD_PID" || break; sleep 0.5; done
      fi
      pid_alive "$OLD_PID" && die "旧进程 ${OLD_PID} 结束不了，没有起新进程"
      # 停完复探 core.lock：若立刻又被外部看护重启占用，明确报错让用户先停原服务
      lock_kind="" lock_a="" lock_b="" lock_c=""
      {
        IFS= read -r lock_kind || lock_kind=""
        IFS= read -r lock_a || lock_a=""
        IFS= read -r lock_b || lock_b=""
        IFS= read -r lock_c || lock_c=""
      } < <(probe_core_lock recheck)
      case "$lock_kind" in
        free) ;;
        held)
          die "旧进程 ${OLD_PID} 停掉后数据目录立刻又被占用（role=${lock_a:-未知}，pid=${lock_b:-?}），可能有外部服务或看护在自动重启，请先停掉原服务再更新"
          ;;
        error)
          die "停旧进程后复探数据目录锁失败：${lock_a:-未知错误}"
          ;;
        *)
          die "停旧进程后复探数据目录锁返回异常结果"
          ;;
      esac
    fi
    mkdir -p "$(dirname "$SERVE_LOG")"
    START_MS="$(python3 -c 'import time; print(int(time.time() * 1000))')"
    # & 只作用在 nohup 这一条上：$! 是 pam 本身，也不会留一个占着本脚本 stdout 的子 shell
    # pycache_env：字节码缓存写到数据目录下、不进安装目录（FIX-PYCACHE-SEAL）
    (cd "$REPO_DIR/core" || exit 1
     env PAM_HOME="$PAM_HOME_DIR" "$(pycache_env)" nohup .venv/bin/pam serve $HOST_FLAGS --port "$PAM_PORT" >>"$SERVE_LOG" 2>&1 </dev/null &
     echo $! >"$PID_FILE")
    NEW_PID="$(tr -d '[:space:]' < "$PID_FILE" 2>/dev/null || true)"
    [[ "$NEW_PID" =~ ^[1-9][0-9]*$ ]] || die "启动 pam serve 失败，未拿到有效 pid"
    echo "  pid ${NEW_PID}（记在 ${PID_FILE}）"
  fi
else
  echo "STEP:start:start"; STEP_CUR=start; echo "==> [start] 写并启动 ${UNIT_DIR}/${UNIT}"
  unit_text="[Unit]
Description=Familiar Core (pam serve, $([ "$NO_RELAY" = 1 ] && echo 不接中继 || echo 经中继连 App), 节点 ${NODE_ID})
After=network-online.target

[Service]
Environment=PAM_HOME=$PAM_HOME_DIR
Environment=$(pycache_env)
UMask=077
WorkingDirectory=$REPO_DIR/core
ExecStart=$REPO_DIR/core/.venv/bin/pam serve $HOST_FLAGS --port $PAM_PORT
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
"
  if [ "$DRY_RUN" = 1 ]; then
    echo "  [dry-run] 写 ${UNIT_DIR}/${UNIT}："; printf '%s' "$unit_text" | sed 's/^/    /'
  else
    mkdir -p "$UNIT_DIR"
    printf '%s' "$unit_text" > "$UNIT_DIR/$UNIT"
  fi
  run systemctl --user daemon-reload
  run systemctl --user enable "$UNIT"
  [ "$DRY_RUN" = 1 ] || START_MS="$(python3 -c 'import time; print(int(time.time() * 1000))')"
  run systemctl --user restart "$UNIT"
  # 不开 linger，user 级 systemd 跟着登录会话走：ssh 一断 Core 就停。开不了就算这一步失败、照实说，不留一个会悄悄停的 Core
  linger_on() { [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" = yes ]; }
  if [ "$DRY_RUN" = 1 ]; then
    run loginctl enable-linger "$USER"
  elif ! linger_on; then
    loginctl enable-linger "$USER" >/dev/null 2>&1 || {
      if [ -n "$SUDO_PW" ]; then printf '%s\n' "$SUDO_PW" | sudo -S -p '' loginctl enable-linger "$USER" >/dev/null 2>&1
      elif [ "$HAVE_SUDO" = 1 ]; then sudo -n loginctl enable-linger "$USER" >/dev/null 2>&1; fi
    } || true
    linger_on || die "没法让 Core 在你断开 ssh 后继续运行（loginctl enable-linger 没成功）：用有 sudo 的账号重装，或请管理员运行 sudo loginctl enable-linger ${USER}，然后点重试"
  fi
fi
# ---- health ----
echo "  waiting for health"; echo "==> [start] 等 http://127.0.0.1:${PAM_PORT}/v1/health（最多 ${HEALTH_TIMEOUT_S}s）"
if [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] 每 3 秒 curl 一次"
else
  expect_ver="" expect_sha="" has_build_info=0
  if [ -f "$REPO_DIR/core/BUILD_INFO.json" ]; then
    has_build_info=1
    {
      IFS= read -r expect_ver || expect_ver=""
      IFS= read -r expect_sha || expect_sha=""
    } < <(python3 -c '
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    d = {}
if not isinstance(d, dict):
    d = {}
print(str(d.get("version") or ""))
print(str(d.get("sha") or ""))
' "$REPO_DIR/core/BUILD_INFO.json" 2>/dev/null)
  fi
  ok=0
  health_why=""
  for _ in $(seq 1 $(( HEALTH_TIMEOUT_S / 3 ))); do
    if [ "$NO_SYSTEMD" = 1 ]; then
      if ! pid_alive "$NEW_PID"; then
        last=$(tail -5 "$SERVE_LOG" 2>/dev/null | tr '\n' ' ' | cut -c1-240 || true)
        die "新启动的 Core（pid ${NEW_PID}）提前退出了。最后的日志：${last:-（没有）}"
      fi
      core_json_err=""
      if ! core_json_err="$(check_core_json_for_pid "$PAM_HOME_DIR/core.json" "$NEW_PID")"; then
        health_why="${core_json_err:-core.json 校验未通过}"
        sleep 3
        continue
      fi
    fi
    health_rc=0
    health_body="$(curl -fsS --max-time 2 --noproxy '*' "http://127.0.0.1:$PAM_PORT/v1/health" 2>/dev/null)" || health_rc=$?
    if [ "$health_rc" = 0 ]; then
      check_err=""
      if check_err="$(printf '%s' "$health_body" | check_health_json "$expect_ver" "$expect_sha" "$has_build_info" "$START_MS")"; then
        if [ "$NO_SYSTEMD" = 1 ]; then
          if ! pid_alive "$NEW_PID"; then
            last=$(tail -5 "$SERVE_LOG" 2>/dev/null | tr '\n' ' ' | cut -c1-240 || true)
            die "新启动的 Core（pid ${NEW_PID}）提前退出了。最后的日志：${last:-（没有）}"
          fi
          core_json_err=""
          if ! core_json_err="$(check_core_json_for_pid "$PAM_HOME_DIR/core.json" "$NEW_PID")"; then
            health_why="${core_json_err:-core.json 校验未通过}"
            sleep 3
            continue
          fi
        fi
        ok=1
        break
      else
        health_why="${check_err:-health 校验未通过}"
      fi
    else
      health_why="health 请求失败（$(curl_why "$health_rc")）"
    fi
    sleep 3
  done
  if [ "$ok" != 1 ]; then
    if [ "$NO_SYSTEMD" = 1 ] && ! pid_alive "$NEW_PID"; then
      last=$(tail -5 "$SERVE_LOG" 2>/dev/null | tr '\n' ' ' | cut -c1-240 || true)
      die "新启动的 Core（pid ${NEW_PID}）提前退出了。最后的日志：${last:-（没有）}"
    fi
    if [ "$NO_SYSTEMD" = 1 ]; then last=$(tail -3 "$SERVE_LOG" 2>/dev/null | tr '\n' ' ' | cut -c1-240 || true)
    else last=$(journalctl --user -u "$UNIT" -n 3 --no-pager -o cat 2>/dev/null | tr '\n' ' ' | cut -c1-240 || true); fi
    die "${HEALTH_TIMEOUT_S}s 内 Core 没起来（端口 ${PAM_PORT}${health_why:+，${health_why}}）。最后的日志：${last:-（没有）}"
  fi
fi
step_done start
[ "$DRY_RUN" = 1 ] || rm -f "$STATE_FILE"
# 记下这次的参数（不含加入码、claim、sudo 密码），Core 的「更新 Core」照它加 --update 再跑一次
if [ "$DRY_RUN" != 1 ] && [ "$UPDATE" != 1 ]; then
  inst_args=(--data-dir "$PAM_HOME_DIR" --node-id "$NODE_ID" --port "$PAM_PORT" --profile "$PROFILE_ID" --core-channel "$CORE_CHANNEL")  # 地址不记在这里：更新时读 familiar.env，用户改过文件不会被旧参数盖回去
  [ "$NO_RELAY" != 1 ] || inst_args+=(--no-relay)
  [ "$NO_SYSTEMD" != 1 ] || inst_args+=(--no-systemd)
  for h in ${EXTRA_HOSTS[@]+"${EXTRA_HOSTS[@]}"}; do inst_args+=(--extra-host "$h"); done
  python3 -c 'import json, sys; json.dump({"args": sys.argv[3:], "env": {"PAM_UNIT": sys.argv[2]}}, open(sys.argv[1], "w"), ensure_ascii=False)' \
    "$PAM_HOME_DIR/install.json" "$UNIT" "${inst_args[@]}" || warn "没写成 install.json：之后要在服务器上手动跑 --update"
fi

# ---- 云电脑依赖：后台装，不算 STEP；状态单行写 <data-dir>/browser-install.status（installing / done / failed:<原因>）----
# sudo 密码只在内存里：经管道交给后台 bash 读进变量，再经管道给 sudo -S；不落盘、不进任何进程参数和环境变量
BROWSER_STATUS="$PAM_HOME_DIR/browser-install.status"
BROWSER_LOG="$PAM_HOME_DIR/logs/browser-install.log"
browser_status() { [ "$DRY_RUN" = 1 ] || { mkdir -p "$PAM_HOME_DIR"; printf '%s\n' "$1" > "$BROWSER_STATUS"; }; echo "  云电脑依赖：$1"; }
if [ "$UPDATE" = 1 ]; then echo "  只换新版，云电脑依赖不动"
elif [ "${PAM_SKIP_BROWSER:-0}" = 1 ]; then browser_status "failed:PAM_SKIP_BROWSER=1，跳过"
elif [ "$(uname -s)" != Linux ]; then browser_status "failed:不是 Linux，云电脑依赖未安装"
elif [ "$(id -u)" != 0 ] && [ "$HAVE_SUDO" != 1 ]; then browser_status "failed:没有 sudo 权限，云电脑依赖未安装"
elif [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] 后台 sudo scripts/install_browser_linux.sh，状态写 ${BROWSER_STATUS}"
else
  browser_status installing
  mkdir -p "$(dirname "$BROWSER_LOG")"
  if [ "$(id -u)" = 0 ]; then sudo_mode=root; elif [ -n "$SUDO_PW" ]; then sudo_mode=pw; else sudo_mode=nopw; fi
  bg_script='
    IFS= read -r pw || pw=""
    exec </dev/null
    envs=(PATH="$PATH" DEBIAN_FRONTEND=noninteractive PAM_BROWSER_STATUS="$2" PLAYWRIGHT_DOWNLOAD_HOST="${PLAYWRIGHT_DOWNLOAD_HOST:-}")
    script="$1/core/scripts/install_browser_linux.sh"
    case "$4" in
      root) (cd "$1/core" && env "${envs[@]}" bash "$script") >>"$3" 2>&1; rc=$? ;;
      pw)   (cd "$1/core" && printf "%s\n" "$pw" | sudo -S -p "" -E env "${envs[@]}" bash "$script") >>"$3" 2>&1; rc=$? ;;
      *)    (cd "$1/core" && sudo -n -E env "${envs[@]}" bash "$script") >>"$3" 2>&1; rc=$? ;;
    esac
    pw=""
    if [ "$rc" = 0 ]; then echo done > "$2"; else echo "failed:install_browser_linux.sh 退出码 ${rc}，日志 $3" > "$2"; fi
  '
  launcher=(bash -c "$bg_script" browser-install "$REPO_DIR" "$BROWSER_STATUS" "$BROWSER_LOG" "$sudo_mode")
  command -v setsid >/dev/null && launcher=(setsid "${launcher[@]}")
  # 后台进程脱离本脚本，SSH 断开也继续；密码经 stdin 管道进去（printf 是内建命令，不产生带参数的进程）
  printf '%s\n' "$SUDO_PW" | nohup "${launcher[@]}" >/dev/null 2>&1 &
  echo "  后台安装中，日志 ${BROWSER_LOG}"
fi
SUDO_PW=""


echo
if [ "$DRY_RUN" = 1 ]; then echo "[dry-run] 以上步骤均未执行"; elif [ "$UPDATE" = 1 ]; then
  echo "Core 已更新到 $(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("version", ""))' "$REPO_DIR/core/BUILD_INFO.json" 2>/dev/null)。"
elif [ "$NO_RELAY" = 1 ]; then
  echo "Core 已就绪（不接中继）。App 里填："
  for h in ${GW_HOSTS//,/ }; do echo "  http://${h}:${PAM_PORT}"; done
elif [ "$SELF_PAIR" = 1 ]; then
  echo "Core 已就绪。"
  pair_args=(); [ "$NO_QR" != 1 ] || pair_args=(--no-qr)
  # 可选 PAM_SHARE_CODE：把朋友的算力链接码一起编进这条终端加入链接（载荷可选键 s，见 proto/CONTRACT.md），
  # 新设备扫一次码就同时拿到「连哪台 1」和「用哪份算力」，不必再手贴第二条链接。一次性输入，不写进 familiar.env，
  # 也**不** export 给常驻进程：只拼在这一条命令上（顶部已经把它收进 PAIR_SHARE_CODE 并 unset 了环境变量）。
  if [ -n "$PAIR_SHARE_CODE" ]; then pair_args+=(--share-code "$PAIR_SHARE_CODE"); fi
  pam pair ${pair_args[@]+"${pair_args[@]}"} || echo "这次没能生成加入码。"
  echo "过期了再要一个：(cd $REPO_DIR/core && .venv/bin/pam --data-dir $PAM_HOME_DIR pair)"
else echo "Core 已就绪，等待 App 连接"; fi
