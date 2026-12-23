// 干什么：侧栏搜索位置（W1）结构快照——主聊天侧栏不放搜索（桌面无顶栏，移动端抽屉留关闭），
//   设置域把「← 返回」和置顶搜索固定在顶区 .sb-top，5 组目录独立滚动；App 的 ⌘K 快捷键仍在。
// 怎么跑（web/ 下）：bash test/run_all.sh sidebar
// 需要：只读仓库里的文件，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const rd = (p: string) => readFileSync([resolve('web', p), resolve(p)].find((x) => existsSync(x))!, 'utf8')
const side = () => rd('src/components/Sidebar.tsx')
const topBlock = (src: string) => src.slice(src.indexOf('<div className="sb-top">'), src.indexOf('{dir && <nav className="sb-navigation sb-set-dir'))

test('主聊天（!dir）不渲染搜索：没有 .sb-search，桌面端无空 .sb-top，移动端抽屉仍有关闭按钮', () => {
  const src = side()
  assert.ok(!/\{onSearch && <button className="sb-search/.test(src), '搜索只属于设置域，主聊天不按 onSearch 渲染')
  assert.match(src, /\{\(dir \|\| onNavigate\) && <div className="sb-top">/, '桌面主聊天（!dir && !onNavigate）不渲染空 .sb-top')
  const top = topBlock(src)
  assert.match(top, /\{dir && onSearch && <button className="sb-search/, '搜索按钮仅在设置域且支持 onSearch 时展示')
  assert.match(top, /\{onNavigate && <button className="icon-btn sb-close"/, '移动端抽屉主聊天保留关闭按钮')
  assert.match(top, /\{dir && <button className="sb-row sq sb-set-back"/, '设置域顶栏第一个是返回')
  assert.ok(top.indexOf('sb-set-back') < top.indexOf('sb-search'), '返回在搜索之上，层级清晰')
})

test('设置域顶栏固定：返回在 .sb-top 中，不随 .sb-set-dir 目录滚动', () => {
  const src = side()
  const start = src.indexOf('{dir && <nav className="sb-navigation sb-set-dir')
  const nav = src.slice(start, src.indexOf('</nav>', start))
  assert.ok(nav.length > 0)
  assert.ok(!nav.includes('sb-set-back'), '返回已从可滚动目录移到固定顶区')
  assert.match(nav, /dirSections\.map/)
  const top = topBlock(src)
  assert.match(top, /<button className="sb-row sq sb-set-back" onClick=\{dir\.back\}>/)
})

test('CSS：顶栏 flex:none、返回与搜索占满顶栏整行，Mac 红黄绿灯让位保留', () => {
  const css = rd('src/components/sidebar.css')
  assert.match(css, /\.sidebar > :is\(\.sb-top, \.sb-side-head, \.sb-bottom, \.update-mark\) \{ flex: none; \}/)
  assert.match(css, /\.sidebar \.sb-top > \.sb-set-back, \.sidebar \.sb-top > \.sb-search \{ flex: 1 0 100%; \}/)
  assert.match(css, /\.side-wrap \.sidebar\[data-mac\] \{ padding-top: 52px; \}/)
  assert.match(css, /html\[data-mac-fullscreen\] \.side-wrap \.sidebar\[data-mac\] \{ padding-top: 12px; \}/)
  assert.match(css, /\.sidebar > \.sb-navigation:first-child \{ padding-top: 16px; \}/)
})

test('App.tsx 的 ⌘K / Ctrl+K 命令面板快捷键保留', () => {
  const app = rd('src/App.tsx')
  assert.match(app, /mod && e\.key\.toLowerCase\(\) === 'k' && searchOn/)
})
