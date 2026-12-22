import assert from 'node:assert/strict'
import * as path from 'node:path'
import { test } from 'node:test'
import { APP_ORIGIN, FIRST_OPEN_URL, appFile, entryUrl, fallbackUrls, isFirstOpen, joinStartUrl, joinedAlreadyText, preferLiveLocal, probeEntry, startUrl, trustedBootstrap } from '../dist/entry.js'
import { originOf, sameOrigin } from '../dist/navigation.js'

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

test('an entry the user types: http(s) only, scheme optional, query and hash dropped', () => {
  assert.equal(entryUrl('relay.yoliyoli.uk/h/xxx'), 'https://relay.yoliyoli.uk/h/xxx/')
  assert.equal(entryUrl(' http://192.168.1.5:18820 '), 'http://192.168.1.5:18820/')
  assert.equal(entryUrl('https://relay.example/h/abc/?token=1#/chat'), 'https://relay.example/h/abc/')
  for (const bad of ['file:///C:/x', 'javascript:alert(1)', 'app://familiar/', 'https://user:pw@evil.example/', '', '   ', 42, null]) {
    assert.equal(entryUrl(bad), null, String(bad))
  }
})

test('the app: origin is ours alone; opaque schemes are never "same origin" as it', () => {
  assert.equal(originOf('app://familiar/index.html#/x'), APP_ORIGIN)
  assert.equal(sameOrigin('app://familiar/assets/a.js', FIRST_OPEN_URL), true)
  for (const url of ['javascript:alert(1)', 'data:text/html,x', 'about:blank', 'file:///etc/passwd', 'app://evil/', 'app://familiar@evil/', 'blob:null/1']) {
    assert.equal(sameOrigin(url, FIRST_OPEN_URL), false, url)
  }
  assert.equal(sameOrigin('data:text/html,x', 'data:text/html,y'), false)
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
  assert.equal(startUrl({ env: 'http://127.0.0.1:5173', entry: FIRST_OPEN_URL }), 'http://127.0.0.1:5173/')
})

test('probeEntry: only Core or relay health is accepted', async () => {
  const seen = []
  assert.equal(await probeEntry('http://192.168.1.5:18820/', async (u) => { seen.push(u); return { ok: false, status: 404 } }), false)
  assert.equal(await probeEntry('https://core.example/', async () => ({ ok: true, json: async () => ({ ok: true, core_id: 'mine' }) })), true)
  assert.equal(await probeEntry('https://relay.example/h/id/', async () => ({ ok: true, json: async () => ({ ok: true, relay: true }) })), true)
  assert.equal(await probeEntry('https://site.example/s/', async () => ({ ok: true, json: async () => { throw new Error('HTML page') } })), false)
  assert.equal(await probeEntry('https://site.example/', async () => ({ ok: true, json: async () => ({ ok: true }) })), false)
  assert.deepEqual(seen, ['http://192.168.1.5:18820/v1/health'])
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

test('a join link that arrives as an argument: the web form is loaded as-is, the app scheme goes to the bundled split page', () => {
  // 网页入口写法（Core /v1/health 的 web_link、手机扫码同一条）：窗口直接加载它，页面自己擦 hash + Noise 兑换
  assert.equal(joinStartUrl(`https://relay.example/h/abcdefghijklmnop#join=${JOIN}`), `https://relay.example/h/abcdefghijklmnop#join=${JOIN}`)
  // 自家 scheme（系统会把它规范成 join/#…）：交给包内分流页
  assert.equal(joinStartUrl(`familiar://join#${JOIN}`), FIRST_OPEN_URL)
  assert.equal(joinStartUrl(`familiar://join/#${JOIN}`), FIRST_OPEN_URL)
  assert.equal(joinStartUrl(`familiar-gov://join#${JOIN}`), FIRST_OPEN_URL)
  // 不是加入链接：null（调用方按普通参数处理，不做任何跳转）
  for (const bad of [null, undefined, '', '   ', `https://relay.example/h/abcdefghijklmnop`, 'familiar://join', 42]) {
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
  // 用户自己选的入口 / 开发覆盖 / 会话里的远端：那是明确的意图，快路径不许改
  for (const route of [
    { kind: 'remote', url: 'https://relay.example/', reason: 'entry' },
    { kind: 'dev', url: 'http://127.0.0.1:3000/', reason: 'env' },
    { kind: 'local', url: 'http://127.0.0.1:18820', reason: 'local' },
  ]) {
    assert.deepEqual(preferLiveLocal(route, { installed: true, live: true, url: 'http://127.0.0.1:18820' }), { route, fast: false })
  }
})
