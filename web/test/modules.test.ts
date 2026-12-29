// 干什么：功能模块开关判定的单测（表未知时默认关的模块不先画、已知时表里没有的 id 当开、DEFAULT_OFF 与 Core 注册表一致）。
// 怎么跑（web/ 下）：npx rolldown test/modules.test.ts --file /tmp/modules.test.mjs --platform node && node --test /tmp/modules.test.mjs
// 需要：web/node_modules；须在 web/ 下跑（按 cwd 读 ../core/src/pam/modules/REGISTRY.toml 核对默认值）；不依赖 React、Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { ANDROID_ONLY, DEFAULT_OFF, MODULES_KEY, forPlatform, cardOffIn, cleanTable, createModuleStore, onOf, stateOf, type ModuleTable } from '../src/lib/modules'

const m = (enabled: boolean) => ({ enabled, core: false, name: '', summary: '', requires: [], default: false })

test('表未知：默认关的模块当关、默认开的当开（冷启动不先出后收）', () => {
  assert.equal(stateOf({}, false, 'workflows'), 'unknown')
  for (const id of ['workflows', 'bots', 'groups', 'feed_stream', 'companion', 'session_comm']) assert.equal(onOf({}, false, id), false, id)
  for (const id of ['goals', 'soul', 'browser', 'feed', 'compute_share', 'share_receive', 'data_controls', 'permissions', 'phone', 'connectors', 'relationships', 'skills', 'search', 'computer_use', 'voice_input']) assert.equal(onOf({}, false, id), true, id)
})

test('表已知：按 enabled；非空表里没有的 id 当关（未下发 = 没有这个模块），空表才是旧 Core 全开', () => {
  const t: ModuleTable = { workflows: m(true), bots: m(false) }
  assert.equal(stateOf(t, true, 'workflows'), 'on')
  assert.equal(stateOf(t, true, 'bots'), 'off')
  assert.equal(onOf(t, true, 'bots'), false)
  assert.equal(stateOf(t, true, 'team'), 'off', '个人核 PAM_GROUP=0 不下发 team，不能被当成开着')
  assert.equal(onOf(t, true, 'team'), false)
  assert.equal(stateOf({}, true, 'groups', true), 'on')
  assert.equal(onOf({}, true, 'groups', true), true)
})

test('个人版：未知表、旧服务端空表和显式开启都不能放出团队、Bot 或群聊', () => {
  const ids = ['team', 'project', 'iteration', 'review', 'share_sync', 'bots', 'groups']
  const enabled = Object.fromEntries(ids.map(id => [id, m(true)]))
  for (const id of ids) {
    assert.equal(stateOf({}, false, id, false), 'off', id)
    assert.equal(onOf({}, true, id, false), false, id)
    assert.equal(onOf(enabled, true, id, false), false, id)
    assert.equal(onOf({ bots: true, groups: true } as any, true, id, false), false, id)
    assert.equal(onOf(enabled, true, id, true), true, id)
  }
  assert.equal(onOf({}, true, 'goals', false), true)
})

test('DEFAULT_OFF 与 core 注册表 default=false 一致', () => {
  const src = readFileSync(process.cwd() + '/../core/src/pam/modules/REGISTRY.toml', 'utf8')
  const off = new Set<string>()
  for (const block of src.split('[[module]]').slice(1)) {
    const id = /^id\s*=\s*"([^"]+)"/m.exec(block)?.[1]
    if (id && /^default\s*=\s*false/m.test(block)) off.add(id)
  }
  assert.deepEqual([...DEFAULT_OFF].sort(), [...off].sort())
})

const memS = (init: Record<string, string> = {}) => {
  const mm = new Map(Object.entries(init))
  return { mm, getItem: (k: string) => mm.get(k) ?? null, setItem: (k: string, v: string) => { mm.set(k, v) } }
}

test('启动读缓存：合格表 → 已知；{} 也算已知（旧 Core 空表）', () => {
  const st = createModuleStore(memS({ [MODULES_KEY]: JSON.stringify({ pupu_avatar: m(true) }) }))
  assert.equal(st.known(), true)
  assert.equal(st.get().pupu_avatar.enabled, true)
  assert.equal(createModuleStore(memS({ [MODULES_KEY]: '{}' })).known(), true)
})

