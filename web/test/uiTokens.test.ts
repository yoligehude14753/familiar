// 干什么：样式层的几条硬规矩：z-index 只用档位变量、toast 高于启动/整页状态层、菜单焦点可见、开关全应用只有一个实现、主包不静态引用重页面。
// 怎么跑：web/node_modules/.bin/rolldown web/test/uiTokens.test.ts --file /tmp/pam-uiTokens.test.cjs --platform node --format cjs && node --test /tmp/pam-uiTokens.test.cjs
// 需要：只读仓库里的文件，不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const root = existsSync(resolve('src/styles.css')) ? resolve('.') : resolve('web')
const read = (f: string) => readFileSync(resolve(root, f), 'utf8')
const css = read('src/styles.css')
const z = (name: string) => Number(new RegExp(`--z-${name}:\\s*(\\d+)`).exec(css)?.[1])

test('z-index 档位：toast 在启动/整页状态层之上，侧栏、菜单、浮层依次抬高', () => {
  assert.ok(z('toast') > z('boot'), 'toast 必须高于 boot')
  assert.ok(z('boot') > z('ctx') && z('ctx') > z('side') && z('side') > z('palette') && z('palette') > z('float') && z('float') > z('menu') && z('menu') > z('sticky'))
  assert.ok(!/z-index:\s*(99999|100000)\b/.test(css), '不再写死 99999 / 100000')
})

test('菜单项的键盘焦点有可见轮廓（不再 outline:none）', () => {
  assert.match(css, /\.menu button:focus-visible\s*\{\s*outline:\s*2px solid/)
  assert.match(css, /\.msg-menu \[role=menuitem\]:focus-visible\s*\{\s*outline:\s*2px solid/)
  assert.ok(!/\.menu button:hover, \.menu button:focus \{[^}]*outline:\s*none/.test(css))
})

test('开关只有一个实现：role=switch 的内联按钮只出现在 components/ui.tsx', () => {
  const walk = (d: string): string[] => readdirSync(resolve(root, d), { withFileTypes: true }).flatMap((e) => e.isDirectory() ? walk(`${d}/${e.name}`) : e.name.endsWith('.tsx') ? [`${d}/${e.name}`] : [])
  const hits = walk('src').filter((f) => /role="switch"/.test(read(f)))
  assert.deepEqual(hits, ['src/components/ui.tsx'])
})

test('主包（App 外壳与聊天卡）不静态引用产物预览页、点子详情页、搜索页、记忆页', () => {
  const heavy = /from '(\.\.?\/)+(pages\/)?(ArtifactView|IdeaDetail|Search|Memory)'/
  for (const f of ['src/App.tsx', 'src/components/Cards.tsx', 'src/components/FileCard.tsx', 'src/components/ChatMedia.tsx', 'src/components/AgentPanel.tsx', 'src/components/WidgetCards.tsx', 'src/components/PlanSection.tsx', 'src/components/FeedOutputActions.tsx', 'src/components/ArchiveList.tsx', 'src/components/DiscoveryWindow.tsx']) {
    assert.ok(!heavy.test(read(f)), `${f} 不该静态引用重页面`)
  }
})

test('首屏体积预算文件存在且合理', () => {
  const b = JSON.parse(read('bundle_budget.json')) as { critical_gzip_kb: number }
  assert.ok(b.critical_gzip_kb > 0 && b.critical_gzip_kb <= 400)
})
