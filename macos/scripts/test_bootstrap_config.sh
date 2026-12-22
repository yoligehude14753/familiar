#!/bin/bash
# 校验首次连接种子来自构建配置，不编译或启动 App。
# 跑法：bash macos/scripts/test_bootstrap_config.sh；需要 python3。
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/build_app.sh
OUT=$(mktemp -d "${TMPDIR:-/tmp}/pam-test-bootstrap.XXXXXX")
trap 'rm -rf "$OUT"' EXIT
cp Resources/Info.plist "$OUT/Info.plist"
check() {
  python3 -I - "$OUT/Info.plist" "$1" <<'PY'
import json, plistlib, sys
with open(sys.argv[1], 'rb') as stream:
    actual = plistlib.load(stream)['PamBootstrap']
assert actual == json.loads(sys.argv[2]), actual
PY
}
check '[]'
echo 'ok   源plist不含固定服务器'
PAM_BOOTSTRAP= configure_bootstrap "$OUT/Info.plist" 0
check '[]'
echo 'ok   缺少部署配置不回退旧服务器'
PAM_BOOTSTRAP='http://100.118.107.41:18810/, https://familiar.yoliyoli.uk https://familiar.203-0-113-7.sslip.io:8443,http://100.118.107.41:18810' configure_bootstrap "$OUT/Info.plist" 0
check '["http://100.118.107.41:18810","https://familiar.yoliyoli.uk","https://familiar.203-0-113-7.sslip.io:8443"]'
echo 'ok   已选daheng与公网入口按顺序注入并去重'
PAM_BOOTSTRAP='http://100.118.107.41:18810,https://familiar.yoliyoli.uk' configure_bootstrap "$OUT/Info.plist" 1
check '[]'
echo 'ok   公开包即使有部署配置仍无默认服务器'
for invalid in 'file:///tmp/core' 'https://user:pass@example.test' 'https://example.test/?token=value' 'https://example.test/#token'; do
  if PAM_BOOTSTRAP="$invalid" configure_bootstrap "$OUT/Info.plist" 0 2>/dev/null; then
    echo 'FAIL 接受了无效或携带凭据的构建入口'; exit 1
  fi
done
check '[]'
echo 'ok   无效入口拒绝且不覆盖已有配置'
python3 -I - <<'PY'
from pathlib import Path
source = Path('scripts/build_app.sh').read_text()
assert 'configure_bootstrap "$PLIST" "$PUBLIC"' in source
assert '10.10.11.198' not in source and '100.87.251.9' not in source
PY
echo 'ALL PASS'
