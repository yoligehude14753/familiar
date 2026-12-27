// 干什么：测试 lib/bridge.ts 的 vaultList / vaultSave / vaultDelete
// 怎么跑：web/test/run_all.sh vault   （从仓库根跑）
// 需要：web/node_modules；不连 Core、不连原生壳
import './env-stub'
import './vault-stub'
import { mock, lastMsg } from './vault-stub'
import { test, describe } from 'node:test'
import assert from 'node:assert/strict'
import { isNative, vaultList, vaultSave, vaultDelete } from '../src/lib/bridge'

describe('vault bridge', () => {
  test('isNative = true（mock handler 存在）', () => {
    assert.equal(isNative(), true)
  })

  test('vaultList 返回 items 数组', async () => {
    const summary = { id: 'host:22:user', host: 'host', port: 22, username: 'user', authKind: 'password', updatedAt: '2026-11-06T00:00:00Z' }
    mock.response = { items: [summary] }
    const list = await vaultList()
    assert.deepEqual(list, [summary])
    assert.equal((lastMsg.value as any).type, 'vault.list')
  })

  test('vaultList 原生返回 null → 空数组', async () => {
    mock.response = null
    const list = await vaultList()
    assert.deepEqual(list, [])
  })

  test('vaultSave 转发所有字段（含 password）', async () => {
    mock.response = { ok: true, id: 'h:22:u' }
    const r = await vaultSave({ host: 'h', port: 22, username: 'u', authKind: 'password', password: 'secret', label: 'My server' })
    assert.equal(r.ok, true)
    assert.equal(r.id, 'h:22:u')
    const m = lastMsg.value as any
    assert.equal(m.type, 'vault.save')
    assert.equal(m.password, 'secret')    // 原生写 Keychain 需要
    assert.equal(m.host, 'h')
  })

  test('vaultSave 原生返回 null → {ok:false}', async () => {
    mock.response = null
    const r = await vaultSave({ host: 'x', port: 22, username: 'u', authKind: 'password' })
    assert.equal(r.ok, false)
  })

  test('vaultDelete 发送正确 id', async () => {
    mock.response = { ok: true }
    const r = await vaultDelete('h:22:u')
    assert.equal(r.ok, true)
    assert.equal((lastMsg.value as any).type, 'vault.delete')
    assert.equal((lastMsg.value as any).id, 'h:22:u')
  })

  test('vaultDelete 原生返回 null → {ok:false}', async () => {
    mock.response = null
    const r = await vaultDelete('x')
    assert.equal(r.ok, false)
  })
})
