// 干什么：输入框发送前的密码 / 验证码提醒（lib/credentialHint.ts）：正反例读 core/tests/data/credential_cases.json，和 Core credentials.py、Android CredentialHint 同一份。
// 怎么跑（web/ 下）：npx rolldown test/credentialHint.test.ts --file /tmp/credentialHint.test.mjs --platform node && node --test --test-force-exit /tmp/credentialHint.test.mjs
// 需要：web/node_modules；不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { looksLikeCredential } from '../src/lib/credentialHint'

const cases = JSON.parse(readFileSync('../core/tests/data/credential_cases.json', 'utf8')) as { hint: { text: string }[]; quiet: string[] }

test('说了密码 / 验证码并给了值：提醒', () => {
  assert.ok(cases.hint.length > 5)
  for (const c of cases.hint) assert.equal(looksLikeCredential(c.text), true, c.text)
})

test('普通数字、订单号、金额：不提醒', () => {
  assert.ok(cases.quiet.length > 5)
  for (const s of cases.quiet) assert.equal(looksLikeCredential(s), false, s)
})
