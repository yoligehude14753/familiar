// 设置根页的行与设置项搜索的索引：Settings.tsx 画根页，Search.tsx 的「设置」分组按标题 + 关键词找行。
// 有哪些行、分在哪一组、挂在哪个功能模块上、顺序，都由 Core 的 settings.rows 给（core/src/pam/modules/settings_rows.toml）；这里只留端上自己的东西：
// 本机才知道的显示条件（Mac 壳、应用锁配没配、功能是否已在主栏里）、搜索用的关键词表，以及一份**主包轻量镜像**的行名/图标（下条注释）。
// 放在 lib 里：搜索页在主包里，不能为了索引把整个设置页（及其子页）拉进主包。
// 思路出处：nanoMuse web/src/settings-search.ts（按分区标题 + 分区内的词命中，GPL-3.0-or-later，commit f86708a）
import { appLockConfigured, hasAppLock, isMacShell } from './bridge'
import { lang, t } from './i18n'
import { moduleOn } from './modules'
import { groupLabel, type GroupId } from './moduleGroups'
import { loadPinned, mainBar, NAV_MODULE } from './tabOrder'
import { SETTINGS_ROW_KINDS } from '../generated/settingsRowKeys'

import { useSyncExternalStore } from 'react'
import type { CoreClient } from './client'

export type Row = { key: string; label: string; icon: string; native?: boolean }
// ---- 行名与图标：主包轻量镜像（真源是 lib/settingsRegistry.ts 的 SETTINGS_ROW_SPECS）
// 为什么这里还留一份：Search.tsx / SettingsFrame 在主包里，settingsRegistry import 了全部设置子页（pages/Skills、pages/Connectors…
// 连带 assets/brands/*.svg），从这里回头 import 它会把整叠设置子页拉进首包，node 单测（--module-types 只有 .css）也打包不了 .svg。
// 要做到「一份字面量、两处使用」，得让 settingsRegistry 反过来 import 一个不含页面的行 meta（那是注册表的事，本批不动它）。
// 现状的护栏：本表是端上认识的行；Core 的 settings.rows 里出现、这里没有的行不画（不认识的 key 不显示这一行），
// 这里多出来的 key（Core 已删、端上还留着文案的）也不会被画：根页只画 Core 给的行。
// 图标按 Muse 的语义自绘或取 Lucide（同规则，不用 Meta 素材）：
// 服务插头、权限手、设备手机加眼镜、回复偏好箭头、应用锁带钥匙孔的房子、模型芯片（Bot 用机器人）、备份与重置数据库、报告问题旗子、关于圆圈 i、称呼人形。
// 每行图标不重复（test/settingsRows.test.ts 查），且必须是 Icon.tsx 里有的名字（没有的会回落成「···」）。
// 钱包、安全凭证存储库、账号页这一期不做，不在这里出现（「这一期不做」、F45、F46）。云主机、声音和虚拟形象两个占位行已删（旧链接 ?p=cloud-host / ?p=voice-avatar 回设置根页，DROPPED_P）。
// D7 收口（契约 1）：管理页、日记、密码三行随「主栏与功能 / 日记 / Vault」下线；「用我自己的机器」不再是根页一行（从设备页进）。
const ROW_TEXT_SRC: Record<string, { label: string; icon: string }> = {
  memory: { label: t('记忆'), icon: 'memory' }, // push 进记忆页 #/memory（人物是记忆页里的分区）
  skills: { label: t('技能'), icon: 'tool' }, // 只读技能页（pages/Skills.tsx）
  feed: { label: t('动态'), icon: 'feed' }, // feed / goals / artifacts / workflows 是能移出主栏的功能（Core 标 own_page）：只在功能开着、又不在主栏里时显示，点了直接进那一页
  goals: { label: t('目标'), icon: 'goal' },
  artifacts: { label: t('产物'), icon: 'artifact' },
  workflows: { label: t('工作流'), icon: 'list' },
  devices: { label: t('设备'), icon: 'device-glasses' }, // 手机、电脑是助理的手脚（settings-devices）
  connectors: { label: t('服务'), icon: 'plug' },
  bots: { label: t('Bot'), icon: 'assistant' }, // 多 Bot（bots 模块，collab §3.2）：模块关着不显示
  naming: { label: t('称呼'), icon: 'user' }, // 首次引导问过的两个名字和三个一键问题（components/Naming，契约 1 里唯一用 'user' 图标的行）
  proactive: { label: t('主动消息'), icon: 'sparkle' }, // 什么时候找你、想收到哪些（proactive-ui，ProactiveSettingsPage）
  notifications: { label: t('通知'), icon: 'bell' }, // 推到系统通知的事（settings-notify-appearance）
  'data-sources': { label: t('数据源'), icon: 'eye' }, // 我在读什么：每个来源的进度、读取开关、删除读到的内容（ingest 模块，pages/DataSources.tsx）
  model: { label: t('模型'), icon: 'cpu' }, // 平台模型 + 自己的 API key（R24，pages/Models.tsx），每个来源的思考模式 / 识图在来源编辑页
  'own-machine': { label: t('用我自己的机器'), icon: 'monitor' }, // 用自己的机器当运行主机（pages/OwnMachine.tsx，自带页头）：不再占根页一行，从设备页「切换主机」进
  permissions: { label: t('权限'), icon: 'hand' }, // 浏览器里也显示：「记住的选择」三端都有，本机能力段只在原生壳里出现
  'app-lock': { label: t('应用锁'), icon: 'house-keyhole' }, // app-lock：原生壳声明 app_lock 能力才显示（hasAppLock）
  'data-controls': { label: t('备份与重置'), icon: 'database' }, // 下载你的数据、恢复、重置（pages/DataControls.tsx，F55）；旧名「数据控制」仍能搜到（WORDS）
  appearance: { label: t('回复偏好'), icon: 'reply' }, // 沿用 Core 的行键，已有链接仍可打开产出与发送偏好
  'report-issue': { label: t('报告问题'), icon: 'flag' }, // 只存在这台电脑上（pages/DataControls.tsx，F55）
  about: { label: t('关于'), icon: 'info' },
}

