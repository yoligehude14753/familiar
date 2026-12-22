// 干什么：用时的写法（lib/span.ts）只有一处。手机卡、过程时间线、工作流历史、等待时长四处共用它：
//   正常数字的写法不变（三个旧测试也盖着），拿到的不是有限数（旧 Core 没给 elapsed_ms、时间戳缺一个）时整段不显示，不再写出「NaN 小时 NaN 分」。
// 怎么跑（web/ 下）：npx rolldown test/span.test.ts --file /tmp/span.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/span.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { spanText } from '../src/lib/span'
import { elapsed, subLine, type PhoneCardData } from '../src/lib/phoneCard'
import { fmtSpan } from '../src/lib/trace'
import { dur } from '../src/lib/workflows'
import { waitedText } from '../src/lib/goalLoop'

const BAD = [undefined, null, NaN, Infinity, -Infinity] as const

test('正常数字：三处旧写法（补零 / 不补零 / 至少 1 秒）各自不变', () => {
  assert.equal(elapsed(185_000), '3 分 05 秒')
  assert.equal(dur(185_000), '3 分 5 秒')
  assert.equal(fmtSpan(800), '1 秒')
  assert.equal(dur(0), '0 秒')
  assert.equal(elapsed(3_720_000), '1 小时 2 分')
  assert.equal(spanText(59_999), '59 秒') // floor：还没到 1 分钟不提前进位
  assert.equal(spanText(59_999, { round: 'round' }), '1 分 00 秒')
  assert.equal(spanText(-5_000), '0 秒')
})

test('不是有限数：四个格式化函数都返回空串，不出现 NaN', () => {
  for (const v of BAD) {
    assert.equal(elapsed(v as any), '', String(v))
    assert.equal(fmtSpan(v as any), '', String(v))
    assert.equal(dur(v as any), '', String(v))
    assert.equal(spanText(v), '', String(v))
  }
  assert.equal(waitedText(NaN), '')
  assert.equal(waitedText(Infinity), '')
})

test('手机卡副标题：旧 Core 没给 elapsed_ms 时只写状态，不写「· NaN 小时 NaN 分」', () => {
  const d = { task_state: 'running', state: 'working', ended: false } as PhoneCardData // 没有 elapsed_ms
  assert.equal(subLine(d), '进行中')
  assert.equal(subLine(d, 3_000), '进行中')
  assert.equal(subLine({ ...d, elapsed_ms: 12_000 }, 3_000), '进行中 · 15 秒')
})
