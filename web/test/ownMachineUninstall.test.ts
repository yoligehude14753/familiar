// 干什么：卸载后的说明反映中继登记结果；确认名称必须完全匹配。
// 怎么跑（web/ 下）：npx rolldown test/ownMachineUninstall.test.ts --file /tmp/ownMachineUninstall.test.mjs --platform node && node --test /tmp/ownMachineUninstall.test.mjs
// 需要：web/node_modules。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { uninstallConfirmed, uninstallDone } from '../src/lib/ownMachine'

test('卸载完：中继登记解除了或本来没接中继只说卸好了，没解除照实补一句', () => {
  assert.ok(uninstallDone('released').length > 0)
  assert.doesNotMatch(uninstallDone('released'), /只是/)
  assert.equal(uninstallDone('none'), uninstallDone('released'))
  const reason = '中继登记未解除：测试原因'
  assert.ok(uninstallDone(reason).startsWith(uninstallDone('released')))
  assert.ok(uninstallDone(reason).endsWith(reason))
})

test('确认框：输入和服务器名称完全一致才能卸载（区分大小写、不去空格）；名称没读到不能点', () => {
  assert.equal(uninstallConfirmed('my-box', 'my-box'), true)
  for (const typed of ['', 'My-Box', 'my-box ', ' my-box', 'my']) assert.equal(uninstallConfirmed(typed, 'my-box'), false, typed)
  assert.equal(uninstallConfirmed('', ''), false)
})
