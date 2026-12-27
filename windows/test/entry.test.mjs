import assert from 'node:assert/strict'
import * as path from 'node:path'
import { test } from 'node:test'
import { APP_ORIGIN, FIRST_OPEN_URL, appFile, appReloadUrl, entryUrl, isFirstOpen, isRelayUrl, joinLoadUrl, joinStartUrl, joinedAlreadyText, pageEntryUrl, probeEntry } from '../dist/entry.js'
import { originOf, sameOrigin } from '../dist/navigation.js'

const RELAY = 'https://relay.example/h/ovfhx4r6tihnqhrg/'
const RELAY_BARE = 'https://relay.example/h/ovfhx4r6tihnqhrg'

test('an entry the user types: http(s) only, scheme optional, query and hash dropped', () => {
  assert.equal(entryUrl('relay.yoliyoli.uk/h/xxx'), 'https://relay.yoliyoli.uk/h/xxx/')
  assert.equal(entryUrl(' http://192.168.1.5:18820 '), 'http://192.168.1.5:18820/')
  assert.equal(entryUrl('https://relay.example/h/abc/?token=1#/chat'), 'https://relay.example/h/abc/')
  for (const bad of ['file:///C:/x', 'javascript:alert(1)', 'app://familiar/', 'https://user:pw@evil.example/', '', '   ', 42, null]) {
    assert.equal(entryUrl(bad), null, String(bad))
  }
})

test('isRelayUrl: only http(s)://<host>/h/<16 base32 host_id>(/…) is a relay entry; pageEntryUrl drops it', () => {
  for (const u of [
    RELAY,
    RELAY_BARE,
    'http://relay.example/h/ovfhx4r6tihnqhrg',
    'https://relay.example/h/ovfhx4r6tihnqhrg/v1/health',
    'https://relay.example/h/ovfhx4r6tihnqhrg/?token=1#/chat',
    'https://relay.example/h/OVFHX4R6TIHNQHRG/',
    'relay.example/h/ovfhx4r6tihnqhrg',
  ]) {
    assert.equal(isRelayUrl(u), true, String(u))
  }
  for (const u of [
    'https://relay.example/h/abc',
    'https://relay.example/h/help',
    'https://relay.example/h/ovfhx4r6tihnqhrgx',
    'https://relay.example/h/ovfhx4r6tihnqhr',
    'https://relay.example/api/h/ovfhx4r6tihnqhrg',
    'https://relay.example/',
    'app://familiar/h/ovfhx4r6tihnqhrg',
    'file:///h/ovfhx4r6tihnqhrg',
    'javascript:alert(1)',
    '', null, undefined, 42,
  ]) {
    assert.equal(isRelayUrl(u), false, String(u))
  }
  assert.equal(pageEntryUrl(RELAY), null)
  assert.equal(pageEntryUrl(RELAY_BARE), null)
  assert.equal(pageEntryUrl('https://core.example'), 'https://core.example/')
  assert.equal(pageEntryUrl('file:///x'), null)
})

test('the app: origin is ours alone; opaque schemes are never "same origin" as it', () => {
  assert.equal(originOf('app://familiar/index.html#/x'), APP_ORIGIN)
  assert.equal(sameOrigin('app://familiar/assets/a.js', FIRST_OPEN_URL), true)
  for (const url of ['javascript:alert(1)', 'data:text/html,x', 'about:blank', 'file:///etc/passwd', 'app://evil/', 'app://familiar@evil/', 'blob:null/1']) {
    assert.equal(sameOrigin(url, FIRST_OPEN_URL), false, url)
  }
  assert.equal(sameOrigin('data:text/html,x', 'data:text/html,y'), false)
})

test('appReloadUrl: same bundled app origin gets a nonce query so Chromium reloads the document instead of a same-document hash navigation', () => {
  assert.equal(appReloadUrl(FIRST_OPEN_URL, `${FIRST_OPEN_URL}#own`, 123), `${FIRST_OPEN_URL}?_r=123#own`, 'index.html → #own keeps the hash and adds _r')
  assert.equal(appReloadUrl(`${FIRST_OPEN_URL}#/settings`, FIRST_OPEN_URL, 456), `${FIRST_OPEN_URL}?_r=456`, '#/settings → index.html adds _r')
  assert.equal(appReloadUrl(FIRST_OPEN_URL, `${FIRST_OPEN_URL}#join=abc`, 789), `${FIRST_OPEN_URL}#join=abc`, '#join= hot deep link is left untouched for the hashchange handler')
  assert.equal(appReloadUrl('http://127.0.0.1:18820/', `${FIRST_OPEN_URL}#own`, 789), `${FIRST_OPEN_URL}#own`, 'cross-origin switch to the bundled page adds no _r')
  const web = path.resolve('/opt/Familiar/resources/Core/web')
  assert.equal(appFile(web, appReloadUrl(FIRST_OPEN_URL, `${FIRST_OPEN_URL}#own`, 123)), path.join(web, 'index.html'), '_r does not change which bundled file is served')
})

