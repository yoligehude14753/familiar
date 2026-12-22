#!/usr/bin/env bash
# 把 launcher 编成 iOS 真机静态库，给操控版 target 链接：
#   build/ios/libpoki_launcher.a + include/（poki_launcher.h、module.modulemap，Swift 里 import PokiLauncherFFI）
# 只在 CI（GitHub macos-26，有 Xcode）上跑；本机不编（会吃满 CPU）。
#   bash ios/FamiliarControl/Link/rust/build_ios.sh          # 编 release 静态库
#   bash ios/FamiliarControl/Link/rust/build_ios.sh --test   # 先在 Mac 上跑 launcher 自己的单测，再编
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
cd "$here"
target=aarch64-apple-ios

command -v cargo >/dev/null || { echo "没有 cargo：先装 Rust（rustup）" >&2; exit 1; }
rustup target list --installed | grep -qx "$target" || rustup target add "$target"
bash ./fetch-idevice.sh

if [ "${1:-}" = "--test" ]; then
  cargo test --locked --lib
fi

export IPHONEOS_DEPLOYMENT_TARGET="${IPHONEOS_DEPLOYMENT_TARGET:-17.0}"
cargo build --locked --release --lib --target "$target"

out="$here/build/ios"
mkdir -p "$out"
cp "target/$target/release/libpoki_launcher.a" "$out/"
ls -l "$out/libpoki_launcher.a"
