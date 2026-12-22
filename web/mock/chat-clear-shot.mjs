// 干什么：清空对话（chat.clear）点一遍并截图：主聊天「更多 → 清空对话」→ 确认框 → 清空后的空起始状态 + 撤销提示条 → 提示条消失后 →
//   点撤销回到原样 → 再清空、从搜索结果点进清空前的消息（分隔行「以上是清空前的对话」）。手机 390（深浅色）、窗口 1440、英文。只连本机 mock。
// 怎么跑（web/ 下，先 npm run build:zh、build:en）：mock 把清空记在内存里，每组用一个新起的 mock（端口 P..P+2 中文、P+3..P+4 英文）
//   P=18951; for i in 0 1 2; do PORT=$((P+i)) node mock/server.mjs & done; for i in 3 4; do PORT=$((P+i)) MOCK_LANG=en node mock/server.mjs & done
//   PW=<playwright-core 目录> CHROME=<浏览器> MOCK_PORT=$P node mock/chat-clear-shot.mjs [输出目录] [--check] [--no-en]
// 需要：playwright-core + 完整 Chromium。口令 MOCK_PASS 默认 muse。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const args = process.argv.slice(2)
const check = args.includes('--check')
const out = args.find((a) => !a.startsWith('--')) || 'web/screenshots/chat-clear'
const local = (u) => { assert(['127.0.0.1', 'localhost'].includes(new URL(u).hostname), '只能使用本机 mock'); return u }
const T = {
  zh: { more: '更多', clear: '清空对话', ok: '清空', undo: '撤销', title: '清空对话？', divider: '以上是清空前的对话', old: '第一条展开讲讲' },
  en: { more: 'More', clear: 'Clear conversation', ok: 'Clear', undo: 'Undo', title: 'Clear this conversation?', divider: 'Above: before the chat was cleared', old: '第一条展开讲讲' },
}
const P = Number(process.env.MOCK_PORT || 18951)
const url = (i) => local(`http://127.0.0.1:${P + i}/`)
const runs = [
  ['zh', url(0), [390, 844], 'dark', 'm390'],
  ['zh', url(1), [390, 844], 'light', 'm390'],
  ['zh', url(2), [1440, 900], 'light', 'w1440'],
  ...(args.includes('--no-en') ? [] : [['en', url(3), [390, 844], 'dark', 'm390'], ['en', url(4), [390, 844], 'light', 'm390']]),
]
fs.mkdirSync(out, { recursive: true })
const fails = []
let shots = 0

const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
try {
  for (const [lang, base, [width, height], scheme, vp] of runs) {
    const t = T[lang], tag = `${lang}__${vp}-${scheme}`
    const ctx = await browser.newContext({ viewport: { width, height }, colorScheme: scheme, hasTouch: vp.startsWith('m'), isMobile: vp.startsWith('m') })
    const bad = (m) => fails.push(`${tag}: ${m}`)
    try {
      const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
      assert.equal(login.status(), 200, 'mock 登录失败')
      const session = { ...await login.json(), base: base.replace(/\/$/, ''), node_id: 'chat-clear-qa', saved_at: Date.now() }
      await ctx.addInitScript(({ session, scheme }) => {
        localStorage.setItem('pam.theme', scheme); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.session', JSON.stringify(session))
      }, { session, scheme })
      const page = await ctx.newPage()
      const errors = []
      page.on('pageerror', (e) => errors.push(e.message))
      await page.goto(new URL('#/chat', base).href)
      await page.locator('.composer textarea').waitFor()
      await page.locator('.msg').first().waitFor()
      await page.waitForTimeout(600)
      const shot = async (name) => { await page.screenshot({ path: path.join(out, `${name}__${tag}.png`) }); shots++ }
      const openClear = async () => {
        await page.getByRole('button', { name: t.more, exact: true }).first().click()
        await page.getByRole('menuitem', { name: t.clear }).click()
        await page.getByRole('dialog', { name: t.title }).waitFor()
        await page.waitForTimeout(400)
      }
      const before = await page.locator('.msg').count()
      await shot('1-before')
      await openClear()
      await shot('2-dialog')
      await page.getByRole('dialog').getByRole('button', { name: t.ok, exact: true }).click()
      await page.getByRole('dialog').waitFor({ state: 'detached' })
      await page.locator('.toast-act', { hasText: t.undo }).waitFor()
      await page.waitForTimeout(300)
      if (await page.locator('.msg').count()) bad('清空后聊天里还有消息')
      await shot('3-cleared-toast')
      await page.locator('.toast-act').click()
      await page.waitForFunction((n) => document.querySelectorAll('.msg').length >= n, before, { timeout: 5000 }).catch(() => bad('撤销后消息没回来'))
      await page.waitForTimeout(400)
      await shot('4-undone')
      await openClear()
      await page.getByRole('dialog').getByRole('button', { name: t.ok, exact: true }).click()
      await page.locator('.toast-act').waitFor()
      await page.locator('.toast-act').waitFor({ state: 'detached', timeout: 15000 }).catch(() => bad('撤销提示条没消失'))
      await page.waitForTimeout(300)
      await shot('5-cleared')
      await page.goto(new URL('#/chat?m=m4', base).href) // 搜索结果点进来（同 Search.tsx 的 go('chat', {s, m})）
      await page.locator('.ts-row', { hasText: t.divider }).waitFor({ timeout: 8000 }).catch(() => bad('点进清空前的消息后没有分隔行'))
      await page.waitForTimeout(2500)
      await shot('6-search-jump')
      if (errors.length) bad(`页面运行时异常：${errors.join(' | ')}`)
    } catch (e) { bad(`脚本没跑完：${e.message.split('\n')[0]}`); await ctx.pages()[0]?.screenshot({ path: path.join(out, `error__${tag}.png`) }).catch(() => {}) }
    finally { await ctx.close() }
  }
} finally { await browser.close() }
console.log(`${shots} 张截图在 ${out}`)
if (fails.length) { console.log(`问题 ${fails.length} 条：\n` + fails.map((f) => '  - ' + f).join('\n')); if (check) process.exit(1) }
else console.log('PASS：确认框、清空后空起始状态、撤销提示条与撤销、搜索点进清空前的消息')
