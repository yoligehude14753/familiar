#!/bin/bash
# 干什么：常驻入口监控的一轮（LaunchAgent 按 MONITOR_INTERVAL_S 调一次，ops/install_entry_monitor.sh 安装；策略见 docs/network-policy.md §6）。
#   先查禁止单元（最高级别，§6.4），再跑 ops/entry_probe.py：在部署者局域网里测名册全部入口，在外只测公网入口（§6.3）。
#   测试用常驻监控设备 entry-monitor-<随机>（internal，不进设备页）和测试旁聊，跑完删旁聊。
#   - 入口问题：任一入口失败弹通知（不发声音），连续 MONITOR_ALERT_AFTER 轮写待发消息；在外时公网入口全不通 = 最高级别，第一轮就发；
#   - 监控自己的问题（脚本出错、整轮超时、没凭据）：低一级的「入口监控自身出错」，写明卡在哪条入口、哪一步，不计入入口失败；
#   待发消息写 <状态目录>/pending.txt，收件会话写 <状态目录>/target，由桌面定时任务转发（§6.2）；同一种告警 MONITOR_MSG_MIN_S 内最多一条，恢复后发「已恢复」。
# 配置（代码里不写任何部署的地址或会话）：
#   服务器组的事实读组配置 $PAM_HA_GROUP（默认 <仓库>/ops/secrets/ha_group.env，字段见 ops/ha_group.env.example）：
#     HA_LAN_URL → 免口令登录地址；HA_ADMIN_HOST（默认 HA_SERVERS 第一台的 ssh 别名）→ 清理用 ssh；HA_SERVERS 第一台的 node_id → 期望主核。
#     入口列表不另配：用监控设备登录时拿到的名册。
#   监控自己的开关读 $PAM_MONITOR_ENV（默认 ~/.pam/entry-monitor.env，样例 ops/entry_monitor.example.env），只有 MONITOR_* 和要覆盖的 SMOKE_*。
#   优先级：环境变量 > entry-monitor.env > 组配置 > 默认值。
# 怎么跑：bash ops/entry_monitor.sh（手动跑一轮，同 LaunchAgent）。
set -uo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$HOME/.local/bin"
ENV_FILE="${PAM_MONITOR_ENV:-$HOME/.pam/entry-monitor.env}"
# 环境变量优先：先记下已设的，读完配置文件再还原
_keep=$(env | grep -E '^(LAN|PAM_HA_GROUP|SMOKE_[A-Z_]*|MONITOR_[A-Z_]*)=' || true)
[ -f "$ENV_FILE" ] && set -a && . "$ENV_FILE" && set +a
while IFS= read -r kv; do [ -n "$kv" ] && export "$kv"; done <<< "$_keep"

# 组配置：在子 shell 里 source，只取要用的几个字段，不把整份带进来
GROUP="${PAM_HA_GROUP:-${MONITOR_REPO:+$MONITOR_REPO/ops/secrets/ha_group.env}}"
[ -n "$GROUP" ] && [ -f "$GROUP" ] || GROUP="$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)/ops/secrets/ha_group.env"
if [ -f "$GROUP" ]; then
  eval "$(bash -c 'set -a; . "$1" >/dev/null 2>&1; s=${HA_SERVERS%% *}
    printf "G_LAN=%q G_ADMIN=%q G_CORE=%q G_CF_ID=%q G_CF_CONF=%q G_EDGE=%q\n" "${HA_LAN_URL:-}" "${HA_ADMIN_HOST:-${s#*:}}" "${s%%:*}" \
      "${HA_CF_TUNNEL_ID:-}" "${HA_CF_CONFIG:-}" "${HA_EDGE_HOST:-}"
    printf "G_CN_HOST=%q G_CN_PORT=%q G_CN_DL=%q G_PUB1=%q\n" "${HA_CN_HOST:-}" "${HA_CN_PORT:-28810}" "${HA_CN_DL_URL:-}" "${HA_PUBLIC_URLS%% *}"' _ "$GROUP")"
  export PAM_HA_GROUP="$GROUP"   # group_env.py 读同一份
