// 干什么：下载按钮在「回源链路不通」时的真浏览器回归（11-16 sunny：朋友分享落地页 /s#FAMILIAR-… 里「装上 Familiar · Windows」的下载按钮一直是「…」）。
//   起一个只给 site/public 静态文件的本机服务，用路由拦截模拟线上：/v1/app/manifest 全挂住 / 慢 10 秒 / dl.json 正常或挂住 / 国内镜像 503，
//   断言按钮最迟 N 秒内出现、指向能用的链接、dl.json 也没有时写「即将开放」而不是停在「…」；manifest 随后到了会无缝刷新；镜像不抢主按钮。
// 怎么跑（site/ 下）：PW=<playwright-core 目录> CHROME=<浏览器> node test/download-resilience.mjs [输出截图目录]
//   daheng：PW=/home/ai/codex-echo-demo-v0210/desktop/node_modules/playwright-core CHROME=~/.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell
//   SITE=https://familiar.yoliyoli.uk 时不起本机服务、不拦截任何请求，只对线上真实页面断言「N 秒内出现可用按钮」（部署后冒烟用）。
// 退出码：失败的断言数。不连任何真实 Core。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const OUT = process.argv[2] || ''
if (OUT) fs.mkdirSync(OUT, { recursive: true })
const PUBLIC = new URL('../public/', import.meta.url).pathname
const LIVE = process.env.SITE || ''
let fails = 0
const ok = (cond, msg) => { if (cond) console.log('  ✓', msg); else { fails++; console.log('  ✗', msg) } }

// ── 本机静态服务（模拟 Cloudflare 的静态资源）──
const MIME = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.png': 'image/png' }
const srv = http.createServer((req, res) => {
  let p = decodeURIComponent(new URL(req.url, 'http://x').pathname)
  if (p === '/download') p = '/download.html'
  if (p === '/s') p = '/s.html'
  const f = path.join(PUBLIC, p)
  if (!f.startsWith(PUBLIC) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) { res.writeHead(404); res.end('nope'); return }
  res.writeHead(200, { 'content-type': MIME[path.extname(f)] || 'application/octet-stream', 'cache-control': 'no-cache' }); fs.createReadStream(f).pipe(res)
})
if (!LIVE) await new Promise((r) => srv.listen(0, '127.0.0.1', r))
const BASE = LIVE || `http://127.0.0.1:${srv.address().port}`

const MIRROR_HOST = 'dl.example.test:28811'   // 国内镜像：https + 域名（http 地址浏览器当混合内容下载取消，页面不用）
const sha = (c) => c.repeat(64)
const FILE = { windows: 'windows-zh.exe', mac: 'macos-zh.zip', android: 'android-cn.apk' }
const DL_ENTRY = (f, c) => ({ url: `https://familiar.yoliyoli.uk/v1/app/${f}`, version: '0.3.9', build: 111, size: 1 << 20, sha256: sha(c) })
const DL_JSON = { ready: true, mac: { zh: DL_ENTRY(FILE.mac, 'a'), en: DL_ENTRY('macos-en.zip', 'b') }, android: { cn: DL_ENTRY(FILE.android, 'c'), global: DL_ENTRY('android-global.apk', 'd') },
  windows: { zh: DL_ENTRY(FILE.windows, 'e'), en: DL_ENTRY('windows-en.exe', 'f') } }
const MANIFEST = (f, c, build, mirror = true) => ({ version: `0.3.9.${build}+${build}`, build, url: `/v1/app/i/${c.repeat(16)}/${f}`, sha256: sha(c), size: 2 << 20, notes: '', ...(mirror ? { mirror: `https://${MIRROR_HOST}/v1/app/i/${c.repeat(16)}/${f}` } : {}) })
const MANIFESTS = { 'platform=macos&channel=zh': MANIFEST(FILE.mac, '1', 222), 'platform=android&channel=cn': MANIFEST(FILE.android, '2', 222), 'platform=windows&channel=zh': MANIFEST(FILE.windows, '3', 222) }

