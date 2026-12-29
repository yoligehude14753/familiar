// 归档页日期取归档动作的时间，老数据只标实际的更新时间。
// 在 web 下运行 bash test/run_all.sh archived。
// 需要 web/node_modules，不连接 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { archiveTime } from '../src/pages/Archived'
import { when } from '../src/lib/clock'
import { secondsForRepeatedMinutes } from '../src/lib/devices'

test('最后发言和归档相隔一个月时，显示归档时间', () => {
  const updated_at = new Date(2026, 10, 23, 19, 15).getTime()
  const archived_at = new Date(2026, 11, 24, 6, 46).getTime()
  assert.equal(archiveTime({ updated_at, archived_at }), `归档于 ${when(archived_at)}`)
  for (const missing of [undefined, null, 0, -1]) {
    assert.equal(archiveTime({ updated_at, archived_at: missing }), `最后更新 ${when(updated_at)}`)
  }
  assert.equal(archiveTime({ updated_at: 0 }), '')
})

test('归档与登录按日期和分钟区分，秒、毫秒和文本时间使用同一口径', () => {
  const first = new Date(2026, 11, 22, 6, 44, 3).getTime()
  const other = new Date(2026, 11, 21, 6, 44, 3).getTime()
  const values = [first, other, new Date(first + 17_000).toISOString(), first / 1000 + 55, first + 60_000, 'invalid']
  const seconds = secondsForRepeatedMinutes(values)
  assert.deepEqual(seconds, [':03', '', ':20', ':58', '', ''])
  assert.equal(archiveTime({ archived_at: first, updated_at: other }, seconds[0]), `归档于 ${when(first)}:03`)
  assert.equal(archiveTime({ updated_at: values[2] }, seconds[2]), `最后更新 ${when(first)}:20`)
})