fi
LAN="${LAN:-${G_LAN:-}}"                              # 局域网 Core 地址：在家时读名册、测局域网入口（一般来自 HA_LAN_URL）；拿凭据只经 SMOKE_SSH 在主核本机登录
[ -n "${SMOKE_SSH:-}" ] || { [ -n "${G_ADMIN:-}" ] && export SMOKE_SSH="$G_ADMIN"; }
[ -n "${SMOKE_EXPECT_CORE:-}" ] || { [ -n "${G_CORE:-}" ] && export SMOKE_EXPECT_CORE="$G_CORE"; }
# 本机在部署者局域网时的地址前缀；默认取 LAN 主机 IP 的前三段（如 192.168.1.）。主机名不是 IP 时为空 = LAN 不通一律当「不在家」
_lh=$(printf '%s' "$LAN" | sed -E 's#^[a-z]+://([^/:]+).*#\1#')
[[ "$_lh" =~ ^([0-9]+\.[0-9]+\.[0-9]+\.)[0-9]+$ ]] && _hn="${BASH_REMATCH[1]}" || _hn=""
MONITOR_HOME_NET="${MONITOR_HOME_NET:-$_hn}"
MONITOR_ALERT_AFTER="${MONITOR_ALERT_AFTER:-2}"       # 连续几轮失败才发消息
MONITOR_MSG_MIN_S="${MONITOR_MSG_MIN_S:-3600}"        # 两条消息至少隔多久
MONITOR_SESSION="${MONITOR_SESSION:-}"                # 收报警的 Claude 会话 id（local_…）；空 = 只通知和记日志
MONITOR_NOTIFY="${MONITOR_NOTIFY:-1}"                 # 0 = 不弹 macOS 通知
MONITOR_TIMEOUT_S="${MONITOR_TIMEOUT_S:-840}"         # 一轮最长多久，要小于间隔
MONITOR_STATE="${MONITOR_STATE:-$HOME/.pam/entry-monitor}"
MONITOR_LOG="${MONITOR_LOG:-$HOME/.pam/logs/entry-monitor.log}"
MONITOR_NAME="${MONITOR_NAME:-Familiar}"                  # 通知标题前缀
# 禁止在跑的公网单元（组配置以外的机器上，一跑就会和主核抢同一个公网入口 = 双主）："ssh别名:单元 ..."；空 = 不查
MONITOR_FORBIDDEN_UNITS="${MONITOR_FORBIDDEN_UNITS:-}"
# 同一批机器上还要查的进程特征（空格分隔，命中 cloudflared 的 --config 文件内容或命令行、ssh 的命令行就算在跑）；默认取组配置的
#   HA_CF_TUNNEL_ID（cloudflared 跑着这条公网隧道）、HA_EDGE_HOST（ssh 反向隧道连着中转机）
MONITOR_FORBIDDEN_MATCH="${MONITOR_FORBIDDEN_MATCH:-${G_CF_ID:-} ${G_EDGE:-}}"
MONITOR_FORBIDDEN_TIMEOUT_S="${MONITOR_FORBIDDEN_TIMEOUT_S:-45}"
# 本机过载阈值（1 分钟 load average）：超过时探测脚本超时 / 崩溃算「本机原因」，不计入失败（11-06 11:27 load 166，光 import aiohttp 就 13 s）
MONITOR_MAX_LOAD="${MONITOR_MAX_LOAD:-$(( $(sysctl -n hw.ncpu 2>/dev/null || echo 4) * 4 ))}"   # 每台 ssh 最长多久；超时 = 无法确认
ST="$MONITOR_STATE"; LOG="$MONITOR_LOG"
mkdir -p "$ST" "$(dirname "$LOG")"
now() { date '+%F %T'; }
log() { echo "$(now) $*" >> "$LOG"; }
notify() { # 标题 正文 [声音名]：入口失败不发声音；最高级别（禁止单元在跑）带声音
  [ "$MONITOR_NOTIFY" = 1 ] || return 0
  /usr/bin/osascript -e 'on run argv' -e 'if (count of argv) > 2 then' -e 'display notification (item 2 of argv) with title (item 1 of argv) sound name (item 3 of argv)' \
    -e 'else' -e 'display notification (item 2 of argv) with title (item 1 of argv)' -e 'end if' -e 'end run' "$@" >/dev/null 2>&1 || true
}
pending() { # 正文 [force] [种类]：追加一条待发消息，由桌面定时任务转发；每个种类单独限流（smoke 用 last_msg，其他用 last_msg_<种类>）
  [ -n "$MONITOR_SESSION" ] || { log "（没配 MONITOR_SESSION，不写待发消息）"; return; }
  local k="${3:-smoke}" f last t; f="$ST/last_msg$([ "$k" = smoke ] || echo "_$k")"; last=$(cat "$f" 2>/dev/null || echo 0); t=$(date +%s)
  if [ "${2:-}" != force ] && [ $((t - last)) -lt "$MONITOR_MSG_MIN_S" ]; then log "（${k}：${MONITOR_MSG_MIN_S}s 内已发过消息，这次不再发）"; return; fi
  printf '%s\n' "$MONITOR_SESSION" > "$ST/target"
  { [ -s "$ST/pending.txt" ] && printf '\n'; printf '%s\n' "$1"; } >> "$ST/pending.txt"; echo "$t" > "$f"
}
bump() { local n; n=$(( $(cat "$ST/fails" 2>/dev/null || echo 0) + 1 )); echo $n > "$ST/fails"; echo $n; }