/** manifest：'ok' 正常 | 'hang' 一直不回 | {slow: 毫秒} 慢 | 'err' 回 502；dl：'ok' | 'hang' | '404'；mirror：镜像源站 /healthz：'ok' 通 | 'down' 连不上 | 'hang' 不回 */
async function open(name, { manifest = 'ok', dl = 'ok', ua, lang = 'zh', page: pg = '/download', hash = '', mobile = false, mirror = 'ok', plainMirror = false } = {}) {
  const ctx = await browser.newContext({ viewport: { width: 1100, height: 900 }, ...(ua ? { userAgent: ua } : {}), ...(mobile ? { isMobile: true } : {}) })
  const page = await ctx.newPage()
  const seen = { mirror: [], manifest: [], dl: 0 }
  if (!LIVE) {
    await page.route(`https://${MIRROR_HOST}/**`, (r) => {
      seen.mirror.push(new URL(r.request().url()).pathname)
      if (mirror === 'hang') return
      if (mirror === 'down') return r.abort('connectionrefused')
      return r.fulfill({ status: 200, contentType: 'text/plain', body: 'ok\n' })
    })
    await page.route('**/_site/dl.json*', async (r) => {
      seen.dl++
      if (dl === 'hang') return // 不回应
      if (dl === '404') return r.fulfill({ status: 404, body: 'nope' })
      return r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(DL_JSON) })
    })
    await page.route('**/v1/app/manifest*', async (r) => {
      const q = new URL(r.request().url()).search.slice(1)
      seen.manifest.push(q)
      if (manifest === 'hang') return
      if (manifest === 'err') return r.fulfill({ status: 502, body: 'bad gateway' })
      if (manifest && manifest.slow) await new Promise((x) => setTimeout(x, manifest.slow))
      let body = MANIFESTS[q.replace(/^.*?(platform=)/, '$1')]
      if (body && plainMirror) body = { ...body, mirror: body.mirror.replace(`https://${MIRROR_HOST}`, 'http://203.0.113.9:28811') }
      return r.fulfill({ status: body ? 200 : 404, contentType: 'application/json', body: JSON.stringify(body || { error: 'not_found' }) }).catch(() => {})
    })
    await page.route('**/v1/app/**', (r) => (/manifest/.test(r.request().url()) ? r.fallback() : r.fulfill({ status: 200, contentType: 'application/octet-stream', body: 'x' })))
  }
  const t0 = Date.now()
  await page.goto(`${BASE}${pg}${lang === 'en' ? '?lang=en' : ''}${hash}`, { waitUntil: 'domcontentloaded' })
  return { ctx, page, seen, t0, name }
}
const btn = (page, kind) => page.locator(`.dl-btn[data-kind=${kind}]`)
/** 等按钮「定下来」：有 href（可下载）或文字不再是「获取中… / Loading…」；返回用了多少毫秒，超过 limit 返回 -1 */
async function settle(h, kind, limit) {
  try {
    await h.page.waitForFunction((k) => { const a = document.querySelector(`.dl-btn[data-kind=${k}]`); return a && (a.getAttribute('href') || !/…/.test(a.textContent)) }, kind, { timeout: limit })
  } catch { return -1 }
  return Date.now() - h.t0
}
const state = async (h, kind) => ({ href: await btn(h.page, kind).getAttribute('href'), text: (await btn(h.page, kind).textContent()).trim(), disabled: await btn(h.page, kind).getAttribute('aria-disabled') })
const shot = async (h, n) => { if (OUT) await h.page.screenshot({ path: path.join(OUT, `${n}.png`) }) }
/** 主链接真的能下载：同源 HEAD 回 2xx（线上冒烟用真实地址；本机用上面的 fulfill） */
const reachable = (h, href) => h.page.evaluate(async (u) => { try { const r = await fetch(u, { method: 'HEAD', cache: 'no-store' }); return r.ok } catch { return false } }, href)

