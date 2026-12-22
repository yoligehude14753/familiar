// OTA 小标记：macOS 壳把新版下载并校验好后，侧边栏底部常驻「⬆ 新版本已就绪」胶囊，直到装上新版；点一下 = 替换 .app 并重启。
// 挂载点：Sidebar 底部（搜索 / 设置按钮之上）。浏览器里、或原生还没就绪时不渲染。和 Android 顶栏 UpdateBadge 同一图标（FamiliarIcons.update）。
// 新版没装上时壳撤掉就绪标记、状态报 install_failed：Mac 原生自己弹窗说原因；桌面壳（Windows / Linux，Electron）没有原生文案，这里提示一次（同一原因本页只提示一次）。
import { useEffect, useSyncExternalStore } from 'react'
import { installUpdate, isElectronShell, nativeUpdateStore, updateStatusStore } from '../lib/bridge'
import { t } from '../lib/i18n'
import { Icon } from './Icon'
import { toast } from './ui'

/** 新版没装上的原因（关于页、Windows 壳的提示）；不认识的原因只说没装上 */
export function installFailText(reason?: string): string {
  switch (reason) {
    case 'translocated': return t('Familiar 是从下载位置或磁盘映像里直接打开的，系统不让它替换自己。把 Familiar 拖进「应用程序」文件夹，从那里打开后再更新。')
    case 'not_writable': return t('Familiar 所在的文件夹没有写入权限，新版本放不进去。把 Familiar 拖进「应用程序」文件夹，从那里打开后再更新。')
    case 'swap_failed': return t('新版本没能放进 Familiar 所在的文件夹，已恢复成原来的版本。')
    case 'launch_failed': return t('安装程序没能启动，可能被安全软件拦下了。')
    case 'not_applied': return t('安装程序运行过，但新版本没有装上。')
    case 'installer_busy': return t('上一个 Familiar 安装程序还没有退出，这次没法更新。过几分钟再试；一直这样的话，重启电脑后再更新。')
    default: return t('新版本没有装上。')
  }
}

const told = new Set<string>()

export function UpdateMark() {
  const u = useSyncExternalStore(nativeUpdateStore.subscribe, nativeUpdateStore.get)
  const st = useSyncExternalStore(updateStatusStore.subscribe, updateStatusStore.get)
  useEffect(() => {
    if (st.state !== 'install_failed' || !isElectronShell() || told.has(st.reason ?? '')) return
    told.add(st.reason ?? '')
    toast(installFailText(st.reason), { tone: 'bad' })
  }, [st])
  if (!u) return null
  return (
    <button className="update-mark t-body" onClick={installUpdate} title={t('安装新版本 {0} 并重启', u.version)}>
      <Icon name="update" size={20} />
      <span>{t('新版本已就绪')}</span>
    </button>
  )
}
