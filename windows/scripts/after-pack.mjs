// 用途：electron-builder 的 afterPack 钩子（windows/package.json 的 build.afterPack 指向本文件，
//       build_win.mjs / build_linux.mjs 都把它摊进各自的 variant 配置）。只在 Linux 生效，做两件事：
//       1) 载荷权限规范化：可执行文件与 .so → 0755，chrome-sandbox → 4755，其余普通资源 → 0644，
//          目录只摘掉「世界可写」位（0777 → 0755；本来没有该位的 0775 不动）。
//       2) 把本进程的 umask 摆成 022：`.desktop`、图标这些不在打包树里，是 electron-builder 后面在 temp 目录里
//          现写、再由 fpm 原样收进包里的，权限只由「写那一刻的 umask」决定 —— 构建机 umask 是 002 时它们就以 664 进包
//          （0.6.1 实测：`usr/share/applications/Familiar.desktop` = -rw-rw-r--）。
//
// 为什么要在载荷阶段就摆正，而不是只靠 .deb 的 postinst（build/linux-after-install.sh）：
//       Electron 的沙箱靠 chrome-sandbox 这个 setuid 助手，模式不对就只能在 --no-sandbox 下起
//       （等于把渲染进程的隔离整个关掉）。postinst 只在「dpkg 正常安装」这一条路上跑：
//        - AppImage 根本没有 postinst（解压即用的 squashfs），
//        - `dpkg-deb -x` / `--extract` 这种兜底解包也不执行 maintainer script，
//       两条路上载荷是什么模式就一直是什么模式（实测 777），包开箱就得带 --no-sandbox。
//       所以这里让载荷本身就是 4755；postinst 保留不动，装完再补一次，幂等。
//       同理，0777 的主程序 / .so 装完还是 777（fpm 逐字保留源模式，postinst 只动 chrome-sandbox），
//       于是 /opt 下留了一个任何本地账号都能替换的可执行文件 —— 这才是本钩子要一并收掉的。
//
// 只处理「工具本来该给什么权限」，不做 `chmod -R 777` 那种粗放写法，也不改属主：
//       .deb 里的属主由 fpm 统一写成 root:root，非 root 也 chown 不了。
// 只在 Linux 生效：win32 打包（rcedit 写 exe 版本信息 / NSIS 那一路）与 macOS 打包一进来就返回，
//       不碰打包树里的任何文件（Windows 上 exe 的权限位本来没有意义），也不引入额外的失败点。
import { chmodSync, existsSync, lstatSync, readdirSync } from 'node:fs'
import { join } from 'node:path'

/** 4755 = setuid + rwxr-xr-x：Electron 官方 Linux 发行包里 chrome-sandbox 就是这个模式 */
const SANDBOX_MODE = 0o4755
/** 可执行文件 / 共享库 */
const EXEC_MODE = 0o755
/** 普通资源（asar / pak / icudtl.dat / 许可证 / 图标 / 数据文件） */
const DATA_MODE = 0o644
/** 构建期 umask：让后面 temp 目录里现写的 .desktop 等小文件落成 0644 而不是 0664 */
const BUILD_UMASK = 0o022
/** libEGL.so / libEGL.so.1 / libfoo.so.1.2.3 都算共享库 */
const SHARED_LIB = /\.so(\.\d+)+$|\.so$/

/** 递归规范化一棵打包树；返回各类计数，供日志用 */
function normalizeTree(root, stats) {
  for (const entry of readdirSync(root, { withFileTypes: true })) {
    const full = join(root, entry.name)
    // 符号链接不跟：chmod 会作用到链接目标，而目标可能不在打包树里
    if (entry.isSymbolicLink()) continue
    if (entry.isDirectory()) {
      const mode = lstatSync(full).mode & 0o7777
      // 目录只需要「可进、可读」；0777 这种世界可写要先摘掉，0755/0775 不动（本就不该世界可写才叫缺陷）
      if (mode & 0o002) {
        chmodSync(full, EXEC_MODE)
        stats.dirs += 1
      }
      normalizeTree(full, stats)
      continue
    }
    if (!entry.isFile()) continue
    const mode = lstatSync(full).mode & 0o7777
    // 判据只看「这个文件是什么」，不看它现在是多少：.so 哪怕丢了 x 位也补回 0755（Electron 会 dlopen 它们）
    let want = DATA_MODE
    if (entry.name === 'chrome-sandbox') want = SANDBOX_MODE
    else if (mode & 0o111 || SHARED_LIB.test(entry.name)) want = EXEC_MODE
    if (mode === want) continue
    chmodSync(full, want)
    if (want === SANDBOX_MODE) stats.sandbox += 1
    else if (want === EXEC_MODE) stats.exec += 1
    else stats.data += 1
  }
}

export default async function afterPack(context) {
  if (context?.electronPlatformName !== 'linux') return
  const appOutDir = context.appOutDir
  if (!appOutDir) {
    console.log('afterPack：没有 appOutDir，跳过权限规范化')
    return
  }
  if (!existsSync(appOutDir)) {
    console.log(`afterPack：${appOutDir} 不存在，跳过权限规范化`)
    return
  }
  // 先摆 umask 再动树：fpm 是在本进程之后写的 .desktop / 图标，它们只认这一刻的 umask
  const prevUmask = process.umask(BUILD_UMASK)
  const stats = { exec: 0, data: 0, sandbox: 0, dirs: 0 }
  normalizeTree(appOutDir, stats)
  const sandbox = join(appOutDir, 'chrome-sandbox')
  const sandboxNote = stats.sandbox > 0
    ? `chrome-sandbox → 4755（${sandbox}）`
    : (existsSync(sandbox) ? 'chrome-sandbox 本来就是 4755' : `${sandbox} 不存在，跳过它`)
  console.log(`afterPack：权限规范化 ${appOutDir} → 可执行/.so 0755 ×${stats.exec}，资源 0644 ×${stats.data}，`
    + `世界可写目录 → 0755 ×${stats.dirs}；${sandboxNote}；umask 0${prevUmask.toString(8).padStart(3, '0')} → 0${BUILD_UMASK.toString(8).padStart(3, '0')}`)
}
