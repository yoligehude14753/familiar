// 干什么：设备页「登录记录」的纯逻辑（lib/loginEvents.ts）——每种事件怎么说成一句话（谁 / 什么设备 / 什么路径）、
//         不认识的事件不显示，以及 security.notice 的推送判定（前台也弹、长时间离线重连后也补）。
//         口令 / 恢复码 / 6 位确认随口令功能一起删除：`guard`（口令登录暂停到什么时候）、`recoveryState`、`groupCode`、
//         `passphrase_*` / `recovery_*` / `throttle_*` 事件都已没有对应实现，用例一并删掉。
// 怎么跑（web/ 下）：bash test/run_all.sh loginEvents
// 需要：web/node_modules；不依赖 React、Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { eventText, eventVia, eventWho, visibleEvents, type LoginEvent } from '../src/lib/loginEvents'
import { pushNow, replaySkips } from '../src/lib/notifyPrefs'

const ev = (o: Partial<LoginEvent>): LoginEvent => ({ id: 1, at: 1, kind: 'device_joined', node_id: 'n', name: '', platform: null, method: null, route: null, by_name: '', ...o })

test('新设备加入：谁、用什么方式、经哪条路、谁允许的', () => {
  const e = ev({ name: '我的手机', platform: 'android', method: 'approved', route: 'lan', by_name: 'Mac' })
  assert.equal(eventWho(e), '“我的手机”')
  assert.equal(eventVia(e), '已登录设备的确认，局域网，由 Mac 允许')
  assert.equal(eventText(e), '“我的手机”加入了（已登录设备的确认，局域网，由 Mac 允许）')
  assert.equal(eventText(ev({ name: '', platform: 'android', method: 'pairing', route: 'public' })), '一台安卓设备已通过链接配对（公网）')
  assert.equal(eventText(ev({ name: 'x' })), '“x”加入了') // 方式、路径都没有：不带括号
  assert.equal(eventText(ev({ name: 'y', method: 'device' })), '“y”已重新连接')
})

test('同一分钟配对、凭据重连和自动登录按 method 区分，保留路径与确认人', () => {
  const mac = { name: 'Mac 浏览器', at: 1798464000000, route: 'lan' }
  const events = [
    ev({ ...mac, id: 3, method: 'device_secret' }),
    ev({ ...mac, id: 2, method: 'pairing', by_name: '手机' }),
    ev({ ...mac, id: 1, method: 'open' }),
  ]
  assert.deepEqual(visibleEvents(events).map(eventText), [
    '“Mac 浏览器”已重新连接（局域网）',
    '“Mac 浏览器”已通过链接配对（局域网，由 手机 允许）',
    '“Mac 浏览器”已登录（局域网）',
  ])
  assert.equal(eventText(ev({ name: mac.name, method: 'device_secret' })), '“Mac 浏览器”已重新连接')
  assert.equal(eventText(ev({ name: mac.name, method: 'pairing' })), '“Mac 浏览器”已通过链接配对')
  assert.equal(eventText(ev({ name: mac.name, method: 'open' })), '“Mac 浏览器”已登录')
})

test('退出 / 被移除：每种事件一句话', () => {
  assert.equal(eventText(ev({ kind: 'logout', name: 'Mac' })), '“Mac”退出了登录')
  assert.equal(eventText(ev({ kind: 'logout_others', name: 'Mac' })), '“Mac”让其他设备全部退出了登录')
  assert.equal(eventText(ev({ kind: 'device_removed', name: 'Mac' })), '“Mac”被移除了')
})

test('不认识的事件（新 Core 加的，或已经删掉的口令 / 恢复码 / 确认码）不显示；文案里不出现 IP / 令牌', () => {
  const list = [ev({ kind: 'device_joined', name: 'a' }), ev({ id: 2, kind: 'something_new' })]
  assert.equal(eventText(list[1]), null)
  assert.deepEqual(visibleEvents(list).map((e) => e.id), [1])
  for (const k of ['passphrase_set', 'passphrase_changed', 'recovery_generated', 'recovery_used', 'throttle_tight', 'throttle_released', 'login_requested']) {
    assert.equal(eventText(ev({ kind: k, name: 'a' })), null, k + ' 已经没有对应实现，不该再有文案')
  }
  for (const k of ['device_joined', 'logout_others', 'device_removed']) {
    assert.doesNotMatch(eventText(ev({ kind: k, name: 'a', route: 'public', method: 'pairing' }))!, /token|令牌|中继|Core|\d+\.\d+\.\d+\.\d+/)
  }
})

test('security.notice 的推送：前台也弹、离线很久再连上也补，别的类不变', () => {
  const sec = { cls: 'security' as const, alert: true }
  assert.equal(pushNow(sec, true, true), true)
  assert.equal(pushNow({ cls: 'urgent', alert: true }, true, false), false) // 原规则：前台不弹
  assert.equal(replaySkips(10, 100, 11 * 60_000, 'security'), false)
  assert.equal(replaySkips(10, 100, 11 * 60_000, 'urgent'), true)
})

test('登录记录里方式和路径同一个词只写一次（本机，本机）', () => {
  assert.equal(eventText(ev({ kind: 'device_joined', name: '连通冒烟', method: 'local', route: 'local' })), '“连通冒烟”已登录（本机）')
})
