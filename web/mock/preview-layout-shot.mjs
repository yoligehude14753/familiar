// 干什么：真浏览器 + 临时 Core（e2e/proactive/preview_layout_browser.py 起的，库里种了竖 / 横视频、各种比例图片、长文本、markdown、代码、网页、PDF），
//   在 1024x680（Mac 窗口）/ 1440x900 / 700 宽桌面窄窗 / 手机竖屏 / 手机横屏 下逐个打开产物预览页（#/artifacts?a=<id>），断言：
//   ① 媒体（视频、图片）等比缩放、完整落在内容区里、水平垂直居中、页面不需要滚动就能看全（视频控件在可视区内）；小图不放大；
//   ② 文本类（txt / md / 代码）阅读栏水平居中、页面没有横向溢出；长内容只在竖直方向滚；宽代码的横向滚动只发生在代码块里；
//   ③ 网页 / PDF 的 iframe 铺满内容区、不超出可视区；
//   ④ 「控制云电脑」查看器（#/browser?task=…）：画面区不超出可视区、页面不滚动、iframe 铺满画面区、画面区在主区里居中（vnc 页换成固定夹具：16:9 和 9:16 两种远程画面）。
//   ⑤ 动态里的全屏看图（FeedMedia Viewer，挂同一份 DOM 结构）：图等比居中、署名行不被顶出可视区。
//   每步截图到 OUT/<视口>__<类型>.png。
// 怎么跑：不直接跑，走 e2e/proactive/preview_layout_browser.py（它起 Core、种数据、传环境变量）。
// 环境变量：PL_URL（临时 Core 地址）、PL_PASS（口令）、PL_ARTS（{key:{artifact_id,title}} 的 JSON）、PL_THEME（light|dark，默认 dark）、PL_ONLY（只跑名字含这段的用例）、
//   PW（playwright-core 目录）、CHROME（浏览器可执行文件）、OUT（输出目录）
// 只连 127.0.0.1 的临时 Core。退出码：全过 0，否则 1。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const url = process.env.PL_URL
assert(url && ['127.0.0.1', 'localhost'].includes(new URL(url).hostname), '只能连本机临时 Core')
const arts = JSON.parse(process.env.PL_ARTS || '{}')
const out = process.env.OUT || '/tmp/preview-layout-out'
const theme = process.env.PL_THEME || 'dark'
const only = process.env.PL_ONLY || ''
fs.mkdirSync(out, { recursive: true })
const results = []
const rec = (name, ok, note = '') => { results.push({ name, ok, note }); console.log(`${ok ? 'PASS' : 'FAIL'} ${name} ${note}`) }

const VIEWPORTS = [
  { id: 'd1024x680', w: 1024, h: 680 },  // Mac 窗口 + 侧栏常驻（用户截图的尺寸）
  { id: 'd1440x900', w: 1440, h: 900 },
  { id: 'd700x900', w: 700, h: 900 },    // 桌面窄窗：没有侧栏、用手机版式
  { id: 'm390x844', w: 390, h: 844, mobile: true },
  { id: 'm844x390', w: 844, h: 390, mobile: true },  // 手机横屏：可用高度只有三百出头
]
// 每个产物：kind 决定断言；h264 的只在浏览器带 H.264 时测
const CASES = [
  ['video_916', 'video'], ['video_169', 'video'], ['video_916_mp4', 'video', { h264: true }],
  ['image_916', 'image'], ['image_169', 'image'], ['image_small', 'image', { small: [200, 120] }], ['image_pano', 'image'], ['image_tall', 'image'],
  ['text_long', 'text'], ['md_long', 'text'], ['code_wide', 'code'],
  ['html_page', 'frame'], ['pdf', 'frame'],
]
// 云电脑夹具：vnc 页换成铺满 iframe 的 SVG（等比居中），按 ?shape= 给 16:9 或 9:16
const vncFixture = (shape) => `<!doctype html><meta charset=utf-8><style>html,body{margin:0;height:100%;background:#000;overflow:hidden}svg{position:fixed;inset:0;width:100%;height:100%}</style>` +
  (shape === 'phone'
    ? `<svg viewBox="0 0 9 16"><rect width="9" height="16" fill="#2b6cb0"/><circle cx="4.5" cy="8" r="3" fill="#fff"/></svg>`
    : `<svg viewBox="0 0 16 9"><rect width="16" height="9" fill="#2b6cb0"/><circle cx="8" cy="4.5" r="3" fill="#fff"/></svg>`)

