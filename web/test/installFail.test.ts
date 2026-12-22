// 干什么：安装失败给人看的两部分（lib/installFail.ts、lib/engineSetup.ts failureView）：
//   分类原因 + 下一步在上（只认 Core 的 fail_code / fail_text），原始报错只放「查看详情」；已经是中文的说明原样用；不按英文原文猜类别。
// 怎么跑（web/ 下）：npx rolldown test/installFail.test.ts --file /tmp/installFail.test.mjs --platform node && node --test --test-force-exit /tmp/installFail.test.mjs
// 需要：web/node_modules；纯函数，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { installFailure } from '../src/lib/installFail'
import { failureView } from '../src/lib/engineSetup'

test('英文原始报错：不按原文猜原因，主行一句通用的话，原文进「查看详情」', () => {
  const UV = 'error: Failed to initialize cache: Operation not permitted (os error 1)'
  const f = installFailure(UV)
  assert.match(f.line, /没装成/)
  assert.equal(f.detail, UV)
  assert.doesNotMatch(f.line, /Operation not permitted/, '原始报错不在主行')
})

test('已经是中文说明（脚本自带原因和下一步）：原样用，不再包一层，也没有详情', () => {
  const raw = '这台机器没有 curl，先装上 curl 再运行'
  assert.deepEqual(installFailure(raw), { line: raw, detail: null })
})

test('没有原因：回落「安装失败，请重试」', () => {
  assert.deepEqual(installFailure(''), { line: '安装失败，请重试', detail: null })
  assert.deepEqual(installFailure(null), { line: '安装失败，请重试', detail: null })
})

test('引擎安装失败：Core 带了 fail_code 就用「分类原因 + fail_text」，原始报错进详情', () => {
  const v = failureView({ text: '', error: 'ERROR: HTTPSConnectionPool: Read timed out.', fail_text: '检查这台机器能不能访问 github.com，网络通了再重试', fail_code: 'network' })
  assert.equal(v.line, '下载没完成。 检查这台机器能不能访问 github.com，网络通了再重试')
  assert.equal(v.detail, 'ERROR: HTTPSConnectionPool: Read timed out.')
})

test('引擎安装失败：Core 没分出类别时不按原文猜（通用一句 + 详情）；中文原因原样', () => {
  const a = failureView({ text: '', error: 'No space left on device' })
  assert.match(a.line, /没装成/)
  assert.equal(a.detail, 'No space left on device')
  assert.deepEqual(failureView({ text: '', error: '磁盘只剩 20 GB', fail_text: '清出磁盘空间后重试' }).line.includes('清出磁盘空间后重试'), true)
  assert.deepEqual(failureView(null), { line: '', detail: null })
})
