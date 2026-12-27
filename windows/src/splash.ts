// 仅在包内前端打不开或连续崩溃时显示，用户点「重新打开」后再加载。
// 验证命令为 npm run build && node --test test/splash.test.mjs。
// 自带图标和样式，不依赖 Web 产物或 Core 网络。
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

export const SPLASH_BG = '#fffaf2'

// 在包内资源缺失时仍能给用户显示重开按钮。
export function miliMark(): string {
  try {
    const png = readFileSync(join(__dirname, '..', 'resources', 'icon.png'))
    return `<img width="76" height="76" alt="" src="data:image/png;base64,${png.toString('base64')}">`
  } catch { return '' } // 不完整的开发包也要能显示重试入口
}

export const shellPageStyle = `
:root{color-scheme:light}
html,body{height:100%;margin:0}
body{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:10px;padding:0 24px;background:${SPLASH_BG};color:#49250f;font:15px/1.5 "Segoe UI","Microsoft YaHei UI",system-ui,sans-serif;-webkit-user-select:none;user-select:none;text-align:center}
img{border-radius:22%;box-shadow:0 5px 16px #96511314}
h1{margin:0;font-size:22px;font-weight:600;letter-spacing:.01em}
p{margin:0;max-width:34em;color:#76573f;font-size:14px}
.btn{margin-top:8px;padding:9px 18px;border-radius:12px;background:#49250f;color:#fff;font-size:14px;font-weight:600;text-decoration:none}
.btn:hover{background:#6d3815}
.btn:focus-visible{outline:2px solid #a6480b;outline-offset:3px}
.btn+.btn{margin-top:0;background:#fbecd9;color:#49250f}
.btn+.btn:hover{background:#f8dfbf}
.hint{font-size:13px}`

export const REOPEN_URL = 'app://familiar/__reopen'
interface SplashOptions { locale: string }

export function splashHtml(o: SplashOptions): string {
  const zh = !o.locale.toLowerCase().startsWith('en')
  const line = zh ? '这个页面出了问题，我没能把它打开。' : 'Something went wrong with this page and I couldn’t open it.'
  const button = `<a class="btn" href="${REOPEN_URL}">${zh ? '重新打开' : 'Reopen'}</a>`
  return `<!doctype html><html lang="${zh ? 'zh-CN' : 'en'}"><head><meta charset="utf-8"><title>Familiar</title><style>${shellPageStyle}</style></head><body>${miliMark()}<h1>Familiar</h1><p role="alert">${line}</p>${button}</body></html>`
}

export const splashUrl = (o: SplashOptions): string => 'data:text/html;charset=utf-8,' + encodeURIComponent(splashHtml(o))
