#!/usr/bin/env bash
# 云端浏览器依赖四项自检：Xvfb / x11vnc / websockify / Chromium
# 用法：cd core && scripts/browser_probe.sh
# 返回：0=四项全绿，1=有缺项
set -euo pipefail

CORE_DIR="${CORE_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
STATUS=0
GREEN='\033[0;32m'
RED='\033[0;31m'
NC='\033[0m'

echo "=== 云端浏览器依赖检查 ==="

# 1. Xvfb
if command -v Xvfb >/dev/null 2>&1; then
  echo -e "${GREEN}✓${NC} Xvfb: $(command -v Xvfb)"
else
  echo -e "${RED}✗${NC} Xvfb: 未安装（需要 apt install xvfb）"
  STATUS=1
fi

# 2. x11vnc
if command -v x11vnc >/dev/null 2>&1; then
  echo -e "${GREEN}✓${NC} x11vnc: $(command -v x11vnc)"
else
  echo -e "${RED}✗${NC} x11vnc: 未安装（需要 apt install x11vnc）"
  STATUS=1
fi

# 3. websockify
if command -v websockify >/dev/null 2>&1; then
  echo -e "${GREEN}✓${NC} websockify: $(command -v websockify)"
else
  echo -e "${RED}✗${NC} websockify: 未安装（需要 apt install websockify 或 uv pip install websockify）"
  STATUS=1
fi

# 4. Chromium (Playwright)
cd "$CORE_DIR"
if uv run python -c 'from playwright.sync_api import sync_playwright; sync_playwright().start().chromium.executable_path' >/dev/null 2>&1; then
  CHROMIUM_PATH=$(uv run python -c 'from playwright.sync_api import sync_playwright; print(sync_playwright().start().chromium.executable_path)')
  echo -e "${GREEN}✓${NC} Chromium: $CHROMIUM_PATH"
else
  echo -e "${RED}✗${NC} Chromium: Playwright 浏览器未安装（需要 uv run playwright install chromium）"
  STATUS=1
fi

echo ""
if [ $STATUS -eq 0 ]; then
  echo -e "${GREEN}=== 全部依赖就绪 ===${NC}"
else
  echo -e "${RED}=== 有依赖缺失，请运行 sudo -E scripts/install_browser_linux.sh ===${NC}"
fi

exit $STATUS
