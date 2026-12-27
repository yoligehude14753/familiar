import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync, writeFileSync, existsSync } from 'node:fs'
import { tmpdir, homedir, userInfo } from 'node:os'
import { join, resolve } from 'node:path'
import { spawnSync } from 'node:child_process'

const root = existsSync('web/src/styles.css') ? resolve('web') : process.cwd()
const css = readFileSync(join(root, 'src/styles.css'), 'utf8')
const chromeCandidates = [
  process.env.CHROME,
  join(homedir(), 'Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell'),
  join(homedir(), '.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell'),
  // 隔离测试把 HOME 指到临时目录：按真实系统账号的家目录再找一次已安装的 headless shell。
  join(userInfo().homedir, '.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell'),
  '/usr/bin/chromium-browser',
].filter((p): p is string => !!p)
const chrome = chromeCandidates.find((p) => existsSync(p)) ?? chromeCandidates[chromeCandidates.length - 1]

for (const [width, height] of [[2000, 1286], [1000, 760], [375, 812]]) {
  for (const [kind, count] of [['main', 0], ['main', 2], ['main', 80], ['side', 2], ['banner', 2]] as const) {
    test(`${width}×${height} ${kind} ${count}条：输入区贴底且消息区独立滚动`, { skip: !existsSync(chrome) }, () => {
      const dir = mkdtempSync(join(tmpdir(), 'familiar-chat-layout-'))
      try {
        const file = join(dir, 'layout.html')
        const top = kind === 'side' ? '<div class="side-title-row">旁聊</div>' : ''
        const banner = kind === 'banner' ? '<button class="browser-banner">浏览器任务</button>' : ''
        const messages = Array.from({ length: count }, (_, i) => `<div class="msg assistant first"><div class="bubble">消息 ${i}</div></div>`).join('')
        writeFileSync(file, `<!doctype html><html><head><style>${css}</style></head><body><div id="root"><div class="shell"><div class="side-wrap"><aside class="sidebar"></aside></div><nav class="nav"></nav><div class="main"><main class="page"><div class="page-anim"><div class="chat">${banner}${top}<div class="thread"><div class="thread-inner">${messages}</div></div><div class="input-area"><div class="composer-wrap"><div class="composer"><textarea rows="1">消息</textarea></div></div></div></div></div></main></div></div></div><script>
          const box = s => document.querySelector(s).getBoundingClientRect();
          const c = box('.chat'), a = box('.input-area'), t = box('.thread');
          const thread = document.querySelector('.thread');
          const result = { bottomGap: c.bottom - a.bottom, threadGap: a.top - t.bottom, threadHeight: t.height, overflow: thread.scrollHeight > thread.clientHeight, viewportOverflow: document.documentElement.scrollHeight > innerHeight };
          document.title = JSON.stringify(result);
        </script></body></html>`)
        const run = spawnSync(chrome, ['--headless', '--disable-gpu', '--no-first-run', '--no-default-browser-check', `--user-data-dir=${join(dir, 'profile')}`, `--window-size=${width},${height}`, '--dump-dom', `file://${file}`], { encoding: 'utf8', timeout: 30000, maxBuffer: 4 * 1024 * 1024 })
        assert.equal(run.status, 0, run.stderr)
        const found = run.stdout.match(/<title>([^<]+)<\/title>/)
        assert.ok(found, run.stderr)
        const result = JSON.parse(found[1])
        assert.ok(Math.abs(result.bottomGap) < 1, JSON.stringify(result))
        assert.ok(Math.abs(result.threadGap) < 1, JSON.stringify(result))
        assert.ok(result.threadHeight > 100, JSON.stringify(result))
        assert.equal(result.viewportOverflow, false)
        assert.equal(result.overflow, count === 80)
      } finally { rmSync(dir, { recursive: true, force: true }) }
    })
  }
}
