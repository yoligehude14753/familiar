// 干什么：守住设置 › 服务卡的展开布局。
// 怎么跑：cd web && bash test/run_all.sh connectors
// 需要什么：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const rd = (p: string) => readFileSync([resolve('web', p), resolve(p)].find((x) => existsSync(x))!, 'utf8')
const src = rd('src/pages/Connectors.tsx')

test('服务卡收起与展开时都显示完整简介', () => {
  assert.match(src, /<p className="t-body" style=\{\{ margin: 0, overflowWrap: 'anywhere' \}\}>\{c\.summary\}<\/p>/)
  assert.doesNotMatch(src, /WebkitLineClamp|className="fcard-sum"/)
})

test('展开卡不拉伸同排其他卡片', () => {
  assert.match(src, /<div className="units" style=\{\{ alignItems: 'start' \}\}>/)
})

test('服务地址和密钥都用本地化占位符，输入后不再常驻示例地址', () => {
  assert.ok(src.includes('const hint = loc(f.placeholder)'))
  assert.ok(src.includes("type={f.secret ? 'password' : 'text'}"))
  assert.ok(src.includes('aria-label={loc(f.label) || f.key} placeholder={hint || undefined}'))
  assert.doesNotMatch(src, /aria-describedby=\{hintId\}|t\('示例'\)|<span[^>]*>[^<]*\{hint\}/)
})
