// 干什么:「主动消息」设置页的摘要(lib/proactiveText)和「什么算值得说」——只有三个档和选中那档的一句话(第一人称),不把内部规则(间隔、几天不重复、少发)写给用户看(用户 11-12)。
// 怎么跑(web/ 下):npx rolldown test/proactiveText.test.ts --file /tmp/proactiveText.test.mjs --platform node --module-types .css=empty && node --test /tmp/proactiveText.test.mjs
// 需要:web/node_modules;不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { deliveredTodayNote, disturbNote, proactiveSummary, SPEAK_UP, speakUpLabel, type ProactiveSettingsData } from '../src/lib/proactiveText'

const base: ProactiveSettingsData = {
  enabled: true, snooze_until: '',
  quiet_hours: { enabled: true, start: '23:00', end: '08:00' }, morning: { enabled: true }, timezone: 'Asia/Shanghai',
  categories: [], noted_preferences: [],
}

test('摘要不再写每天几条', () => {
  const s = proactiveSummary(base)
  assert.ok(!s.includes('每天最多') && s.includes('23:00') && s.includes('08:00'))
  assert.equal(proactiveSummary({ ...base, enabled: false }), '已关闭')
})

test('什么算值得说：三个档，下面最多一句第一人称的话，不讲内部规则', () => {
  assert.deepEqual(SPEAK_UP.map(speakUpLabel), ['只说要紧的', '值得的才说', '有意思的也说'])
  for (const v of SPEAK_UP) {
    const n = disturbNote({ ...base, speak_up: v })
    assert.ok(n.includes('我') && n.split('。').filter(Boolean).length === 1, n)  // 一句，第一人称
    for (const w of ['门槛', '条数', '7 天', '小时', '分钟', '间隔', '并成一张卡', '不重复', '越来越少']) assert.ok(!n.includes(w), `${v}: ${w}`)
  }
  assert.equal(new Set(SPEAK_UP.map((v) => disturbNote({ ...base, speak_up: v }))).size, 3)
  assert.equal(disturbNote(base), '')  // 旧 Core 没有 speak_up：什么都不写
  // 旧 Core 还会给的字段（两条之间的间隔、连着没回先少发）不再显示；quiet_down_until 0.6.1 起连返回里都没有了
  assert.equal(disturbNote({ ...base, speak_up: 'worth', ...({ min_interval_minutes: 120, quiet_down_until: '2099-01-01T00:00+08:00' } as object) }), disturbNote({ ...base, speak_up: 'worth' }))
})

test('今天的用量：一句事实，不讲内部规则；旧 Core 没有这个字段时不写', () => {
  assert.equal(deliveredTodayNote({ ...base, delivered_today: 2 }), '今天已经主动找你 2 次')
  assert.equal(deliveredTodayNote({ ...base, delivered_today: 0 }), '今天已经主动找你 0 次')
  assert.equal(deliveredTodayNote(base), '')  // 旧 Core 没有 delivered_today：不写这一行
})

test('暂停到：按所在地的钟点显示，这台设备在别的时区时标出所在地时区（G-C8-24）', () => {
  const tz = process.env.TZ
  try {
    process.env.TZ = 'Asia/Tokyo'
    const day = new Date(Date.now() + 3 * 86400e3).toISOString().slice(0, 10)
    const there = proactiveSummary({ ...base, snooze_until: `${day}T09:30+08:00` })
    assert.match(there, /09:30（.+）$/)
    assert.ok(!there.includes('10:30'))  // 不换成设备钟点
    assert.match(proactiveSummary({ ...base, timezone: 'Asia/Tokyo', snooze_until: `${day}T09:30+09:00` }), /09:30$/)
    assert.match(proactiveSummary({ ...base, timezone: 'Nowhere/X', snooze_until: `${day}T09:30-05:00` }), /09:30（UTC-5）$/)
  } finally {
    if (tz === undefined) delete process.env.TZ
    else process.env.TZ = tz
  }
})

