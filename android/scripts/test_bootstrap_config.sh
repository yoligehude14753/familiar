#!/bin/bash
# 校验首次连接种子来自构建配置（同 macos/scripts/test_bootstrap_config.sh），只跑 gradle 配置阶段，不编译。
# 跑法：bash android/scripts/test_bootstrap_config.sh [--static]；需要 JDK 17、python3。--static 只做不起 gradle 的源码检查（机器负载高时用）。
set -euo pipefail
cd "$(dirname "$0")/.."
export JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@17}"
seed() { ./gradlew -q --console=plain :app:printBootstrapUrls "$@" | sed -n 's/^PAM_BOOTSTRAP_URLS=//p'; }
check() {
  [[ "$1" == "$2" ]] || { echo "FAIL 期望「$2」，实际「$1」"; exit 1; }
}

python3 -I - <<'PY'
from pathlib import Path
props = dict(l.split('=', 1) for l in Path('gradle.properties').read_text().splitlines() if '=' in l and not l.startswith('#'))
assert props.get('pamBootstrap', '').strip() == '', props.get('pamBootstrap')
PY
echo 'ok   gradle.properties 不含固定服务器'
# 源码里不认具体服务器：旧出厂入口（已退休的 edge1 主机，写成点分 IP 也是为了它不再以 URL 形出现在仓库里）和家里局域网地址都不能出现在 App 代码与资源里
if grep -rEn '146\.235\.203\.240|10\.10\.11\.198|100\.87\.251\.9|100\.118\.107\.41' app/src/main app/src/global 2>/dev/null; then
  echo 'FAIL App 源码里还有固定服务器地址'; exit 1
fi
echo 'ok   App 源码不含旧出厂入口'
grep -q 'buildConfigField("String", "BOOTSTRAP_URLS", "\\"$pamBootstrap\\"")' app/build.gradle.kts \
  || { echo 'FAIL BOOTSTRAP_URLS 不是取构建注入的 pamBootstrap'; exit 1; }
grep -q 'providers.environmentVariable("PAM_BOOTSTRAP")' app/build.gradle.kts || { echo 'FAIL 没读 PAM_BOOTSTRAP'; exit 1; }
grep -q 'pamProfile == "open"' app/build.gradle.kts || { echo 'FAIL open 档没有强制出厂入口为空'; exit 1; }
echo 'ok   构建配置读 PAM_BOOTSTRAP，公开包（-PpamPublic=true 或 open 档）强制为空'
[[ "${1:-}" == --static ]] && { echo 'ALL PASS (static)'; exit 0; }
check "$(unset PAM_BOOTSTRAP; seed)" ''
echo 'ok   缺少部署配置不回退旧服务器'
check "$(PAM_BOOTSTRAP='http://100.118.107.41:18810/, https://familiar.yoliyoli.uk https://familiar.203-0-113-7.sslip.io:8443,http://100.118.107.41:18810' seed)" \
  'http://100.118.107.41:18810,https://familiar.yoliyoli.uk,https://familiar.203-0-113-7.sslip.io:8443'
echo 'ok   环境变量注入按顺序去重'
check "$(PAM_BOOTSTRAP='http://10.0.2.2:18810' seed -PpamBootstrap=https://example.test)" 'http://10.0.2.2:18810'
echo 'ok   PAM_BOOTSTRAP 优先于 -PpamBootstrap'
check "$(PAM_BOOTSTRAP='http://100.118.107.41:18810,https://familiar.yoliyoli.uk' seed -PpamPublic=true)" ''
echo 'ok   公开包即使有部署配置仍无默认服务器'
for invalid in 'file:///tmp/core' 'https://user:pass@example.test' 'https://example.test/?token=value' 'https://example.test/#token'; do
  if PAM_BOOTSTRAP="$invalid" seed >/dev/null 2>&1; then
    echo "FAIL 接受了无效或携带凭据的构建入口：$invalid"; exit 1
  fi
done
echo 'ok   无效入口构建失败'
echo 'ALL PASS'
