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

test('after repeated page crashes: one sentence and a Reopen button that goes to the shell, no script', () => {
  const zh = splashHtml({ locale: 'zh' })
  assert.ok(zh.includes('这个页面出了问题，我没能把它打开。'))
  assert.ok(zh.includes(`<a class="btn" href="${REOPEN_URL}">重新打开</a>`))
  assert.ok(!/<script|https?:\/\//i.test(zh))
  assert.ok(splashHtml({ locale: 'en' }).includes('>Reopen</a>'))
  assert.doesNotMatch(zh, /正在重试|正在打开|换个地址|切到这台电脑/)
})
