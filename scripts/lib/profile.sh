#!/usr/bin/env bash
# 构建脚本共用：编译配置档并取字段（档的说明见 profiles/schema.md）。
# 用法：source scripts/lib/profile.sh 之后——
#   familiar_profile_compile <档>       编译（profiles/compile.py），导出 FAMILIAR_PROFILE / FAMILIAR_PROFILE_JSON；失败返回非 0
#   familiar_profile_get <点分路径>     打印字段，如 mac.zh.bundle_id、network.bootstrap；布尔打印 true / false；路径不存在返回 1
# 官方档与 internal 的 @inject 值从 FAMILIAR_OVERLAY_DIR 指向的覆盖层或 FAMILIAR_INJECT_<键名> 环境变量取，缺了编译失败。
# 缺字段 / 缺平台一律返回 1（不返回空串）：调用方用 `|| exit 2` 停下，不许拿空值拼路径或标识——空值会拼出 /Applications/.app 这种「看着成功」的错身份。
_FAMILIAR_PROFILE_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

familiar_profile_compile() {
  python3 "${_FAMILIAR_PROFILE_REPO}/profiles/compile.py" --profile "$1" --quiet || return 1
  export FAMILIAR_PROFILE="$1" FAMILIAR_PROFILE_JSON="${_FAMILIAR_PROFILE_REPO}/profiles/out/$1.json"
}

familiar_profile_get() {
  python3 -I - "${FAMILIAR_PROFILE_JSON:?先调用 familiar_profile_compile}" "$1" <<'PY'
import json, sys
cur = json.load(open(sys.argv[1], encoding='utf-8'))
for part in sys.argv[2].split('.'):
    if not isinstance(cur, dict) or part not in cur:
        sys.exit(f"档里没有 {sys.argv[2]}（在 {part} 处断开；档 {json.load(open(sys.argv[1]))['id']}）")
    cur = cur[part]
print(('true' if cur else 'false') if isinstance(cur, bool) else cur)
PY
}
