import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { cleanCustomEntry, readCustomEntry, writeCustomEntry } from '../dist/custom-entry.js'

test('自选入口：存下后重启能读回，null 清掉', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'familiar-custom-entry-'))
  const file = join(dir, 'custom-entry.json')
  try {
    assert.equal(readCustomEntry(file), null)
    const e = { url: 'https://relay.example.com/h/abc/', host_id: 'abc', core_pub: 'pub', saved_at: 1 }
    assert.equal(writeCustomEntry(file, e), true)
    assert.deepEqual(readCustomEntry(file), { url: 'https://relay.example.com/h/abc', host_id: 'abc', core_pub: 'pub', saved_at: 1 })
    assert.equal(writeCustomEntry(file, null), true)
    assert.equal(existsSync(file), false)
    assert.equal(readCustomEntry(file), null)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})

test('自选入口：只收 http(s) 地址，不合法的不写', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'familiar-custom-entry-'))
  const file = join(dir, 'custom-entry.json')
  try {
    assert.equal(cleanCustomEntry({ url: 'file:///C:/x' }), null)
    assert.equal(cleanCustomEntry({ url: '  ' }), null)
    assert.equal(cleanCustomEntry('https://x'), null)
    assert.equal(writeCustomEntry(file, { url: 'javascript:alert(1)' }), false)
    assert.equal(existsSync(file), false)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
