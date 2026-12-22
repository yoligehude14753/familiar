// 从标准输入读口令：管道、没有换行、分块、空输入、超长输入都要稳定（Node 18/20/22/24 行为不同，曾在 Node 24 上永远读到空串）。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { PassThrough, Readable } from 'node:stream'
import * as nodePath from 'node:path'
import { fileURLToPath } from 'node:url'
import { MAX_LINE_CHARS, readFirstLine } from '../lib/ctx.mjs'
import { fakeServer, makeDataDir, sandbox } from './helpers.mjs'

const BIN = nodePath.join(nodePath.dirname(fileURLToPath(import.meta.url)), '..', 'bin', 'familiar.mjs')
const GOOD = '十七个字符的口令abcdefgh'

const feed = (...chunks) => { const s = new PassThrough(); chunks.forEach((c) => s.write(c)); s.end(); return s }

test('readFirstLine：一行带换行', async () => {
  assert.equal(await readFirstLine(feed(GOOD + '\n')), GOOD)
})

test('readFirstLine：CRLF 去掉；没有换行（流直接结束）也读得到', async () => {
  assert.equal(await readFirstLine(feed(GOOD + '\r\n')), GOOD)
  assert.equal(await readFirstLine(feed(GOOD)), GOOD)
})

test('readFirstLine：只取第一行，后面的内容不要', async () => {
  assert.equal(await readFirstLine(feed(GOOD + '\n第二行\n')), GOOD)
})

test('readFirstLine：延迟到达、被切成几块（含切在多字节字符中间）', async () => {
  const bytes = Buffer.from(GOOD + '\n')
  const s = new PassThrough()
  const p = readFirstLine(s)
  s.write(bytes.subarray(0, 4)) // 「十」的第 4 个字节起切开：4 = 一个汉字 3 字节 + 1
  await new Promise((r) => setTimeout(r, 20))
  s.write(bytes.subarray(4, 9))
  await new Promise((r) => setTimeout(r, 20))
  s.end(bytes.subarray(9))
  assert.equal(await p, GOOD)
})

test('readFirstLine：Windows 管道带的 BOM 去掉', async () => {
  assert.equal(await readFirstLine(feed('\ufeff' + GOOD + '\r\n')), GOOD)
})

test('readFirstLine：空输入 → 空串（不挂住）', async () => {
  assert.equal(await readFirstLine(feed()), '')
  assert.equal(await readFirstLine(feed('\n')), '')
  assert.equal(await readFirstLine(Readable.from([])), '')
})

test('readFirstLine：超长输入读到上限就停（不等流结束），返回比上限长，由调用方拒绝', async () => {
  const s = new PassThrough() // 不 end：证明它不会一直等
  const p = readFirstLine(s)
  s.write('x'.repeat(MAX_LINE_CHARS + 10))
  const got = await p
  assert.ok(got.length > MAX_LINE_CHARS)
  const big = await readFirstLine(feed('y'.repeat(1_000_000)))
  assert.ok(big.length > MAX_LINE_CHARS && big.length <= 1_000_000)
})

test('readFirstLine：读完后不再监听（进程能正常退出）', async () => {
  const s = feed(GOOD + '\n')
  await readFirstLine(s)
  assert.equal(s.listenerCount('data'), 0)
})

test('readFirstLine：流出错就 reject', async () => {
  const s = new PassThrough()
  const p = readFirstLine(s)
  s.destroy(new Error('boom'))
  await assert.rejects(p, /boom/)
})

// —— 端到端：真的起一个 node 子进程，经真管道把口令送进 `familiar owner reset-passphrase --stdin` ——
async function runCli(input, { closeStdin = true, op = 'reset-passphrase' } = {}) {
  const sb = sandbox('linux')
  const srv = await fakeServer(() => ({ status: 200, raw: JSON.stringify({ out: 'ok\n' }) + '\n' + JSON.stringify({ exit: 0 }) + '\n' }))
  const dir = sb.path('.pam-solo')
  makeDataDir(sb, dir, { coreJson: { pid: 1, role: 'serve', port: srv.port, token: 'loopback-test-token', ready: true } })
  const child = spawn(process.execPath, [BIN, 'owner', op, '--stdin', '--data-dir', dir],
    { env: { ...sb.env, PATH: process.env.PATH }, stdio: ['pipe', 'pipe', 'pipe'] })
  let out = '', err = ''
  child.stdout.on('data', (d) => (out += d)); child.stderr.on('data', (d) => (err += d))
  const exited = new Promise((r) => child.on('close', r))
  child.stdin.on('error', () => {}) // 命令读够就退出，管道另一头可能先断（EPIPE）
  if (input !== null) child.stdin.write(input)
  if (closeStdin) child.stdin.end()
  const timer = setTimeout(() => child.kill('SIGKILL'), 15000)
  const code = await exited
  clearTimeout(timer)
  const seen = srv.seen.map((r) => JSON.parse(r.body))
  await srv.close()
  return { code, out, err, seen }
}

test('端到端：管道里送一行口令 → 原样交给 Familiar，退出码 0', async () => {
  const r = await runCli(GOOD + '\n')
  assert.equal(r.code, 0, r.err)
  assert.deepEqual(r.seen, [{ argv: ['owner', 'reset-passphrase'], secret: GOOD }])
})

test('端到端：set-passphrase 走同一条读取路径', async () => {
  const r = await runCli(GOOD + '\n', { op: 'set-passphrase' })
  assert.equal(r.code, 0, r.err)
  assert.deepEqual(r.seen, [{ argv: ['owner', 'set-passphrase'], secret: GOOD }])
})

test('端到端：没有换行、口令后直接关管道也行', async () => {
  const r = await runCli(GOOD)
  assert.equal(r.code, 0, r.err)
  assert.equal(r.seen[0].secret, GOOD)
})

test('端到端：口令送出后不关管道（保持打开）也不会挂住', async () => {
  const sb = sandbox('linux')
  const srv = await fakeServer(() => ({ status: 200, raw: JSON.stringify({ exit: 0 }) + '\n' }))
  const dir = sb.path('.pam-solo')
  makeDataDir(sb, dir, { coreJson: { pid: 1, role: 'serve', port: srv.port, token: 't', ready: true } })
  const child = spawn(process.execPath, [BIN, 'owner', 'reset-passphrase', '--stdin', '--data-dir', dir], { env: { ...sb.env, PATH: process.env.PATH }, stdio: ['pipe', 'pipe', 'pipe'] })
  const exited = new Promise((r) => child.on('close', r))
  child.stdin.write(GOOD + '\n') // 不 end
  const timer = setTimeout(() => child.kill('SIGKILL'), 15000)
  const code = await exited
  clearTimeout(timer)
  assert.equal(code, 0)
  assert.equal(srv.seen.length, 1)
  await srv.close()
})

test('端到端：空输入 → 报「至少 8 个字符」，退出码 1，不发给 Familiar', async () => {
  for (const input of ['', '\n']) {
    const r = await runCli(input)
    assert.equal(r.code, 1)
    assert.match(r.err, /至少 8/)
    assert.equal(r.seen.length, 0)
  }
})

test('端到端：超长输入 → 报「太长」，退出码 1，不发给 Familiar，不卡', async () => {
  const r = await runCli('z'.repeat(2_000_000) + '\n')
  assert.equal(r.code, 1)
  assert.match(r.err, /太长/)
  assert.equal(r.seen.length, 0)
})