/** 镜像 → 对外导出的行名表（顺序同 Core 给的 sections，这里只负责 key → 行名 / 图标） */
export const ROW_TEXT: Record<string, { label: string; icon: string }> = { ...ROW_TEXT_SRC }

/** Core 的同一份契约摊成按 string 取（生成文件的键是联合类型，业务侧 key 是 string） */
const ROW_KINDS: Record<string, string> = { ...SETTINGS_ROW_KINDS }

// ---- Core 给的行定义（settings.rows）：{sections:[{id, rows:[{key, section, module?, native_only?, own_page?}]}], subpages:[{key, module}]}，缓存一份让下次打开先有东西画
export type RowDef = { key: string; section: string; module?: string; native_only?: boolean; own_page?: boolean }
export type RowsDoc = { sections: { id: string; rows: RowDef[] }[]; subpages: { key: string; module: string }[] }
export const ROWS_KEY = 'pam.settings.rows'
const EMPTY: RowsDoc = { sections: [], subpages: [] }
// 内置默认行清单：settings.rows 从没拿到过（连不上 / 超时 / 旧 Core）时设置根页也有完整的行，「设备」（退出登录 / 换地址）永远进得去。
// 必须和 proto/fixtures/structured_lists/settings_rows.json（= core/.../settings_rows.toml）逐项一致：test/settingsRows.test.ts 锁住，改一边不改另一边变红。
export const DEFAULT_ROWS: RowsDoc = {
  sections: [
    { id: 'main', rows: [
      { key: 'memory', section: 'main' },
      { key: 'skills', section: 'main', module: 'skills' },
      { key: 'artifacts', section: 'main', own_page: true },
      { key: 'connectors', section: 'main', module: 'connectors' },
      { key: 'feed', section: 'main', module: 'feed', own_page: true },
      { key: 'goals', section: 'main', module: 'goals', own_page: true },
      { key: 'workflows', section: 'main', module: 'workflows', own_page: true },
    ] },
    { id: 'models', rows: [
      { key: 'model', section: 'models' },
      { key: 'devices', section: 'models' },
      { key: 'bots', section: 'models', module: 'bots' },
      { key: 'default-assistant', section: 'models', module: 'default_assistant' },
    ] },
    { id: 'preferences', rows: [
      { key: 'naming', section: 'preferences' },
      { key: 'appearance', section: 'preferences' },
      { key: 'proactive', section: 'preferences', module: 'proactive' },
      { key: 'notifications', section: 'preferences' },
    ] },
    { id: 'security', rows: [
      { key: 'data-sources', section: 'security', module: 'ingest' },
      { key: 'permissions', section: 'security' },
      { key: 'app-lock', section: 'security', module: 'app_lock', native_only: true },
      { key: 'data-controls', section: 'security', module: 'data_controls' },
    ] },
    { id: 'about', rows: [
      { key: 'report-issue', section: 'about', module: 'data_controls' },
      { key: 'about', section: 'about' },
    ] },
  ],
  subpages: [{ key: 'import-memory', module: 'data_controls' }],
}
type Store = { getItem(k: string): string | null; setItem(k: string, v: string): void }

