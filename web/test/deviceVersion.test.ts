// 干什么:设备页的「不是最新版」——列表那一行、详情「版本」行、设置 › 关于的一句,四端同一套说法;已是最新或判断不了不显示。
// 怎么跑(web/ 下):npx rolldown test/deviceVersion.test.ts --file /tmp/deviceVersion.test.mjs --platform node --module-types .css=empty && node --test /tmp/deviceVersion.test.mjs
// 需要:web/node_modules;不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { aboutBehind, behindOf, buildText, versionOf } from '../src/lib/devices'

test('版本行', () => {
  assert.equal(versionOf({ node_id: 'a' }), null)
  assert.equal(versionOf({ node_id: 'a', build: '454513', behind: false }), '454513')
  assert.equal(versionOf({ node_id: 'a', build: '454513', behind: null }), '454513')
  assert.equal(versionOf({ node_id: 'a', build: '454426', behind: true, latest_version: '0.3.9.60' }), '454426，不是最新版（最新是 0.3.9.60）')
  assert.equal(versionOf({ node_id: 'a', build: '454426', behind: true }), '454426，不是最新版')
})

test('列表那一行', () => {
  assert.equal(behindOf({ behind: true, latest_version: '0.3.9.60' }), '不是最新版（最新是 0.3.9.60）')
  assert.equal(behindOf({ behind: true }), '不是最新版')
  assert.equal(behindOf({ behind: false, latest_version: '0.3.9.60' }), null)
  assert.equal(behindOf({ behind: null }), null)
})

test('关于页只说这台自己', () => {
  const list = (me: object) => ({ this_node_id: 'me', devices: [{ node_id: 'other', behind: true, latest_version: '9' }, { node_id: 'me', ...me }] })
  assert.equal(aboutBehind(list({ platform: 'macos', device_family: 'computer', behind: true, latest_version: '0.3.9.60' })), '这台电脑还不是最新版，最新是 0.3.9.60。')
  assert.equal(aboutBehind(list({ platform: 'windows', behind: true })), '这台电脑还不是最新版。')
  assert.equal(aboutBehind(list({ platform: 'ios', device_family: 'phone', behind: true, latest_version: '0.3.9.60' })), '这台手机还不是最新版，最新是 0.3.9.60。打开 TestFlight 就能更新。')
  assert.equal(aboutBehind(list({ platform: 'macos', behind: false })), null)
  assert.equal(aboutBehind(list({ platform: 'macos', behind: null })), null)
  assert.equal(aboutBehind(null), null)
  assert.equal(aboutBehind({ this_node_id: 'x', devices: [] }), null)
})

test('本机那一行带上 App 自己的版本号，别的设备和对不上的原样用 build（11-15 sunny：设备页只剩 458143）', () => {
  const app = { version: '0.3.9.73', build: '458143' }
  assert.equal(buildText({ build: '458143' }, app), '0.3.9.73（458143）')
  assert.equal(versionOf({ node_id: 'a', build: '458143', behind: true, latest_version: '0.3.9.80' }, app), '0.3.9.73（458143），不是最新版（最新是 0.3.9.80）')
  assert.equal(buildText({ build: '458143' }), '458143', '不是本机那一行：原样')
  assert.equal(buildText({ build: '999' }, app), '999', '设备报的 build 和本 App 的不是同一个：不乱配版本号')
  assert.equal(buildText({ build: '458143' }, { version: '458143', build: '458143' }), '458143', '版本号和 build 一样（没注入显示版本）：不重复')
  assert.equal(buildText({ build: '458143' }, { version: '0.3.9.73', build: '' }), '458143', '壳没给 build：不配')
  assert.equal(buildText({}, app), null)
})
