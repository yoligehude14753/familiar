#!/usr/bin/env bash
# 用途：在临时目录验证桌面部署配置与安装器 dry-run，不启动 Core、不调用 launchctl。
# 用法：bash macos/scripts/test_desktop_deploy.sh
# 依赖：Python 3.12+ pytest/uv（项目已锁定）、Swift compiler。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/pam-desktop-deploy.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
PYTHONPATH="$ROOT/core/src:$ROOT/diary/src" uv run --directory "$ROOT/core" --frozen pytest -q tests/test_deploy_config.py
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [[ -f "$STALE" && -f "$CLT/usr/include/swift/bridging.modulemap" ]]; then
  : > "$TMP/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$TMP/empty.modulemap" > "$TMP/vfs.yaml"
  ARGS+=(-vfsoverlay "$TMP/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$TMP/vfs.yaml")
fi
swiftc -parse-as-library -swift-version 5 "${ARGS[@]}" \
  "$ROOT/macos/Sources/PamMac/DesktopCore.swift" "$ROOT/macos/scripts/test_desktop_core.swift" \
  -o "$TMP/test-desktop-core"
"$TMP/test-desktop-core"
# 不带 PAM_STANDALONE=1：HA 本地核 mac-local 已移除，installer 停止
if PAM_CORE_RUNTIME="$TMP/Core" PAM_LOCAL_HOME="$TMP/data" bash "$ROOT/core/scripts/deploy_mac_local.sh" --user-home "$TMP" > "$TMP/install-plan.json" 2> "$TMP/install-plan.err"; then
  echo "FAIL 不带 PAM_STANDALONE=1 也装了 mac-local" >&2; exit 1
fi
grep -q "HA 本地核" "$TMP/install-plan.err"
# 情况 D 独立本机核（mac-solo）：dry-run 用 solo 的 label / 数据目录
PAM_STANDALONE=1 PAM_CORE_RUNTIME="$TMP/Core" PAM_LOCAL_HOME="$TMP/solo" bash "$ROOT/core/scripts/deploy_mac_local.sh" --user-home "$TMP" > "$TMP/solo-plan.json"
python3 -I - "$TMP/solo-plan.json" <<'PY'
import json, sys
from pathlib import Path
plan = json.loads(Path(sys.argv[1]).read_text())
assert plan["label"] == "uk.yoliyoli.pam-solo" and plan["standalone"] and not plan["apply"]
assert plan["data_home"].endswith("/solo") and plan["legacy_data_preserved"].endswith("/.pam")
PY
