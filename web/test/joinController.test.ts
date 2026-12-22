// 干什么：加入的唯一入口（src/lib/joinController.ts）：粘贴→取消→剪贴板才回来不加入、扫码和粘贴同时到只加入一次、
//         页面卸掉后到达的结果丢掉、失败后能重试；以及页面组件不再绕过控制器直接调 joinWithLink。
// 怎么跑（web/ 下）：bash test/run_all.sh joinController
// 需要：web/node_modules；不连 Core，用假的 join。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { JoinController, pasteJoinLink, type JoinOutcome } from '../src/lib/joinController'
import type { StoredSession } from '../src/lib/bridge'

const b64u = (text: string | Uint8Array) => Buffer.from(text).toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
const corePub = b64u(Uint8Array.from({ length: 32 }, (_, index) => index))
const joinLink = 'familiar://join#' + b64u(JSON.stringify({ v: 1, t: 'ppt_abc', r: [{ url: 'http://192.168.1.2:18810', kind: 'lan' }], k: corePub, h: 'h1' }))
const fakeSession = { access_token: 'tok', base: 'http://192.168.1.2:18810' } as unknown as StoredSession

type Deferred<Value> = { promise: Promise<Value>; resolve: (value: Value) => void; reject: (error: unknown) => void }
function deferred<Value>(): Deferred<Value> {
  let resolve!: (value: Value) => void
  let reject!: (error: unknown) => void
  const promise = new Promise<Value>((ok, fail) => { resolve = ok; reject = fail })
  return { promise, resolve, reject }
}
const flush = () => new Promise((resolve) => setTimeout(resolve, 0))

function harness(joinImpl: (link: string) => Promise<StoredSession>) {
  const calls: string[] = []
  const outcomes: JoinOutcome[] = []
  const controller = new JoinController({
    join: (link) => { calls.push(link); return joinImpl(link) },
    onSettled: (outcome) => outcomes.push(outcome),
  })
  return { controller, calls, outcomes }
}

test('粘贴 → 点取消 → 剪贴板读取才返回：不加入，也不提示「剪贴板里没有」', async () => {
  const { controller, calls } = harness(async () => fakeSession)
  const scope = controller.openScope()
  const clipboard = deferred<string | null>()
  const pasting = pasteJoinLink(scope, () => clipboard.promise)
  scope.close()
  clipboard.resolve(joinLink)
  const pasted = await pasting
  await flush()
  assert.equal(pasted.result, 'ignored')
  assert.equal(calls.length, 0)
  assert.equal(controller.phase, 'idle')
})

test('扫码认到和粘贴同时到：只加入一次', async () => {
  const joinResult = deferred<StoredSession>()
  const { controller, calls, outcomes } = harness(() => joinResult.promise)
  const scope = controller.openScope()
  const clipboard = deferred<string | null>()
  const pasting = pasteJoinLink(scope, () => clipboard.promise)
  assert.equal(scope.request(joinLink), true)
  clipboard.resolve(joinLink)
  assert.equal((await pasting).result, 'ignored')
  assert.equal(controller.request(joinLink), false)
  joinResult.resolve(fakeSession)
  await flush()
  assert.equal(calls.length, 1)
  assert.equal(outcomes.length, 1)
  assert.equal(outcomes[0].kind, 'done')
  assert.equal(controller.request(joinLink), false)
  assert.equal(calls.length, 1)
})

test('页面卸掉后：进行中的加入结果丢掉、迟到的剪贴板不加入、新请求被拒', async () => {
  const joinResult = deferred<StoredSession>()
  const { controller, calls, outcomes } = harness(() => joinResult.promise)
  const scope = controller.openScope()
  assert.equal(controller.request(joinLink), true)
  const clipboard = deferred<string | null>()
  const pasting = pasteJoinLink(scope, () => clipboard.promise)
  controller.dispose()
  clipboard.resolve(joinLink)
  joinResult.resolve(fakeSession)
  assert.equal((await pasting).result, 'ignored')
  await flush()
  assert.equal(calls.length, 1)
  assert.equal(outcomes.length, 0)
  assert.equal(controller.request(joinLink), false)
  assert.equal(calls.length, 1)
})

test('失败后可以重试，第二次成功', async () => {
  let attempt = 0
  const { controller, calls, outcomes } = harness(async () => {
    attempt += 1
    if (attempt === 1) throw new Error('unreachable')
    return fakeSession
  })
  assert.equal(controller.request(joinLink), true)
  await flush()
  assert.equal(controller.phase, 'failed')
  assert.equal(outcomes[0].kind, 'failed')
  const scope = controller.openScope()
  const pasted = await pasteJoinLink(scope, async () => `复制的：${joinLink}`)
  assert.equal(pasted.result, 'joining')
  await flush()
  assert.equal(calls.length, 2)
  assert.equal(controller.phase, 'done')
  assert.equal(outcomes[1].kind, 'done')
})

test('剪贴板里没有合法链接：no_link，不加入', async () => {
  const { controller, calls } = harness(async () => fakeSession)
  const scope = controller.openScope()
  assert.equal((await pasteJoinLink(scope, async () => 'hello')).result, 'no_link')
  assert.equal((await pasteJoinLink(scope, async () => { throw new Error('denied') })).result, 'no_link')
  assert.equal(calls.length, 0)
})

test('StrictMode 卸了再挂：activate 后能正常加入', async () => {
  const { controller, calls, outcomes } = harness(async () => fakeSession)
  controller.dispose()
  controller.activate()
  assert.equal(controller.request(joinLink), true)
  await flush()
  assert.equal(calls.length, 1)
  assert.equal(outcomes.length, 1)
})

test('页面组件不绕过控制器：FirstOpen / QrLiveScan 里没有直接调 joinWithLink', () => {
  for (const file of ['src/components/FirstOpen.tsx', 'src/components/QrLiveScan.tsx']) {
    const source = readFileSync(file, 'utf8')
    assert.doesNotMatch(source, /joinWithLink\s*\(/, file)
  }
})