test('app:// paths map into the bundled web directory and never out of it', () => {
  const web = path.resolve('/opt/Familiar/resources/Core/web')
  assert.equal(appFile(web, 'app://familiar/'), path.join(web, 'index.html'))
  assert.equal(appFile(web, 'app://familiar/index.html#/settings'), path.join(web, 'index.html'))
  assert.equal(appFile(web, 'app://familiar/assets/index-abc.js'), path.join(web, 'assets', 'index-abc.js'))
  assert.equal(appFile(web, 'app://familiar/chat'), path.join(web, 'index.html'), 'hash router: extensionless paths get the app')
  assert.equal(appFile(web, 'app://familiar/..%2F..%2Fsecret.txt'), null)
  assert.equal(appFile(web, 'app://familiar/%2e%2e/%2e%2e/secret.txt'), path.join(web, 'secret.txt'), 'the URL parser collapses dot segments at the root')
  assert.equal(appFile(web, 'app://evil/index.html'), null)
  assert.equal(appFile(web, 'app://familiar/%E0%A4%A'), null)
  const win = 'C:\\Program Files\\Familiar\\resources\\Core\\web'
  assert.equal(appFile(win, 'app://familiar/assets/a.css', path.win32), `${win}\\assets\\a.css`)
  assert.equal(appFile(win, 'app://familiar/..%5C..%5Cx.txt', path.win32), null)
})

test('probeEntry: only Core health with core_id is accepted; relay URLs are rejected without probing', async () => {
  const seen = []
  assert.equal(await probeEntry('http://192.168.1.5:18820/', async (u) => { seen.push(u); return { ok: false, status: 404 } }), false)
  assert.equal(await probeEntry(RELAY, async (u) => {
    seen.push(u)
    return { ok: true, json: async () => ({ ok: true, core_id: 'ovfhx4r6tihnqhrg', relay: true }) }
  }), false, 'a relay URL is never accepted as an entry')
  assert.equal(await probeEntry('https://core.example/', async () => ({ ok: true, json: async () => ({ ok: true, core_id: 'mine' }) })), true)
  assert.equal(await probeEntry('https://site.example/', async () => ({ ok: true, json: async () => ({ ok: true, relay: true }) })), false, 'the old relay flag alone is not enough')
  assert.equal(await probeEntry('https://site.example/s/', async () => ({ ok: true, json: async () => { throw new Error('HTML page') } })), false)
  assert.equal(await probeEntry('https://site.example/', async () => ({ ok: true, json: async () => ({ ok: true }) })), false)
  assert.deepEqual(seen, ['http://192.168.1.5:18820/v1/health'], 'relay URLs are rejected before any fetch')
  assert.equal(await probeEntry('https://bad.example/', async () => { throw new TypeError('fetch failed') }), false)
  const t0 = Date.now()
  const hang = (_u, init) => new Promise((_, rej) => init.signal.addEventListener('abort', () => rej(new Error('aborted'))))
  assert.equal(await probeEntry('http://10.0.0.9/', hang), false)
  const ms = Date.now() - t0
  assert.ok(ms >= 2900 && ms < 4000, `http gives up after about 3 s, took ${ms} ms`)
})

const JOIN = 'eyJ2IjoxLCJ0IjoiYWJjIn0'

test('a join link that arrives as an argument: both web forms and the app scheme go to the bundled page', () => {
  // 非中继网页入口也只传递 hash，由包内前端兑换
  const direct = `https://core.example/#join=${JOIN}`
  assert.equal(joinStartUrl(direct), FIRST_OPEN_URL)
  assert.equal(joinLoadUrl(direct), `${FIRST_OPEN_URL}#join=${JOIN}`)
  // 中继网页没有可加载的页面：即使链接是 https://<relay>/h/<id>#join=… 也转包内分流页（载荷进 hash），绝不直接加载中继 URL
  const relayJoin = `https://relay.example/h/abcdefghijklmnop#join=${JOIN}`
  assert.equal(joinStartUrl(relayJoin), FIRST_OPEN_URL)
  assert.equal(joinLoadUrl(relayJoin), `${FIRST_OPEN_URL}#join=${JOIN}`)
  // 自家 scheme（系统会把它规范成 join/#…）：交给包内分流页
  assert.equal(joinStartUrl(`familiar://join#${JOIN}`), FIRST_OPEN_URL)
  assert.equal(joinStartUrl(`familiar://join/#${JOIN}`), FIRST_OPEN_URL)
  assert.equal(joinStartUrl(`familiar-gov://join#${JOIN}`), FIRST_OPEN_URL)
  assert.equal(joinLoadUrl(`familiar://join#${JOIN}`), `${FIRST_OPEN_URL}#join=${JOIN}`)
  // 不是加入链接：null（调用方按普通参数处理，不做任何跳转）
  for (const bad of [null, undefined, '', '   ', `https://relay.example/h/abcdefghijklmnop`, `https://core.example/h/abcdefghijklmnop#join=`, 'familiar://join', 42]) {
    assert.equal(joinStartUrl(bad), null, String(bad))
  }
})

test('signed in and a join link arrives: one readable line, same words as the Mac app', () => {
  assert.equal(joinedAlreadyText('zh-CN').message, '这台电脑已经连接了 Familiar')
  assert.equal(joinedAlreadyText('en').message, 'This computer is already connected to Familiar')
  assert.equal(joinedAlreadyText(undefined).message, '这台电脑已经连接了 Familiar')
})
