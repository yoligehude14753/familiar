// 干什么：锁住从设置打开产物时的全幅预览高度，避免 set-pane 截断百分比高度后 iframe 退回 320px。
// 怎么跑：web/test/run_all.sh artifactView。
// 需要：只读 ArtifactView/CSS；本机有 Chromium 时额外量一次真实布局。
import './env-stub'
import { test } from 'node:test'
import { forward, forwardNote } from '../src/lib/artifactShare'
import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { homedir, tmpdir, userInfo } from 'node:os'
import { join, resolve } from 'node:path'
import { spawnSync } from 'node:child_process'

const web = existsSync('src/pages/ArtifactView.tsx') ? resolve('.') : resolve('web')
const source = readFileSync(join(web, 'src/pages/ArtifactView.tsx'), 'utf8')
const styles = readFileSync(join(web, 'src/styles.css'), 'utf8')
const settings = readFileSync(join(web, 'src/components/settings.css'), 'utf8')
const minHeight = /const FULL_PREVIEW_STYLE = \{ minHeight: '([^']+)' \}/.exec(source)?.[1]

test('产物转发保留缺少对外地址的原因，带版本时也不会转发缓存中的旧地址', async () => {
  for (const opts of [undefined, { expectedSha256: 'current' }, { presentationId: 'card' }]) {
    for (const rejected of [true, false]) {
      let requests = 0
      const c = { request: async <T>(method: string, params?: Record<string, unknown>) => {
        requests++
        assert.equal(method, 'artifacts.share')
        assert.equal(params?.link, true)
        assert.equal(params?.expected_sha256, opts?.expectedSha256)
        assert.equal(params?.presentation_id, opts?.presentationId)
        if (rejected) throw { code: 'no_public_base' }
        return { ok: false, error: 'no_public_base' } as T
      } }
      const result = await forward(c, 'art', '产物', opts && 'https://example.test/old', opts)
      assert.equal(requests, 1)
      assert.equal(result, 'no_public_base')
      assert.deepEqual(forwardNote(result), { text: '这台设备还没有可分享的链接', tone: 'bad' })
    }
  }
  assert.match(source, /forwardNote\(r\)/)
})

test('当前预览和历史版本的全幅内容都有明确桌面高度', () => {
  assert.equal(minHeight, 'min(720px, calc(100dvh - 180px))')
  assert.equal(source.match(/style=\{column \? undefined : FULL_PREVIEW_STYLE\}/g)?.length, 2)
})

const chromeCandidates = [
  process.env.CHROME,
  join(homedir(), 'Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell'),
  join(userInfo().homedir, 'Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell'),
  join(homedir(), '.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell'),
  join(userInfo().homedir, '.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell'),
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/usr/bin/chromium-browser',
].filter((path): path is string => !!path)
const chrome = chromeCandidates.find((path) => existsSync(path))

