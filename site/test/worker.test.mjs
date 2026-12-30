// 干什么：公开站点 Worker（site/worker.js）的路由——只有 Core 的路径转源站，别的回 404 页（带下载页链接），/app 跳网页版，安装包回源不缓存；
//         另外核对站点自己的页面内容（隐私页可达、页脚有入口、术语统一）。
// 怎么跑（仓库根）：node --test site/test/worker.test.mjs（core/tests/test_site_worker.py 也会跑它）。不联网、不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import worker, { isCnMirrorRedirect, isImmutableInstaller, isInstaller, routeOf } from '../worker.js'

// 站点自己的页面（public/ 下），用来核页面内容：隐私页可达、页脚有入口、术语统一
const page = (name) => readFileSync(new URL(`../public/${name}`, import.meta.url), 'utf8')

test('routeOf — Core 的路径：接口、网页版入口及其资源、安装脚本、灵感页', () => {
  for (const p of ['/v1/health', '/v1/ws', '/v1/auth/login_request', '/v1/app/android-cn.apk', '/', '/index.html', '/assets/index-abc.js', '/mili/00-white/00-idle.webp', '/mili/swatch/05-stars.webp', '/mili/icon.png', '/sw.js', '/version.json', '/install', '/inspiration', '/inspiration/x.html', '/annual-report-viewer.html']) {
    assert.equal(routeOf(p), 'core', p)
  }
})

test('routeOf — 公开公网年报 URL uses Core’s existing HTTP share route', () => {
  assert.equal(routeOf('/v1/shared/one-time-capability'), 'core')
})

test('routeOf — 站点自己的页面', () => {
  for (const p of ['/download', '/download/ai-join.md', '/s', '/s/FAMILIAR-X', '/hosting', '/privacy', '/_site/site.js', '/.well-known/assetlinks.json']) assert.equal(routeOf(p), 'site', p)
})

test('routeOf — 别的都不转 Core：不再落到网页版的 SPA 回退', () => {
  for (const p of ['/admin', '/chat', '/v1', '/assets', '/mili', '/military/', '/installer', '/inspirationx', '/.env', '/wp-login.php', '/sw.js.map', '/download.html.bak',
    '/annual-report-viewer.html/', '/annual-report-viewer.html/x', '/annual-report-viewer', '/ANNUAL-REPORT-VIEWER.HTML', '/x/annual-report-viewer.html']) assert.equal(routeOf(p), 'none', p)
  assert.equal(routeOf('/app'), 'app'); assert.equal(routeOf('/app/'), 'app'); assert.equal(routeOf('/app/x'), 'app')
})

