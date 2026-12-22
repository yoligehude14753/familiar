// 干什么：「买一台云主机」的链接（T-331）：站点上真有 /hosting 这一页（site/public/hosting.html，Worker 路由和缓存头都配了），中英文案齐。
//   0.6.1-beta6 统一登录之后，首启只剩「安装 / 扫码 + 万能粘贴框 + 加入链接」，Android 与 macOS 的首启页不再摆这个入口（各自的重写里删掉了）；
//   Web 把它留在「我有 Linux 服务器」那一页的底部，作为没有机器的人的兜底出口。所以这里钉的是：站点页还在、Web 仍指向同一个地址、
//   三端都不许再留已经删掉的 /buy-server 旧路径。
// 怎么跑（web/ 下）：npx rolldown test/hostingLink.test.ts --file /tmp/hostingLink.test.mjs --platform node && node --test /tmp/hostingLink.test.mjs
// 需要：web/node_modules；只读仓库里的文件。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { routeOf } from '../../site/worker.js'

// 站点上的唯一地址（site/public/hosting.html 与 web 的 rebaseSite 都指它）
const hostingUrl = 'https://familiar.yoliyoli.uk/hosting'
const read = (p: string) => readFileSync('../' + p, 'utf8')

test('站点有 /hosting 页：路由、去尾斜杠、不缓存，中英两份文案', () => {
  assert.ok(existsSync('../site/public/hosting.html'))
  const html = read('site/public/hosting.html')
  const keys = (lang: 'zh' | 'en') => [...html.split(`  ${lang}: {`)[1].split('\n  }')[0].matchAll(/(\w+): '/g)].map((m) => m[1]).sort()
  assert.deepEqual(keys('zh'), keys('en'))
  for (const k of [...html.matchAll(/data-t(?:-html)?="(\w+)"/g)].map((m) => m[1])) assert.ok(keys('zh').includes(k), k)
  assert.match(read('site/wrangler.jsonc'), /"familiar\.yoliyoli\.uk\/(hosting|\*)"/)
  assert.match(read('site/worker.js'), /SITE_EXACT = new Set\(\[[^\]]*'\/hosting'/)
  assert.match(read('site/public/_redirects'), /^\/hosting\/ \/hosting 301$/m)
  assert.match(read('site/public/_headers'), /^\/hosting\n  Cache-Control: no-cache$/m)
})

test('Web 的「买一台云主机」仍指向 /hosting（首启极简化后只剩这一处入口）', () => {
  assert.ok(read('web/src/components/FirstOpen.tsx').includes(`rebaseSite('${hostingUrl}')`))
})

test('三端都不许再留已经删掉的 /buy-server 旧路径', () => {
  for (const p of ['web/src/components/FirstOpen.tsx', 'android/app/src/main/res/values/strings_first_open.xml',
    'android/app/src/global/res/values/strings_first_open.xml', 'macos/Sources/PamMac/FirstOpenView.swift']) {
    assert.ok(!read(p).includes('/buy-server'), p + ' 还留着 /buy-server')
  }
})

test('Android / macOS 的首启不再摆这个入口（各自重写成扫码 / 安装 + 万能粘贴框）', () => {
  assert.ok(!read('android/app/src/main/res/values/strings_first_open.xml').includes(hostingUrl))
  assert.ok(!read('macos/Sources/PamMac/FirstOpenView.swift').includes(hostingUrl))
})
