// 干什么：CORE-105 —— 消息操作栏只剩一个「⋯」（components/MessageActions 的 .msg-rail），
//   所以 --msg-rail-w 不该再按三颗按钮的 88px 预留：它参与 --bubble-max 的 calc(100% - var(--msg-rail-w))，
//   多扣的每一像素都是气泡白少了的一截。这里钉住：① 收紧后的取值与单按钮实测宽的关系；
//   ② 触屏为图标留足横向点击区；③ --bubble-max 的公式没被绕开；④ 这个量只活在 styles.css 里（JS/TS 不按数值读它）。
// 怎么跑：bash test/run_all.sh msgRail
// 需要：只读仓库里的文件，不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const root = existsSync(resolve('src/styles.css')) ? resolve('.') : resolve('web')
const read = (f: string) => readFileSync(resolve(root, f), 'utf8')
const css = read('src/styles.css')
const chatCss = read('src/pages/chat.css')
const walk = (d: string): string[] => readdirSync(resolve(root, d), { withFileTypes: true }).flatMap((e) => {
  if (e.isDirectory()) return walk(`${d}/${e.name}`)
  return /\.(ts|tsx|css)$/.test(e.name) ? [`${d}/${e.name}`] : []
})

/** 取变量值（px）；缺了就报清楚是哪个变量 */
const px = (name: string, s = css) => {
  const m = new RegExp(`--${name}:\\s*(\\d+)px`).exec(s)
  assert.ok(m, `styles.css 里缺 --${name}: <n>px`)
  return Number(m![1])
}

test('--msg-rail-w 收紧到单颗「⋯」的宽度，不再是三按钮时代的 88', () => {
  const w = px('msg-rail-w')
  assert.equal(w, 36)
  assert.ok(w < 88, '88 = 3×24 点击区 + 左右 8 间距，是按三颗按钮预留的旧值')
  // 桌面（chat.css 里 hover: hover + pointer: fine + ≥761）：28 点击区 + 4 间距 = 32，预留不能比它小
  const btn = Number(/\.chat \.msg-rail \.icon-btn \{ width: (\d+)px/.exec(chatCss)?.[1])
  const gap = Number(/\.chat \.msg-rail \{ margin-inline: (\d+)px 0; \}/.exec(chatCss)?.[1])
  assert.equal(btn, 28, 'chat.css 里桌面那颗 ··· 的点击区')
  assert.equal(gap, 4)
  assert.ok(w >= btn + gap, `预留 ${w} 不能小于桌面实测占用 ${btn + gap}`)
})

test('基础样式里那颗 ··· 的宽度没被顺手改大（24 点击区 + 左右 8 间距 = 40，仍由上面的预留覆盖大半）', () => {
  assert.match(css, /\.msg-rail \.icon-btn \{ width: 24px; height: 24px;/)
  assert.match(css, /\.msg-rail \{ display: flex; gap: 0; flex: none; margin-inline: 8px;/)
  assert.ok(px('msg-rail-w') > 24, '至少要比一颗按钮的点击区宽')
})

test('触屏两种气泡都在原行保留 44px 点击区和横屏列间距，收起时不拦截点击', () => {
  assert.match(css, /@media \(hover: none\) \{ :root \{ --msg-rail-w: 48px; \} \}/)
  assert.match(css, /\.msg-rail \{[^}]*opacity: 0; pointer-events: none;/)
  assert.match(css, /\.msg-rail\.open, \.msg-rail\.revealed \{ opacity: 1; pointer-events: auto;/)
  assert.match(css, /\.msg-rail \.icon-btn \{ width: 44px; height: 44px;/)
  assert.doesNotMatch(css, /message-action-label|\.msg\.assistant \.bubble-row \{ flex-direction: column|\.msg\.user \.msg-rail \{ display: none/)
})

test('--bubble-max 仍然按操作栏宽扣（气泡变宽来自这里，不是别处偷偷改了上限）', () => {
  assert.match(css, /:root \{ --bubble-max: min\(var\(--bubble-max-base\), calc\(100% - var\(--msg-rail-w\)\)\); \}/)
  // 用户 / agent 两种气泡都吃同一个 --bubble-max
  assert.match(css, /\.bubble-wrap \{[^}]*max-width: var\(--bubble-max\)/)
  assert.match(css, /\.msg\.assistant \.bubble-row:not\(\.wide\) > \.bubble-wrap \{ max-width: min\(var\(--bubble-max\), 545px\)/)
})

test('--msg-rail-w 只活在 styles.css：JS/TS 里没有按数值读它（也就没有第二处 88）', () => {
  const hits = walk('src').filter((f) => !f.endsWith('.css') && read(f).includes('msg-rail-w'))
  assert.deepEqual(hits, [], `这些 TS/TSX 读了 --msg-rail-w：${hits.join('、')}`)
  const defined = (css.match(/--msg-rail-w/g) ?? []).length
  assert.equal(defined, 3, '定义 1 处 + 触屏覆盖 1 处 + --bubble-max 里 var() 引用 1 处')
})
