// 设置 › 管理 › 某个功能 ›（pages/FeatureDetail.tsx，#/admin?p=feature&id=<模块>）的数据：这个功能对应哪个主栏页、有哪些去处。
// 管理页只放「开关」和「放主栏」；每个功能的子开关（moduleGroups.ts CHILD_OF）和详细配置都在详情页，详细配置本身仍是原来的设置子页，这里只给入口。
// Android 同一张表在 ui/FeatureDetailScreen.kt。测试：web/test/featureDetail.test.ts
import { t } from './i18n'
import { NAV_MODULE } from './tabOrder'

export type FeatureLink = { label: string; page: string; q?: Record<string, string> }

/** 模块 -> 主栏页（有页面的功能才能放主栏）；记忆是基础功能，按自己的页算 */
export function navPageOf(id: string): string | null {
  if (id === 'memory') return id
  return Object.keys(NAV_MODULE).find((p) => NAV_MODULE[p] === id) ?? null
}

/** 功能 -> 它的设置子页。语音输入的「识别方式」由 voice-server 包加在详情页里，不在这张表 */
export function featureLinks(id: string): FeatureLink[] {
  const s = (label: string, p: string): FeatureLink => ({ label, page: 'settings', q: { p } })
  switch (id) {
    case 'feed': return [s(t('产出偏好与放进动态'), 'appearance')]
    case 'inspiration': return [{ label: t('灵感库显示哪些'), page: 'inspiration', q: { p: 'visibility' } }]
    case 'skills': return [s(t('查看技能'), 'skills')]
    case 'proactive': return [s(t('主动消息设置'), 'proactive'), s(t('通知'), 'notifications')]
    case 'ingest': return [s(t('数据源'), 'data-sources')]
    case 'model_sources': return [s(t('模型'), 'model')]
    case 'compute_share': return [s(t('分享我的算力'), 'share')]
    case 'connectors': return [s(t('服务'), 'connectors')]
    case 'permissions': return [s(t('权限'), 'permissions')]
    case 'data_controls': return [s(t('备份与重置'), 'data-controls')]
    case 'bots': return [s(t('Bot'), 'bots')]
    case 'app_lock': return [s(t('应用锁'), 'app-lock')]
    case 'soul': return [s(t('称呼'), 'naming')]
    default: return []
  }
}
