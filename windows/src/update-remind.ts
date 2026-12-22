// 新版下好后怎么提醒（docs/design/ota-sync.md，同 Android / Mac）：窗口在前台弹「有新版本 x」+「立即更新」「稍后」；
// 不在前台（托盘里、别的程序在前面）发一条系统通知「新版本准备好了」，点了直接装，每个版本一条。
// 「稍后」：至少 SNOOZE_MS 内不再弹，之后离开过再回到窗口时再问；更新的一版下好照问。纯逻辑，测试直接调；接线在 main.ts。

import type { UpdateStatus } from './update'

/** 点了「稍后」至少这么久不再问：窗口一天切回来几十次，每次都弹就成打扰了 */
export const SNOOZE_MS = 30 * 60_000

/** 系统通知「新版本准备好了」同一版隔这么久再发一条（托盘里常驻、一直没点的人）；没点之前托盘菜单里一直有「重启更新」。产品未定的取值，见 plan/tasks/Windows更新提示.md */
export const RENOTIFY_MS = 24 * 60 * 60_000

/** 什么状态才该提醒装新版：只有真下好了一版（ready）。
 *  更新器的另外两种「没有新版」不能走到这里：off（这条路上根本没有更新服务：自编译 / 没配更新站点 / 配置关掉 / Core 回
 *  no_update_service，reasons 见 update.ts 的三态）与 failed（真连不上）都只是「设置 › 关于」上的一句话，
 *  既不弹「有新版本 x」，也不弹「检查失败」—— 提醒层没有这两种话术，也不该有。
 *  latest（已是最新）同样不提醒。main.ts 的 onChange 按它判，测试直接调。 */
export function remindsUpdate(status: Pick<UpdateStatus, 'state'> | null | undefined): boolean {
  return status?.state === 'ready'
}

export class Reminder {
  private snoozed: { build: number; at: number } | null = null
  private leftSince = false
  private asking = 0
  private notifiedBuild = 0
  private notifiedAt = -Infinity

  /** 窗口在前台时要不要弹问装不装 */
  shouldAsk(build: number, now: number): boolean {
    if (this.asking === build) return false
    const s = this.snoozed
    return !s || s.build !== build || (this.leftSince && now - s.at >= SNOOZE_MS)
  }
  asked(build: number): void { this.asking = build }
  snooze(build: number, now: number): void { this.asking = 0; this.snoozed = { build, at: now }; this.leftSince = false }
  /** 窗口失去焦点 / 藏进托盘 */
  left(): void { this.leftSince = true }
  /** 不在前台时要不要发系统通知：每个版本先发一条，没处理的隔 RENOTIFY_MS 再发（原来每版只发一条，错过了就再没人提） */
  shouldNotify(build: number, now: number = Date.now()): boolean {
    return build !== this.notifiedBuild || (now - this.notifiedAt >= RENOTIFY_MS) || now < this.notifiedAt
  }
  notified(build: number, now: number = Date.now()): void { this.notifiedBuild = build; this.notifiedAt = now }
}

export interface UpdateLabels { ask: (v: string) => string; askDetail: string; now: string; later: string; readyTitle: string; readyBody: (v: string) => string }

export function updateLabels(locale: string | undefined): UpdateLabels {
  return /^en/i.test(locale ?? '')
    ? { ask: (v) => `New version ${v}`, askDetail: 'The new version has been downloaded. Install it now?', now: 'Update now', later: 'Later',
        readyTitle: 'The new version is ready', readyBody: (v) => `I've downloaded ${v}. Click to install it.` }
    : { ask: (v) => `有新版本 ${v}`, askDetail: '新版本已下载好，现在安装吗？', now: '立即更新', later: '稍后',
        readyTitle: '新版本准备好了', readyBody: (v) => `我已经把 ${v} 下好了，点一下就能安装。` }
}