/** 只收形状对的：sections 里每组有 id 和 rows，每行有字符串 key；其余丢掉。整个不是对象 → null */
export function cleanRows(v: unknown): RowsDoc | null {
  if (!v || typeof v !== 'object' || !Array.isArray((v as RowsDoc).sections)) return null
  const sections = (v as RowsDoc).sections.flatMap((s) => s && typeof s.id === 'string' && Array.isArray(s.rows)
    ? [{ id: s.id, rows: s.rows.filter((r) => r && typeof r.key === 'string').map((r) => ({ key: r.key, section: s.id, module: typeof r.module === 'string' ? r.module : undefined, native_only: r.native_only === true, own_page: r.own_page === true })) }] : [])
  const subpages = Array.isArray((v as RowsDoc).subpages) ? (v as RowsDoc).subpages.filter((x) => x && typeof x.key === 'string' && typeof x.module === 'string') : []
  return { sections, subpages }
}

/** 根页真正用的行定义：拿到过（含缓存）就用，没拿到用内置；「设备」行（退出登录 / 换地址入口）无论如何都在 */
export function effectiveRows(doc: RowsDoc): RowsDoc {
  const base = doc.sections.some((s) => s.rows.length) ? doc : cleanRows(DEFAULT_ROWS)!
  if (base.sections.some((s) => s.rows.some((r) => r.key === 'devices'))) return base
  const dev: RowDef = { key: 'devices', section: 'models' } // 兜底分区是「模型与设备」（契约 1）：设备本来就在这一组
  return { ...base, sections: base.sections.some((s) => s.id === 'models')
    ? base.sections.map((s) => (s.id === 'models' ? { ...s, rows: [dev, ...s.rows] } : s))
    : [{ id: 'models', rows: [dev] }, ...base.sections] }
}

/** 行定义的状态（可注入 storage，单测见 test/settingsRows.test.ts） */
export function createRowsStore(storage: Store | null) {
  let doc: RowsDoc = EMPTY
  let memo: { from: RowsDoc; out: RowsDoc } | null = null // 同一份输入给同一个引用（useSyncExternalStore 要求）
  const cached = (d: RowsDoc) => { if (!memo || memo.from !== d) memo = { from: d, out: effectiveRows(d) }; return memo.out }
  try { const raw = storage?.getItem(ROWS_KEY); const v = raw ? cleanRows(JSON.parse(raw)) : null; if (v) doc = v } catch { /* 缓存坏了：当没有 */ }
  const subs = new Set<() => void>()
  return {
    get: () => cached(doc),
    replace(v: unknown) {
      const d = cleanRows(v)
      if (!d) return
      doc = d
      try { storage?.setItem(ROWS_KEY, JSON.stringify(doc)) } catch { /* 存不上就算了 */ }
      subs.forEach((f) => f())
    },
    subscribe(f: () => void) { subs.add(f); return () => { subs.delete(f) } },
  }
}
const store = createRowsStore((() => { try { return typeof localStorage !== 'undefined' ? localStorage : null } catch { return null } })())
/** 单测用：直接换行定义 */
export const rowsStore = store
const attached = new WeakSet<CoreClient>()
/** 挂到连接上（main.tsx 里和 attachModules 一起）：每次连上拉一次 settings.rows；断线、超时留着缓存 */
export function attachSettingsRows(c: CoreClient) {
  if (attached.has(c)) return
  attached.add(c)
  c.on((e) => { if (e.event === '_connected') c.request<unknown>('settings.rows', {}).then((r) => store.replace(r), () => {}) })
}
/** 设置页、分栏、搜索页用：行定义变了重画 */
export const useRowDefs = (): RowsDoc => useSyncExternalStore(store.subscribe, store.get)

export type Section = { id: string; title: string; rows: Row[] }
/** 分组显示名（契约 1 的 15 项 5 组）：Core 的五个分区 id → 界面固定组名。
 *  设置根页、侧栏目录、搜索共用这一处，别各写一份；映射只在本文件（Core 的 moduleGroups / REGISTRY 的 group= 不参与）。
 *  旧 Core / 缓存里的老分区 id（assistant、background、sources、appearance）照 moduleGroups 的老组名显示，不留空标题 */
