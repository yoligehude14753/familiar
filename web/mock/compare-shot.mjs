// 前后对比图：两次 allpages-shot.mjs 的输出目录里同名截图左右拼成一张（左改前、右改后），只拼像素有变化的。
// 用法：PW=/path/to/playwright-core node web/mock/compare-shot.mjs <改前目录> <改后目录> <输出目录> [文件名片段...]
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'

const { chromium } = createRequire(import.meta.url)(process.env.PW || 'playwright-core')
const [before, after, out, ...only] = process.argv.slice(2)
if (!out) { console.error('用法：compare-shot.mjs <改前目录> <改后目录> <输出目录> [文件名片段...]'); process.exit(2) }
fs.mkdirSync(out, { recursive: true })
const files = fs.readdirSync(after).filter((f) => f.endsWith('.png') && fs.existsSync(path.join(before, f)))
  .filter((f) => !only.length || only.some((k) => f.includes(k)))
  .filter((f) => !fs.readFileSync(path.join(before, f)).equals(fs.readFileSync(path.join(after, f))))
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {})
const page = await browser.newPage({ viewport: { width: 1600, height: 900 } })
const src = (p) => `data:image/png;base64,${fs.readFileSync(p).toString('base64')}`
for (const f of files) {
  await page.setContent(`<body style="margin:0;background:#888;font:14px system-ui;color:#fff"><div style="display:flex;gap:8px;padding:8px;align-items:flex-start">
    ${[['改前', before], ['改后', after]].map(([l, d]) => `<figure style="margin:0;flex:1"><figcaption style="padding:4px 0">${l} · ${f}</figcaption><img style="width:100%;display:block" src="${src(path.join(d, f))}"></figure>`).join('')}</div></body>`)
  await page.evaluate(() => Promise.all([...document.images].map((i) => i.decode())))
  await page.locator('body > div').screenshot({ path: path.join(out, f) })
}
await browser.close()
console.log(`对比图 ${files.length} 张 → ${out}`)
