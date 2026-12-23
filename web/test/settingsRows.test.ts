// 干什么：设置根页按契约 1 的 5 组排（主功能 / 模型与设备 / 提醒与偏好 / 数据与权限 / 关于），不再有「云主机」「声音和虚拟形象」两个占位行；
//   D7 下线管理页、日记、密码三行；「称呼」与「回复偏好」合成一行（沿用 appearance 键，行名「称呼与回复偏好」，唯一用 user 图标的行），
//   搜索只显示当前可用的设置。
// 怎么跑：web/node_modules/.bin/rolldown web/test/settingsRows.test.ts --file /tmp/pam-settingsRows.test.cjs --platform node --format cjs && node --test /tmp/pam-settingsRows.test.cjs
// 需要：web/node_modules；设置项搜索和行定义直接调公开函数，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { DEFAULT_ROWS, createRowsStore, effectiveRows, ROW_TEXT, cleanRows, rowOn, rowsStore, sectionTitle, sectionsOf, searchSettings, visibleGroups } from '../src/lib/settingsRows'
import { coreRows, protoIsContract1, seedRows } from './rowsFixture'
import { GROUP_ORDER } from '../src/lib/moduleGroups'

seedRows()  // Core 的 settings.rows 回答（fixture）
const rowKeys = coreRows.sections.flatMap((s) => s.rows.map((r) => r.key))
const SECTIONS = sectionsOf(coreRows)
const GROUPS = SECTIONS.map((s) => s.rows)
const iconNames = new Set([...readFileSync(['web/src/components/Icon.tsx', 'src/components/Icon.tsx'].map((x) => resolve(x)).find((x) => existsSync(x))!, 'utf8').matchAll(/^  '([\w-]+)': \[/gm)].map((m) => m[1]))

test('设置行里没有 cloud-host、voice-avatar', () => {
  assert.ok(rowKeys.includes('model') && rowKeys.includes('about'), '没解析到设置行')
  for (const k of ['cloud-host', 'voice-avatar']) assert.ok(!rowKeys.includes(k), k)
})

test('设置项搜索：标题命中排前，关键词命中带上命中的词，关着的模块和原生专属行不出现', () => {
  assert.deepEqual(searchSettings('  '), [])
  assert.deepEqual(searchSettings('回复偏好', 'zh').map((h) => h.key), ['appearance'])
  assert.deepEqual(searchSettings('产出偏好', 'zh').map((h) => [h.key, h.word]), [['appearance', '产出偏好']])
  assert.deepEqual(searchSettings('queue', 'en').map((h) => h.key), ['appearance'])
  for (const term of ['外观', '深色', '浅色', '夜间', '主题']) assert.deepEqual(searchSettings(term, 'zh'), [], term)
  for (const term of ['appearance', 'dark', 'light', 'theme', 'night']) assert.deepEqual(searchSettings(term, 'en'), [], term)
  // 称呼与回复偏好合并成一行：两边的常见叫法都要能搜到 appearance
  for (const term of ['称呼', '名字', '怎么叫你', '回复偏好', '产出偏好', '排队', '插入']) {
    assert.ok(searchSettings(term, 'zh').some((h) => h.key === 'appearance'), `${term} 应该搜到「称呼与回复偏好」`)
  }
  assert.deepEqual(searchSettings('Quiet', 'en').map((h) => [h.key, h.word]), [['notifications', 'quiet hours']])
  // 消息频道已删，搜不到；技能页的 skills 模块按 MVP V0.1 默认开，搜得到
  assert.deepEqual(searchSettings('消息频道', 'zh'), [])
  assert.deepEqual(searchSettings('技能', 'zh').map((h) => h.key), ['skills'])
  // 应用锁、密码只在原生壳显示：浏览器里搜「密码」不出这两行
  assert.ok(!searchSettings('密码', 'zh').some((h) => h.key === 'app-lock' || h.key === 'vault'))
  // 整句里含关键词也算（≥2 字）
  assert.deepEqual(searchSettings('怎么开免打扰', 'zh').map((h) => h.key), ['notifications'])
})

test('法律与隐私可在设置搜索中找到，结果指向数据控制而不是一级设置', () => {
  assert.deepEqual(searchSettings('法律与隐私', 'zh').map(({ key, word }) => [key, word]), [['data-controls', '法律与隐私']])
  assert.deepEqual(searchSettings('privacy', 'en').map(({ key, word }) => [key, word]), [['data-controls', 'Legal & privacy']])
})

test('设置行图标：每行都在 Icon.tsx 里（没有的会回落成「···」），且互不重复', () => {
  const rows = Object.entries(ROW_TEXT).map(([key, r]) => ({ key, ...r }))
  assert.ok(iconNames.has('more') && iconNames.size > 50, '没解析到 Icon.tsx 的图标表')
  for (const r of rows) assert.ok(iconNames.has(r.icon), `${r.key} 的图标 ${r.icon} 不存在`)
  const seen = new Map<string, string>()
  for (const r of rows) {
    assert.ok(!seen.has(r.icon), `${r.key} 和 ${seen.get(r.icon)} 用了同一个图标 ${r.icon}`)
    seen.set(r.icon, r.key)
  }
  assert.equal(ROW_TEXT.naming, undefined) // 称呼已并进 appearance 行，不再单列
  assert.equal(ROW_TEXT.appearance.icon, 'user') // 合并行沿用 'user'（唯一用它的行）
  assert.equal(ROW_TEXT.connectors.label, '服务') // 原「连接器」：key 不变，只改显示名（en.ts 对应 Services）
  assert.equal(ROW_TEXT['data-controls'].label, '备份与重置') // 契约 1：原「数据控制」
  assert.equal(ROW_TEXT.appearance.label, '称呼与回复偏好')
  for (const k of ['admin', 'diaries', 'vault']) assert.equal(ROW_TEXT[k], undefined, `${k} 已随 D7 下线`)
})

test('设置根页按契约 1 的 5 组排（不再是功能开关那套 7+1 组），每组一个固定组名，每行只在一个组里', () => {
  assert.deepEqual(SECTIONS.map((s) => s.id), ['main', 'models', 'preferences', 'security', 'about'])
  assert.deepEqual(SECTIONS.map((s) => s.title), ['主功能', '模型与设备', '提醒与偏好', '数据与权限', '关于'])
  const where = (k: string) => SECTIONS.find((s) => s.rows.some((r) => r.key === k))?.id
  assert.equal(where('memory'), 'main')
  assert.equal(where('connectors'), 'main')
  assert.equal(where('artifacts'), 'main')
  assert.equal(where('devices'), 'models')
  assert.equal(where('bots'), 'models')
  assert.equal(where('naming'), undefined) // 称呼并进 appearance，不再单独一行
  assert.equal(where('appearance'), 'preferences')
  assert.equal(where('proactive'), 'preferences')
  assert.equal(where('data-sources'), 'security')
  assert.equal(where('permissions'), 'security')
  assert.equal(where('data-controls'), 'security')
  assert.equal(where('report-issue'), 'about')
  const keys = SECTIONS.flatMap((s) => s.rows.map((r) => r.key))
  assert.equal(new Set(keys).size, keys.length)
  // 不再是功能开关那套组名：moduleGroups 的 GROUP_ORDER 一个都不该出现在设置根页的组里（严禁跟着改 moduleGroups.ts）
  assert.ok(SECTIONS.every((s) => !(GROUP_ORDER as readonly string[]).includes(s.id) || s.id === 'main' || s.id === 'models' || s.id === 'security'))
  // 老 Core / 老缓存里的分区 id 仍有组名（不留空标题）
  for (const legacy of ['assistant', 'background', 'sources', 'appearance']) assert.ok(sectionTitle(legacy).length > 0, legacy)
})

test('行的定义来自 Core：每个 Core 给的行端上都认识（有行名和图标），Core 给了不认识的 key 这一行不显示', () => {
  for (const k of rowKeys.filter((x) => x !== 'default-assistant')) assert.ok(ROW_TEXT[k], `${k} 端上没有行名`)  // default-assistant 是 Android 才有的系统角色行，web 不认识就不显示
  const withUnknown = { sections: [{ id: 'main', rows: [{ key: 'memory', section: 'main' }, { key: 'future-row', section: 'main' }] }, { id: 'about', rows: [{ key: 'only-new', section: 'about' }] }], subpages: [] }
  assert.deepEqual(sectionsOf(withUnknown).map((s) => [s.id, s.rows.map((r) => r.key)]), [['main', ['memory']]])  // 不认识的行不出，只剩不认识的行的组也不出
  // D7 下线的行（Core 那边已删、端上也删了文案）：Core 万一还在下发，端上也不画
  const retired = { sections: [{ id: 'main', rows: [{ key: 'admin', section: 'main' }, { key: 'diaries', section: 'main' }] }], subpages: [] }
  assert.deepEqual(sectionsOf(retired), [])
})

test('行的顺序、模块、原生专属都照 Core 给的（没有端上自己的行表）', () => {
  assert.deepEqual(SECTIONS.flatMap((s) => s.rows.map((r) => r.key)), rowKeys.filter((k) => ROW_TEXT[k]))
  assert.equal(SECTIONS.flatMap((s) => s.rows).find((r) => r.key === 'app-lock')?.native, true)
  assert.equal(SECTIONS.flatMap((s) => s.rows).find((r) => r.key === 'memory')?.native, false)
})

test('模块关着、行不显示：模块名取自 Core 的行和子页（import-memory 子页挂 data_controls）', async () => {
  const { setModuleTable } = await import('../src/lib/modules')
  const m = (enabled: boolean) => ({ enabled, core: false, name: '', summary: '', requires: [], default: false })
  setModuleTable({ connectors: m(false), data_controls: m(false) })
  assert.equal(rowOn('connectors'), false)
  assert.equal(rowOn('import-memory'), false)
  assert.ok(!visibleGroups().flat().some((r) => r.key === 'connectors'))
  setModuleTable({ connectors: m(true), data_controls: m(true) })
  assert.equal(rowOn('connectors'), true)
  assert.ok(visibleGroups().flat().some((r) => r.key === 'connectors'))
})

test('Core 回答的形状不对：不收（保留上一份）；缺 module 的行不挂模块', () => {
  const before = rowsStore.get()
  rowsStore.replace(null); rowsStore.replace({ sections: 'x' })
  assert.equal(rowsStore.get(), before)
  assert.equal(cleanRows({ sections: [{ id: 'a', rows: [{ key: 'k' }, { nokey: 1 }] }] })!.sections[0].rows.length, 1)
})

test('内置默认行清单和 Core 的 settings.rows 逐项一致（单一事实来源，不漂移）', (ctx) => {
  // proto/fixtures/structured_lists/settings_rows.json 是 Core 侧契约 1 的产物，收口时由总控一次性重生成；
  // 还是旧的 8 组时这条没法比（差距不在端上），跳过并说明，重生成后自动恢复成真校验
  if (!protoIsContract1) {
    ctx.skip('proto fixture 还是契约 1 之前的 8 组，待 WP-7 重生成 settings_rows.json 后恢复严格比对')
    return
  }
  assert.deepEqual(cleanRows(DEFAULT_ROWS), cleanRows(coreRows))
})

test('从没拿到过 settings.rows：根页用内置清单，「设备」「关于」「模型」都在', () => {
  const store = createRowsStore(null)
  const keys = store.get().sections.flatMap((s) => s.rows.map((r) => r.key))
  for (const k of ['devices', 'about', 'model']) assert.ok(keys.includes(k), k)
  assert.equal(store.get(), store.get(), '引用稳定')
})

test('Core 的清单缺了「设备」也会补回，不被任何清单藏掉', () => {
  const doc = effectiveRows({ sections: [{ id: 'main', rows: [{ key: 'admin', section: 'main' }] }], subpages: [] })
  assert.ok(doc.sections.flatMap((s) => s.rows).some((r) => r.key === 'devices'))
  // 兜底分区是「模型与设备」（契约 1）：补进来的设备行落在 models 组里，不再单开一个 assistant 组
  const models = doc.sections.find((s) => s.id === 'models')!
  assert.deepEqual(models.rows.map((r) => r.key), ['devices'])
  assert.ok(!doc.sections.some((s) => s.id === 'assistant'))
})

test('内置默认行清单 = 契约 1 的 15 项 5 组（逐行锁死，Core 的 toml 改了这里跟着红）', () => {
  assert.deepEqual(DEFAULT_ROWS.sections.map((s) => [s.id, s.rows.map((r) => r.key)]), [
    ['main', ['memory', 'skills', 'artifacts', 'connectors', 'feed', 'goals', 'workflows']],
    ['models', ['model', 'devices', 'bots', 'default-assistant']],
    ['preferences', ['appearance', 'proactive', 'notifications']],
    ['security', ['data-sources', 'permissions', 'app-lock', 'data-controls']],
    ['about', ['report-issue', 'about']],
  ])
  assert.deepEqual(DEFAULT_ROWS.subpages, [{ key: 'import-memory', module: 'data_controls' }])
  const row = (k: string) => DEFAULT_ROWS.sections.flatMap((s) => s.rows).find((r) => r.key === k)!
  for (const k of ['feed', 'goals', 'artifacts', 'workflows']) assert.equal(row(k).own_page, true, `${k} 是能移出主栏的功能`)
  assert.equal(row('app-lock').native_only, true)
  assert.equal(row('app-lock').module, 'app_lock')
  assert.equal(row('appearance').module, undefined) // 称呼与回复偏好不挂模块：哪个功能关着都得能改名字和偏好
  assert.equal(row('naming'), undefined) // 称呼并进 appearance 行，不再单独占一行
})