const WIN_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36'
const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined, headless: true })
const CODE = '#FAMILIAR-QAQA-QAQA-QAQA-QAQA&from=%E5%B0%8F%E6%98%8E&amt=10M'

if (LIVE) {
  console.log(`线上冒烟 ${LIVE}：download 与 s 落地页，Windows UA，zh / en`)
  for (const [pg, hash] of [['/download', ''], ['/s', CODE]]) for (const lang of ['zh', 'en']) {
    const h = await open(`live ${pg} ${lang}`, { ua: WIN_UA, lang, page: pg, hash })
    const ms = await settle(h, 'windows', 12000); const st = ms >= 0 ? await state(h, 'windows') : {}
    ok(ms >= 0 && ms < 12000 && !!st.href && st.disabled === null, `${pg} ${lang}：Windows 按钮 ${ms} ms 内出现，href=${(st.href || '').slice(0, 80)}`)
    await shot(h, `live${pg.replace('/', '-')}-${lang}`); await h.ctx.close()
  }
  await browser.close(); process.exit(fails)
}

console.log('1) manifest 全挂住（一直不回）+ dl.json 正常：按钮靠 dl.json 立刻出来，不等 manifest')
for (const [pg, hash] of [['/download', ''], ['/s', CODE]]) {
  const h = await open('m-hang', { manifest: 'hang', ua: WIN_UA, page: pg, hash })
  const ms = await settle(h, 'windows', 3000); const st = await state(h, 'windows')
  ok(ms >= 0 && ms < 1500, `${pg}：Windows 按钮 ${ms} ms 内出现（要求 < 1500 ms）`)
  ok(!!st.href && st.disabled === null && st.text === '下载', `${pg}：可点，文字「${st.text}」`)
  ok(/^\/v1\/app\/i\/e{16}\/windows-zh\.exe$|^https:\/\/familiar\.yoliyoli\.uk\/v1\/app\/i\/e{16}\/windows-zh\.exe$/.test(st.href || ''), `${pg}：dl.json 旧地址已换成内容寻址地址（可进边缘缓存）：${st.href}`)
  ok(!seen_mirror(h), `${pg}：dl.json 没有镜像地址，不探测镜像`)
  await shot(h, `1-m-hang${pg.replace('/', '-')}`); await h.ctx.close()
}

console.log('2) manifest 慢 10 秒：按钮靠 dl.json 先出来；manifest 超时（4 秒）后页面状态不变、不回退成「…」')
{
  const h = await open('m-slow', { manifest: { slow: 10000 }, ua: WIN_UA })
  const ms = await settle(h, 'windows', 3000)
  ok(ms >= 0 && ms < 1500, `Windows 按钮 ${ms} ms 内出现`)
  await h.page.waitForTimeout(5500)
  const st = await state(h, 'windows')
  ok(!!st.href && st.text === '下载', `5.5 秒后（manifest 已超时）按钮仍可用：${st.text}`)
  await h.ctx.close()
}

