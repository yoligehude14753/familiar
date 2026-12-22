#!/bin/bash
# 干什么：检查 origin/main 的 core/src/pam/entry/gateway.py 有没有重复注册的 HTTP 路由（aiohttp 重复路由启动即报错）。有重复就打印并返回 1。
# 怎么跑：bash ~/Documents/pam-muse-ref/tools/check_dup_routes.sh [git 目录，默认 ~/Documents/pam-wt-release]
D="${1:-$HOME/Documents/pam-wt-release}"
dups=$(grep -rhoE 'add_(get|post|put|delete|route)\("[^"]+"' "$D/core/src/pam" --exclude-dir=accountsvc | sort | uniq -d)
[ -z "$dups" ] && { echo "OK no duplicate routes"; exit 0; }
echo "DUPLICATE ROUTES:"; echo "$dups"; exit 1
