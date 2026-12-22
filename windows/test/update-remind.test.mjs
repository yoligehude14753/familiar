import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdtempSync, readFileSync, readdirSync } from 'node:fs'
import { tmpdir } from 'node:os'
import * as path from 'node:path'
import { test } from 'node:test'
import { AUTO_GAP_MS, UPDATE_OFF, Updater, autoThrottled } from '../dist/update.js'
import { RENOTIFY_MS, Reminder, SNOOZE_MS, remindsUpdate, updateLabels } from '../dist/update-remind.js'

test('later: not asked again until you have left the window and come back after the snooze; a newer build is asked at once', () => {
  const r = new Reminder()
  assert.equal(r.shouldAsk(500, 0), true)
  r.asked(500)
  assert.equal(r.shouldAsk(500, 0), false, 'already on screen')
  r.snooze(500, 0)
  assert.equal(r.shouldAsk(500, SNOOZE_MS + 1), false, 'never left the window')
  r.left()
  assert.equal(r.shouldAsk(500, SNOOZE_MS - 1), false, 'left, but too soon')
  assert.equal(r.shouldAsk(500, SNOOZE_MS), true)
  assert.equal(r.shouldAsk(501, 1), true, 'a newer build')
})

test('system notification: once per build, then again after RENOTIFY_MS if still not installed', () => {
  const r = new Reminder()
  assert.equal(r.shouldNotify(500, 0), true)
  r.notified(500, 0)
  assert.equal(r.shouldNotify(500, 1000), false)
  assert.equal(r.shouldNotify(500, RENOTIFY_MS - 1), false)
  assert.equal(r.shouldNotify(500, RENOTIFY_MS), true, 'missed it for a day: nudge again')
  assert.equal(r.shouldNotify(500, -1), true, 'clock went back')
  assert.equal(r.shouldNotify(501, 1000), true)
  assert.equal(updateLabels('zh').readyBody('0.3.9.67'), '我已经把 0.3.9.67 下好了，点一下就能安装。')
  assert.equal(updateLabels('en').readyTitle, 'The new version is ready')
})

const pkg = (build, bytes) => ({ build, bytes, sha: createHash('sha256').update(bytes).digest('hex') })
const served = (state) => async (url) => {
  state.calls.push(url)
  if (state.offline) throw new Error('offline')
  const p = state.pkg
  if (url.includes('/manifest')) return new Response(JSON.stringify({ version: `0.3.9.${p.build}+${p.build}`, build: p.build, url: `/v1/app/windows-zh-${p.build}.exe`, sha256: p.sha, size: p.bytes.length }))
  return new Response(state.broken ? Buffer.from('x'.repeat(p.bytes.length)) : p.bytes)
}

test('auto check (page connected to Core): throttled, no "checking", offline keeps the status', async () => {
  assert.equal(autoThrottled(1000, -Infinity), false)
  assert.equal(autoThrottled(1000 + AUTO_GAP_MS - 1, 1000), true)
  assert.equal(autoThrottled(1000 + AUTO_GAP_MS, 1000), false)
  assert.equal(autoThrottled(500, 1000), false, 'clock went back')
  const st = { calls: [], pkg: pkg(500, Buffer.from('installer 500')) }
  const seen = []
  const u = new Updater({ dir: mkdtempSync(path.join(tmpdir(), 'familiar-upd-')), build: 499, locale: 'zh', fetch: served(st), onChange: (s) => seen.push(s.state) })
  assert.equal((await u.check('https://e/', false, true, 0)).state, 'ready')
  assert.deepEqual(seen, ['downloading', 'ready'], 'no checking state for a background check')
  const n = st.calls.length
  await u.check('https://e/', false, true, AUTO_GAP_MS - 1)
  assert.equal(st.calls.length, n, 'within a minute: not asked again')
  st.offline = true
  assert.equal((await u.check('https://e/', false, true, AUTO_GAP_MS)).state, 'ready', 'offline background check keeps ready')
})

test('a newer release does not throw away the downloaded one: kept until the newer one is verified', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'familiar-upd-'))
  const st = { calls: [], pkg: pkg(500, Buffer.from('installer 500')) }
  const u = new Updater({ dir, build: 499, locale: 'zh', fetch: served(st) })
  await u.check('https://e/')
  const first = u.ready.file
  st.pkg = pkg(501, Buffer.from('installer 501!'))
  st.broken = true
  assert.deepEqual(await u.check('https://e/'), { state: 'ready', version: '0.3.9.500' }, 'newer one failed: the old one is still ready')
  assert.equal(u.ready.build, 500)
  assert.deepEqual(readdirSync(dir), [path.basename(first)])
  st.broken = false
  assert.deepEqual(await u.check('https://e/'), { state: 'ready', version: '0.3.9.501' })
  assert.deepEqual(readdirSync(dir), ['Familiar-Setup-501.exe'], 'old one removed once the newer one is ready')
  assert.equal(readFileSync(u.ready.file, 'utf8'), 'installer 501!')
})

