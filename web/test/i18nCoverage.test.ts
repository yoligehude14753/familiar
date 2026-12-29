// 干什么：src 里每一句 t('中文') / tr('中文') 在 src/i18n/en.ts 里都有英文。英文构建遇到缺的只警告、原样显示中文，这条让它在测试里就不过。
//         扫的是全部源文件（不只是构建打进去的），没人用的页面要么删、要么补英文。
// 怎么跑（web/ 下）：npx rolldown test/i18nCoverage.test.ts --file /tmp/i18nCoverage.test.mjs --platform node && node --test --test-force-exit /tmp/i18nCoverage.test.mjs
// 需要：web/node_modules；不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { en } from '../src/i18n/en'
import { maskComments, translateCode } from '../i18n-transform.mjs'
import defaults from '../src/components/soul/defaults.json'

/** 和 vite.config.ts 的 i18n 插件同一个正则：构建期替换的就是这些 */
const LIT = /(?<![\w$.])(t|tr)\(('(?:[^'\\\n]|\\.)*')/g
const CJK = /[\u4e00-\u9fff]/

test('G8：头像动作、支付字段和设备任务状态有英文，访客年报首屏不夹带中文', () => {
  const labels = Object.values(defaults.mili.states).map(state => state.label)
  assert.deepEqual(labels.map(label => en[label]), [
    'Idle', 'Thinking', 'Focused', 'Working', 'Done', 'Puzzled', 'Reminder', 'Resting', 'Happy', 'Drooling',
  ])
  assert.equal(en['商品'], 'Items')
  assert.equal(en['金额@@pay'], 'Amount')
  assert.equal(en['找人或圈子'], 'Search people or groups')
  const devices = translateCode(fs.readFileSync('src/pages/Devices.tsx', 'utf8'), en)
  const agents = devices.slice(devices.indexOf('function AgentBlock('), devices.indexOf('function TaskBlock('))
  for (const label of ['Idle', 'Busy', 'Offline', '{0} running', '{0} queued']) {
    assert.ok(agents.includes(`t("${label}"`), `设备助手缺少英文状态 ${label}`)
  }
  assert.ok(devices.includes('t("{0} running · {1} queued", running, queued)'))
  assert.doesNotMatch(devices, /From model concurrency|Half of host CPU threads|模型并发|线程数的一半/)
  const pay = translateCode(fs.readFileSync('src/lib/payCard.ts', 'utf8'), en)
  assert.match(pay, /case 'field':[\s\S]*?return tr\("Items"\)[\s\S]*?return tr\("Amount"\)/)
  const shell = fs.readFileSync('annual-report-viewer.html', 'utf8')
  assert.doesNotMatch(shell, CJK)
  assert.match(shell, /<iframe[^>]*aria-labelledby="page-title"/)
})

test('仅在 Android Chromium 上要求键盘调整布局，静态 viewport 可由 WebKit 解析', () => {
  const html = fs.readFileSync('index.html', 'utf8')
  const content = html.match(/<meta name="viewport" content="([^"]+)"/)?.[1]
  assert.equal(content, 'width=device-width, initial-scale=1, viewport-fit=cover')
  const configure = new Function('navigator', 'document', html.match(/<script>([\s\S]*?)<\/script>/)![1])
  for (const userAgent of ['Macintosh AppleWebKit/605.1.15', 'iPhone CriOS/125.0 Safari/604', 'Android 11 Chrome/125.0 Mobile Safari/537.36']) {
    const meta = { content }
    configure({ userAgent }, { querySelector: () => meta })
    assert.equal(meta.content, userAgent.startsWith('Android') ? content + ', interactive-widget=resizes-content' : content)
  }
})

function sources(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((d) => {
    const p = path.join(dir, d.name)
    if (d.isDirectory()) return p.endsWith(path.join('src', 'i18n')) ? [] : sources(p)
    return /\.tsx?$/.test(d.name) && !p.endsWith(path.join('lib', 'i18n.ts')) ? [p] : []
  })
}

test('开发诊断直接用英文，避免中文日志原样进入英文包', () => {
  for (const f of sources('src')) {
    if (f.endsWith('.test.ts')) continue
    const code = maskComments(fs.readFileSync(f, 'utf8'))
    assert.doesNotMatch(code, /\bconsole\.(?:warn|info)\(\s*(['"`])[^\n]*?\p{Script=Han}[^\n]*?\1/u, f)
  }
})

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
