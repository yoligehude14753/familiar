// 全页面视觉与交互走查：App 所有页面和状态 × 三种宽度（手机 390、Mac 窗口 1200 / 1440）× 深浅两色，每张图跑通用断言，另跑几条交互。只连本机 mock。
// 一条命令（起 mock、跑本脚本和 desktop-shot / layout-shot）：web/test/visual_all.sh，说明见 web/test/VISUAL.md。
// 单独跑：PW=/path/to/playwright-core node web/mock/allpages-shot.mjs <输出目录> [--check] [--grep=片段] [--vp=w1200,w1440,m390] [--scheme=dark,light] [--jobs=3] [--no-flows]
// 浏览器版本与 playwright-core 不配套时 CHROME=<浏览器路径>（daheng 上用完整 Chromium，headless shell 会崩）。
// 需要三个 mock（已 npm run build）：
//   MOCK_URL        有数据，MOCK_APPROVAL=1（默认 http://127.0.0.1:18931/）
//   MOCK_BARE_URL   MOCK_EMPTY=1 MOCK_FIRST_SCREEN=none：空态、未绑定设备、首次配置（默认 :18934）
//   MOCK_FAIL_URL   MOCK_RPC_FAIL=<列表方法> MOCK_LOGIN=removed：加载失败、设备已移除、连接中 / 连不上、断线条（默认 :18935）
// 输出：<目录>/<页面>__<宽度>-<配色>.png、report.json、report.md（按页面汇总）；--check 时有「错误」级问题退出码 1。
// 「只记录」的页面（共享算力、口令落地页由 visual-shot.mjs 管）问题照报，但不计入退出码。
// 断言（每张图）：
//   错误  横向溢出；文字被硬截（没省略号）；按钮文字折行；同行按钮高矮不一；对话框内容 / 按钮区不齐；页面列卡片 / 标题左右不齐；
//         设置行文字贴边；返回键和标题不在一条中线；正文对比度 < 3:1；按钮 / 链接没有可读名称（读屏读不到）；
//         aria-hidden 里有可聚焦元素；页面上出现 undefined / NaN / [object Object] / 原始错误码；
//         手机：触屏点击区域 < 24px，子页没有返回键；桌面：没有侧栏、出现底部 tab、按钮被拉成整行（> 520px）
//   警告  对比度 3–4.5:1；手机触屏点击区域 24–44px；中文界面里的技术词（API、token、Core、JSON…）；桌面正文行宽 > 960px；
//         桌面内容列 < 480px 而右侧大片留白；键盘 Tab 到的元素看不出焦点
// 交互（--no-flows 跳过）：手机抽屉（会话列表）、⌘K 搜索、? 快捷键、⌘N 新旁聊、Esc 关弹层且焦点回来、模型来源「测试」看引擎自检
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const args = process.argv.slice(2)
const out = args.find((a) => !a.startsWith('--')) || 'web/screenshots/allpages'
const flag = (k) => args.includes(`--${k}`)
const opt = (k) => args.find((a) => a.startsWith(`--${k}=`))?.slice(k.length + 3)
const check = flag('check'), grep = opt('grep'), jobs = Number(opt('jobs') || 3)
const URLS = {
  main: process.env.MOCK_URL || 'http://127.0.0.1:18931/',
  bare: process.env.MOCK_BARE_URL || 'http://127.0.0.1:18934/',
  fail: process.env.MOCK_FAIL_URL || 'http://127.0.0.1:18935/',
}
for (const u of Object.values(URLS)) assert(['127.0.0.1', 'localhost'].includes(new URL(u).hostname), '只能使用本机 mock')
fs.mkdirSync(out, { recursive: true })

const UA_PHONE = 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36'
const ALL_VPS = { w1440: { viewport: { width: 1440, height: 900 } }, w1200: { viewport: { width: 1200, height: 800 } },
  m390: { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2, userAgent: UA_PHONE } }
const VPS = (opt('vp')?.split(',') || Object.keys(ALL_VPS)).map((k) => [k, ALL_VPS[k]])
const SCHEMES = opt('scheme')?.split(',') || ['dark', 'light']
const keep = (name) => !grep || grep.split(',').some((g) => name.includes(g))