# ── 禁止单元检查（最高级别，docs/network-policy.md §6「已知风险」）：不依赖局域网，不在家也查 ─────────────────────
# 远端只读：systemctl --user is-active <单元>；cloudflared 进程的 --config 文件里有特征、或 cloudflared / ssh 命令行里有特征就算在跑。
# shellcheck disable=SC2016
FORBID_REMOTE='units=$1; pats=$2
for u in $units; do echo "UNIT $u $(systemctl --user is-active "$u" 2>/dev/null || true)"; done
for pid in $(pgrep -x cloudflared 2>/dev/null); do
  cmd=$(tr "\0" " " < /proc/$pid/cmdline 2>/dev/null); cfg=$(printf "%s" "$cmd" | grep -oE -- "--config[= ][^ ]+" | head -1 | sed -E "s/--config[= ]//")
  for p in $pats; do { printf "%s" "$cmd" | grep -qF -- "$p" || { [ -n "$cfg" ] && grep -qF -- "$p" "$cfg" 2>/dev/null; }; } && echo "PROC $pid cloudflared $p"; done
done
for pid in $(pgrep -x ssh 2>/dev/null); do
  cmd=$(tr "\0" " " < /proc/$pid/cmdline 2>/dev/null)
  for p in $pats; do printf "%s" "$cmd" | grep -qF -- "$p" && echo "PROC $pid ssh $p"; done
done
echo DONE'
check_forbidden() {
  [ -n "$MONITOR_FORBIDDEN_UNITS" ] || return 0
  local hosts="" e h units out hits="" unknown="" ok=""
  for e in $MONITOR_FORBIDDEN_UNITS; do h="${e%%:*}"; [[ " $hosts " == *" $h "* ]] || hosts+=" $h"; done
  for h in $hosts; do
    units=""; for e in $MONITOR_FORBIDDEN_UNITS; do [ "${e%%:*}" = "$h" ] && units+=" ${e#*:}"; done
    out=$(/usr/bin/perl -e 'alarm shift; exec @ARGV' "$MONITOR_FORBIDDEN_TIMEOUT_S" \
      ssh -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 "$h" \
      "bash -s -- $(printf %q "$units") $(printf %q "$MONITOR_FORBIDDEN_MATCH")" <<< "$FORBID_REMOTE" 2>/dev/null)
    if ! grep -qx DONE <<< "$out"; then unknown+="${h}（ssh ${MONITOR_FORBIDDEN_TIMEOUT_S}s 内没查完）；"; continue; fi
    while read -r _ u st; do
      case "$st" in active|activating|reloading|deactivating) hits+="${h} 单元 ${u}=${st}；" ;; esac
    done < <(grep '^UNIT ' <<< "$out")
    while read -r _ pid name p; do hits+="${h} 进程 ${name}(pid ${pid}) 命中 ${p}；"; done < <(grep '^PROC ' <<< "$out")
    ok+=" $h"
  done
  if [ -n "$hits" ]; then
    log "【最高级别】禁止在跑的公网单元在跑：${hits}"
    notify "【最高级别】${MONITOR_NAME} 双主风险" "$hits" Sosumi
    [ -s "$ST/forbidden_alerted" ] && f="" || f=force   # 第一次发现立即发，之后按 MONITOR_MSG_MIN_S 重复
    pending "【最高级别】${MONITOR_NAME} 双主风险：组配置以外的机器上公网单元在跑（$(now)）：${hits}会和主核抢同一个公网入口。请立即停掉，查明是谁起的。" "$f" forbidden
    echo 1 > "$ST/forbidden_alerted"
  elif [ -n "$ok" ] && [ -s "$ST/forbidden_alerted" ] && [ -z "$unknown" ]; then
    log "禁止单元已不在跑：${ok# }"; : > "$ST/forbidden_alerted"
    notify "${MONITOR_NAME} 双主风险已解除" "${ok# } 上的公网单元都已停"
    pending "${MONITOR_NAME} 双主风险已解除（$(now)）：${ok# } 上的禁止单元和公网隧道进程都已不在跑。" force forbidden
  fi
  if [ -n "$unknown" ]; then
    local n; n=$(( $(cat "$ST/forbidden_unknown" 2>/dev/null || echo 0) + 1 )); echo $n > "$ST/forbidden_unknown"
    log "禁止单元无法确认（连续 ${n} 轮）：${unknown}"
    notify "${MONITOR_NAME} 禁止单元无法确认" "$unknown"
    [ "$n" -ge "$MONITOR_ALERT_AFTER" ] && pending "${MONITOR_NAME} 禁止单元无法确认（连续 ${n} 轮，不算通过）：${unknown}" "" forbidden_unknown
  else
    echo 0 > "$ST/forbidden_unknown"
    [ -z "$hits" ] && log "禁止单元检查通过：${ok# }"
  fi
}
check_forbidden

