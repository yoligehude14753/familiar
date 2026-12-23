// 模型保存回包立即更新列表与跨页缓存，旧请求不能覆盖新顺序。
// 在 web 下运行 bash test/run_all.sh modelSave。
// 依赖 web/node_modules，模拟 Core 回包。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { Models, applyModelSave, type Source } from '../src/pages/Models'
import { cacheKey, queryCache } from '../src/lib/jobs'
import { flight } from '../src/lib/queryFlight'
import { CoreCtx, acceptQueryResult } from '../src/lib/core'
import { LIST_PARAMS, SOURCES_UPDATED } from '../src/lib/sources'

const key = cacheKey('models.list', '{}')
const images = cacheKey('sources.list', JSON.stringify(LIST_PARAMS))
const rows = (...ids: string[]) => ids.map(id => ({ id, name: id, model: id, kind: 'user', enabled: true, cooling: false, in_use: false } as Source))

test('保存无需事件即可立即显示首选和排序，旧请求晚到不能覆盖，读图缓存过期', async () => {
  const old = { sources: rows('a', 'b'), presets: [], in_use: null }
  queryCache.set(key, old)
  queryCache.set(images, { images: { compute: 'own', vision: false } })
  flight.touch(images)
  const pending = flight.fetchResult(key, async () => old)
  let visible = old.sources
  let refresh = 0
  const list = { setData: (v: { sources: Source[] }) => { visible = v.sources }, refetch: () => { refresh++ } }
  applyModelSave({ ok: true, saved: true, checks: [], preferred_id: 'new', sources: rows('new', 'a', 'b') }, list)
  assert.deepEqual(visible.map(s => s.id), ['new', 'a', 'b'])
  assert.equal(refresh, 1)
  assert.equal(acceptQueryResult(key, await pending), false)
  assert.equal((queryCache.get(key) as { preferred_id: string }).preferred_id, 'new')
  const core = { info: { state: 'connected' }, on: () => () => {}, session: {} } as any
  const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: core }, h(Models)))
  const names = [...html.matchAll(/>(new|a|b)</g)].map(m => m[1])
  assert.deepEqual([...new Set(names)], ['new', 'a', 'b'])
  assert.equal(queryCache.has(images), false)
  assert.equal(flight.fresh(images), false)
  assert.ok(SOURCES_UPDATED.includes('models.updated') && SOURCES_UPDATED.includes('config.updated'))
  applyModelSave({ ok: false, saved: false, checks: [] }, list)
  assert.equal(refresh, 1)
  applyModelSave({ ok: true, saved: true, checks: [] }, list)
  assert.equal(refresh, 2)
})
