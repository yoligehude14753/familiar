#!/bin/bash
# 守候：合并员写出比 MIN 新的「0.3.9.<N> 可发 = <sha>」后自动发那一版（取最新的一行）。
# 用法：rel-wait.sh <最小版本号尾数，如 25> <上一版 SHA> <上一版版本号>
export LC_ALL=C
MIN="$1"; PREV="$2"; PREVVER="$3"
P=~/Documents/pam-muse-ref/status/batch-release/progress-0.3.9.3.txt
OUT=~/.cache/rel-chain.out
now() { date '+%F %T'; }
echo "$(now) relwait：等 0.3.9.$MIN 及以后可发" >> "$OUT"
for i in $(seq 1 180); do
  best=""; bestn=0
  while read -r line; do
    n="$(echo "$line" | grep -oE '^0\.3\.9\.[0-9]+' | awk -F. '{print $4}')"
    [[ -n "$n" && "$n" -ge "$MIN" && "$n" -gt "$bestn" ]] && { bestn=$n; best="$line"; }
  done < <(grep -aE '^0\.3\.9\.[0-9]+ 可发 = [0-9a-f]{40}' "$P")
  if [[ -n "$best" ]]; then
    sha="$(echo "$best" | grep -oE '[0-9a-f]{40}' | head -1)"
    echo "$(now) relwait：看到 0.3.9.$bestn 可发 = ${sha}，开发" >> "$OUT"
    exec bash ~/.cache/rel-one.sh "0.3.9.$bestn" "$sha" "$PREV" "$PREVVER" "$MIN"
  fi
  sleep 30
done
echo "$(now) relwait：等了 90 分钟没等到，退出" >> "$OUT"