# ── 服务器磁盘与冷备新鲜度（ops/backup_daily.py --check，ops/install_backup_timer.sh 装在服务器上）：MONITOR_BACKUP_HOSTS 空 = 不查 ──
check_backups() {
  [ -n "${MONITOR_BACKUP_HOSTS:-}" ] || return 0
  local h out bad="" unknown="" ok=""
  for h in $MONITOR_BACKUP_HOSTS; do
    out=$(/usr/bin/perl -e 'alarm shift; exec @ARGV' "$MONITOR_FORBIDDEN_TIMEOUT_S" \
      ssh -o BatchMode=yes -o ConnectTimeout=20 "$h" 'python3 ~/.local/share/familiar/backup_daily.py --check' 2>/dev/null | tail -1)
    case "$out" in
      '{"ok": true'*) ok+=" $h" ;;
      '{"ok": false'*) bad+="${h}：$(printf '%s' "$out" | python3 -c 'import json,sys; print("；".join(json.load(sys.stdin)["problems"]))' 2>/dev/null)；" ;;
      *) unknown+="${h}（没装 familiar-backup 或 ssh 不通）；" ;;
    esac
  done
  if [ -n "$bad$unknown" ]; then
    log "服务器磁盘 / 冷备有问题：${bad}${unknown}"
    notify "${MONITOR_NAME} 服务器磁盘 / 冷备" "${bad}${unknown}"
    pending "${MONITOR_NAME} 服务器磁盘 / 冷备有问题（$(now)）：${bad}${unknown}" "" backup
    echo 1 > "$ST/backup_alerted"
  elif [ -s "$ST/backup_alerted" ]; then
    log "服务器磁盘 / 冷备已恢复：${ok# }"; : > "$ST/backup_alerted"
    pending "${MONITOR_NAME} 服务器磁盘 / 冷备已恢复（$(now)）：${ok# }" force backup
  else
    log "服务器磁盘 / 冷备正常：${ok# }"
  fi
}
check_backups

