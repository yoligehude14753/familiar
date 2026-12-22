// npx @yoliyoli/familiar owner set-passphrase / reset-passphrase / recovery-code：经正在运行的 Familiar 的本机回环入口（POST /v1/local/cli）找回口令；没在运行 / 没有数据就说清楚，不新建任何东西。
// 全部用临时 HOME、本机假服务，不碰真实系统、不连外网。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
import * as nodePath from 'node:path'
import { main, parseArgs } from '../bin/familiar.mjs'
import { ownerCommand, candidateDirs } from '../lib/owner.mjs'
import { MESSAGES } from '../lib/i18n.mjs'
import { fakeServer, makeDataDir, sandbox } from './helpers.mjs'

const GOOD = 'a good passphrase 1'

function frames(...fs) { return fs.map((f) => JSON.stringify(f)).join('\n') + '\n' }

function box(platform, { lines = [GOOD], tty = false } = {}) {
  const sb = sandbox(platform)
  const written = []
  const ctx = sb.ctx({ fetch: globalThis.fetch, write: (s) => written.push(s), isTty: () => tty, readLine: async () => lines.shift() ?? '',
    promptHidden: async () => lines.shift() ?? '' })
  return { sb, ctx, written }
}

async function running(sb, dirName, reply) {
  const srv = await fakeServer(reply)
  makeDataDir(sb, sb.path(dirName), { coreJson: { pid: 1, role: 'serve', port: srv.port, token: 'loopback-test-token', ready: true } })
  return srv
}

test('parseArgs：owner 的操作名和 --stdin / --data-dir', () => {
  const o = parseArgs(['owner', 'reset-passphrase', '--stdin', '--data-dir', '/x/y'])
  assert.equal(o.cmd, 'owner'); assert.equal(o.op, 'reset-passphrase'); assert.equal(o.stdin, true); assert.equal(o.dataDir, '/x/y')
  assert.equal(parseArgs(['owner', 'recovery-code', '--data-dir=/z']).dataDir, '/z')
  assert.equal(parseArgs(['install']).op, '')
})

for (const [platform, dir] of [['win32', '.pam-solo'], ['darwin', '.pam-solo'], ['linux', '.pam-own']]) {
  test(`${platform}：数据在 ${dir}，找到正在运行的 Familiar，把新口令交给它并原样打印输出`, async () => {
    const { sb, ctx, written } = box(platform)
    const srv = await running(sb, dir, () => ({ status: 200, raw: frames({ out: '已重设 owner 口令\n' }, { out: '新的恢复码（只显示这一次，请保存）：AAAAA\n' }, { exit: 0 }) }))
    try {
      assert.equal(await main(['owner', 'reset-passphrase'], ctx), 0)
      assert.equal(srv.seen.length, 1)
      assert.equal(srv.seen[0].url, '/v1/local/cli')
      assert.equal(srv.seen[0].headers['x-pam-local'], 'loopback-test-token')
      assert.deepEqual(JSON.parse(srv.seen[0].body), { argv: ['owner', 'reset-passphrase'], secret: GOOD })
      assert.match(written.join(''), /新的恢复码.*AAAAA/)
      assert.equal(existsSync(sb.path('.pam')), false, '没有新建 ~/.pam')
    } finally { await srv.close() }
  })
}

for (const [platform, dir] of [['win32', '.pam-solo'], ['darwin', '.pam-solo'], ['linux', '.pam-own']]) {
  test(`set-passphrase（${platform}）：新口令经回环交给正在运行的 Familiar，argv 是 owner set-passphrase，输出原样打印`, async () => {
    const { sb, ctx, written } = box(platform)
    const srv = await running(sb, dir, () => ({ status: 200, raw: frames({ out: '已设置 owner 口令（owner_id=x；旧令牌已作废）\n' }, { exit: 0 }) }))
    try {
      assert.equal(await main(['owner', 'set-passphrase'], ctx), 0)
      assert.equal(srv.seen.length, 1)
      assert.equal(srv.seen[0].url, '/v1/local/cli')
      assert.equal(srv.seen[0].headers['x-pam-local'], 'loopback-test-token')
      assert.deepEqual(JSON.parse(srv.seen[0].body), { argv: ['owner', 'set-passphrase'], secret: GOOD })
      assert.match(written.join(''), /已设置/)
      assert.equal(existsSync(sb.path('.pam')), false, '没有新建 ~/.pam')
    } finally { await srv.close() }
  })
}