const SECTION_TITLE: Record<string, string> = {
  main: t('主功能'),
  models: t('模型与设备'),
  preferences: t('提醒与偏好'),
  security: t('数据与权限'),
  about: t('关于'),
}
export const sectionTitle = (id: string): string => SECTION_TITLE[id] ?? groupLabel(id as GroupId)
/** 纯函数：行定义 → 带行名和图标的分组（端上没有这个 key 的文案 = 不认识，这一行不出；空组不出）。组名见 sectionTitle */
export function sectionsOf(d: RowsDoc): Section[] {
  return d.sections.map((s) => ({
    id: s.id, title: sectionTitle(s.id),
    rows: s.rows.flatMap((r) => (ROW_TEXT[r.key] ? [{ key: r.key, ...ROW_TEXT[r.key], native: r.native_only === true }] : [])),
  })).filter((s) => s.rows.length)
}
const defs = (): RowDef[] => store.get().sections.flatMap((s) => s.rows)
/** 能移出主栏的功能的行（Core 标 own_page）：点了直接进那一页（#/feed …），不进设置子页；功能在主栏里时不显示（同一个功能不常驻两个入口）。
 *  根页列表、桌面分栏左侧、设置项搜索三处都按它；记忆、技能、管理是设置自己的入口（Core 的 kind 也是 own_page，但它们不是「能移出主栏的功能」），不标，照旧常驻。
 *  kind 取自生成的 Core 契约（SETTINGS_ROW_KINDS，和 settingsRegistry 的 kind 是同一份，注册表契约测试钉住两者一致） */
const SETTINGS_OWN_ENTRIES = new Set(['memory', 'skills'])
export const isOwnPage = (key: string) => ROW_KINDS[key] === 'own_page' && !SETTINGS_OWN_ENTRIES.has(key)
const navOn = (p: string) => !NAV_MODULE[p] || moduleOn(NAV_MODULE[p])
const inMainBar = (key: string) => mainBar(loadPinned(), navOn).bar.some((n) => n.page === key)
// 设置行 / 子页 -> 所属功能模块（docs/design/modules.md）：关着时行不显示，直接进子页显示「此功能已关闭」；行和子页的模块都来自 Core
const moduleOf = (key: string): string | undefined => defs().find((r) => r.key === key)?.module ?? store.get().subpages.find((x) => x.key === key)?.module
// 模型那一行不跟 model_sources 模块藏：模块关了也要能进来看现在用的是什么、把它打开（G-D26-20，Core 的 model 行不挂模块）
// 应用锁例外：模块关了、这台设备的锁还开着时照常显示（进去解锁后自己关，别的设备关模块解除不了）
export const rowOn = (key: string) => { const m = moduleOf(key); return !m || moduleOn(m) || (key === 'app-lock' && appLockConfigured()) }

/** 根页显示的分组：模块开着、原生专属的只在原生壳里、能放主栏的功能已在主栏里就不显示。
 *  「记忆、技能、管理照常常驻」这条不在这里判：isOwnPage 已经把这三个排除在外（见上面的 SETTINGS_OWN_ENTRIES） */
const shown = (r: Row) => rowOn(r.key) && (!r.native || isMacShell()) && (r.key !== 'app-lock' || hasAppLock()) && !(isOwnPage(r.key) && inMainBar(r.key))
/** 根页显示的分组（带组名）：空组不出 */
export const visibleSections = (): Section[] => sectionsOf(store.get()).map((s) => ({ ...s, rows: s.rows.filter(shown) })).filter((s) => s.rows.length)
export const visibleGroups = () => visibleSections().map((s) => s.rows)

