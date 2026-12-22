// 下载页的数据契约（site/public/_site/site.js loadDownloads / fillButtons / probeUrl / versioned）：
//   唯一数据源是 /_site/dl.json（Cloudflare 自己的静态文件，不回源），里面每一条都是**离线首装包**：
//   cn_url（魔搭数据集 API 直链）/ url（R2 443 直链）/ github_url / sha256 / size / version。
//   /v1/app/manifest 给的是轻量 OTA（已装客户端的增量包），首装下载页**永不请求它**、一个字段都不合并（NEW-09 / O02）。
// 中文页主按钮是魔搭直链，先探同一个数据集里的 _probe/ping.txt（R2 / 自建源站探同源 /_probe/ping.txt），通了才换过去。
// 怎么跑：node --test site/test/*.test.mjs
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import vm from 'node:vm'

const SRC = readFileSync(new URL('../public/_site/site.js', import.meta.url), 'utf8')
const HTML = readFileSync(new URL('../public/download.html', import.meta.url), 'utf8')

/** 在假浏览器里跑 site.js：routes = { 路径: 返回的 JSON | null }；返回 window.FAMILIAR */
function boot({ lang = 'zh-CN', ua = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)', routes, timeouts, dom, clipboard, search = '', requested = [] }) {
  // 文案取自 download.html 的真实 zh 词条：主按钮 dl_cn（魔搭）/ 备选 dl_backup（全球 443）
  const win = { FAMILIAR_T: { zh: { dl_btn: '下载', dl_soon: '即将开放', dl_cn: '国内高速下载（魔搭）', dl_backup: '备用下载（全球 443）', dl_copy: '复制国内备用链接', dl_copied: '已复制', dl_copy_fail: '复制失败' }, en: {} } }
  if (timeouts) win.FAMILIAR_TIMEOUTS = timeouts
  const el = () => ({ querySelectorAll: () => [], querySelector: () => null, classList: { add() {}, remove() {} }, setAttribute() {}, removeAttribute() {}, appendChild() {}, style: {} })
  const ctx = {
    window: win, navigator: { userAgent: ua, language: lang, ...(clipboard ? { clipboard } : {}) },
    location: { search, origin: 'https://familiar.test', hash: '' },
    document: { documentElement: {}, querySelectorAll: (sel) => (dom && sel === '.dl-btn' ? dom : []), querySelector: () => null, createElement: el, body: el(), hidden: false },
    URLSearchParams, URL, setTimeout, clearTimeout, console, AbortController,
    // routes 的值：JSON（200）、null（404）、'hang'（一直不回，只在被 abort 时才结束）、'hang-deaf'（连 abort 也不理，模拟不认 signal 的浏览器）
    fetch: (url, init) => {
      const path = String(url); requested.push(path); const hit = Object.keys(routes).find((k) => path.endsWith(k)); const j = hit ? routes[hit] : null
      if (j === 'hang' || j === 'hang-deaf') return new Promise((_, rej) => { if (j === 'hang') init?.signal?.addEventListener('abort', () => rej(new Error('aborted'))) })
      return Promise.resolve({ ok: j != null, json: async () => j })
    },
  }
  vm.createContext(ctx)
  vm.runInContext(SRC, ctx)
  return win.FAMILIAR
}
const entry = (name, build = 7) => ({ url: `/v1/app/${name}`, version: `0.3.9.${build}+${build}`, build, size: 1000, sha256: 'x' })
const dlJson = { ready: true, mac: { zh: entry('macos-zh.zip'), en: entry('macos-en.zip') }, android: { cn: entry('android-cn.apk'), global: entry('android-global.apk') },
  windows: { zh: entry('windows-zh.exe', 73), en: entry('windows-en.exe', 73) } }

/** 魔搭（ModelScope）数据集 API 直链：国内线，中文访客的主按钮（线上 dl.json 的 cn_url 就是这个形态） */
const CN = (file) => `https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=${file}`
/** R2 内容寻址路径：全球 443 的备用线，地址和内容一一对应 */
const MAIN = '/v1/app/i/0ff59e49c985fb90/windows-zh.exe'
const MAIN_443 = 'https://dl.example.test/v1/app/i/0ff59e49c985fb90/windows-zh.exe'
const PLAIN = 'http://203.0.113.7:28811/v1/app/i/0ff59e49c985fb90/windows-zh.exe'
const SHORT = { json: 150, mirror: 30 }

