#!/bin/bash
# 干什么：一条命令跑完 web 视觉与交互走查（每次冒烟的固定步骤）：全部页面 × 手机 390 / 桌面 1200 / 1440 × 深浅色（mock/allpages-shot.mjs），
#         再跑审批卡与桌面结构（mock/desktop-shot.mjs --check）、桌面版式网格与键盘交互（mock/desktop-ux-shot.mjs --check：Esc / ⌘[ 返回、⌘K 面板、选中唯一、⌘A）（含称呼引导页底部的告知三行）、旁聊标题中英文（mock/layout-shot.mjs）；有 mock/visual-shot.mjs（共享算力与落地页）也一起跑；再跑灵感「直接用」（mock/inspiration-use-shot.mjs --check：卡片按钮并排、手机 ≥44、键盘可达、点了直接到新旁聊）；再跑回复下不标来源（mock/source-line-shot.mjs --check）；最后跑输入区上方这一带（mock/brief-bar-shot.mjs --check：任务理解条只在进行中显示、「灵感」胶囊不盖住任何一条）。
# 怎么跑：PW=<playwright-core 目录> web/test/visual_all.sh [输出目录] [-- allpages-shot 的参数...]
#   例：PW=~/Documents/pam-muse-ref/tools/smoke/node_modules/playwright-core web/test/visual_all.sh ~/.cache/pamsmoke/visual-all/after
#       只看几页：web/test/visual_all.sh /tmp/v -- --grep=settings,chat --vp=w1440
#   daheng：CHROME=/usr/bin/chromium-browser（headless shell 会崩，用完整 Chromium）
# 需要：web/node_modules；BUILD=0 跳过构建（已有 dist / dist-en）。只起本机 mock，端口 VA_PORT 起连续 5 个（默认 18931–18935），不连线上 Core。
# 退出码：任一检查失败即非 0；明细见 <输出目录>/allpages/report.md；说明与检查清单见 web/test/VISUAL.md。
set -uo pipefail
WEB="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-$WEB/screenshots/visual-all}"; shift || true
[ "${1:-}" = "--" ] && shift
: "${PW:?设 PW=<playwright-core 目录>}"; export PW
P=${VA_PORT:-18931}
FAIL_METHODS='feed.list,goals.list,artifacts.list,ideas.list,devices.list,models.list,tasks.list'
cd "$WEB"
if [ "${BUILD:-1}" != 0 ]; then
  npm run build:zh > /tmp/va-build-zh.log 2>&1 || { echo "build:zh 失败"; tail -20 /tmp/va-build-zh.log; exit 2; }
  VITE_LOCALE=en node_modules/.bin/vite build > /tmp/va-build-en.log 2>&1 || { echo "build:en 失败"; tail -20 /tmp/va-build-en.log; exit 2; }
fi
for i in 0 1 2 3 4; do
  curl -s -o /dev/null --max-time 1 "http://127.0.0.1:$((P+i))/" && { echo "端口 $((P+i)) 已被占用（旧 mock 没退？），换 VA_PORT= 或先停掉"; exit 2; }
done
PIDS=()
cleanup() { for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null; done; }
trap cleanup EXIT
start() { env "$@" node mock/server.mjs > "/tmp/va-mock-$1.log" 2>&1 & PIDS+=($!); }
start PORT=$P MOCK_APPROVAL=1
start PORT=$((P+1)) MOCK_LANG=en
start PORT=$((P+2)) MOCK_APPROVAL=1
start PORT=$((P+3)) MOCK_EMPTY=1 MOCK_NAMING=1 MOCK_FIRST_SCREEN=none
start PORT=$((P+4)) MOCK_RPC_FAIL=$FAIL_METHODS MOCK_LOGIN=removed
for i in 0 1 2 3 4; do for _ in $(seq 50); do curl -sf "http://127.0.0.1:$((P+i))/v1/health" >/dev/null && break; sleep 0.2; done; done
mkdir -p "$OUT"; FAILS=0
run() { local name=$1; shift; echo "== $name"; if "$@" 2>&1 | tee "$OUT/$name.log" | tail -40; [ "${PIPESTATUS[0]}" = 0 ]; then :; else echo "✗ $name 失败"; FAILS=$((FAILS+1)); fi; }
U="http://127.0.0.1"
run allpages env MOCK_URL=$U:$P/ MOCK_BARE_URL=$U:$((P+3))/ MOCK_FAIL_URL=$U:$((P+4))/ node mock/allpages-shot.mjs "$OUT/allpages" --check "$@"
run desktop-shot env MOCK_URL=$U:$((P+2))/ MOCK_NAMING_URL=$U:$((P+3))/ node mock/desktop-shot.mjs "$OUT/desktop" --check
run desktop-ux env MOCK_URL=$U:$((P+2))/ node mock/desktop-ux-shot.mjs "$OUT/desktop-ux" --check
run layout-shot env MOCK_ZH_URL=$U:$P/ MOCK_EN_URL=$U:$((P+1))/ node mock/layout-shot.mjs "$OUT/layout"
run firstopen-flow env MOCK_URL=$U:$P/ node mock/firstopen-flow-check.mjs "$OUT/firstopen-flow" # 未登录新用户：登录页 / 入口选择 / 口令落地页每一步都有回头的路（线上冒烟 P0-1 / P0-2），只拦页面里的 health 和登录，不改 mock 数据
[ -f mock/visual-shot.mjs ] && run visual-shot env MOCK_URL=$U:$((P+2))/ node mock/visual-shot.mjs "$OUT/visual" --check
run inspiration-use env MOCK_URL=$U:$((P+2))/ node mock/inspiration-use-shot.mjs "$OUT/inspiration-use" --check # 会在 mock 里新建旁聊，排在 source-line 前
run source-line env MOCK_URL=$U:$((P+2))/ node mock/source-line-shot.mjs "$OUT/source-line" --check # 放最后：会往 mock 的主会话发消息
run brief-bar env MOCK_URL=$U:$((P+2))/ node mock/brief-bar-shot.mjs "$OUT/brief-bar" --check --vp=m390,w1440 --scheme=dark # 同上，会往主会话发消息；全矩阵（五种宽度、深浅色、中英文、三条叠在一起）单独跑，见脚本头
echo "视觉走查：失败 $FAILS 项；截图与报告在 $OUT"
exit $FAILS
