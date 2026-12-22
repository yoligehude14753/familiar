// GENERATED，勿手改：由 web/scripts/gen_settings_keys.py 从 core/src/pam/modules/settings_rows.toml 生成。
// 重新生成：cd web && npm run gen:settings（加/删设置行 → 改 toml → 重跑；--check 只校验是否过期）。
// 为什么生成：Core 拥有设置行的结构与平台真源（key / section / module / kind / platforms），端上只留行名和图标；
// 这里把 key 变成联合类型，web/src/lib/settingsRegistry.ts 用 Record<WebSettingsRowKey, …> 编译期穷举，
// 新增一行漏配端上就直接编译报错（UI 根治 spec §4.1，根治 F-01 入口静默丢失 / F-07 空壳页）。

/** 这一行点进去是什么：subpage = 设置内子页（#/settings?p=<key>）；own_page = 它自己有一整页，?p=<key> 要 replace 过去 */
export type SettingsRowKind = 'subpage' | 'own_page'

/** Core 声明的全部设置行 key（含当前端不支持的平台行） */
export type CoreSettingsRowKey = 'memory' | 'skills' | 'artifacts' | 'connectors' | 'feed' | 'goals' | 'workflows' | 'model' | 'devices' | 'bots' | 'default-assistant' | 'naming' | 'appearance' | 'proactive' | 'notifications' | 'data-sources' | 'permissions' | 'app-lock' | 'data-controls' | 'report-issue' | 'about' | 'import-memory'

/** 同一份键的运行时数组：顺序 = Core 的显示顺序（根页按它排行，契约测试按它比对） */
export const CORE_SETTINGS_ROW_KEYS = [
  'memory',
  'skills',
  'artifacts',
  'connectors',
  'feed',
  'goals',
  'workflows',
  'model',
  'devices',
  'bots',
  'default-assistant',
  'naming',
  'appearance',
  'proactive',
  'notifications',
  'data-sources',
  'permissions',
  'app-lock',
  'data-controls',
  'report-issue',
  'about',
  'import-memory',
] as const

/** Web 端要实现的设置行 key：toml 里 platforms 含 'web' 或 'all'（缺省视为 ['all']） */
export type WebSettingsRowKey = 'memory' | 'skills' | 'artifacts' | 'connectors' | 'feed' | 'goals' | 'workflows' | 'model' | 'devices' | 'bots' | 'naming' | 'appearance' | 'proactive' | 'notifications' | 'data-sources' | 'permissions' | 'app-lock' | 'data-controls' | 'report-issue' | 'about' | 'import-memory'

export const WEB_SETTINGS_ROW_KEYS = [
  'memory',
  'skills',
  'artifacts',
  'connectors',
  'feed',
  'goals',
  'workflows',
  'model',
  'devices',
  'bots',
  'naming',
  'appearance',
  'proactive',
  'notifications',
  'data-sources',
  'permissions',
  'app-lock',
  'data-controls',
  'report-issue',
  'about',
  'import-memory',
] as const

/** Core 声明了、但 platforms 不含 web/all 的行：Web 注册表里不出现，由对应原生端实现（契约测试据此说明「Core 声明了、Web 不支持」） */
export type CoreOnlySettingsRowKey = Exclude<CoreSettingsRowKey, WebSettingsRowKey>
export const CORE_ONLY_SETTINGS_ROW_KEYS: readonly CoreOnlySettingsRowKey[] = [
  'default-assistant',
]

/** 每行的平台（toml 原样，缺省已补成 ['all']） */
export const SETTINGS_ROW_PLATFORMS: Record<CoreSettingsRowKey, readonly string[]> = {
  'memory': ['all'],
  'skills': ['all'],
  'artifacts': ['all'],
  'connectors': ['all'],
  'feed': ['all'],
  'goals': ['all'],
  'workflows': ['all'],
  'model': ['all'],
  'devices': ['all'],
  'bots': ['all'],
  'default-assistant': ['android'],
  'naming': ['all'],
  'appearance': ['all'],
  'proactive': ['all'],
  'notifications': ['all'],
  'data-sources': ['all'],
  'permissions': ['all'],
  'app-lock': ['all'],
  'data-controls': ['all'],
  'report-issue': ['all'],
  'about': ['all'],
  'import-memory': ['all'],
}

/** 每行的形态（决定 ?p=<key> 是重定向到整页还是画子页） */
export const SETTINGS_ROW_KINDS: Record<CoreSettingsRowKey, SettingsRowKind> = {
  'memory': 'own_page',
  'skills': 'subpage',
  'artifacts': 'own_page',
  'connectors': 'subpage',
  'feed': 'own_page',
  'goals': 'own_page',
  'workflows': 'own_page',
  'model': 'subpage',
  'devices': 'subpage',
  'bots': 'subpage',
  'default-assistant': 'subpage',
  'naming': 'subpage',
  'appearance': 'subpage',
  'proactive': 'subpage',
  'notifications': 'subpage',
  'data-sources': 'subpage',
  'permissions': 'subpage',
  'app-lock': 'subpage',
  'data-controls': 'subpage',
  'report-issue': 'subpage',
  'about': 'subpage',
  'import-memory': 'subpage',
}

/** 每行所在的分区 id（main / assistant / …；只在 [[subpage]] 里的子页记作 ''，根页不画它们） */
export const SETTINGS_ROW_SECTIONS: Record<CoreSettingsRowKey, string> = {
  'memory': 'main',
  'skills': 'main',
  'artifacts': 'main',
  'connectors': 'main',
  'feed': 'main',
  'goals': 'main',
  'workflows': 'main',
  'model': 'models',
  'devices': 'models',
  'bots': 'models',
  'default-assistant': 'models',
  'naming': 'preferences',
  'appearance': 'preferences',
  'proactive': 'preferences',
  'notifications': 'preferences',
  'data-sources': 'security',
  'permissions': 'security',
  'app-lock': 'security',
  'data-controls': 'security',
  'report-issue': 'about',
  'about': 'about',
  'import-memory': '',
}

/** 这一行是不是设置根页上的一行（false = 只在 [[subpage]] 里，是别的页面的子页） */
export const SETTINGS_ROW_IN_ROOT_PAGE: Record<CoreSettingsRowKey, boolean> = {
  'memory': true,
  'skills': true,
  'artifacts': true,
  'connectors': true,
  'feed': true,
  'goals': true,
  'workflows': true,
  'model': true,
  'devices': true,
  'bots': true,
  'default-assistant': true,
  'naming': true,
  'appearance': true,
  'proactive': true,
  'notifications': true,
  'data-sources': true,
  'permissions': true,
  'app-lock': true,
  'data-controls': true,
  'report-issue': true,
  'about': true,
  'import-memory': false,
}