# ── 国内路径（ops/cn_path_check.sh）：国内入口 :28810/v1/health、国内下载口 :28811 的内容寻址包路径、daheng 上 familiar-cn1 隧道的重启次数 ──────────
# 组配置有 HA_CN_HOST 或 HA_CN_DL_URL 才查（没有国内路径的部署不受影响）；MONITOR_CN_CHECK=0 关掉。任一项不通：连续 MONITOR_ALERT_AFTER 轮后写待发消息，恢复后发「已恢复」。
check_cn_path() {
  [ "${MONITOR_CN_CHECK:-1}" = 0 ] && return 0
  local entry="${MONITOR_CN_ENTRY_URL:-}" base="${MONITOR_CN_MANIFEST_BASE:-${G_PUB1:-}}" th="${MONITOR_CN_TUNNEL_HOST:-${G_ADMIN:-}}"
  [ -z "$entry" ] && [ -n "${G_CN_HOST:-}" ] && entry="http://${G_CN_HOST}:${G_CN_PORT:-28810}"
  [ -n "$entry" ] || [ -n "${G_CN_DL:-}" ] || return 0
  [ -n "${G_CN_DL:-}" ] || base=""   # 没开下载口就不测 mirror
  local chk py out rc probs unknowns n
  chk="$(cd "$(dirname "$0")" 2>/dev/null && pwd)/cn_path_check.sh"; [ -f "$chk" ] || chk="${MONITOR_REPO:+$MONITOR_REPO/ops/cn_path_check.sh}"
  py="$(cd "$(dirname "$0")" 2>/dev/null && pwd)/mirror_probe.py"; [ -f "$py" ] || py="${MONITOR_REPO:+$MONITOR_REPO/ops/mirror_probe.py}"
  [ -n "$chk" ] && [ -f "$chk" ] || { log "国内路径检查跳过：找不到 cn_path_check.sh（MONITOR_REPO=${MONITOR_REPO:-未设}）"; return 0; }
  out=$(CN_ENTRY_URL="$entry" CN_MANIFEST_BASE="$base" CN_TUNNEL_HOST="$th" CN_STATE_DIR="$ST" CN_PROBE_PY="$py" \
        CN_RESTART_DELTA="${MONITOR_CN_RESTART_DELTA:-10}" bash "$chk" 2>&1); rc=$?
  probs=$(grep '^PROBLEM ' <<< "$out" | sed 's/^PROBLEM //'); unknowns=$(grep '^UNKNOWN ' <<< "$out" | sed 's/^UNKNOWN //')
  if [ -n "$probs" ]; then
    n=$(( $(cat "$ST/cn_fails" 2>/dev/null || echo 0) + 1 )); echo $n > "$ST/cn_fails"
    log "国内路径有问题（连续 ${n} 轮）："; while IFS= read -r l; do log "  $l"; done <<< "$probs"
    notify "${MONITOR_NAME} 国内路径不通" "$(echo "$probs" | head -2 | tr '\n' '；' | cut -c1-180)"
    if [ "$n" -ge "$MONITOR_ALERT_AFTER" ]; then
      echo 1 > "$ST/cn_alerted"
      pending "${MONITOR_NAME} 国内路径不通（连续 ${n} 轮，$(now)）：
${probs}
国内入口 / 国内下载口经 daheng → 阿里云的反向隧道（familiar-cn1）；常见原因是云主机 familiartun 的 authorized_keys 丢了 familiar-cn1 的键（11-12 的事故）。" "" cn
    fi
  elif [ $rc = 3 ] || [ -n "$unknowns" ]; then
    log "国内路径无法确认（不算通过也不算故障）：$(echo "$unknowns" | tr '\n' '；')"
  else
    log "国内路径正常"
    echo 0 > "$ST/cn_fails"
    if [ -s "$ST/cn_alerted" ]; then
      : > "$ST/cn_alerted"; notify "${MONITOR_NAME} 国内路径已恢复" "国内入口、下载口、隧道都正常"
      pending "${MONITOR_NAME} 国内路径已恢复（$(now)）：国内入口、国内下载口、familiar-cn1 隧道都正常。" force cn
    fi
  fi
}
check_cn_path

if [ -z "$LAN" ]; then
  log "监控出错：没有局域网地址（组配置 ${GROUP:-无} 的 HA_LAN_URL，或 ${ENV_FILE} 的 LAN）"; notify "${MONITOR_NAME} 入口监控出错" "没有 HA_LAN_URL，见 ops/ha_group.env.example"; exit 0
fi
export LAN

# 探测脚本 ops/entry_probe.py：本脚本旁边（安装时拷过去）→ MONITOR_REPO；跑它用的 core 项目（uv 环境、pam.identity.noise）：MONITOR_CORE_DIR → MONITOR_REPO/core → 本脚本所在仓库的 core
PROBE="$(cd "$(dirname "$0")" 2>/dev/null && pwd)/entry_probe.py"
[ -f "$PROBE" ] || PROBE="${MONITOR_REPO:+$MONITOR_REPO/ops/entry_probe.py}"
CORE_DIR="${MONITOR_CORE_DIR:-}"
for d in "${MONITOR_REPO:+$MONITOR_REPO/core}" "$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)/core"; do
  [ -z "$CORE_DIR" ] && [ -n "$d" ] && [ -f "$d/src/pam/core_env.py" ] && CORE_DIR="$d"
