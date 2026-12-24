// 干什么：src 里每一句 t('中文') / tr('中文') 在 src/i18n/en.ts 里都有英文。英文构建遇到缺的只警告、原样显示中文，这条让它在测试里就不过。
//         扫的是全部源文件（不只是构建打进去的），没人用的页面要么删、要么补英文。
// 怎么跑（web/ 下）：npx rolldown test/i18nCoverage.test.ts --file /tmp/i18nCoverage.test.mjs --platform node && node --test --test-force-exit /tmp/i18nCoverage.test.mjs
// 需要：web/node_modules；不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { en } from '../src/i18n/en'

/** 和 vite.config.ts 的 i18n 插件同一个正则：构建期替换的就是这些 */
const LIT = /(?<![\w$.])(t|tr)\(('(?:[^'\\\n]|\\.)*')/g
const CJK = /[\u4e00-\u9fff]/

function sources(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((d) => {
    const p = path.join(dir, d.name)
    if (d.isDirectory()) return p.endsWith(path.join('src', 'i18n')) ? [] : sources(p)
    return /\.tsx?$/.test(d.name) && !p.endsWith(path.join('lib', 'i18n.ts')) ? [p] : []
  })
}

test('界面上每一句中文都有英文', () => {
  const dict = en as Record<string, string>
  const missing: string[] = []
  for (const f of sources('src')) {
    for (const m of fs.readFileSync(f, 'utf8').matchAll(LIT)) {
      const key: string = new Function('return ' + m[2])()
      if (CJK.test(key) && !(key in dict)) missing.push(`${f}: ${key}`)
    }
  }
  assert.deepEqual(missing, [], `en.ts 缺 ${missing.length} 句`)
})

test('英文表里没有空的译文', () => {
  const empty = Object.entries(en as Record<string, string>).filter(([, v]) => !String(v).trim()).map(([k]) => k)
  assert.deepEqual(empty, [])
})

test('英文表里不含中文汉字或全角中文标点（语言切换器的「中文」除外）', () => {
  const FULLWIDTH = /[，。；：、（）「」『』【】！？]/
  const bad = Object.entries(en as Record<string, string>)
    .filter(([k, v]) => k !== '中文' && (CJK.test(v) || FULLWIDTH.test(v)))
    .map(([k, v]) => `${k} => ${v}`)
  assert.deepEqual(bad, [])
})
