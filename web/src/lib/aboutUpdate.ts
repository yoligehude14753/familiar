// 设置 › 关于的「检查更新」那一句（specs/settings-structure.md §6.3）：有可点的动作就出按钮，没有动作就只出一句话。
// 没有更新服务（自编译 / open 档没有官方更新源、或更新检查被关了）不是「检查失败」：Core 的 /v1/app/manifest 回
// no_update_service、原生 update.check 回 state=off + 原因码，这里说「不提供自动更新」且不给「重试」；
// 只有真的连不上（state=failed）才给「检查失败，点击重试」。判断照数据源给的代码，不按文案猜。
import { checkUpdate, installUpdate, type UpdateStatus } from './bridge'
import { t } from './i18n'

export interface UpdateAction { label: string; run: (() => void) | null }

/** 没有更新服务时那句话：按原因码说（dev_build 自编译 / no_channel 没配站点 / disabled 关掉了），认不出来就说通用的一句 */
export function updateOffText(reason?: string): string {
  switch (reason) {
    case 'dev_build': return t('自编译版不提供自动更新') // open 档 / 开发目录：本来就没有官方更新源
    case 'disabled': return t('自动更新已关闭')
    default: return t('这个版本不提供自动更新') // no_channel（没配更新站点）/ 认不出来的原因码
  }
}

/** 关于页版本行右边的动作：run 为 null 时不出按钮（正在检查 / 下载中 / 没有更新服务），只显示 label */
export function updateAction(u: UpdateStatus): UpdateAction {
  switch (u.state) {
    case 'checking': return { label: t('正在检查…'), run: null }
    case 'latest': return { label: t('已是最新版本'), run: checkUpdate }
    case 'downloading': return { label: t('正在下载 {0}…', u.version ?? ''), run: null }
    case 'ready': return { label: t('安装更新（{0}）', u.version ?? ''), run: installUpdate }
    case 'off': return { label: updateOffText(u.reason), run: null }
    case 'failed': return { label: t('检查失败，点击重试'), run: checkUpdate }
    case 'install_failed': return { label: t('没装上，点击重试'), run: checkUpdate }
    default: return { label: t('检查更新'), run: checkUpdate }
  }
}
