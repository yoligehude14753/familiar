// 桥接、授权和导航只信任包内页面。未登录时用户刚选的 Core 只在本次配置流程中存在。
export const APP_ORIGIN = 'app://familiar'
export const FIRST_OPEN_URL = `${APP_ORIGIN}/index.html`
export const hostUrl = (): string => FIRST_OPEN_URL

let pending: string | null = null
export const pendingCoreBase = (): string | null => pending
export const setPendingCoreBase = (url: string | null): void => { pending = url?.replace(/\/$/, '') || null }

// 换地址只改变当前进程给页面的快照，重启仍从磁盘恢复最后一次成功的绑定。
export let choosingHost = false
export function setChoosingHost(value: boolean): void {
  choosingHost = value
  pending = null
}