const mkBtn = (kind = 'windows') => {
  // 真 DOM 里给 textContent 赋值会清掉子节点；假的也照做
  const meta = { _t: '', children: [], get textContent() { return this._t }, set textContent(v) { this._t = v; this.children.length = 0 }, append(...xs) { this.children.push(...xs) } }
  // 初始就带 href / aria-disabled：真页面上的按钮是「可点、无障碍可用」状态，fillButtons 靠 removeAttribute 清掉它们。
  // 若初始为空，removeAttribute 的删除动作在断言里不可观测（删了个本来就没有的键也算过）。
  const btn = { attrs: { href: '/seed', 'aria-disabled': 'true' }, parentElement: { querySelector: (sel) => (sel === '.dl-meta' ? meta : null) }, getAttribute: () => kind, setAttribute(k, v) { this.attrs[k] = v }, removeAttribute(k) { delete this.attrs[k] } }
  return { meta, btn }
}
const tick = () => new Promise((r) => setTimeout(r, 20))
const altOf = (meta) => meta.children.find((x) => x && x.className === 'dl-alt')

// ── 唯一数据源：/_site/dl.json，永不回源 /v1/app/manifest ──
test('只读 /_site/dl.json：manifest 就算能答 mac / android / windows，下载页也一次都不请求它，更不合并它的 build', async () => {
  const requested = []
  const P = boot({ requested, routes: { 'platform=macos&channel=zh': entry('macos-zh.zip', 99), 'platform=android&channel=cn': entry('android-cn.apk', 99), 'platform=windows&channel=zh': entry('windows-zh.exe', 99), '/_site/dl.json': dlJson } })
  const dl = await P.loadDownloads()
  assert.deepEqual(requested, ['/_site/dl.json'], '只发这一个请求')
  assert.equal(requested.filter((x) => x.includes('/v1/app/manifest')).length, 0, '首装下载页不回源 manifest（NEW-09：OTA 增量包装不上）')
  assert.equal(dl.ready, true)
  assert.equal(dl.windows.zh.url, '/v1/app/windows-zh.exe', 'Windows 用 dl.json 的离线首装包')
  assert.equal(dl.windows.zh.build, 73, 'manifest 里更新的 build 不合并')
  assert.equal(dl.mac.zh.build, 7, 'mac 也以 dl.json 为准，不被 manifest 覆盖')
})

test('Windows 按页面语言取 dl.json 的 zh / en 包；英文页读同一份 /_site/dl.json', async () => {
  const zh = mkBtn('windows'), en = mkBtn('windows')
  const Z = boot({ dom: [zh.btn], routes: { '/_site/dl.json': dlJson } })
  Z.fillButtons(await Z.loadDownloads())
  assert.equal(zh.btn.href, '/v1/app/windows-zh.exe?v=73')
  const E = boot({ lang: 'en-US', dom: [en.btn], routes: { '/_site/dl.json': dlJson } })
  const d = await E.loadDownloads()
  E.fillButtons(d)
  assert.equal(en.btn.href, '/v1/app/windows-en.exe?v=73', '英文页取 windows.en')
  assert.equal(d.windows.en.build, 73)
})

test('dl.json 是整个页面的唯一数据源：有就全用，没有就没有任何按钮可用', async () => {
  const P = boot({ routes: { '/_site/dl.json': dlJson } })
  const d = await P.loadDownloads()
  assert.equal(d.ready, true); assert.ok(d.windows.zh && d.mac.zh && d.android.cn)
  const none = boot({ routes: {} })
  const n = await none.loadDownloads()
  assert.ok(!n.ready)
})

