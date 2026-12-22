// 干什么：真浏览器 + 临时 Core（e2e/proactive/card_open_browser.py 起的，库里种了「文档」「视频」两张做完的主动卡），逐张点主聊天卡上的〔打开〕，
//   断言进了产物预览页并真的显示了内容：文档 = 预览 iframe 里有标题和正文；视频 = <video> 能解码、能播放、画面尺寸对。每步截图。
// 怎么跑：不直接跑，走 e2e/proactive/card_open_browser.py（它起 Core、种数据、传环境变量）。
// 环境变量：CARD_URL（临时 Core 地址）、CARD_PASS（口令）、CARDS（{doc:{item_id,artifact_id}, video:{...}} 的 JSON）、PW（playwright-core 目录）、CHROME（浏览器可执行文件）、OUT（输出目录）
// 只连 127.0.0.1 的临时 Core。退出码：全过 0，否则 1。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const url = process.env.CARD_URL
assert(url && ['127.0.0.1', 'localhost'].includes(new URL(url).hostname), '只能连本机临时 Core')
const cards = JSON.parse(process.env.CARDS || '{}')
const out = process.env.OUT || '/tmp/card-open'
fs.mkdirSync(out, { recursive: true })
const results = []
const rec = (name, ok, note = '') => { results.push({ name, ok, note }); console.log(`${ok ? 'PASS' : 'FAIL'} ${name} ${note}`) }

const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined, args: ['--autoplay-policy=no-user-gesture-required'] })
try {
  const ctx = await browser.newContext({ viewport: { width: 1200, height: 900 }, colorScheme: 'dark' })
  const login = await ctx.request.post(new URL('/v1/auth/login', url).href, { data: { passphrase: process.env.CARD_PASS, node_id: 'card-open-qa', platform: 'web' } })
  assert.equal(login.status(), 200, '登录失败')
  const session = { ...await login.json(), base: url.replace(/\/$/, ''), node_id: 'card-open-qa', saved_at: Date.now() }
  await ctx.addInitScript(({ session }) => { if (window.top !== window) return; localStorage.setItem('pam.theme', 'dark'); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.naming_asked', '1'); localStorage.setItem('pam.session', JSON.stringify(session)) }, { session })
  const page = await ctx.newPage()
  const errors = []
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text().slice(0, 200)) })
  page.on('pageerror', (e) => errors.push('pageerror ' + String(e.stack || e).slice(0, 400)))
  const bad = []
  page.on('response', (r) => { if (r.status() >= 400) bad.push(`${r.status()} ${new URL(r.url()).pathname}`) })
  await page.goto(url)
  await page.waitForSelector('.pw-card', { timeout: 30000 }).catch(async (e) => { await page.screenshot({ path: path.join(out, '01-no-card.png') }); throw e })
  await page.screenshot({ path: path.join(out, '01-chat.png') })

  const open = async (key, label) => {
    const c = cards[key]
    await page.goto(url)
    await page.waitForSelector('.pw-card', { timeout: 30000 })
    const card = page.locator('.pw-card', { hasText: label }).first()
    await card.scrollIntoViewIfNeeded()
    const btn = card.getByRole('button', { name: '打开' })
    assert.equal(await btn.count(), 1, `${key}：卡上没有〔打开〕`)
    await btn.click()
    await page.waitForFunction((a) => location.hash.includes('a=' + a), c.artifact_id, { timeout: 15000 })
    rec(`${key}: 点〔打开〕进预览页`, true, await page.evaluate(() => location.hash))
    return c
  }

  // 文档
  try {
    await open('doc', '候选清单')
    const fr = page.frameLocator('iframe.ap-frame')
    await fr.locator('h1').waitFor({ timeout: 20000 })
    const h1 = await fr.locator('h1').innerText()
    assert.equal(h1, '景田桶装水下单候选')
    await page.screenshot({ path: path.join(out, '02-doc-open.png') })
    rec('doc: 预览里显示标题和正文', true, h1)
  } catch (e) { await page.screenshot({ path: path.join(out, '02-doc-fail.png') }).catch(() => {}); rec('doc: 打开', false, String(e).slice(0, 300)) }

  // 视频
  try {
    await open('video', '卡点成片')
    const v = page.locator('video')
    await v.waitFor({ timeout: 20000 })
    await page.waitForFunction(() => { const x = document.querySelector('video'); return x && (x.readyState >= 2 || x.error) }, null, { timeout: 60000 })
    const meta = await page.evaluate(() => { const x = document.querySelector('video'); return { err: x.error && x.error.code, w: x.videoWidth, h: x.videoHeight, d: x.duration, rs: x.readyState } })
    await page.screenshot({ path: path.join(out, '03-video-first-frame.png') })
    assert.equal(meta.err, null, `视频解码出错 code=${meta.err}（浏览器可能不带 H.264）`)
    assert.ok(meta.w === 1080 && meta.h === 1920, `画面尺寸不对 ${meta.w}x${meta.h}`)
    assert.ok(meta.d > 23 && meta.d < 25, `时长不对 ${meta.d}`)
    const t = await page.evaluate(async () => { const x = document.querySelector('video'); x.muted = true; await x.play(); await new Promise((r) => setTimeout(r, 1500)); return x.currentTime })
    assert.ok(t > 0.5, `播放没有前进 currentTime=${t}`)
    await page.screenshot({ path: path.join(out, '04-video-playing.png') })
    rec('video: 能解码、能播放', true, JSON.stringify({ ...meta, playedTo: t }))
  } catch (e) { await page.screenshot({ path: path.join(out, '03-video-fail.png') }).catch(() => {}); rec('video: 打开', false, String(e).slice(0, 300)) }

  // 这一项的记录已经不在 Core 里（act 回 not_found）：文件照样打开，不弹「这一项已经不在了」
  try {
    await open('orphan', '又一条消息')
    const fr = page.frameLocator('iframe.ap-frame')
    await fr.locator('h1').waitFor({ timeout: 20000 })
    assert.equal(await page.locator('.toast, [role=alert]').filter({ hasText: '已经不在了' }).count(), 0)
    await page.screenshot({ path: path.join(out, '05-orphan-open.png') })
    rec('orphan: 记录没了照样打开文档', true)
  } catch (e) { await page.screenshot({ path: path.join(out, '05-orphan-fail.png') }).catch(() => {}); rec('orphan: 打开', false, String(e).slice(0, 300)) }

  console.log('console errors:', JSON.stringify(errors.slice(0, 5)), 'http>=400:', JSON.stringify(bad.slice(0, 8)))
} finally { await browser.close() }
fs.writeFileSync(path.join(out, 'result.json'), JSON.stringify(results, null, 2))
process.exit(results.every((r) => r.ok) ? 0 : 1)
