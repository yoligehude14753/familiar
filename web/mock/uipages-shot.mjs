// 干什么：记忆页、日记页改版的自查截图：桌面 1440 宽和手机 390 宽、深色和浅色、长文本、空状态、英文版、旧 Core 的兜底显示；整页截（视口拉到内容那么高）。
//         文件名 <memory|diary>-<场景>-<desktop|phone>-<light|dark>.png。
// 怎么跑（web/ 下，已 build:zh 和 build:en）：PW=<playwright-core 目录> CHROME=<浏览器> node mock/uipages-shot.mjs <输出目录> [--page=memory|diary] [--grep=片段]
// 需要：web/node_modules、playwright-core。自己起 mock（端口 UP_PORT 起连续 6 个，默认 18961–18966，被占用直接退出），只连本机，不连线上 Core；退出时把自己起的 mock 停掉。
// 退出码：没拍出来的张数。
import { createRequire } from 'node:module'
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const args = process.argv.slice(2)
const out = args.find((a) => !a.startsWith('--')) || 'screenshots/ui-pages'
const opt = (k) => args.find((a) => a.startsWith(`--${k}=`))?.slice(k.length + 3)
const only = opt('page'), grep = opt('grep')
const P = Number(process.env.UP_PORT || 18961)
const HERE = path.dirname(fileURLToPath(import.meta.url))
fs.mkdirSync(out, { recursive: true })

// zh 默认假数据；en 英文版；empty 什么都没有；long 句子和名字都很长；old 旧 Core（画像只有按句、日记没有短摘要）；text 画像只有整段
const MOCKS = { zh: {}, en: { MOCK_LANG: 'en' }, empty: { MOCK_EMPTY: '1' }, long: { MOCK_LONG: '1' }, old: { MOCK_PORTRAIT: 'sentences', MOCK_DIARY: 'old' }, enlong: { MOCK_LANG: 'en', MOCK_LONG: '1' } }
const URLS = {}, procs = []
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
process.on('exit', () => procs.forEach((p) => p.kill()))
const names = Object.keys(MOCKS)
for (const [i, name] of names.entries()) {
  URLS[name] = `http://127.0.0.1:${P + i}`
  if (await fetch(URLS[name] + '/v1/health').then(() => true, () => false)) { console.error(`端口 ${P + i} 已被占用，换 UP_PORT=`); process.exit(99) }
}
for (const [i, name] of names.entries()) {
  const p = spawn(process.execPath, [path.join(HERE, 'server.mjs')], { env: { ...process.env, ...MOCKS[name], PORT: String(P + i) }, stdio: 'ignore' })
  p.on('exit', (code) => { if (code) { console.error(`mock ${name} 退出了（${code}）`); process.exit(99) } })
  procs.push(p)
}
for (const u of Object.values(URLS)) { let up = false; for (let i = 0; i < 60 && !up; i++) { try { up = (await fetch(u + '/v1/health')).ok } catch { await sleep(200) } } if (!up) { console.error('mock 没起来', u); process.exit(99) } }

const UA_PHONE = 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36'
const VPS = { desktop: { viewport: { width: 1440, height: 900 } }, phone: { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2, userAgent: UA_PHONE } }

async function open(browser, mock, vp, scheme, hash) {
  const base = URLS[mock]
  const ctx = await browser.newContext({ ...VPS[vp], colorScheme: scheme, reducedMotion: 'reduce' })
  const r = await fetch(base + '/v1/auth/login', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ passphrase: process.env.MOCK_PASS ?? 'muse' }) })
  const session = { ...await r.json(), base, node_id: `uipages-${vp}`, saved_at: Date.now() }
  await ctx.addInitScript(({ session, scheme }) => {
    localStorage.setItem('pam.theme', scheme); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.naming_asked', '1')
    localStorage.setItem('pam.session', JSON.stringify(session))
  }, { session, scheme })
  const page = await ctx.newPage()
  await page.goto(base + '/' + hash)
  return { ctx, page }
}
/** 视口拉到内容那么高再截：页面在 .page 里滚，fullPage 截不到下面 */
async function shot(page, vp, file) {
  await page.waitForTimeout(500)
  const h = await page.evaluate(() => Math.max(...[...document.querySelectorAll('.page, .dpane, .dlayer, body')].map((el) => el.scrollHeight)))
  const { width, height } = VPS[vp].viewport
  await page.setViewportSize({ width, height: Math.min(Math.max(h + 8, height), 6000) })
  await page.waitForTimeout(350)
  await page.screenshot({ path: path.join(out, file) })
}
const has = (page, text, ms = 15000) => page.getByText(text, { exact: false }).first().waitFor({ timeout: ms })

