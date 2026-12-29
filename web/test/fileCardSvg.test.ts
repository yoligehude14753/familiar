// 检查聊天 SVG 卡的鉴权路径、不可用状态、文件名和预览入口。
// 跑法：bash web/test/run_all.sh fileCardSvg
// 依赖：web/node_modules 和无头 Chromium（可通过 CHROME 指定）。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir, userInfo } from 'node:os'
import { join, resolve } from 'node:path'
import { openKind, svgPreviewPath, type FileInfo } from '../src/components/FileCard'

const file: FileInfo = {
  artifact_id: 'art_1', name: '鹈鹕骑自行车.svg', title: '鹈鹕骑自行车', ext: 'svg',
  type: 'image', viewer: 'image', url: '/v1/artifacts/art_1/file', mtime: 123, size: 3986,
}

test('SVG 预览路径保留版本参数，去掉登录令牌，交给图片换票', () => {
  assert.equal(svgPreviewPath(file), '/v1/artifacts/art_1/file?inline=1&v=123')
  assert.equal(svgPreviewPath({ ...file, ext: 'SVG', url: file.url + '?sha256=abc&access_token=secret' }),
    '/v1/artifacts/art_1/file?sha256=abc&inline=1&v=123')
  assert.equal(openKind(file), 'preview')
})

test('删除、缺失、无有效产物地址、其他格式都不加载 SVG 预览', () => {
  for (const change of [
    { deleted: 1 }, { missing: true }, { size: 0, mtime: 0 }, { url: '' }, { url: 'https://example.org/drawing.svg' },
    { url: '/v1/artifacts/art_2/file' }, { artifact_id: undefined }, { ext: 'pdf' }, { ext: 'txt' },
  ]) assert.equal(svgPreviewPath({ ...file, ...change }), '')
})

test('图片只使用换票结果，加载失败移除预览并保留标题、类型和菜单', () => {
  const web = resolve(existsSync('src/components/FileCard.tsx') ? '.' : 'web')
  const chrome = [process.env.CHROME,
    join(userInfo().homedir, 'Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell'),
    join(userInfo().homedir, '.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell'),
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/chromium', '/usr/bin/google-chrome',
  ].find((path): path is string => !!path && existsSync(path))
  assert.ok(chrome, '请通过 CHROME 指定无头 Chromium')
  const dir = mkdtempSync(join(tmpdir(), 'file-card-svg-'))
  try {
    const entry = join(dir, 'probe.js')
    writeFileSync(entry, `
      import {createElement as h} from '${web}/node_modules/react/index.js'
      import {createRoot} from '${web}/node_modules/react-dom/client.js'
      import {CoreCtx} from '${web}/src/lib/core'
      import {FileCard} from '${web}/src/components/FileCard'
      const src = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="4" height="3"/>')
      const client = {httpUrl: p => p, usesRelayHttp: () => false, ticketSrc: async path => {
        if (document.querySelector('.file-card img')) throw Error('请求过早')
        document.body.dataset.path = path
        return src
      }}
      document.addEventListener('load', e => {
        const img = e.target
        if (!(img instanceof HTMLImageElement) || img.src !== src) return
        document.title = img.alt + '/' + img.naturalWidth
        img.dispatchEvent(new Event('error'))
      }, true)
      createRoot(document.getElementById('root')).render(h(CoreCtx.Provider, {value: client}, h(FileCard, {d: ${JSON.stringify(file)}})))
    `)
    const bundle = spawnSync(process.execPath, [join(web, 'node_modules/rolldown/bin/cli.mjs'), entry,
      '--file', join(dir, 'card.js'), '--platform', 'browser', '--format', 'iife', '--inlineDynamicImports',
      '--module-types', '.css=empty', '--define', 'process.env.NODE_ENV="production"'], { cwd: web, encoding: 'utf8' })
    assert.equal(bundle.status, 0, bundle.stderr)
    const page = join(dir, 'index.html')
    writeFileSync(page, '<!doctype html><meta charset="utf-8"><div id="root"></div><script>var __PAM_LOCALE__="zh"</script><script src="card.js"></script>')
    const run = spawnSync(chrome, ['--headless', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
      `--user-data-dir=${dir}/profile`, '--virtual-time-budget=2000', '--dump-dom', `file://${page}`], { encoding: 'utf8', timeout: 30000 })
    assert.equal(run.status, 0, run.stderr)
    const html = run.stdout
    assert.match(html, /data-path="\/v1\/artifacts\/art_1\/file\?inline=1&amp;v=123"/)
    assert.match(html, /<title>鹈鹕骑自行车\.svg\/4<\/title>/)
    assert.doesNotMatch(html, /<img|file-svg-preview|<object|<iframe/)
    assert.match(html, /class="file-open"/)
    assert.match(html, />鹈鹕骑自行车\.svg</)
    assert.match(html, />SVG</)
    assert.match(html, /aria-label="更多"/)
  } finally { rmSync(dir, { recursive: true, force: true }) }
})
