#!/bin/bash
# 手机连接保活：Mac 上唯一的一份守护，只管——① adb 设备在线（USB 掉了先 reconnect，再回退无线调试 adb connect）④ 手机助手存活（日常包 dev.yoli.pam）。② adb reverse / ③ ssh -L 隧道默认不管（gov 变体已退役，日常包经 Core 公网入口、不依赖 reverse）；只有显式设了 PAM_PHONE_PORTS 才按端口各维护一条 reverse+隧道。
# （④ 手机助手（<包>:helper，shell 身份进程）在跑：adbd 重启（拔插 USB、USB 调试开关）会带走它，USB 路径起的助手手机自己拉不回来，由这里经 usb-start.sh 拉起。）
# 不管别的端口、别的设备、不碰手机屏幕，不 pkill；幂等：已有一份在跑就不再起（pidfile + 命令行校验），端口已被别人的隧道占着就不重复起 ssh（只记日志）。
#
# 用法：ops/phone_keepalive.sh start|stop|status|once|run|install-launchd
#   start            后台起守护（已在跑则什么也不做）
#   stop             按 pidfile 停守护（不动 ssh 隧道之外的任何进程；自己起的隧道一起停）
#   status           守护、adb、reverse、隧道、Core 健康一屏看完
#   once             只做一轮检查与修复就退出（测试、临时自愈用）
#   run              前台循环（launchd 用）
#   install-launchd  写 ~/Library/LaunchAgents/dev.yoli.pam.phone-keepalive.plist（RunAtLoad+KeepAlive），不自动 load，加载命令会打印出来
# 环境变量：PAM_PHONE_PKG(要守助手的包，默认 dev.yoli.pam) PAM_KA_HELPER(0=不管助手) PAM_KA_HELPER_GAP(两次拉起至少隔几秒，默认30) PAM_PHONE_SERIAL(默认 bb7df9f5) PAM_PHONE_PORTS(默认空=不管 reverse/隧道；设了则空格分隔的端口各一条) PAM_PHONE_REMOTE(daheng) PAM_KA_INTERVAL(10，单次 sleep 不超过 90) PAM_KA_DIR(状态目录，默认 ~/.pam/phone-keepalive)
#   ADB / SSH / CURL / LSOF 可指向替身（回归测试用）
# 状态目录：daemon.pid  ssh.<端口>.pid  ssh.<端口>.started  keepalive.log（只记状态变化）  wifi_endpoint（上次成功的无线调试地址）
# 断联期间的等待请用 ops/phone_wait.sh（等回来再继续，别判失败）。
set -u
SERIAL="${PAM_PHONE_SERIAL:-bb7df9f5}"
PKG="${PAM_PHONE_PKG:-dev.yoli.pam}"   # 要守的包（日常包）；PAM_KA_HELPER=0 关掉助手检查
PORTS="${PAM_PHONE_PORTS:-}"
REMOTE="${PAM_PHONE_REMOTE:-daheng}"
INTERVAL="${PAM_KA_INTERVAL:-10}"; [ "$INTERVAL" -gt 90 ] 2>/dev/null && INTERVAL=90
DIR="${PAM_KA_DIR:-$HOME/.pam/phone-keepalive}"
ADB="${ADB:-$(command -v adb || echo "$HOME/Library/Android/sdk/platform-tools/adb")}"
SSH="${SSH:-/usr/bin/ssh}"; CURL="${CURL:-curl}"; LSOF="${LSOF:-lsof}"
SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
mkdir -p "$DIR"
LOG="$DIR/keepalive.log"; STATE="$DIR/last_state"

log() { echo "$(date '+%F %T') $*" >> "$LOG"; }
# 只在状态变化时记一行，避免日志刷屏
note() { local k="$1" v="$2"; local f="$DIR/.n_$k"; [ "$(cat "$f" 2>/dev/null)" = "$v" ] || { echo "$v" > "$f"; log "$k: $v"; }; }

# 带超时的命令（macOS 没有 timeout）；看门狗不继承 stdout，免得拖住 $(...)
tmo() { local s="$1"; shift; "$@" & local p=$!; ( sleep "$s" >/dev/null 2>&1; kill "$p" 2>/dev/null ) >/dev/null 2>&1 & local w=$!; wait "$p" 2>/dev/null; local rc=$?; kill "$w" 2>/dev/null; return $rc; }
adb_() { tmo 10 "$ADB" "$@"; }