const T = 2  // 像素容差
const rectOf = (el) => { const r = el.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height, cx: r.left + r.width / 2, cy: r.top + r.height / 2 } }
const fmt = (r) => r ? `${Math.round(r.l)},${Math.round(r.t)} ${Math.round(r.w)}x${Math.round(r.h)}` : 'null'

/** 在页面里量：内容区（.ap-stage / .ap-body）、目标元素、#page 的滚动量、视口 */
const measure = (page, sel) => page.evaluate(([sel, rectSrc]) => {
  const rectOf = eval(rectSrc)
  const q = (s) => document.querySelector(s)
  const el = q(sel), stage = q('.ap-stage'), body = q('.ap-body'), pg = document.getElementById('page'), top = q('.ap-top')
  return {
    el: el && rectOf(el), stage: stage && rectOf(stage), body: body && rectOf(body), top: top && rectOf(top),
    vw: innerWidth, vh: innerHeight,
    page: pg && { sh: pg.scrollHeight, ch: pg.clientHeight, sw: pg.scrollWidth, cw: pg.clientWidth },
    doc: { sh: document.documentElement.scrollHeight, sw: document.documentElement.scrollWidth },
    natural: el && (el.videoWidth ? [el.videoWidth, el.videoHeight] : el.naturalWidth ? [el.naturalWidth, el.naturalHeight] : null),
    hit: el && (() => { const r = el.getBoundingClientRect(); const h = document.elementFromPoint(r.left + r.width / 2, Math.min(r.bottom, innerHeight) - 4); return !!h && (h === el || el.contains(h)) })(),
  }
}, [sel, rectOf.toString()])

const inside = (a, b) => a.l >= b.l - T && a.r <= b.r + T && a.t >= b.t - T && a.b <= b.b + T
function check(kind, m, opt = {}) {
  const errs = []
  const { el, stage, body, page: pg, vh, vw } = m
  if (!el) return ['没找到目标元素']
  // 媒体 / 网页 / PDF 一屏看全，页面不该有竖向滚动；文本类是长内容，本来就往下滚
  if (pg && kind !== 'text' && kind !== 'code' && pg.sh > pg.ch + T) errs.push(`页面要竖向滚动才能看全（scrollHeight ${pg.sh} > ${pg.ch}）`)
  if (pg && pg.sw > pg.cw + T) errs.push(`页面横向溢出（${pg.sw} > ${pg.cw}）`)
  if (m.doc.sw > vw + T) errs.push(`文档横向溢出（${m.doc.sw} > ${vw}）`)
  if (kind === 'video' || kind === 'image') {
    const area = stage || body
    if (el.w < 8 || el.h < 8) errs.push(`元素没有尺寸：${fmt(el)}`)
    if (area.w < 8 || area.h < 8) errs.push(`内容区没有尺寸：${fmt(area)}`)
    if (!inside(el, area)) errs.push(`没落在内容区里：元素 ${fmt(el)}，内容区 ${fmt(area)}`)
    if (el.b > vh + T || el.r > vw + T) errs.push(`超出可视区：元素 ${fmt(el)}，视口 ${vw}x${vh}`)
    if (Math.abs(el.cx - area.cx) > T) errs.push(`水平没居中：元素中心 x=${el.cx.toFixed(1)}，内容区 x=${area.cx.toFixed(1)}`)
    if (Math.abs(el.cy - area.cy) > T) errs.push(`垂直没居中：元素中心 y=${el.cy.toFixed(1)}，内容区 y=${area.cy.toFixed(1)}`)
    if (m.natural) {
      const ar = m.natural[0] / m.natural[1]
      if (Math.abs(el.w / el.h - ar) / ar > 0.02) errs.push(`比例不对：${el.w.toFixed(0)}x${el.h.toFixed(0)}（${(el.w / el.h).toFixed(3)}）vs 原片 ${m.natural.join('x')}（${ar.toFixed(3)}）`)
      // contain：至少有一边贴着内容区，除非原图比内容区还小（那就保持原大小，不放大）
      const fits = m.natural[0] <= area.w + T && m.natural[1] <= area.h + T
      if (fits) { if (Math.abs(el.w - m.natural[0]) > T) errs.push(`比内容区小的不该缩放 / 放大：${el.w.toFixed(0)} vs ${m.natural[0]}`) }
      else if (Math.abs(el.w - area.w) > T && Math.abs(el.h - area.h) > T) errs.push(`没有适配内容区（contain 应当有一边贴满）：元素 ${fmt(el)}，内容区 ${fmt(area)}`)
    } else errs.push('没拿到原始尺寸（媒体没加载出来）')
    if (kind === 'video' && !m.hit) errs.push('视频控件没有完整露在最上面（底部中心点命中的不是 video）')
  } else if (kind === 'text' || kind === 'code') {
    const col = el
    if (Math.abs(col.cx - body.cx) > T) errs.push(`阅读栏水平没居中：栏中心 x=${col.cx.toFixed(1)}，内容区 x=${body.cx.toFixed(1)}`)
    if (col.r > vw + T || col.l < -T) errs.push(`阅读栏超出视口：${fmt(col)}`)
  } else if (kind === 'frame') {
    const area = stage || body
    if (!inside(el, area)) errs.push(`iframe 没落在内容区里：${fmt(el)} vs ${fmt(area)}`)
    if (el.b > vh + T) errs.push(`iframe 超出可视区：${fmt(el)}，视口高 ${vh}`)
    if (Math.abs(el.cx - area.cx) > T) errs.push(`iframe 水平没居中：${el.cx.toFixed(1)} vs ${area.cx.toFixed(1)}`)
    if (el.h < Math.min(area.h, 300) - T) errs.push(`iframe 没铺满内容区高度：${el.h.toFixed(0)} vs ${area.h.toFixed(0)}`)
  }
  return errs
}

