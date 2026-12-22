// 干什么：时分统一 24 小时制补零（lib/clock）：凌晨 1 点写「01:00」不写「1:00」（像通话时长，bugs-0.3.9.3 MC16）；聊天时间分隔今天 / 昨天 / 今年 / 往年的写法。
// 怎么跑：web/test/run_all.sh clock
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { hhmm, toDate, tsLabel } from '../src/lib/clock'

const now = new Date(2026, 10, 11, 9, 30)

test('hhmm：小时和分钟都补零，24 小时制', () => {
  assert.equal(hhmm(new Date(2026, 10, 11, 1, 0)), '01:00')
  assert.equal(hhmm(new Date(2026, 10, 11, 1, 30)), '01:30')
  assert.equal(hhmm(new Date(2026, 10, 11, 0, 5)), '00:05')
  assert.equal(hhmm(new Date(2026, 10, 11, 23, 59)), '23:59')
})

test('tsLabel：今天只写时分，昨天带「昨天」，今年带月日，往年带年份', () => {
  assert.equal(tsLabel(+new Date(2026, 10, 11, 1, 0), now), '01:00')
  assert.equal(tsLabel(+new Date(2026, 10, 10, 1, 30), now), '昨天 01:30')
  assert.match(tsLabel(+new Date(2026, 2, 1, 8, 5), now), /^3月1日 08:05$/)
  assert.match(tsLabel(+new Date(2025, 2, 1, 8, 5), now), /^2025年3月1日 08:05$/)
  assert.equal(tsLabel('not a date', now), '')
})

test('toDate：秒级时间戳按秒算，毫秒和 ISO 原样', () => {
  const ms = +new Date(2026, 10, 11, 1, 0)
  assert.equal(+toDate(ms / 1000)!, ms)
  assert.equal(+toDate(ms)!, ms)
  assert.equal(toDate(null), null)
})
