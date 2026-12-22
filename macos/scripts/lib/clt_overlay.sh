# CLT 里残留的 usr/include/swift/module.modulemap 与 bridging.modulemap 重复定义 SwiftBridging，会让 SwiftUI / CoreData 模块构建失败；
# 用 vfsoverlay 把它遮成空文件（不改系统文件）。所有要用 swiftc 编译 PamMac 源码的脚本共用这一份。
# 用法：ARGS=(); . scripts/lib/clt_overlay.sh; clt_overlay "$OUT"; swiftc … ${ARGS[@]+"${ARGS[@]}"} …   （在 macos/ 下跑；$OUT 是临时目录）
clt_overlay() {
  local dir="$1" clt stale
  clt="$(xcode-select -p)"
  stale="$clt/usr/include/swift/module.modulemap"
  if [ -f "$stale" ] && [ -f "$clt/usr/include/swift/bridging.modulemap" ]; then
    : >"$dir/empty.modulemap"
    printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$stale" "$dir/empty.modulemap" >"$dir/vfs.yaml"
    ARGS+=(-vfsoverlay "$dir/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$dir/vfs.yaml")
  fi
}