// 旧链接要检查实际跳转目的地。桌面设置根页打开第一项，手机显示目录。
// [名字, 路由, 等待选择器, { sub: 子页（手机要有返回键）, record: 只记录不计退出码, mock: main|bare|fail, session: false 不登录, native: 原生首启 }]
const S = (p, extra = '') => `#/settings?p=${p}${extra}`
const PAGES = [
  // 聊天
  ['chat', '#/chat', '.app-root .thread .bubble'], ['chat-side', '#/chat?s=ses_side1', '.thread .bubble', { sub: true }], ['chat-long', '#/chat?s=ses_long', '.thread .bubble', { sub: true }],
  ['chat-report', '#/chat?s=ses_report', '.comm-origin', { sub: true }], ['chat-data', '#/chat?s=ses_data', '.thread .md', { sub: true }],
  // 一级页
  ['feed', '#/feed', '.feed-page .fcard-open'], ['inspiration', '#/inspiration', '.insp-list-page'], ['goals', '#/goals', '.goals-rows:not([aria-hidden]) .goal-row'], ['goal-detail', '#/goals?g=g1', '.gd-title', { sub: true }], ['goal-job', '#/goals?job=job_brief', '[role=dialog]', { sub: true }],
  ['artifacts', '#/artifacts', '.art-open'], ['artifact-html', '#/artifacts?a=art_html', '.ap-frame.html:not(.hidden)', { sub: true }], ['artifact-md', '#/artifacts?a=art_brief', '.ap-doc table', { sub: true }],
  ['ideas', '#/ideas', '.goals-discovery .dw-item', { sub: true }], ['idea-detail', '#/ideas?i=i1', '.idd-top-title', { sub: true }], ['diaries', '#/diaries', '.dy-page .fcard-open'],
  // 其它页
  ['search', '#/search', '.as-field input', { sub: true }], ['search-q', '#/search?q=耳机', '#as-list [role=option] .as-a mark', { sub: true }], ['browser', '#/browser', '.browser-page .cp-row', { sub: true }], ['memory', '#/memory', '.mem-home', { sub: true }],
  ['workflows', '#/workflows', '.wf-list .wf-row', { sub: true }], ['archived', '#/archived', '.archived-open', { sub: true }], ['trash', '#/trash', '.archived-open', { sub: true }], ['new-group', '#/newgroup', '.ng-name-row', { sub: true }],
  ['admin', '#/admin', '.mod-groups', { sub: true }],
  // 设置
  ['settings', '#/settings'], ['legacy-naming', S('naming'), '.nm-field input', { sub: true }], ['set-permissions', S('permissions'), '.perm-row', { sub: true }],
  ['set-notifications', S('notifications'), '.sna-notify', { sub: true }], ['set-proactive', S('proactive'), null, { sub: true }], ['set-appearance', S('appearance'), '.nm-field input', { sub: true }],
  ['set-devices', S('devices'), 'button.dev-row', { sub: true }], ['set-device', S('devices', '&d=pixel-9'), '.dev-kv', { sub: true }], ['set-connectors', S('connectors'), '.cn-row', { sub: true }],
  ['set-skills', S('skills'), '.skills-page', { sub: true }],
  ['set-model', S('model'), '.model-settings .mdl-status', { sub: true }], ['set-model-new', S('model', '&s=new'), '.model-settings .t-section', { sub: true }], ['set-model-edit', S('model', '&s=u1'), '.mdl-upstream-btn', { sub: true }],
  ['set-own-machine', S('own-machine'), null, { sub: true }], ['set-bots', S('bots'), '.bs-row', { sub: true }], ['set-bot-new', S('bots', '&b=new'), '#new-bot', { sub: true }],
  ['legacy-applock', S('app-lock')], ['legacy-vault', S('vault')], ['set-data', S('data-controls'), null, { sub: true }], ['set-report', S('report-issue'), null, { sub: true }],
  ['set-about', S('about'), '.set-ver', { sub: true }], ['set-developer', S('developer'), '.mod-groups', { sub: true }], ['set-modules', '#/admin?p=advanced', '.mod-groups .set-row', { sub: true }],
  ['set-share', S('share'), null, { sub: true, record: true }], ['set-share-new', S('share', '&s=new'), null, { sub: true, record: true }],
  // 空态 + 首次引导
  ['empty-chat', '#/chat', '.app-root .first-screen', { mock: 'bare' }], ['empty-feed', '#/feed', '.feed-page .onboard h2', { mock: 'bare' }], ['empty-goals', '#/goals', '.goals-group .goals-note:not([role=alert])', { mock: 'bare' }],
  ['empty-artifacts', '#/artifacts', '.art-page .art-state', { mock: 'bare' }], ['empty-ideas', '#/ideas', '.goals-discovery .goals-note:not([role=alert])', { mock: 'bare' }], ['empty-archived', '#/archived', '.archived-empty .empty-text', { mock: 'bare', sub: true }],
  ['empty-trash', '#/trash', '.archived-empty .t-card-title', { mock: 'bare', sub: true }], ['empty-search', '#/search?q=没有的东西', '.as-state .t-card-title', { mock: 'bare', sub: true }], ['empty-browser', '#/browser', '.browser-page .cp-state', { mock: 'bare', sub: true }],
  ['need-join', '#/chat', '.reconnect-input', { mock: 'bare', session: false }],
  ['welcome-firstrun', '#/chat', '.first-run.entry-page h1', { mock: 'bare', session: false, native: true }],
  // 加载失败
  ['fail-feed', '#/feed', '.feed-page .page-state-btn', { mock: 'fail' }], ['fail-goals', '#/goals', '.goals-group .goals-note[role=alert] button', { mock: 'fail' }], ['fail-artifacts', '#/artifacts', '.art-page .page-state-btn', { mock: 'fail' }],
  ['fail-ideas', '#/ideas', '.goals-discovery .goals-note button', { mock: 'fail' }], ['fail-devices', S('devices'), '.dev-load-error button', { mock: 'fail', sub: true }], ['fail-model', S('model'), '.model-settings .empty-act button', { mock: 'fail', sub: true }],
  ['device-removed', '#/chat', '.reconnect-input', { mock: 'fail', session: false }],
]
// ---------- 页面里跑的断言 ----------
function audit({ desk, sub, lang }) {
  const vw = innerWidth, vh = innerHeight, issues = []
  const bad = (rule, msg, el) => issues.push({ level: 'error', rule, msg, at: el ? sel(el) : '' })
  const warn = (rule, msg, el) => issues.push({ level: 'warn', rule, msg, at: el ? sel(el) : '' })
  function sel(el) {
    const p = []
    for (let e = el; e && e.nodeType === 1 && p.length < 4; e = e.parentElement) p.unshift(e.tagName.toLowerCase() + (e.id ? `#${e.id}` : '') + [...e.classList].slice(0, 2).map((c) => `.${c}`).join(''))
    return p.join(' > ') + (el.textContent ? ` 「${el.textContent.trim().slice(0, 24)}」` : '')
  }
  const R = (e) => e.getBoundingClientRect()
  const cs = (e) => getComputedStyle(e)
  const shown = (e) => { const r = R(e), s = cs(e); return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && Number(s.opacity) > 0.05 }
  const inView = (e) => { const r = R(e); return r.bottom > 0 && r.top < vh && r.right > 0 && r.left < vw }
  const near = (a, b, d = 1.5) => Math.abs(a - b) <= d
  const innerLeft = (e) => { const s = cs(e); return R(e).left + parseFloat(s.borderLeftWidth) + parseFloat(s.paddingLeft) }
  const all = [...document.querySelectorAll('body *')].filter((e) => !['SCRIPT', 'STYLE', 'BR', 'OPTION'].includes(e.tagName) && !e.closest('svg *') && shown(e))
  const ownText = (e) => [...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join('').trim()
  const clipped = (e) => { for (let a = e.parentElement; a && a !== document.body; a = a.parentElement) if (cs(a).overflowX !== 'visible') return true; return false }
  const offscreenDrawer = (e) => !!e.closest('.side-wrap:not(.open)') && !desk
  // 横向溢出
  const se = document.scrollingElement
  if (se.scrollWidth > vw + 1) bad('overflow-x', `页面可以横向滚动：内容宽 ${se.scrollWidth}，视口 ${vw}`)
  for (const e of all) {
    const r = R(e)
    if (cs(e).position === 'fixed' && r.width >= vw) continue
    if ((r.right > vw + 1 || r.left < -1) && !clipped(e) && !e.closest('[aria-hidden="true"]') && !offscreenDrawer(e)) { bad('overflow-x', `元素伸出视口：${Math.round(r.left)}–${Math.round(r.right)} / ${vw}`, e); break }
  }
  // 文字硬截、按钮文字折行
  for (const e of all) {
    const s = cs(e)
    if (!ownText(e)) continue
    if ((s.overflowX === 'hidden' || s.overflowX === 'clip') && s.whiteSpace === 'nowrap' && s.textOverflow !== 'ellipsis' && e.scrollWidth > e.clientWidth + 1)
      bad('text-cut', `文字被截掉且没有省略号：内容 ${e.scrollWidth} > 盒子 ${e.clientWidth}`, e)
    if (e.matches('button, .btn, .chip, a.btn') && !e.closest('.bubble, .md, .composer') && !e.matches('.fcard-open')) { // .fcard-open 是卡片标题（设计上最多两行，见 styles.css），不是短按钮；标题恰好 16 字时随字体/卡宽折行不算缺陷
      const lh = parseFloat(s.lineHeight) || parseFloat(s.fontSize) * 1.3
      const tops = []
      for (const n of e.childNodes) {
        if (n.nodeType !== 3 || !n.textContent.trim()) continue
        const range = document.createRange(); range.selectNodeContents(n)
        tops.push(...[...range.getClientRects()].filter((x) => x.width > 1).map((x) => x.top))
      }
      const lines = tops.length ? Math.round((Math.max(...tops) - Math.min(...tops)) / lh) + 1 : 1
      if (lines > 1 && e.textContent.trim().length <= 16) bad('btn-wrap', '按钮 / 标签文字折成了两行', e)
    }
  }
  // 同一行操作按钮高度一致
  for (const row of document.querySelectorAll('.row, .acts, .mdl-actions, .dev-actions, .first-run-foot')) {
    const bs = [...row.children].filter((x) => x.matches('.btn, button.btn') && shown(x))
    if (bs.length < 2) continue
    const hs = bs.map((b) => Math.round(R(b).height)), tops = bs.map((b) => Math.round(R(b).top))
    if (new Set(tops).size === 1 && Math.max(...hs) - Math.min(...hs) > 1) bad('btn-height', `同一行按钮高度不一：${hs.join(' / ')}`, row)
  }
  // 对话框
  for (const d of document.querySelectorAll('.dialog')) {
    const h = d.querySelector('.dialog-head h2'); if (!h) continue
    const hl = R(h).left
    for (const c of d.children) {
      if (c.matches('.dialog-head') || !shown(c)) continue
      const kids = c.matches('.row') ? [...c.children].filter(shown) : [c]
      const left = c.matches('.row') ? Math.min(...kids.map((k) => R(k).left)) : innerLeft(c)
      if (!c.matches('.row') && !near(left, hl, 2)) bad('dialog-align', `对话框内容和标题左边差 ${Math.round(left - hl)}px`, c)
    }
  }
  // 页面列：分组卡、标题、说明左右边对齐
  for (const col of document.querySelectorAll('.page-inner')) {
    const cards = [...col.querySelectorAll(':scope > .set-group, :scope > .list-rows, :scope > .card')].filter(shown)
    if (!cards.length) continue
    const ref = R(cards[0])
    for (const c of cards) { const r = R(c); if (!near(r.left, ref.left) || !near(r.right, ref.right)) { bad('col-align', `卡片左右边没对齐：${Math.round(r.left)}–${Math.round(r.right)}，基准 ${Math.round(ref.left)}–${Math.round(ref.right)}`, c); break } }
    for (const t of [...col.querySelectorAll(':scope > h2, :scope > .mdl-hint, :scope > .cn-head')].filter(shown)) {
      if (!near(R(t).left, ref.left, 2)) { bad('col-align', `标题 / 说明左边和卡片差 ${Math.round(R(t).left - ref.left)}px`, t); break }
    }
  }
  // 设置行：文字不贴上下边
  const textBox = (el) => {
    let top = Infinity, bottom = -Infinity
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT)
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      if (!n.textContent.trim() || !shown(n.parentElement)) continue
      const range = document.createRange(); range.selectNodeContents(n)
      for (const x of range.getClientRects()) if (x.width > 1) { top = Math.min(top, x.top); bottom = Math.max(bottom, x.bottom) }
    }
    return top === Infinity ? null : { top, bottom }
  }
  for (const row of document.querySelectorAll('.set-group > .set-row, .set-group > .dev-row')) {
    if (!shown(row)) continue
    const t = textBox(row), r = R(row); if (!t) continue
    if (r.bottom - t.bottom < 5 || t.top - r.top < 5) bad('edge', `文字贴着行的${r.bottom - t.bottom < 5 ? '下' : '上'}边：只差 ${Math.round(Math.min(r.bottom - t.bottom, t.top - r.top))}px`, row)
  }
  // 页头：返回键与标题同一水平中线
  for (const h of document.querySelectorAll('.cn-head')) {
    const b = h.querySelector('.set-back'), t = h.querySelector('h1')
    if (!b || !t || !shown(b) || !shown(t)) continue
    if (!near((R(b).top + R(b).bottom) / 2, (R(t).top + R(t).bottom) / 2, 2)) bad('v-center', '返回键和标题不在一条中线', h)
  }
  // 对比度
  const rgb = (s) => { const m = s.match(/rgba?\(([^)]+)\)/); if (!m) return null; const [r, g, b, a = 1] = m[1].split(/[ ,/]+/).filter(Boolean).map(Number); return { r, g, b, a } }
  const lum = ({ r, g, b }) => { const f = (c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4 }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b) }
  const mix = (top, bot) => ({ r: top.r * top.a + bot.r * (1 - top.a), g: top.g * top.a + bot.g * (1 - top.a), b: top.b * top.a + bot.b * (1 - top.a), a: 1 })
  const bgOf = (e) => {
    const stack = []
    for (let a = e; a; a = a.parentElement) { const s = cs(a); if (s.backgroundImage !== 'none') return null; const c = rgb(s.backgroundColor); if (c && c.a > 0) { stack.push(c); if (c.a >= 1) break } }
    let c = { r: 255, g: 255, b: 255, a: 1 }
    if (!stack.length || stack.at(-1).a < 1) c = matchMedia('(prefers-color-scheme: dark)').matches ? { r: 0, g: 0, b: 0, a: 1 } : c
    for (const x of stack.reverse()) c = mix(x, c)
    return c
  }
  let lowWarn = 0
  for (const e of all) {
    if (ownText(e).length < 2) continue
    if (e.closest('[disabled], [aria-disabled="true"], .skel, .bubble, .md, .md-body, .pcard, .feed-media, .skip') || e.matches('input, textarea, select')) continue
    const s = cs(e), fg = rgb(s.color), bg = bgOf(e)
    if (!fg || !bg || fg.a === 0) continue
    let op = 1; for (let a = e; a; a = a.parentElement) op *= Number(cs(a).opacity)
    const f = mix({ ...fg, a: fg.a * op }, bg)
    const [l1, l2] = [lum(f), lum(bg)].sort((a, b) => b - a), ratio = (l1 + 0.05) / (l2 + 0.05)
    const px = parseFloat(s.fontSize), large = px >= 24 || (px >= 18.66 && Number(s.fontWeight) >= 600)
    if (ratio < 3) { bad('contrast', `对比度 ${ratio.toFixed(2)}:1（${s.color} on rgb(${bg.r | 0},${bg.g | 0},${bg.b | 0})，${px}px）`, e); continue }
    if (ratio < 4.5 && !large && lowWarn++ < 6) warn('contrast', `对比度 ${ratio.toFixed(2)}:1 低于 4.5（${px}px）`, e)
  }
  // 读屏：按钮 / 链接要有名字；aria-hidden 里不能有可聚焦元素
  const nameOf = (e) => (e.getAttribute('aria-label') || e.getAttribute('title') || (e.getAttribute('aria-labelledby') && document.getElementById(e.getAttribute('aria-labelledby'))?.textContent) || e.textContent || e.querySelector('img[alt]')?.alt || '').trim()
  for (const e of document.querySelectorAll('button, a[href], [role=button], input:not([type=hidden]), textarea, select')) {
    if (!shown(e) || offscreenDrawer(e) || e.closest('[aria-hidden="true"]')) continue
    if (e.matches('input, textarea, select')) {
      const lab = e.getAttribute('aria-label') || e.getAttribute('placeholder') || e.getAttribute('title') || (e.id && document.querySelector(`label[for="${e.id}"]`)) || e.closest('label') || (e.getAttribute('aria-labelledby'))
      if (!lab && !['checkbox', 'radio', 'range', 'file'].includes(e.type)) bad('a11y-name', '输入框没有标签，读屏读不出是填什么的', e)
      continue
    }
    if (!nameOf(e)) bad('a11y-name', '按钮 / 链接没有文字也没有 aria-label，读屏只读「按钮」', e)
  }
  for (const h of document.querySelectorAll('[aria-hidden="true"]')) {
    const f = [...h.querySelectorAll('button, a[href], input, textarea, select, [tabindex]:not([tabindex="-1"])')].find((x) => shown(x) && !x.disabled)
    if (f && shown(h)) { bad('a11y-hidden-focus', 'aria-hidden 区域里有能 Tab 到的元素（读屏读不到，键盘却能进去）', f); break }
  }
  // 文案：调试字样、原始错误码；中文界面里的技术词
  const text = [...all].filter((e) => !e.closest('.bubble, .md, .md-body, pre, code, .pcard, input, textarea, .sidebar .sb-list, .sb-row')).map(ownText).filter(Boolean)
  for (const s of text) {
    if (/\bundefined\b|\bNaN\b|\[object |\bnull\b|unknown_method|未知方法|not_found|mock rpc fail|\binternal\b/.test(s)) { bad('copy-raw', `界面上出现原始值 / 错误码：「${s.slice(0, 40)}」`); break }
  }
  if (lang === 'zh') {
    const tech = new Set()
    // mock 样例数据（新闻、目标、日记、样例地址）里的技术词不算界面文案
    const sample = /Agents? SDK|agent SDK|Tailscale|mock Core|Core 和 web|Core \+ macOS|Core 跑通|relay\.familiar\.example/
    for (const s of text.filter((x) => !sample.test(x))) for (const m of s.matchAll(/\b(API|token|Token|Core|RPC|WebSocket|JSON|endpoint|SSH|ssh|Tailscale|relay|LAN|URL|HTTP|OAuth|webhook|cron|CLI|SDK|daemon|localhost|127\.0\.0\.1)\b/g)) tech.add(window.__tapdbg ? `${m[1]}「${s.slice(Math.max(0, m.index - 20), m.index + 30)}」` : m[1])
    if (tech.size) warn('copy-tech', `中文界面里有技术词：${[...tech].join('、')}`)
  }
  // 手机：点击区域、子页返回
  if (!desk) {
    const small = [], tiny = []
    // 透明 ::before / ::after 往外扩的点击区也算（styles.css 粗指针下 .icon-btn 等的做法）
    const hitBox = (e) => {
      const r = R(e), px = (v) => (v.endsWith('px') ? parseFloat(v) : 0)
      let w = r.width, h = r.height
      for (const pe of ['::before', '::after']) {
        const a = getComputedStyle(e, pe)
        if (a.content === 'none' || a.position !== 'absolute') continue
        w = Math.max(w, r.width - px(a.left) - px(a.right)); h = Math.max(h, r.height - px(a.top) - px(a.bottom))
      }
      return { width: w, height: h }
    }
    for (const e of document.querySelectorAll('button, a[href], [role=button], input[type=checkbox], input[type=radio], select')) {
      if (!shown(e) || !inView(e) || offscreenDrawer(e) || e.disabled || e.closest('[aria-hidden="true"], .bubble, .md, .md-body, .insp-card')) continue // 灵感卡整张可点，量卡片
      if (e.tagName === 'A' && cs(e).display === 'inline') continue // 正文里的行内链接
      // 小控件包在更大的可点 label / 行里：量外层
      const host = e.closest('label, .set-row, .dev-row') && !e.matches('button, a') ? e.closest('label, .set-row, .dev-row') : e
      const r = hitBox(host), m = Math.min(r.width, r.height), label = (nameOf(e) || e.tagName).slice(0, 10) + (window.__tapdbg ? `<${host.tagName.toLowerCase()}.${[...host.classList].join('.')} ${Math.round(r.width)}x${Math.round(r.height)}>` : '')
      if (m < 23.5) tiny.push(label); else if (m < 43.5) small.push(label)
    }
    if (tiny.length) bad('tap-size', `触屏点击区域小于 24px：${[...new Set(tiny)].slice(0, 8).join('、')}`)
    if (small.length) warn('tap-44', `触屏点击区域 24–44px（${small.length} 个）：${[...new Set(small)].slice(0, 8).join('、')}`)
    if (sub) {
      const back = [...document.querySelectorAll('.set-back, .dback, [aria-label^="返回"], [title^="返回"], [aria-label^="回到"], [aria-label^="Back"], [aria-label^="Close"], [aria-label^="关闭"], .as-cancel')].find((e) => shown(e) && inView(e))
      if (!back) bad('back', '手机子页没有返回键（只能靠系统返回 / 侧滑）')
    }
  }
  // 桌面：真正的桌面布局
  if (desk && document.querySelector('.app-root') && !document.querySelector('.first-run')) {
    const side = document.querySelector('.sidebar'), nav = document.querySelector('.app-root .nav')
    if (!side || !shown(side) || R(side).width < 160) bad('desk-nav', '桌面宽度没有常驻侧栏')
    if (nav && shown(nav)) bad('desk-nav', '桌面宽度还显示手机底部 tab')
    for (const b of document.querySelectorAll('.page .btn, .page button.btn')) {
      if (shown(b) && R(b).width > 520 && !b.closest('.composer, .dialog, .opt-list')) { bad('desk-wide-btn', `桌面按钮被拉成整行：${Math.round(R(b).width)}px`, b); break }
    }
    const main = document.querySelector('.main')
    const col = [...document.querySelectorAll('.page .page-inner')].find(shown)
    if (main && col && R(main).width > 900 && R(col).width < 480) warn('desk-narrow', `桌面内容列只有 ${Math.round(R(col).width)}px，右侧大片留白`, col)
    for (const p of document.querySelectorAll('.page p, .page li')) { if (shown(p) && R(p).width > 960 && ownText(p).length > 80) { warn('desk-measure', `正文一行 ${Math.round(R(p).width)}px，太长不好读`, p); break } }
  }
  const seen = new Set()
  return issues.filter((x) => { const k = x.rule + x.msg + x.at; if (seen.has(k)) return false; seen.add(k); return true })
}

