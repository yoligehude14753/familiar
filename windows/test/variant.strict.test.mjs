// 运行时身份不容错（M-04 的运行侧）：build-info.json 的 variant 缺字段 / 文件不存在就抛错，不按 ORIG_VARIANT（open 档身份）静默跑。
// 唯一逃生门是 FAMILIAR_VARIANT_STRICT=0（开发态），它必须 console.warn，不许悄悄生效。
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { ORIG_VARIANT, loadVariant, parseVariant } from '../dist/variant.js'

const FULL = { productName: 'Familiar', appId: 'com.yoliyoli.familiar', dataDir: '.pam-solo', port: 18820, protocol: 'familiar', nsisGuid: 'dc5d7196-f2ac-551f-bc6f-40d72c4e3154' }
const keys = ['productName', 'appId', 'dataDir', 'port', 'protocol', 'nsisGuid']

const tmpFile = (name, body) => {
  const p = join(mkdtempSync(join(tmpdir(), 'pam-strict-')), name)
  if (body !== undefined) writeFileSync(p, body)
  return p
}

test('六个关键字段缺任何一个都抛错，错误里点名是哪个字段', () => {
  for (const k of keys) {
    const v = { ...FULL }
    delete v[k]
    assert.throws(() => parseVariant(v), new RegExp(k), k)
  }
  assert.throws(() => parseVariant(undefined), /productName/)
  assert.throws(() => parseVariant({}), /appId/)
  assert.throws(() => parseVariant({ ...FULL, port: 0 }), /port/)
  assert.throws(() => parseVariant({ ...FULL, port: 'x' }), /port/)
})

test('六个关键字段齐了才解析出运行时身份（可选开关照旧只认 boolean）', () => {
  assert.deepEqual(parseVariant(FULL), { ...FULL, otaChannel: 'zh' })
  assert.deepEqual(parseVariant({ ...FULL, otaChannel: 'gov', publicUpdate: false }, 'en'), { ...FULL, otaChannel: 'gov', publicUpdate: false })
  assert.deepEqual(parseVariant({ ...FULL }, 'en').otaChannel, 'en')
})

test('build-info.json 不存在：抛错（并指路 FAMILIAR_VARIANT_STRICT=0）', () => {
  // 显式传空环境：本文件在设了 FAMILIAR_VARIANT_STRICT=0 的外壳里跑也照样断言「抛错」
  assert.throws(() => loadVariant(tmpFile('no-build-info.json'), {}), /FAMILIAR_VARIANT_STRICT=0/)
  assert.throws(() => loadVariant(tmpFile('no-build-info.json'), {}), /读不到构建信息/)
})

test('显式逃生门 FAMILIAR_VARIANT_STRICT=0 才允许用开发身份，且必须 warn', () => {
  const warned = []
  const real = console.warn
  console.warn = (m) => warned.push(String(m))
  try {
    assert.deepEqual(loadVariant(tmpFile('no-build-info.json'), { FAMILIAR_VARIANT_STRICT: '0' }), { ...ORIG_VARIANT, otaChannel: 'zh' })
  } finally {
    console.warn = real
  }
  assert.equal(warned.length, 1)
  assert.match(warned[0], /FAMILIAR_VARIANT_STRICT=0/)
})

test('文件在但 variant 缺字段：抛错（逃生门只覆盖「读不到构建信息」，不替坏包编身份）', () => {
  const p = tmpFile('build-info.json', JSON.stringify({ locale: 'zh' }))
  assert.throws(() => loadVariant(p, {}), /variant 缺字段/)
  assert.throws(() => loadVariant(p, { FAMILIAR_VARIANT_STRICT: '0' }), /variant 缺字段/)
})

test('完整 build-info.json 正常读出来（不经过逃生门）', () => {
  const p = tmpFile('build-info.json', JSON.stringify({ version: '0.6.0', build: 1, locale: 'en', variant: FULL }))
  assert.deepEqual(loadVariant(p, {}), { ...FULL, otaChannel: 'en' })
})
