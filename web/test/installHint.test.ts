// 干什么：互装建议（lib/installHint.ts）——电脑上建议装手机、手机浏览器不出；点关掉先藏；关掉 / 新设备接入时重拉；手机下载地址英文版带 lang=en。
// 怎么跑（web/ 下）：npx rolldown test/installHint.test.ts --file /tmp/installHint.test.mjs --platform node && node --test /tmp/installHint.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { INSTALL_HINT_EVENTS, downloadUrl, hidden, hintWant } from '../src/lib/installHint'

test('电脑上建议装手机，手机浏览器里不出', () => {
  assert.equal(hintWant('computer'), 'phone')
  assert.equal(hintWant('phone'), null)
})

test('点关掉先藏起来，等 Core 回来', () => {
  assert.deepEqual(hidden({ want: 'phone', has: false, dismissed: false, show: true }), { want: 'phone', has: false, dismissed: true, show: false })
})

test('别的设备关掉（home.updated）或手机接入（devices.updated）后重拉', () => {
  assert.ok(INSTALL_HINT_EVENTS.includes('home.updated') && INSTALL_HINT_EVENTS.includes('devices.updated'))
})

test('添加手机弹窗里的下载地址：公开下载页，英文版带 lang=en', () => {
  assert.equal(downloadUrl('zh'), 'https://familiar.yoliyoli.uk/download')
  assert.equal(downloadUrl('en'), 'https://familiar.yoliyoli.uk/download?lang=en')
})