test('下载页：有 Windows 卡片和安装说明，没有「Windows 还没有 Familiar」这类说法；中英文都有 Windows 文案', () => {
  assert.match(HTML, /id="card-windows"/)
  assert.match(HTML, /data-kind="windows"/)
  // 三个 Linux 卡片与按钮的 data-kind 是 fillButtons 认页面的唯一凭据：改名就等于按钮永远填不上
  assert.match(HTML, /data-kind="linux-deb"/)
  assert.match(HTML, /data-kind="linux-appimage"/)
  assert.doesNotMatch(HTML, /Windows[^\n]{0,8}(还没有|暂时没有|尚未)|no Windows|Windows (isn|is not)/i)
  for (const lang of ['zh', 'en']) {
    const block = HTML.slice(HTML.indexOf(`  ${lang}: {`))
    assert.match(block, /win_ttl: 'Windows'/); assert.match(block, /win_install_html/)
  }
})

// ── 11-16 sunny：回源链路会挂住；现在只读 dl.json，唯一的等待上限是 TIMEOUTS.json ──
test('dl.json 挂住（认 abort 或不认 abort 的浏览器都一样）：按超时返回空，按钮不会停在「…」', async () => {
  for (const mode of ['hang', 'hang-deaf']) {
    const P = boot({ routes: { '/_site/dl.json': mode }, timeouts: SHORT })
    const t0 = Date.now()
    const finals = []
    const d = await P.loadDownloads((x, f) => finals.push(f))
    assert.ok(Date.now() - t0 < 1000, `${mode}：应在超时附近返回`)
    assert.ok(!d.ready, mode); assert.deepEqual(finals, [true], `${mode}：final 只回一次，且是 true`)
  }
})

test('onUpdate：读一次 dl.json 就回调一次 final=true，内容是 dl.json 本体，不等任何回源接口', async () => {
  const P = boot({ routes: { '/_site/dl.json': dlJson }, timeouts: SHORT })
  const seen = []
  const d = await P.loadDownloads((x, final) => seen.push([final, x.ready, x.windows && x.windows.zh && x.windows.zh.url]))
  assert.equal(seen.length, 1, '只回调一次')
  assert.deepEqual(seen[0], [true, true, '/v1/app/windows-zh.exe'])
  assert.equal(d.ready, true)
})

test('versioned：/v1/app/<file> 这种不改名的旧地址补 ?v=<build>（换版后不吃旧缓存）；内容寻址地址与已带 ?v= 的原样', () => {
  const P = boot({ routes: {} })
  assert.equal(P.versioned(entry('windows-zh.exe', 73)), '/v1/app/windows-zh.exe?v=73')
  // 内容寻址地址本身就随内容变，不再追加参数 —— 真实 dl.json 里每条都带 build，
  // 所以这条必须带 build 才走得到「内容寻址豁免」分支（不带版本的短路是下面最后一条）。
  assert.equal(P.versioned({ url: MAIN, build: 486228 }), MAIN, '内容寻址地址随版本变，不追加参数')
  assert.equal(P.versioned({ url: '/v1/app/windows-zh.exe?v=9', build: 73 }), '/v1/app/windows-zh.exe?v=9')
  assert.equal(P.versioned({ url: '/a/macos-zh.zip', version: '0.6.0' }), '/a/macos-zh.zip?v=0.6.0', '没有 build 就用 version')
  assert.equal(P.versioned({ url: '/a/macos-zh.zip' }), '/a/macos-zh.zip', '两个都没有就不加')
})

// ── 中文页：魔搭直链（国内线）探活通过才抢主按钮，R2 443 直链退成「备用下载」 ──
test('中文页：魔搭直链先探 _probe/ping.txt，通了主按钮换成魔搭、R2 443 退成「备用下载」；没通之前魔搭只作备选', async () => {
  const { meta, btn } = mkBtn('windows')
  const requested = []
  const MS = CN('windows-zh.exe')
  const P = boot({
    requested, dom: [btn],
    routes: { '/_site/dl.json': { ready: true, windows: { zh: { ...entry('windows-zh.exe', 79), url: MAIN, cn_url: MS } } }, 'ping.txt': {} },
  })
  P.fillButtons(await P.loadDownloads())
  assert.equal(btn.href, MAIN, '探活结果回来之前不抢主按钮：主按钮仍是 R2 443')
  assert.equal(altOf(meta).href, MS, '魔搭先挂在 meta 里')
  assert.equal(altOf(meta).textContent, '国内高速下载（魔搭）')
  assert.deepEqual(requested.filter((x) => /ping\.txt/.test(x)).length, 1, '只探一次 _probe/ping.txt')
  await tick()
  assert.equal(btn.href, MS, '探通了：主按钮指向魔搭直链')
  assert.equal(altOf(meta).href, MAIN, 'R2 443 退成备用下载')
  assert.equal(altOf(meta).textContent, '备用下载（全球 443）')
})

