// 干什么：页面级「加载中…」的兜底阈值（lib/loadGuard.ts；Mac 网页冒烟 74 F6：经通道访问时设置页一直停在「加载中…」）和接线（App 的懒加载占位、模块表没到的占位都走 LoadingPage；有重试；英文文案齐）。
// 怎么跑（web/ 下）：npx rolldown test/loadGuard.test.ts --file /tmp/loadGuard.test.mjs --platform node && node --test --test-force-exit /tmp/loadGuard.test.mjs
// 需要：web/node_modules；纯函数 + 读源码做接线检查，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { LOAD, loadPhase } from '../src/lib/loadGuard'

const read = (f: string) => readFileSync(f, 'utf8')

test('加载等了多久说什么：先安静、慢了提示、太久报失败', () => {
  assert.equal(loadPhase(0), 'loading')
  assert.equal(loadPhase(LOAD.slowMs - 1), 'loading')
  assert.equal(loadPhase(LOAD.slowMs), 'slow')
  assert.equal(loadPhase(LOAD.failMs - 1), 'slow')
  assert.equal(loadPhase(LOAD.failMs), 'failed')
  assert.ok(LOAD.slowMs >= 5_000 && LOAD.failMs > LOAD.slowMs, '慢网络上第一次拉页面常要几秒，别太早吓人')
})

test('接线：懒加载占位和「模块表没到」占位都用 LoadingPage；失败态有重试', () => {
  const app = read('src/App.tsx'), ui = read('src/components/ui.tsx')
  assert.match(app, /<Suspense fallback=\{<LoadingPage \/>\}>/)
  assert.doesNotMatch(app, /fallback=\{<PageState kind="connecting"/)
  assert.match(ui, /if \(!useModulesKnown\(\)\) return <LoadingPage \/>/)
  assert.match(ui, /export function LoadingPage[\s\S]*onAction=\{\(\) => location\.reload\(\)\}/)
})
