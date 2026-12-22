// 干什么：错误文案不露原文（onboarding-empty §7）：HTTP 状态码、[object …]、JSON 原文、异常类名都不能上屏。
// 怎么跑（web/ 下）：npx rolldown test/errors.test.ts --file /tmp/errors.test.mjs --platform node && node --test /tmp/errors.test.mjs
// 需要：web/node_modules；不连 Core。
// 思路出处：nanoMuse web/src/api.test.ts 的 failureDetail 正则断言（GPL-3.0-or-later，commit f86708a）
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { RAW_SHOWN, errorText, userError, userErrorByCode, userMessage } from '../src/lib/errors'
import { menuError } from '../src/lib/cardMenu'
import { dataOpError } from '../src/lib/dataOps'
import { CoreError } from '../src/lib/client'
import { RETRY_LATER_CODES, isReadMethod } from '../src/lib/net'
import { shareFailText } from '../src/lib/shareFail'

const LEAK = /\b\d{3}\b|\[object|[{}]|Error\b|undefined|null/

const cases: unknown[] = [
  new Error('HTTP 500: {"detail":"Internal Server Error"}'),
  new TypeError('Failed to fetch'),
  { status: 413, body: '{"error":"too large"}' },
  '502 Bad Gateway',
  { code: 'rpc_error', message: 'KeyError: sess_123' },
  null,
  undefined,
  42,
  new CoreError('internal', 'Traceback (most recent call last): ValueError 500'),
  new CoreError('weird_code_from_new_core', '{"x":1}'),
]

test('userMessage / userError 对任何异常都只给人话', () => {
  const warn = console.warn
  console.warn = () => {}
  try {
    for (const e of cases) {
      for (const s of [userMessage(e), userError(e)]) {
        assert.ok(s.trim().length > 0, `空文案：${String(e)}`)
        assert.doesNotMatch(s, LEAK, `露了原文：${s}（来自 ${String(e)}）`)
      }
    }
  } finally { console.warn = warn }
})

test('每个已知错误码的文案也不含状态码 / 记号', () => {
  for (const code of ['offline', 'disconnected', 'timeout', 'too_large', 'overloaded', 'busy', 'not_found', 'internal', '', undefined]) {
    assert.doesNotMatch(userErrorByCode(code), LEAK)
  }
})

test('CoreError 自带用户文案时照用，原文不进 message', () => {
  const warn = console.warn
  console.warn = () => {}
  try {
    const e = new CoreError('busy', 'raw: session sess_1 locked')
    assert.equal(userMessage(e), e.message)
    assert.ok(!e.message.includes('sess_1'))
  } finally { console.warn = warn }
})

test('timeout / too_large / overloaded 归到现有的通用「再试一次」状态，不新写文案（M58）', () => {
  const same = userErrorByCode('timeout')
  for (const code of RETRY_LATER_CODES) assert.equal(userErrorByCode(code), same)
  assert.notEqual(same, userErrorByCode(undefined)) // 不是兜底的「出了点问题」
  assert.deepEqual([...RETRY_LATER_CODES].sort(), ['overloaded', 'timeout', 'too_large'])
})

test('只有纯读请求自动重试，写类不重试', () => {
  for (const m of ['goals.list', 'goals.get', 'chat.history', 'sessions.list', 'core.status']) assert.equal(isReadMethod(m), true, m)
  for (const m of ['chat.stream', 'data.export', 'goals.update', 'node.register', 'chat.mark_seen', 'approval.decide']) assert.equal(isReadMethod(m), false, m)
})

test('Core 回的错误带 remote 标记，本地超时不带（只有前者自动重试）', () => {
  const warn = console.warn
  console.warn = () => {}
  try {
    assert.equal(new CoreError('timeout', 'goals.list').remote, false)
    assert.equal(Object.assign(new CoreError('timeout'), { remote: true }).remote, true)
  } finally { console.warn = warn }
})

test('哪些码直接显示 Core 原话：读三端共用的 proto/vectors/error_text_raw_shown.json', () => {
  const file = ['../proto/vectors/error_text_raw_shown.json', 'proto/vectors/error_text_raw_shown.json'].find((p) => existsSync(p))!
  const v = JSON.parse(readFileSync(file, 'utf8')) as { cases: { name: string; input: { code: string; raw: string }; expect: 'raw' | 'page' }[] }
  assert.ok(v.cases.length >= 8)
  for (const c of v.cases) {
    const got = errorText(c.input, '页面文案')
    assert.equal(got, c.expect === 'raw' ? c.input.raw : '页面文案', c.name)
  }
})

test('errorText：页面语境的码有自己的说法，删除与数据控制共用这一个入口', () => {
  assert.equal(errorText({ code: 'not_deletable' }, '没能删除', { not_deletable: '不能删' }), '不能删')
  assert.equal(errorText({ code: 'busy', raw: 'session locked' }, '没能删除'), '没能删除')
  assert.equal(menuError({ id: 'delete' }, 'not_deletable'), '这条消息不能删除')
  assert.match(dataOpError(new CoreError('confirm_mismatch', 'x'), '兜底'), /名称不一致/)
  assert.equal(dataOpError(new CoreError('backup_failed', '备份没做成，什么都没动。'), '兜底'), '备份没做成，什么都没动。')
})

test('高频错误码都有专属人话，且不露码本身', () => {
  const codes = ['forbidden', 'module_disabled', 'unavailable', 'not_supported', 'verify_failed', 'too_many', 'quota_exceeded', 'conflict', 'unsupported_archive', 'backup_failed', 'name_taken', 'secret_rejected', 'text_too_long', 'gone', 'expired']
  const generic = userErrorByCode('weird_code_from_new_core')
  for (const c of codes) {
    const m = userErrorByCode(c)
    assert.notEqual(m, generic, c)
    assert.ok(!m.includes(c) && !LEAK.test(m), c)
  }
  assert.notEqual(userErrorByCode('offline'), generic) // 没连上和出错分开说
})

// 台账 1b：这 13 个共享算力 / 通道的码以前全掉进「出了点问题，再试一次。」，而 shareFail.ts 里每个都有专门的话（两套字典互不引用）
test('13 个共享算力 / 通道的码各有说法，不再落到「出了点问题，再试一次。」', () => {
  const codes = ['no_relay', 'unreachable', 'bad_response', 'no_peek', 'clock', 'owner_offline', 'owner_timeout', 'relay_down', 'wrong_code', 'revoked', 'kicked', 'redeemers_full', 'rate_limited']
  const generic = userErrorByCode('weird_code_from_new_core')
  assert.equal(generic, '出了点问题，再试一次。')
  for (const c of codes) {
    const m = userErrorByCode(c)
    assert.notEqual(m, generic, c)
    assert.ok(!m.includes(c) && !LEAK.test(m), c)
  }
})

test('能归类的那几个用 shareFail.ts 那一份文案（唯一真源，不在 errors.ts 抄第二份）', () => {
  assert.equal(userErrorByCode('unreachable'), shareFailText('network').title)
  assert.equal(userErrorByCode('relay_down'), shareFailText('network').title)
  assert.equal(userErrorByCode('wrong_code'), shareFailText('invalid').title)
  assert.equal(userErrorByCode('revoked'), shareFailText('revoked').title)
  assert.equal(userErrorByCode('kicked'), shareFailText('kicked').title)
  assert.equal(userErrorByCode('redeemers_full'), shareFailText('full').title)
  assert.equal(userErrorByCode('rate_limited'), shareFailText('later').title)
  assert.equal(userErrorByCode('clock'), shareFailText('clock').title)
  assert.equal(userErrorByCode('no_relay'), '还没设置通道，先填一个通道地址再试。')
})

// C12：bad_request 的 Core 原话不上屏（只有 RAW_SHOWN 里的码才显示 raw）
test('bad_request 走页面文案，不把 Core 的原话（e.raw）直接透出来', () => {
  const e = new CoreError('bad_request', '通道地址要以 https:// 开头：FAMILIAR-X524-0MVA-C7W1-E2QA')
  assert.equal(errorText(e, '兜底', { bad_request: '通道地址格式不对' }), '通道地址格式不对')
  assert.ok(!errorText(e, '兜底').includes('FAMILIAR'))
  assert.equal(RAW_SHOWN.has('bad_request'), false)
})

// 审查 12-15：这三个码以前也全落进「出了点问题，再试一次。」。shareFail.ts 不管它们（不在那条归类的语义里），
// 但要各自说清是谁的事、下一步做什么，而且不能出现内部词（中继 / token / Core / 服务端 / 同步 / 接管）
test('invalid_token / owner_error / owner_limit 各有能照做的一句话，不再落到「出了点问题」', () => {
  const generic = userErrorByCode('weird_code_from_new_core')
  const got = new Set<string>()
  for (const c of ['invalid_token', 'owner_error', 'owner_limit']) {
    const m = userErrorByCode(c)
    assert.notEqual(m, generic, c)
    assert.ok(!m.includes(c) && !LEAK.test(m), c)
    assert.doesNotMatch(m, /中继|共享中继|分享通道|官方通道|token|Core|服务端|同步|接管/, c)
    got.add(m)
  }
  assert.equal(got.size, 3, '三个码三种说法，不共用一句')
  assert.match(userErrorByCode('invalid_token'), /算力链接/, 'invalid_token 要说下一步：重新输入算力链接')
})
