// 干什么：恢复 / 重置失败（T-089）：Core 已自动回到之前时照显示它的原话（写着用的哪份备份），其他错误不露原文。
//   forget_pending（磁盘不够、备份里的内容还没跟着删）已不再由 Core 返回，提示和用例一起删掉（换库待决恢复见 test/recovery.test.ts）。
// 怎么跑（web/ 下）：npx rolldown test/dataOps.test.ts --file /tmp/dataOps.test.mjs --platform node && node --test /tmp/dataOps.test.mjs
// 需要：web/node_modules；不连 Core（CoreError 就是假后端回的错）。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { confirmParam, confirmReady, dataOpError, markDataOp, rawSkippedNote, reloadOnReplaced, salvageNote, verifyMode, verifyParam, type Confirm } from '../src/lib/dataOps'
import { CoreError } from '../src/lib/client'

test('rolled_back 照显示 Core 的原话', () => {
  const raw = '刚才的恢复没有做完（OSError），数据已经回到恢复之前的样子。'
  assert.equal(dataOpError(new CoreError('rolled_back', raw), '恢复失败'), raw)
  assert.equal(dataOpError(new CoreError('disk_full', '磁盘空间不够导出：大约要 3.0 GB，只剩 1.0 GB。清出空间后再试'), '导出失败'), '磁盘空间不够导出：大约要 3.0 GB，只剩 1.0 GB。清出空间后再试')
  assert.equal(dataOpError(new CoreError('internal', '恢复失败，回退也没成功。开始前的备份还在'), '恢复失败'), '恢复失败，回退也没成功。开始前的备份还在')
})

test('其他错误用固定文案、不露原文', () => {
  assert.equal(dataOpError(new CoreError('busy', 'Traceback ...'), '恢复失败'), '恢复失败')
  assert.equal(dataOpError(new CoreError('internal'), '恢复失败'), '恢复失败')
  assert.match(dataOpError(new CoreError('unsupported_archive', 'x'), '恢复失败'), /不是 Familiar 导出的数据/)
  assert.equal(dataOpError(new TypeError('Failed to fetch'), '恢复失败'), '恢复失败')
})

test('坏库抢救提示：抢救不了指去备份，没丢不提，过 7 天不提', () => {
  const at = 1_800_000_000_000
  assert.match(salvageNote({ ok: false, copied: 0, lost: 0, at }, at + 1000) ?? '', /用这份恢复/)
  assert.match(salvageNote({ ok: true, copied: 120, lost: 3, at }, at) ?? '', /救回了 120 条/)
  assert.equal(salvageNote({ ok: true, copied: 120, lost: 0, unreadable: [], at }, at), null)
  assert.equal(salvageNote({ ok: false, copied: 0, lost: 0, at }, at + 8 * 24 * 3600_000), null)
  assert.equal(salvageNote(undefined, at), null)
})

test('别的设备恢复 / 重置（data.replaced）：整页重拉；发起的这端不跟着重载', () => {
  let n = 0
  const reload = () => { n++ }
  assert.equal(reloadOnReplaced({ type: 'event', event: 'data.replaced' }, reload), true)
  assert.equal(reloadOnReplaced({ type: 'event', event: 'tasks.updated' }, reload), false)
  markDataOp(true)
  assert.equal(reloadOnReplaced({ type: 'event', event: 'data.replaced' }, reload), false)
  markDataOp(false)
  assert.equal(n, 1)
})

test('导出时原图超过上限：说没带上几张、恢复后看不到原图；都带上了不提', () => {
  const size = (b: number) => `${b}B`
  assert.match(rawSkippedNote({ files: 3, bytes: 30, skipped_files: 2, skipped_bytes: 20, limit: 40 }, size) ?? '', /2 张原图（20B）.*40B/)
  assert.equal(rawSkippedNote({ files: 3, bytes: 30, skipped_files: 0, skipped_bytes: 0, limit: 40 }, size), null)
  assert.equal(rawSkippedNote(undefined, size), null)
})