done
# 两类结果分开：入口问题（kind=fail / critical）和监控自己的问题（kind=error，低一级，文案写明不是入口问题）
monitor_error() { # 原因：监控自己坏了，不碰入口失败计数
  local n; n=$(( $(cat "$ST/errors" 2>/dev/null || echo 0) + 1 )); echo $n > "$ST/errors"
  log "监控自身出错（不是入口问题，连续 ${n} 轮）：$1"
  notify "${MONITOR_NAME} 入口监控自身出错" "不是入口问题：$1"
  [ "$n" -ge "$MONITOR_ALERT_AFTER" ] && pending "${MONITOR_NAME} 入口监控自身出错（连续 ${n} 轮）：$1。这不是入口不通，入口这几轮没测到。详情（监控所在的 Mac）：${LOG}、${ST}/last-run.txt" "" monitor_error
  exit 0
}
if [ -z "$PROBE" ] || [ ! -f "$PROBE" ] || [ -z "$CORE_DIR" ]; then
  monitor_error "找不到 ops/entry_probe.py 或 core 项目（MONITOR_REPO=${MONITOR_REPO:-未设}）"
fi

# 在不在部署者的局域网：LAN 通，或本机地址在 MONITOR_HOME_NET 里（LAN 不通也算在家 = 局域网 Core 挂了，让探测报出来）
IF=$(route -n get default 2>/dev/null | awk '/interface:/{print $2}'); IP=$(ipconfig getifaddr "${IF:-en0}" 2>/dev/null || true)
export BIND="${BIND:-$IP}"   # https 入口绑默认出口网卡、钉真实 IP（绕本机代理 fake-IP）
AT_HOME=0
if curl -fs -m 5 -o /dev/null --noproxy '*' "$LAN/v1/health" || { [ -n "$MONITOR_HOME_NET" ] && [[ "$IP" == "$MONITOR_HOME_NET"* ]]; }; then AT_HOME=1; fi
# 整轮留 60 s 余量给 uv 启动和收尾：探测脚本按这个给每条入口分时间，自己先停，不被外层 alarm 杀掉
export ROUND_BUDGET_S="${ROUND_BUDGET_S:-$(( MONITOR_TIMEOUT_S - 60 ))}"
probe() { ( cd "$CORE_DIR" && /usr/bin/perl -e 'alarm shift; exec @ARGV' "$MONITOR_TIMEOUT_S" uv run python "$PROBE" "$@" ); }

OUT="$ST/last-run.txt"; PROG="$ST/probe-progress.json"
rm -f "$PROG"
t0=$(date +%s)
if [ $AT_HOME = 1 ]; then
  MODE=全量; SCOPE=all
  # 在家：凭据没有就经 ssh 在主核本机登录拿一次（免口令）
  [ -s "$ST/public-cred.json" ] || probe --bootstrap >> "$LOG" 2>&1 || log "（监控设备凭据这轮没拿到）"
else
  MODE=公网; SCOPE=public
  # 本机自己没网就不算故障
  if ! curl -fs -m 8 -o /dev/null "${MONITOR_NET_CHECK:-http://captive.apple.com/hotspot-detect.html}"; then
    log "跳过：本机（${IF:-?} ${IP:-无地址}）上不了网"; exit 0
  fi
  [ -s "$ST/public-cred.json" ] || probe --bootstrap >> "$LOG" 2>&1   # 没凭据时试一次（经 ssh 在主核本机登录）
fi
probe --scope "$SCOPE" > "$OUT" 2>&1; code=$?
dur=$(( $(date +%s) - t0 ))
sed -i '' -E $'s/\x1b\\[[0-9;]*m//g' "$OUT"
FAILED=$(grep -E '^连通冒烟失败：' "$OUT" | sed 's/^连通冒烟失败：//' | sort -u)
OOPS=$(grep -E '^监控出错：' "$OUT" | sed 's/^监控出错：//' | sort -u)
# 每次重试的时刻和耗时（探测脚本缩进打印的「第 N 次…」行）照抄进日志，方便和中继、CF 的抖动对时间
grep -E '^  .*第 [0-9]+ 次' "$OUT" | sed 's/^  /  重试 /' | while IFS= read -r l; do log "$l"; done
PASSED=$(grep -cE '^通过 ' "$OUT")
LOAD=$(sysctl -n vm.loadavg 2>/dev/null | awk '{print $2}')
where() { # 外层杀掉探测脚本时，它停在哪条入口、哪一步
  local w=""
  [ -s "$PROG" ] && w=$(python3 -c 'import json,sys,time; p=json.load(open(sys.argv[1])); print("卡在 %s 的「%s」（%s 起，%ds）" % (p.get("entry") or "开始前", p.get("step") or "?", p.get("at"), int(time.time() - p.get("since", time.time()))))' "$PROG" 2>/dev/null)
  echo "${w:-还没开始测第一条（多半卡在启动、刷新令牌）}"
}

