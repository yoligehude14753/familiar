// 干什么：截图并检查主聊天输入区上方这一带（0.3.9.8 用户投诉「我理解为…」像一条没法发送的建议）：
//   任务理解条只在这件事正在做的那一轮里有（「正在按这个理解做 …」+「改一下」），回合结束就没有，下一句话不带出上一句的理解，刷新也不回来；
//   「灵感」胶囊不盖住输入区的任何一条（理解条、算力口令条、没有模型条、输入框），「改一下」整个露在外面点得到。
//   手机 360 / 390 / 430、窗口 900 / 1440 × 深浅色 × 中英文。只连本机 mock。
// 怎么跑（web/ 下，先 npm run build:zh、build:en）：
//   PORT=18941 node mock/server.mjs &  PORT=18942 MOCK_LANG=en node mock/server.mjs &  PORT=18943 MOCK_NO_MODEL=1 node mock/server.mjs &
//   PW=<playwright-core 目录> CHROME=<浏览器> MOCK_URL=http://127.0.0.1:18941/ MOCK_EN_URL=http://127.0.0.1:18942/ MOCK_NOMODEL_URL=http://127.0.0.1:18943/ \
//     node mock/brief-bar-shot.mjs [输出目录] [--check] [--vp=m390,w1440] [--scheme=dark]
// 需要：playwright-core + 完整 Chromium（headless shell 会崩）；MOCK_EN_URL / MOCK_NOMODEL_URL 不给就跳过英文 / 多条叠在一起那一组。口令 MOCK_PASS 默认 muse。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const args = process.argv.slice(2)
const check = args.includes('--check')
const opt = (k) => args.find((a) => a.startsWith(`--${k}=`))?.split('=')[1].split(',')
const out = args.find((a) => !a.startsWith('--')) || 'web/screenshots/brief-bar'
const VPS = { m360: [360, 780], m390: [390, 844], m430: [430, 932], w900: [900, 700], w1440: [1440, 900] }
const vps = opt('vp') || Object.keys(VPS)
const schemes = opt('scheme') || ['dark', 'light']
const local = (u) => { assert(['127.0.0.1', 'localhost'].includes(new URL(u).hostname), '只能使用本机 mock'); return u }
const runs = [
  ['zh', local(process.env.MOCK_URL || 'http://127.0.0.1:18941/'), 'flow'],
  ...(process.env.MOCK_EN_URL ? [['en', local(process.env.MOCK_EN_URL), 'flow']] : []),
  ...(process.env.MOCK_NOMODEL_URL ? [['zh', local(process.env.MOCK_NOMODEL_URL), 'stack']] : []),
]
const T = {
  zh: { ask: '帮我做一份微信封号申诉清单，我自己在手机上照着操作', state: '正在按这个理解做', mine: '正在按你改的做', adjust: '改一下', cancel: '取消', redo: '按这个重新来', hi: '你好' },
  en: { ask: 'Make me a checklist for appealing a WeChat account ban that I can follow on my phone', state: 'Working from this understanding', mine: 'Working from your edit', adjust: 'Adjust', cancel: 'Cancel', redo: 'Redo this way', hi: 'Hello' },
}
fs.mkdirSync(out, { recursive: true })
const fails = []
let shots = 0

/** 输入区这一叠里每一条的位置，和「灵感」胶囊有没有压到谁；「改一下」是不是整个露着、点得到 */
const measure = () => {
  const R = (e) => { const r = e.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height } }
  const hit = (a, b) => a.l < b.r - 0.5 && b.l < a.r - 0.5 && a.t < b.b - 0.5 && b.t < a.b - 0.5
  const fab = document.querySelector('.insp-fab')
  const strips = [...document.querySelectorAll('.brief-bar, .clip-share, .inspiration-selection, .stop-failed, .composer-tip, .composer')].filter((e) => e.getBoundingClientRect().height > 0)
  const over = fab ? strips.filter((e) => hit(R(fab), R(e))).map((e) => e.className.split(' ')[0]) : []
  const btn = [...document.querySelectorAll('.brief-head > .btn')][0]
  let adjust = null
  if (btn) {
    const r = R(btn), top = document.elementFromPoint(r.l + r.w / 2, r.t + r.h / 2)
    adjust = { inView: r.l >= 0 && r.r <= innerWidth && r.t >= 0 && r.b <= innerHeight, onTop: !!top && btn.contains(top), w: Math.round(r.w) }
  }
  const bar = document.querySelector('.brief-bar')
  return { fab: !!fab, over, adjust, bar: bar ? R(bar) : null, vw: innerWidth, state: document.querySelector('.brief-state')?.textContent ?? null,
    goal: document.querySelector('.brief-goal') ? Math.round(document.querySelector('.brief-goal').getBoundingClientRect().width) : null }
}