console.log('3) manifest 正常到达 + 镜像（https）通：无缝刷新成 manifest 的版本；探测通了主按钮换成国内镜像，主链接退到「备用下载」')
{
  const h = await open('m-ok', { manifest: { slow: 600 }, ua: WIN_UA })
  const first = await settle(h, 'windows', 3000)
  ok(first >= 0 && first < 1500, `先用 dl.json 出按钮（${first} ms，早于 manifest 的 600 ms 延迟）`)
  const mirrorUrl = `https://${MIRROR_HOST}/v1/app/i/${'3'.repeat(16)}/windows-zh.exe`
  await h.page.waitForFunction((u) => document.querySelector('.dl-btn[data-kind=windows]').getAttribute('href') === u, mirrorUrl, { timeout: 4000 }).catch(() => {})
  const st = await state(h, 'windows')
  ok(st.href === mirrorUrl, `探测通后主按钮指向 https 镜像：${st.href}`)
  const meta = await h.page.locator('#card-windows .dl-meta').innerText()
  ok(/v0\.3\.9\.222/.test(meta), `版本更新成 manifest 的：${meta}`)
  const alt = h.page.locator('#card-windows .dl-meta a.dl-alt')
  ok((await alt.getAttribute('href').catch(() => '')) === `/v1/app/i/${'3'.repeat(16)}/windows-zh.exe`, '主链接（Cloudflare）退到 meta 里的备用下载')
  ok((await alt.innerText().catch(() => '')) === '备用下载', 'meta 里的文字是「备用下载」')
  ok(h.seen.mirror.filter((x) => x === '/healthz').length === 1, `只对镜像源站探测一次 /healthz：${h.seen.mirror.join(',')}`)
  ok(await reachable(h, `/v1/app/i/${'3'.repeat(16)}/windows-zh.exe`), '主链接 HEAD 可达')
  await shot(h, '3-m-ok'); await h.ctx.close()
}

