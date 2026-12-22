// 用 headless Chromium 把 web mock 的各画面操作到目标状态，再注入 Figma capture.js 提交到对应 captureId（或只截本地预览图）
// 跑：node capture-web.mjs <ids.json|--preview> [场景名,...]   ids.json 形如 {"M1":"<captureId>",...}；--preview 只存 /tmp/pam/prev/<场景>.png
// 需要：web mock 已在 BASE 运行（默认 http://127.0.0.1:18857，口令 muse）；playwright 装在 PW_DIR（默认 /tmp/pam/pw）
import { createRequire } from 'node:module'
import fs from 'node:fs'
const BASE = process.env.BASE || 'http://127.0.0.1:18857'
const PASS = process.env.MOCK_PASS || 'muse'
const PW_DIR = process.env.PW_DIR || '/tmp/pam/pw'
const W = Number(process.env.W || 1440), H = Number(process.env.H || 900)
const { chromium } = createRequire(PW_DIR + '/')('playwright')

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
async function send(p, text) {
  const ta = p.locator('textarea[aria-label="消息"]')
  await ta.fill(text); await ta.press('Enter')
}
const waitDone = (p) => p.waitForSelector('button.send:not(.stop)', { timeout: 30000 })

// 每个场景：打开到目标状态
const SCENES = {
  M1: async (p) => { await p.goto(BASE + '/#/chat'); await sleep(800); await send(p, '帮我查一下 agent 记忆压缩的新论文'); await waitDone(p); await sleep(800) },
  M1b: async (p) => { await p.goto(BASE + '/#/chat'); await sleep(1200); await p.locator('textarea[aria-label="消息"]').fill('/'); await sleep(600) },
  M2: async (p) => { await p.goto(BASE + '/#/chat'); await sleep(800); await send(p, '帮我给张三发消息说会议改到 4 点'); await p.waitForSelector('.approval, [class*=approval]', { timeout: 20000 }); await waitDone(p); await sleep(600); await p.getByRole('button', { name: '更多决策' }).first().click(); await sleep(600) },
  M3: async (p) => { await p.goto(BASE + '/#/chat'); await sleep(800); await send(p, '卡片'); await waitDone(p); await sleep(800) },
  M3b: async (p) => { await p.goto(BASE + '/#/settings?tab=vm'); await sleep(1500) },
  M4: async (p) => { await p.goto(BASE + '/#/feed'); await sleep(1500) },
  M5: async (p) => { await p.goto(BASE + '/#/feed'); await sleep(1200); await p.getByRole('button', { name: '编辑动态指令' }).click(); await sleep(800) },
  M6: async (p) => { await p.goto(BASE + '/#/ideas'); await sleep(1500) },
  M7: async (p) => { await p.goto(BASE + '/#/goals?g=g1'); await sleep(1500); await p.evaluate(() => document.querySelector('h2.section')?.scrollIntoView({ block: 'start' })); await sleep(800) },
  M7b: async (p) => { await p.goto(BASE + '/#/goals?g=g1&job=job_brief'); await sleep(2500) },
  M8: async (p) => { await p.goto(BASE + '/#/goals?g=g1'); await sleep(1500) },
  M9: async (p) => { await p.goto(BASE + '/#/artifacts'); await sleep(1500) },
  M10: async (p) => { await p.goto(BASE + '/#/settings?tab=memory'); await sleep(1500) },
  M10b: async (p) => { await p.goto(BASE + '/#/settings?tab=status'); await sleep(1500) },
  M11: async (p) => { await p.evaluate(() => { localStorage.clear(); localStorage.setItem('pam.theme', 'light') }); await p.goto(BASE + '/#/chat'); await p.reload(); await sleep(1200) },
  M12: async (p) => { await p.goto(BASE + '/#/chat'); await sleep(800); await fetch(BASE + '/mock/role?role=local'); await sleep(1500); setTimeout(() => fetch(BASE + '/mock/role?role=primary').catch(() => {}), 4000) },
}

async function login(p) {
  await p.goto(BASE + '/'); await p.evaluate(() => localStorage.setItem('pam.theme', 'light')); await p.reload()
  await p.fill('#base', BASE); await p.fill('#pass', PASS); await p.locator('#pass').press('Enter')
  await p.waitForSelector('textarea[aria-label="消息"]', { timeout: 15000 })
}

const [arg, only] = process.argv.slice(2)
const preview = arg === '--preview'
const ids = preview ? {} : JSON.parse(fs.readFileSync(arg, 'utf8'))
const names = only ? only.split(',') : (preview ? Object.keys(SCENES) : Object.keys(ids))
fs.mkdirSync('/tmp/pam/prev', { recursive: true })
const b = await chromium.launch()
for (const n of names) {
  const ctx = await b.newContext({ viewport: { width: W, height: H }, deviceScaleFactor: 1, colorScheme: 'light', locale: 'zh-CN' })
  const p = await ctx.newPage()
  try {
    await login(p); await SCENES[n](p)
    await p.screenshot({ path: `/tmp/pam/prev/${n}.png` })
    if (!preview) {
      const id = ids[n]
      await p.addScriptTag({ url: 'https://mcp.figma.com/mcp/html-to-design/capture.js' }); await sleep(800)
      // captureForDesign 提交后会一直等工具条关闭，不 await；改为监听 verbose 日志判断是否已提交
      const done = new Promise((res) => { p.on('console', (m) => { const t = m.text(); if (/First capture submitted/.test(t)) res('submitted'); else if (/Error|error:/.test(t)) res('ERROR ' + t.slice(0, 160)) }); setTimeout(() => res('ERROR timeout 90s'), 90000) })
      await p.evaluate(({ id }) => { window.figma.captureForDesign({ captureId: id, endpoint: `https://mcp.figma.com/mcp/capture/${id}/submit?bindVariables=true`, selector: 'body', verbose: true }) }, { id })
      console.log(n, await done)
    } else console.log(n, 'preview ok')
  } catch (e) { console.log(n, 'ERROR', String(e).split('\n')[0]) }
  await ctx.close()
}
await b.close()
