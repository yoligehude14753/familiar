#!/usr/bin/env bash
# 干什么：手机用数据线连上 Mac 后，一键准备 iPhone 操控版——读 UDID（注册设备用）、配对、装包、生成配对文件并放进 App。
# 默认只打印要做什么（列出连着的手机和 UDID，不改手机）；加 --apply 才执行。不要 Xcode。
#   bash ops/iphone/prepare.sh                 # 看会做什么
#   bash ops/iphone/prepare.sh --apply         # 执行（第一次会把 pymobiledevice3 装进 ~/.cache/familiar-iphone/venv）
#   bash ops/iphone/prepare.sh --list          # 只列 UDID
#   其余参数见 prepare.py --help（--udid、--ipa、--skip-install）
# 工具：pymobiledevice3（GPL-3.0，开源，纯 Python）。版本钉在下面；venv 优先用 uv 建（会自己下合适的 Python）。
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
PMD_VERSION=11.52.1
VENV="${FAMILIAR_IPHONE_VENV:-$HOME/.cache/familiar-iphone/venv}"
apply=0
for a in "$@"; do [ "$a" = "--apply" ] && apply=1; done

have_pmd() { [ -x "$VENV/bin/python" ] && "$VENV/bin/python" -c "import pymobiledevice3" 2>/dev/null; }

if ! have_pmd; then
  if [ "$apply" = 1 ]; then
    echo "安装 pymobiledevice3 $PMD_VERSION 到 $VENV"
    mkdir -p "$(dirname "$VENV")"
    if command -v uv >/dev/null; then
      uv venv -q --python 3.12 "$VENV"
      uv pip install -q --python "$VENV/bin/python" "pymobiledevice3==$PMD_VERSION" \
        || uv pip install -q --python "$VENV/bin/python" -i https://pypi.tuna.tsinghua.edu.cn/simple "pymobiledevice3==$PMD_VERSION"
    else
      python3 -m venv "$VENV"
      "$VENV/bin/pip" install -q "pymobiledevice3==$PMD_VERSION" \
        || "$VENV/bin/pip" install -q -i https://pypi.tuna.tsinghua.edu.cn/simple "pymobiledevice3==$PMD_VERSION"
    fi
  else
    echo "将会：安装 pymobiledevice3 $PMD_VERSION 到 ${VENV}（有 uv 用 uv，否则 python3 -m venv；PyPI 慢就换清华源）"
    exec python3 "$here/prepare.py" "$@"
  fi
fi
exec "$VENV/bin/python" "$here/prepare.py" "$@"
