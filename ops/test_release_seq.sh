#!/usr/bin/env bash
# 干什么：ops/release_seq.sh 自测（三段号行为不变，四段号 commit / next 可用，VERSION 为四段（0.4.0.1）走通）。只用临时计数器和临时 VERSION，不碰真计数器。
# 怎么跑：bash ops/test_release_seq.sh（全过 exit 0）
set -uo pipefail
SEQ_SH="$(cd "$(dirname "$0")" && pwd)/release_seq.sh"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
export PAM_RELEASE_SEQ="$tmp/seq" PAM_VERSION_FILE="$tmp/VERSION"
fail=0
check() {  # check <说明> <期望> <实际>
  if [[ "$2" == "$3" ]]; then echo "ok   $1"; else echo "FAIL $1：期望 [$2] 实际 [$3]"; fail=1; fi
}
seq_is() { if [[ -n "$1" ]]; then printf '%s\n' "$1" > "$PAM_RELEASE_SEQ"; else rm -f "$PAM_RELEASE_SEQ"; fi; }

echo 0.3.0 > "$PAM_VERSION_FILE"
seq_is "";        check "无计数器 → VERSION 补丁 +1" 0.3.1 "$(bash "$SEQ_SH" next)"
seq_is 0.3.9;     check "三段计数器接着加" 0.3.10 "$(bash "$SEQ_SH" next)"
seq_is 0.2.7;     check "三段计数器主.次不同 → 从 VERSION 起" 0.3.1 "$(bash "$SEQ_SH" next)"
seq_is 0.3.9.1;   check "四段计数器末位 +1" 0.3.9.2 "$(bash "$SEQ_SH" next)"
seq_is 0.3.9.9;   check "四段计数器末位进位不进补丁" 0.3.9.10 "$(bash "$SEQ_SH" next)"
seq_is 0.2.9.1;   check "四段计数器主.次不同 → 从 VERSION 起" 0.3.1 "$(bash "$SEQ_SH" next)"
echo 0.3.12 > "$PAM_VERSION_FILE"
seq_is 0.3.9.1;   check "四段计数器补丁低于 VERSION → 从 VERSION 起" 0.3.13 "$(bash "$SEQ_SH" next)"
echo 0.3.0 > "$PAM_VERSION_FILE"

# VERSION 四段 = 本线要发的修复版就是它（0.4.0 发出去后第一个修复版 0.4.0.1）
echo 0.4.0.1 > "$PAM_VERSION_FILE"
seq_is "";        check "VERSION 四段、无计数器 → VERSION 自己" 0.4.0.1 "$(bash "$SEQ_SH" next)"
seq_is 0.4.0;     check "VERSION 四段、计数器是三段 0.4.0 → VERSION 自己" 0.4.0.1 "$(bash "$SEQ_SH" next)"
seq_is 0.4.0.1;   check "VERSION 四段、计数器已发到它 → 末位 +1" 0.4.0.2 "$(bash "$SEQ_SH" next)"
seq_is 0.4.0.9;   check "VERSION 四段、计数器 .9 → .10（数值进位不按字符串）" 0.4.0.10 "$(bash "$SEQ_SH" next)"
seq_is 0.3.9.85;  check "VERSION 四段、计数器在别的发版线 → VERSION 自己" 0.4.0.1 "$(bash "$SEQ_SH" next)"
for bad in 0.4.0.0 0.4.0.1.2 v0.4.0.1 0.4; do
  echo "$bad" > "$PAM_VERSION_FILE"; seq_is ""; bash "$SEQ_SH" next 2>/dev/null; check "VERSION=[$bad] next 拒绝" 2 "$?"
done
echo 0.3.0 > "$PAM_VERSION_FILE"

seq_is 0.3.9
bash "$SEQ_SH" commit 0.3.9.1; check "commit 四段 exit 0" 0 "$?"
check "commit 四段写进计数器" 0.3.9.1 "$(cat "$PAM_RELEASE_SEQ")"
check "四段 commit 后 next" 0.3.9.2 "$(bash "$SEQ_SH" next)"
bash "$SEQ_SH" commit 0.3.10; check "commit 三段 exit 0" 0 "$?"
check "commit 三段写进计数器" 0.3.10 "$(cat "$PAM_RELEASE_SEQ")"
check "三段 commit 后 next" 0.3.11 "$(bash "$SEQ_SH" next)"

for bad in 0.3 0.3.9.1.2 v0.3.9 0.3.9-rc1 ""; do
  bash "$SEQ_SH" commit "$bad" 2>/dev/null; check "commit 拒绝 [$bad]" 2 "$?"
done
check "拒绝后计数器不变" 0.3.10 "$(cat "$PAM_RELEASE_SEQ")"

[[ $fail == 0 ]] && echo "全部通过" || echo "有失败"
exit $fail