test('中文页：魔搭探活不通（_probe/ping.txt 超时）→ 主按钮保持 R2 443 直链，页面上不挂魔搭链接', async () => {
  const { meta, btn } = mkBtn('windows')
  const P = boot({
    dom: [btn], timeouts: SHORT,
    routes: { '/_site/dl.json': { ready: true, windows: { zh: { ...entry('windows-zh.exe', 79), url: MAIN, cn_url: CN('windows-zh.exe') } } }, 'ping.txt': 'hang' },
  })
  P.fillButtons(await P.loadDownloads())
  assert.ok(altOf(meta), '探测期间先放魔搭备选')
  await new Promise((r) => setTimeout(r, 80))
  assert.equal(btn.href, MAIN)
  assert.equal(meta.children.length, 0, '探测超时后撤掉魔搭链接（不放点了没反应的链接）')
})

test('探活地址：魔搭直链读同一数据集里的 _probe/ping.txt；R2 / 自建源站读同源 /_probe/ping.txt；认不出的回空（不再探 /healthz）', () => {
  const P = boot({ routes: {} })
  const ms = P.probeUrl(CN('windows-zh.exe'))
  assert.match(ms, /^https:\/\/www\.modelscope\.cn\/api\/v1\/datasets\/yoligehude\/familiar-releases\/repo\?Revision=master&FilePath=_probe%2Fping\.txt$/)
  assert.equal(P.probeUrl(MAIN_443), 'https://dl.example.test/_probe/ping.txt', 'R2 内容寻址地址：探同源 ping')
  assert.equal(P.probeUrl('https://dl.example.test:28811/v1/app/i/0ff59e49c985fb90/windows-zh.exe'), 'https://dl.example.test:28811/_probe/ping.txt', 'IP:端口 的自建源站带端口')
  assert.equal(P.probeUrl('not a url'), '')
  assert.ok(!/healthz/.test(ms + P.probeUrl(MAIN_443)), 'healthz 那个探法已经废掉')
})

test('cn_url 只收魔搭数据集 API 直链：带 @ 的、/file/master/ 跳转地址、非 http(s)、缺 FilePath 的一律不认；英文页不用魔搭', async () => {
  for (const bad of [
    'https://a@www.modelscope.cn/api/v1/datasets/x/y/repo?FilePath=pkg',
    'https://www.modelscope.cn/api/v1/datasets/x/y/file/master/pkg',
    'ftp://www.modelscope.cn/api/v1/datasets/x/y/repo?FilePath=pkg',
    'https://www.modelscope.cn/api/v1/datasets/x/y/repo?Revision=master',
    'https://dl.example.test/v1/app/i/0ff59e49c985fb90/windows-zh.exe',
  ]) {
    const { meta, btn } = mkBtn('windows')
    const P = boot({ dom: [btn], routes: { '/_site/dl.json': { ready: true, windows: { zh: { ...entry('windows-zh.exe', 79), url: MAIN, cn_url: bad } } }, 'ping.txt': {} } })
    P.fillButtons(await P.loadDownloads()); await tick()
    assert.equal(btn.href, MAIN, bad)
    assert.equal(altOf(meta), undefined, `${bad}：不认就不挂链接`)
  }
  const { meta, btn } = mkBtn('windows')
  const En = boot({ lang: 'en-US', dom: [btn], routes: { '/_site/dl.json': { ready: true, windows: { en: { ...entry('windows-en.exe', 79), url: MAIN, cn_url: CN('windows-en.exe') } } }, 'ping.txt': {} } })
  En.fillButtons(await En.loadDownloads()); await tick()
  assert.equal(btn.href, MAIN, '英文页主按钮一直是 R2'); assert.equal(meta.children.length, 0)
})

