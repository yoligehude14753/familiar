#!/usr/bin/env bash
# 主动消息链路端到端验收（e2e/proactive/test_proactive_e2e.py）：每条用例起一台临时 Core（空库、独立数据目录、空闲端口，provider 只有本进程的假模型），
# 从手机通知入库断言到主聊天 chat.history 和推送；跑完停掉自己起的进程、删数据目录。不连任何真模型、不碰在跑的 Core 和它的库。
# 用法：e2e/proactive/run.sh [pytest 参数]        例：e2e/proactive/run.sh -k "test_3 or test_6"
#   PE_PYTHON=<装好 core 依赖和 pytest / pytest-asyncio / aiohttp 的 python>（默认 core/.venv/bin/python）；临时 Core 也用它起，
#   这台 python 的 site-packages 里 pam 指到哪份源码不要紧：子进程的 PYTHONPATH 指到本仓库的 core/src 和 diary/src。
#   PE_KEEP=1 保留每条用例的数据目录（看 serve.log）；PE_JOBS=并行几路（默认 6，要 pytest-xdist；PE_JOBS=0 串行）。
# 退出码同 pytest：标了 xfail 的（等别的会话修）不过不算失败，修好后显示 XPASS，到时去掉标记。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
PY="${PE_PYTHON:-$ROOT/core/.venv/bin/python}"
export PE_PYTHON="$PY" PYTHONPATH="$ROOT/core/src:$ROOT/diary/src"
ulimit -n 8192 2>/dev/null || true
cd "$HERE"
JOBS=()
"$PY" -c "import xdist" 2>/dev/null && JOBS=(-n "${PE_JOBS:-6}")  # 每条用例自己一台 Core，并行跑；装了 pytest-xdist 才开
exec "$PY" -m pytest -p no:cacheprovider --confcutdir "$HERE" -rxXf -v --durations=10 "${JOBS[@]}" "$@"
