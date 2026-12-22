// 干什么：英文构建的文案替换（i18n-transform.mjs，vite 插件同一份）不能有「悄悄漏换」的写法：
//   ① t(cond ? '甲' : '乙') 两个分支都要换；② t(变量) / t(表[键]) 构建换不了，源码里不许有（要把中文写进 t('…') 字面量里再按键取）；
//   ③ 带汉字的模板字符串放进 t() 也换不了。旧的覆盖测试和构建用同一条「t( 后紧跟单引号」的正则，这三种写法两边都看不见，英文版就直接露中文。
// 怎么跑（web/ 下）：npx rolldown test/i18nTransform.test.ts --file /tmp/i18nTransform.test.mjs --platform node && node --test --test-force-exit /tmp/i18nTransform.test.mjs
// 需要：web/node_modules；不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { en } from '../src/i18n/en'
import { scanI18n, translateCode } from '../i18n-transform.mjs'

const CJK = /[\u4e00-\u9fff]/
const dict = { 甲: 'A', 乙: 'B', '「{0}」': '"{0}"' }

test('三元分支里的两个字面量都换，条件里的字面量不动', () => {
  const m = new Set<string>()
  const out = translateCode(`x = t(ok === 'zh' ? '甲' : '乙', 1); y = tr('甲')`, dict, m)
  assert.equal(out, `x = t(ok === 'zh' ? "A" : "B", 1); y = tr("A")`)
  assert.equal(m.size, 0)
})

test('整个参数是单个字面量时不带汉字的键也换，表里没有的记缺失并保持原样', () => {
  const m = new Set<string>()
  const out = translateCode(`a = t('「{0}」', n); b = t('没有这句'); c = t('plain')`, dict, m)
  assert.equal(out, `a = t("\\"{0}\\"", n); b = t('没有这句'); c = t('plain')`)
  assert.deepEqual([...m].sort(), ['plain', '没有这句'])
})

test('嵌套 t(a ? t(甲) : 乙) 每个字面量只换一次；t 不是函数调用的写法（.t( / 变量名里带 t）不碰', () => {
  const out = translateCode(`t(f ? t('甲') : '乙'); obj.t('甲'); const at = cart('乙')`, dict)
  assert.equal(out, `t(f ? t("A") : "B"); obj.t('甲'); const at = cart('乙')`)
})

test('注释和字符串里的 // 不影响扫描：注释里写的 t() 不算调用，URL 里的 // 不吞掉后面的代码', () => {
  const calls = scanI18n(`// 不经 t()\n/* t(x) */ a = t('甲'); u = 'https://a.b'; b = t(m[k])`)
  assert.equal(calls.length, 2)
  assert.equal(calls[0].literals[0].key, '甲')
  assert.equal(calls[1].dynamic, true)
})

test('扫描：变量参数记为 dynamic，带汉字的模板字符串记为 unsupported', () => {
  const [a, b, c] = scanI18n('t(MAP[k]); t(`你好${x}`); t("甲")')
  assert.equal(a.dynamic, true)
  assert.equal(b.unsupported, true)
  assert.equal(c.dynamic, false)
  assert.equal(c.literals[0].key, '甲')
})

function sources(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((d) => {
    const p = path.join(dir, d.name)
    if (d.isDirectory()) return p.endsWith(path.join('src', 'i18n')) ? [] : sources(p)
    return /\.tsx?$/.test(d.name) && !p.endsWith(path.join('lib', 'i18n.ts')) ? [p] : []
  })
}

const lineOf = (code: string, at: number) => code.slice(0, at).split('\n').length

test('源码里每个 t() / tr() 的汉字字面量（含三元分支）英文表都有', () => {
  const dictAll = en as Record<string, string>
  const missing: string[] = []
  for (const f of sources('src')) {
    const code = fs.readFileSync(f, 'utf8')
    for (const c of scanI18n(code)) for (const l of c.literals) if (CJK.test(l.key) && !(l.key in dictAll)) missing.push(`${f}:${lineOf(code, c.at)} ${l.key}`)
  }
  assert.deepEqual(missing, [])
})

test('源码里没有构建换不了的 t()：不传字面量的变量调用、带汉字的模板字符串', () => {
  const bad: string[] = []
  for (const f of sources('src')) {
    const code = fs.readFileSync(f, 'utf8')
    for (const c of scanI18n(code)) {
      if (c.dynamic || c.unsupported) bad.push(`${f}:${lineOf(code, c.at)} ${code.slice(c.at, code.indexOf('\n', c.at)).trim().slice(0, 90)}`)
    }
  }
  // 数据本来就是别处给的（预设模型名由 Core 下发，t() 只是原样透传）：只许这一处
  assert.deepEqual(bad.filter((x) => !/Models\.tsx:\d+ t\(p\.name\)/.test(x) && !/Models\.tsx:\d+ const presetName/.test(x)), [])
})
