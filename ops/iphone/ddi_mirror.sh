#!/usr/bin/env bash
# 干什么：把操控版运行时下载的开发者磁盘镜像（五个文件）从上游取下来，按代码里写死的大小和 SHA-384 逐个校验，
# 放到一个目录里，供传到我们自己的下载站 https://familiar.yoliyoli.uk/v1/ddi/<build>/（App 的第二个源）。
# 校验值只从 ios/FamiliarControl/Link/LinkDiskImage.swift 读，不在这里再抄一份。镜像不进仓库。
#   bash ops/iphone/ddi_mirror.sh <输出目录>           # 只打印要下什么
#   bash ops/iphone/ddi_mirror.sh <输出目录> --apply   # 下载并校验（能续传）
# 上传本身不在这里做：校验通过后把 <输出目录>/<build>/ 下的五个文件原样传到 v1/ddi/<build>/。
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
pins="$root/ios/FamiliarControl/Link/LinkDiskImage.swift"
out="${1:-}"; apply=0
[ "${2:-}" = "--apply" ] && apply=1
[ -n "$out" ] && [ "$out" != "--apply" ] || { echo "用法：$0 <输出目录> [--apply]" >&2; exit 1; }

build="$(sed -nE 's/.*static let build = "([^"]+)".*/\1/p' "$pins")"
commit="$(sed -nE 's/.*static let upstreamCommit = "([0-9a-f]{40})".*/\1/p' "$pins")"
base="https://raw.githubusercontent.com/doronz88/DeveloperDiskImage/$commit/PersonalizedImages/Xcode_iOS_DDI_Cryptex"
# File(name: "x", size: N,\n sha384: "h") 两行合成一行再取
entries="$(tr -d '\n' < "$pins" | grep -oE 'File\(name: "[^"]+", size: [0-9_]+, *sha384: "[0-9a-f]{96}"\)' \
  | sed -E 's/File\(name: "([^"]+)", size: ([0-9_]+), *sha384: "([0-9a-f]+)"\)/\1 \2 \3/; s/([0-9])_([0-9])/\1\2/g; s/([0-9])_([0-9])/\1\2/g')"
[ -n "$build" ] && [ -n "$commit" ] && [ "$(printf '%s\n' "$entries" | wc -l | tr -d ' ')" = 5 ] \
  || { echo "没能从 $pins 读出 build / 提交 / 五个文件的校验值" >&2; exit 2; }

dest="$out/$build"
echo "镜像 build ${build}，上游提交 $commit"
echo "下载到 ${dest}，校验后传到 https://familiar.yoliyoli.uk/v1/ddi/$build/"
[ "$apply" = 1 ] && mkdir -p "$dest"
bad=0
while read -r name size sum; do
  if [ "$apply" = 0 ]; then
    echo "  将会：下载 ${name}（$size 字节）并校验 SHA-384"
    continue
  fi
  f="$dest/$name"
  if [ ! -f "$f" ] || [ "$(stat -f %z "$f")" != "$size" ]; then
    curl -fL --retry 3 -C - -o "$f" "$base/$name"
  fi
  got="$(shasum -a 384 "$f" | cut -d' ' -f1)"
  if [ "$(stat -f %z "$f")" = "$size" ] && [ "$got" = "$sum" ]; then
    echo "  通过：$name"
  else
    echo "  不符：${name}（已删，重跑会重下）" >&2
    rm -f "$f"; bad=1
  fi
done <<< "$entries"
[ "$apply" = 0 ] && echo "没执行任何下载。加 --apply 执行。"
exit "$bad"
