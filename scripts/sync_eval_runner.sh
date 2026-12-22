#!/usr/bin/env bash
# 把当前 Core 同步到 daheng 的**评测跑批树**（PYTHONPATH 实际加载的那份），并校验 md5。
#
# 为什么单独有这个脚本：`rsync -az core/src daheng:.../Familiar147/` 会把代码落到
# `.../Familiar147/src`（多一层），而跑批的 PYTHONPATH 指 `.../Familiar147/core/src` ——
# 于是一连三轮跑批都在用 12-08 的旧 Core，读数全错。源末尾必须带 `/`，目标必须是 core/src/。
set -euo pipefail
HOST="${SYNC_HOST:-daheng-cf}"
DEST="${SYNC_DEST:-/home/ai/eval-run/Familiar147/core/src}"
cd "$(dirname "$0")/.."

rsync -az --delete -e "ssh -o BatchMode=yes" \
  --exclude '__pycache__' --exclude '*.pyc' \
  core/src/ "$HOST:$DEST/"
rsync -az -e "ssh -o BatchMode=yes" core/pyproject.toml "$HOST:$(dirname "$DEST")/pyproject.toml"

# 校验：任意一个核心新文件的 md5 必须与本地一致（挑 capabilities/turn_prompt 这两个只在
# 新架构里存在的判据文件；不一致就 exit 1，别让跑批用旧树）
for f in pam/runtime/capabilities.py pam/turn/turn_prompt.py pam/phone/session_state.py; do
  local_md5=$(md5 -q "core/src/$f" 2>/dev/null || md5sum "core/src/$f" | awk '{print $1}')
  remote_md5=$(ssh -o BatchMode=yes "$HOST" "md5sum $DEST/$f 2>/dev/null | awk '{print \$1}'")
  if [ "$local_md5" != "$remote_md5" ]; then
    echo "!! $f 不一致：local=$local_md5 remote=$remote_md5" >&2
    exit 1
  fi
  echo "✓ $f $local_md5"
done
echo "== Core 评测树同步完成（$(git rev-parse --short HEAD)）"
