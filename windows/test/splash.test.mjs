import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readFileSync } from 'node:fs'
import { REOPEN_URL, SPLASH_BG, splashHtml, splashUrl } from '../dist/splash.js'

test('the splash is a self-contained local page: a data URL with no network references', () => {
  const url = splashUrl({ locale: 'zh' })
  assert.ok(url.startsWith('data:text/html;charset=utf-8,'))
  const html = decodeURIComponent(url.slice(url.indexOf(',') + 1))
  assert.equal(html, splashHtml({ locale: 'zh' }))
  const icon = readFileSync(new URL('../resources/icon.png', import.meta.url)).toString('base64')
  assert.ok(html.includes(`src="data:image/png;base64,${icon}"`))
  assert.doesNotMatch(html, /https?:\/\/|<script|<link|<img[^>]*src="(?!data:image\/png;base64,)|prefers-color-scheme/i)
  assert.equal(SPLASH_BG, '#fffaf2')
  assert.ok(html.includes(`background:${SPLASH_BG}`))
})

test('wording follows the UI language; a failed entry says it is retrying', () => {
  assert.ok(splashHtml({ locale: 'zh' }).includes('正在打开…'))
  assert.ok(splashHtml({ locale: 'en-US' }).includes('Opening…'))
  assert.ok(splashHtml({ locale: 'zh', retrying: true }).includes('暂时连不上 Familiar，正在重试…'))
  assert.ok(splashHtml({ locale: 'en', retrying: true }).includes('Retrying…'))
})

test('after repeated page crashes: one sentence and a Reopen button that goes to the shell, no script', () => {
  const zh = splashHtml({ locale: 'zh', crashed: true })
  assert.ok(zh.includes('这个页面出了问题，我没能把它打开。'))
  assert.ok(zh.includes(`<a class="btn" href="${REOPEN_URL}">重新打开</a>`))
  assert.ok(!/<script|https?:\/\//i.test(zh))
  assert.ok(splashHtml({ locale: 'en', crashed: true }).includes('>Reopen</a>'))
  assert.ok(!splashHtml({ locale: 'zh' }).includes(REOPEN_URL))
})

// ---- NEW-05 / BUG-17：远端入口连着失败 3 轮之后的逃生钮 ----
import { CHANGE_ENTRY_URL, USE_LOCAL_URL } from '../dist/splash.js'

test('逃生钮：只在「正在重试」且已连着失败几轮时出现，写明试了几次，两个地址各回一处', () => {
  const zh = splashHtml({ locale: 'zh', retrying: true, escape: { rounds: 3, local: true } })
  assert.ok(zh.includes('已经试了 3 次，还是连不上。'))
  assert.ok(zh.includes(`href="${CHANGE_ENTRY_URL}">换个地址</a>`))
  assert.ok(zh.includes(`href="${USE_LOCAL_URL}">切到这台电脑上的 Familiar</a>`))
  assert.ok(!/<script|https?:\/\//i.test(zh), '仍然是一页本地 HTML，不引外部资源')
  const en = splashHtml({ locale: 'en', retrying: true, escape: { rounds: 4, local: true } })
  assert.ok(en.includes('Tried 4 times') && en.includes('>Use another address</a>') && en.includes('>Switch to Familiar on this computer</a>'))
})

test('没装本机核时只有「换个地址」；不重试 / 没到轮数 / 崩溃页都不出逃生钮', () => {
  const local = splashHtml({ locale: 'zh', retrying: true, escape: { rounds: 3, local: false } })
  assert.ok(local.includes(CHANGE_ENTRY_URL) && !local.includes(USE_LOCAL_URL), '没有本机核就别给一个点了没反应的按钮')
  for (const o of [{ locale: 'zh', retrying: true }, { locale: 'zh' }, { locale: 'zh', crashed: true, escape: { rounds: 9, local: true } }]) {
    const html = splashHtml(o)
    assert.ok(!html.includes(CHANGE_ENTRY_URL) && !html.includes(USE_LOCAL_URL), JSON.stringify(o))
  }
  // 两个逃生地址都在壳自己的 origin 上（导航守卫按同源放行，再由 main.ts 的 special 接住）
  for (const u of [CHANGE_ENTRY_URL, USE_LOCAL_URL, REOPEN_URL]) assert.match(u, /^app:\/\/familiar\//)
})
