#!/usr/bin/env bash
# 取 launcher 编译用的 idevice（MIT）：钉死的提交 + patches/ 里 Poki 的补丁，放在 .deps/idevice（不入仓库）。
# 改编自 Poki native/launcher/fetch-idevice.sh（AGPL-3.0-only）。可重复跑。
#   bash ios/FamiliarControl/Link/rust/fetch-idevice.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
revision=89702099f4d7552f704f93b4526756abda319ceb
dir="$here/.deps/idevice"
patches=("$here"/patches/*.patch)

if [ -e "$dir" ]; then
  if [ "$(git -C "$dir" rev-parse HEAD 2>/dev/null)" != "$revision" ]; then
    echo "$dir 不是 idevice ${revision}，没动它；删掉后再跑一次。" >&2
    exit 1
  fi
  for patch in "${patches[@]}"; do
    git -C "$dir" apply --reverse --check "$patch" 2>/dev/null || {
      echo "$dir 和 patches/ 对不上，没动它；删掉后再跑一次。" >&2
      exit 1
    }
  done
  echo "idevice 已就绪：${dir}"
  exit 0
fi

mkdir -p "$here/.deps"
git init -q "$dir"
git -C "$dir" fetch -q --depth 1 https://github.com/jkcoxson/idevice.git "$revision"
git -C "$dir" checkout -q --detach FETCH_HEAD
for patch in "${patches[@]}"; do git -C "$dir" apply "$patch"; done
echo "idevice ${revision}（含补丁）已就绪：${dir}"
