#!/bin/bash
# 用途：.deb 的 afterInstall（windows/scripts/build_linux.mjs 写进 build/variant.linux.config.json 的 deb.afterInstall，
#       electron-builder 把它交给 fpm 并进包里的 postinst，dpkg 以 root 跑）。装完补两件事：
#       1. chrome-sandbox 必须是 root:root + 4755：Electron 的沙箱靠它，位不对就只能在 --no-sandbox 下起
#          （那等于把渲染进程的隔离整个关掉，不接受这个降级，所以安装时就摆正）；
#       2. 刷新桌面条目库与图标缓存：桌面上「立刻就能看到」Familiar 的图标、立刻就能点 familiar:// 链接，
#          不用等用户下次登录。
#       三件事全部失败容错：桌面库刷新失败、图标缓存刷新失败、甚至 chrome-sandbox 不在预期位置，都不该让安装失败
#       （装不上比图标晚一会儿出现严重得多）。fpm / dpkg 传进来的第一个参数是动作名（configure）而不是安装目录，
#       所以安装目录优先取 $FAMILIAR_INSTALL_DIR（发版机显式给），否则按 .deb 标准布局在 /opt 下找 chrome-sandbox。
set -u

install_dir="${FAMILIAR_INSTALL_DIR:-}"
sandbox=""
if [ -n "$install_dir" ] && [ -f "$install_dir/chrome-sandbox" ]; then
  sandbox="$install_dir/chrome-sandbox"
else
  for f in /opt/*/chrome-sandbox; do
    [ -f "$f" ] || continue
    sandbox="$f"
    break
  done
fi

if [ -n "$sandbox" ]; then
  chown root:root "$sandbox" 2>/dev/null || true
  chmod 4755 "$sandbox" 2>/dev/null || true
fi

# update-desktop-database: 让 /usr/share/applications 下的桌面条目（含 familiar:// 的 MimeType 登记）立刻生效
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications 2>/dev/null || true
fi

# gtk-update-icon-cache: 让 /usr/share/icons/hicolor 下新装的 NxN 图标立刻可用（-t 忽略缓存时间戳，-f 强制重写，-q 静默）
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor 2>/dev/null || true
fi

exit 0
