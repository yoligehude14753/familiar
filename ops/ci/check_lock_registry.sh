#!/usr/bin/env bash
# 锁文件只许解析到公共源：package-lock.json 的 resolved 只能是 registry.npmjs.org，uv.lock 的 registry 只能是 pypi.org/simple。
# 本机用 npmmirror / 清华源装过一次就会把镜像地址写进锁文件，别的机器和 CI 跟着走镜像；镜像只该用环境变量（PAM_UV_INDEX、npm_config_registry）给。
# 用法：bash ops/ci/check_lock_registry.sh [锁文件…]（默认仓库里全部 package-lock.json / uv.lock）；web.yml、core.yml、ops/verify_build.sh 调。
# 出处：nanoMuse .github/workflows/ci.yml「Lock files resolve against the public registry only」（GPL-3.0-or-later，commit f86708a），加了 uv.lock
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
files=("$@")
[ ${#files[@]} -gt 0 ] || files=("$ROOT"/web/package-lock.json "$ROOT"/core/uv.lock "$ROOT"/diary/uv.lock "$ROOT"/e2e/uv.lock)
bad=""; n=0
for f in "${files[@]}"; do
  [ -f "$f" ] || continue
  n=$((n + 1))
  case "$f" in
    *package-lock.json) hits=$(grep -noE '"resolved": "https?://[^/"]+' "$f" | grep -v '"https://registry.npmjs.org' || true) ;;
    *uv.lock) hits=$(grep -noE 'registry = "[^"]+"' "$f" | grep -v 'registry = "https://pypi.org/simple"' || true) ;;
    *) hits="" ;;
  esac
  [ -z "$hits" ] || bad+="${f#"$ROOT"/}:"$'\n'"$(printf '%s\n' "$hits" | head -5)"$'\n'
done
if [ -n "$bad" ]; then
  printf '锁文件里有公共源以外的地址（多半是本机镜像漏进来了），对着公共源重新生成：\n%s' "$bad" >&2
  exit 1
fi
echo "锁文件只用公共源：${n} 个"
