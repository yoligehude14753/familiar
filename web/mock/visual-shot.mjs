// 视觉走查：公开站点（site/public：口令落地页 s.html、下载页）+ App 主要页面（连本机 mock），三种宽度 × 深浅两色各截一张，每张跑通用视觉断言。
// 用法：[SITE_DIR=<站点目录>] PW=/path/to/playwright-core node web/mock/visual-shot.mjs <输出目录> [--check] [--dark-only] [--only=site|app] [--grep=片段]
// 浏览器版本与 playwright-core 不配套时用 CHROME=<完整 Chromium 路径> 指定（daheng 上 headless shell 会崩，要用完整 Chromium）。
// 需要：已 npm run build，mock 起在 MOCK_URL（默认 http://127.0.0.1:18913/，MOCK_APPROVAL=1 不必开）；口令 MOCK_PASS 默认 muse。站点由脚本自己起静态服务，不连线上。
// 输出：<目录>/<页面>__<宽度>-<配色>.png 和 report.json；--check 时有「错误」级问题就退出码 1。
// 断言（每张图都跑，按页面里实际出现的元素）：
//   错误  横向溢出：页面能横向滚，或可见元素伸出视口（被可滚动 / 裁剪的父容器收着的不算）
//   错误  文字被硬截：overflow 隐藏、不换行、没有省略号，但内容比盒子宽
//   错误  按钮 / 标签文字折成两行；同一行操作按钮高度不一致
//   错误  对话框：正文、按钮区和标题左边不齐，或按钮区没靠右
//   错误  页面列（.page-inner / 站点 .wrap）里的分组卡、分组标题、说明左右边不齐
//   错误  站点：内容列没水平居中；卡片里的按钮没和卡片垂直居中
//   错误  口令（站点落地页、App 口令已生成 / 分享详情 / 算力卡）一行放不下；分段控件撑开的按钮文字没居中；设置行内容没从左边开始（被居中缩成一团）
//   错误  页头：返回键和标题不在同一水平中线
//   错误  文字对比度 < 3:1（≥ 3 且 < 4.5 记警告，只看正文字号）
//   警告  同一页设置行行首图标大小不一
// 交互（--grep=flow 只跑这段）：共享算力 生成 → 复制 → 对方打开落地页（复制 / 打开 App）→ 兑换（口令框回车）→ 开始用 → 停止分享，每步截 flow-*.png：
//   错误  复制 / 停止分享等操作后没有提示或提示伸出屏幕；回车不兑换；Esc 关不掉弹窗；Tab 跑出弹窗；Tab 到的元素看不出焦点
//   错误  桌面主按钮 / 弹窗危险操作没靠右；手机上点击区域小于 24px；链路走不下去
//   警告  桌面悬停没有样式变化
import { createRequire } from 'node:module'
import http from 'node:http'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const args = process.argv.slice(2)
const out = args.find((a) => !a.startsWith('--')) || 'web/screenshots/visual'
const flag = (k) => args.includes(`--${k}`)
const opt = (k) => args.find((a) => a.startsWith(`--${k}=`))?.slice(k.length + 3)
const check = flag('check'), only = opt('only'), grep = opt('grep')
const base = process.env.MOCK_URL || 'http://127.0.0.1:18913/'
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), '只能使用本机 mock')
const SITE = path.resolve(process.env.SITE_DIR || path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'site', 'public'))
fs.mkdirSync(out, { recursive: true })

const UA_PHONE = 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36'
const VPS = [['w1440', { viewport: { width: 1440, height: 900 } }], ['w1280', { viewport: { width: 1280, height: 800 } }],
  ['m390', { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2, userAgent: UA_PHONE }]]