// 每个设置子页里有什么（子页的小标题、开关名、常见叫法），只用来搜；中英文各一份，不进 i18n 表
// 契约 1：行改名后旧名照旧能搜到（「数据控制」「用我自己的机器」「服务器」「Agent Computer」「SSH」），
// 用户记的是老名字，不能因为改了行名就搜不着
const WORDS: Record<string, { zh: string[]; en: string[] }> = {
  connectors: { zh: ['通讯录', '连接', '授权登录'], en: ['contacts', 'connect', 'sign in'] },
  permissions: { zh: ['授权', '记住的选择', '审批', '麦克风', '定位', '相机', '辅助功能'], en: ['grant', 'remembered choices', 'approval', 'microphone', 'location', 'camera', 'accessibility'] },
  // 设备页现在是「运行主机」的入口（页头「运行主机（Agent Computer）」）：老名字「用我自己的机器」「服务器」「SSH」都在这里能搜到
  devices: { zh: ['配对', '手机', '电脑', 'Mac', '离线', '重命名', '用我自己的机器', '服务器', 'Agent Computer', '常开主机', 'SSH'], en: ['pair', 'phone', 'computer', 'mac', 'offline', 'rename', 'own machine', 'server', 'agent computer', 'ssh'] },
  model: { zh: ['API key', '密钥', '模型来源', '算力', '分享算力', 'DeepSeek', 'OpenAI'], en: ['api key', 'model source', 'provider', 'compute', 'share compute', 'deepseek', 'openai'] },
  notifications: { zh: ['推送', '弹窗', '安静时段', '免打扰'], en: ['push', 'alert', 'quiet hours', 'do not disturb'] },
  proactive: { zh: ['主动', '找你', '频率', '想收到哪些', '巡检消息'], en: ['proactive', 'reach out', 'frequency', 'what to receive', 'message patrol'] },
  naming: { zh: ['称呼', '名字', '怎么叫你', '头像'], en: ['name', 'nickname', 'what to call you', 'avatar'] },
  appearance: { zh: ['产出偏好', '卡片', '文档', '回复过程中再发消息', '排队', '插入'], en: ['reply preferences', 'output preference', 'cards', 'documents', 'send while replying', 'queue', 'insert'] },
  'app-lock': { zh: ['密码', '面容', '指纹', '锁定', 'Touch ID'], en: ['passcode', 'face id', 'fingerprint', 'lock', 'touch id'] },
  memory: { zh: ['记住', '关于你', '人物', '忘记', '长期记忆'], en: ['remember', 'about you', 'people', 'forget', 'long-term memory'] },
  'data-sources': { zh: ['截图', '照片', '浏览记录', '读取', '正在读', '删除读到的内容'], en: ['screenshots', 'photos', 'browsing history', 'reading', 'delete what was read'] },
  skills: { zh: ['技能', '做法'], en: ['skill', 'how-to'] },
  feed: { zh: ['动态', '新闻', '每天读'], en: ['feed', 'news', 'daily reading'] },
  goals: { zh: ['目标', '长期', '推进'], en: ['goal', 'long-term', 'progress'] },
  artifacts: { zh: ['产物', '文档', '文件', '做好的'], en: ['artifact', 'document', 'file'] },
  workflows: { zh: ['工作流', '运行记录', '流程'], en: ['workflow', 'runs', 'pipeline'] },
  bots: { zh: ['机器人', '群聊', '角色'], en: ['bot', 'group chat', 'persona'] },
  'data-controls': {
    zh: ['数据控制', '导出', '下载你的数据', '备份', '恢复', '导入', '重置', '清空', '法律与隐私'],
    en: ['data controls', 'export', 'download your data', 'backup', 'restore', 'import', 'reset', 'erase', 'Legal & privacy'],
  },
  'report-issue': { zh: ['反馈', '问题', 'bug', '日志'], en: ['feedback', 'problem', 'bug', 'logs'] },
  about: { zh: ['版本', '更新', '许可', '开发者选项'], en: ['version', 'update', 'license', 'developer options'] },
}

/** 子页里第一个含 word 的文字所在元素（搜索跳进来时高亮它）；关键词是常见叫法，页上不一定有原字，找不到返回 null */
export function findHit(root: Node, word: string): Element | null {
  const w = norm(word)
  if (!w) return null
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  for (let n = walk.nextNode(); n; n = walk.nextNode()) if (norm(n.textContent || '').includes(w)) return n.parentElement
  return null
}

export type SettingsHit = { key: string; label: string; icon: string; word?: string }
const norm = (s: string) => s.normalize('NFKC').toLowerCase().trim()
/** 搜设置项：行标题命中排前，其次关键词命中（第二行写命中的词）；只给根页上看得见的行 */
export function searchSettings(query: string, l: string = lang): SettingsHit[] {
  const q = norm(query)
  if (!q) return []
  const byTitle: SettingsHit[] = [], byWord: SettingsHit[] = []
  for (const r of visibleGroups().flat()) {
    if (norm(r.label).includes(q)) { byTitle.push({ key: r.key, label: r.label, icon: r.icon }); continue }
    const w = (WORDS[r.key]?.[l === 'en' ? 'en' : 'zh'] ?? []).find((x) => norm(x).includes(q) || (q.length >= 2 && q.includes(norm(x))))
    if (w) byWord.push({ key: r.key, label: r.label, icon: r.icon, word: w })
  }
  return [...byTitle, ...byWord]
}