test('http 镜像（cn_url 是 IP:端口）：浏览器会拦 https 页面里的 http 下载，所以主按钮不变、不放可点的下载链接，只放「复制国内备用链接」，点了复制地址；也不探活', async () => {
  const { meta, btn } = mkBtn('windows'); const copied = []; const requested = []
  const P = boot({
    dom: [btn], requested, clipboard: { writeText: async (x) => { copied.push(x) } },
    routes: { '/_site/dl.json': { ready: true, windows: { zh: { ...entry('windows-zh.exe', 79), url: MAIN, cn_url: PLAIN } } }, 'ping.txt': {} },
  })
  P.fillButtons(await P.loadDownloads()); await tick()
  assert.equal(btn.href, MAIN)
  const alt = altOf(meta)
  assert.equal(alt.textContent, '复制国内备用链接'); assert.equal(alt.href, '#', '不是指向 http 地址的下载链接')
  await alt.onclick({ preventDefault() {} })
  assert.deepEqual(copied, [PLAIN])
  assert.equal(requested.filter((x) => /ping\.txt/.test(x)).length, 0, 'http 镜像不探活（探了也是混合内容）')
})

test('http 镜像：复制不了（没有剪贴板、execCommand 也不行）就把地址摆出来让用户自己选', async () => {
  const { meta, btn } = mkBtn('windows')
  const P = boot({ dom: [btn], routes: { '/_site/dl.json': { ready: true, windows: { zh: { ...entry('windows-zh.exe', 79), url: MAIN, cn_url: PLAIN } } } } })
  P.fillButtons(await P.loadDownloads())
  const alt = altOf(meta)
  await alt.onclick({ preventDefault() {} })
  assert.equal(alt.textContent, PLAIN)
})

// ── Linux：deb / AppImage 两个变体各填各的按钮 ──
const LINUX_DL = { ready: true, linux: {
  deb: { zh: { version: '0.6.0', build: 486228, size: 75497472, url: '/v1/app/linux-zh.deb' }, en: { version: '0.6.0', build: 486228, size: 75563008, url: '/v1/app/linux-en.deb' } },
  appimage: { zh: { version: '0.6.0', size: 81788928, url: 'https://dl.example.test/v1/app/i/9b7e2d4f6a1c8e03/linux-zh.AppImage' } },
} }
test('Linux：dl.json 的 linux.deb / linux.appimage 分别填满 linux-deb / linux-appimage 按钮（版本·大小写明），缺哪个变体就写「即将开放」、不拿另一个顶上', async () => {
  const deb = mkBtn('linux-deb'), app = mkBtn('linux-appimage')
  const P = boot({ dom: [deb.btn, app.btn], routes: { '/_site/dl.json': LINUX_DL } })
  P.fillButtons(await P.loadDownloads())
  assert.equal(deb.btn.href, '/v1/app/linux-zh.deb?v=486228')
  assert.equal(deb.meta.textContent, 'v0.6.0 · 72.0 MB')
  assert.equal(app.btn.href, 'https://dl.example.test/v1/app/i/9b7e2d4f6a1c8e03/linux-zh.AppImage', 'AppImage 是内容寻址地址，不加 ?v=')
  assert.equal(app.meta.textContent, 'v0.6.0 · 78.0 MB')
  assert.equal(deb.btn.attrs['aria-disabled'], undefined)

  const enDeb = mkBtn('linux-deb')
  const E = boot({ lang: 'en-US', dom: [enDeb.btn], routes: { '/_site/dl.json': LINUX_DL } })
  E.fillButtons(await E.loadDownloads())
  assert.equal(enDeb.btn.href, '/v1/app/linux-en.deb?v=486228', '英文页取 linux.deb.en')

  const onlyApp = mkBtn('linux-deb'), onlyAppImage = mkBtn('linux-appimage')
  const M = boot({ dom: [onlyApp.btn, onlyAppImage.btn], routes: { '/_site/dl.json': { ready: true, linux: { appimage: LINUX_DL.linux.appimage } } } })
  M.fillButtons(await M.loadDownloads())
  assert.equal(onlyApp.btn.attrs.href, undefined, '没有 deb：不拿 AppImage 顶上'); assert.equal(onlyApp.btn.textContent, '即将开放')
  assert.equal(onlyApp.btn.attrs['aria-disabled'], 'true')
  assert.equal(onlyAppImage.btn.href, 'https://dl.example.test/v1/app/i/9b7e2d4f6a1c8e03/linux-zh.AppImage')
})