const SCHEMES = flag('dark-only') ? ['dark'] : ['dark', 'light']
const CODE = 'FAMILIAR-AB12-CD34-EF56-GH78'
const SITE_PAGES = [['site-s', `/s#${CODE}`], ['site-s-en', `/s?lang=en#${CODE}`], ['site-s-nocode', '/s'], ['site-download', '/download'], ['site-download-en', '/download?lang=en']]
const APP_PAGES = [['chat', '#/chat', '.composer'], ['chat-side', '#/chat?s=ses_side1', '.thread .bubble'], ['feed', '#/feed'], ['goals', '#/goals'], ['artifacts', '#/artifacts'], ['ideas', '#/ideas'],
  ['search', '#/search'], ['diaries', '#/diaries'], ['browser', '#/browser'], ['memory', '#/memory'], ['trash', '#/trash'], ['archived', '#/archived'],
  ['settings', '#/settings', '.set-account'], ['set-permissions', '#/settings?p=permissions'], ['set-notifications', '#/settings?p=notifications'], ['set-appearance', '#/settings?p=appearance'],
  ['set-devices', '#/settings?p=devices'], ['set-connectors', '#/settings?p=connectors'], ['set-about', '#/settings?p=about'], ['set-data', '#/settings?p=data-controls'],
  ['set-applock', '#/settings?p=app-lock'], ['set-skills', '#/settings?p=skills', '.mem-row'], ['workflows', '#/workflows', '.wf-row'], ['workflow-run', '#/workflow_run?r=wr1', '.wf-step'], ['set-proactive', '#/settings?p=proactive'], ['set-bots', '#/settings?p=bots'], ['set-own-machine', '#/settings?p=own-machine'],
  // 共享算力：模型列表（含共享来源的各种标）、兑换口令、已加共享详情、分享管理、新建分享、分享详情、口令已生成
  ['models', '#/settings?p=model', '.mdl-row'], ['model-redeem', `#/settings?p=model&s=new&code=${CODE}`, '.shr-field'], ['model-share-detail', '#/settings?p=model&s=sh1', '.set-group'],
  ['model-share-dead', '#/settings?p=model&s=sh3', '.mdl-err'], ['model-edit', '#/settings?p=model&s=u1', '.set-group'],
  ['share', '#/settings?p=share', '.dev-row'], ['share-new', '#/settings?p=share&s=new', '.shr-seg'], ['share-detail', '#/settings?p=share&s=shr_q', '.shr-stats'],
  ['share-result', '#/settings?p=share&s=shr_q&fresh=1', '.shr-bigcode']]
const keep = (name) => !grep || name.includes(grep)

