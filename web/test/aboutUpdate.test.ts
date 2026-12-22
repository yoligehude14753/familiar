// 干什么：设置 › 关于的「检查更新」——没有更新服务（自编译 / open 档、或更新检查被关了）只出一句话、不给重试；
// 真的连不上（有渠道但查不到）才给「检查失败，点击重试」。判断照 Core / 原生给的 state=off + 原因码，不按文案猜。
// 怎么跑：web/test/run_all.sh aboutUpdate
// 需要：web/node_modules；服务端渲染，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { updateAction, updateOffText } from '../src/lib/aboutUpdate'
import { AboutUpdateAction } from '../src/components/AboutUpdateAction'
import type { UpdateStatus } from '../src/lib/bridge'

test('没有更新服务：一句说明，不给重试', () => {
  const dev = updateAction({ state: 'off', reason: 'dev_build' }) // open 档 / 自编译包
  assert.equal(dev.label, '自编译版不提供自动更新')
  assert.equal(dev.run, null)
  for (const reason of ['no_channel', undefined]) { // 没配更新站点 / 认不出来的原因码：通用一句
    const a = updateAction({ state: 'off', reason })
    assert.equal(a.label, '这个版本不提供自动更新', String(reason))
    assert.equal(a.run, null, `${String(reason)}：不给按钮`)
  }
  assert.deepEqual(updateAction({ state: 'off', reason: 'disabled' }), { label: '自动更新已关闭', run: null })
  assert.equal(updateOffText('dev_build'), '自编译版不提供自动更新')
})

test('有渠道但连不上：检查失败，可重试', () => {
  const a = updateAction({ state: 'failed' })
  assert.equal(a.label, '检查失败，点击重试')
  assert.equal(typeof a.run, 'function')
})

test('其它状态照旧（正在检查 / 最新 / 下载中 / 已就绪 / 没装上 / 没查过）', () => {
  assert.deepEqual(updateAction({ state: 'checking' }), { label: '正在检查…', run: null })
  const latest = updateAction({ state: 'latest' })
  assert.equal(latest.label, '已是最新版本')
  assert.equal(typeof latest.run, 'function')
  assert.deepEqual(updateAction({ state: 'downloading', version: '0.6.2' }), { label: '正在下载 0.6.2…', run: null })
  const ready = updateAction({ state: 'ready', version: '0.6.2' })
  assert.equal(ready.label, '安装更新（0.6.2）')
  assert.equal(typeof ready.run, 'function')
  const failedInstall = updateAction({ state: 'install_failed', reason: 'not_writable' })
  assert.equal(failedInstall.label, '没装上，点击重试')
  assert.equal(typeof failedInstall.run, 'function')
  const idle = updateAction({ state: 'idle' })
  assert.equal(idle.label, '检查更新')
  assert.equal(typeof idle.run, 'function')
})

test('版本行：没有更新服务不出按钮，真的失败才出按钮', () => {
  const html = (u: UpdateStatus) => renderToStaticMarkup(h(AboutUpdateAction, { u }))
  const off = html({ state: 'off', reason: 'dev_build' })
  assert.match(off, /自编译版不提供自动更新/)
  assert.doesNotMatch(off, /<button/)
  assert.doesNotMatch(off, /检查失败/)
  const failed = html({ state: 'failed' })
  assert.match(failed, /<button[^>]*>检查失败，点击重试<\/button>/)
})