// ---------- 运行 ----------
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
const report = []
let shots = 0
const lang = (await (await fetch(URLS.main)).text()).includes('lang="en"') ? 'en' : 'zh'
const logins = {}
async function login(mock) {
  if (logins[mock]) return logins[mock]
  const r = await fetch(new URL('/v1/auth/login', URLS[mock]), { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ passphrase: process.env.MOCK_PASS ?? 'muse' }) })
  assert.equal(r.status, 200, `mock ${mock} 登录失败`)
  return (logins[mock] = await r.json())
}

async function newCtx(vp, scheme, o = {}) {
  const mock = o.mock || 'main', base = URLS[mock]
  const ctx = await browser.newContext({ ...ALL_VPS[vp], colorScheme: scheme, permissions: ['clipboard-write'] })
  // 不让样例中的图片、服务地址或重连路线发往外部。仅允许这三个 mock。
  const origins = new Set(Object.values(URLS).map((u) => new URL(u).origin))
  await ctx.route('**/*', (route) => origins.has(new URL(route.request().url()).origin) ? route.continue() : route.abort())
  await ctx.routeWebSocket((url) => !origins.has(url.origin.replace(/^ws/, 'http')), (socket) => socket.close())
  const session = o.session === false ? null : { ...await login(mock), base: base.replace(/\/$/, ''), node_id: `allpages-${vp}-${scheme}`, saved_at: Date.now() }
  await ctx.addInitScript(({ session, scheme, o }) => {
    if (window !== window.top || sessionStorage.getItem('apqa')) return
    sessionStorage.setItem('apqa', '1')
    localStorage.setItem('pam.theme', scheme)
    if (!o.disclosure) localStorage.setItem('pam.disclosure_v1', '1')
    localStorage.setItem('pam.dev', '1')
    if (session) localStorage.setItem('pam.session', JSON.stringify(session))
  }, { session, scheme, o })
  if (process.env.VA_TAPDBG) await ctx.addInitScript(() => { window.__tapdbg = true })
  if (o.native && vp.startsWith('w')) await ctx.addInitScript(() => {
    window.webkit = { messageHandlers: { pam: { postMessage: async () => null } } }
    window.__PAM_NATIVE__ = { platform: 'windows', firstOpen: true, capabilities: ['local_core'] }
  })
  // 手机浏览器首次打开静态页面，地址本身不提供 Core。
  if (o.native && !vp.startsWith('w')) await ctx.route('**/v1/health', (route) => route.fulfill({ status: 404, body: '' }))
  return { ctx, base }
}