test('年报查看器 — 仅允许报告脚本运行在不透明源沙箱，不合成下载，官网入口按报告语言给', () => {
  const annualViewer = readFileSync(new URL('../../web/annual-report-viewer.html', import.meta.url), 'utf8')
  const annualViewerScript = readFileSync(new URL('../../web/src/annual-report-viewer.ts', import.meta.url), 'utf8')
  assert.match(annualViewer, /sandbox="allow-scripts"/)
  assert.doesNotMatch(annualViewer, /allow-downloads/)
  assert.doesNotMatch(annualViewer, /allow-same-origin/)
  assert.match(annualViewer, /script-src 'self'/)
  assert.match(annualViewer, /id="download-app"/)
  assert.doesNotMatch(annualViewer, /id="download-entry"/)
  assert.doesNotMatch(annualViewer, /\sdownload(?=\s|>|=)/) // 外层没有 <a download> 合成下载
  assert.doesNotMatch(annualViewer, /script-src[^;]*(?:https:|blob:|data:)/)
  assert.match(annualViewerScript, /script-src \\'unsafe-inline\\'/)
  assert.match(annualViewerScript, /connect-src \\'none\\'/)
  assert.match(annualViewerScript, /event\.source !== reportFrame\.contentWindow/)
  assert.match(annualViewerScript, /annual-report-png/)
  assert.match(annualViewerScript, /长按或右键/)
  assert.doesNotMatch(annualViewerScript, /URL\.createObjectURL|\.download\s*=\s*|new Blob\(/) // 走报告里的「长按/右键保存原图」面板
  assert.match(annualViewerScript, /target\.searchParams\.set\('lang', english \? 'en' : 'zh'\)/)
  assert.match(annualViewerScript, /downloadApp\.hidden = false/)
})

test('isInstaller — 只有 /v1/app/<file>，不含 manifest 和更深的路径', () => {
  assert.equal(isInstaller('/v1/app/android-cn.apk'), true)
  assert.equal(isInstaller('/v1/app/macos-zh.zip'), true)
  assert.equal(isInstaller('/v1/app/manifest'), false)
  assert.equal(isInstaller('/v1/app/asr-models/zh.json'), false)
  assert.equal(isInstaller('/v1/health'), false)
  assert.equal(isInstaller('/v1/app/i/0123456789abcdef/windows-zh.exe'), false)
})

test('isImmutableInstaller — 只认 /v1/app/i/<16 位小写十六进制>/<安装包>', () => {
  assert.equal(isImmutableInstaller('/v1/app/i/0123456789abcdef/windows-zh.exe'), true)
  assert.equal(isImmutableInstaller('/v1/app/i/0123456789abcdef/android-cn.apk'), true)
  assert.equal(isImmutableInstaller('/v1/app/i/0123456789abcdef/ios-control.ipa'), true)
  assert.equal(isImmutableInstaller('/v1/app/i/0123456789ABCDEF/macos-zh.zip'), false)
  assert.equal(isImmutableInstaller('/v1/app/i/0123456789abcde/macos-zh.zip'), false)
  assert.equal(isImmutableInstaller('/v1/app/i/0123456789abcdef/ota-manifest.json'), false)
  assert.equal(isImmutableInstaller('/v1/app/android-cn.apk'), false)
})

const env = {
  ASSETS: {
    async fetch(req) {
      const p = new URL(req.url).pathname
      if (p === '/404.html') return new Response('<a href="/download">下载页</a>', { status: 200 })
      if (p === '/download') return new Response('download', { status: 200 })
      return new Response('nope', { status: 404 })
    },
  },
}

test('官网 — /site 的补斜杠跳转、首页和媒体响应由 ASSETS 原样返回', async (t) => {
  t.mock.method(globalThis, 'fetch', () => assert.fail('官网不应回源'))
  assert.equal(routeOf('/sitemap'), 'none')
  for (const [path, asset] of [
    ['/site', Response.redirect('https://site.example/site/', 307)],
    ['/site/', new Response('homepage')],
    ['/site/?lang=en', new Response('English')],
    ['/site/media/icon.png', new Response('icon', { headers: { 'Content-Type': 'image/png' } })],
    ['/site/en/guide', new Response('guide')],
  ]) {
    const request = new Request(`https://site.example${path}`)
    assert.equal(routeOf(new URL(request.url).pathname), 'site', path)
    const ASSETS = { fetch(req) { assert.equal(req, request); return asset } }
    assert.equal(await worker.fetch(request, { ASSETS }), asset, path)
  }
})

test('官网 — 旧英文入口直接 301，覆盖 lang 并保留其他参数', async (t) => {
  t.mock.method(globalThis, 'fetch', () => assert.fail('旧英文入口不应回源'))
  const ASSETS = { fetch() { assert.fail('旧英文入口不应请求静态文件') } }
  for (const [path, target] of [
    ['/site/en', '/site/?lang=en'],
    ['/site/en/', '/site/?lang=en'],
    ['/site/en/index.html?step=0&lang=zh', '/site/?step=0&lang=en'],
    ['/site/en?tag=a&tag=b&lang=zh&lang=fr', '/site/?tag=a&tag=b&lang=en'],
  ]) {
    const request = new Request(`https://site.example${path}`)
    assert.equal(routeOf(new URL(request.url).pathname), 'site', path)
    const r = await worker.fetch(request, { ASSETS })
    assert.equal(r.status, 301, path)
    assert.equal(r.headers.get('Location'), `https://site.example${target}`, path)
  }
})

test('fetch — 未知路径回 404 页（带下载页链接），不请求源站', async () => {
  const seen = []
  const orig = globalThis.fetch
  globalThis.fetch = async (r) => { seen.push(r.url); return new Response('core') }
  try {
    const r = await worker.fetch(new Request('https://site.example/chat'), env)
    assert.equal(r.status, 404)
    assert.match(await r.text(), /href="\/download"/)
    const m = await worker.fetch(new Request('https://site.example/download/nothing-here'), env)
    assert.equal(m.status, 404)
    for (const p of ['/annual-report-viewer.html/', '/annual-report-viewer.html/x', '/annual-report-viewer', '/ANNUAL-REPORT-VIEWER.HTML']) {
      const n = await worker.fetch(new Request(`https://site.example${p}`), env)
      assert.equal(n.status, 404, p) // 只转发精确的 /annual-report-viewer.html
    }
    assert.deepEqual(seen, [])
  } finally { globalThis.fetch = orig }
})

test('fetch — Core 路径转源站；只有内容寻址安装包开边缘缓存；/app 302 到根路径并保留 query', async () => {
  const seen = []
  const orig = globalThis.fetch
  globalThis.fetch = async (r, init) => { seen.push([new URL(r.url).pathname, init?.cf?.cacheTtl, init?.cf?.cacheEverything]); return new Response('core') }
  try {
    assert.equal(await (await worker.fetch(new Request('https://site.example/v1/health'), env)).text(), 'core')
    await worker.fetch(new Request('https://site.example/v1/app/android-cn.apk?v=1'), env)
    await worker.fetch(new Request('https://site.example/v1/app/i/0123456789abcdef/android-cn.apk'), env)
    await worker.fetch(new Request('https://site.example/'), env)
    assert.deepEqual(seen, [['/v1/health', undefined, undefined], ['/v1/app/android-cn.apk', undefined, undefined],
      ['/v1/app/i/0123456789abcdef/android-cn.apk', undefined, true], ['/', undefined, undefined]])
    const a = await worker.fetch(new Request('https://site.example/app?lang=en'), env)
    assert.equal(a.status, 302)
    assert.equal(a.headers.get('Location'), 'https://site.example/?lang=en')
  } finally { globalThis.fetch = orig }
})

test('fetch — 年报查看页转 Core 并带隔离入口所需的安全响应头', async () => {
  const orig = globalThis.fetch
  const seen = []
  // Core 就算回了宽松/陈旧的头，Worker 也必须用固定策略覆盖（含缓存与 Referer）
  globalThis.fetch = async (r) => {
    seen.push(new URL(r.url).pathname)
    return new Response('<!doctype html><title>Annual report</title>', {
      status: 200,
      headers: {
        'Content-Type': 'text/html; charset=utf-8',
        'Content-Security-Policy': "default-src * 'unsafe-inline' 'unsafe-eval'",
        'Referrer-Policy': 'unsafe-url',
        'X-Content-Type-Options': 'sniff',
        'Cache-Control': 'public, max-age=3600',
      },
    })
  }
  try {
    const r = await worker.fetch(new Request('https://site.example/annual-report-viewer.html'), env)
    assert.equal(r.status, 200)
    assert.deepEqual(seen, ['/annual-report-viewer.html'])
    assert.equal(r.headers.get('Content-Type'), 'text/html; charset=utf-8')
    const csp = r.headers.get('Content-Security-Policy') ?? ''
    assert.match(csp, /default-src 'none'/)
    assert.match(csp, /frame-ancestors 'none'/)
    assert.match(csp, /script-src 'self'/)
    // The report is rendered in a script-enabled opaque-origin iframe. Its
    // inline painter inherits the outer policy container, so inline script is
    // limited to this dedicated page while external script origins stay off.
    assert.match(csp, /script-src 'self' 'unsafe-inline'/)
    assert.doesNotMatch(csp, /script-src[^;]*(?:https:|blob:|data:)/)
    assert.doesNotMatch(csp, /unsafe-eval|default-src \*/)
    assert.equal(r.headers.get('Referrer-Policy'), 'no-referrer')
    assert.equal(r.headers.get('X-Content-Type-Options'), 'nosniff')
    assert.equal(r.headers.get('Cache-Control'), 'no-store')
  } finally { globalThis.fetch = orig }
})

test('fetch — 安装包和 manifest 的缓存头照 Core 原样回给客户端：旧地址 no-store、内容寻址长缓存、manifest 不缓存', async () => {
  const core = {
    '/v1/app/windows-zh.exe': 'no-store',
    '/v1/app/i/0123456789abcdef/windows-zh.exe': 'public, max-age=31536000, immutable',
    '/v1/app/manifest': 'no-cache',
  }
  const orig = globalThis.fetch
  globalThis.fetch = async (r) => new Response('x', { headers: { 'Cache-Control': core[new URL(r.url).pathname] } })
  try {
    for (const [path, cc] of Object.entries(core)) {
      const r = await worker.fetch(new Request(`https://site.example${path}?platform=windows&channel=zh`), env)
      assert.equal(r.headers.get('Cache-Control'), cc, path)
    }
    globalThis.fetch = async () => new Response('x')  // Core 没给缓存头：旧地址仍按 no-store
    assert.equal((await worker.fetch(new Request('https://site.example/v1/app/android-cn.apk'), env)).headers.get('Cache-Control'), 'no-store')
  } finally { globalThis.fetch = orig }
})

test('fetch — /privacy 走静态资源（隐私政策是站点自己的页面），不转 Core', async () => {
  const seen = []
  const orig = globalThis.fetch
  globalThis.fetch = async (r) => { seen.push(new URL(r.url).pathname); return new Response('core') }
  try {
    const e = { ASSETS: { fetch: async (req) => (new URL(req.url).pathname === '/privacy' ? new Response('privacy', { status: 200 }) : new Response('nope', { status: 404 })) } }
    const r = await worker.fetch(new Request('https://site.example/privacy'), e)
    assert.equal(r.status, 200)
    assert.equal(await r.text(), 'privacy')
    assert.deepEqual(seen, [])   // 没有回源
  } finally { globalThis.fetch = orig }
})

test('privacy.html — 可从 /privacy 打开，页脚有入口，正文没有【待定】/[TBD] 审稿标记', () => {
  const privacy = page('privacy.html')
  assert.equal(/【待定】|\[TBD/.test(privacy), false, '隐私页不该留内部审稿标记')
  assert.match(privacy, /TestFlight 旧包/)   // 口径：iPhone 用网页版；装过 TestFlight 旧包的权限说明看安装文档
  assert.match(privacy, /安装文档/)
  for (const name of ['download.html', '404.html']) assert.match(page(name), /href="\/privacy"/, `${name} 页脚要有「隐私」入口`)
})

test('站点术语：统一说「加入链接」，没有「接入链接」', () => {
  for (const name of ['download.html', 'download/ai-join.md', 'download/ai-server.md']) {
    assert.equal(page(name).includes('接入链接'), false, name)
    assert.equal(page(name).includes('加入链接'), true, name)
  }
})

test('fetch — /v1/app/cn/<sha16>/<file> 按同仓 dl.json 核对 sha16 后 302 跳魔搭，不回源且防错版/开放重定向', async () => {
  const sha = 'f652f034f43a928501d155cda2692299480394cfec48451b9e070bcc560f97c8'
  const msUrl = 'https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=stable%2Fwindows-zh.exe'
  assert.equal(isCnMirrorRedirect(`/v1/app/cn/${sha.slice(0, 16)}/windows-zh.exe`), true)
  assert.equal(isCnMirrorRedirect(`/v1/app/cn/${sha.slice(0, 15)}/windows-zh.exe`), false)
  assert.equal(isCnMirrorRedirect(`/v1/app/cn/${sha.slice(0, 16)}/ota-manifest.json`), false)

  const seen = []
  const orig = globalThis.fetch
  globalThis.fetch = async (r) => { seen.push(r.url); return new Response('origin') }
  const dlEnv = (doc) => ({
    ASSETS: {
      async fetch(req) {
        if (new URL(req.url).pathname === '/_site/dl.json') return new Response(JSON.stringify(doc), { status: 200 })
        return new Response('nope', { status: 404 })
      },
    },
  })
  const goodDoc = {
    windows: {
      zh: {
        file: 'Familiar-windows-zh-v0.6.4.3.exe',
        sha256: sha,
        url: `https://familiar.yoliyoli.uk/v1/app/i/${sha.slice(0, 16)}/windows-zh.exe`,
        cn_url: msUrl,
      },
    },
  }
  try {
    for (const method of ['GET', 'HEAD']) {
      const r = await worker.fetch(new Request(`https://site.example/v1/app/cn/${sha.slice(0, 16)}/windows-zh.exe`, { method }), dlEnv(goodDoc))
      assert.equal(r.status, 302, method)
      assert.equal(r.headers.get('Location'), msUrl)
      assert.equal(r.headers.get('Cache-Control'), 'no-store')
    }
    const post = await worker.fetch(new Request(`https://site.example/v1/app/cn/${sha.slice(0, 16)}/windows-zh.exe`, { method: 'POST' }), dlEnv(goodDoc))
    assert.equal(post.status, 405)
    assert.equal(post.headers.get('Allow'), 'GET, HEAD')

    // 旧 sha16 / 错文件名 → 404（绝不把旧版跳去新版魔搭白下 261MB）
    for (const p of [`/v1/app/cn/${'0'.repeat(16)}/windows-zh.exe`, `/v1/app/cn/${sha.slice(0, 16)}/windows-en.exe`]) {
      const r = await worker.fetch(new Request(`https://site.example${p}`), dlEnv(goodDoc))
      assert.equal(r.status, 404, p)
      assert.equal(r.headers.get('Cache-Control'), 'no-store')
    }

    // 恶意/畸形 cn_url → 404（拒绝开放重定向）
    for (const badCn of [
      'https://evil.example/api/v1/datasets/a/b/repo?FilePath=windows-zh.exe',
      'http://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=windows-zh.exe',
      'https://www.modelscope.cn:443/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
      'https://www.modelscope.cn:/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
      'https://www.modelscope.cn:8443/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
      'https://www.modelscope.cn/API/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
      'https://www.modelscope.cn/api/v1/datasets/a/b/file/master/windows-zh.exe',
      'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=windows-zh.exe&auth_key=123',
      'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe&FilePath=stable%2Fwindows-zh.exe',
      'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-en.exe',
      'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fandroid-cn.apk',
      'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=..%2Fwindows-zh.exe',
      'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%5Cwindows-zh.exe',
      'https://www.modelscope.cn/api/v1/datasets/a/b\\repo?FilePath=stable%2Fwindows-zh.exe',
      'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=中文/windows-zh.exe',
      'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe&note=中文',
      'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe\x00',
      'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe\r\nX-Inject: 1',
      'https://www.modelscope.cn/api/v1/datasets/a/./repo?FilePath=stable%2Fwindows-zh.exe',
      'https://www.modelscope.cn/x/../api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
      'https://@www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
      'https:///www.modelscope.cn:443/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe',
      'https://www.modelscope.cn./api/v1/datasets/a/b/file/master/windows-zh.exe',
      'https://www.modelscope.cn/api/v1/datasets/a/b/repo?FilePath=stable%2Fwindows-zh.exe#frag',
    ]) {
      const badDoc = { windows: { zh: { ...goodDoc.windows.zh, cn_url: badCn } } }
      const r = await worker.fetch(new Request(`https://site.example/v1/app/cn/${sha.slice(0, 16)}/windows-zh.exe`), dlEnv(badDoc))
      assert.equal(r.status, 404, badCn)
    }
    assert.deepEqual(seen, [])
  } finally { globalThis.fetch = orig }
})
