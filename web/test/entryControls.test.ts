// 干什么：BUG-26 / BUG-37 的样式口径——首开 / 重连页（entry-page）里的成块按钮圆角统一 12px，单行输入框高 44–48px。
//   以前同一页里主按钮是胶囊（.btn 的 999px）、粘贴框按钮又是另一种，输入框 40px 比按钮矮一截（手指点不中、看起来没对齐）。
// 怎么跑（web/ 下）：bash test/run_all.sh entryControls
// 需要：只读仓库里的 CSS，不连 Core、不渲染页面。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const root = existsSync(resolve('src/styles.css')) ? resolve('.') : resolve('web')
const read = (f: string) => readFileSync(resolve(root, f), 'utf8')
const onboarding = read('src/components/onboarding.css')
const styles = read('src/styles.css')

test('BUG-26：首开 / 重连页的成块按钮圆角统一 var(--r-12)，不再和 .btn 的胶囊圆角混着用', () => {
  assert.match(onboarding, /\.entry-page \.btn\.block \{ border-radius: var\(--r-12\); \}/, 'entry-page 里的 .btn.block 用 12px 圆角')
  assert.match(styles, /--r-12: calc\(12px \* var\(--radius-density\)\)/, '圆角走密度变量，别写死 px')
  // 只有 entry-page 这一档被改：别的地方的胶囊按钮照旧
  assert.doesNotMatch(onboarding, /(^|\n)\.btn\.block \{ border-radius: var\(--r-12\); \}/, '不要全局改掉 .btn.block 的圆角')
})

test('BUG-37：单行输入框（.form-input）高在 44–48px 之间，首开粘贴框不再是 40px', () => {
  const m = /\.form-input \{ height: (\d+)px;/.exec(styles)
  assert.ok(m, 'styles.css 里 .form-input 的高度是一处真源')
  const h = Number(m![1])
  assert.ok(h >= 44 && h <= 48, `输入框高 ${h}px 不在 44–48px 这一档`)
  assert.doesNotMatch(styles, /\.form-input \{ height: (?:[0-3]\d)px;/, '不再有低于 44px 的 .form-input 高度')
  assert.match(onboarding, /:is\(\.entry-page, \.frg-card, \.reconnect-box\) \.form-input, \.frg-card \.frg-try \{ font-size: 16px; min-height: 44px; \}/,
    '手机上也不低于 44px（16px 字号防 iOS 放大）')
})