function note(name, vp, scheme, file, issues, o) {
  report.push({ page: name, vp, scheme, file, record: !!o.record, issues })
  const errs = issues.filter((x) => x.level === 'error')
  if (errs.length) console.log(`${o.record ? '·（只记录）' : '✗'} ${file}\n${errs.map((x) => `    [${x.rule}] ${x.msg}${x.at ? `  @ ${x.at}` : ''}`).join('\n')}`)
}

// 键盘：Tab 几下，焦点要看得见、不能掉到 body
async function keyboard(page) {
  const issues = []
  await page.mouse.click(1, 1).catch(() => {})
  for (let i = 0; i < 5; i++) {
    await page.keyboard.press('Tab')
    const f = await page.evaluate(() => {
      const e = document.activeElement; if (!e || e === document.body) return null
      const s = getComputedStyle(e), r = e.getBoundingClientRect()
      return { ring: (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0) || s.boxShadow !== 'none', visible: r.width > 2 && r.height > 2, text: (e.getAttribute('aria-label') || e.textContent || e.tagName).trim().slice(0, 16) }
    })
    if (f && f.visible && !f.ring) { issues.push({ level: 'warn', rule: 'focus', msg: `Tab 到「${f.text}」看不出焦点`, at: '' }); break }
  }
  return issues
}

