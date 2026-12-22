// 干什么：运行中心「占着的环境」栏的人话（lib/runtimeEnv）：四种叫法固定、状态词（重启后只剩记录的窗口不写「在用」）、谁要的、占多少（采不到写「—」）、
//         限额没生效要直说、残留清理文案；文案里不出现「沙箱」「租约」「登记」。
// 怎么跑（web/ 下）：npx rolldown test/runtimeEnv.test.ts --file /tmp/runtimeEnv.test.mjs --platform node && node --test /tmp/runtimeEnv.test.mjs
// 需要：web/node_modules；纯函数，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { envBy, envKind, envLimit, envMeta, envSince, envState, envUsage, residueDone, residueLine, type EnvRow } from '../src/lib/runtimeEnv'

const row = (x: Partial<EnvRow> = {}): EnvRow => ({ rt_id: 'rt_1', kind: 'browser_window', ref: 'bt1', title: '看购物车', by: 'you', since: 1000, state: 'using', usage: null,
  limits: { ok: null, why: [] }, stoppable: true, run: { kind: 'browser', key: 'bt1' }, ...x })

test('四种叫法固定', () => {
  assert.deepEqual(['browser_window', 'bg_command', 'phone_screen', 'friend_pc'].map(envKind), ['浏览器窗口', '后台命令', '手机后台屏', '朋友的云电脑'])
})

test('状态：重启后列回来的窗口写「进程已回收，只剩记录」，不写在用；磁盘暂停说原因', () => {
  assert.equal(envState(row()), '在用')
  assert.equal(envState(row({ state: 'reclaimed' })), '进程已回收，只剩记录')
  assert.equal(envState(row({ state: 'closing' })), '正在关')
  assert.equal(envState(row({ state: 'paused' })), '已暂停')
  assert.equal(envState(row({ state: 'paused', reason: 'disk_readonly' })), '已暂停（磁盘快满了）')
})

test('谁要的 / 开了多久 / 占多少', () => {
  assert.deepEqual([envBy('you'), envBy('schedule'), envBy('familiar'), envBy(null)], ['你交办的', '定时任务', 'mili 自己', ''])
  assert.equal(envSince(null), '')
  assert.equal(envSince(1000, 1000 * 1000 + 5 * 60 * 1000), '开了 5 分钟')
  assert.equal(envUsage(null), '占用 —')
  assert.equal(envUsage({ rss_mb: null, procs: null }), '占用 —')
  assert.equal(envUsage({ rss_mb: 812.4, procs: 7 }), '占内存 812 MB，7 个进程')
  assert.equal(envMeta(row({ usage: { rss_mb: 10, procs: 2 } }), 1000 * 1000 + 60 * 1000), '你交办的 · 开了 1 分钟 · 占内存 10 MB，2 个进程 · 在用')
})

test('限额没生效要直说；没问题或不知道不说', () => {
  assert.equal(envLimit({ ok: false, why: ['这台机器没开放 CPU 限额', '没有 systemd'] }), '限额没生效：这台机器没开放 CPU 限额、没有 systemd')
  assert.equal(envLimit({ ok: false, why: [] }), '限额没生效：原因不明')
  assert.equal(envLimit({ ok: true, why: [] }), '')
  assert.equal(envLimit({ ok: null, why: [] }), '')
})

test('残留清理文案', () => {
  assert.equal(residueLine(3), '有 3 处没人用的临时文件')
  assert.equal(residueDone(2), '清理了 2 处残留')
  assert.equal(residueDone(0), '没有需要清理的')
})

test('栏里的字不含禁用词', () => {
  const all = [...['browser_window', 'bg_command', 'phone_screen', 'friend_pc', 'x'].map(envKind), envState(row()), envState(row({ state: 'reclaimed' })), envState(row({ state: 'paused', reason: 'disk_readonly' })),
    envBy('you'), envBy('familiar'), envUsage(null), residueLine(1), residueDone(1)].join('|')
  for (const w of ['沙箱', '租约', '登记', '运行环境', '容器', 'sandbox', 'lease', 'registry']) assert.ok(!all.includes(w), w)
})