// [名字, 页面, mock, 视口, 深浅, hash, 页面出来后做什么]
const MEM = '#/memory', DIA = '#/diaries'
const SHOTS = [
  ['memory-desktop-light', 'memory', 'zh', 'desktop', 'light', MEM, (p) => has(p, '长期记忆')],
  ['memory-desktop-dark', 'memory', 'zh', 'desktop', 'dark', MEM, (p) => has(p, '长期记忆')],
  ['memory-phone-light', 'memory', 'zh', 'phone', 'light', MEM, (p) => has(p, '长期记忆')],
  ['memory-phone-dark', 'memory', 'zh', 'phone', 'dark', MEM, (p) => has(p, '长期记忆')],
  ['memory-evidence-desktop-light', 'memory', 'zh', 'desktop', 'light', MEM, async (p) => { await has(p, '长期记忆'); await p.getByRole('button', { name: '查看依据' }).first().click(); await p.waitForTimeout(600) }],
  ['memory-evidence-phone-dark', 'memory', 'zh', 'phone', 'dark', MEM, async (p) => { await has(p, '长期记忆'); await p.getByRole('button', { name: '查看依据' }).first().click(); await p.waitForTimeout(600) }],
  ['memory-search-desktop-light', 'memory', 'zh', 'desktop', 'light', MEM + '?q=' + encodeURIComponent('跑'), (p) => has(p, '长期记忆')],
  ['memory-long-desktop-dark', 'memory', 'long', 'desktop', 'dark', MEM, (p) => has(p, '长期记忆')],
  ['memory-long-phone-light', 'memory', 'long', 'phone', 'light', MEM, (p) => has(p, '长期记忆')],
  ['memory-long-open-phone-light', 'memory', 'long', 'phone', 'light', MEM, async (p) => { await has(p, '长期记忆'); await p.getByRole('button', { name: '展开' }).first().click(); await p.getByRole('button', { name: '显示更多' }).first().click(); await p.locator('.mem-sec-row').first().click() }],
  ['memory-empty-desktop-light', 'memory', 'empty', 'desktop', 'light', MEM, (p) => has(p, '长期记忆')],
  ['memory-empty-phone-dark', 'memory', 'empty', 'phone', 'dark', MEM, (p) => has(p, '长期记忆')],
  ['memory-en-desktop-light', 'memory', 'en', 'desktop', 'light', MEM, (p) => has(p, 'Long-term memory')],
  ['memory-en-phone-dark', 'memory', 'en', 'phone', 'dark', MEM, (p) => has(p, 'Long-term memory')],
  ['memory-en-long-phone-light', 'memory', 'enlong', 'phone', 'light', MEM, (p) => has(p, 'Long-term memory')],
  ['memory-oldcore-desktop-light', 'memory', 'old', 'desktop', 'light', MEM, (p) => has(p, '长期记忆')],
  ['memory-oldcore-phone-dark', 'memory', 'old', 'phone', 'dark', MEM, (p) => has(p, '长期记忆')],

  ['diary-desktop-light', 'diary', 'zh', 'desktop', 'light', DIA, (p) => p.locator('.dy-page .fcard').first().waitFor()],
  ['diary-desktop-dark', 'diary', 'zh', 'desktop', 'dark', DIA, (p) => p.locator('.dy-page .fcard').first().waitFor()],
  ['diary-phone-light', 'diary', 'zh', 'phone', 'light', DIA, (p) => p.locator('.dy-page .fcard').first().waitFor()],
  ['diary-phone-dark', 'diary', 'zh', 'phone', 'dark', DIA, (p) => p.locator('.dy-page .fcard').first().waitFor()],
  ['diary-detail-desktop-light', 'diary', 'zh', 'desktop', 'light', DIA, async (p) => { await p.locator('.dy-page .fcard').first().click(); await p.locator('.dy-detail').waitFor() }],
  ['diary-detail-phone-dark', 'diary', 'zh', 'phone', 'dark', DIA, async (p) => { await p.locator('.dy-page .fcard').first().click(); await p.locator('.dy-detail').waitFor() }],
  ['diary-long-desktop-dark', 'diary', 'long', 'desktop', 'dark', DIA, (p) => p.locator('.dy-page .fcard').first().waitFor()],
  ['diary-long-phone-light', 'diary', 'long', 'phone', 'light', DIA, (p) => p.locator('.dy-page .fcard').first().waitFor()],
  ['diary-long-detail-phone-light', 'diary', 'long', 'phone', 'light', DIA, async (p) => { await p.locator('.dy-page .fcard').first().click(); await p.locator('.dy-detail').waitFor() }],
  ['diary-empty-desktop-light', 'diary', 'empty', 'desktop', 'light', DIA, (p) => has(p, '还没有日记')],
  ['diary-empty-phone-dark', 'diary', 'empty', 'phone', 'dark', DIA, (p) => has(p, '还没有日记')],
  ['diary-en-desktop-light', 'diary', 'en', 'desktop', 'light', DIA, (p) => p.locator('.dy-page .fcard').first().waitFor()],
  ['diary-en-phone-dark', 'diary', 'en', 'phone', 'dark', DIA, (p) => p.locator('.dy-page .fcard').first().waitFor()],
  ['diary-en-detail-desktop-dark', 'diary', 'en', 'desktop', 'dark', DIA, async (p) => { await p.locator('.dy-page .fcard').first().click(); await p.locator('.dy-detail').waitFor() }],
  ['diary-oldcore-desktop-light', 'diary', 'old', 'desktop', 'light', DIA, (p) => p.locator('.dy-page .fcard').first().waitFor()],
  ['diary-oldcore-phone-dark', 'diary', 'old', 'phone', 'dark', DIA, (p) => p.locator('.dy-page .fcard').first().waitFor()],
]

const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined })
let failed = 0
for (const [name, pg, mock, vp, scheme, hash, ready] of SHOTS) {
  if ((only && pg !== only) || (grep && !name.includes(grep))) continue
  const { ctx, page } = await open(browser, mock, vp, scheme, hash)
  try { await ready(page); await shot(page, vp, `${name}.png`); console.log('ok  ', name) }
  catch (e) { failed++; console.error('FAIL', name, String(e).split('\n')[0]); await page.screenshot({ path: path.join(out, `${name}.FAILED.png`) }).catch(() => {}) }
  await ctx.close()
}
await browser.close()
process.exit(failed)