async function runPage(page, base, [name, hash, wait, o = {}], vp, scheme) {
  const desk = vp.startsWith('w'), file = `${name}__${vp}-${scheme}.png`
  const missing = page.missing = new Set()
  try {
    if (name === 'search-q' && lang === 'en') hash = '#/search?q=headphones'
    if (name === 'device-removed' || name === 'need-join') {
      const [login] = await Promise.all([
        page.waitForResponse((r) => new URL(r.url()).pathname === '/v1/auth/login' && r.request().method() === 'POST', { timeout: 10000 }),
        page.goto(new URL(hash, base).href),
      ])
      assert.equal(login.status(), name === 'device-removed' ? 403 : 401)
      if (name === 'device-removed') assert.equal((await login.json()).error?.code, 'device_removed')
    } else await page.goto(new URL(hash, base).href)
    // 旧入口直接转向新页面，检查最终路由和内容，避免把上一页、骨架或登录页当成通过。
    const settingsRoot = ['settings', 'legacy-applock', 'legacy-vault'].includes(name)
    const target = settingsRoot ? (desk ? '#/memory' : '#/settings')
      : hash === '#/ideas' ? '#/goals?v=discovery' : hash.startsWith('#/admin') ? S('developer') : hash
    await page.waitForURL(new URL(target, base).href, { timeout: 5000 })
    if (settingsRoot) wait = desk ? '.set-pane .mem-home' : '.set-sec button.set-row'
    const ready = page.locator(wait || '.set-pane .cn-head h1').first()
    await ready.waitFor({ timeout: 6000 })
    if (name.startsWith('fail-')) {
      assert.match((await ready.innerText()).trim(), /^(重试|Retry|Try again)$/i)
      await ready.click({ trial: true, timeout: 2500 })
    }
    if (name === 'welcome-firstrun') {
      assert.match(await ready.innerText(), /Agent Computer/)
      await page.locator('.entry-page button:enabled').first().click({ trial: true, timeout: 2500 })
    }
    if (name === 'search-q') {
      const query = new URLSearchParams(hash.split('?')[1]).get('q')
      const side = page.getByRole('group', { name: lang === 'en' ? 'Side chats' : '旁聊', exact: true })
      const row = side.getByRole('option').first()
      assert.equal(await row.locator('.as-a mark').first().innerText({ timeout: 5000 }), query)
      assert.match(await row.locator('.as-b').innerText(), /^(旁聊|Side chat) · /)
    }
    if (name === 'device-removed' || name === 'need-join') {
      const input = page.locator('.reconnect-input')
      await input.waitFor({ timeout: 10000 })
      const title = page.locator('.page-state-col').filter({ has: input }).locator('.page-state-title')
      const removed = lang === 'en' ? 'This device was removed' : '这台设备已被移除'
      const ordinary = lang === 'en' ? 'Connect to this Familiar' : '接上这台 Familiar'
      await title.waitFor({ timeout: 5000 })
      assert.equal(await title.innerText(), name === 'device-removed' ? removed : ordinary)
      {
        const join = page.getByRole('button', { name: lang === 'en' ? 'Join with link' : '用链接加入', exact: true })
        assert.ok(await input.isEditable() && await join.isDisabled())
        const payload = { v: 1, t: 'mock-pair', k: Buffer.alloc(32).toString('base64url'), r: [{ url: base }] }
        await input.fill(`familiar://join#${Buffer.from(JSON.stringify(payload)).toString('base64url')}`)
        await join.click({ trial: true, timeout: 5000 }) // 验证可点击，不消耗链接或触发配对。
        await input.clear()
      }
    }
    if (name === 'artifact-html') {
      const heading = page.frameLocator('.ap-frame.html').locator('h1')
      await heading.waitFor({ timeout: 10000 })
      assert.match(await heading.innerText(), /12 周跑步计划|12-week running plan/)
    }
    if (name === 'artifact-md') assert.match(await page.locator('.ap-doc').innerText(), /Agents SDK 2\.0/)
    await page.waitForTimeout(350)
    assert.equal(new URL(page.url()).hash, new URL(target, base).hash, '页面加载后跳到了其他入口')
    assert.ok(await ready.isVisible(), `期望内容消失：${wait || target}`)
    await page.evaluate(() => document.activeElement?.blur?.()) // 上一页 Tab 检查留下的焦点框不带进这张图
    await page.screenshot({ path: path.join(out, file) }); shots++
    const issues = await page.evaluate(audit, { desk, sub: !!o.sub, lang })
    if (desk && scheme === 'light') issues.push(...await keyboard(page))
    if (missing.size) issues.push({ level: 'info', rule: 'mock-missing', msg: `mock 没有这些方法，页面显示的是失败态：${[...missing].join('、')}`, at: '' })
    note(name, vp, scheme, file, issues, o)
  } catch (e) {
    note(name, vp, scheme, file, [{ level: 'error', rule: 'load', msg: `页面没出来：${wait || hash} · ${e.message.split('\n')[0]}`, at: '' }], o)
    await page.screenshot({ path: path.join(out, file) }).catch(() => {})
  }
}
// 同一文档里切 hash 不会新建 WS：整个页面挂一次，记到当前页
const watchMissing = (page) => page.on('websocket', (ws) => ws.on('framereceived', (f) => {
  try { const m = JSON.parse(f.payload); if (m.ok === false && m.error?.code === 'unknown_method') page.missing?.add(m.error.message.replace(/^未知方法 /, '')) } catch {}
}))

