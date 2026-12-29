// 动态详情去掉重复的标题或摘要，保留独有的要点。
// 在 web 下运行 bash test/run_all.sh feed。
// 需要 web/node_modules，不连接 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { detailPoints } from '../src/pages/Feed'

test('同一句只出现一次，保留标题后补充的理由', () => {
  const title = 'Omarchy 计划提供 T3 Code 安装器'
  const lead = 'T3 Code 官网引用 DHH 的评价，称 ' + title
  assert.deepEqual(detailPoints(title, lead + '。', [
    title, title + '。', lead + '；', '引用 [c2] 显示' + lead,
    title + '，理由为「这是个很酷的项目」', '理由为「这是个很酷的项目」。',
    lead + '。另有新版', 'T3 Code 强调使用自有电脑、代理与订阅',
  ]), ['理由为「这是个很酷的项目」', '另有新版', 'T3 Code 强调使用自有电脑、代理与订阅'])
})

test('标题只是数字、版本号或地址的一部分时，不截取要点', () => {
  assert.deepEqual(detailPoints('Tool 1', 'Tool 1 is out.', [
    'Tool 1.2 is in beta', 'Tool 10 is next', 'Tool 1 is out. See release notes.',
  ]), ['Tool 1.2 is in beta', 'Tool 10 is next', 'See release notes.'])
  assert.deepEqual(detailPoints('用户数超过 100', '', ['用户数超过 100,000 人']), ['用户数超过 100,000 人'])
  assert.deepEqual(detailPoints('本地访问改为 localhost', '', ['本地访问改为 localhost:3000']), ['本地访问改为 localhost:3000'])
})

test('摘要本身也以标题开头时，完整重复的要点不留下半句', () => {
  assert.deepEqual(detailPoints('项目启动', '项目启动，周五发布。', ['项目启动，周五发布']), [])
  assert.deepEqual(detailPoints('Model X', 'Model X: now available.', ['Model X: now available.']), [])
})

import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { CoreCtx } from '../src/lib/core'
import { Unit, UnitDetail } from '../src/pages/Feed'
import type { FeedUnit } from '../src/lib/types'

test('新旧动态详情都不展示核验疑点，保留截止标签和来源', () => {
  for (const layer of ['body', 'card'] as const) {
    const u: FeedUnit = {
      unit_id: 'old', title: '报名通知', layer, body: '', summary: '周五报名截止。', source_names: ['报名中心'],
      sources: [{ title: '报名中心', url: 'https://example.com' }],
      verify_hint: '同号多端互踢的提示来自镜像页的旧文档，最新版本是否仍如此未核实。',
    }
    const html = renderToStaticMarkup(h(UnitDetail, { u, title: u.title, summary: u.summary, points: [],
      tags: [{ label: '12月31日 前', tone: 'warn', icon: 'clock' }], footer: null, onClose() {} }))
    assert.match(html, /12月31日 前/)
    assert.match(html, /报名中心/)
    assert.doesNotMatch(html, /class="verify"|镜像页|旧文档|未核实/)
  }
})

test('无图期刊卡直接显示不同于标题和摘要的要点、来源及讨论入口', () => {
  const u: FeedUnit = {
    unit_id: 'news', title: '本周发布计划', summary: '周五开放下载。', layer: 'card', body: '仅在详情显示的正文',
    points: ['周五开放下载', '周三开始公测', '周三开始公测。', '引用 [c2] 显示支持两种平台'],
    source_names: ['release.example', '支持中心'], sources: [{ title: '更新日志', url: 'https://release.example' }],
  }
  const html = renderToStaticMarkup(h(CoreCtx.Provider, { value: {} as any },
    h(Unit, { u, onChange() {}, onRemove() {} })))
  assert.match(html, /<li>周三开始公测<\/li><li>支持两种平台<\/li>/)
  assert.match(html, /class="fcard-src">release.example · 支持中心/)
  assert.match(html, /class="fcard-open">本周发布计划/)
  assert.match(html, /aria-label="讨论"/)
  assert.doesNotMatch(html, /仅在详情显示的正文|\[c2\]/)
  assert.equal(html.split('周五开放下载').length, 2)
})
