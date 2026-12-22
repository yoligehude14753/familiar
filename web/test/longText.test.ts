// 干什么：超长文字转 txt 附件的门槛与文件（lib/longText.ts）：15000 字以内照常当正文，超过才转；群聊不收附件、附件条满了就不转；文件内容原样、名字带来源。
// 怎么跑（web/ 下）：npx rolldown test/longText.test.ts --file /tmp/longText.test.mjs --platform node --module-types .css=empty && node --test --test-force-exit /tmp/longText.test.mjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ATTACH_FROM, attachNote, fileName, shouldAttach, toFile, wantsAttach } from '../src/lib/longText'
import { MAX_COUNT } from '../src/lib/attach'

test('门槛：正好 15000 字不转，多一个字就转（与 Android LongText.ATTACH_FROM 同）', () => {
  assert.equal(ATTACH_FROM, 15000)
  assert.equal(shouldAttach(null), false)
  assert.equal(shouldAttach(''), false)
  assert.equal(shouldAttach('a'.repeat(ATTACH_FROM)), false)
  assert.equal(shouldAttach('字'.repeat(ATTACH_FROM + 1)), true)
})

test('不收附件的输入框（群聊）、附件条已满：不转，文字照原样走', () => {
  const long = 'a'.repeat(ATTACH_FROM + 1)
  assert.equal(wantsAttach(long, true, 0), true)
  assert.equal(wantsAttach(long, false, 0), false)
  assert.equal(wantsAttach(long, true, MAX_COUNT - 1), true)
  assert.equal(wantsAttach(long, true, MAX_COUNT), false)
  assert.equal(wantsAttach('短', true, 0), false)
})

test('转出来的文件：text/plain，内容原样（含中文、emoji、换行），名字分粘贴 / 输入', async () => {
  assert.equal(fileName('pasted', 42), 'pasted-text-42.txt')
  assert.equal(fileName('typed', 42), 'typed-text-42.txt')
  const body = ('第一行😀\n' + 'y'.repeat(100) + '\n').repeat(200)
  const f = toFile(body, 'pasted', 7)
  assert.equal(f.name, 'pasted-text-7.txt')
  assert.equal(f.type, 'text/plain')
  assert.equal(await f.text(), body)
  assert.notEqual(attachNote('pasted'), attachNote('typed'))
})
