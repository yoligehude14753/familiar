#!/usr/bin/env bash
# 用途：Familiar 更新后把还在跑旧代码的本机核换成这一版（同 Windows core-keeper.ts 的 stale 处理），并修好 launchd 的启动路径。
#   更新只替换 .app，launchd（KeepAlive）看着的 Core 进程不停，照旧跑更新前的代码。run-core 每次起 Core 前把本包的 build
#   （Core/build，build_app.sh 写）记进 <数据目录>/core-build；这里比对两个 build 决定要不要换。
#   **单调升级**：只有本包 build 严格大于 core-build 记的那个才换新；相等报 current、更小报 older，都直接退出 0。
#   改名前的旧包与 Familiar.app（同 bundle id、共用 ~/.pam-solo）共存时，旧包看到的是更高版本的核，绝不能杀 ——
#   2026-12-08 18:52–18:59 连续 8 次重启风暴就是「ran != build 就 kill + kickstart」两边互杀造成的。
#   **路径自愈**：launchd plist 的 ProgramArguments 可能还指着上一个 .app 里的 run-core（installer 只在装机时写一次）。
#   服务根本没登记、plist 又指着已经不存在的路径（App 被拖进废纸篓再加回来）时同样自愈：让 installer 重写并重新登记（修 D8）。
#   换新前先比这个路径，不同就让包内同一 installer（Core/install-core → install_core.py）原子重写 plist 并在同一个服务上
#   bootout/bootstrap，再等就绪；路径本来就对才走 kill SIGTERM + kickstart。
#   服务还登记着、但 plist 指向的路径已经完全不存在（App 被移动 / 更新到别的目录，launchd 每 10 s 重试一次）时也修：
#   这种情况以前只在本包 build 更大时才处理，同版本直接报 down，壳什么都不做，坏 plist 永远留着（FIX-MAC-AGENT）。
#   壳启动、回到前台、点「启动本机核」时后台跑（LocalCore.swift SoloCore.renewIfStale）；更新的替换脚本最后会重新打开 Familiar。
# 用法：Core/renew-core   输出一个状态：dev（没有 build 号的开发包，不判断）/ absent（没装本机核）/ current / older（在跑的是更高版本）
#       / down（没在服务，launchd 再起就是这个路径的新代码）/ updated / failed
# 依赖：bash、curl、launchctl、plutil；路径自愈要包里的 Core/install-core 或 python3 + Core/install_core.py。
#       测试 macos/scripts/test_core_renew.sh（launchctl、curl 是桩，plist 在假 HOME 里，不碰真的 launchd 和 ~/.pam-solo）。
set -uo pipefail
# -P：路径自愈要拿物理路径比（install_core.py 写 plist 时 runtime.resolve()），否则从 /tmp、/var 这类
# 符号链接目录起的包会每次都「发现路径不同」→ 每次回前台都 bootout/bootstrap 一次，自己造一轮重启。
RUNTIME="$(cd "$(dirname "$0")" && pwd -P)"
CORE_HOME="${PAM_HOME:-$HOME/.pam-solo}"
# plist 的位置跟 installer 一致（install_core.py --user-home）：测试用 PAM_USER_HOME 指到假 HOME，绝不读写真用户的 LaunchAgents
USER_HOME="${PAM_USER_HOME:-$HOME}"
PORT="${PAM_PORT:-18820}"
LABEL="${PAM_CORE_LABEL:-uk.yoliyoli.pam-solo}"
TARGET="gui/$(id -u)/$LABEL"
PLIST="$USER_HOME/Library/LaunchAgents/$LABEL.plist"
RUN_CORE="$RUNTIME/run-core"
WAIT_S="${PAM_RENEW_WAIT_S:-30}"  # Core 自己 15 s 收尾强退，launchd ExitTimeOut 20 s
PLUTIL="${PAM_PLUTIL:-/usr/bin/plutil}"
[[ -x "$PLUTIL" ]] || PLUTIL="$(command -v plutil || true)"
LOCALE="${PAM_LOCALE:-}"
[[ -n "$LOCALE" ]] || LOCALE="$(tr -d "[:space:]" 2>/dev/null < "$RUNTIME/locale")"
[[ "$LOCALE" == en ]] || LOCALE=zh

build="$(tr -d "[:space:]" 2>/dev/null < "$RUNTIME/build")"
[[ -n "$build" ]] || { echo dev; exit 0; }
# 不是纯数字就不是 build 号（开发包手写的脏内容）：不判断，照旧
[[ "$build" =~ ^[0-9]+$ ]] || { echo dev; exit 0; }

