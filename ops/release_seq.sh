#!/usr/bin/env bash
# 干什么：算发版显示用的版本号，不改 VERSION、不推 main。版本号格式、大小比较、next 规则的唯一权威是 ops/lib/variant_version.py（x.y.z[.n]，n 是修复版序号），本脚本只管计数器文件的读写。
# 怎么跑：ops/release_seq.sh next → 打印本次要用的版本号（只读）；部署成功写完 STAMP 后 ops/release_seq.sh commit <版本号> → 记进计数器。失败的那一轮不 commit，不占号。
# 规则：VERSION 三段（0.3.0）= 该线已发出，next 给补丁 +1；VERSION 四段（0.4.0.1）= 本线要发的修复版就是它，next 给它自己，计数器已发到它或更高则末位 +1（0.4.0.1 → 0.4.0.2）。
# 需要：PAM_RELEASE_SEQ 指向计数器文件（默认 ~/Documents/pam-muse-ref/status/.release_seq，内容是上一个发出去的版本号，如 0.3.2）；PAM_VERSION_FILE 默认本仓库 VERSION。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SEQ="${PAM_RELEASE_SEQ:-$HOME/Documents/pam-muse-ref/status/.release_seq}"
VFILE="${PAM_VERSION_FILE:-$HERE/../VERSION}"
VV="$HERE/lib/variant_version.py"

case "${1:-}" in
  next) python3 -I "$VV" --next "$VFILE" "$SEQ" ;;
  commit)
    python3 -I "$VV" --check "${2:-}" 2>/dev/null || { echo "用法：$0 commit x.y.z | x.y.z.n（不带 v 前缀 / 后缀）" >&2; exit 2; }
    mkdir -p "$(dirname "$SEQ")"
    printf '%s\n' "$2" > "$SEQ.tmp" && mv "$SEQ.tmp" "$SEQ"
    ;;
  *) echo "用法：$0 next | commit x.y.z | x.y.z.n" >&2; exit 2 ;;
esac