// ---------- 页面里跑的断言 ----------
function audit({ site }) {
  const vw = innerWidth, issues = []
  const bad = (rule, msg, el) => issues.push({ level: 'error', rule, msg, at: el ? sel(el) : '' })
  const warn = (rule, msg, el) => issues.push({ level: 'warn', rule, msg, at: el ? sel(el) : '' })
  function sel(el) {
    const p = []
    for (let e = el; e && e.nodeType === 1 && p.length < 4; e = e.parentElement) p.unshift(e.tagName.toLowerCase() + (e.id ? `#${e.id}` : '') + [...e.classList].slice(0, 2).map((c) => `.${c}`).join(''))
    return p.join(' > ') + (el.textContent ? ` 「${el.textContent.trim().slice(0, 24)}」` : '')
  }
  const R = (e) => e.getBoundingClientRect()
  const cs = (e) => getComputedStyle(e)
  // 1px 的读屏专用文字（.sr-only）不算
  const shown = (e) => { const r = R(e), s = cs(e); return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && Number(s.opacity) > 0.05 }
  const near = (a, b, d = 1.5) => Math.abs(a - b) <= d
  const innerLeft = (e) => { const s = cs(e); return R(e).left + parseFloat(s.borderLeftWidth) + parseFloat(s.paddingLeft) }
  const all = [...document.querySelectorAll('body *')].filter((e) => !['SCRIPT', 'STYLE', 'BR', 'OPTION'].includes(e.tagName) && !e.closest('svg *') && shown(e))
  const clipped = (e) => { // 被可滚动 / 裁剪的祖先收着（横向列表、滚动区）：算那个祖先
    for (let a = e.parentElement; a && a !== document.body; a = a.parentElement) { const o = cs(a).overflowX; if (o !== 'visible') return true }
    return false
  }
  // 横向溢出
  const se = document.scrollingElement
  if (se.scrollWidth > vw + 1) bad('overflow-x', `页面可以横向滚动：内容宽 ${se.scrollWidth}，视口 ${vw}`)
  for (const e of all) {
    const r = R(e)
    if (cs(e).position === 'fixed' && r.width >= vw) continue
    if ((r.right > vw + 1 || r.left < -1) && !clipped(e) && !e.closest('[aria-hidden="true"]')) { bad('overflow-x', `元素伸出视口：${Math.round(r.left)}–${Math.round(r.right)} / ${vw}`, e); break }
  }
  // 文字硬截（没省略号）、按钮文字折行
  for (const e of all) {
    const s = cs(e)
    if (!e.childNodes.length || ![...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())) continue
    if ((s.overflowX === 'hidden' || s.overflowX === 'clip') && s.whiteSpace === 'nowrap' && s.textOverflow !== 'ellipsis' && e.scrollWidth > e.clientWidth + 1)
      bad('text-cut', `文字被截掉且没有省略号：内容 ${e.scrollWidth} > 盒子 ${e.clientWidth}`, e)
    if (e.matches('button, .btn, .chip, a.btn') && !e.closest('.bubble, .md, .composer')) {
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
  for (const row of document.querySelectorAll('.row, .acts, .shr-actions, .mdl-actions, .dev-actions')) {
    const bs = [...row.children].filter((x) => x.matches('.btn, button.btn') && shown(x))
    if (bs.length < 2) continue
    const hs = bs.map((b) => Math.round(R(b).height))
    const tops = bs.map((b) => Math.round(R(b).top))
    if (new Set(tops).size === 1 && Math.max(...hs) - Math.min(...hs) > 1) bad('btn-height', `同一行按钮高度不一：${hs.join(' / ')}`, row)
  }
  // 对话框：正文 / 按钮区和标题左边对齐，按钮区靠右
  for (const d of document.querySelectorAll('.dialog')) {
    const h = d.querySelector('.dialog-head h2'); if (!h) continue
    const hl = R(h).left
    for (const c of d.children) {
      if (c.matches('.dialog-head') || !shown(c)) continue
      const kids = c.matches('.row') ? [...c.children].filter(shown) : [c]
      const left = c.matches('.row') ? Math.min(...kids.map((k) => R(k).left)) : innerLeft(c)
      if (!c.matches('.row') && !near(left, hl, 2)) bad('dialog-align', `对话框内容和标题左边差 ${Math.round(left - hl)}px`, c)
      if (c.matches('.row') && kids.length && cs(c).justifyContent.includes('end')) {
        const right = Math.max(...kids.map((k) => R(k).right)), hr = R(d.querySelector('.dialog-head')).right
        if (!near(right, hr, 2)) bad('dialog-align', `对话框按钮区右边和标题栏差 ${Math.round(hr - right)}px`, c)
      }
    }
  }
  // 页面列：分组卡、分组标题、说明左右边对齐（列里只有一条基准：第一张分组卡 / 站点卡片）
  const cols = site ? [document.querySelector('.wrap')] : [...document.querySelectorAll('.page-inner')]
  for (const col of cols.filter(Boolean)) {
    const cards = [...col.querySelectorAll(site ? '.card' : ':scope > .set-group, :scope > .list-rows, :scope > .card')].filter(shown)
    if (!cards.length) continue
    const ref = R(cards[0])
    for (const c of cards) { const r = R(c); if (!near(r.left, ref.left) || !near(r.right, ref.right)) { bad('col-align', `卡片左右边没对齐：${Math.round(r.left)}–${Math.round(r.right)}，基准 ${Math.round(ref.left)}–${Math.round(ref.right)}`, c); break } }
    for (const t of [...col.querySelectorAll(site ? 'h1, h2, .lead, .muted, .foot, .st' : ':scope > h2, :scope > .mdl-hint, :scope > .cn-head')].filter(shown)) {
      if (!near(R(t).left, ref.left, 2)) { bad('col-align', `标题 / 说明左边和卡片差 ${Math.round(R(t).left - ref.left)}px`, t); break }
    }
  }
  if (site) {
    const w = R(document.querySelector('.wrap'))
    if (vw > 700 && !near((w.left + w.right) / 2, vw / 2, 1)) bad('center', `内容列没有水平居中：中线 ${Math.round((w.left + w.right) / 2)}，视口中线 ${vw / 2}`)
    for (const c of document.querySelectorAll('.card.row, .card .row')) {
      const b = [...c.children].find((x) => x.matches('.btn')); if (!b || !shown(b)) continue
      const g = [...c.children].find((x) => x.matches('.grow'))
      const box = g ? R(g) : R(c), br = R(b)
      if (!near((box.top + box.bottom) / 2, (br.top + br.bottom) / 2, 2)) bad('v-center', '卡片按钮没和内容垂直居中', b)
    }
  }
  // 口令一行放下（站点落地页、App 里口令已生成 / 分享详情 / 算力卡）
  for (const code of document.querySelectorAll('#code, .shr-bigcode')) {
    if (!shown(code) || !/^FAMILIAR-\w{4}-\w{4}-\w{4}-\w{4}$/.test(code.textContent.trim())) continue
    const lh = parseFloat(cs(code).lineHeight) || parseFloat(cs(code).fontSize) * 1.3
    if (R(code).height > lh * 1.5) bad('code-wrap', '口令折成了两行', code)
  }
  // 分段控件：撑开的按钮里文字居中
  for (const b of document.querySelectorAll('.seg > button')) {
    if (!shown(b)) continue
    const range = document.createRange(); range.selectNodeContents(b)
    const t = range.getBoundingClientRect(), r = R(b)
    if (t.width && r.width - t.width > 24 && !near((t.left + t.right) / 2, (r.left + r.right) / 2, 3)) bad('seg-center', `分段按钮文字没居中：偏 ${Math.round((t.left + t.right - r.left - r.right) / 2)}px`, b)
  }
  // 设置行：内容从行的内容起点开始（不该被居中缩成一团）
  for (const row of document.querySelectorAll('.set-group > .set-row')) {
    if (!shown(row) || cs(row).display !== 'flex') continue
    const kids = [...row.children].filter(shown)
    if (!kids.length) continue
    const left = Math.min(...kids.map((k) => R(k).left)), start = innerLeft(row)
    if (left - start > 4) bad('row-start', `设置行内容没有从左边开始：缩进 ${Math.round(left - start)}px`, row)
  }
  // 设置行：字不贴卡片 / 行的上下边（统计数字、三行的接收方行）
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
  for (const row of document.querySelectorAll('.set-group > .set-row, .set-group > .shr-stats')) {
    if (!shown(row)) continue
    const t = textBox(row), r = R(row); if (!t) continue
    if (r.bottom - t.bottom < 5 || t.top - r.top < 5) bad('edge', `文字贴着行的${r.bottom - t.bottom < 5 ? '下' : '上'}边：只差 ${Math.round(Math.min(r.bottom - t.bottom, t.top - r.top))}px`, row)
  }
  // 标签 / 按钮被裁剪的父容器切掉一截
  for (const e of document.querySelectorAll('.chip, .btn, .link-btn')) {
    if (!shown(e)) continue
    const r = R(e)
    for (let a = e.parentElement; a && a !== document.body; a = a.parentElement) {
      const o = cs(a).overflowX; if (o === 'visible') continue
      if (o === 'auto' || o === 'scroll') break
      const ar = R(a); if (r.right > ar.right + 1 || r.left < ar.left - 1) { bad('clipped', '标签 / 按钮被父容器截掉了', e); break }
      break
    }
  }
  // 输入框里的字放不下
  for (const i of document.querySelectorAll('input:not([type=checkbox]):not([type=radio]), textarea')) {
    if (shown(i) && i.value && i.scrollWidth > i.clientWidth + 2 && R(i).width < 260) bad('input-cut', `输入框太窄，内容被截：「${i.value.slice(0, 16)}」`, i)
  }
  // 算力卡下的按钮和卡片右边对齐
  for (const a of document.querySelectorAll('.shr-img + .shr-actions')) {
    const c = R(a.previousElementSibling), bs = [...a.children].filter(shown); if (!bs.length) continue
    if (!near(Math.max(...bs.map((b) => R(b).right)), c.right, 2)) bad('col-align', '算力卡下面的按钮和卡片右边没对齐', a)
  }
  // 页头标题在第一张卡里又写一遍
  const h1 = document.querySelector('.page-inner > .cn-head h1'), first = document.querySelector('.page-inner > .set-group .t-body')
  if (h1 && first && shown(first) && first.childNodes[0]?.nodeType === 3 && first.childNodes[0].textContent.trim() === h1.textContent.trim()) warn('dup-title', `页头「${h1.textContent.trim()}」在第一张卡里重复`, first)
  // 二级页页头统一用 cn-head（圆形返回 + 居中标题；桌面居左、分栏第一层不画返回）：旧的 archived-head / 大标题配裸返回键不再出现
  for (const h of document.querySelectorAll('.archived-head')) bad('head-style', '页头还是旧样式（archived-head），和设置页不一致', h)
  for (const b of document.querySelectorAll('.page-inner .icon-btn[aria-label="返回"], .page-inner .icon-btn[aria-label="Back"]')) {
    const head = b.parentElement; if (head && head.querySelector(':scope > h1.t-page-title, :scope > .grow > h1.t-page-title')) bad('head-style', '页头还是旧样式（大标题配裸返回键）', head)
  }
  // 页头：返回键与标题同一水平中线
  for (const h of document.querySelectorAll('.cn-head')) {
    const b = h.querySelector('.set-back'), t = h.querySelector('h1')
    if (!b || !t || !shown(b) || !shown(t)) continue
    const bc = (R(b).top + R(b).bottom) / 2, tc = (R(t).top + R(t).bottom) / 2
    if (!near(bc, tc, 2)) bad('v-center', `返回键和标题中线差 ${Math.round(tc - bc)}px`, h)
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
  for (const e of all) {
    if (![...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim().length > 1)) continue
    if (e.closest('[disabled], [aria-disabled="true"], .skel, .bubble, .md, .md-body, img, canvas, video, .pcard, .feed-media') || e.matches('input, textarea, select')) continue
    const s = cs(e), fg = rgb(s.color), bg = bgOf(e)
    if (!fg || !bg || fg.a === 0) continue
    const f = mix({ ...fg, a: fg.a * Number(s.opacity) }, bg)
    const [l1, l2] = [lum(f), lum(bg)].sort((a, b) => b - a), ratio = (l1 + 0.05) / (l2 + 0.05)
    const px = parseFloat(s.fontSize), large = px >= 24 || (px >= 18.66 && Number(s.fontWeight) >= 600)
    if (ratio < 3) { bad('contrast', `对比度 ${ratio.toFixed(2)}:1（${s.color} on rgb(${bg.r | 0},${bg.g | 0},${bg.b | 0})，${px}px）`, e); continue }
    if (ratio < 4.5 && !large) warn('contrast', `对比度 ${ratio.toFixed(2)}:1 低于 4.5（${s.color} on rgb(${bg.r | 0},${bg.g | 0},${bg.b | 0})，${px}px）`, e)
  }
  // 站点：不显示的分支不留在 DOM 里，读屏和文字抓取会读到（SV8）
  if (site) for (const e of document.querySelectorAll('.hide')) if (e.textContent.trim()) bad('hidden-text', `看不见的「${e.textContent.trim().slice(0, 16)}」还在页面里`, e)
  // 连接横条在顶栏之上，不夹在顶栏和页头之间（SV9）
  const cb = document.querySelector('.connbar'), tb = document.querySelector('.topbar')
  if (cb && tb && R(cb).top > R(tb).top) bad('banner-flow', '连接横条夹在顶栏下面', cb)
  // 设置行行首图标大小一致
  const lead = [...document.querySelectorAll('.set-row > svg:first-child, .set-row > .icon:first-child')].filter(shown).map((s) => Math.round(R(s).width))
  if (new Set(lead).size > 1) warn('icon-size', `设置行行首图标大小不一：${[...new Set(lead)].join(' / ')}px`)
  const seen = new Set()
  return issues.filter((x) => { const k = x.rule + x.msg + x.at; if (seen.has(k)) return false; seen.add(k); return true })
}

// ---------- 站点静态服务（同 Cloudflare Pages：/s → s.html，/download → download.html）----------
const MIME = { '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript', '.png': 'image/png', '.json': 'application/json' }
const site = http.createServer((req, res) => {
  let p = decodeURIComponent(new URL(req.url, 'http://x').pathname)
  if (p === '/' || p === '') p = '/download'
  let f = path.join(SITE, path.normalize(p))
  if (!f.startsWith(SITE)) { res.writeHead(403); return res.end() }
  if (!path.extname(f) && fs.existsSync(f + '.html')) f += '.html'
  fs.readFile(f, (err, buf) => { if (err) { res.writeHead(404); return res.end('404') } res.writeHead(200, { 'content-type': MIME[path.extname(f)] || 'application/octet-stream' }); res.end(buf) })
})
await new Promise((r) => site.listen(0, '127.0.0.1', r))
const siteBase = `http://127.0.0.1:${site.address().port}`

const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
const report = []
let shots = 0
async function record(page, name, vp, scheme, opts) {
  await page.waitForTimeout(500)
  const file = `${name}__${vp}-${scheme}.png`
  await page.screenshot({ path: path.join(out, file), fullPage: !!opts.site })
  shots++
  const issues = await page.evaluate(audit, { site: !!opts.site })
  report.push({ page: name, vp, scheme, file, issues })
  const n = issues.filter((x) => x.level === 'error').length
  if (n) console.log(`✗ ${file}\n${issues.filter((x) => x.level === 'error').map((x) => `    [${x.rule}] ${x.msg}${x.at ? `  @ ${x.at}` : ''}`).join('\n')}`)
}
// ---------- 交互：共享算力整条链路 生成 → 复制 → 对方打开链接 → 兑换 → 使用 → 停止分享 ----------
// 每步截图 + 断言：操作后有提示、回车 / Esc 行为、弹窗焦点圈在里面、悬停 / 焦点态有变化、触屏点击区域够大、主按钮位置（桌面靠右 / 手机在下半屏）
async function shareFlow(ctx, page, vp, scheme) {
  const desk = vp.startsWith('w')
  const issues = []
  const bad = (rule, msg) => issues.push({ level: 'error', rule, msg, at: '' })
  const warn = (rule, msg) => issues.push({ level: 'warn', rule, msg, at: '' })
  const snap = async (n, p = page) => { await p.waitForTimeout(250); await p.screenshot({ path: path.join(out, `flow-${n}__${vp}-${scheme}.png`) }); shots++ }
  const toastSeen = async (p, sel, re, what) => {
    try { await p.locator(sel, { hasText: re }).first().waitFor({ timeout: 3000 }) } catch { return bad('feedback', `${what}后没有提示`) }
    const r = await p.locator(sel, { hasText: re }).first().boundingBox(), vw = p.viewportSize().width
    if (r && (r.x < 0 || r.x + r.width > vw + 1)) bad('feedback', `${what}的提示伸出了屏幕`)
  }
  // 悬停 / 键盘焦点：样式要变
  const styleOf = (l) => l.evaluate((e) => { const s = getComputedStyle(e); return [s.backgroundColor, s.color, s.boxShadow, s.outlineStyle + s.outlineWidth, s.opacity, s.transform, s.textDecorationLine].join('|') })
  const hoverChanges = async (l, what) => {
    if (!desk) return
    await page.mouse.move(0, 0); const a = await styleOf(l); await l.hover(); await page.waitForTimeout(250)
    if (a === await styleOf(l)) warn('hover', `${what}悬停没有变化`)
  }
  const focusRing = async (p, what) => {
    const f = await p.evaluate(() => { const e = document.activeElement; if (!e || e === document.body) return null; const s = getComputedStyle(e); return { ring: (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0) || s.boxShadow !== 'none', text: (e.textContent || e.getAttribute('aria-label') || e.tagName).trim().slice(0, 20) } })
    if (f && !f.ring) bad('focus', `${what}：Tab 到「${f.text}」时看不出焦点`)
  }
  const targets = async (p, scope, what) => {
    if (desk) return
    const small = await p.evaluate((scope) => [...document.querySelectorAll(`${scope} button, ${scope} a[href], ${scope} [role=button], ${scope} input[type=checkbox]`)].filter((e) => {
      const r = e.getBoundingClientRect(); if (!r.width || !r.height || r.bottom < 0 || r.top > innerHeight) return false
      if (e.tagName === 'A' && getComputedStyle(e).display === 'inline' && e.parentElement.textContent.trim().length > e.textContent.trim().length + 4) return false // 正文里的行内链接
      return Math.min(r.width, r.height) < 24
    }).map((e) => (e.textContent || e.getAttribute('aria-label') || '').trim().slice(0, 12)), scope)
    if (small.length) bad('tap-size', `${what}：触屏点击区域小于 24px：${small.join('、')}`)
  }
  const primaryPlace = async (l, what) => {
    const r = await l.boundingBox(), v = page.viewportSize(); if (!r) return
    const col = await page.locator('.page-inner').first().boundingBox()
    if (desk && col && col.x + col.width - (r.x + r.width) > 24) bad('btn-place', `${what}：桌面主按钮没有靠右`)
  }
  try {
    // 0 设置根页点「模型」能进去（Mac 冒烟里点了只高亮不进）
    await page.goto(new URL('#/settings', base).href); await page.locator('.set-account').waitFor()
    await page.locator('.set-nav-row, .page-inner button.set-row', { hasText: /^模型$|^Models?$/ }).first().click() // 桌面分栏点左边分类，手机点根页列表
    try { await page.locator('.mdl-row').first().waitFor({ timeout: 5000 }) } catch { bad('flow', '设置里点「模型」没有进入模型页') }
    // 1 生成
    await page.goto(new URL('#/settings?p=share&s=new', base).href); await page.locator('.shr-seg').waitFor()
    await page.waitForTimeout(500); if (await page.locator('.dialog').count()) await page.keyboard.press('Escape')
    const pw = page.locator('.shr-pw')
    await pw.nth(0).fill('共享UI测试 B→A 第二份'); await pw.nth(1).fill('Yoli 和朋友们')
    await record(page, 'flow-0-filled', vp, scheme, {})
    const gen = page.locator('.mdl-actions .btn.primary').first()
    await primaryPlace(gen, '新建分享'); await hoverChanges(gen, '「生成口令」'); await targets(page, '.page-inner', '新建分享')
    await gen.click(); await page.locator('.shr-bigcode').first().waitFor({ timeout: 8000 })
    await snap('1-generated')
    // 2 复制
    const code = (await page.locator('.shr-bigcode').first().textContent()).trim()
    await page.locator('.shr-actions .btn.primary').first().click()
    await toastSeen(page, '.toast-pane .toast', /已复制|copied/i, '复制口令'); await snap('2-copied')
    // 3 对方打开链接：复制、打开 App（没装 → 1.5 秒后说明）、Tab 一圈焦点可见
    const sp = await ctx.newPage()
    await sp.goto(`${siteBase}/s#${code}`); await sp.waitForLoadState('networkidle')
    if ((await sp.locator('#code').textContent()).trim() !== code) bad('flow', '落地页没认出链接里的口令')
    await sp.locator('#copyBtn').click(); await toastSeen(sp, '.toast.on', /已复制|Copied/, '落地页复制'); await snap('3-landing-copied', sp)
    await sp.mouse.click(5, 5) // Tab / 悬停放在点「打开」之前：headless 拉 familiar:// 后浏览器自己的外部程序提示会吞掉键盘
    for (let i = 0; i < 8; i++) { await sp.keyboard.press('Tab'); await focusRing(sp, '落地页') }
    if (desk) for (const id of ['#copyBtn', '#openBtn']) { await sp.mouse.move(0, 0); const a = await styleOf(sp.locator(id)); await sp.locator(id).hover(); await sp.waitForTimeout(200); if (a === await styleOf(sp.locator(id))) warn('hover', `落地页 ${id} 悬停没有变化`) }
    await targets(sp, 'body', '落地页')
    await sp.waitForTimeout(2000)
    await sp.locator('#openBtn').click(); await sp.waitForTimeout(1800)
    await toastSeen(sp, '.toast.on', /没有跳转|did not open/, '没装 App 时点「打开」'); await snap('4-landing-open-stay', sp)
    await sp.close()
    // 4 兑换：口令框里回车就兑换
    await page.goto(new URL(`#/settings?p=model&s=new&code=${code}`, base).href); await page.locator('.shr-field input').waitFor()
    await targets(page, '.page-inner', '兑换页')
    await page.locator('.shr-field input').first().focus(); await page.keyboard.press('Enter')
    try { await page.locator('.mdl-actions .btn.primary', { hasText: /开始用|Start/ }).waitFor({ timeout: 5000 }) } catch { bad('enter', '兑换页口令框里按回车没有兑换') }
    await snap('5-redeemed')
    // 5 使用：开始用 → 进聊天
    const start = page.locator('.mdl-actions .btn.primary', { hasText: /开始用|Start/ })
    if (await start.count()) { await primaryPlace(start, '兑换成功'); await start.click(); await page.waitForTimeout(600); if (!page.url().includes('#/chat')) bad('flow', '「开始用」没有进聊天') }
    await snap('6-use')
    // 6 停止分享：Esc 关弹窗、Tab 不跑出弹窗、确认后有提示
    const id = await page.evaluate(() => Object.keys(JSON.parse(localStorage.getItem('pam.share.codes') || '{}')).find((k) => k !== 'shr_q'))
    await page.goto(new URL(`#/settings?p=share&s=${id}`, base).href); await page.locator('.mdl-remove').waitFor()
    await page.locator('.mdl-remove').click(); await page.locator('.dialog').waitFor()
    await page.keyboard.press('Escape'); await page.waitForTimeout(300)
    if (await page.locator('.dialog').count()) bad('esc', '停止分享弹窗按 Esc 没关')
    await page.locator('.mdl-remove').click(); await page.locator('.dialog').waitFor()
    for (let i = 0; i < 4; i++) { await page.keyboard.press('Tab'); if (!await page.evaluate(() => !!document.activeElement?.closest('.dialog'))) { bad('focus', '弹窗里按 Tab 焦点跑到了弹窗外'); break } await focusRing(page, '停止分享弹窗') }
    const danger = page.locator('.dialog .btn.danger')
    await page.waitForTimeout(400) // 等弹窗进场动画走完再量
    const [dr, hr] = [await danger.boundingBox(), await page.locator('.dialog .dialog-head').boundingBox()]
    if (dr && hr && hr.x + hr.width - (dr.x + dr.width) > 2) bad('btn-place', '弹窗危险操作没靠右')
    await snap('7-revoke-ask')
    await danger.click(); await toastSeen(page, '.toast-pane .toast', /已停止|stopped/i, '停止分享')
    // 停止后同一位置换成「删除这份分享」（也是 .mdl-remove），按文字区分
    if (await page.locator('.mdl-remove', { hasText: /^(停止分享|Stop sharing)$/ }).count()) bad('flow', '停止分享后仍显示「停止分享」')
    if (!await page.locator('.mdl-remove', { hasText: /删除这份分享|Delete this share/ }).count()) bad('flow', '停止分享后没有「删除这份分享」')
    await snap('8-revoked')
  } catch (e) { bad('flow', `走不下去：${e.message.split('\n')[0]}`); await snap('fail').catch(() => {}) }
  report.push({ page: 'flow', vp, scheme, file: `flow-*__${vp}-${scheme}.png`, issues })
  const n = issues.filter((x) => x.level === 'error')
  if (n.length) console.log(`✗ flow ${vp}-${scheme}\n${n.map((x) => `    [${x.rule}] ${x.msg}`).join('\n')}`)
}

try {
  for (const scheme of SCHEMES) for (const [vp, o] of VPS) {
    if (only !== 'app') {
      const ctx = await browser.newContext({ ...o, colorScheme: scheme })
      const page = await ctx.newPage()
      for (const [name, u] of SITE_PAGES.filter(([n]) => keep(n))) { await page.goto(siteBase + u); await page.waitForLoadState('networkidle'); await record(page, name, vp, scheme, { site: true }) }
      await ctx.close()
    }
    if (only === 'site') continue
    const ctx = await browser.newContext({ ...o, colorScheme: scheme, permissions: ['clipboard-write'] }) // 不给读：App 启动会读剪贴板认口令，读到上一轮复制的就会弹框
    try {
      const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
      assert.equal(login.status(), 200, 'mock 登录失败')
      const session = { ...await login.json(), base: base.replace(/\/$/, ''), node_id: 'visual-qa', saved_at: Date.now() }
      await ctx.addInitScript(({ session, scheme, code, confirm }) => {
        if (sessionStorage.getItem('vqa')) return
        sessionStorage.setItem('vqa', '1')
        localStorage.setItem('pam.theme', scheme); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.session', JSON.stringify(session))
        localStorage.setItem('pam.share.codes', JSON.stringify({ shr_q: code }))
        if (confirm) localStorage.setItem('pam.share.pending', code) // 第一次进聊天页弹「接受算力分享」
      }, { session, scheme, code: CODE, confirm: keep('share-confirm') })
      const page = await ctx.newPage()
      const errors = []
      page.on('pageerror', (e) => errors.push(e.message))
      const open = async (h, wait) => { await page.goto(new URL(h, base).href); if (wait) await page.locator(wait).first().waitFor({ timeout: 10000 }); else await page.waitForTimeout(700) }
      if (keep('share-confirm')) {
        await open('#/chat', '.dialog'); await record(page, 'share-confirm', vp, scheme, {})
        await page.keyboard.press('Escape')
      }
      for (const [name, h, wait] of APP_PAGES.filter(([n]) => keep(n))) { await open(h, wait); await record(page, name, vp, scheme, {}) }
      if (keep('memory-split')) { // 从设置左栏点「记忆」：桌面套设置分栏，页头和其他设置页一致
        await open('#/settings', '.set-account')
        await page.locator('.set-nav-row, .page-inner button.set-row', { hasText: /^记忆$|^Memory$/ }).first().click()
        await page.locator('.mem').first().waitFor({ timeout: 10000 })
        await record(page, 'memory-split', vp, scheme, {})
      }
      if (keep('conn-local')) { // 云端连不上、落到本机核：旁聊页的横条位置和文案（浏览器里不该说「Mac」）
        await open('#/chat?s=ses_side1', '.thread .bubble')
        await ctx.request.get(new URL('/mock/role?role=local', base).href)
        await page.locator('.connbar.local').waitFor({ timeout: 20000 }) // 断线后按退避重连，读到 core.status 的 local 才出横条
        const txt = await page.locator('.connbar.local').innerText()
        await record(page, 'conn-local', vp, scheme, {})
        if (/Mac/.test(txt)) { report.at(-1).issues.push({ level: 'error', rule: 'banner-text', msg: `浏览器里横条写「${txt}」`, at: '.connbar' }); console.log(`✗ conn-local ${vp}-${scheme}\n    [banner-text] ${txt}`) }
        await ctx.request.get(new URL('/mock/role?role=primary', base).href)
      }
      if (keep('model-redeem-ok')) {
        await open(`#/settings?p=model&s=new&code=${CODE}`, '.shr-field')
        await page.locator('.mdl-actions .btn.primary', { hasText: /兑换|Redeem/ }).first().click()
        await page.locator('.mdl-actions .btn.primary', { hasText: /开始用|Start/ }).waitFor()
        await record(page, 'model-redeem-ok', vp, scheme, {})
      }
      if (keep('share-revoke')) {
        await open('#/settings?p=share&s=shr_q', '.shr-stats')
        await page.locator('.mdl-remove').click(); await page.locator('.dialog').waitFor()
        await record(page, 'share-revoke', vp, scheme, {})
      }
      if (keep('flow')) await shareFlow(ctx, page, vp, scheme)
      assert.deepEqual(errors, [], `页面出现运行时异常（${vp} ${scheme}）`)
    } finally { await ctx.close() }
  }
} finally { await browser.close(); site.close() }

fs.writeFileSync(path.join(out, 'report.json'), JSON.stringify(report, null, 1))
const errs = report.flatMap((r) => r.issues.filter((x) => x.level === 'error').map((x) => ({ ...x, file: r.file })))
const warns = report.flatMap((r) => r.issues.filter((x) => x.level === 'warn'))
const byRule = (xs) => Object.entries(xs.reduce((m, x) => ((m[x.rule] = (m[x.rule] || 0) + 1), m), {})).map(([k, v]) => `${k} ${v}`).join('，') || '无'
console.log(`${errs.length ? 'FAIL' : 'PASS'}: ${shots} 张截图；错误 ${errs.length}（${byRule(errs)}）；警告 ${warns.length}（${byRule(warns)}）；明细 ${path.join(out, 'report.json')}`)
if (check && errs.length) process.exit(1)