// 交互：抽屉、搜索、快捷键、新旁聊、Esc、引擎自检
async function flows(vp, scheme) {
  const desk = vp.startsWith('w'), issues = []
  const bad = (rule, msg) => issues.push({ level: 'error', rule, msg, at: '' })
  const { ctx, base } = await newCtx(vp, scheme)
  const page = await ctx.newPage()
  const snap = async (n) => { await page.waitForTimeout(350); await page.screenshot({ path: path.join(out, `flow-${n}__${vp}-${scheme}.png`) }); shots++ }
  const mod = process.platform === 'darwin' ? 'Meta' : 'Control'
  try {
    await page.goto(new URL('#/chat', base).href); await page.locator('.composer').first().waitFor()
    if (!desk) {
      await page.locator('.topbar button').first().click(); await page.waitForTimeout(400)
      if (!await page.locator('.side-wrap.open').count()) bad('flow', '手机点顶栏菜单没打开会话列表抽屉')
      await snap('drawer')
      const r = await page.evaluate(audit, { desk, sub: false, lang }); issues.push(...r.map((x) => ({ ...x, msg: `抽屉：${x.msg}` })))
      await page.locator('.side-scrim').click({ position: { x: 380, y: 400 } }).catch(() => {}); await page.waitForTimeout(300)
      if (await page.locator('.side-wrap.open').count()) bad('flow', '点抽屉外面关不掉抽屉')
    } else {
      await page.locator('.composer textarea').first().focus()
      await page.keyboard.press(`${mod}+k`); await page.waitForTimeout(500)
      if (!page.url().includes('#/search') && !await page.locator('.dialog, .cmdk, [role=dialog]').count()) bad('flow', '⌘K 没有打开搜索')
      await snap('cmdk'); await page.keyboard.press('Escape')
      await page.goto(new URL('#/chat', base).href); await page.locator('.composer').first().waitFor()
      await page.mouse.click(700, 200); await page.keyboard.press('Shift+Slash'); await page.waitForTimeout(400)
      const help = page.locator('.dialog', { hasText: /快捷键|Shortcuts/ })
      if (!await help.count()) bad('flow', '按 ? 没有打开快捷键帮助')
      else {
        await snap('shortcuts')
        issues.push(...(await page.evaluate(audit, { desk, sub: false, lang })).map((x) => ({ ...x, msg: `快捷键：${x.msg}` })))
        await page.keyboard.press('Escape'); await page.waitForTimeout(300)
        if (await help.count()) bad('esc', '快捷键帮助按 Esc 关不掉')
      }
      await page.keyboard.press(`${mod}+n`); await page.waitForTimeout(600)
      await snap('new-side')
      const draft = await page.evaluate(() => ({ focus: document.activeElement?.matches('.composer textarea'), hint: document.querySelector('.thread, .page')?.textContent.trim().length }))
      if (!draft.focus) issues.push({ level: 'warn', rule: 'focus', msg: '⌘N 新旁聊后焦点没在输入框', at: '' })
    }
    // 模型来源测试 → 引擎自检结果
    await page.goto(new URL('#/settings?p=model&s=u1', base).href); await page.waitForTimeout(1200)
    const test = page.locator('.btn:not(:disabled)', { hasText: /^测试$|^Test$/ }).first()
    if (!await test.count()) issues.push({ level: 'warn', rule: 'flow', msg: '模型来源 u1 没有可点的「测试」（mock 没有 models.list？），没看到引擎自检', at: '' })
    else {
      await test.click(); await page.locator('.mdl-check').first().waitFor({ timeout: 6000 }); await snap('model-test')
      issues.push(...(await page.evaluate(audit, { desk, sub: true, lang })).map((x) => ({ ...x, msg: `模型测试：${x.msg}` })))
    }
  } catch (e) { bad('flow', `走不下去：${e.message.split('\n')[0]}`); await snap('fail').catch(() => {}) }
  finally { await ctx.close() }
  note('flow', vp, scheme, `flow-*__${vp}-${scheme}.png`, issues, {})
}

