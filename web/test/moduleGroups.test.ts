// 干什么：功能开关分组（T-524，11-12 改 B 方案）的单测：按 Core 的 group 分用途组、默认关的进实验组、旧 Core 兜底、子功能归属、打开实验项的确认文字；
//   设置根页的 5 组是契约 1 的另一套（D7），只钉「两边各自稳定」不再要求一致。
// 怎么跑（web/ 下）：npx rolldown test/moduleGroups.test.ts --file /tmp/moduleGroups.test.mjs --platform node && node --test /tmp/moduleGroups.test.mjs
// 需要：web/node_modules；不依赖 React、Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { CHILD_OF, GROUP_ORDER, NO_SWITCH, childrenOf, experimentAsk, groupLabel, groupOf, splitGroups } from '../src/lib/moduleGroups'
import { sectionsOf } from '../src/lib/settingsRows'
import { coreRows } from './rowsFixture'
import type { ModuleInfo, ModuleTable } from '../src/lib/modules'

const m = (o: Partial<ModuleInfo> & { group?: string; experimental?: boolean }): ModuleInfo => ({ enabled: false, core: false, name: '', summary: '', requires: [], default: true, ...o } as ModuleInfo)

test('按 Core 给的 group 分组（B 方案），组按固定顺序、空组不出，实验项单独一份', () => {
  const rows: [string, ModuleInfo][] = [
    ['skills', m({ group: 'main' })], ['ingest', m({ group: 'sources' })], ['proactive', m({ group: 'background' })],
    ['diaries', m({ group: 'experiment', experimental: true, default: false })], ['browser', m({ group: 'assistant' })],
  ]
  const { groups, experiments } = splitGroups(rows)
  assert.deepEqual(groups.map(([g, r]) => [g, r.map((x) => x[0])]), [['main', ['skills']], ['assistant', ['browser']], ['background', ['proactive']], ['sources', ['ingest']]])
  assert.deepEqual(experiments.map((x) => x[0]), ['diaries'])
  assert.deepEqual(GROUP_ORDER, ['main', 'assistant', 'background', 'sources', 'models', 'security', 'appearance'])
})

test('设置根页的 5 组是契约 1 自己的一套，功能开关的 7 组一个字都不改', () => {
  // 契约 1（00 文档 §三）：分组显示名只在 lib/settingsRows.ts 的 sectionTitle（和 Android 的 SettingsRows.kt）里映射，
  // moduleGroups.ts 的 GROUP_ORDER 与 REGISTRY.toml 的 group= 不参与 —— 所以这里钉的是「两边各自稳定、不再要求一致」
  assert.deepEqual(GROUP_ORDER, ['main', 'assistant', 'background', 'sources', 'models', 'security', 'appearance'])
  assert.equal(groupLabel('models'), '模型与算力') // 功能开关那边照旧
  assert.deepEqual(sectionsOf(coreRows).map((x) => [x.id, x.title]), [
    ['main', '主功能'], ['models', '模型与设备'], ['preferences', '提醒与偏好'], ['security', '数据与权限'], ['about', '关于'],
  ])
  for (const sec of sectionsOf(coreRows)) assert.ok(['main', 'models', 'preferences', 'security', 'about'].includes(sec.id), sec.id)
})

test('旧 Core：不带 group 时默认关的归实验，其余归外观与人格；旧组 id 换成新组', () => {
  assert.equal(groupOf('workflows', m({ default: false })), 'experiment')
  assert.equal(groupOf('goals', m({ default: true })), 'appearance')
  assert.equal(groupOf('x', m({ group: 'weird' })), 'appearance')
  assert.equal(groupOf('bots', { default: undefined as unknown as boolean }), 'experiment')
  assert.equal(groupOf('ingest', m({ group: 'data' })), 'sources')
  assert.equal(groupOf('skills', m({ group: 'act' })), 'assistant')
})

test('高敏手机能力默认关也照用途组显示，不进实验组', () => {
  assert.equal(groupOf('phone_sms', m({ default: false, sensitive: true, group: 'assistant', experimental: false })), 'assistant')
  assert.equal(groupOf('phone_health', m({ default: false, sensitive: true, group: 'sources' })), 'sources')
  assert.equal(groupOf('phone_usage', m({ default: false, sensitive: true })), 'assistant')
  const { experiments } = splitGroups([['phone_sms', m({ default: false, sensitive: true, group: 'assistant' })], ['diaries', m({ default: false })]])
  assert.deepEqual(experiments.map((x) => x[0]), ['diaries'])
})

test('子功能挂在所属功能下，在详情页开关；搜索不给开关', () => {
  assert.deepEqual(childrenOf('soul'), ['pupu_persona', 'pupu_avatar'])
  assert.deepEqual(childrenOf('feed'), ['feed_stream'])
  assert.equal(CHILD_OF.groups, 'bots')
  assert.ok(NO_SWITCH.has('search'))
})

test('打开实验项的确认：只开这一项；有关着的依赖时写一并打开哪些', () => {
  const tbl: ModuleTable = {
    companion: m({ name: '陪伴与成长', summary: '按相处的熟悉程度调整语气' }),
    groups: m({ name: '群聊', summary: '把几个 Bot 拉进一个群', requires: ['bots', 'session_comm'] }),
    bots: m({ name: '多 Bot' }), session_comm: m({ name: '跨会话通信', enabled: true }),
  }
  const a = experimentAsk(tbl, 'companion')
  assert.equal(a.title, '打开「陪伴与成长」？')
  assert.equal(a.lead, '按相处的熟悉程度调整语气')
  assert.equal(a.also, '')
  assert.equal(a.note, '这个功能不在支持范围内，可能不完整。')
  assert.equal(a.scope, '本次打开陪伴与成长，不打开其他实验项。')
  const g = experimentAsk(tbl, 'groups')
  assert.equal(g.also, '一并打开：多 Bot') // 跨会话通信已经开着，不再列
  assert.equal(g.scope, '本次打开群聊和它需要的多 Bot，不打开其他实验项。')
})
