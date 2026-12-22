// 首屏关键路径体积：读构建产物（dist）的 index.html，把入口脚本 + modulepreload 的脚本 + 样式表各自 gzip 后加总，和预算比。
// 为什么：页面切换与加载审计 G9-02（首屏 1388 KB raw / 423 KB gzip）；预算写在 web/bundle_budget.json，超了退出码 1。
// 怎么跑（web/ 下）：npm run build:zh && node scripts/bundle_size.mjs [dist目录=dist] [--json]   例：vite build --mode zh --outDir /tmp/x && node scripts/bundle_size.mjs /tmp/x
// 需要：已构建的产物；不连 Core。
import fs from 'node:fs'
import path from 'node:path'
import zlib from 'node:zlib'
import { fileURLToPath } from 'node:url'

export function criticalPath(dist) {
  const html = fs.readFileSync(path.join(dist, 'index.html'), 'utf8')
  const refs = [...html.matchAll(/(?:src|href)="\.?\/?([^"]+\.(?:js|css))"/g)].map((m) => m[1])
  const files = [...new Set(refs)]
  let raw = 0, gz = 0
  const rows = files.map((f) => {
    const buf = fs.readFileSync(path.join(dist, f))
    const g = zlib.gzipSync(buf).length
    raw += buf.length; gz += g
    return { file: f, raw: buf.length, gzip: g }
  })
  return { rows, raw, gzip: gz }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2)
  const dist = args.find((a) => !a.startsWith('--')) ?? 'dist'
  const r = criticalPath(dist)
  const budget = JSON.parse(fs.readFileSync(new URL('../bundle_budget.json', import.meta.url), 'utf8'))
  if (args.includes('--json')) console.log(JSON.stringify({ ...r, budget }, null, 2))
  else {
    for (const x of r.rows) console.log(`${String(x.gzip).padStart(8)} gz ${String(x.raw).padStart(8)} raw  ${x.file}`)
    console.log(`首屏关键路径：${(r.raw / 1024).toFixed(0)} KB raw / ${(r.gzip / 1024).toFixed(0)} KB gzip（预算 gzip ≤ ${budget.critical_gzip_kb} KB）`)
  }
  if (r.gzip / 1024 > budget.critical_gzip_kb) { console.error('超出预算'); process.exit(1) }
}