// 连接状态：连接中 / 连不上（登录接口挂掉）、断线条（WS 被断）——会影响 fail mock 上所有页，最后串行跑
async function connStates(vp, scheme) {
  const fail = URLS.fail
  {
    await fetch(new URL('/mock/login-down?sec=40', fail))
    const { ctx } = await newCtx(vp, scheme, { mock: 'fail', session: false })
    const page = await ctx.newPage()
    await page.goto(new URL('#/chat', fail).href); await page.waitForTimeout(1500)
    for (const [n, w] of [['connecting', 0], ['conn-stuck', 11000]]) {
      await page.waitForTimeout(w)
      const file = `${n}__${vp}-${scheme}.png`; await page.screenshot({ path: path.join(out, file) }); shots++
      note(n, vp, scheme, file, await page.evaluate(audit, { desk: vp.startsWith('w'), sub: false, lang }), {})
    }
    await ctx.close(); await fetch(new URL('/mock/login-down?sec=0', fail))
  }
  {
    const { ctx } = await newCtx(vp, scheme, { mock: 'fail' })
    const page = await ctx.newPage()
    await page.goto(new URL('#/chat', fail).href); await page.locator('.composer').first().waitFor()
    await fetch(new URL('/mock/drop?sec=12', fail)); await page.waitForTimeout(3500)
    const file = `offline-bar__${vp}-${scheme}.png`; await page.screenshot({ path: path.join(out, file) }); shots++
    note('offline-bar', vp, scheme, file, await page.evaluate(audit, { desk: vp.startsWith('w'), sub: false, lang }), {})
    await ctx.close()
  }
}

