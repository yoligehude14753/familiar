// 干什么：锁住权限页「无限模式」的单一可见标题与简洁能力说明。
// 怎么跑（web/ 下）：bash test/run_all.sh permissions
// 需要：web/node_modules；不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

test('无限模式卡片只保留行标题，开关仍有无障碍名称', () => {
  const src = readFileSync('src/pages/Permissions.tsx', 'utf8')
  const row = src.slice(src.indexOf('export function UnrestrictedRow'))
  assert.doesNotMatch(row, /<h2 className="t-section">\{t\('无限模式'\)\}<\/h2>/)
  assert.match(row, /<span className="t-body">\{t\('无限模式'\)\}<\/span>/)
  assert.match(row, /<Switch[^\n]+label=\{t\('无限模式'\)\}/)
})

test('无限模式摘要不复述状态或防御性术语', () => {
  const src = readFileSync('src/lib/orchestration.ts', 'utf8')
  const page = readFileSync('src/pages/Permissions.tsx', 'utf8')
  const dialog = page.slice(page.indexOf("<Dialog title={t('开启无限模式？')}"), page.indexOf('</Dialog>', page.indexOf("<Dialog title={t('开启无限模式？')}")))
  assert.match(src, /Familiar 可以把任务交给本机模型、已配对设备和外部助手，并处理网页验证和手机系统授权。/)
  for (const jargon of ['已开启', '已关闭', '自主编排', '跨设备 / 跨 Agent', '绝不会悄悄', 'API key']) {
    assert.ok(!src.includes(jargon), jargon)
    assert.ok(!dialog.includes(jargon), jargon)
  }
  assert.match(page, /开启后，Familiar 会开始使用这些能力。你可以随时关闭。/)
})
