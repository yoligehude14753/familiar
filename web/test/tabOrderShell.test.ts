// 干什么：主栏缓存在 Mac 壳里（壳按线路从不同地址加载页面，localStorage 按地址分开，bugs-0.3.9.2 N11）。主栏来源是 Core（nav.bar.*），
// 壳和 localStorage 只存 Core 给过的结果（带 @core 标记）；升级前壳里、本地址存的旧顺序不再当来源，升级后用默认三栏（D7），连上 Core 再按 Core 的。
// 怎么跑（仓库根）：web/test/run_all.sh tabOrderShell
// 需要：web/node_modules；不依赖 React、Core（壳的桥用替身）。
import './env-stub'
import './shell-tab-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { applyRemote, initialPinned, loadPinned, resetPinned } from '../src/lib/tabOrder'
import { posted } from './shell-tab-stub'

test('升级后：壳里和本地址存的旧顺序（有日记、灵感、产物）都不当来源，用默认三栏（D7）', () => {
  assert.deepEqual(loadPinned(), ['chat', 'feed', 'goals'])
  assert.equal(initialPinned(['chat', 'feed', 'goals', 'artifacts', 'diaries'], null, true), null)
  assert.equal(initialPinned(['@pin', 'chat', 'diaries'], null, true), null)
})

test('壳里有 Core 给过的缓存：优先用壳里的（各线路一致）；浏览器里只看 localStorage', () => {
  assert.deepEqual(initialPinned(['@core', 'chat', 'memory'], ['goals'], true), ['chat', 'memory'])
  assert.deepEqual(initialPinned(null, ['chat', 'goals'], true), ['chat', 'goals'])
  assert.deepEqual(initialPinned(['@core', 'chat', 'memory'], ['chat', 'goals'], false), ['chat', 'goals'])
})

test('Core 来的主栏、恢复默认：写进壳的缓存（带 @core 标记）', () => {
  posted.length = 0
  applyRemote({ pinned: ['chat', 'memory', 'feed'], custom: true })
  assert.deepEqual(loadPinned(), ['chat', 'memory', 'feed'])
  resetPinned()
  assert.deepEqual(loadPinned(), ['chat', 'feed', 'goals'])
  assert.deepEqual(posted, [{ type: 'tab_order.set', order: ['@core', 'chat', 'memory', 'feed'] }, { type: 'tab_order.set', order: null }])
})