async function combo(vp, scheme) {
  const groups = {}
  for (const p of PAGES.filter(([n]) => keep(n))) { const o = p[3] || {}; const k = o.session === false || o.native || o.disclosure ? `solo:${p[0]}` : o.mock || 'main'; (groups[k] ??= []).push(p) }
  for (const [k, list] of Object.entries(groups)) {
    const { ctx, base } = await newCtx(vp, scheme, list[0][3] || {})
    const errors = []
    try {
      const page = await ctx.newPage()
      page.on('pageerror', (e) => errors.push(e.message)); watchMissing(page)
      for (const p of list) await runPage(page, base, p, vp, scheme)
      if (errors.length) note(`pageerror-${k}`, vp, scheme, '', [{ level: 'error', rule: 'pageerror', msg: `运行时异常：${[...new Set(errors)].join(' | ').slice(0, 200)}`, at: '' }], {})
    } finally { await ctx.close() }
  }
  if (!flag('no-flows') && keep('flow')) await flows(vp, scheme)
}

try {
  const combos = SCHEMES.flatMap((s) => VPS.map(([v]) => [v, s]))
  const queue = [...combos]
  await Promise.all(Array.from({ length: Math.min(jobs, queue.length) }, async () => { for (let c; (c = queue.shift());) await combo(...c) }))
  if (keep('conn') || keep('offline')) for (const [v, s] of combos) await connStates(v, s)
} finally { await browser.close() }

fs.writeFileSync(path.join(out, 'report.json'), JSON.stringify(report, null, 1))
// report.md：按页面汇总，同一问题合并宽度 / 配色
const byPage = {}
for (const r of report) for (const x of r.issues) {
  const k = `${r.page}|${x.level}|${x.rule}|${x.msg.replace(/\d+(\.\d+)?/g, '#')}`
  ;(byPage[k] ??= { page: r.page, record: r.record, ...x, where: new Set(), sample: x.msg }).where.add(`${r.vp}-${r.scheme}`)
}
const rows = Object.values(byPage).sort((a, b) => a.page.localeCompare(b.page) || a.level.localeCompare(b.level))
fs.writeFileSync(path.join(out, 'report.md'), `# 全页面视觉走查 ${new Date().toISOString()}\n\n` + rows.map((x) => `- ${x.level === 'error' ? '❌' : x.level === 'warn' ? '⚠️' : 'ℹ️'} ${x.record ? '（只记录）' : ''}**${x.page}** [${x.rule}] ${x.sample}${x.at ? ` @ \`${x.at}\`` : ''}（${[...x.where].join(' ')}）`).join('\n') + '\n')
const errs = report.filter((r) => !r.record).flatMap((r) => r.issues.filter((x) => x.level === 'error'))
const warns = report.flatMap((r) => r.issues.filter((x) => x.level === 'warn'))
const recorded = report.filter((r) => r.record).flatMap((r) => r.issues.filter((x) => x.level === 'error'))
const byRule = (xs) => Object.entries(xs.reduce((m, x) => ((m[x.rule] = (m[x.rule] || 0) + 1), m), {})).map(([k, v]) => `${k} ${v}`).join('，') || '无'
const pages = new Set(report.map((r) => r.page).filter((p) => !p.startsWith('pageerror')))
console.log(`${errs.length ? 'FAIL' : 'PASS'}: ${pages.size} 个页面 / 状态，${shots} 张截图；错误 ${errs.length}（${byRule(errs)}）；警告 ${warns.length}（${byRule(warns)}）；只记录 ${recorded.length}；明细 ${path.join(out, 'report.md')}`)
if (check && errs.length) process.exit(1)
