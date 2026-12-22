#!/usr/bin/env bash
# 品牌名门禁的旧入口：实现已换成 ops/ci/check_brand.py（fail-closed、扫文件名/二进制/变体写法），这里只转发，参数原样透传（--list / --count 仍可用）。
exec python3 "$(dirname "$0")/check_brand.py" "$@"
