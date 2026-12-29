// 渲染设置页中的本机技能状态和可换行的产物分类栏。
// 在 web 下运行 bash test/run_all.sh skills artifacts。
// 需要 web/node_modules，服务端渲染只读查询缓存。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { cacheKey, queryCache } from '../src/lib/jobs'
import { Skills } from '../src/pages/Skills'
import { Artifacts } from '../src/pages/Artifacts'

const render = (page: typeof Skills | typeof Artifacts) =>
  renderToStaticMarkup(h(CoreCtx.Provider, { value: { info: { state: 'connected' } } as never }, h(page)))

test('目录移除不改变本机开关，也保留安装来源和模块状态', () => {
  for (const enabled of [true, false]) {
    queryCache.set(cacheKey('skills.list', '{}'), { skills: [{
      name: 'test', ui_title: '会议记录', source: 'inspiration', added_by: 'agent',
      delisted: true, enabled, module_off: !enabled,
    }] })
    const html = render(Skills)
    assert.match(html, /mili 装的.*已从灵感库移除，本机仍保留/)
    assert.doesNotMatch(html, /已下架/)
    assert.ok(html.includes(`role="switch" aria-checked="${enabled}"`))
    assert.equal(html.includes('灵感库关着'), !enabled)
  }
})

test('产物分类自动换行，图片和视频筛选按钮不再被渐隐遮盖', () => {
  queryCache.set(cacheKey('artifacts.list', '{}'), { artifacts: ['doc', 'code', 'image', 'video'].map(type =>
    ({ artifact_id: type, title: type, type, ext: 'txt' })) })
  const html = render(Artifacts)
  const bar = html.match(/class="art-chips"[^>]+/)?.[0] ?? ''
  assert.match(bar, /role="radiogroup"/)
  assert.doesNotMatch(bar, /mask-image|scroll-padding/)
  assert.match(readFileSync('src/styles.css', 'utf8'), /\.art-chips \{[^}]*flex-wrap: wrap/)
  assert.match(html, /role="radio"[^>]*>图片<\/button>/)
  assert.match(html, /role="radio"[^>]*>视频<\/button>/)
  assert.match(html, /role="radio"[^>]*>代码<\/button>/)
})