ran() { tr -d "[:space:]" 2>/dev/null < "$CORE_HOME/core-build"; }
serving() { curl -fsS -o /dev/null -m 2 "http://127.0.0.1:$PORT/v1/health" 2>/dev/null; }
log() { echo "$(date '+%F %T') $*" >> "$CORE_HOME/pam-core.log"; }
# ── 路径自愈：launchd 现在指向的 run-core 是不是本包的 ────────────────────────
# 读 plist 里 argv 的 run-core（读不到：手工删了 / 格式怪 → 返回空，走原来的 kill + kickstart）。
# 用 xml1 而不是 json：plutil 的 JSON 输出会把 "/" 转义成 "\/"，
# 拿到的路径跟 $RUNTIME 永远不相等，每次回前台都会判定「路径不同」→ 反复 bootout/bootstrap。
plist_run_core() {
  [[ -f "$PLIST" && -n "$PLUTIL" ]] || return 0
  "$PLUTIL" -convert xml1 -o - "$PLIST" 2>/dev/null \
    | grep -o '<string>[^<]*/run-core</string>' | head -1 | sed -e 's|^<string>||' -e 's|</string>$||'
}

# 物理路径（目录不存在就原样返回：那种情况本来就该重写）
canon() {
  local p="$1" d
  d="$(cd "$(dirname "$p")" 2>/dev/null && pwd -P)" || { printf '%s' "$p"; return 0; }
  printf '%s/%s' "${d%/}" "$(basename "$p")"
}

# 包内同一 installer：Core/install-core 会按包里 uv 的 Python 3.12 解析（core/scripts/deploy_mac_local.sh），
# 没有就用 python3 + install_core.py。它会用 owned_service() 核对 label / 节点 / 数据目录，不是自己的服务就拒绝，
# 写 plist 走临时文件 + plutil 校验 + rename，读完即生效，中途断电也不会留下半个 plist。
heal_plist() {
  local out="" rc=1
  if [[ -x "$RUNTIME/install-core" ]]; then
    rc=0
    out="$(PAM_STANDALONE=1 PAM_CORE_RUNTIME="$RUNTIME" PAM_LOCAL_HOME="$CORE_HOME" PAM_CORE_LABEL="$LABEL" PAM_PORT="$PORT" \
      bash "$RUNTIME/install-core" --apply --standalone --data-home "$CORE_HOME" --user-home "$USER_HOME" \
      --label "$LABEL" --port "$PORT" --locale "$LOCALE" 2>&1)" || rc=$?
    (( rc == 0 )) && return 0
  fi
  if [[ -f "$RUNTIME/install_core.py" ]] && command -v python3 >/dev/null 2>&1; then
    rc=0
    out="$(python3 -I "$RUNTIME/install_core.py" --runtime "$RUNTIME" --standalone --apply --data-home "$CORE_HOME" \
      --user-home "$USER_HOME" --label "$LABEL" --port "$PORT" --locale "$LOCALE" 2>&1)" || rc=$?
    (( rc == 0 )) && return 0
  fi
  printf '%s\n' "${out:-包内缺少 installer（Core/install-core 或 python3 + Core/install_core.py）}" >&2
  return 1
}