test('final=false：没有条目的按钮保持原样，不提前写「即将开放」；final=true 才写', () => {
  const btn = () => ({ attrs: {}, textContent: '获取中…', parentElement: { querySelector: () => null }, getAttribute: () => 'windows', setAttribute(k, v) { this.attrs[k] = v }, removeAttribute() {} })
  const b = btn(); const P = boot({ routes: {}, dom: [b] })
  P.fillButtons({}, false)
  assert.equal(b.textContent, '获取中…')
  P.fillButtons({}, true)
  assert.equal(b.textContent, '即将开放')
})

// ── 只有一个版本：没有版本切换、没有 dl-official.json、没有 manifest 合并 ──
test('只有一个版本：旧链接带 ?edition=official / daily 也照常只读 dl.json，不请求 manifest、不请求 dl-official.json', async () => {
  for (const search of ['', '?edition=official', '?edition=daily', '?edition=official&lang=en']) {
    const requested = []
    const P = boot({ search, requested, routes: { '/_site/dl.json': dlJson } })
    const d = await P.loadDownloads()
    assert.deepEqual(requested, ['/_site/dl.json'], `${search}：只读 dl.json，一个请求都不多`)
    assert.ok(requested.includes('/_site/dl.json'), search)
    assert.equal(requested.some((x) => x.includes('dl-official')), false, search)
    assert.equal(requested.filter((x) => x.includes('/v1/app/manifest')).length, 0, `${search}：首装下载页不再回源 manifest`)
    assert.equal(d.ready, true, search)
    assert.equal(d.windows.zh.url, '/v1/app/windows-zh.exe', search)
    assert.ok(d.windows.zh || d.windows.en, search)
    assert.equal('edition' in P, false, search)
  }
})

test('下载页没有版本切换、没有只给某个版本看的内容、没有已停用的 iPhone 卡片', () => {
  assert.doesNotMatch(HTML, /edition|data-daily-only|official_/)
  assert.doesNotMatch(HTML, /data-kind="ios|card-ios/)
  assert.match(HTML, /data-t="sec_cli"/)
  assert.match(HTML, /id="ai-server"/)
  assert.match(HTML, /id="ai-join"/)
})

// ── 线上那份真 dl.json：钉住它的形态（而不是只钉 fixture 编出来的形状） ──
test('线上 dl.json：每条离线首装包都带 build / size / sha256 / 内容寻址 url，且没有私有旧地址', () => {
  const raw = readFileSync(new URL('../public/_site/dl.json', import.meta.url), 'utf8')
  const real = JSON.parse(raw)
  assert.equal(real.ready, true)
  const leaves = []
  const walk = (v, at = '') => {
    if (!v || typeof v !== 'object') return
    if (typeof v.url === 'string') { leaves.push([at, v]); return }
    for (const [k, x] of Object.entries(v)) walk(x, `${at}/${k}`)
  }
  walk(real)
  assert.ok(leaves.length >= 6, `至少要有 6 个包条目（真机三端 × 中英），实际 ${leaves.length}`)
  for (const [at, e] of leaves) {
    assert.match(e.url, /^https:\/\/[^/]+\/v1\/app\/i\/[0-9a-f]{16}\//, `${at} 应是内容寻址地址：${e.url}`)
    assert.ok(Number.isInteger(e.build) && e.build > 0, `${at} 必须带 build（OTA 只比 build 判新旧）：${e.url}`)
    assert.match(e.sha256, /^[0-9a-f]{64}$/, `${at} 必须带 sha256：${e.url}`)
    assert.ok(Number.isInteger(e.size) && e.size > 0, `${at} 必须带 size：${e.url}`)
    assert.equal(typeof e.version, 'string', `${at} 必须带 version`)
  }
  // 公开下载数据里不许出现内部测试线（IRON 规则：样例一律 203.0.113.x）
  assert.doesNotMatch(raw, /146-235-203-240|59\.110\.42\.197/)
})
