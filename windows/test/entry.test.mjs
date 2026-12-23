import assert from 'node:assert/strict'
import * as path from 'node:path'
import { test } from 'node:test'
import { APP_ORIGIN, FIRST_OPEN_URL, appFile, appReloadUrl, entryUrl, fallbackUrls, isFirstOpen, isRelayUrl, joinLoadUrl, joinStartUrl, joinedAlreadyText, pageEntryUrl, preferLiveLocal, probeEntry, startUrl, trustedBootstrap } from '../dist/entry.js'
import { originOf, sameOrigin } from '../dist/navigation.js'

const RELAY = 'https://relay.example/h/ovfhx4r6tihnqhrg/'
const RELAY_BARE = 'https://relay.example/h/ovfhx4r6tihnqhrg'

test('no factory entry: with nothing saved the window shows the bundled first-open page', () => {
  assert.equal(startUrl({}), FIRST_OPEN_URL)
  assert.equal(startUrl({ env: '', entry: null, sessionBase: undefined }), FIRST_OPEN_URL)
  assert.equal(isFirstOpen(FIRST_OPEN_URL), true)
})

test('start order: dev override, then the chosen entry, then an old saved session', () => {
  assert.equal(startUrl({ env: 'http://127.0.0.1:5173', entry: 'https://a.example/', sessionBase: 'https://b.example' }), 'http://127.0.0.1:5173/')
  assert.equal(startUrl({ entry: 'https://a.example/', sessionBase: 'https://b.example' }), 'https://a.example/')
  assert.equal(startUrl({ sessionBase: 'https://relay.example/h/abc' }), 'https://relay.example/h/abc/')
  assert.equal(startUrl({ entry: 'javascript:alert(1)' }), FIRST_OPEN_URL)
})

test('relay URLs are never page entries: entry / session / bootstrap fall back to the bundled first-open page', () => {
  assert.equal(startUrl({ entry: RELAY }), FIRST_OPEN_URL)
  assert.equal(startUrl({ entry: RELAY_BARE }), FIRST_OPEN_URL)
  assert.equal(startUrl({ sessionBase: RELAY_BARE }), FIRST_OPEN_URL)
  assert.equal(startUrl({ entry: RELAY, sessionBase: 'https://core.example/' }), FIRST_OPEN_URL, 'an explicit relay entry is never loaded')
  assert.equal(startUrl({ entry: 'https://core.example/', sessionBase: RELAY_BARE }), 'https://core.example/', 'a non-relay entry still wins over a relay session')
  assert.equal(startUrl({ entry: FIRST_OPEN_URL, sessionBase: RELAY_BARE }), FIRST_OPEN_URL, 'a relay session is not a usable page session for the chosen split page')
  assert.equal(startUrl({ bootstrap: [RELAY_BARE] }), FIRST_OPEN_URL)
  assert.equal(startUrl({ env: RELAY_BARE, entry: 'https://core.example/' }), 'https://core.example/', 'a relay dev override is not a loadable page entry')
})

test('fallbackUrls never puts a relay URL into the rotation', () => {
  assert.deepEqual(fallbackUrls({ entry: RELAY, bootstrap: ['https://owner.example/'] }), [FIRST_OPEN_URL])
  assert.deepEqual(fallbackUrls({ sessionBase: RELAY_BARE, bootstrap: ['https://owner.example/'] }), [FIRST_OPEN_URL])
  assert.deepEqual(fallbackUrls({ entry: 'https://mine.example/', bootstrap: [RELAY, 'https://owner.example/'] }), ['https://mine.example/', 'https://owner.example/'])
})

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

