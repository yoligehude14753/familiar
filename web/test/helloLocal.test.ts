// 干什么：hello_ok 什么时候算「落在本机核」（lib/client.ts helloIsLocal）：只看 role local；core_id 只是配置里的名字（新装的 Familiar 默认叫 local），不能触发「云端暂时连不上」横幅。
// 怎么跑（web/ 下）：npx rolldown test/helloLocal.test.ts --file /tmp/helloLocal.test.mjs --platform node && node --test /tmp/helloLocal.test.mjs
// 需要：web/node_modules；纯逻辑。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { helloIsLocal } from '../src/lib/client'

test('role local 才是本机核', () => {
  assert.equal(helloIsLocal({ core_id: 'mac-1', role: 'local' }), true)
})

test('默认 core_id 叫 local 的单核（role primary）不是本机核，不显示云端连不上', () => {
  assert.equal(helloIsLocal({ core_id: 'local', role: 'primary' }), false)
  assert.equal(helloIsLocal({ core_id: 'local' }), false)
})
