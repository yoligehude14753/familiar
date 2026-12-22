# 干什么：在服务器上用 pam-core 服务同款环境复现一次云浏览器启动（Xvfb + x11vnc + websockify + 有头 Chromium），再起一次无头 Chromium（产物缩略图、导出 PDF 用），打印第一个真实错误。
# 怎么跑：bash ops/browser_probe.sh   （HOST 默认组配置里优先级最高的那台；需从终端面板跑，沙箱里 ssh 被拒）
# 需要：服务器已部署 ~/personal-ai-muse/core/.venv，已运行 core/scripts/install_browser_linux.sh
source "$(cd "$(dirname "$0")" && pwd)/ha_env.sh"
HOST="${HOST:-${HA_FIRST_HOST:?设置 HOST=<ssh 别名>}}"
ssh "$HOST" bash -s <<'EOF'
export PATH=$HOME/personal-ai-muse/core/.venv/bin:/usr/local/bin:/usr/bin:/bin
echo "== which"; for b in Xvfb x11vnc websockify; do printf '%s: ' $b; command -v $b || echo MISSING; done
echo "== x11vnc ldd missing"; ldd "$(command -v x11vnc)" 2>&1 | grep "not found" || echo "(none)"
echo "== playwright"; python -c "import playwright,importlib.metadata as m;print(m.version('playwright'))"
echo "== systemctl"; systemctl --user is-active pam-core; systemctl --user show pam-core -p Environment | tr ' ' '\n' | grep -i -E "browser|PATH"
echo "== 检查四项组件"
MISSING=""
for b in Xvfb x11vnc websockify; do
  command -v "$b" >/dev/null || MISSING="$MISSING $b"
done
python -c "from playwright.async_api import async_playwright" 2>/dev/null || MISSING="$MISSING Chromium"
if [ -n "$MISSING" ]; then
  echo "缺少组件:$MISSING"
  echo "运行 cd core && sudo -E scripts/install_browser_linux.sh 安装"
  exit 1
fi
echo "== 启动测试"
Xvfb :97 -screen 0 1280x800x24 -nolisten tcp >/tmp/xvfb97.log 2>&1 & XP=$!; sleep 1
x11vnc -display :97 -rfbport 5997 -localhost -viewonly -forever -quiet >/tmp/x11vnc97.log 2>&1 & VP=$!; sleep 1
echo "== x11vnc log"; tail -5 /tmp/x11vnc97.log
DISPLAY=:97 python - <<'PY'
import asyncio
from playwright.async_api import async_playwright
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=False, args=["--disable-gpu"])  # 和 runtime.py 同参数
        pg = await b.new_page(); await pg.goto("https://www.baidu.com", timeout=20000)
        await pg.screenshot(type="jpeg", timeout=15000)  # 云浏览器每步都截图；只看能不能开页会漏掉截图失败
        print("CHROMIUM OK:", await pg.title()); await b.close()
        # 缩略图、导出 PDF 用无头 chromium（office_preview.render_png、builders.print_pdf），走的是另一个可执行文件 chromium_headless_shell
        h = await p.chromium.launch()
        print("HEADLESS OK:", h.version); await h.close()
asyncio.run(main())
PY
kill $VP $XP 2>/dev/null
echo "== 四项自检全部通过"
EOF