test('set-passphrase：--stdin 读一行；有终端时问两遍、不一致不发；太短不发；没在运行先打开 Familiar', async () => {
  let b = box('win32', { lines: ['short'] })
  let srv = await running(b.sb, '.pam-solo', () => ({ status: 200, raw: frames({ exit: 0 }) }))
  try {
    assert.equal(await main(['owner', 'set-passphrase', '--stdin'], b.ctx), 1)
    assert.match(b.ctx.captured.err.join('\n'), /至少 8/)
    assert.equal(srv.seen.length, 0)
  } finally { await srv.close() }
  b = box('win32', { tty: true, lines: [GOOD, 'something else 22'] })
  srv = await running(b.sb, '.pam-solo', () => ({ status: 200, raw: frames({ exit: 0 }) }))
  try {
    assert.equal(await main(['owner', 'set-passphrase'], b.ctx), 1)
    assert.match(b.ctx.captured.err.join('\n'), /不一致/)
    assert.equal(srv.seen.length, 0)
  } finally { await srv.close() }
  b = box('win32', { tty: true, lines: [GOOD, GOOD] })
  srv = await running(b.sb, '.pam-solo', () => ({ status: 200, raw: frames({ exit: 0 }) }))
  try {
    assert.equal(await main(['owner', 'set-passphrase'], b.ctx), 0)
    assert.deepEqual(JSON.parse(srv.seen[0].body), { argv: ['owner', 'set-passphrase'], secret: GOOD })
  } finally { await srv.close() }
  b = box('win32')
  makeDataDir(b.sb, b.sb.path('.pam-solo'))
  assert.equal(await main(['owner', 'set-passphrase'], b.ctx), 1)
  assert.match(b.ctx.captured.err.join('\n'), /先打开 Familiar/)
  assert.equal(existsSync(b.sb.path('.pam')), false)
})

test('recovery-code：不要口令，直接交给 Familiar', async () => {
  const { sb, ctx, written } = box('linux')
  const srv = await running(sb, '.pam-own', () => ({ status: 200, raw: frames({ out: '新的恢复码：BBBBB\n' }, { exit: 0 }) }))
  try {
    assert.equal(await main(['owner', 'recovery-code'], ctx), 0)
    assert.deepEqual(JSON.parse(srv.seen[0].body), { argv: ['owner', 'recovery-code'] })
    assert.match(written.join(''), /BBBBB/)
  } finally { await srv.close() }
})

test('有终端：问两遍口令，两次不一致就不发', async () => {
  const { sb, ctx } = box('win32', { tty: true, lines: [GOOD, 'something else 22'] })
  const srv = await running(sb, '.pam-solo', () => ({ status: 200, raw: frames({ exit: 0 }) }))
  try {
    assert.equal(await main(['owner', 'reset-passphrase'], ctx), 1)
    assert.match(ctx.captured.err.join('\n'), /不一致/)
    assert.equal(srv.seen.length, 0)
  } finally { await srv.close() }
})

test('口令太短：不发给 Familiar', async () => {
  const { sb, ctx } = box('win32', { lines: ['short'] })
  const srv = await running(sb, '.pam-solo', () => ({ status: 200, raw: frames({ exit: 0 }) }))
  try {
    assert.equal(await main(['owner', 'reset-passphrase', '--stdin'], ctx), 1)
    assert.match(ctx.captured.err.join('\n'), /至少 8/)
    assert.equal(srv.seen.length, 0)
  } finally { await srv.close() }
})

