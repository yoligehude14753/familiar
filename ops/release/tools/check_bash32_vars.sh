#!/bin/bash
# 干什么：扫 shell 脚本里 `$VAR` 后面紧跟非 ASCII 字符（如 `$X` 后直接接全角括号）的写法。macOS 自带 bash 3.2 在 UTF-8 locale 下会把多字节字符并进变量名，set -u 时报 unbound variable（11-06 16:20 发版崩在这）。改成 `${VAR}（` 即可。
# 只查具名变量（$VAR）。位置参数 $1 后跟非 ASCII 是安全的（bash 3.2 只把具名变量名和后续多字节并起来，$1 不受影响），注释行里的 $VAR 也不会执行，两种都不算问题。
# 怎么跑：bash ~/Documents/pam-muse-ref/tools/check_bash32_vars.sh [目录或文件 ...]；默认扫本脚本所在的 tools/（含子目录，跳过 *.bak*）。有命中打印「文件:行:内容」并退出 1，没有退出 0。
# 需要：rg（带 PCRE2）。merge_gate.sh 预检（只扫本分支改动的 .sh）和 release_now.sh 预检调用它。
set -euo pipefail

TARGETS=("$@")
[[ ${#TARGETS[@]} -gt 0 ]] || TARGETS=("$(cd "$(dirname "$0")" && pwd)")
# 具名变量 + 紧跟非 ASCII；行首是 #（注释）不算
PATTERN='^(?!\s*#).*\$([A-Za-z_][A-Za-z0-9_]*)[^\x00-\x7F]'

set +e
hits=$(rg -n --pcre2 -g '*.sh' -g '!*.bak*' -g '!.bak-bash32/**' "$PATTERN" "${TARGETS[@]}")
rc=$?
set -e
[[ $rc -le 1 ]] || { echo "check_bash32_vars: rg 出错（退出码 ${rc}）" >&2; exit 2; }
if [[ -n "$hits" ]]; then
  echo "$hits"
  echo "check_bash32_vars: 以上 \$VAR 紧跟非 ASCII 字符，bash 3.2 会报 unbound variable，改成 \${VAR}" >&2
  exit 1
fi
