// 「接受算力分享」的壳侧语义（src/share-pending.ts）：已处理清单 + 待接收那份口令 + clipboard.share_code 的回包形状。
// 盯的是 Windows 上与 macOS 不一致的两处（macOS 早就对）：
//   ① share.pending.clear 丢 handled → 「不用这条算力」在 Windows 上等于没生效（装完核换了 origin，web 那份清单读不到）；
//   ② clipboard.share_code 把署名拼进串里 → web 只认 {code, from}，&from= 被吃掉、署名丢。
// 这里测的是 bridge 真正调的那几个函数（store 用内存实现替掉 Electron 的加密文件）。
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { addHandled, clipboardReply, clearPending, HANDLED_CAP, isHandled, removeHandled, setPending } from '../dist/share-pending.js'
import { shareCode } from '../dist/share-code.js'

const CODE = shareCode('FAMILIAR-E8NV-PH5G-R4XP-2HH6')
if (!CODE) throw new Error('dist/share-code.js 认不出这条测试口令')
const OTHER = shareCode('FAMILIAR-7KQ2-7KQ2-7KQ2-7KQ2')

/** 壳侧两个落点的内存替身：handled 清单 + 待接收那份 */
function memStore(init = []) {
  let list = [...init]
  let pending = null
  let cleared = 0
  return {
    store: { load: () => list, save: (next) => { list = [...next] } },
    savePending: (text) => { pending = text ? shareCode(text) : null; return pending },
    clearPendingFile: () => { pending = null; cleared++; },
    get handled() { return list },
    get pending() { return pending },
    get cleared() { return cleared },
    reset: () => { list = [] },
  }
}

test('addHandled：规范形、最新在前、去重、最多 50 条（macOS handledCodes(adding:) 同一套）', () => {
  assert.deepEqual(addHandled([], CODE), [CODE])
  assert.deepEqual(addHandled([OTHER], CODE), [CODE, OTHER], '新加的排最前')
  assert.deepEqual(addHandled([CODE, OTHER], CODE), [CODE, OTHER], '同一个口令不重复，且提到最前')
  assert.deepEqual(addHandled([CODE], 'FAMILIAR-E8NV-PH5G-R4XP-2HH6'.toLowerCase()), [CODE], '大小写 / 无连字符的写法归一成同一个')
  assert.deepEqual(addHandled([CODE], '不是口令'), [CODE], '认不出的原样返回（不把脏数据写进去）')
  const many = Array.from({ length: HANDLED_CAP + 5 }, (_, i) => `FAMILIAR-${String(i).padStart(4, '0')}-0000-0000-0000`)
  const capped = addHandled(many, CODE)
  assert.equal(capped.length, HANDLED_CAP, '最多 50 条')
  assert.equal(capped[0], CODE)
  assert.equal(HANDLED_CAP, 50)
})

test('removeHandled / isHandled：反悔（又贴一次）能从清单里拿掉', () => {
  assert.deepEqual(removeHandled([CODE, OTHER], CODE), [OTHER])
  assert.deepEqual(removeHandled([OTHER], CODE), [OTHER])
  assert.deepEqual(removeHandled([CODE], '不是口令'), [CODE], '认不出的不动清单')
  assert.equal(isHandled([CODE], CODE), true)
  assert.equal(isHandled([CODE], OTHER), false)
  assert.equal(isHandled([CODE], '不是口令'), false)
})

test('clipboard.share_code 回 {code, from?}：署名不再拼进 code 里（以前 &from= 会被 findCode 吃掉）', () => {
  assert.deepEqual(clipboardReply(`复制 FAMILIAR-E8NV-PH5G-R4XP-2HH6 打开`), { code: CODE }, '没有署名就只回口令')
  assert.deepEqual(clipboardReply('https://familiar.yoliyoli.uk/s#FAMILIAR-E8NV-PH5G-R4XP-2HH6&from=%E8%80%81%E7%8E%8B'),
    { code: CODE, from: '老王' }, '署名单独一个字段，% 解码')
  assert.deepEqual(clipboardReply(`FAMILIAR-E8NV-PH5G-R4XP-2HH6&from=Wang`), { code: CODE, from: 'Wang' }, '旧串里带 &from= 也解析出来一起回')
  assert.deepEqual(clipboardReply('这里没有口令'), { code: null })
  assert.deepEqual(clipboardReply(null), { code: null })
  assert.deepEqual(clipboardReply(`FAMILIAR-E8NV-PH5G-R4XP-2HH6&from=${'王'.repeat(30)}`).from.length, 20, '署名最多 20 字（与 web / macOS 一致）')
})

test('① clear(handled=X) 之后 clipboard.share_code 不再回 X；clear() 全清后正常回（这就是「不用这条算力」在 Windows 上失效的那个 bug）', () => {
  const m = memStore()
  const text = `https://familiar.yoliyoli.uk/s#${CODE}&from=%E8%80%81%E7%8E%8B`
  // 装核之前：剪贴板里这条口令是「待接收」
  assert.deepEqual(clipboardReply(text, m.handled), { code: CODE, from: '老王' })
  // web 的 markAsked 发 share.pending.clear {handled: code}
  clearPending(m.store, CODE, m.clearPendingFile)
  assert.deepEqual(m.handled, [CODE], '记进已处理清单')
  assert.equal(m.cleared, 1, '待接收那份照样清掉')
  // 装完核入口换成 127.0.0.1:<端口>（另一个 origin），壳再读剪贴板：不许再弹
  assert.deepEqual(clipboardReply(text, m.handled), { code: null }, '已处理的口令不再回')
  // 别的口令不受影响（清单是逐条的，不是一刀切）
  assert.deepEqual(clipboardReply(`#${OTHER}`, m.handled), { code: OTHER })
  // 不带 handled 的 clear（换一条码 / 重新接收别的东西）：只清待接收那份，已处理清单不动
  clearPending(m.store, undefined, m.clearPendingFile)
  assert.deepEqual(m.handled, [CODE], '不带 handled 时清单不动')
  assert.equal(m.cleared, 2, '待接收那份照样清掉')
  assert.deepEqual(clipboardReply(text, m.handled), { code: null })
  // 清单被清空（全清）之后又能正常回：这条走的是 store 的落盘口，bridge 只在带 handled 时往里加
  m.reset()
  assert.deepEqual(clipboardReply(text, m.handled), { code: CODE, from: '老王' })
})

test('① share.pending.set（又贴一次）把口令从已处理清单里拿掉，下次启动又认得出', () => {
  const m = memStore([CODE])
  const got = setPending(m.store, CODE, m.savePending)
  assert.equal(got, CODE, '存进待接收')
  assert.equal(m.pending, CODE)
  assert.deepEqual(m.handled, [], '已处理清单里拿掉（同 macOS handledCodes(removing:)）')
  assert.deepEqual(clipboardReply(`#${CODE}`, m.handled), { code: CODE }, '又认得出')
})

test('① 已处理清单认不出 / 空参数时不动清单（不能让一次误发把清单清空）', () => {
  const m = memStore([CODE])
  clearPending(m.store, '', m.clearPendingFile)
  clearPending(m.store, null, m.clearPendingFile)
  clearPending(m.store, 42, m.clearPendingFile)
  assert.deepEqual(m.handled, [CODE])
  assert.equal(m.cleared, 3, '待接收那份每次都清')
})
