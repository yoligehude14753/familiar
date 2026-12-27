// 干什么：Windows 壳里向 Core 报 web（不冒充在线的 Mac）、系统通知由页面弹，点通知让壳把窗口从托盘拿出来；
// 文件走浏览器下载、不出现 Finder 项，自选入口交壳保存，发往原生的消息都是 Windows 壳认识的（对 windows/src/bridge.ts 的 case）。
// 怎么跑（web/ 下）：npx rolldown test/windowsShell.test.ts --file /tmp/windowsShell.test.mjs --platform node && node --test /tmp/windowsShell.test.mjs
// 需要：web/node_modules；不连 Core，用假的 Windows 壳桥和假 Notification。
import './env-stub'
import { posted } from './windowsShell-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { NATIVE_MESSAGES, clearSession, customEntry, isMacShell, isNative, isWindowsShell, nativeCall, saveCustomEntry, shellAccepts, shellCan, type NativeType } from '../src/lib/bridge'
import { browserDownload, nativeFiles } from '../src/lib/fileFetch'
import { readClipboardCode } from '../src/lib/shareCode'
import { visibleGroups } from '../src/lib/settingsRows'
import { seedRows } from './rowsFixture'
import { defaultBase, deviceFamily, platform } from '../src/lib/client'
import { goOtherEntry, resetThisDevice } from '../src/components/OtherEntry'
import { authStateSync, handleNotifyEvent } from '../src/lib/notifyPrefs'

const g = globalThis as any
const popped: any[] = []
g.Notification = class { static permission = 'granted'; onclick: any; onclose: any; constructor(_t: string, o: any) { popped.push(this); (this as any).tag = o.tag } close() {} }
g.document.hasFocus = () => false
g.focus ??= () => {}
g.isSecureContext = true

test('Windows 壳：原生桥在，但向 Core 报 web、设备算电脑', () => {
  assert.equal(isNative(), true)
  assert.equal(isWindowsShell(), true)
  assert.equal(platform(), 'web')
  assert.equal(deviceFamily(), 'computer')
})

test('Windows 壳：不算 Mac 壳，设置里不列钥匙串密码页', () => {
  assert.equal(isMacShell(), false)
  seedRows()
  const keys = visibleGroups().flat().map((r) => r.key)
  assert.ok(keys.includes('about'))
  assert.ok(!keys.includes('vault'))
})

test('Windows 壳：通知授权按浏览器读，事件到了页面自己弹，点开让壳显示窗口', () => {
  assert.equal(authStateSync(), 'granted')
  handleNotifyEvent({ event: 'bot_message', ts_ms: Date.now(), payload: { session_id: 'main', message_id: 'w1', title: 'Familiar', preview: 'hi', source: 'proactive' } })
  assert.equal(popped.length, 1)
  assert.equal(popped[0].tag, 'msg:main:msg')
  popped[0].onclick()
  assert.ok(posted.some((m) => m.type === 'window.show'))
})

test('Windows 壳：不声明原生文件能力，不发 file.*', async () => {
  assert.equal(shellCan('files'), false)
  assert.equal(nativeFiles(), false)
  const before = posted.length
  assert.equal(await nativeCall({ type: 'file.open', mode: 'save', url: '/v1/files/x', name: 'x.zip', key: 'k' }), null)
  assert.equal(posted.length, before)
})

