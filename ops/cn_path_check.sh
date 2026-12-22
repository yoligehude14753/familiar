#!/bin/bash
# 干什么：国内路径的一轮探测（常驻监控 ops/entry_monitor.sh 每轮调一次；也可手动跑）。11-12 阿里云 familiartun 的 authorized_keys 被覆盖、daheng 的 familiar-cn1 隧道被拒，
#   国内入口 :28810 和下载口 :28811 一起 502 了两天，名册里没有这条入口、发版也只 HEAD 主地址，没人发现；这里把它们补进常驻探测。三项：
#   1. 国内入口：GET <CN_ENTRY_URL>/v1/health 必须 200（经 daheng → 阿里云的反向隧道回到 Core）；
#   2. 国内下载口：读 <CN_MANIFEST_BASE>/v1/app/manifest 里 windows-zh / macos-zh / android-cn 的 mirror（路径 /v1/app/i/<16 位 hex>/<文件>，会走隧道回源），
#      逐个 Range 0-0，要 200/206 且总长 == manifest 登记的 size（ops/mirror_probe.py watch）；
#   3. 隧道单元 familiar-cn1 的重启次数：ssh <CN_TUNNEL_HOST> 取 systemctl --user 的 NRestarts，和上一轮比，涨幅 ≥ CN_RESTART_DELTA 就告警
#      （Restart=always + StartLimitIntervalSec=0 会每 3 秒无限静默重试：被拒的那两天涨到 4.6 万次；正常是 0）。
# 输出：每项一行 `OK …` / `PROBLEM …` / `UNKNOWN …`（UNKNOWN = 没能确认，如 ssh 不通；不算隧道故障）。退出码：0 没问题；1 有 PROBLEM；3 只有 UNKNOWN。
# 环境变量（都来自组配置 / 监控配置，代码里不写任何地址）：
#   CN_ENTRY_URL        国内入口，如 http://<HA_CN_HOST>:<HA_CN_PORT>；空 = 不测这项
#   CN_MANIFEST_BASE    读 manifest 的站点根（走 https 主地址，如 HA_PUBLIC_URLS 第一个）；空 = 不测下载口
#   CN_TUNNEL_HOST      跑 familiar-cn1 的服务器的 ssh 别名（默认 HA_ADMIN_HOST）；空 = 不测重启次数
#   CN_TUNNEL_UNIT      默认 familiar-cn1.service
#   CN_STATE_DIR        存上一轮 NRestarts 的目录（默认 ~/.pam/entry-monitor）
#   CN_RESTART_DELTA    两轮之间涨幅阈值，默认 10（一轮 15 分钟，正常为 0，断了是 300 左右）
#   CN_PROBE_PY         ops/mirror_probe.py 的路径（默认本脚本旁边）
#   CN_SSH_TIMEOUT_S    ssh 最长多久，默认 30
set -uo pipefail
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"   # 追加不是前置：调用方（和自测）放在 PATH 前面的命令优先
HERE="$(cd "$(dirname "$0")" && pwd)"
ENTRY="${CN_ENTRY_URL:-}"; BASE="${CN_MANIFEST_BASE:-}"; TH="${CN_TUNNEL_HOST:-}"
UNIT="${CN_TUNNEL_UNIT:-familiar-cn1.service}"
STATE="${CN_STATE_DIR:-$HOME/.pam/entry-monitor}"; DELTA="${CN_RESTART_DELTA:-10}"
PY="${CN_PROBE_PY:-$HERE/mirror_probe.py}"; SSH_T="${CN_SSH_TIMEOUT_S:-30}"
problems=0; unknowns=0
ok() { echo "OK $*"; }
bad() { echo "PROBLEM $*"; problems=$((problems + 1)); }
unk() { echo "UNKNOWN $*"; unknowns=$((unknowns + 1)); }

# 1) 国内入口
if [ -n "$ENTRY" ]; then
  code=$(curl -s -m 10 --noproxy '*' -o /dev/null -w '%{http_code}' "${ENTRY%/}/v1/health" 2>/dev/null || true)
  if [ "$code" = 200 ]; then ok "国内入口 ${ENTRY%/}/v1/health 200"
  else bad "国内入口 ${ENTRY%/}/v1/health 返回 ${code:-无响应}（应为 200；多半是 daheng 到国内云主机的 familiar-cn1 隧道断了）"; fi
fi

# 2) 国内下载口：走会经隧道回源的内容寻址路径
if [ -n "$BASE" ]; then
  if [ ! -f "$PY" ]; then unk "找不到 mirror_probe.py（${PY}），下载口没测"
  else
    out=$(python3 "$PY" watch "$BASE" 2>&1); rc=$?
    case $rc in
      0) n_ok=$(printf '%s\n' "$out" | grep -c '^OK')
         if [ "$n_ok" -gt 0 ]; then ok "国内下载口 mirror：${n_ok} 个包都 200/206 且总长对得上"; else ok "国内下载口：$(printf '%s' "$out" | head -1)"; fi ;;
      1) while IFS= read -r l; do [ -n "$l" ] && bad "国内下载口 ${l}"; done < <(printf '%s\n' "$out" | grep '^FAIL') ;;
      *) unk "读不到 ${BASE} 的 manifest，下载口没测：$(printf '%s\n' "$out" | tail -1 | cut -c1-200)" ;;
    esac
  fi
fi

# 3) familiar-cn1 重启次数
if [ -n "$TH" ]; then
  mkdir -p "$STATE"
  out=$(/usr/bin/perl -e 'alarm shift; exec @ARGV' "$SSH_T" ssh -o BatchMode=yes -o ConnectTimeout=15 "$TH" \
        "systemctl --user show ${UNIT} -p NRestarts -p ActiveState 2>/dev/null" 2>/dev/null)
  n=$(printf '%s\n' "$out" | sed -n 's/^NRestarts=//p' | head -1); st=$(printf '%s\n' "$out" | sed -n 's/^ActiveState=//p' | head -1)
  if ! [[ "$n" =~ ^[0-9]+$ ]]; then unk "取不到 ${TH} 上 ${UNIT} 的重启次数（ssh 不通或没有这个单元），隧道重启没测"
  else
    now=$(date +%s); prev=$(cat "$STATE/cn1_nrestarts" 2>/dev/null || true); pt=$(cat "$STATE/cn1_nrestarts_t" 2>/dev/null || echo "$now")
    echo "$n" > "$STATE/cn1_nrestarts"; echo "$now" > "$STATE/cn1_nrestarts_t"
    if ! [[ "$prev" =~ ^[0-9]+$ ]]; then ok "${UNIT} 重启次数 ${n}（${st:-?}，第一轮，记下基线）"
    elif [ "$n" -lt "$prev" ]; then ok "${UNIT} 重启次数 ${n}（比上一轮的 ${prev} 小：单元被手动重启过，重新计数）"
    elif [ $((n - prev)) -ge "$DELTA" ]; then
      bad "${UNIT} 在 $(( (now - pt) / 60 )) 分钟内重启了 $((n - prev)) 次（${prev} → ${n}，当前 ${st:-?}；阈值 ${DELTA}）：隧道在反复被拒或断开，看 journalctl --user -u ${UNIT}，多半是国内云主机 familiartun 的 authorized_keys 里没有 familiar-cn1 的键"
    else ok "${UNIT} 重启次数 ${n}（+$((n - prev))，阈值 ${DELTA}，${st:-?}）"; fi
  fi
fi

[ $problems -gt 0 ] && exit 1
[ $unknowns -gt 0 ] && exit 3
exit 0
