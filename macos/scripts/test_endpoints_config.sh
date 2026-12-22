#!/bin/bash
# 校验官方站点 / 中继 / 登记口令的默认内容来自构建配置文件：package_core.sh 把它生成成包里的 core/familiar.env（配置表 docs/config-table.md），
# Info.plist 里不再有地址键、run-core 不再往 config.toml 写中继，不编译或启动 App。
# 跑法：bash macos/scripts/test_endpoints_config.sh；需要 python3、rsync。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=$(mktemp -d "${TMPDIR:-/tmp}/pam-test-endpoints.XXXXXX")
trap 'rm -rf "$OUT"' EXIT
printf '#!/bin/sh\nexit 0\n' > "$OUT/uv"; chmod +x "$OUT/uv"
export PAM_UV_BIN="$OUT/uv"
pack() { rm -rf "$OUT/app"; mkdir -p "$OUT/app"; scripts/package_core.sh "$OUT/app/Core" >/dev/null; }
active() { grep -E "^$1=" "$OUT/app/Core/core/familiar.env" | head -1 | cut -d= -f2-; }
fail() { echo "FAIL $*"; exit 1; }

# 1. 没有构建配置文件：全是注释的默认内容，没有任何生效的地址和口令
FAMILIAR_ENV_FILE="$OUT/none.env" HOME="$OUT/nohome" pack
[[ -z "$(grep -vE '^\s*(#|$)' "$OUT/app/Core/core/familiar.env")" ]] || fail "没有构建配置文件时 familiar.env 里出现了生效的行"
grep -q '^# PAM_RELAY_URL=https://relay.yoliyoli.uk$' "$OUT/app/Core/core/familiar.env" || fail "默认值没有写成注释"
echo 'ok   没有构建配置文件 = 全是注释的默认内容（不带任何口令）'

# 2. 构建配置文件写了的变量取消注释
printf 'PAM_SITE_URL=https://site.example\nPAM_RELAY_URL=https://relay.example.com\nPAM_RELAY_JOIN_TOKEN=my-key_1.2\n' > "$OUT/b.env"
FAMILIAR_ENV_FILE="$OUT/b.env" pack
[[ "$(active PAM_SITE_URL)" == https://site.example && "$(active PAM_RELAY_URL)" == https://relay.example.com && "$(active PAM_RELAY_JOIN_TOKEN)" == my-key_1.2 ]] || fail "构建配置文件的值没进 familiar.env"
[[ "$(stat -f '%Lp' "$OUT/app/Core/core/familiar.env" 2>/dev/null || stat -c '%a' "$OUT/app/Core/core/familiar.env")" == 600 ]] || fail "familiar.env 权限不是 600"
echo 'ok   站点 / 中继 / 登记口令按构建配置文件写进包里的 familiar.env（600）'

# 3. 不合格的值：打包失败，不悄悄改用默认，也不留半成品配置
for bad in 'PAM_RELAY_URL=http://relay.example.com' 'PAM_RELAY_URL=https://user:pass@relay.example.com' 'PAM_RELAY_URL=https://relay.example.com/x' 'PAM_SITE_URL=relay.example.com' 'PAM_RELAY_JOIN_TOKEN=a b' 'NOT_IN_TABLE=1'; do
  printf '%s\n' "$bad" > "$OUT/bad.env"
  if FAMILIAR_ENV_FILE="$OUT/bad.env" pack 2>/dev/null; then fail "接受了不合格的构建配置：$bad"; fi
done
echo 'ok   不合格的值 / 不在配置表里的变量被拒'

# 4. 旧路径都没了
[[ ! -e "$OUT/app/Core/relay-suggest" && ! -e "$OUT/app/Core/relay-join-token" ]] || fail "还在写 relay-suggest / relay-join-token"
if grep -q 'relay-suggest\|relay-join-token' scripts/run_core.sh; then fail "run-core 还在往 config.toml 写中继"; fi
if grep -q 'PamSiteURL\|PamRelayURL\|PamRelayJoinToken' Resources/Info.plist scripts/build_app.sh Sources/PamMac/*.swift; then fail "Info.plist / build_app.sh / 源码里还有地址键"; fi
echo 'ok   Info.plist / build_app.sh / run-core 不再有地址与口令的另一层'

# （仓库里没有写死的登记口令：由 core/tests/test_endpoint_guard.py 全仓扫描）
echo 'ALL PASS'
