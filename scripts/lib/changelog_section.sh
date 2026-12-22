#!/usr/bin/env bash
# 干什么：从 CHANGELOG.md 里取出某个版本那一节的正文（release.yml 建草稿 Release 的说明用它）。
# 用法：scripts/lib/changelog_section.sh <版本，不带 v> [CHANGELOG.md 路径]；找不到那一节输出为空。
# 为什么单独成脚本：标题按整段精确匹配（`## [0.4.0]` 或 `## 0.4.0`，后面只能是 ] 、空格或行尾），
#   原来内联的 awk 用前缀正则，取 0.4.0 会把 `## [0.4.0.1]` 当成自己，修复版排在上面时说明取成了 0.4.0.1 的。
set -euo pipefail
v="${1:?用法：$0 <版本> [CHANGELOG.md]}"
awk -v v="$v" '
  function head(s,   t) {
    if (s !~ /^## /) return 0
    t = substr(s, 4); sub(/^\[/, "", t)
    return substr(t, 1, length(v)) == v && substr(t, length(v) + 1, 1) ~ /^(\]| |$)/
  }
  /^## / { if (f) exit; if (head($0)) { f = 1; next } }
  f
' "${2:-CHANGELOG.md}"
