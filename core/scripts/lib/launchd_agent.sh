#!/usr/bin/env bash
# 用途：写 launchd 登录项（plist）的唯一 bash 原语：写之前校验路径、原子写、只动自家 label。（FIX-MAC-AGENT）
#   本机核（uk.yoliyoli.pam-solo）的 plist 真源是 macos/scripts/install_core.py（service_plist + write_plist_atomic）；
#   引擎（uk.yoliyoli.pam-engine）走这里。这两处之外不许再手写 plist —— macos/scripts/test_launch_agent_heal.sh
#   里有静态断言（多出第三个手写 plist 的地方就红）。
# 为什么非要校验：plist 里任何一个路径不存在，launchd 在 **spawn 阶段** 就失败（WorkingDirectory 不在直接
#   EX_CONFIG(78)，程序不在就一遍遍起不来），连脚本都跑不到；配上 KeepAlive 就是每 ThrottleInterval 一次、
#   永不停止的重试（用户机上那条指着已删除 .app 的 plist 跑了 2276 轮，看起来像「Familiar 反复要钥匙串」）。
# 用法：source 本文件，然后
#   launchd_write_plist <plist 路径> <label> <正文> [必须存在的路径...]
#     return 0 = 写好了（临时文件 → plutil -lint → rename，launchd 读不到半个文件）
#     return 1 = 有路径不存在：不写；原来的自家 plist 先 bootout、再挪成 <名字>.dead-<时间戳>（不删，留证据）
#     return 2 = 正文不是合法 plist（plutil -lint 没过）：原文件不动
# 依赖：bash、plutil、launchctl。测试用 PAM_PLUTIL / PAM_LAUNCHCTL 换成桩，不碰真的 launchd 和 ~/Library。

# 只读：这份 plist 的 Label（XML；读不出来就是空串）。
# 先把换行压成空格：手写的 plist 里 <key>Label</key> 与 <string> 可能同一行也可能分两行，两种都要认。
launchd_plist_label() {
  local plist="$1"
  [[ -f "$plist" ]] || return 0
  tr '\n' ' ' < "$plist" 2>/dev/null \
    | sed -n 's:.*<key>Label</key>[[:space:]]*<string>\([^<]*\)</string>.*:\1:p' | head -1
}

# 这份 plist 是不是我们（同一个 label）写的：只动自家，别人的一条都不许碰
launchd_own() {  # <plist> <label>
  [[ -f "$1" ]] || return 1
  [[ "$(launchd_plist_label "$1")" == "$2" ]]
}

# 拔掉一份指向死路径的自家登记：bootout（停掉重试）→ 文件挪成 .dead-<时间戳>（不删，留证据、能回滚）
launchd_drop_own() {  # <plist> <label>
  local plist="$1" label="$2" aside
  launchd_own "$plist" "$label" || return 0
  "${PAM_LAUNCHCTL:-/bin/launchctl}" bootout "gui/$(id -u)/$label" >/dev/null 2>&1 || true
  aside="$plist.dead-$(date '+%Y%m%d-%H%M%S')"
  rm -f "$aside"
  mv "$plist" "$aside" 2>/dev/null || rm -f "$plist"
}

launchd_write_plist() {  # <plist> <label> <正文> [必须存在的路径...]
  local plist="$1" label="$2" body="$3"; shift 3
  local plutil="${PAM_PLUTIL:-/usr/bin/plutil}" tmp="" p missing=""
  for p in "$@"; do [[ -e "$p" ]] || missing="${missing}${missing:+、}$p"; done
  if [[ -n "$missing" ]]; then
    # 路径不在：这份 plist 写下去就是一台永远起不来的机器。先把自家旧的拔掉，再报错
    launchd_drop_own "$plist" "$label"
    printf '不写 %s：这些路径不存在（launchd 会一直起不来）：%s\n' "$plist" "$missing" >&2
    return 1
  fi
  mkdir -p "$(dirname "$plist")" || return 2
  tmp="$plist.$$.tmp"
  printf '%s' "$body" > "$tmp" || { rm -f "$tmp"; return 2; }
  if ! "$plutil" -lint "$tmp" >/dev/null 2>&1; then
    rm -f "$tmp"
    printf '不写 %s：plist 校验没过（%s -lint）\n' "$plist" "$plutil" >&2
    return 2
  fi
  chmod 644 "$tmp" 2>/dev/null || true
  # rename 是原子的：launchd 随时可能读这个文件，绝不会读到半个
  mv -f "$tmp" "$plist" || { rm -f "$tmp"; return 2; }
  return 0
}
