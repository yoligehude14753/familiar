// 干什么：CORE-271 —— 深链 / 旧路由进了关着的功能模块时，「去打开」不能把人送进他进不去的开发者选项：
//   ① 没开开发者模式（lib/devMode 的 localStorage 键 pam.dev 不是 '1'）：文案教「在 设置 › 关于 连点版本号 7 次」，
//      目标改走 settings?p=about；② 已开开发者模式：照旧直达 settings?p=developer，文案不多说一句。
//   两态都真渲染一遍 components/ui 的 ModuleOff（服务端渲染），认目标也认字，并按 devMode 的同一来源切开关。
// 怎么跑：bash test/run_all.sh moduleOff
// 需要：web/node_modules；服务端渲染，不连 Core。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { ModuleOff, moduleOffTarget } from '../src/components/ui'
import { setModuleTable } from '../src/lib/modules'
import { DEV_KEY, isDevMode } from '../src/lib/devMode'

// 模块表先当成已知（空表 = 旧 Core 全开也算已知），不然 ModuleOff 走的是加载中那一支，什么都不画
setModuleTable({})

const text = (html: string) => html.replace(/<[^>]*>/g, '')
const render = () => text(renderToStaticMarkup(h(ModuleOff)))

test('没开开发者模式：教连点版本号 7 次，按钮去「设置 › 关于」而不是开发者选项', () => {
  localStorage.removeItem(DEV_KEY)
  assert.equal(isDevMode(), false, '前提：没开开发者模式')

  assert.deepEqual(moduleOffTarget(), { p: 'about' }, '没开开发者模式直达 developer 是死链（pages/Settings.tsx 的 DevRedirect 会把人弹回关于页）')
  const s = render()
  assert.match(s, /此功能已关闭/)
  assert.match(s, /连点版本号 7 次/, '要说清开发者选项怎么开，否则用户到了关于页也不知道点哪')
  assert.match(s, /去关于页/)
  assert.doesNotMatch(s, /去打开/, '没开开发者选项还写「去打开」，点了照样进不去')
})

test('已开开发者模式：照旧直达 developer，不再多教一遍怎么开', () => {
  localStorage.setItem(DEV_KEY, '1')
  try {
    assert.equal(isDevMode(), true, '前提：已开开发者模式')
    assert.deepEqual(moduleOffTarget(), { p: 'developer' })
    const s = render()
    assert.doesNotMatch(s, /连点版本号/)
    assert.match(s, /去打开/)
  } finally { localStorage.removeItem(DEV_KEY) }
})

test('两态的文案都是成对 i18n 键（en.ts 里有对应英文，不靠回退中文）', () => {
  const en = readEn()
  for (const k of ['去关于页', '可以在「关于 › 开发者选项」的「功能模块」里打开。开发者选项要先在「设置 › 关于」连点版本号 7 次才会出现。']) {
    assert.ok(en[k], `en.ts 缺「${k}」`)
    assert.notEqual(en[k], k)
  }
})

/** 读 en.ts 的键值对（只认单引号字面量：这个字典全是这种写法） */
function readEn(): Record<string, string> {
  const f = [resolve('src/i18n/en.ts'), resolve('web/src/i18n/en.ts')].find((x) => existsSync(x))
  assert.ok(f, '找不到 src/i18n/en.ts')
  const out: Record<string, string> = {}
  for (const m of readFileSync(f, 'utf8').matchAll(/^\s*'((?:\\.|[^'\\])*)':\s*'((?:\\.|[^'\\])*)',$/gm)) out[m[1]] = m[2]
  return out
}
