// 干什么：给 inspiration_demo_run.py 录一次真实运行：无头 Chromium 打开临时 Core 的会话页，录到 stdin 收到 stop 为止。
// 怎么跑：由 inspiration_demo_run.py 调用；单独跑：PW_MODULE=<playwright 包目录> node inspiration_demo_record.mjs <url> <视频目录> <封面.png>
// 需要：Node、playwright 包（PW_MODULE 指向含 package.json 的目录）及其 Chromium。
import { createRequire } from 'node:module'

const [url, videoDir, poster] = process.argv.slice(2)
const { chromium } = createRequire(import.meta.url)(process.env.PW_MODULE)
const browser = await chromium.launch()
const size = { width: 1280, height: 800 }
const context = await browser.newContext({ viewport: size, recordVideo: { dir: videoDir, size } })
// 首启告知页看过一次就不再出现（web/src/components/Disclosure.tsx 的 pam.disclosure_v1）；录的是会话，不是告知页
await context.addInitScript(() => { try { localStorage.setItem('pam.disclosure_v1', '1') } catch {} })
const page = await context.newPage()
await page.goto(url, { waitUntil: 'domcontentloaded' })
// 等会话页真正渲染出来：首启告知页、未构建占位页或连接中都不算，等不到就退出码 3，交给调用方判失败
try {
  await page.waitForFunction(() => {
    const text = document.body?.innerText || ''
    return !text.includes('开始之前') && !text.includes('还没构建') && !text.includes('正在连接') && !!document.querySelector('main')
  }, null, { timeout: 30000 })
} catch {
  console.log('not_ready ' + (await page.innerText('body').catch(() => '')).slice(0, 120).replace(/\s+/g, ' '))
  await browser.close()
  process.exit(3)
}
console.log('recording')
await new Promise(resolve => process.stdin.on('data', d => { if (String(d).includes('stop')) resolve() }))
process.stdin.pause()
// 运行结束后页面还要几秒才把最后的回复和产物卡渲染出来：等到产物卡出现、「努力工作中」消失再停，最多 45 s；
// 等不到就重新载入会话页（推送丢失时从 chat.history 拉），再等一次
const settled = () => page.waitForFunction(() => !!document.querySelector('.file-card') && !(document.body?.innerText || '').includes('努力工作中'),
  null, { timeout: 45000 }).then(() => true, () => false)
let done = await settled()
if (!done) { await page.reload({ waitUntil: 'domcontentloaded' }); done = await settled() }
console.log('settled ' + done)
await page.evaluate(() => { const el = document.querySelector('.file-card'); el?.scrollIntoView({ block: 'end' }) }).catch(() => {})
await page.waitForTimeout(2500)
await page.screenshot({ path: poster })
const video = page.video()
await context.close()
console.log('video ' + await video.path())
await browser.close()
process.exit(0)
