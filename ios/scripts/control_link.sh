#!/usr/bin/env bash
# 操控版接通层的 Rust launcher（ios/FamiliarControl/Link/rust，归 ios-ctl-link）：编 iOS 静态库，并写 FamiliarControl.xcconfig 要接的链接参数。
# 接通层还没合进来（没有 build_ios.sh）就什么都不做，操控版照样编得过。只在 CI（GitHub macos-26）上跑。
#   bash ios/scripts/control_link.sh          # 编静态库
#   bash ios/scripts/control_link.sh --test   # 再跑 launcher 的 cargo test 和 Link 的单测
set -euo pipefail
cd "$(dirname "$0")/.."
rust=FamiliarControl/Link/rust
if [ ! -f "$rust/build_ios.sh" ]; then
  echo "没有 $rust/build_ios.sh，跳过 launcher"
  exit 0
fi
rustup update stable --no-self-update && rustup default stable
bash "$rust/build_ios.sh" ${1:+"$1"}
test -f "$rust/build/ios/libpoki_launcher.a"
printf '%s\n' "// control_link.sh 写的：静态库编出来了才有这个文件" \
  "OTHER_LDFLAGS = \$(inherited) -lpoki_launcher -lc++ -framework Security -framework SystemConfiguration" \
  > "$rust/build/ios/launcher.xcconfig"
if [ "${1:-}" = "--test" ] && [ -f FamiliarControl/Link/Tests/run.sh ]; then
  bash FamiliarControl/Link/Tests/run.sh
fi