// ---- BUG-28 三态：「没有更新服务」不该弹出任何「有新版本」，也不该说成「检查失败」 ----
/** Core 明说「这个安装没有更新服务」时的 404（error.code = no_update_service，reason 可缺） */
const noService = (reason) => new Response(JSON.stringify({ error: reason ? { code: 'no_update_service', reason } : { code: 'no_update_service' } }), { status: 404 })

// main.ts 的提醒只认两件事：remindsUpdate(status)（只有 ready 为真）、以及 updater.ready（托盘「重启更新」、系统通知、
// 前台对话框都挂在它上面）。off 态两件都不给：没有版本可提，于是既没有「有新版本 x」也没有「检查失败」，提醒器一次都不该被喂
test('no update service: nothing to remind about — no version, no ready package, no failure', async () => {
  // 判据本身：off / failed / latest / 没有状态都不提醒，只有真下好了才提醒
  assert.equal(remindsUpdate({ state: 'ready' }), true)
  for (const state of ['off', 'failed', 'latest', 'checking', 'downloading', 'install_failed', 'idle']) assert.equal(remindsUpdate({ state }), false, state)
  assert.equal(remindsUpdate(null), false, '状态还没来')
  assert.equal(remindsUpdate(undefined), false)
  const cases = [
    [['https://ota.example/'], 'dev_build', '站点明说自编译'],
    [[UPDATE_OFF], 'disabled', '配置把更新关掉'],
    [[], 'no_channel', '一个能问的地方都没有'],
  ]
  for (const [bases, reason, why] of cases) {
    const seen = []
    const u = new Updater({
      dir: mkdtempSync(path.join(tmpdir(), 'familiar-upd-off-')), build: 599, locale: 'zh',
      fetch: async () => noService(reason),
      onChange: (status, ready) => seen.push({ state: status.state, version: status.version, ready: ready ? ready.build : null }),
    })
    const st = await u.check(bases)
    assert.deepEqual(st, { state: 'off', reason }, why)
    assert.equal(remindsUpdate(st), false, `${why}：不提醒`)
    assert.equal(st.version, undefined, `${why}：没有下好的版本，弹不出「有新版本」`)
    assert.equal(u.ready, null, `${why}：没有就绪的包，托盘「重启更新」/ 系统通知 / 前台对话框都不会起来`)
    assert.deepEqual(seen.filter((s) => s.state === 'ready' || s.state === 'downloading'), [], `${why}：一次都没走到「下好了」`)
    assert.deepEqual(seen.filter((s) => s.ready !== null), [], `${why}：onChange 从未交出下好的包（托盘的唯一入口）`)
    assert.deepEqual(seen.filter((s) => s.state === 'failed' || s.state === 'install_failed'), [], `${why}：也不是「检查失败」`)
  }
  // 真连不上（failed）同样不提醒：没有更新服务和检查失败都不该冒「有新版本」，也不该冒一条失败通知
  const down = new Updater({ dir: mkdtempSync(path.join(tmpdir(), 'familiar-upd-off-')), build: 599, locale: 'zh', fetch: async () => { throw new Error('offline') } })
  const failed = await down.check(['https://ota.example/'])
  assert.deepEqual(failed, { state: 'failed' })
  assert.equal(remindsUpdate(failed), false)
  // 提醒层本身没有 off / failed 的文案：它只会说「有新版本 x」和「x 下好了」两句，
  // off 的那句话在关于页（web/src/lib/aboutUpdate.ts 的 updateOffText，按 reason 分 dev_build / disabled / 其余）
  for (const locale of ['zh', 'en']) {
    const L = updateLabels(locale)
    assert.deepEqual(Object.keys(L).sort(), ['ask', 'askDetail', 'later', 'now', 'readyBody', 'readyTitle'], locale)
    assert.doesNotMatch(L.readyTitle, /失败|failed|error/i, locale)
    assert.doesNotMatch(L.askDetail, /失败|failed|error/i, locale)
  }
})

// 原因码要活着到页面：main.ts 用 JSON.stringify(status) 塞进 executeJavaScript，bridge 的 UpdateStatus 也是同一条链
test('the off reason survives the wire: JSON round-trip keeps state and reason', async () => {
  const u = new Updater({ dir: mkdtempSync(path.join(tmpdir(), 'familiar-upd-off-')), build: 599, locale: 'zh', fetch: async () => noService('dev_build') })
  const st = await u.check(['https://ota.example/'])
  const wire = JSON.parse(JSON.stringify(st))
  assert.deepEqual(wire, { state: 'off', reason: 'dev_build' })
  assert.equal(typeof wire.reason, 'string', '原因码是字符串（关于页照它挑句子），不是 undefined / 对象')
  // 配置关掉的那一路同样带着原因码过去（关于页说「自动更新已关闭」而不是「这个版本不提供自动更新」）
  const off = await u.check([UPDATE_OFF])
  assert.deepEqual(JSON.parse(JSON.stringify(off)), { state: 'off', reason: 'disabled' })
  assert.equal(JSON.parse(JSON.stringify(u.status)).reason, 'disabled', 'updater.status 上也还在（启动时的 __PAM_NATIVE__.update_status）')
})
