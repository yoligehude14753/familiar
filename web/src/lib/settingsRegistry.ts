// 设置页的唯一真源（UI 根治 spec §4.2，docs/ui-remediation/CONTRACT.md §4）：一份强类型注册表。
// 原来散在 4 处的清单（lib/settingsRows.ts 的 ROW_TEXT / isOwnPage、pages/Settings.tsx 的 TITLES 与 20 个 `?p=` 分支）在这里合成 1 份：
//   - 有哪些行：Core 的 settings_rows.toml（结构 / 平台真源）→ ../generated/settingsRowKeys.ts（构建期生成，勿手改）；
//   - 行名 / 图标 / 点进去是子页还是整页 / 子页挂哪个模块：本文件。
// SETTINGS_ROW_SPECS 用 `satisfies Record<SettingsRowKey, SettingsEntrySpec>`（= Web 键集减去 D7 下线的行，外加新增的 naming）：Core 新增一行而这里没配 → tsc 直接报错，
// 不再出现「Core 声明了、端上静默丢一行」（F-01）或「?p=<key> 画空白页」（F-07）。
// 只给设置页用：不要把本文件 import 进主包里的东西（搜索页用 lib/settingsRows.ts），否则设置子页会全被拉进首包。
// 写法约定：每个设置项写在一行里（test/settingsRegistry.test.ts 按行读这份字面量做契约校验；拆成多行会让那条测试漏读）。
import { createElement, useSyncExternalStore } from 'react'
import type { ComponentType } from 'react'
import type { IconName } from '../components/Icon'
import { router, type RouteLocation } from './router'
import {
  CORE_ONLY_SETTINGS_ROW_KEYS,
  SETTINGS_ROW_IN_ROOT_PAGE,
  WEB_SETTINGS_ROW_KEYS,
  type CoreOnlySettingsRowKey,
  type WebSettingsRowKey,
} from '../generated/settingsRowKeys'
import { Skills } from '../pages/Skills'
import { Permissions } from '../pages/Permissions'
import { Devices } from '../pages/Devices'
import { Connectors } from '../pages/Connectors'
import { BotsSettings } from '../pages/BotsSettings'
import { ProactiveSettingsPage } from '../pages/ProactiveSettings'
import { ReplyPreferences, Notifications } from '../pages/NotifyAppearance'
import { DataSources } from '../pages/DataSources'
import { Models } from '../pages/Models'
import { OwnMachine } from '../pages/OwnMachine'
import { AppLockPage } from '../pages/AppLock'
import { DataControls, ImportMemory, ReportIssue } from '../pages/DataControls'
import { Legal } from '../pages/Legal'
import { ShareCompute } from '../pages/ShareCompute'
import { NamingSettings } from '../components/Naming'

/** 功能模块 id（core/src/pam/modules/REGISTRY.toml）：端上只拿来判开关（lib/modules.moduleOn），不在这里穷举；
 *  写成 string 别名是为了标出「这个字段是模块 id」，不是随便一个说法 */
export type ModuleId = string

/** D7 收口（契约 1）下线的行：管理页（admin）、日记（diaries）、密码（vault）三行随页面一起删掉；
 *  「用我自己的机器」不再占根页一行（从设备页「切换主机」进，#/settings?p=own-machine 仍直达）。
 *  生成文件重生成（cd web && npm run gen:settings）之后这几个 key 就不在 WebSettingsRowKey 里了，这里留着也无害 */
export const RETIRED_ROW_KEYS = ['admin', 'diaries', 'vault', 'own-machine'] as const
/** 端上要实现的设置行：Core 的 Web 键集减去已下线的行，加上契约 1 新增的「称呼」（naming） */
export type SettingsRowKey = Exclude<WebSettingsRowKey, (typeof RETIRED_ROW_KEYS)[number]> | 'naming'

/** 一个设置项：要么是「自己有一整页」的行（?p=<key> 必须 replace 过去），要么是设置内的子页 */
export type SettingsEntrySpec =
  | {
      kind: 'own_page'
      /** 文案 key：调用方 t(titleKey) 取当前语言的标题（Core 只给结构，不下发文案） */
      titleKey: string
      icon: IconName
      /** 访问 #/settings?p=<key> 时自动 replace 到规范整页路由 */
      target: RouteLocation
    }
  | {
      kind: 'subpage'
      titleKey: string
      icon?: IconName
      module?: ModuleId
      /** 仅在无历史栈（深链直达）时使用的静态树父页兜底（router.back(fallbackBack)） */
      fallbackBack: RouteLocation
      component: ComponentType
    }