const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined, args: ['--autoplay-policy=no-user-gesture-required'] })
const h264 = await (async () => { const p = await browser.newPage(); const v = await p.evaluate(() => document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E, mp4a.40.2"')); await p.close(); return !!v })()
console.log('浏览器', browser.version(), 'H.264:', h264, '主题', theme)

try {
  for (const vp of VIEWPORTS) {
    const ctx = await browser.newContext({
      viewport: { width: vp.w, height: vp.h }, colorScheme: theme,
      serviceWorkers: 'block',  // 应用的 Service Worker 会把 vnc 页请求接走，page.route 才拦得到夹具
      ...(vp.mobile ? { hasTouch: true, isMobile: true, deviceScaleFactor: 2 } : {}),
    })
    const login = await ctx.request.post(new URL('/v1/auth/login', url).href, { data: { passphrase: process.env.PL_PASS, node_id: 'preview-layout-qa', platform: 'web' } })
    assert.equal(login.status(), 200, '登录失败')
    const session = { ...await login.json(), base: url.replace(/\/$/, ''), node_id: 'preview-layout-qa', saved_at: Date.now() }
    await ctx.addInitScript(({ session, theme }) => { if (window.top !== window) return; localStorage.setItem('pam.theme', theme); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.naming_asked', '1'); localStorage.setItem('pam.session', JSON.stringify(session)) }, { session, theme })
    await ctx.route('**/v1/browser/vnc**', (r) => r.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: vncFixture(new URL(r.request().url()).searchParams.get('task')?.includes('phone') ? 'phone' : 'desk') }))
    const page = await ctx.newPage()
    const errors = []
    page.on('pageerror', (e) => errors.push('pageerror ' + String(e.stack || e).slice(0, 300)))
    await page.goto(url)
    await page.waitForSelector('.shell, #page', { timeout: 30000 })
    const shot = (name) => page.screenshot({ path: path.join(out, `${vp.id}__${name}.png`) })
    const go = async (hash) => { await page.evaluate((h) => { location.hash = h }, hash); await page.waitForTimeout(300) }

    for (const [key, kind, opt = {}] of CASES) {
      const name = `${vp.id} ${key}`
      if (only && !name.includes(only)) continue
      if (opt.h264 && !h264) { rec(name, true, 'SKIP：这个浏览器不带 H.264'); continue }
      try {
        const a = arts[key]
        assert(a, `没种 ${key}`)
        await go('#/')
        await go(`#/artifacts?a=${a.artifact_id}`)
        await page.waitForSelector('.ap-page', { timeout: 15000 })
        const sel = kind === 'video' ? '.ap-media video' : kind === 'image' ? '.ap-image img' : kind === 'frame' ? 'iframe.ap-frame'
          : key === 'md_long' ? '.ap-doc' : key === 'code_wide' ? '.ap-code' : '.ap-pv-text'
        await page.waitForSelector(sel, { timeout: 20000 })
        if (kind === 'video') await page.waitForFunction(() => { const x = document.querySelector('.ap-media video'); return x && (x.readyState >= 1 || x.error) }, null, { timeout: 60000 })
        if (kind === 'image') await page.waitForFunction(() => { const x = document.querySelector('.ap-image img'); return x && x.complete && x.naturalWidth > 0 }, null, { timeout: 30000 })
        if (kind === 'frame') await page.waitForTimeout(1500)
        await page.waitForTimeout(500)  // 进场动画（rise）走完
        const m = await measure(page, sel)
        await shot(key)
        const errs = check(kind, m, opt)
        if (kind === 'code' && !errs.length) {  // 宽代码：横向滚动只在代码块里
          const s = await page.evaluate(() => { const b = document.querySelector('.ap-code-body'); return { sw: b.scrollWidth, cw: b.clientWidth } })
          if (s.sw <= s.cw) errs.push(`宽代码没出现块内横向滚动（${s.sw} <= ${s.cw}）`)
        }
        rec(name, !errs.length, errs.length ? errs.join('；') : `元素 ${fmt(m.el)}，内容区 ${fmt(m.stage || m.body)}`)
      } catch (e) { await shot(key + '-fail').catch(() => {}); rec(name, false, String(e).slice(0, 300)) }
    }

    // 云电脑查看器
    for (const [task, label] of [['bt_desk', '16:9 远程画面'], ['bt_phone', '9:16 远程画面']]) {
      const name = `${vp.id} cloudpc_${task}`
      if (only && !name.includes(only)) continue
      try {
        await go('#/')
        await go(`#/browser?task=${task}&from=app`)
        await page.waitForSelector('.bv-screen iframe', { timeout: 15000 })
        await page.waitForTimeout(800)
        const m = await page.evaluate((rectSrc) => {
          const rectOf = eval(rectSrc); const pg = document.getElementById('page'), scr = document.querySelector('.bv-screen'), fr = scr.querySelector('iframe'), v = document.querySelector('.browser-viewer')
          return { scr: rectOf(scr), fr: rectOf(fr), v: rectOf(v), pg: pg && rectOf(pg), vw: innerWidth, vh: innerHeight, sc: pg && { sh: pg.scrollHeight, ch: pg.clientHeight, sw: pg.scrollWidth, cw: pg.clientWidth } }
        }, rectOf.toString())
        await shot(task)
        const errs = []
        const fx = page.frames().find((f) => f.url().includes('/v1/browser/vnc'))
        if (!fx || !(await fx.evaluate(() => !!document.querySelector('svg')).catch(() => false))) errs.push('vnc 夹具没生效（iframe 里不是夹具页）')
        if (m.sc.sh > m.sc.ch + T) errs.push(`页面要滚动才能看全（${m.sc.sh} > ${m.sc.ch}）`)
        if (m.scr.b > m.vh + T || m.scr.r > m.vw + T) errs.push(`画面区超出可视区：${fmt(m.scr)}，视口 ${m.vw}x${m.vh}`)
        if (m.scr.h < Math.min(200, m.vh * 0.4)) errs.push(`画面区太矮：${m.scr.h.toFixed(0)}`)
        if (Math.abs(m.fr.w - m.scr.w) > T || Math.abs(m.fr.h - m.scr.h) > T) errs.push(`iframe 没铺满画面区：${fmt(m.fr)} vs ${fmt(m.scr)}`)
        if (Math.abs(m.scr.cx - (m.pg ? m.pg.cx : m.vw / 2)) > T) errs.push(`画面区在主区里没居中：${m.scr.cx.toFixed(1)} vs ${(m.pg ? m.pg.cx : m.vw / 2).toFixed(1)}`)
        rec(name, !errs.length, errs.length ? errs.join('；') : `${label}：画面区 ${fmt(m.scr)}`)
      } catch (e) { await shot(task + '-fail').catch(() => {}); rec(name, false, String(e).slice(0, 300)) }
    }
    // 动态里的全屏看图（FeedMedia Viewer）：Core 里没有带外链图的动态，这里把同一份 DOM 结构挂到页面上，用应用真实的样式量
    for (const [key, w, h] of [['feedview_916', 1080, 1920], ['feedview_169', 1920, 1080]]) {
      const name = `${vp.id} ${key}`
      if (only && !name.includes(only)) continue
      try {
        await go('#/')
        await page.waitForSelector('#page', { timeout: 15000 })
        await page.evaluate(async ([w, h]) => {
          const cv = document.createElement('canvas'); cv.width = w; cv.height = h
          const g = cv.getContext('2d'); const gr = g.createLinearGradient(0, 0, w, h); gr.addColorStop(0, '#c2410c'); gr.addColorStop(1, '#1d4ed8'); g.fillStyle = gr; g.fillRect(0, 0, w, h)
          g.fillStyle = '#fff'; g.font = '80px sans-serif'; g.fillText(`${w}x${h}`, 60, 140)
          const d = document.createElement('div')
          d.innerHTML = `<div class="overlay img-viewer fm-viewer fm-test" role="dialog"><div class="img-viewer-bar"><button class="icon-btn">x</button></div><div class="fm-stage"><img alt="t"></div>` +
            `<div class="fm-credit"><p>说明文字</p><span class="t-caption">作者 · 许可</span><a class="link-btn small" href="#">在原站看</a></div></div>`
          const el = d.firstElementChild; el.querySelector('img').src = cv.toDataURL('image/png'); document.body.appendChild(el)
          await new Promise((r) => { const im = el.querySelector('img'); im.complete ? r() : (im.onload = r) })
        }, [w, h])
        await page.waitForTimeout(400)
        const m = await page.evaluate((rectSrc) => {
          const rectOf = eval(rectSrc); const q = (s) => document.querySelector(s); const img = q('.fm-test img'), st = q('.fm-test .fm-stage'), cr = q('.fm-test .fm-credit'), ov = q('.fm-test')
          return { el: rectOf(img), stage: rectOf(st), body: rectOf(st), credit: rectOf(cr), ov: rectOf(ov), page: null, doc: { sh: 0, sw: document.documentElement.scrollWidth }, vw: innerWidth, vh: innerHeight, natural: [img.naturalWidth, img.naturalHeight], hit: true }
        }, rectOf.toString())
        await shot(key)
        const errs = check('image', m)
        if (m.credit.b > m.vh + T) errs.push(`署名行掉到可视区外：${fmt(m.credit)}，视口高 ${m.vh}`)
        if (m.el.b > m.credit.t + T) errs.push(`图盖住了署名行：图 ${fmt(m.el)}，署名 ${fmt(m.credit)}`)
        await page.evaluate(() => document.querySelector('.fm-test')?.remove())
        rec(name, !errs.length, errs.length ? errs.join('；') : `图 ${fmt(m.el)}，舞台 ${fmt(m.stage)}`)
      } catch (e) { await shot(key + '-fail').catch(() => {}); await page.evaluate(() => document.querySelector('.fm-test')?.remove()).catch(() => {}); rec(name, false, String(e).slice(0, 300)) }
    }
    if (errors.length) console.log(vp.id, 'page errors:', JSON.stringify(errors.slice(0, 3)))
    await ctx.close()
  }
} finally { await browser.close() }
fs.writeFileSync(path.join(out, 'result.json'), JSON.stringify(results, null, 2))
const bad = results.filter((r) => !r.ok)
console.log(`\n${results.length - bad.length}/${results.length} 通过`)
process.exit(bad.length ? 1 : 0)
