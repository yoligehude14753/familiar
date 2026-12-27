// 用真实点击检查桌面和窄屏的主栏、设置目录、旁聊和失效链接，逐项验证能回到聊天。
// 在 web/ 执行 PW=/path/to/playwright-core CHROME=/path/to/chrome node mock/navigation-check.mjs [输出目录]。
// 需要已构建的中文 dist。启动独立回环 mock，不接触用户数据或真实 Core。
import { createRequire } from 'node:module'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdirSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const out = process.argv[2] || '/tmp/familiar-navigation'
const timeout = 10000
const results = []
mkdirSync(out, { recursive: true })
const child = spawn(process.execPath, [fileURLToPath(new URL('server.mjs', import.meta.url))], {
  env: { ...process.env, MOCK_PASS: 'navigation-fixture', PORT: '0' }, stdio: ['ignore', 'pipe', 'inherit'],
})
let browser
try {
  const base = await Promise.race([
    once(child.stdout, 'data').then(([s]) => String(s).match(/http:\/\/127\.0\.0\.1:\d+/)?.[0]),
    once(child, 'exit').then(() => { throw Error('回环 mock 未启动') }),
  ])
  assert(base && new URL(base).port, '缺少本次 mock 端口')
  browser = await chromium.launch({ executablePath: process.env.CHROME, args: ['--disable-background-networking', '--no-proxy-server'] })
  const login = await fetch(`${base}/v1/auth/login`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ passphrase: 'navigation-fixture' }) })
  assert.equal(login.status, 200)
  const session = await login.json()
  await Promise.all([390, 1200].map(async width => {
    const mobile = width === 390
    const ctx = await browser.newContext({ viewport: { width, height: 844 }, hasTouch: mobile, isMobile: mobile, serviceWorkers: 'block' })
    await ctx.route('**/*', route => new URL(route.request().url()).origin === base ? route.continue() : route.abort())
    await ctx.routeWebSocket('**/*', ws => new URL(ws.url()).origin === base.replace('http:', 'ws:') ? ws.connectToServer() : ws.close())
    await ctx.addInitScript(s => {
      localStorage.setItem('pam.session', JSON.stringify(s))
      for (const k of ['pam.disclosure_v1', 'pam.naming_asked']) localStorage.setItem(k, '1')
    }, { ...session, base, node_id: `walk-${width}`, saved_at: Date.now() })
    const page = await ctx.newPage()
    page.setDefaultTimeout(timeout)
    let errors = []
    page.on('pageerror', e => errors.push(e.message))
    const home = () => page.locator('#page .composer textarea').first().waitFor()
    const menu = async () => { if (mobile) await page.getByRole('button', { name: '打开菜单' }).click() }
    const backHome = async () => {
      if (mobile) await page.locator('nav.nav button[aria-label="主要聊天"]').click()
      else await page.locator('button[data-page="chat"]').click()
      await page.waitForURL(`${base}/#/chat`)
      await home()
    }
    const openSettings = async () => {
      await menu()
      await page.locator('.sb-settings').click()
      await page.locator(mobile ? '.set-sec button[aria-label="关于"]' : '.sb-set-dir button[title="关于"]').waitFor()
      if (!mobile) await page.locator('#page .mem-home').waitFor()
    }
    const row = mobile ? '.set-sec button.set-row' : '.sb-set-dir button.sb-row'
    const content = async () => {
      await page.waitForFunction(() => {
        const main = document.querySelector('#page .page-anim')
        return main && main.innerText.trim() && !main.querySelector('[aria-busy="true"].loading-page')
      })
      const message = await page.locator('#page').innerText()
      assert.doesNotMatch(message, /页面出错了|页面出了点问题|\[object Object\]|Cannot read properties/)
    }
    async function check(name, run) {
      errors = []
      try {
        await run()
        assert.deepEqual(errors, [])
        results.push({ width, name, pass: true })
      } catch (e) {
        const error = String(e.message).split('\n')[0]
        results.push({ width, name, pass: false, route: new URL(page.url()).hash, error })
        console.error(width, name, page.url(), error, e.stack?.split('\n').filter(l => l.includes('navigation-check')).slice(0, 3))
        await page.screenshot({ path: path.join(out, `fail-${width}-${name}.png`) }).catch(() => {})
        await page.goto(`${base}/#/chat`)
        await page.reload()
        await home()
      }
    }
    try {
      await page.goto(`${base}/#/chat`)
      await home()
      for (const [key, title] of [['feed', '动态'], ['goals', '目标']]) await check(title, async () => {
        await page.locator(mobile ? `.nav button[aria-label="${title}"]` : `button[data-page="${key}"]`).click()
        await page.waitForURL(`${base}/#/${key}`)
        await content()
        await backHome()
      })
      await check('旁聊', async () => {
        await menu()
        await page.locator('.sb-sides .sb-row').filter({ hasText: '比较两款降噪耳机' }).click()
        await page.waitForURL(/#\/chat\?s=ses_side1/)
        await page.locator('.thread .bubble').first().waitFor()
        await backHome()
      })
      await check('归档', async () => {
        await menu()
        await page.getByRole('button', { name: '已归档的聊天' }).click()
        await page.waitForURL(`${base}/#/archived`)
        await content()
        await backHome()
      })
      await openSettings()
      const labels = await page.locator(row).allTextContents()
      assert(labels.includes('设备') && labels.includes('模型') && labels.includes('关于'), '设置目录未加载')
      for (const label of labels) await check(`设置-${label}`, async () => {
        if (!await page.locator(row).first().isVisible()) await openSettings()
        const target = page.locator(row).filter({ hasText: new RegExp(`^${label}$`) })
        const before = page.url()
        await target.click()
        if (mobile || label !== '记忆') await page.waitForURL(url => url.href !== before)
        await content()
        if (mobile) {
          await page.locator('#page').getByRole('button', { name: /^返回/ }).first().click()
          await page.waitForURL(`${base}/#/settings`)
          await page.locator(row).first().waitFor()
          await backHome()
        } else {
          await page.locator('.sb-set-dir [aria-current="page"]').filter({ hasText: label }).waitFor()
          await page.locator('.sb-set-back').click()
          await home()
        }
      })
      await check('失效页面', async () => {
        await page.goto(`${base}/#/obsolete-screen`)
        await page.locator('#page').getByRole('button', { name: '回到主要聊天' }).click()
        await home()
      })
    } finally { await ctx.close() }
  }))
} finally {
  await browser?.close()
  if (child.exitCode === null) child.kill()
  writeFileSync(path.join(out, 'navigation.json'), JSON.stringify(results, null, 2))
}
const failed = results.filter(r => !r.pass)
console.log(`导航实点 ${results.length - failed.length}/${results.length}，明细 ${out}/navigation.json`)
if (failed.length) process.exitCode = 1
