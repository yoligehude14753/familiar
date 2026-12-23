// 干什么：macOS 壳已注入会话（__PAM_NATIVE__.session）时，页面启动也要发一次 {type:'ready'}，且只发一次（Mac 菜单动作靠它 flush）。
// 怎么跑（web/ 下）：npx rolldown test/bridgeReady.test.ts --file /tmp/bridgeReady.test.mjs --platform node && node --test /tmp/bridgeReady.test.mjs
// 需要：web/node_modules；不连 Core，用假的 webkit.messageHandlers.pam 记录消息。
import './env-stub'
import './bridgeReady-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { clearSession, loadSession } from '../src/lib/bridge'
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

test('壳内清会话：走 Mac 壳认识的 session.clear + firstopen，不发明不认识的桥消息', async () => {
  await new Promise((r) => setTimeout(r, 0)) // 冲掉模块加载时的 update.get / app.get
  const before = posted.length
  clearSession()
  await new Promise((r) => setTimeout(r, 0))
  assert.deepEqual(posted.slice(before), [{ type: 'session.clear' }, { type: 'firstopen' }])
})