const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
try {
  for (const [lang, base, kind] of runs) for (const vp of vps) for (const scheme of schemes) {
    const [width, height] = VPS[vp], t = T[lang], tag = `${kind === 'stack' ? 'stack' : lang}__${vp}-${scheme}`
    const ctx = await browser.newContext({ viewport: { width, height }, colorScheme: scheme, hasTouch: vp.startsWith('m'), isMobile: vp.startsWith('m') }) // 启动时不给读剪贴板：App 启动读到口令会弹「接受算力分享」
    const bad = (m) => fails.push(`${tag}: ${m}`)
    try {
      const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
      assert.equal(login.status(), 200, 'mock 登录失败')
      const session = { ...await login.json(), base: base.replace(/\/$/, ''), node_id: 'brief-bar-qa', saved_at: Date.now() }
      await ctx.addInitScript(({ session, scheme }) => {
        localStorage.setItem('pam.theme', scheme); localStorage.setItem('pam.disclosure_v1', '1'); localStorage.setItem('pam.session', JSON.stringify(session))
      }, { session, scheme })
      const page = await ctx.newPage()
      const errors = []
      page.on('pageerror', (e) => errors.push(e.message))
      await page.goto(new URL('#/chat', base).href)
      const box = page.locator('.composer textarea')
      await box.waitFor()
      await page.waitForTimeout(600)
      const shot = async (name) => { await page.screenshot({ path: path.join(out, `${name}__${tag}.png`) }); shots++ }
      const look = async (name, want = {}) => {
        const m = await page.evaluate(measure) // 先量再截：机器忙的时候截图要好几秒，量在后面会量到回合已经结束
        await shot(name)
        if (m.over.length) bad(`${name}: 「灵感」胶囊盖住了 ${m.over.join('、')}`)
        if (want.bar && !m.bar) bad(`${name}: 没有理解条`)
        if (want.bar && m.bar && (m.bar.l < 0 || m.bar.r > m.vw + 0.5)) bad(`${name}: 理解条伸出窗口 ${Math.round(m.bar.l)}–${Math.round(m.bar.r)} / ${m.vw}`)
        if (want.state && m.state !== want.state) bad(`${name}: 状态文字是「${m.state}」，应为「${want.state}」`)
        if (want.adjust && !(m.adjust?.inView && m.adjust?.onTop)) bad(`${name}: 「改一下」没露全或被挡住 ${JSON.stringify(m.adjust)}`)
        if (want.goal && !(m.goal >= 120)) bad(`${name}: 目的那一行只剩 ${m.goal}px`)
        return m
      }
      const noBar = async (name) => { if (await page.locator('.brief-bar').count()) bad(`${name}: 理解条还在`) }
      const idle = () => page.waitForFunction(() => !document.querySelector('.composer .send.stop'), null, { timeout: 30000 })

      if (kind === 'stack') { // 算力口令条 + 没有模型条 + 理解条叠在一起
        await ctx.grantPermissions(['clipboard-read', 'clipboard-write'])
        await page.evaluate(() => navigator.clipboard.writeText('朋友分享的算力口令 FAMILIAR-7KQ2-M4XD-9FHT-2WBC')) // 无头浏览器自己的剪贴板，不动系统剪贴板
        await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
        await page.waitForFunction(() => document.querySelectorAll('.clip-share').length === 2, null, { timeout: 5000 }).catch(() => bad('「还没有可用的模型」和算力口令条没有都出现'))
      }
      const first = await look('1-idle')
      if (!first.fab) bad('主聊天没有「灵感」胶囊，这一组盖不盖住没验到')
      await noBar('1-idle')

      await box.fill(t.ask); await box.press('Enter')
      await page.locator('.brief-bar').waitFor({ timeout: 15000 })
      await page.waitForTimeout(350) // 进场动画
      await look('2-working', { bar: true, state: t.state, adjust: true, goal: true })
      if (kind === 'flow') {
        await page.locator('.brief-toggle').click()
        await page.locator('.brief-body').waitFor()
        await look('3-open', { bar: true, adjust: true })
        await page.locator('.brief-head > .btn', { hasText: t.adjust }).click()
        await page.locator('.brief-edit').waitFor()
        await look('4-edit', { bar: true })
        const redo = page.locator('.brief-actions .btn.primary')
        if (!(await redo.isDisabled())) bad('4-edit: 什么都没改时「按这个重新来」应该点不了')
        if (vp === 'm390' || vp === 'w900') { // 改了再重来：旧的这一轮停下，新一轮里条是「按你改的」
          await page.locator('.brief-edit textarea').fill(lang === 'en' ? 'Keep it to one page' : '控制在一页以内')
          await redo.click()
          await page.locator('.brief-state', { hasText: t.mine }).waitFor({ timeout: 15000 })
          await page.waitForTimeout(350)
          await look('5-revised', { bar: true, state: t.mine, adjust: true })
        } else await page.locator('.brief-actions .btn', { hasText: t.cancel }).click()
      }
      await page.locator('.brief-bar').waitFor({ state: 'detached', timeout: 30000 }).catch(() => bad('回合结束后理解条没消失'))
      await idle().catch(() => bad('回合没结束'))
      await page.waitForTimeout(500)
      await look('6-done')
      await noBar('6-done')
      if (kind === 'flow' && scheme === schemes[0]) {
        await box.fill(t.hi); await box.press('Enter') // 下一句话：新的理解没写出来，不带出上一句的
        await page.locator('.composer .send.stop').waitFor({ timeout: 10000 })
        await page.waitForTimeout(1800)
        await noBar('7-next（下一句进行中）')
        await idle().catch(() => bad('第二轮没结束'))
        await page.reload(); await box.waitFor(); await page.waitForTimeout(800)
        await noBar('8-reload（刷新后）')
      }
      if (kind === 'stack') await page.evaluate(() => navigator.clipboard.writeText(' ')).catch(() => {})
      if (errors.length) bad(`页面运行时异常：${errors.join(' | ')}`)
    } catch (e) { bad(`脚本没跑完：${e.message.split('\n')[0]}`); await ctx.pages()[0]?.screenshot({ path: path.join(out, `error__${tag}.png`) }).catch(() => {}) }
    finally { await ctx.close() }
  }
} finally { await browser.close() }
console.log(`${shots} 张截图在 ${out}`)
if (fails.length) { console.log(`问题 ${fails.length} 条：\n` + fails.map((f) => '  - ' + f).join('\n')); if (check) process.exit(1) }
else console.log('PASS：理解条只在进行中显示、回合结束消失、下一句和刷新后不回来；「灵感」胶囊不盖住任何一条；「改一下」露全')
