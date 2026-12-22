// 口令页 /s 的档位（site/public/_site/site.js deepLinkScheme + s.html）：分享链接带的 ?channel=<档> 决定唤起哪个 scheme；
// 拿不到 identity.js 时「打开 Familiar」要按掉（不再静默挑 open 档唤起）。
// 怎么跑：cd site && node --test test/   或仓库根 node --test site/test/*.mjs
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import vm from 'node:vm'

const SRC = readFileSync(new URL('../public/_site/site.js', import.meta.url), 'utf8')
const HTML = readFileSync(new URL('../public/s.html', import.meta.url), 'utf8')
// 站点上真实的那份（ops/ci/gen_site_assets.py 从 profiles 的 identity 段生成）
const IDENTITY = JSON.parse(/window\.FAMILIAR_IDENTITY = (\{[\s\S]*?\n\})/.exec(
  readFileSync(new URL('../public/_site/identity.js', import.meta.url), 'utf8'))[1])

/** 在假浏览器里跑 site.js：identity 给了就等于 _site/identity.js 已经加载好；不给就是没加载出来。 */
function boot({ search = '', identity = null, ua = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)' } = {}) {
  const warned = []
  const iframes = []
  const win = { FAMILIAR_T: { zh: {}, en: {} } }
  if (identity) win.FAMILIAR_IDENTITY = identity
  const el = (tag) => {
    const e = { tag, style: {}, children: [], setAttribute() {}, getAttribute() { return null }, remove() {},
      classList: { add() {}, remove() {} }, appendChild(c) { this.children.push(c); return c } }
    if (tag === 'iframe') iframes.push(e)
    return e
  }
  const ctx = {
    window: win, navigator: { userAgent: ua, language: 'zh-CN' },
    location: { search, origin: 'https://familiar.test', hash: '', href: 'https://familiar.test/s' + search },
    document: { head: el('head'), documentElement: {}, querySelectorAll: () => [], querySelector: () => null,
      createElement: el, body: el('body'), hidden: false },
    URLSearchParams, URL, setTimeout, clearTimeout, AbortController,
    console: { ...console, warn: (...a) => warned.push(a.join(' ')), error: () => {} },
    fetch: () => Promise.resolve({ ok: false }),
  }
  vm.createContext(ctx)
  vm.runInContext(SRC, ctx)
  return { P: win.FAMILIAR, iframes, warned }
}

test('?channel=official-cn：口令页唤起官方档的 scheme（不是 open 档的）', () => {
  const { P, iframes } = boot({ search: '?channel=official-cn', identity: IDENTITY })
  assert.equal(P.openAppReady(), true)
  assert.equal(P.deepLinkScheme(), IDENTITY.schemes.official)
  assert.notEqual(P.deepLinkScheme(), IDENTITY.default, '不带宽表参数时才是 default；带了官方档就不能用 open 档的 scheme')
  assert.equal(P.openApp('FAMILIAR-AAAA-BBBB-CCCC-DDDD', () => {}), true)
  assert.equal(iframes.length, 1)
  assert.equal(iframes[0].src, IDENTITY.schemes.official + '://share?code=FAMILIAR-AAAA-BBBB-CCCC-DDDD')
})

test('分享链接不带宽表参数 / 带宽表参数但认不出的：用 identity.js 的 default', () => {
  assert.equal(boot({ identity: IDENTITY }).P.deepLinkScheme(), IDENTITY.default)
  assert.equal(boot({ search: '?channel=nope', identity: IDENTITY }).P.deepLinkScheme(), IDENTITY.default)
  assert.equal(boot({ search: '?channel=official-global', identity: IDENTITY }).P.deepLinkScheme(), IDENTITY.schemes.officialGlobal)
})

test('没有 identity.js：不唤起、不猜档、不 console.warn；打开按钮没有可用的 scheme', () => {
  const { P, iframes, warned } = boot({ search: '?channel=official-cn' })
  assert.equal(P.openAppReady(), false)
  assert.equal(P.deepLinkScheme(), null)
  assert.equal(P.openApp('FAMILIAR-AAAA-BBBB-CCCC-DDDD', () => {}), false)
  assert.equal(iframes.length, 0, '没 scheme 就不许拼链接、不许挂 iframe')
  assert.deepEqual(warned, [], '以前是 console.warn 后照旧唤起 open 档：警告不算处理')
})

test('s.html：按 openAppReady 决定按钮能不能点，并留一行说明；两语言都有那句说明', () => {
  assert.match(HTML, /P\.openAppReady\(\)/, '口令页要按 scheme 是否可用决定「打开」按钮')
  assert.match(HTML, /openBtn\.disabled = true/)
  assert.match(HTML, /setAttribute\('aria-disabled', 'true'\)/)
  assert.match(HTML, /data-disabled/, '用 data- 属性标出「为什么不能点」，样式和排查都靠它')
  assert.match(HTML, /id="openOff"/)
  for (const lang of ['zh', 'en']) {
    const block = HTML.slice(HTML.indexOf(`  ${lang}: {`))
    assert.match(block, /open_off: '/, `${lang} 缺那一行说明`)
  }
  assert.doesNotMatch(HTML, /console\.warn/, '页面不许只是打个警告就照旧唤起')
})