test('srcdoc 提前 load 不被 effect 清零，漏发 load 只接受自己的就绪消息', { skip: !chrome }, () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-artifact-frame-'))
  try {
    const bundle = spawnSync(process.execPath, [join(web, 'node_modules/rolldown/bin/cli.mjs'),
      'test/artifactFrameProbe.tsx', '--file', join(dir, 'probe.js'), '--platform', 'browser', '--format', 'iife',
      '--inlineDynamicImports', '--module-types', '.css=empty', '--define', 'process.env.NODE_ENV="development"'],
    { cwd: web, encoding: 'utf8' })
    assert.equal(bundle.status, 0, bundle.stderr)
    const file = join(dir, 'probe.html')
    writeFileSync(file, '<!doctype html><body><script>var __PAM_LOCALE__="zh"</script><script src="./probe.js"></script>')
    const run = spawnSync(chrome, ['--headless', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
      `--user-data-dir=${join(dir, 'profile')}`, '--virtual-time-budget=2000', '--dump-dom', `file://${file}`],
    { encoding: 'utf8', timeout: 30000, maxBuffer: 4 * 1024 * 1024 })
    assert.equal(run.status, 0, run.stderr)
    assert.match(run.stdout, /<body data-parsed="all"/, '三个沙箱都应在正文解析后发出就绪消息')
    assert.match(run.stdout, /<title>\[true,true,false\]<\/title>/, run.stderr + run.stdout.slice(0, 350))
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('手机历史版本保留预览和下载空间，恢复提示及撤销按钮各自不折行', { skip: !chrome }, () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-version-layout-'))
  try {
    const file = join(dir, 'version.html')
    writeFileSync(file, `<!doctype html><html><head><style>${styles}\n${settings}</style></head><body>
      <main class="page" style="height:calc(100dvh - 33px - 56px)"><div class="page-anim"><div class="set-pane">
        <div class="ap-page av-page one"><header class="ap-top"><button class="icon-btn ap-round"></button></header>
          <section class="av-pane"><div class="av-pane-head"><span class="t-caption">第 1 版</span>
            <div class="av-acts"><button class="btn">下载这一版</button></div></div>
            <div class="ap-body full" style="min-height:${minHeight}"><div class="ap-stage"><iframe class="ap-frame html"></iframe></div></div>
          </section>
        </div></div></div></main>
      <script>const page = document.querySelector('.page'), button = document.querySelector('.av-acts button')
        const box = button.getBoundingClientRect(), frame = document.querySelector('iframe').getBoundingClientRect()
        const layout = [page.scrollHeight === page.clientHeight, frame.height > 500, frame.bottom <= box.top,
          box.bottom <= page.getBoundingClientRect().bottom, document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2) === button]
        document.body.insertAdjacentHTML('beforeend', '<div class="toast-pane"><div class="toast ok" style="animation:none"><svg class="ico" width="16" height="16"></svg><span>已恢复为第 2 版</span><button class="toast-act">撤销</button></div></div>')
        const toast = document.querySelector('.toast'), undo = toast.querySelector('button')
        const lines = el => { const range = document.createRange(); range.selectNodeContents(el); return range.getClientRects().length }
        const rect = toast.getBoundingClientRect()
        document.title = JSON.stringify({ layout, lines: [lines(toast.querySelector('span')), lines(undo)],
          fits: rect.left >= 16 && rect.right <= innerWidth - 16 && toast.scrollWidth <= toast.clientWidth })
      </script></body></html>`)
    const run = spawnSync(chrome, ['--headless', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
      `--user-data-dir=${join(dir, 'profile')}`, '--window-size=393,851', '--dump-dom', `file://${file}`],
      { encoding: 'utf8', timeout: 30000, maxBuffer: 4 * 1024 * 1024 })
    assert.equal(run.status, 0, run.stderr)
    const result = JSON.parse(run.stdout.match(/<title>([^<]+)<\/title>/)![1])
    assert.deepEqual(result.layout, [true, true, true, true, true])
    assert.deepEqual(result.lines, [1, 1])
    assert.equal(result.fits, true)
  } finally { rmSync(dir, { recursive: true, force: true }) }
})

test('设置包装下桌面 iframe 不再退回 320px', { skip: !chrome }, () => {
  assert.ok(minHeight)
  const dir = mkdtempSync(join(tmpdir(), 'familiar-artifact-view-'))
  try {
    const file = join(dir, 'layout.html')
    writeFileSync(file, `<!doctype html><html><head><style>${styles}\n${settings}</style></head><body>
      <main class="page" style="height:100dvh"><div class="page-anim"><div class="set-pane">
        <div class="ap-page"><header class="ap-top"></header>
          <div class="ap-body full" style="min-height:${minHeight}"><div class="ap-stage"><iframe class="ap-frame html"></iframe></div></div>
        </div>
      </div></div></main>
      <script>const box = selector => document.querySelector(selector).getBoundingClientRect();
        document.title = JSON.stringify({ viewport: innerHeight, page: box('.ap-page').height, stage: box('.ap-stage').height, frame: box('.ap-frame').height });</script>
    </body></html>`)
    const run = spawnSync(chrome, ['--headless', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
      `--user-data-dir=${join(dir, 'profile')}`, '--window-size=1440,900', '--dump-dom', `file://${file}`],
      { encoding: 'utf8', timeout: 30000, maxBuffer: 4 * 1024 * 1024 })
    assert.equal(run.status, 0, run.stderr)
    const found = run.stdout.match(/<title>([^<]+)<\/title>/)
    assert.ok(found, run.stderr)
    const result = JSON.parse(found[1]) as { viewport: number; page: number; stage: number; frame: number }
    assert.ok(result.stage >= 600, JSON.stringify(result))
    assert.ok(result.frame >= 600, JSON.stringify(result))
    assert.ok(result.page > result.frame, JSON.stringify(result))
    assert.ok(result.page <= result.viewport, JSON.stringify(result))
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})
