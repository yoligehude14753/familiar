import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { NEW_SIDE_SCRIPT, SETTINGS_SCRIPT, trayIconFile, trayLabels } from '../dist/tray-menu.js'

const resources = join(import.meta.dirname, '..', 'resources')
const PNG = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])

/** ICONDIR + ICONDIRENTRY（electron-builder / Windows 认的格式）：每项尺寸、位深、数据是 PNG 还是 BMP 头 */
function icoEntries(buf) {
  assert.equal(buf.readUInt16LE(0), 0)
  assert.equal(buf.readUInt16LE(2), 1, '类型 1 = 图标')
  const n = buf.readUInt16LE(4)
  return Array.from({ length: n }, (_, i) => {
    const o = 6 + 16 * i
    const size = buf[o] || 256
    const len = buf.readUInt32LE(o + 8), at = buf.readUInt32LE(o + 12)
    assert.ok(at + len <= buf.length, `第 ${i} 项越界`)
    const data = buf.subarray(at, at + len)
    const png = data.subarray(0, 8).equals(PNG)
    if (png) assert.equal(data.readUInt32BE(16), size, 'PNG 宽度和目录项一致')
    else assert.equal(data.readInt32LE(4), size, 'BMP 宽度和目录项一致')
    return { size, h: buf[o + 1] || 256, bpp: buf.readUInt16LE(o + 6), png }
  })
}

test('icon.ico 是真图标：16/24/32/48/64/128/256 都在、32 位', () => {
  const entries = icoEntries(readFileSync(join(resources, 'icon.ico')))
  assert.deepEqual(entries.map((e) => e.size), [16, 24, 32, 48, 64, 128, 256])
  for (const e of entries) { assert.equal(e.h, e.size); assert.equal(e.bpp, 32) }
  assert.ok(entries.find((e) => e.size === 256).png, '256 存 PNG')
})

test('托盘 png 是 16 / 32', () => {
  for (const [name, s] of [['tray.png', 16], ['tray@2x.png', 32]]) {
    const b = readFileSync(join(resources, name))
    assert.ok(b.subarray(0, 8).equals(PNG), name)
    assert.equal(b.readUInt32BE(16), s)
    assert.equal(b.readUInt32BE(20), s)
  }
})

test('托盘图标：Windows 用 .ico，其它平台用 png', () => {
  assert.equal(trayIconFile('/r', 'win32'), join('/r', 'icon.ico'))
  assert.equal(trayIconFile('/r', 'darwin'), join('/r', 'tray.png'))
})

test('托盘菜单文案跟界面语言，默认中文', () => {
  const { update, ...zh } = trayLabels('zh')
  assert.deepEqual(zh, { open: '打开 Familiar', newSide: '新旁聊', settings: '设置…', quit: '退出' })
  assert.equal(update('0.4.0.3'), '重启并更新到 0.4.0.3')
  assert.equal(trayLabels('en').update('0.4.0.3'), 'Restart to update to 0.4.0.3')
  for (const l of ['zh', 'en']) assert.doesNotMatch(trayLabels(l).update('1'), /Core|takeover|接管|本机核|服务端/)
  assert.equal(trayLabels(undefined).newSide, '新旁聊')
  assert.equal(trayLabels('en-US').newSide, 'New Side Chat')
  assert.equal(trayLabels('en').settings, 'Settings…')
})

test('新旁聊派发页面的 Ctrl+N、设置跳 #/settings', () => {
  assert.match(NEW_SIDE_SCRIPT, /key: 'n', ctrlKey: true/)
  assert.match(SETTINGS_SCRIPT, /#\/settings/)
})
