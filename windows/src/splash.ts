// 启动底：窗口一建好就先画的本地一页（不走网络），入口页面加载出来之前用户看到的是它，而不是没有窗口 / 一块白板。
// 入口连不上时换成「暂时连不上，正在重试」那一版（壳每 3 秒换下一个候选入口重试，见 main.ts did-fail-load）。
// 远端入口连着失败 3 轮之后，那一版多两个逃生钮（NEW-05 / BUG-17）：换个地址（回包内分流页重填）、
// 切到这台电脑上的 Familiar（本机核已装就直接去它，没装就去分流页的「在这台电脑上运行」）。地址由 main.ts 的导航守卫接住。
// 页面进程接连崩掉时换成带「重新打开」的那一版（crashed，main.ts render-process-gone）；按钮跳 REOPEN_URL，壳在 will-navigate 里拦下重新加载入口。
// 用法：win.loadURL(splashUrl({ locale: 'zh' }))；测试 test/splash.test.mjs。
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

export const SPLASH_BG = '#fffaf2'

// 重试和崩溃页是 data: 文档，不能依赖网络或已经失效的 Web 入口。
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
/** 逃生钮①回包内分流页重填入口（main.ts：load(FIRST_OPEN_URL)） */
export const CHANGE_ENTRY_URL = 'app://familiar/__change-entry'
/** 逃生钮②切到这台电脑上的 Familiar（main.ts：本机核已装 → 它；没装 → 分流页的「在这台电脑上运行」） */
export const USE_LOCAL_URL = 'app://familiar/__use-local'

export interface SplashOptions {
  locale: string
  retrying?: boolean
  crashed?: boolean
  /** 连不上时的真实原因（例如本机数据目录权限异常无法读取密钥）：有它就替掉笼统的「暂时连不上」 */
  notice?: string | null
  /** 远端入口已经连着失败这么多轮了：给逃生钮。local = 这台电脑上有装好的本机核（能直接切过去） */
  escape?: { rounds: number; local: boolean } | null
}

const esc = (s: string): string => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')

export function splashHtml(o: SplashOptions): string {
  const zh = !o.locale.toLowerCase().startsWith('en')
  const notice = o.retrying && o.notice ? String(o.notice).trim() : ''
  const line = o.crashed ? (zh ? '这个页面出了问题，我没能把它打开。' : 'Something went wrong with this page and I couldn\u2019t open it.')
    : o.retrying ? (notice || (zh ? '暂时连不上 Familiar，正在重试…' : 'Can\u2019t reach Familiar right now. Retrying…')) : (zh ? '正在打开…' : 'Opening…')
  const buttons = o.crashed
    ? `<a class="btn" href="${REOPEN_URL}">${zh ? '重新打开' : 'Reopen'}</a>`
    : o.retrying && o.escape
      // 一直连不上就别再干等：换地址要用户自己填，切本机 Familiar 是这台电脑上已经装好的那个
      ? `<p class="hint" role="status">${zh ? `已经试了 ${o.escape.rounds} 次，还是连不上。` : `Tried ${o.escape.rounds} times and still can\u2019t connect.`}</p>`
        + `<a class="btn" href="${CHANGE_ENTRY_URL}">${zh ? '换个地址' : 'Use another address'}</a>`
        + (o.escape.local ? `<a class="btn" href="${USE_LOCAL_URL}">${zh ? '切到这台电脑上的 Familiar' : 'Switch to Familiar on this computer'}</a>` : '')
      : ''
  return `<!doctype html><html lang="${zh ? 'zh-CN' : 'en'}"><head><meta charset="utf-8"><title>Familiar</title><style>${shellPageStyle}</style></head><body>${miliMark()}<h1>Familiar</h1><p role="${o.crashed || notice ? 'alert' : 'status'}">${esc(line)}</p>${buttons}</body></html>`
}

export const splashUrl = (o: SplashOptions): string => 'data:text/html;charset=utf-8,' + encodeURIComponent(splashHtml(o))
