#!/bin/bash
# 连续发版守候：合并员每写出一行新的「0.3.9.<N> 可发 = <sha>」就发那一版，发完接着等下一行。
# 用法：rel-loop.sh <已发的最后一版尾数，如 35> <它的 40 位 SHA>
# 停：touch ~/.cache/rel-loop.stop（当前在发的那一版会发完）。只由主会话启动（screen relloop）。
# 11-12 09:50 改：发之前先确认本机直连得上 daheng（发版工具只走直连）；连不上就等，不把这一版记成失败。
export LC_ALL=C
LAST="$1"; PREV="$2"; PREVVER="0.3.9.$1"
P=~/Documents/pam-muse-ref/status/batch-release/progress-0.3.9.3.txt
OUT=~/.cache/rel-chain.out
now() { date '+%F %T'; }
# ssh 代理：默认尊重 ~/.ssh/config（192.168.199.118 不通时自动回退 Tailscale）；确需强制局域网直连时设 PAM_SSH_DIRECT=1（才加 -o ProxyCommand=none -o ProxyJump=none）。
[[ "${PAM_SSH_DIRECT:-}" == 1 ]] && _PAM_DIRECT="-o ProxyCommand=none -o ProxyJump=none" || _PAM_DIRECT=""
reach() { ssh $_PAM_DIRECT -o ControlPath=none -o ConnectTimeout=8 -o BatchMode=yes ai@192.168.199.118 true 2>/dev/null; }
wait_reach() {
  local told=0
  until reach; do
    [[ -f ~/.cache/rel-loop.stop ]] && return 1
    if [[ $told = 0 ]]; then
      echo "$(now) relloop：本机直连不上 daheng（VPN 可能掉了），等它恢复" >> "$OUT"
      echo "$(now) 【主会话·自动】本机直连不上 daheng（UniVPN 可能掉了），发版先等着，连上后自动接着发。" >> "$P"
      told=1
    fi
    sleep 60
  done
  [[ $told = 1 ]] && echo "$(now) relloop：daheng 连上了" >> "$OUT"
  return 0
}
SKIP="$LAST"   # 这个尾数及以下的「可发」行不再看（已发的，或确实发失败的）
echo "$(now) relloop：从 0.3.9.$((LAST + 1)) 起连续守候" >> "$OUT"
while [[ ! -f ~/.cache/rel-loop.stop ]]; do
  best=""; bestn=0
  while read -r line; do
    n="$(echo "$line" | grep -oE '^0\.3\.9\.[0-9]+' | awk -F. '{print $4}')"
    [[ -n "$n" && "$n" -gt "$SKIP" && "$n" -gt "$bestn" ]] && { bestn=$n; best="$line"; }
  done < <(grep -aE '^0\.3\.9\.[0-9]+ 可发 = [0-9a-f]{40}' "$P")
  if [[ -z "$best" ]]; then sleep 30; continue; fi
  # 同一个版本号写过几行时取最后一行
  sha="$(grep -aE "^0\.3\.9\.$bestn 可发 = [0-9a-f]{40}" "$P" | tail -1 | grep -oE '[0-9a-f]{40}' | head -1)"
  ok=0
  for try in 1 2 3; do
    wait_reach || break
    echo "$(now) relloop：看到 0.3.9.$bestn 可发 = ${sha}，开发（第 $try 次）" >> "$OUT"
    bash ~/.cache/rel-one.sh "0.3.9.$bestn" "$sha" "$PREV" "$PREVVER" "$((LAST + 1))"
    if grep -aq "^CHAIN_DONE 0.3.9.$bestn " "$OUT"; then ok=1; break; fi
    reach && break   # 连得上还失败：是真失败，不重试
    echo "$(now) relloop：0.3.9.$bestn 发到一半连不上 daheng，等恢复后重发" >> "$OUT"
  done
  SKIP="$bestn"
  if [[ $ok = 1 ]]; then
    LAST="$bestn"; PREV="$sha"; PREVVER="0.3.9.$bestn"
  else
    echo "$(now) relloop：0.3.9.$bestn 没发成，等合并员写更新的一版" >> "$OUT"
    echo "$(now) 【主会话·自动】0.3.9.$bestn 没发成（见 ~/.cache/rel-chain.out），发版守候继续等下一行「可发」；合并员请查原因，修好后用下一个版本号写可发。" >> "$P"
  fi
done
echo "$(now) relloop：收到停止标记，退出" >> "$OUT"