test('坏缓存 / [] / 非对象 / 条目全坏 / storage 不可用 → 未知；坏条目被丢掉', () => {
  for (const raw of ['{bad', '[]', '"x"', '1', 'null', '{"x":null}', '{"pupu_avatar":"1"}']) {
    const st = createModuleStore(memS({ [MODULES_KEY]: raw }))
    assert.equal(st.known(), false, raw)
    assert.deepEqual(st.get(), {}, raw)
  }
  assert.equal(createModuleStore(memS()).known(), false)
  assert.equal(createModuleStore(null).known(), false)
  assert.equal(createModuleStore({ getItem: () => { throw new Error('denied') }, setItem: () => {} }).known(), false)
  const st = createModuleStore(memS({ [MODULES_KEY]: JSON.stringify({ x: null, pupu_avatar: '1', bots: m(false) }) }))
  assert.equal(st.known(), true)
  assert.deepEqual(Object.keys(st.get()), ['bots'])
  assert.doesNotThrow(() => cardOffIn({ x: null } as any, 'k'))
})

test('replace（服务端 hello_ok / modules.updated / core.status）：已知、写缓存、通知；非对象忽略', () => {
  const s = memS()
  const st = createModuleStore(s)
  let n = 0
  st.subscribe(() => n++)
  st.replace(undefined); st.replace([1]); st.replace('x')
  assert.equal(st.known(), false)
  assert.equal(n, 0)
  st.replace({ pupu_avatar: m(false), bad: null })
  assert.equal(st.known(), true)
  assert.equal(n, 1)
  assert.deepEqual(Object.keys(st.get()), ['pupu_avatar'])
  assert.deepEqual(JSON.parse(s.mm.get(MODULES_KEY)!), { pupu_avatar: m(false) })
  // 下次启动直接已知
  const st2 = createModuleStore(s)
  assert.equal(st2.known(), true)
  assert.equal(st2.get().pupu_avatar.enabled, false)
  st.replace({}) // 旧 Core 回空表
  assert.equal(st.known(), true)
  assert.deepEqual(st.get(), {})
})

test('hidden 最小条目：判开关当关（不再因「表里没有」当开），r2 S21-F1 / Lean hidden_off_seen_on', () => {
  const t = cleanTable({ feed: m(true), accounts: { enabled: false, hidden: true, core: false, name: '邮件和日历' } })!
  assert.ok(t.accounts, '最小条目不被 cleanTable 丢掉')
  assert.equal(stateOf(t, true, 'accounts'), 'off')
  assert.equal(onOf(t, true, 'accounts'), false)
})

test('cardOffIn：关着的模块拥有的卡片类型不画', () => {
  const t = cleanTable({ bots: { ...m(false), client: { cards: ['bot_card'] } }, x: null })!
  assert.equal(cardOffIn(t, 'bot_card'), true)
  assert.equal(cardOffIn(t, 'other'), false)
})

test('管理页按端过滤：安卓专属的不在 Mac / 浏览器列出；旧 Core 没有 platforms 时按 ANDROID_ONLY（M26）', () => {
  assert.equal(forPlatform('default_assistant', { platforms: ['android'] }, 'macos'), false)
  assert.equal(forPlatform('default_assistant', { platforms: ['android'] }, 'web'), false)
  assert.equal(forPlatform('default_assistant', {}, 'macos'), false)
  assert.equal(forPlatform('feed', { platforms: [] }, 'macos'), true)
  assert.equal(forPlatform('feed', {}, 'web'), true)
  assert.equal(forPlatform('x', { platforms: ['macos'] }, 'macos'), true)
  assert.equal(forPlatform('x', { platforms: ['macos'] }, 'web'), false)
  // Core 明确下发了 platforms 时以它为准，不再看内置名单
  assert.equal(forPlatform('default_assistant', { platforms: [] }, 'macos'), true)
})

test('ANDROID_ONLY 与 core 注册表 platforms = ["android"] 一致', () => {
  const src = readFileSync(process.cwd() + '/../core/src/pam/modules/REGISTRY.toml', 'utf8')
  const only = new Set<string>()
  for (const block of src.split('[[module]]').slice(1)) {
    const id = /^id\s*=\s*"([^"]+)"/m.exec(block)?.[1]
    if (id && /^platforms\s*=\s*\["android"\]/m.test(block)) only.add(id)
  }
  assert.deepEqual([...ANDROID_ONLY].sort(), [...only].sort())
})