# ── 服务没登记：通常是没装过。但 App 被拖进废纸篓再重装之后，plist 可能还指着废纸篓里那份已经不存在的 run-core
#   （launchd 早把那个任务当失败丢掉了）——这台机器上点「启动本机核」永远起不来，用户看不出为什么。修 D8 / BUG-07①：
#   只要 plist 指的不是本包的 run-core，就让 installer 原子重写并重新登记一次；**旧 .app 还在盘上时同样自愈**
#   （用户把上一版留在 /Applications、又从新包点「启动本机核」，以前这里报 absent 什么都不做，那一版就永远起不来）。
#   plist 本来就指着本包（路径还活着、只是服务没登记）→ 照旧报 absent：那可能是另一份装在正常用，不抢。
if ! launchctl print "$TARGET" >/dev/null 2>&1; then
  absent_old="$(plist_run_core)"
  if [[ -n "$absent_old" && "$(canon "$absent_old")" != "$RUN_CORE" ]]; then
    # 单调升级优先于自愈：数据目录记的是更高版本的核（用户打开的是磁盘上残留的旧包）→ 绝不能让旧包重新登记：
    # 它一起来就会用自己那份 run_core.sh 把 core-build 覆盖成旧值（run_core.sh 起 Core 时写这个文件），
    # 之后新版本反而被判成「更旧」。同版本才放行自愈。
    absent_now="$(ran)"; absent_now_n="$absent_now"
    [[ "$absent_now_n" =~ ^[0-9]+$ ]] || absent_now_n=0
    if (( 10#$build < 10#$absent_now_n )); then
      log "launchd 没登记这个服务，plist 还指着 ${absent_old}，但数据目录记的是更高版本的核（${absent_now_n} > ${build}）：旧包不重新登记、不改写 plist"
      echo older
      exit 0
    fi
    if [[ -e "$absent_old" ]]; then
      log "launchd 没登记这个服务，plist 还指着另一份 ${absent_old}（那份 App 还在盘上）：重写到 ${RUN_CORE}（build ${build}）再登记"
    else
      log "launchd 没登记这个服务，plist 还指着已经不存在的 ${absent_old}：重写到 ${RUN_CORE}（build ${build}）再登记"
    fi
    heal_plist || { echo failed; exit 1; }
    for ((i = 0; i < WAIT_S * 2; i++)); do
      serving && break
      sleep 0.5
    done
    serving || { echo failed; exit 1; }
    echo updated
    exit 0
  fi
  echo absent
  exit 0
fi

# ── 单调升级：只往大的走，绝不杀更高版本 ─────────────────────────────────────
# 更新前那版没记过 core-build（老版本起的）算 0，照旧换新。
# 10#：build 号理论上可能有前导 0，别让 (( )) 当八进制算（"08" 会直接报错）。
now="$(ran)"
now_n="$now"
[[ "$now_n" =~ ^[0-9]+$ ]] || now_n=0
if (( 10#$build < 10#$now_n )); then echo older; exit 0; fi

old_path="$(plist_run_core)"
# 路径自愈：只在本包更新（build 更大）时改写。同版本绝不抢 plist —— 两份包共用 label / 数据目录时，
# 同版本的一方去改 plist / 重启服务就是 2026-12-08 那轮重启风暴的翻版；同版本只管下面那条「服务还活着吗」。
if [[ -n "$old_path" && "$(canon "$old_path")" != "$RUN_CORE" ]] && (( 10#$build > 10#$now_n )); then
  log "launchd 的启动路径还指着 ${old_path}（这一版在 ${RUN_CORE}，build ${now:-?} → ${build}）：让 installer 原子重写 plist 再起"
  heal_plist || { echo failed; exit 1; }
  # install_core.py 已经 bootout（SIGTERM 收尾）+ bootstrap（新路径新代码），等它记下 build 并答健康检查
  for ((i = 0; i < WAIT_S * 2; i++)); do
    serving && [[ "$(ran)" == "$build" ]] && break
    sleep 0.5
  done
  serving && [[ "$(ran)" == "$build" ]] || { echo failed; exit 1; }
  echo updated
  exit 0
fi

# ── 已登记 + 启动路径已经不在了（FIX-MAC-AGENT）──────────────────────────────
# 用户机上的现场：plist 的 ProgramArguments / WorkingDirectory 指着一个已经被移动 / 删掉的 .app，launchd 在
# spawn 阶段就 chdir 失败（EX_CONFIG=78），run-core 一行都跑不到 → KeepAlive 每 ThrottleInterval 再来一次
# （runs=2276，日志与 CPU 一直涨，看起来像「Familiar 反复要钥匙串」）。上面那条「路径自愈」只在本包 build 更大时
# 才抢 plist，所以同版本走到这里以前直接报 down，壳拿到 down 什么也不做 —— 那条坏 plist 永远留着。
# 死路径不是「另一份包在正常跑」，谁都不会因为它被抢：只要本包 build 不小于数据目录记的那一版就修
# （更小的上面已经按单调升级报 older 退出了，旧包不许靠死路径把自己重新登记回去）。
# 端口上有人答话（serving）就不动：那可能是开发时自己起的进程 / 另一份装在正常用，同版本不抢（见 6c）。
if [[ -n "$old_path" && ! -e "$old_path" ]] && ! serving; then
  log "launchd 的启动路径还指着 ${old_path}，但它已经不在了（这一版在 ${RUN_CORE}，build ${now:-?} → ${build}）：重写 plist 并重新登记"
  heal_plist || { echo failed; exit 1; }
  # install_core.py 已经 bootout（停掉每 10 s 一次的重试）+ 写新 plist + bootstrap，等它记下 build 并答健康检查
  for ((i = 0; i < WAIT_S * 2; i++)); do
    serving && [[ "$(ran)" == "$build" ]] && break
    sleep 0.5
  done
  serving && [[ "$(ran)" == "$build" ]] || { echo failed; exit 1; }
  echo updated
  exit 0
fi

# ── 这一版就是数据目录里记的那一版（BUG-07①）────────────────────────────────
# 早退放在路径与存活检查之后：服务没在跑（崩过 / 被系统停掉 / 用户手动 bootout）时报 down，让壳按这一版的代码去起；
# 以前这里直接 echo current，壳拿到 current 就当「已是最新、什么都没发生」，用户点「启动本机核」没有任何反应。
if (( 10#$build == 10#$now_n )); then
  serving && { echo current; exit 0; }
  echo down
  exit 0
fi

# ── 路径本来就对：停掉旧进程，等端口放开，用新代码起一次 ──────────────────────
serving || { echo down; exit 0; }

log "Familiar 更新过，本机核还是 build ${now} 的旧代码（这一版 ${build}）：停掉换新的"
launchctl kill SIGTERM "$TARGET" >/dev/null 2>&1 || { echo failed; exit 1; }
# 旧进程退出、端口放开；launchd 可能已经自己起了新的（它先写 core-build 再服务），也算放开了
for ((i = 0; i < WAIT_S * 2; i++)); do
  serving && [[ "$(ran)" != "$build" ]] || break
  sleep 0.5
done
if serving && [[ "$(ran)" != "$build" ]]; then echo failed; exit 1; fi
# 已经在跑新的就什么都不做；还没起就不等 ThrottleInterval，现在起
launchctl kickstart "$TARGET" >/dev/null 2>&1 || true
echo updated
