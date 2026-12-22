#!/bin/bash
# 会话回推回归（WebView.swift）：页面加载完成时必须主动回推会话，不能只等页面发 ready。
# 背景：4cb13069 之前的前端（正式包 449409 内置的就是）在原生已注入会话时不发 ready，
# 800 ms 等不到 setSession 就当没有令牌去自动登录，公网入口 401 就弹出 6 位确认码，每次重载都重来一遍。
# 跑法：bash macos/scripts/test_session_push.sh。只读源码，不编译、不联网、不碰钥匙串。
set -euo pipefail
cd "$(dirname "$0")/.."
SRC=Sources/PamMac/WebView.swift
fails=0
fail() { fails=$((fails + 1)); echo "FAIL $*"; }

# didFinish 里，pageNav 完成的分支必须回推会话，且不依赖 ready 消息
seg=$(awk '/func webView\(_ webView: WKWebView, didFinish/,/^        \}/' "$SRC")
[ -n "$seg" ] || fail "找不到 didFinish"
printf '%s\n' "$seg" | grep -q 'navigation === pageNav' || fail "didFinish 不再区分 pageNav"
# pageNav 分支内（fallbackNav 分支之前）要有强制回推
page_branch=$(printf '%s\n' "$seg" | awk '/navigation === pageNav/,/fallbackNav/')
printf '%s\n' "$page_branch" | grep -q 'pushNative(force: true)' || fail "页面加载完成没有强制回推会话（pushNative(force: true)）"

# ready 分支仍要回推（新版前端路径不能丢）
ready=$(awk '/case "ready":/{f=1} f{print} /case "session.save":/{exit}' "$SRC")
printf '%s\n' "$ready" | grep -q 'pushNative(force: true)' || fail "ready 分支不再回推会话"

# 回推必须按 sessionVersion 去重，否则每次重载都推同一份会把页面的 setSession 打成死循环
printf '%s\n' "$(awk '/func pushNative/,/^        \}/' "$SRC")" | grep -q 'sessionVersion' || fail "pushNative 不再按 sessionVersion 去重"

[ "$fails" = 0 ] && echo "ok   session push（didFinish 强制回推 + ready 回推 + 去重）" || { echo "$fails 处失败"; exit 1; }