console.log('4) 镜像源站连不上：主按钮保持 Cloudflare 链接，meta 里也不放镜像链接；镜像探测挂住：先放「国内镜像」备选，超时（3 秒）后撤掉，主按钮始终不变')
{
  const h = await open('mirror-down', { manifest: 'ok', ua: WIN_UA, mirror: 'down' })
  await h.page.waitForFunction(() => /i\/3{16}\//.test(document.querySelector('.dl-btn[data-kind=windows]').getAttribute('href') || ''), null, { timeout: 4000 }).catch(() => {})
  await h.page.waitForTimeout(800)
  const st = await state(h, 'windows')
  ok(!!st.href && !st.href.includes(MIRROR_HOST), `主按钮是 Cloudflare 链接：${st.href}`)
  ok((await h.page.locator('#card-windows .dl-meta a.dl-alt').count()) === 0, 'meta 里没有镜像链接（连不上的地址不放）')
  ok(await reachable(h, st.href), '主链接可下载')
  await h.ctx.close()
  const g = await open('mirror-hang', { manifest: 'ok', ua: WIN_UA, mirror: 'hang' })
  await g.page.waitForFunction(() => /i\/3{16}\//.test(document.querySelector('.dl-btn[data-kind=windows]').getAttribute('href') || ''), null, { timeout: 4000 }).catch(() => {})
  const mid = await state(g, 'windows')
  ok(!!mid.href && !mid.href.includes(MIRROR_HOST), `探测挂住期间主按钮仍是 Cloudflare 链接：${mid.href}`)
  ok((await g.page.locator('#card-windows .dl-meta a.dl-alt').count()) === 1, '探测期间 meta 里先放「国内镜像」备选')
  await g.page.waitForTimeout(3500)
  const end = await state(g, 'windows')
  ok(end.href === mid.href && (await g.page.locator('#card-windows .dl-meta a.dl-alt').count()) === 0, '3 秒超时后镜像链接撤掉、主按钮不变')
  await g.ctx.close()
}

console.log('4b) 英文页不用镜像：不探测、主按钮是 Cloudflare 链接')
{
  const h = await open('en-no-mirror', { manifest: 'ok', ua: WIN_UA, lang: 'en' })
  await h.page.waitForTimeout(1500)
  ok(!seen_mirror(h), '英文页没有向镜像发任何请求')
  await h.ctx.close()
}

console.log('4c) 镜像是 http IP:端口（没有已备案域名时）：主按钮是 Cloudflare 链接，不向镜像发请求，meta 里是「复制国内备用链接」，不是指向 http 的下载链接')
{
  const h = await open('plain-mirror', { manifest: 'ok', ua: WIN_UA, plainMirror: true })
  await h.page.waitForSelector('#card-windows .dl-meta a.dl-alt', { timeout: 4000 }).catch(() => {})
  const st = await state(h, 'windows')
  ok(!!st.href && !st.href.includes('203.0.113.9'), `主按钮是 Cloudflare 链接：${st.href}`)
  const alt = h.page.locator('#card-windows .dl-meta a.dl-alt')
  ok((await alt.count()) === 1 && (await alt.textContent()) === '复制国内备用链接', '有「复制国内备用链接」')
  ok(!((await alt.getAttribute('href')) || '').includes('203.0.113.9'), '它不是指向 http 地址的下载链接（点了会被浏览器当混合内容下载拦掉）')
  await h.page.waitForTimeout(500)
  ok(!seen_mirror(h), '没有向镜像发任何请求')
  await h.ctx.close()
}

console.log('5) dl.json 挂住 + manifest 正常：按钮靠 manifest 出来，不等 dl.json 的 5 秒超时')
{
  const h = await open('dl-hang', { dl: 'hang', manifest: 'ok', ua: WIN_UA })
  const ms = await settle(h, 'windows', 4000); const st = await state(h, 'windows')
  ok(ms >= 0 && ms < 1500 && !!st.href, `Windows 按钮 ${ms} ms 内出现：${st.href}`)
  await h.ctx.close()
}

console.log('6) dl.json 和 manifest 都挂住：最迟约 5 秒写「即将开放」，不停在「…」')
for (const [pg, hash] of [['/download', ''], ['/s', CODE]]) {
  const h = await open('all-hang', { dl: 'hang', manifest: 'hang', ua: WIN_UA, page: pg, hash })
  const mid = await state(h, 'windows')
  ok(/…/.test(mid.text), `${pg}：刚打开时是「${mid.text}」（等待态，有文字）`)
  const ms = await settle(h, 'windows', 7000); const st = await state(h, 'windows')
  ok(ms >= 0 && ms < 6500 && st.text === '即将开放' && st.disabled === 'true' && !st.href, `${pg}：${ms} ms 后写「${st.text}」（要求 < 6500 ms）`)
  await shot(h, `6-all-hang${pg.replace('/', '-')}`); await h.ctx.close()
}

console.log('7) dl.json 404 + manifest 回 502：写「即将开放」；dl.json 404 + manifest 正常：用 manifest')
{
  const h = await open('dl404-m502', { dl: '404', manifest: 'err', ua: WIN_UA })
  const ms = await settle(h, 'windows', 7000); const st = await state(h, 'windows')
  ok(ms >= 0 && ms < 2000 && st.text === '即将开放', `${ms} ms：${st.text}`)
  await h.ctx.close()
  const h2 = await open('dl404-m-ok', { dl: '404', manifest: 'ok', ua: WIN_UA })
  const ms2 = await settle(h2, 'windows', 4000); const s2 = await state(h2, 'windows')
  ok(ms2 >= 0 && !!s2.href, `${ms2} ms：${s2.href}`)
  await h2.ctx.close()
}

console.log('8) 英文页 / Mac / Android 设备：同样不被拖死')
{
  const h = await open('en', { manifest: 'hang', ua: WIN_UA, lang: 'en' })
  const ms = await settle(h, 'windows', 3000); const st = await state(h, 'windows')
  ok(ms >= 0 && ms < 1500 && st.text === 'Download' && !!st.href, `en：${ms} ms，${st.text}，${st.href}`)
  await h.ctx.close()
  for (const kind of ['mac', 'android']) {
    const g = await open('kind', { manifest: 'hang', ua: WIN_UA })
    const m = await settle(g, kind, 3000); const s = await state(g, kind)
    ok(m >= 0 && m < 1500 && !!s.href, `${kind}：${m} ms，${s.href}`)
    await g.ctx.close()
  }
}

await browser.close(); srv.close()
console.log(fails ? `✗ ${fails} 项失败` : '✓ 全部通过')
process.exit(fails)
function seen_mirror(h) { return h.seen.mirror.length > 0 }