/** 取当前路由的查询参数：几个子页要从 ?id= / ?d= / ?b= 拿详情 id。
 *  注册表里只放无参组件（Settings 统一 <entry.component />），拿参数这件事收在这一个 hook 里；
 *  订阅 lib/router（唯一导航原语），node 单测里 router 退化成内存实现，import 不会崩。
 *  本文件是 .ts（契约规定路径）：适配组件用 createElement 而不是 JSX，省得为了几个包装把注册表改成 .tsx */
function useRouteParam(name: string): string | null {
  return useSyncExternalStore(router.subscribe, () => router.getLocation().q?.[name] ?? null)
}

/** 服务（Connectors）详情要 ?id= */
function ConnectorsEntry() {
  return createElement(Connectors, { id: useRouteParam('id') })
}

/** 设备页详情要 ?d= */
function DevicesEntry() {
  return createElement(Devices, { id: useRouteParam('d') })
}

/** 设置 › Bot 详情要 ?b= */
function BotsEntry() {
  return createElement(BotsSettings, { id: useRouteParam('b') })
}

/** 占位组件：About / Developer 目前还在 pages/Settings.tsx 内部（没有单独导出），第二批拆成独立页面后换成真组件。
 *  先给一个空组件，让注册表类型和键集完整、编译期穷举照旧生效（Settings.tsx 本轮不动，见任务约定） */
function SettingsInternalPlaceholder(): null {
  return null
}

/** 第二批要拆成独立页面的条目：现在用占位组件顶着（不要再往这个名单里加东西） */
export const SETTINGS_INTERNAL_PLACEHOLDERS = ['about', 'developer'] as const

/**
 * 1. 所有 Core 声明支持 Web 的设置行（编译期穷举：缺一个 tsc 就报错）
 *    含 [[subpage]] 里独立登记的子页（import-memory）：Core 声明的每一项都要在端上有着落，落空即报错。
 */
export const SETTINGS_ROW_SPECS = {
  // ---- 自己有一整页的行（Core 行序 main 组）：?p=<key> 一律 replace 到那一页，绝不留空壳（F-07）
  memory: { kind: 'own_page', titleKey: '记忆', icon: 'memory', target: { page: 'memory' } },
  feed: { kind: 'own_page', titleKey: '动态', icon: 'feed', target: { page: 'feed' } },
  goals: { kind: 'own_page', titleKey: '目标', icon: 'goal', target: { page: 'goals' } },
  artifacts: { kind: 'own_page', titleKey: '产物', icon: 'artifact', target: { page: 'artifacts' } },
  workflows: { kind: 'own_page', titleKey: '工作流', icon: 'list', target: { page: 'workflows' } },
  // ---- 设置内子页：画在 设置 › <标题> 里，返回键兜底到设置根页
  skills: { kind: 'subpage', titleKey: '技能', icon: 'tool', module: 'skills', fallbackBack: { page: 'settings' }, component: Skills },
  devices: { kind: 'subpage', titleKey: '设备', icon: 'device-glasses', fallbackBack: { page: 'settings' }, component: DevicesEntry },
  connectors: { kind: 'subpage', titleKey: '服务', icon: 'plug', module: 'connectors', fallbackBack: { page: 'settings' }, component: ConnectorsEntry },
  bots: { kind: 'subpage', titleKey: 'Bot', icon: 'assistant', module: 'bots', fallbackBack: { page: 'settings' }, component: BotsEntry },
  naming: { kind: 'subpage', titleKey: '称呼', icon: 'user', fallbackBack: { page: 'settings' }, component: NamingSettings },
  proactive: { kind: 'subpage', titleKey: '主动消息', icon: 'sparkle', module: 'proactive', fallbackBack: { page: 'settings' }, component: ProactiveSettingsPage },
  notifications: { kind: 'subpage', titleKey: '通知', icon: 'bell', fallbackBack: { page: 'settings' }, component: Notifications },
  'data-sources': { kind: 'subpage', titleKey: '数据源', icon: 'eye', module: 'ingest', fallbackBack: { page: 'settings' }, component: DataSources },
  model: { kind: 'subpage', titleKey: '模型', icon: 'cpu', fallbackBack: { page: 'settings' }, component: Models },
  permissions: { kind: 'subpage', titleKey: '权限', icon: 'hand', fallbackBack: { page: 'settings' }, component: Permissions },
  'app-lock': { kind: 'subpage', titleKey: '应用锁', icon: 'house-keyhole', module: 'app_lock', fallbackBack: { page: 'settings' }, component: AppLockPage },
  'data-controls': { kind: 'subpage', titleKey: '备份与重置', icon: 'database', module: 'data_controls', fallbackBack: { page: 'settings' }, component: DataControls },
  appearance: { kind: 'subpage', titleKey: '回复偏好', icon: 'reply', fallbackBack: { page: 'settings' }, component: ReplyPreferences },
  'report-issue': { kind: 'subpage', titleKey: '报告问题', icon: 'flag', module: 'data_controls', fallbackBack: { page: 'settings' }, component: ReportIssue },
  // TODO(第二批): About 还在 Settings.tsx 内部（function About），拆成 pages/About.tsx 后换成真组件
  about: { kind: 'subpage', titleKey: '关于', icon: 'info', fallbackBack: { page: 'settings' }, component: SettingsInternalPlaceholder },
  // ---- Core 在 [[subpage]] 里独立登记的子页（不是根页上的一行）：父页是备份与重置
  'import-memory': { kind: 'subpage', titleKey: '把记忆导入 Familiar', module: 'data_controls', fallbackBack: { page: 'settings', q: { p: 'data-controls' } }, component: ImportMemory },
} satisfies Record<SettingsRowKey, SettingsEntrySpec>

