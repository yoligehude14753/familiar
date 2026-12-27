// 干什么：macOS 壳已注入会话（__PAM_NATIVE__.session）时，页面启动也要发一次 {type:'ready'}，且只发一次（Mac 菜单动作靠它 flush）。
// 怎么跑（web/ 下）：npx rolldown test/bridgeReady.test.ts --file /tmp/bridgeReady.test.mjs --platform node && node --test /tmp/bridgeReady.test.mjs
// 需要：web/node_modules；不连 Core，用假的 webkit.messageHandlers.pam 记录消息。
import './env-stub'
import './bridgeReady-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { clearSession, persistSession, saveCustomEntry, customEntry, SessionSaveError, loadSession, nativeCoreBase, nativeSessionPending, nativePost, notifyPageReady, onNativeSession } from '../src/lib/bridge'
import { posted } from './bridgeReady-stub'

const readies = () => posted.filter((m) => m.type === 'ready').length

test('已注入会话：loadSession 直接返回会话，同时发 ready', async () => {
  const s = await loadSession()
  assert.equal(s?.access_token, 'a1')
  assert.equal(readies(), 1)
})

test('同一次页面加载里再调 loadSession 不重复发 ready', async () => {
  await loadSession(); await loadSession()
  assert.equal(readies(), 1)
})

test('Mac 等原生刷新时不自行登录，重试和迟到的会话都能送达', async () => {
  const g = globalThis as any
  const original = g.__PAM_NATIVE__
  const got: string[] = []
  const off = onNativeSession((s) => got.push(s.node_id))
  try {
    g.__PAM_NATIVE__ = { platform: 'macos', session_pending: true, core_base: 'http://127.0.0.1:18820' }
    g.pamNative.setSession(null)
    notifyPageReady()
    assert.equal(await loadSession(), null)
    assert.equal(nativeSessionPending(), true)
    assert.equal(nativeCoreBase(), '')
    nativePost({ type: 'session.retry' })
    assert.equal(posted.at(-1)?.type, 'session.retry')
    g.pamNative.setSession(original.session)
    assert.equal(nativeSessionPending(), false)
    assert.deepEqual(got, ['mac-1'])
    assert.equal(readies(), 1)
  } finally { off(); g.__PAM_NATIVE__ = original; g.pamNative.setSession(original.session) }
})


test('写入被拒绝或未收到回执，不替换现有会话或入口', async () => {
  const g = globalThis as any
  const bridge = g.webkit.messageHandlers.pam
  const post = bridge.postMessage
  const old = (await loadSession())!
  const next = { ...old, base: 'https://new.invalid' }
  const entry = customEntry()
  try {
    for (const outcome of [{ ok: false }, null]) {
      bridge.postMessage = async () => outcome
      await assert.rejects(persistSession(next), SessionSaveError)
      await assert.rejects(saveCustomEntry({ url: next.base, saved_at: 2 }), SessionSaveError)
      assert.equal(await loadSession(), old)
      assert.equal(customEntry(), entry)
    }
    bridge.postMessage = async () => ({ ok: true })
    await persistSession(next)
    assert.equal(await loadSession(), next)
    bridge.postMessage = async () => { g.pamNative.setSession(old); return { ok: true } }
    await persistSession({ ...next, saved_at: 3 })
    assert.equal(await loadSession(), old)
  } finally { bridge.postMessage = post; g.pamNative.setSession(old) }
})

test('壳内清会话：走 Mac 壳认识的 session.clear + firstopen，不发明不认识的桥消息', async () => {
  await new Promise((r) => setTimeout(r, 0)) // 冲掉模块加载时的 update.get / app.get
  const before = posted.length
  clearSession()
  await new Promise((r) => setTimeout(r, 0))
  assert.deepEqual(posted.slice(before), [{ type: 'session.clear' }, { type: 'firstopen' }])
})