test('导出包太大传不回来或解不开：先说明；传得回来不提', async () => {
  const { restoreFitNote } = await import('../src/lib/dataOps')
  const fmt = (b: number) => `${b}B`
  assert.match(restoreFitNote({ ok: false, upload_limit: 40, unzip_limit: 80, unzipped: 50 }, 60, fmt) ?? '', /60B.*40B.*传不回来/)
  assert.match(restoreFitNote({ ok: false, upload_limit: 40, unzip_limit: 80, unzipped: 90 }, 30, fmt) ?? '', /90B.*80B.*恢复不了/)
  assert.equal(restoreFitNote({ ok: true, upload_limit: 40, unzip_limit: 80, unzipped: 10 }, 5, fmt), null)
  assert.equal(restoreFitNote(undefined, 5, fmt), null)
})

test('重置 / 恢复前验证（R3-37）：壳能弹系统验证就用它，否则 Core 要口令才问口令；系统验证没过不发请求', async () => {
  assert.equal(verifyMode(true, 'passphrase'), 'device')
  assert.equal(verifyMode(false, 'passphrase'), 'passphrase')
  assert.equal(verifyMode(false, 'none'), 'none')
  assert.equal(verifyMode(false, undefined), 'none')
  const never = async () => { throw new Error('不该调原生') }
  assert.deepEqual(await verifyParam('passphrase', 'pw-123456', never), { passphrase: 'pw-123456' })
  assert.deepEqual(await verifyParam('none', '', never), {})
  assert.deepEqual(await verifyParam('device', '', async () => ({ ok: true })), { device: true })
  assert.equal(await verifyParam('device', '', async () => ({ ok: false })), null)
  assert.equal(await verifyParam('device', '', async () => null), null)
  assert.equal(dataOpError(new CoreError('verify_failed', 'x'), '兜底'), '登录口令不对。')
  assert.equal(dataOpError(new CoreError('forbidden', 'x'), '兜底').includes('只有你自己的设备'), true)
})

test('没设登录口令：网页走确认，别的设备允许了、或输对那句话且倒计时走完才算好', () => {
  assert.equal(verifyMode(false, 'confirm'), 'confirm')
  assert.equal(verifyMode(true, 'confirm'), 'device')
  const dev: Confirm = { id: 'dcf_1', mode: 'device', devices: ['手机'], status: 'pending', waited: true, typed: '' }
  assert.equal(confirmReady(dev), false)
  assert.equal(confirmReady({ ...dev, status: 'denied' }), false)
  assert.equal(confirmReady({ ...dev, status: 'approved' }), true)
  assert.deepEqual(confirmParam({ ...dev, status: 'approved' }), { confirm_id: 'dcf_1' })
  const typed: Confirm = { id: 'dcf_2', mode: 'typed', phrase: '删除全部数据', status: 'pending', waited: false, typed: '删除全部数据' }
  assert.equal(confirmReady(typed), false)
  assert.equal(confirmReady({ ...typed, waited: true, typed: '删除数据' }), false)
  assert.equal(confirmReady({ ...typed, waited: true, typed: ' 删除全部数据 ' }), true)
  assert.deepEqual(confirmParam(typed), { confirm_id: 'dcf_2', phrase: '删除全部数据' })
  assert.equal(confirmReady(null), false)
  assert.match(dataOpError(new CoreError('confirm_pending'), 'x'), /另一台设备上允许/)
})

test('恢复确认框的分享那一句（DEC-103）：这台有就留这台的，这台自己的备份不问，别的电脑的问搬不搬', async () => {
  const { shareAsk } = await import('../src/lib/dataOps')
  assert.equal(shareAsk({ shares: 0, local_shares: 0 }), null)
  assert.equal(shareAsk({ shares: 2, local_shares: 1, same_host: true }), 'local')
  assert.equal(shareAsk({ shares: 2, local_shares: 0, same_host: true }), 'same')
  assert.equal(shareAsk({ shares: 2, local_shares: 0, same_host: false }), 'ask')
  assert.equal(shareAsk({ shares: 2, local_shares: 0 }), 'ask')
})
