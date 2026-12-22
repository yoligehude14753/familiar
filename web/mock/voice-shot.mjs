// 语音输入（voice_input）输入栏三态截图：可用 / 正在听（流式填字）/ 识别中 / 缺权限 / 没有本机引擎（不渲染麦克风），浅色与深色。只连本机 mock。
// 用桩模拟 Mac 壳的原生桥（window.webkit.messageHandlers.pam + __PAM_NATIVE__.capabilities），不开麦克风、不调系统识别。
// 用法：PW=/path/to/playwright-core [SHOT_W=390] [SHOT_MODES=denied] [SHOT_TAG=en-w390] node web/mock/voice-shot.mjs [输出目录]；需要 mock 已启动（MOCK_URL，默认 http://127.0.0.1:18811/），已 npm run build。
import { createRequire } from 'node:module'
import fs from 'node:fs'
import assert from 'node:assert/strict'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const out = process.argv[2] || 'design/qa/voice-input'
const base = process.env.MOCK_URL || 'http://127.0.0.1:18811/'
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), '只能使用本机 mock')
fs.mkdirSync(out, { recursive: true })

// mode：ready 可用；denied 缺麦克风权限；none 旧壳没有 dictation 能力（等同没有本机引擎）
const stub = ({ mode, session }) => {
  delete window.SpeechRecognition; delete window.webkitSpeechRecognition // 只测壳内原生路径
  window.__PAM_NATIVE__ = { platform: 'macos', node_id: 'voice-qa', session, capabilities: mode === 'none' ? ['app_lock'] : ['app_lock', 'dictation'] }
  window.__dict = []
  window.webkit = { messageHandlers: { pam: { postMessage: async (m) => {
    window.__dict.push(m.type || m.action)
    if (m.type === 'dictation.status') return mode === 'denied' ? { available: false, reason: 'mic_denied' } : { available: true, locale: 'zh-CN', on_device: true }
    if (m.type === 'dictation.start') return mode === 'denied' ? { error: 'mic_denied' } : { session: 1, locale: 'zh-CN' }
    if (m.type === 'dictation.stop') return true
    if (m.type === 'permissions.get') return {}
    return null
  } } } }
}

const W = Number(process.env.SHOT_W || 1100)
const MODES = (process.env.SHOT_MODES || 'ready,denied,none').split(',')
const TAG = process.env.SHOT_TAG ? '-' + process.env.SHOT_TAG : ''
const browser = await chromium.launch()
let shots = 0
try {
  for (const theme of ['light', 'dark']) {
    for (const mode of MODES) {
      const ctx = await browser.newContext({ viewport: { width: W, height: 720 }, colorScheme: theme, deviceScaleFactor: 2 })
      const login = await ctx.request.post(new URL('/v1/auth/login', base).href, { data: { passphrase: process.env.MOCK_PASS ?? 'muse' } })
      assert.equal(login.status(), 200, 'mock 登录失败')
      const session = { ...await login.json(), base: base.replace(/\/$/, ''), node_id: 'voice-qa', saved_at: Date.now() }
      await ctx.addInitScript(({ theme }) => { localStorage.setItem('pam.theme', theme); localStorage.setItem('pam.disclosure_v1', '1') }, { theme })
      await ctx.addInitScript(stub, { mode, session })
      const page = await ctx.newPage()
      const errors = []
      page.on('pageerror', (e) => errors.push(e.message))
      await page.goto(base)
      const first = page.locator('.disclosure .first-run-foot button')
      if (await first.isVisible({ timeout: 3000 }).catch(() => false)) await first.click()
      await page.locator('.composer textarea').waitFor()
      await page.waitForTimeout(800)
      const comp = W < 600 ? page : page.locator('.composer-wrap').last() // 窄屏截整屏：看提示折行是否压住输入栏、灵感胶囊
      const shot = async (name) => { await page.mouse.move(5, 5); await page.waitForTimeout(250); await comp.screenshot({ path: `${out}/${name}${TAG}-${theme}.png` }); shots++ }
      const mic = page.locator('.composer-mic')
      if (mode === 'none') {
        assert.equal(await mic.count(), 0, '没有本机引擎时不该渲染麦克风')
        await shot('hidden-no-engine')
      } else if (mode === 'denied') {
        assert.ok(await mic.evaluate((e) => e.classList.contains('off')), '缺权限时麦克风应灰掉')
        await mic.click({ force: true }) // aria-disabled：Playwright 默认不点，用户照样点得到（点了说原因）
        await page.locator('.composer-tip').waitFor()
        await shot('off-mic-denied')
      } else {
        await shot('ready')
        await mic.click()
        await page.waitForFunction(() => document.querySelector('.composer-mic.on'))
        await shot('listening-empty')
        await page.evaluate(() => window.pamNative.dictation({ session: 1, kind: 'partial', text: '帮我查一下明天上海' }))
        await page.waitForTimeout(150)
        await shot('listening-partial')
        await mic.click() // 停：等最后一段
        await page.waitForFunction(() => document.querySelector('.composer-mic.finishing'))
        await shot('finishing')
        await page.evaluate(() => { window.pamNative.dictation({ session: 1, kind: 'final', text: '帮我查一下明天上海的天气。' }); window.pamNative.dictation({ session: 1, kind: 'end' }) })
        await page.waitForTimeout(150)
        assert.equal(await page.locator('.composer textarea').inputValue(), '帮我查一下明天上海的天气。')
        await shot('done-text')
        const calls = await page.evaluate(() => window.__dict)
        assert.ok(calls.includes('dictation.start') && calls.includes('dictation.stop'), '应经原生桥开始和停止：' + calls)
      }
      assert.deepEqual(errors, [], 'pageerror: ' + errors.join('; '))
      await ctx.close()
    }
  }
} finally { await browser.close() }
console.log(`voice-shot: ${shots} 张 → ${out}`)