test('"use a different entry" from the approval page sticks until the user signs in somewhere', () => {
  const bootstrap = ['https://heyi.example/']
  assert.equal(startUrl({ bootstrap }), 'https://heyi.example/', 'a fresh install still opens the factory entry')
  assert.equal(startUrl({ entry: FIRST_OPEN_URL, bootstrap }), FIRST_OPEN_URL)
  assert.deepEqual(fallbackUrls({ entry: FIRST_OPEN_URL, bootstrap }), [FIRST_OPEN_URL], 'the split page never rotates to the factory entry')
  assert.equal(startUrl({ entry: FIRST_OPEN_URL, sessionBase: 'https://relay.example/h/abc', bootstrap }), 'https://relay.example/h/abc/', 'signed in: go to the session')
  assert.equal(startUrl({ entry: FIRST_OPEN_URL, sessionBase: RELAY, bootstrap }), FIRST_OPEN_URL, 'a relay session cannot load a page: stay on the bundled page')
  assert.equal(startUrl({ env: 'http://127.0.0.1:5173', entry: FIRST_OPEN_URL }), 'http://127.0.0.1:5173/')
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

test('factory entry only applies to a computer that already joined that Core', () => {
  const seed = ['https://owner.example/']
  assert.deepEqual(trustedBootstrap(seed, [null, undefined]), [], 'a fresh install from a forwarded package starts at first-open')
  assert.equal(startUrl({ bootstrap: trustedBootstrap(seed, [null, undefined]) }), FIRST_OPEN_URL)
  assert.deepEqual(trustedBootstrap(seed, ['https://friend.example/']), [])
  assert.deepEqual(trustedBootstrap(seed, [null, 'https://owner.example']), seed)
})


const JOIN = 'eyJ2IjoxLCJ0IjoiYWJjIn0'

test('a join link that arrives as an argument: a non-relay web form loads as-is; a relay web form and the app scheme go to the bundled split page', () => {
  // 非中继网页入口写法：窗口直接加载它，页面自己擦 hash + Noise 兑换
  const direct = `https://core.example/#join=${JOIN}`
  assert.equal(joinStartUrl(direct), direct)
  assert.equal(joinLoadUrl(direct), direct)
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

// ---- P9：启动时的活核快路径 ----
// 登录自启的看护常常已经把本机核起好了；这时窗口不该还绕道分流页让用户再点一次「在这台电脑上运行」。
test('a healthy local core on the default port wins over the first-open page (P9 fast path)', () => {
  const firstOpen = { kind: 'first-open', url: FIRST_OPEN_URL, reason: 'first-open' }
  const picked = preferLiveLocal(firstOpen, { installed: true, live: true, url: 'http://127.0.0.1:18820' })
  assert.deepEqual(picked, { route: { kind: 'local', url: 'http://127.0.0.1:18820', reason: 'local' }, fast: true },
    '活核在答话：直接进它，不绕道分流页')
  // 已经装好但核没起（第一个进程、断网重开）：照旧走分流页 / 本机核入口，不乱跳
  assert.deepEqual(preferLiveLocal(firstOpen, { installed: true, live: false, url: 'http://127.0.0.1:18820' }),
    { route: firstOpen, fast: false })
  // 还没装（没有 config.toml）：哪怕端口上有人在答话也不接管（那不是这台电脑的 Familiar）
  assert.deepEqual(preferLiveLocal(firstOpen, { installed: false, live: true, url: 'http://127.0.0.1:18820' }),
    { route: firstOpen, fast: false })
  // 用户自己选的入口 / 开发覆盖 / 会话里的远端 / 包内前端连中继：那是明确的意图，快路径不许改
  for (const route of [
    { kind: 'relay', url: FIRST_OPEN_URL, reason: 'relay' },
    { kind: 'remote', url: 'https://core.example/', reason: 'entry' },
    { kind: 'dev', url: 'http://127.0.0.1:3000/', reason: 'env' },
    { kind: 'local', url: 'http://127.0.0.1:18820', reason: 'local' },
  ]) {
    assert.deepEqual(preferLiveLocal(route, { installed: true, live: true, url: 'http://127.0.0.1:18820' }), { route, fast: false })
  }
})