test('Familiar 报错（退出码非 0）：错误文字打到错误输出，命令退出码跟着变', async () => {
  const { sb, ctx } = box('linux')
  const srv = await running(sb, '.pam-own', () => ({ status: 200, raw: frames({ exit: 1, error: '错误：口令至少 8 个字符' }) }))
  try {
    assert.equal(await main(['owner', 'reset-passphrase'], ctx), 1)
    assert.match(ctx.captured.err.join('\n'), /口令至少 8/)
  } finally { await srv.close() }
})

test('回环入口拒绝（403）：说清楚，退出码 1', async () => {
  const { sb, ctx } = box('linux')
  const srv = await running(sb, '.pam-own', () => ({ status: 403, body: { error: { message: 'denied' } } }))
  try {
    assert.equal(await main(['owner', 'recovery-code'], ctx), 1)
    assert.match(ctx.captured.err.join('\n'), /拒绝.*403/)
  } finally { await srv.close() }
})

test('有数据但 Familiar 没在运行（没有 core.json）：让用户先打开 Familiar，不新建任何东西', async () => {
  const { sb, ctx } = box('win32')
  makeDataDir(sb, sb.path('.pam-solo'))
  assert.equal(await main(['owner', 'reset-passphrase'], ctx), 1)
  assert.match(ctx.captured.err.join('\n'), /先打开 Familiar/)
  assert.equal(existsSync(sb.path('.pam')), false)
})

test('core.json 是上次崩溃留下的（端口连不上）：同样让用户先打开 Familiar', async () => {
  const { sb, ctx } = box('win32')
  const srv = await fakeServer(() => null)
  const port = srv.port
  await srv.close()
  makeDataDir(sb, sb.path('.pam-solo'), { coreJson: { pid: 1, role: 'serve', port, token: 't', ready: true } })
  assert.equal(await main(['owner', 'recovery-code'], ctx), 1)
  assert.match(ctx.captured.err.join('\n'), /先打开 Familiar/)
})

test('哪里都没有数据：说清楚去哪台电脑运行 / 怎么指定目录', async () => {
  const { ctx } = box('linux')
  assert.equal(await main(['owner', 'recovery-code'], ctx), 1)
  assert.match(ctx.captured.err.join('\n'), /没有找到 Familiar 的数据.*--data-dir/s)
})

test('--data-dir 只看指定的目录；PAM_HOME 排在默认目录前面', async () => {
  const { sb, ctx } = box('linux')
  const o = parseArgs(['owner', 'recovery-code', '--data-dir', sb.path('custom')])
  assert.deepEqual(candidateDirs(ctx, o), [sb.path('custom')])
  const ctx2 = sb.ctx({ env: { PAM_HOME: sb.path('mine') } })
  assert.deepEqual(candidateDirs(ctx2, parseArgs(['owner', 'recovery-code'])).map((d) => nodePath.basename(d)), ['mine', '.pam-solo', '.pam-own', '.pam'])
})

test('不认识的操作 / 缺操作：用法 + 退出码 2', async () => {
  const { ctx } = box('linux')
  assert.equal(await main(['owner', 'nope'], ctx), 2)
  assert.equal(await main(['owner'], ctx), 2)
  assert.match(ctx.captured.err.join('\n'), /set-passphrase.*reset-passphrase/s)
})

test('提示文字中英文两套都有，并且不出现内部名词', () => {
  const banned = /core|中继|同步|数据空间|token|relay(?!-url)/i
  for (const lang of ['zh', 'en']) for (const k of Object.keys(MESSAGES[lang]).filter((x) => x.startsWith('owner.'))) assert.doesNotMatch(MESSAGES[lang][k], banned, `${lang}:${k}`)
  assert.deepEqual(Object.keys(MESSAGES.zh).filter((k) => k.startsWith('owner.')).sort(), Object.keys(MESSAGES.en).filter((k) => k.startsWith('owner.')).sort())
})