/**
 * 2. 仅作为二级子页存在、Core 没登记也没有自己 key 的入口（由别的页面推进入口，不占设置根页的行）
 *    fallbackBack 写静态树上的父页：developer 在关于里，导入记忆 / 法律与隐私在备份与重置里，称呼在设置根页，分享算力在模型里
 */
export const EXTRA_SETTINGS_SUBPAGES = {
  // TODO(第二批): Developer 还在 Settings.tsx 内部（function Developer），拆成 pages/Developer.tsx 后换成真组件
  developer: { kind: 'subpage', titleKey: '开发者选项', fallbackBack: { page: 'settings', q: { p: 'about' } }, component: SettingsInternalPlaceholder },
  legal: { kind: 'subpage', titleKey: '法律与隐私', fallbackBack: { page: 'settings', q: { p: 'data-controls' } }, component: Legal },
  'own-machine': { kind: 'subpage', titleKey: '用我自己的机器', fallbackBack: { page: 'settings' }, component: OwnMachine },
  share: { kind: 'subpage', titleKey: '分享我的算力', fallbackBack: { page: 'settings', q: { p: 'model' } }, component: ShareCompute },
} as const satisfies Record<string, Extract<SettingsEntrySpec, { kind: 'subpage' }>>

/** 3. 全部设置入口：Settings 的 `?p=<key>` 只查这一份，查不到就是已下线 / 不认识的 key → NotFound（绝不画空白或退回根页） */
export const ALL_SETTINGS_ENTRIES: Record<string, SettingsEntrySpec> = {
  ...SETTINGS_ROW_SPECS,
  ...EXTRA_SETTINGS_SUBPAGES,
}

/** 按 ?p=<key> 取条目；只认自己的键（不顺着原型链捡 constructor / toString 之类） */
export function settingsEntry(key: string | null | undefined): SettingsEntrySpec | null {
  if (!key || !Object.hasOwn(ALL_SETTINGS_ENTRIES, key)) return null
  return ALL_SETTINGS_ENTRIES[key]
}

/** 设置根页上要实现的键（Core 行序 + Web 平台支持）：不含只在 [[subpage]] 里登记的子页（import-memory 这类由父页推进入口），
 *  去掉 D7 下线的 admin / diaries / vault / own-machine；生成文件重生成前 naming 还不在键集里，这里补上
 *  （根页上的先后顺序由 Core 的 settings.rows 给，这里只管集合） */
export const SETTINGS_ROOT_ROW_KEYS: readonly string[] = [
  ...(WEB_SETTINGS_ROW_KEYS as readonly string[]).filter((k) => SETTINGS_ROW_IN_ROOT_PAGE[k as WebSettingsRowKey] && !(RETIRED_ROW_KEYS as readonly string[]).includes(k)),
  ...((WEB_SETTINGS_ROW_KEYS as readonly string[]).includes('naming') ? [] : ['naming']),
]

/** Core 声明了、但当前 Web 端不支持的设置行（platforms 不含 web/all）：目前只有 default-assistant（仅 android，产品待确认）。
 *  Web 根页不画它们，深链 ?p=<key> 走 NotFound；端上要「说明为什么不支持」时读这份名单 */
export const CORE_ONLY_SETTINGS_ROWS: readonly CoreOnlySettingsRowKey[] = CORE_ONLY_SETTINGS_ROW_KEYS