test('Windows 壳：下载是不带令牌地址的 <a download>，用产物的下载名，不发 file.*', () => {
  const made: any[] = []
  const doc = g.document
  const saved = { createElement: doc.createElement, body: doc.body }
  doc.createElement = (tag: string) => { const a: any = { tag, clicked: 0, removed: 0, click() { a.clicked++ }, remove() { a.removed++ } }; made.push(a); return a }
  doc.body = { appendChild: (a: any) => { a.attached = true } }
  const before = posted.length
  try {
    browserDownload((p) => `http://core.local${p}${p.includes('?') ? '&' : '?'}access_token=tk`, '/v1/artifacts/art_1/versions/2/file', '周报 第 2 版.docx')
    browserDownload((p) => `http://core.local${p}`, 'https://cdn.example.com/x.zip', 'x.zip')
  } finally { Object.assign(doc, saved) }
  assert.equal(made.length, 2)
  assert.deepEqual([made[0].href, made[0].download, made[0].rel], ['http://core.local/v1/artifacts/art_1/versions/2/file', '周报 第 2 版.docx', 'noopener'])
  assert.ok(made.every((a) => !/access_token=/.test(String(a.href))), 'URL 不泄漏 bearer token')
  assert.ok(made.every((a) => a.attached && a.clicked === 1 && a.removed === 1))
  assert.equal(made[1].href, 'https://cdn.example.com/x.zip')
  assert.equal(posted.length, before)
})

test('Windows 壳：剪贴板口令不问壳，改用浏览器剪贴板', async () => {
  const before = posted.length
  assert.equal(await readClipboardCode(), null)
  assert.ok(!posted.slice(before).some((m) => m.type === 'clipboard.share_code'))
})

test('Windows 壳：自选入口交壳保存，下次启动注入', async () => {
  assert.equal(shellCan('custom_entry'), true)
  const e = { url: 'https://relay.example.com/h/abc', host_id: 'abc', saved_at: 1 }
  await saveCustomEntry(e)
  assert.deepEqual(posted.at(-1), { type: 'entry.custom.set', entry: e })
  assert.deepEqual(customEntry(), e)
})

const winKnown = new Set([...readFileSync('../windows/src/bridge.ts', 'utf8').matchAll(/^\s*case '([\w.]+)':/gm)].map((m) => m[1]))

test('Windows 壳：发往原生的每条消息，要么 Windows 壳认识，要么因为它没声明这项能力而不发', () => {
  assert.ok(winKnown.has('session.save') && winKnown.has('entry.custom.set'))
  const unknown = (Object.keys(NATIVE_MESSAGES) as NativeType[]).filter((t) => shellAccepts(t) && !winKnown.has(t))
  assert.deepEqual(unknown, [])
})

test('包内地址只取显式入口，缺件、异常地址或回首启都不再访问默认端口', () => {
  const { location, __PAM_NATIVE__ } = g
  try {
    g.location = { protocol: 'app:', origin: 'app://familiar' }
    g.__PAM_NATIVE__ = { ...__PAM_NATIVE__, firstOpen: false, session_pending: false }
    for (const bad of [null, '', 'not-a-url', 'file:///bad', 'https://u:p@core.test', 'http://core.test/#join=secret']) {
      g.__PAM_NATIVE__.core_base = bad
      assert.equal(defaultBase(), '')
    }
    g.__PAM_NATIVE__.core_base = 'http://127.0.0.1:18820/'
    assert.equal(defaultBase(), 'http://127.0.0.1:18820')
    g.__PAM_NATIVE__.firstOpen = true
    assert.equal(defaultBase(), '')
    g.location = { protocol: 'https:', origin: 'https://browser.example' }
    assert.equal(defaultBase(), 'https://browser.example')
  } finally { Object.assign(g, { location, __PAM_NATIVE__ }) }
})

test('换地址不发重置信号，明确确认后才清除此设备设置', () => {
  const { confirm } = g
  try {
    goOtherEntry()
    assert.deepEqual(posted.at(-1), { type: 'firstopen.show', drop: true })
    const before = posted.length
    g.confirm = () => false
    resetThisDevice()
    assert.equal(posted.length, before)
    g.confirm = () => true
    resetThisDevice()
    assert.deepEqual(posted.at(-1), { type: 'firstopen.show', drop: true, reset: true })
  } finally { g.confirm = confirm }
})

test('Windows 壳：清会话用 session.clear + firstopen.show(drop) 清原生会话并回包内分流页', async () => {
  await new Promise((r) => setTimeout(r, 0))
  const before = posted.length
  clearSession()
  await new Promise((r) => setTimeout(r, 0))
  assert.deepEqual(posted.slice(before), [{ type: 'session.clear' }, { type: 'firstopen.show', drop: true }])
})