alive_pid() { [ -n "${1:-}" ] && kill -0 "$1" 2>/dev/null; }
pid_is() { local p; p="$(ps -o command= -p "$1" 2>/dev/null)"; case "$p" in *"$2"*) return 0 ;; *) return 1 ;; esac; }

# ---------- ① adb ----------
EFF=""   # 当前可用的 adb 设备标识（USB 序列号或无线 ip:port）
ensure_adb() {
  EFF=""
  local st; st="$(adb_ -s "$SERIAL" get-state 2>/dev/null | tr -d '\r\n')"
  if [ "$st" = device ]; then EFF="$SERIAL"; note adb "USB 在线 $SERIAL"; return 0; fi
  # adb server 自己不响应才重启 server（连续两次才动手），平时不 kill-server
  local lst; lst="$(adb_ devices 2>/dev/null)"; local rc=$?
  if [ $rc -ne 0 ] || [ -z "$lst" ]; then
    local n; n=$(( $(cat "$DIR/.srvfail" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$DIR/.srvfail"
    if [ "$n" -ge 2 ]; then log "adb server 不响应 $n 次，start-server"; adb_ start-server >/dev/null 2>&1; echo 0 > "$DIR/.srvfail"; fi
    note adb "adb server 无响应"; return 1
  fi
  echo 0 > "$DIR/.srvfail"
  case "$lst" in
    *"$SERIAL"*offline*) adb_ reconnect offline >/dev/null 2>&1; note adb "$SERIAL offline → reconnect offline" ;;
    *"$SERIAL"*unauthorized*) note adb "$SERIAL 未授权（需要手机上点允许 USB 调试，我不代点）"; return 1 ;;
  esac
  st="$(adb_ -s "$SERIAL" get-state 2>/dev/null | tr -d '\r\n')"
  if [ "$st" = device ]; then EFF="$SERIAL"; note adb "USB 恢复 $SERIAL"; return 0; fi
  # USB 不在：回退无线调试。候选 = mDNS 里这台手机的连接服务 + 上次成功的地址
  local cand=""
  cand="$(adb_ mdns services 2>/dev/null | awk -v s="$SERIAL" '$1 ~ s && /_adb-tls-connect/ {print $NF}' | head -1)"
  [ -n "$cand" ] || cand="$(cat "$DIR/wifi_endpoint" 2>/dev/null)"
  if [ -n "$cand" ]; then
    adb_ connect "$cand" >/dev/null 2>&1
    if [ "$(adb_ -s "$cand" get-state 2>/dev/null | tr -d '\r\n')" = device ]; then
      echo "$cand" > "$DIR/wifi_endpoint"; EFF="$cand"; note adb "USB 不在，已回退无线调试 $cand"; return 0
    fi
  fi
  note adb "设备不在线（USB 与无线都不通），等待重连"; return 1
}

# ---------- ② reverse ----------
ensure_reverse() {
  [ -n "$EFF" ] || return 0
  local PORT
  for PORT in $PORTS; do
    if ! adb_ -s "$EFF" reverse --list 2>/dev/null | grep -q "tcp:$PORT"; then
      adb_ -s "$EFF" reverse "tcp:$PORT" "tcp:$PORT" >/dev/null 2>&1 && log "reverse tcp:$PORT 已恢复（${EFF}）"
    fi
  done
}

# ---------- ③ ssh -L（每个端口各一条，状态文件按端口分开；PORT 由调用方的循环变量提供） ----------
spid() { echo "$DIR/ssh.$PORT.pid"; }
listener_pid() { "$LSOF" -nP -iTCP:"$PORT" -sTCP:LISTEN -t 2>/dev/null | head -1; }
health_local() { [ "$("$CURL" -s -m3 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/v1/health" 2>/dev/null)" = 200 ]; }
health_remote() { tmo 10 "$SSH" -o BatchMode=yes -o ConnectTimeout=5 "$REMOTE" "curl -s -m3 -o /dev/null -w '%{http_code}' http://127.0.0.1:$PORT/v1/health" 2>/dev/null | grep -q 200; }
start_tunnel() {
  "$SSH" -N -o BatchMode=yes -o ControlMaster=no -o ControlPath=none -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
    -L "127.0.0.1:$PORT:127.0.0.1:$PORT" "$REMOTE" </dev/null >>"$DIR/ssh.log" 2>&1 &
  echo $! > "$(spid)"; date +%s > "$DIR/ssh.$PORT.started"; log "ssh -L $PORT 已起 pid $!"
}
ensure_tunnel() {
  local lp mine; lp="$(listener_pid)"; mine="$(cat "$(spid)" 2>/dev/null)"
  if [ -z "$lp" ]; then
    if alive_pid "$mine" && pid_is "$mine" "$PORT:127.0.0.1:$PORT"; then
      # 刚起的 ssh 还在建链（Mac 负载高时要十几秒）：给 45 秒，别每轮再起一个（此前 09:44 与 09:51 出现一串连发）
      [ $(( $(date +%s) - $(cat "$DIR/ssh.$PORT.started" 2>/dev/null || echo 0) )) -lt 45 ] && { note "tunnel$PORT" "ssh 建链中（pid ${mine}）"; return 0; }
      kill "$mine" 2>/dev/null   # 超时仍没监听：只杀自己记的这个
    fi
    start_tunnel; note "tunnel$PORT" "无监听，已重起"; return 0
  fi
  if [ "$lp" != "$mine" ]; then
    # 端口被别人的隧道占着：不重复起、不杀；只记一次
    note "tunnel$PORT" "端口 $PORT 由 pid $lp 监听（非本守护），不重复起；$(ps -o command= -p "$lp" 2>/dev/null | cut -c1-80)"; return 0
  fi
  if health_local; then echo 0 > "$DIR/.hfail$PORT"; note "tunnel$PORT" "正常（自起 pid ${lp}）"; return 0; fi
  local n; n=$(( $(cat "$DIR/.hfail$PORT" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$DIR/.hfail$PORT"
  [ "$n" -ge 3 ] || return 0
  if health_remote; then
    log "Core 在 $REMOTE 健康但本地隧道不通（${PORT}，连续 ${n} 次），重起自己的 ssh pid $mine"; kill "$mine" 2>/dev/null; sleep 1; start_tunnel; echo 0 > "$DIR/.hfail$PORT"
  else
    note "tunnel$PORT" "Core 本身不健康（$REMOTE 上 $PORT 无 200，可能在升级重启），隧道不动，等 Core 回来"
  fi
}
ensure_tunnels() { local PORT; for PORT in $PORTS; do ensure_tunnel; done; }

# ---------- ④ 手机助手 ----------
# 只在设备在线时查（pidof，只读）；不在才拉：先跑 usb-start.sh（Familiar 在助手不在时会把它写成带一次性口令的启动脚本）；
# 脚本说「先打开 Familiar」（Familiar 进程被杀/冻了，没来得及重写脚本）就经助手的 content provider 把 Familiar 进程叫起来（不出界面、不碰前台），再跑一次。
# 同一台手机两次尝试至少隔 HELPER_GAP 秒；不碰屏幕、不点任何东西。
HELPER_GAP="${PAM_KA_HELPER_GAP:-30}"
helper_pid() { adb_ -s "$EFF" shell "pidof '$PKG:helper'" 2>/dev/null | tr -d '\r\n'; }
run_usb_start() { adb_ -s "$EFF" shell "sh /sdcard/Android/data/$PKG/files/usb-start.sh" 2>&1 | tr -d '\r' | tail -2 | tr '\n' ' '; }
ensure_helper() {
  [ -n "$EFF" ] || return 0
  [ "${PAM_KA_HELPER:-1}" = 0 ] && return 0
  local pid; pid="$(helper_pid)"
  if [ -n "$pid" ]; then note helper "助手在跑 pid $pid"; return 0; fi
  # 包没装就不管（脚本文件不在）：只记一次
  if ! adb_ -s "$EFF" shell "[ -f /sdcard/Android/data/$PKG/files/usb-start.sh ]" >/dev/null 2>&1; then note helper "$PKG 没装或还没跑过（无 usb-start.sh），不拉助手"; return 0; fi
  local last now; last="$(cat "$DIR/.helper_try" 2>/dev/null || echo 0)"; now="$(date +%s)"
  [ $(( now - last )) -lt "$HELPER_GAP" ] && return 0
  echo "$now" > "$DIR/.helper_try"
  local out; out="$(run_usb_start)"
  if [ -z "$(helper_pid)" ]; then
    adb_ -s "$EFF" shell "content query --uri content://$PKG.helper/wake" >/dev/null 2>&1   # 叫起 Familiar 进程，让它重写启动脚本
    sleep 4
    out="$out| $(run_usb_start)"
  fi
  pid="$(helper_pid)"
  if [ -n "$pid" ]; then log "助手不在，已经 usb-start.sh 拉起 pid $pid"; note helper "助手在跑 pid ${pid}（刚拉起）"
  else note helper "助手没拉起来：$out"; fi
}

tick() {
  # 单轮互斥：mkdir 原子锁，陈旧锁（>120 秒）自动清
  local lk="$DIR/tick.lock"
  if ! mkdir "$lk" 2>/dev/null; then
    [ -n "$(find "$lk" -maxdepth 0 -mmin +2 2>/dev/null)" ] && rmdir "$lk" 2>/dev/null; mkdir "$lk" 2>/dev/null || return 0
  fi
  trap 'rmdir "$lk" 2>/dev/null' RETURN
  ensure_adb; ensure_reverse; ensure_tunnels; ensure_helper
  date +%s > "$DIR/last_tick"
}

daemon_pid() { local p; p="$(cat "$DIR/daemon.pid" 2>/dev/null)"; alive_pid "$p" && pid_is "$p" "phone_keepalive" && echo "$p"; }

case "${1:-status}" in
  once) tick ;;
  run)
    if [ -n "$(daemon_pid)" ] && [ "$(daemon_pid)" != "$$" ]; then echo "已有守护在跑 pid $(daemon_pid)"; exit 0; fi
    echo $$ > "$DIR/daemon.pid"; log "守护启动 pid $$（serial=$SERIAL ports=${PORTS} remote=${REMOTE}）"
    trap 'log "守护退出"; rm -f "$DIR/daemon.pid"; exit 0' TERM INT
    while true; do tick; sleep "$INTERVAL" & wait $!; done ;;
  start)
    if [ -n "$(daemon_pid)" ]; then echo "已在运行 pid $(daemon_pid)"; exit 0; fi
    nohup bash "$SELF" run >/dev/null 2>&1 </dev/null &
    sleep 1; echo "已启动 pid $(daemon_pid)，日志 $LOG" ;;
  stop)
    p="$(daemon_pid)"; [ -n "$p" ] && kill "$p" && echo "已停守护 $p" || echo "守护没在跑"
    for PORT in $PORTS; do m="$(cat "$(spid)" 2>/dev/null)"; if alive_pid "$m" && pid_is "$m" "$PORT:127.0.0.1:$PORT"; then kill "$m"; echo "已停自起隧道 $PORT: $m"; fi; done ;;
  status)
    echo "守护: $(daemon_pid || true)  | 最近一轮: $(( $(date +%s) - $(cat "$DIR/last_tick" 2>/dev/null || echo 0) )) 秒前"
    echo "adb 设备: $(adb_ devices 2>/dev/null | tail -n +2 | tr '\n' ' ')"
    echo "reverse: $(adb_ -s "$SERIAL" reverse --list 2>/dev/null | tr '\n' ' ')"
    for PORT in $PORTS; do echo "隧道 $PORT 监听 pid: $(listener_pid)（自起: $(cat "$(spid)" 2>/dev/null)）  Core 本地健康: $(health_local && echo 200 || echo 否)"; done
    tail -5 "$LOG" 2>/dev/null ;;
  install-launchd)
    P="$HOME/Library/LaunchAgents/dev.yoli.pam.phone-keepalive.plist"
    cat > "$P" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>dev.yoli.pam.phone-keepalive</string>
<key>ProgramArguments</key><array><string>/bin/bash</string><string>$SELF</string><string>run</string></array>
<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
<key>EnvironmentVariables</key><dict><key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:$HOME/Library/Android/sdk/platform-tools</string></dict>
<key>StandardErrorPath</key><string>$DIR/launchd.err</string>
</dict></plist>
PL
    echo "已写 ${P}；先 stop 手起的，再：launchctl bootstrap gui/$(id -u) ${P}（卸载：launchctl bootout gui/$(id -u)/dev.yoli.pam.phone-keepalive）" ;;
  *) sed -n 2,16p "$0"; exit 2 ;;
esac