case $code in
  0) kind=ok ;;
  2) kind=fail; [ $MODE = 公网 ] && kind=critical ;;   # 不在家时公网入口一条都没通 = 用户此刻在外面连不上
  3) kind=fail ;;
  142) kind=error; OOPS="整轮超时（>${MONITOR_TIMEOUT_S}s），$(where)；本机负载 ${LOAD:-?}" ;;
  4) kind=error; OOPS="${OOPS:-探测脚本报监控出错}" ;;
  *) kind=error; OOPS="探测脚本异常退出 ${code}（$(where)）：$(grep -vE '^(通过|  )' "$OUT" | tail -2 | tr '\n' ' ' | cut -c1-240)" ;;
esac
[ $kind != error ] && [ -n "$OOPS" ] && log "监控自身出错（不影响本轮入口结果）：$(echo "$OOPS" | tr '\n' '；')"
[ $kind = error ] || echo 0 > "$ST/errors"
if [ $kind = error ]; then
  if awk -v l="${LOAD:-0}" -v m="$MONITOR_MAX_LOAD" 'BEGIN{exit !(l > m)}'; then
    log "本轮作废（${MODE}，用时 ${dur}s）：本机负载 ${LOAD} 超过 ${MONITOR_MAX_LOAD}，$(echo "$OOPS" | head -1)"; exit 0
  fi
  monitor_error "$(echo "$OOPS" | tr '\n' '；')"
fi
[ $kind != ok ] && [ -z "$FAILED" ] && FAILED="exit ${code}（输出里没有失败行）"

if [ $kind = ok ]; then
  log "通过 ${PASSED} 条入口（${MODE}），用时 ${dur}s"
  if [ -s "$ST/alerted" ]; then
    pending "${MONITOR_NAME} 入口监控：已恢复，$(now) 这一轮（${MODE}）全部 ${PASSED} 条入口通过。" force
    : > "$ST/alerted"
    notify "${MONITOR_NAME} 入口已恢复" "全部 ${PASSED} 条入口通过"
  fi
  echo 0 > "$ST/fails"
  exit 0
fi

n=$(bump)
case $kind in
  critical) title="【最高级别】${MONITOR_NAME} 公网入口全不通" ;;
  *) title="${MONITOR_NAME} 入口不通" ;;
esac
log "${title}（${MODE}，连续 ${n} 轮，exit ${code}，用时 ${dur}s，通过 ${PASSED} 条，本机负载 ${LOAD:-?}）："
while IFS= read -r l; do [ -n "$l" ] && log "  $l"; done <<< "$FAILED"
if [ $kind = critical ]; then
  notify "$title" "$(echo "$FAILED" | head -2 | tr '\n' '；' | cut -c1-180)" Sosumi
  # 第一轮就发（不等连续 2 轮）；同一段故障里按 MONITOR_MSG_MIN_S 重复
  [ -s "$ST/alerted" ] && f="" || f=force
  echo 1 > "$ST/alerted"
  pending "${title}：本机不在部署者局域网（${IP:-?}），公网入口一条都没通（$(now)，连续 ${n} 轮）。用户此刻在外面很可能连不上。失败：
${FAILED}
详情（监控所在的 Mac）：${LOG}、${OUT}" "$f" critical
  exit 0
fi
notify "$title" "$(echo "$FAILED" | head -2 | tr '\n' '；' | cut -c1-180)"
if [ "$n" -ge "$MONITOR_ALERT_AFTER" ]; then
  echo 1 > "$ST/alerted"
  pending "${title}（${MODE}）：连续 ${n} 轮。最近一轮 $(now)，exit ${code}，通过 ${PASSED} 条，失败：
${FAILED}
详情（监控所在的 Mac）：${LOG}、${OUT}"
fi
exit 0
