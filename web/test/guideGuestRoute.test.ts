// 干什么：导览的**宿主路由**口径（CONTRACT §3.2「端上门禁」/ 计划 §三 WP-3）：
//   ① 访客域恒不挂：同一批门禁事实，hostRoute='guest' 一律不挂、也不进入"可以读状态"那一步；owner / unknown 照旧；
//   ② hostRouteOf 的路由分类表（#/shared/<tok> 及其等价分支、深链、带 query、首帧空路由）；
//   ③ 接线真生效：main.tsx 传的是真实路由分类；FirstRunGuide 在 guest 上先于遮罩返回（DOM 里连 scrim 都没有），
//      且没有拿宽泛 try/catch 包住路由判定。
// 怎么跑（web 下）：bash test/run_all.sh guideGuestRoute
// 需要：web/node_modules；不连 Core（服务端渲染 + 读源码）。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { gateBeforeState, gateOpen, hostRouteOf, type HostRoute } from '../src/lib/onboarding'
import { FirstRunGuide } from '../src/components/FirstRunGuide'

/** 门禁事实的穷举（连上 / 模型可用 / 已完成 三位，路由单独乘） */
const FACTS = [0, 1, 2, 3, 4, 5, 6, 7].map((mask) => ({
  connected: !!(mask & 1), modelsUsable: !!(mask & 2), completed: !!(mask & 4),
}))

test('访客域恒不挂：同样 8 行门禁事实，guest 一律不挂、也不许读状态', () => {
  for (const [i, f] of FACTS.entries()) {
    for (const hostRoute of ['guest'] as HostRoute[]) {
      assert.equal(gateOpen({ ...f, hostRoute }), false, `第 ${i + 1} 行在访客路由上不该挂`)
      assert.equal(gateBeforeState({ ...f, hostRoute }), false, `第 ${i + 1} 行在访客路由上连状态都不该读`)
    }
  }
  // 反向对照：同一行事实换成 owner 就必须照旧挂（不能把导览整体关掉）
  assert.equal(gateOpen({ connected: true, modelsUsable: true, completed: false, hostRoute: 'owner' }), true)
  assert.equal(gateBeforeState({ connected: true, modelsUsable: true, hostRoute: 'owner' }), true)
})

test('owner / unknown / 缺省 三者对同一批事实输出完全一致（只多出 guest 这一行）', () => {
  for (const f of FACTS) {
    const owner = gateOpen({ ...f, hostRoute: 'owner' })
    assert.equal(gateOpen({ ...f, hostRoute: 'unknown' }), owner, 'unknown 口径不该改变任何一行')
    assert.equal(gateOpen({ ...f }), owner, '不传 hostRoute 与 owner 一致')
  }
})

test('hostRouteOf 路由分类表：#/shared/<tok> 及其等价分支判 guest，其余判 owner，首帧空路由判 unknown', () => {
  const guest = ['shared/8f3a2b', 'shared/', 'shared', '#/shared/8f3a2b', '/shared/8f3a2b', '  shared/8f3a2b  ', 'inspiration-public', '#/inspiration-public']
  for (const p of guest) assert.equal(hostRouteOf(p), 'guest', `该判访客：${JSON.stringify(p)}`)
  const owner = ['chat', '#/chat', 'settings', 'settings?p=data-sources', 'goals', 'p/prj_1', 'p/prj_1/i/it_1', 'sharedness', 'inspiration', 'admin']
  for (const p of owner) assert.equal(hostRouteOf(p), 'owner', `该判主人：${JSON.stringify(p)}`)
  for (const p of ['', '/', '#/', '   ', null, undefined]) assert.equal(hostRouteOf(p as string), 'unknown', `首帧 / 空路由该判 unknown：${JSON.stringify(p)}`)
})

test('接线真生效：main.tsx 按当前路由算 hostRoute，FirstRunGuide 在 guest 上先于遮罩返回', () => {
  const main = readFileSync('src/main.tsx', 'utf8')
  assert.ok(/<FirstRunGuide[^>]*hostRoute=\{hostRouteOf\(route\.page\)\}/.test(main), 'main.tsx 传的是真实路由分类，不是写死的常量')
  assert.ok(/const route = useRoute\(\)/.test(main), 'hostRoute 跟着 useRoute 走：离开访客路由会自动恢复')
  const guide = readFileSync('src/components/FirstRunGuide.tsx', 'utf8')
  const guard = guide.indexOf("if (hostRoute === 'guest') return null")
  assert.ok(guard > 0, 'FirstRunGuide 有 guest 早返回')
  assert.ok(guard < guide.indexOf('className="tour-scrim"'), 'guest 早返回必须在渲染遮罩之前（DOM 里连 scrim 都不该有）')
  assert.ok(guide.includes('watchGuideState') && guide.includes("useModule('onboarding')"), '读失败分类与模块门控一条没少')
  assert.ok(guide.includes('setBad(true)') && guide.indexOf('frg-retry') > guard, '主人首读失败可见，访客不会看到报错条')
  assert.ok(!/try\s*\{[^}]*hostRouteOf/.test(guide) && !/try\s*\{[^}]*hostRouteOf/.test(main), '不许用宽泛 try/catch 包住路由判定')
})

test('组件级：guest 时服务端渲染输出空串（连那行「没读出来」都没有）', () => {
  const core = { info: { state: 'connected' }, start: () => {}, stop: () => {}, on: () => () => {}, onState: () => () => {}, request: async () => ({}) } as never
  const out = renderToStaticMarkup(h(FirstRunGuide, { client: core, hostRoute: 'guest' as HostRoute }))
  assert.equal(out, '', '访客路由上这一层不该在任何 DOM 里出现')
  assert.ok(!out.includes('tour-scrim') && !out.includes('tour-bubble'), '覆盖层节点不存在')
})
