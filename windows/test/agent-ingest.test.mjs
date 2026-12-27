// Windows 会话采集（windows/src/agent-ingest.ts）合成回归：
// runtime 只选匹配 uv.lock 哈希且 .ready 的 envs/<lock_hash>；worker 走 stdin/stdout JSONL 协议；
// 年报只发送匿名 aggregate，正文按 Core 下发的 plan/diff/push 同步。全部使用临时目录里的合成 fixture、注入的 fake child process 与 synthetic RPC。
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { EventEmitter } from 'node:events'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { PassThrough } from 'node:stream'
import { test } from 'node:test'
import {
  LOCAL_PARSER_UNAVAILABLE,
  MAX_AGGREGATE_SESSIONS,
  RUNTIME_MISSING,
  WORKER_MODULE,
  WORKER_PROTOCOL_VERSION,
  buildAggregatePayloads,
  resolveWorkerRuntime,
  runLocalWorker,
  runRound,
  runtimeBundleSources,
  sanitizeCoverage,
  sanitizeSession,
  sanitizeSlice,
  sanitizeWorkerResult,
  selectWorkerPython,
  workerPythonPath,
  yearInTimezone,
} from '../dist/agent-ingest.js'

const sortedKeys = (o) => Object.keys(o).sort()
const key = (n) => `k${String(n).padStart(63, '0')}`
const remoteSource = (id, root = '/synthetic/no-sessions') => ({
  id, agent: id, name: id, fmt: 'jsonl', roots: [root],
  match: { exts: ['.jsonl'], seg: '', names: [], prefix: '', skip_dirs: ['subagents', 'node_modules'] },
  lines: { keep: [], drop: [], cap: 2000 },
})

async function withDir(fn) {
  const dir = await mkdtemp(join(tmpdir(), 'familiar-agent-ingest-legacy-'))
  try { return await fn(dir) } finally { await rm(dir, { recursive: true, force: true }) }
}

async function waitFor(fn, attempts = 200) {
  for (let i = 0; i < attempts; i++) {
    if (fn()) return
    await new Promise((r) => setTimeout(r, 5))
  }
  throw new Error('condition not reached')
}

const layoutFor = (dir) => ({
  runtime: join(dir, 'Core'),
  home: join(dir, 'data'),
  platform: process.platform,
  runtimeDir: join(dir, 'runtime'),
})

async function prepareLockedLayout(dir, lockText = 'uv.lock synthetic fixture\n') {
  const layout = layoutFor(dir)
  const hash = createHash('sha256').update(lockText).digest('hex').slice(0, 12)
  await mkdir(join(layout.runtime, 'core'), { recursive: true })
  await writeFile(join(layout.runtime, 'core', 'uv.lock'), lockText)
  const envDir = join(layout.runtimeDir, 'envs', hash)
  const python = process.platform === 'win32'
    ? join(envDir, 'Scripts', 'python.exe')
    : join(envDir, 'bin', 'python')
  await mkdir(dirname(python), { recursive: true })
  await writeFile(python, '') // fake child process 不会真的执行它
  await writeFile(join(envDir, '.ready'), 'ready\n')
  return { layout, hash, python, envDir }
}

const slice = (extra = {}) => ({
  replay_key: 'b'.repeat(64),
  model: 'synthetic-model',
  service_tier: 'priority',
  long_context: false,
  usage: { input: 10, cached_input: 2, cache_write: 1, output: 3, reasoning: 4 },
  evidence: { reported: ['input'], derived: [], conflicts: [] },
  ...extra,
})

const session = (sessionKey, source, extra = {}) => ({
  session_key: sessionKey,
  source,
  started_at: 100,
  ended_at: 200,
  human: true,
  turns: 2,
  model: 'synthetic-model',
  slices: [slice()],
  ...extra,
})

const workerResult = (sessions, coverageExtra = {}, resultExtra = {}) => ({
  year: 2026,
  timezone: 'UTC',
  parser_version: 'parser-test-1',
  coverage: {
    status: 'complete',
    sources: [...new Set(sessions.map((s) => s.source))],
    files: sessions.length,
    sessions: sessions.length,
    skipped: 0,
    errors: 0,
    ...coverageExtra,
  },
  sessions,
  ...resultExtra,
})

const workerResponse = (sessions, coverageExtra = {}, resultExtra = {}) => ({
  protocol_version: WORKER_PROTOCOL_VERSION,
  ok: true,
  op: 'scan',
  result: workerResult(sessions, coverageExtra, resultExtra),
})

const FORBIDDEN_KEYS = new Set(['text', 'transcript', 'path', 'cwd', 'title', 'tool', 'session_id', 'project'])
function assertNoForbidden(value, p = 'payload') {
  if (Array.isArray(value)) {
    value.forEach((item, i) => assertNoForbidden(item, `${p}[${i}]`))
    return
  }
  if (!value || typeof value !== 'object') return
  for (const [k, item] of Object.entries(value)) {
    assert.equal(FORBIDDEN_KEYS.has(k), false, `${p}.${k} 是不允许上传的字段`)
    assertNoForbidden(item, `${p}.${k}`)
  }
}

/** 合成 child process：不执行真实程序、不读真实家目录，全部由测试喂 stdout / 触发 close。 */
function makeFakeSpawn(behavior = {}) {
  const spawns = []
  const inputs = []
  const spawnImpl = (command, args, options) => {
    const child = new EventEmitter()
    const stdout = new PassThrough()
    const stderr = new PassThrough()
    let input = ''
    child.stdout = stdout
    child.stderr = stderr
    child.killed = []
    child.closed = false
    child.close = (code = 0) => {
      if (child.closed) return
      child.closed = true
      child.emit('close', code, null)
    }
    child.kill = (signal) => {
      child.killed.push(signal)
      behavior.onKill?.({ child, stdout, stderr, signal })
      return true
    }
    child.stdin = {
      on() {},
      end(data) {
        input += typeof data === 'string' ? data : String(data ?? '')
        inputs.push(input)
        if (behavior.onInput) behavior.onInput({ child, stdout, stderr, input })
      },
    }
    const record = { command, args, options, child }
    spawns.push(record)
    if (behavior.onSpawn) behavior.onSpawn({ child, stdout, stderr, record })
    return child
  }
  return { spawnImpl, spawns, inputs }
}

function respondingSpawn(responseOrRaw, { closeCode = 0, stderr = '' } = {}) {
  const raw = typeof responseOrRaw === 'string' ? responseOrRaw : JSON.stringify(responseOrRaw) + '\n'
  return makeFakeSpawn({
    onInput({ child, stdout, stderr: err }) {
      if (stderr) err.write(stderr)
      if (raw) stdout.write(raw)
      setImmediate(() => child.close(closeCode))
    },
  })
}

test('runtime selection: lock hash + .ready only, stale/missing env ignored, Windows python path', () => withDir(async (dir) => {
  const layout = layoutFor(dir)
  const lockText = 'uv.lock synthetic fixture\n'
  const hash = createHash('sha256').update(lockText).digest('hex').slice(0, 12)
  await mkdir(join(layout.runtime, 'core'), { recursive: true })
  await writeFile(join(layout.runtime, 'core', 'uv.lock'), lockText)
  assert.equal(selectWorkerPython(layout), null)
  // 只有旧版本的 env（哈希不匹配）不能顶替
  const staleDir = join(layout.runtimeDir, 'envs', '000000000000')
  const stalePy = process.platform === 'win32' ? join(staleDir, 'Scripts', 'python.exe') : join(staleDir, 'bin', 'python')
  await mkdir(dirname(stalePy), { recursive: true })
  await writeFile(stalePy, '')
  await writeFile(join(staleDir, '.ready'), 'ready')
  assert.equal(selectWorkerPython(layout), null)
  // 哈希匹配但缺 .ready 不算完成
  const envDir = join(layout.runtimeDir, 'envs', hash)
  const py = process.platform === 'win32' ? join(envDir, 'Scripts', 'python.exe') : join(envDir, 'bin', 'python')
  await mkdir(dirname(py), { recursive: true })
  await writeFile(py, '')
  assert.equal(selectWorkerPython(layout), null)
  // .ready 是目录不是文件也不算
  await mkdir(join(envDir, '.ready'))
  assert.equal(selectWorkerPython(layout), null)
  await rm(join(envDir, '.ready'), { recursive: true })
  await writeFile(join(envDir, '.ready'), 'ready\n')
  assert.equal(selectWorkerPython(layout), py)
  assert.equal(selectWorkerPython(layout, hash), py)
  assert.equal(selectWorkerPython(layout, 'not-a-hex-hash'), null)
  assert.equal(selectWorkerPython({ ...layout, runtime: join(dir, 'missing') }), null)
  assert.equal(workerPythonPath(layout, hash), py)
  const win = { ...layout, platform: 'win32', runtimeDir: 'C:\\Users\\u\\AppData\\Local\\Familiar\\runtime' }
  assert.equal(workerPythonPath(win, hash), `C:\\Users\\u\\AppData\\Local\\Familiar\\runtime\\envs\\${hash}\\Scripts\\python.exe`)
  assert.deepEqual(runtimeBundleSources(layout), {
    coreSrc: join(layout.runtime, 'core', 'src'),
    diarySrc: join(layout.runtime, 'diary', 'src'),
  })
}))

test('resolveWorkerRuntime: selector vs layout, context, null/broken selectors', () => withDir(async (dir) => {
  const { layout, hash, python } = await prepareLockedLayout(dir)
  assert.deepEqual(await resolveWorkerRuntime({ layout }), {
    python,
    runtime: layout.runtime,
    coreSrc: join(layout.runtime, 'core', 'src'),
    diarySrc: join(layout.runtime, 'diary', 'src'),
    platform: layout.platform,
    source: 'layout',
    lockHash: hash,
  })
  let ctx
  const picked = await resolveWorkerRuntime({
    layout,
    env: { SYNTHETIC_ENV: '1' },
    platform: 'linux',
    runtimeSelector: (c) => {
      ctx = c
      return { python: ' /synthetic/selected-python ', runtime: '/synthetic/runtime-2', coreSrc: '/synthetic/cs', diarySrc: '/synthetic/ds' }
    },
  })
  assert.equal(picked.python, '/synthetic/selected-python')
  assert.equal(picked.runtime, '/synthetic/runtime-2')
  assert.equal(picked.coreSrc, '/synthetic/cs')
  assert.equal(picked.diarySrc, '/synthetic/ds')
  assert.equal(picked.platform, 'linux')
  assert.equal(picked.source, 'selector')
  assert.equal(ctx.layout, layout)
  assert.equal(ctx.env.SYNTHETIC_ENV, '1')
  assert.equal(ctx.platform, 'linux')
  assert.equal(ctx.coreSrc, join(layout.runtime, 'core', 'src'))
  assert.equal(ctx.diarySrc, join(layout.runtime, 'diary', 'src'))
  const fromString = await resolveWorkerRuntime({ layout, runtimeSelector: () => python })
  assert.equal(fromString.python, python)
  assert.equal(fromString.runtime, layout.runtime)
  assert.equal(fromString.source, 'selector')
  assert.equal(await resolveWorkerRuntime({ layout, runtimeSelector: () => null }), null)
  assert.equal(await resolveWorkerRuntime({ layout, runtimeSelector: () => '   ' }), null)
  assert.equal(await resolveWorkerRuntime({ layout, runtimeSelector: () => ({ python: '' }) }), null)
  assert.equal(await resolveWorkerRuntime({ layout, runtimeSelector: () => { throw new Error('selector boom') } }), null)
  assert.equal(await resolveWorkerRuntime({ env: {} }), null)
  const direct = await resolveWorkerRuntime({
    env: {},
    platform: 'linux',
    coreSrc: '/synthetic/core-src',
    diarySrc: '/synthetic/diary-src',
    runtime: '/synthetic/runtime',
    runtimeSelector: () => ({ python: '/synthetic/python', runtime: '' }),
  })
  assert.equal(direct.python, '/synthetic/python')
  assert.equal(direct.runtime, '/synthetic/runtime')
  assert.equal(direct.coreSrc, '/synthetic/core-src')
  assert.equal(direct.diarySrc, '/synthetic/diary-src')
}))

test('yearInTimezone uses target timezone and falls back for invalid timezone', () => {
  const newYearUtcEvening = Date.UTC(2025, 11, 31, 20, 0, 0)
  assert.equal(yearInTimezone(newYearUtcEvening, 'Asia/Shanghai'), 2026)
  assert.equal(yearInTimezone(newYearUtcEvening, 'UTC'), 2025)
  assert.equal(yearInTimezone(Date.UTC(2025, 5, 1, 12, 0, 0), 'Not/A_TimeZone'), 2025)
})

test('worker v1 protocol: stdin JSON line, chunked stdout JSONL, stderr isolated, sanitized allowlist, child cleaned', async () => {
  const request = {
    op: 'scan', protocol_version: WORKER_PROTOCOL_VERSION, identity_secret: 's'.repeat(64),
    home: '/synthetic/home', year: 2026, timezone: 'UTC', sources: ['claude'],
    blocked: ['/synthetic/private'], parser_version: 'parser-test-1',
  }
  const response = {
    protocol_version: WORKER_PROTOCOL_VERSION, ok: true, op: 'scan',
    result: {
      year: 2026, timezone: 'UTC', parser_version: 'parser-test-1',
      coverage: {
        status: 'complete', sources: ['claude', 'claude', '', 3], files: 1, sessions: 1,
        skipped: 0, errors: 0, started_at: 1, finished_at: 2, reason: '',
        path: '/private/coverage', extra: 'PRIVATE_COVERAGE',
      },
      sessions: [session('a'.repeat(64), 'claude', {
        estimated: true, usage_missing: 1,
        text: 'PRIVATE_TEXT', transcript: 'PRIVATE_TRANSCRIPT', path: '/private/path', cwd: '/private/cwd',
        title: 'PRIVATE_TITLE', tool: 'PRIVATE_TOOL', session_id: 'PRIVATE_SID', project: 'PRIVATE_PROJECT',
        extra: 'PRIVATE_SESSION',
        slices: [slice({
          text: 'PRIVATE_SLICE_TEXT', path: '/private/slice', extra: 'PRIVATE_SLICE',
          usage: { input: 10, cached_input: 2, cache_write: 1, output: 3, reasoning: 4, total: 999 },
          evidence: { reported: ['input', 'bogus', 'input'], derived: ['cache_write'], conflicts: [], parser: 'PRIVATE_PARSER' },
        })],
      })],
    },
  }
  const raw = JSON.stringify(response) + '\r\n\n'
  const fake = makeFakeSpawn({
    onInput({ child, stdout, stderr }) {
      stderr.write('STDERR_SHOULD_NOT_ENTER_RPC\n')
      stdout.write(raw.slice(0, 11))
      setImmediate(() => {
        stdout.write(raw.slice(11, 73))
        setImmediate(() => {
          stdout.write(raw.slice(73))
          setImmediate(() => child.close(0))
        })
      })
    },
  })
  const out = await runLocalWorker({
    python: '/synthetic/Scripts/python.exe', request,
    coreSrc: 'C:\\Core\\core\\src', diarySrc: 'C:\\Core\\diary\\src',
    env: { SYNTHETIC_FLAG: '1', PYTHONNOUSERSITE: '' }, cwd: '/synthetic/cwd', platform: 'win32',
    timeoutMs: 5000, spawnImpl: fake.spawnImpl,
  })
  assert.equal(fake.spawns.length, 1)
  assert.equal(fake.inputs.length, 1)
  assert.equal(fake.inputs[0].endsWith('\n'), true)
  assert.deepEqual(JSON.parse(fake.inputs[0]), request)
  const spawn = fake.spawns[0]
  assert.equal(spawn.command, '/synthetic/Scripts/python.exe')
  assert.deepEqual(spawn.args, ['-m', WORKER_MODULE])
  assert.equal(spawn.options.windowsHide, true)
  assert.deepEqual(spawn.options.stdio, ['pipe', 'pipe', 'pipe'])
  assert.equal(spawn.options.cwd, '/synthetic/cwd')
  assert.equal(spawn.options.env.PYTHONPATH, 'C:\\Core\\core\\src;C:\\Core\\diary\\src')
  assert.equal(spawn.options.env.PYTHONUTF8, '1')
  assert.equal(spawn.options.env.PYTHONIOENCODING, 'utf-8')
  assert.equal(spawn.options.env.PYTHONDONTWRITEBYTECODE, '1')
  assert.equal(spawn.options.env.PYTHONNOUSERSITE, '1')
  assert.equal(spawn.options.env.SYNTHETIC_FLAG, '1')
  assert.equal(spawn.args.includes(request.identity_secret), false)
  assert.equal(spawn.options.env.PYTHONPATH.includes(request.identity_secret), false)
  const blob = JSON.stringify(out)
  assert.equal(blob.includes('STDERR_SHOULD_NOT_ENTER_RPC'), false)
  for (const marker of [
    'PRIVATE_TEXT', 'PRIVATE_TRANSCRIPT', 'PRIVATE_TITLE', 'PRIVATE_TOOL', 'PRIVATE_SID',
    'PRIVATE_PROJECT', 'PRIVATE_SLICE_TEXT', 'PRIVATE_PARSER', 'PRIVATE_COVERAGE',
    'PRIVATE_SESSION', 'PRIVATE_SLICE', '/private/',
  ]) {
    assert.equal(blob.includes(marker), false, `${marker} 不能进入结果`)
  }
  assertNoForbidden(out)
  assert.deepEqual(sortedKeys(out), ['coverage', 'parser_version', 'sessions', 'timezone', 'year'])
  assert.deepEqual(sortedKeys(out.coverage), [
    'errors', 'files', 'finished_at', 'reason', 'sessions', 'skipped', 'sources', 'started_at', 'status',
  ])
  assert.deepEqual(out.coverage.sources, ['claude'])
  assert.equal(out.coverage.status, 'complete')
  assert.deepEqual(sortedKeys(out.sessions[0]), [
    'ended_at', 'estimated', 'human', 'model', 'session_key', 'slices', 'source', 'started_at', 'turns', 'usage_missing',
  ])
  assert.deepEqual(sortedKeys(out.sessions[0].slices[0]), ['evidence', 'long_context', 'model', 'replay_key', 'service_tier', 'usage'])
  assert.deepEqual(out.sessions[0].slices[0].usage, { input: 10, cached_input: 2, cache_write: 1, output: 3, reasoning: 4 })
  assert.deepEqual(out.sessions[0].slices[0].evidence, { reported: ['input'], derived: ['cache_write'], conflicts: [] })
  assert.equal(spawn.child.closed, true)
  assert.deepEqual(spawn.child.killed, [])
})

test('worker protocol rejects malformed / mismatched / failing responses without leaking stderr', async () => {
  const request = {
    op: 'scan', protocol_version: WORKER_PROTOCOL_VERSION, identity_secret: 's'.repeat(64),
    home: '/synthetic/home', year: 2026, timezone: 'UTC',
  }
  const options = (fake, extra = {}) => ({
    python: '/synthetic/python', request, coreSrc: '/synthetic/core', diarySrc: '/synthetic/diary',
    env: {}, platform: 'linux', timeoutMs: 5000, spawnImpl: fake.spawnImpl, ...extra,
  })
  const errorFor = async (raw, predicate, extra = {}) => {
    const fake = respondingSpawn(raw)
    await assert.rejects(runLocalWorker(options(fake, extra)), predicate)
    return fake
  }
  await errorFor('not-json\n', /worker stdout line is not JSON/)
  const good = workerResponse([session('a'.repeat(64), 'claude')])
  await errorFor(JSON.stringify({ ...good, protocol_version: WORKER_PROTOCOL_VERSION + 1 }) + '\n', /protocol_version mismatch/)
  await errorFor(
    JSON.stringify({ protocol_version: WORKER_PROTOCOL_VERSION, ok: false, error: { code: 'parser_boom', detail: 'PRIVATE' } }) + '\n',
    (err) => err?.code === 'parser_boom' && /worker rejected request: parser_boom/.test(err.message),
  )
  await errorFor(JSON.stringify({ ...good, op: 'other' }) + '\n', /worker op mismatch/)
  await errorFor('\n\n', /worker produced no response/)
  const nonzero = respondingSpawn(JSON.stringify(good) + '\n', { closeCode: 2 })
  await assert.rejects(runLocalWorker(options(nonzero)), /worker exited 2/)
  const badResult = workerResponse([session('a'.repeat(64), 'claude', { started_at: 200, ended_at: 1 })])
  await errorFor(JSON.stringify(badResult) + '\n', /worker result invalid: session\.ended_at/)
  const stderrFake = respondingSpawn('not-json\n', { stderr: 'STDERR_PRIVATE\n' })
  await assert.rejects(runLocalWorker(options(stderrFake)), (err) => (
    /not JSON/.test(err.message) && !String(err.message).includes('STDERR_PRIVATE')
  ))
  // 没有 python 时直接报 runtime_missing，不 spawn、不回退
  const never = makeFakeSpawn()
  await assert.rejects(runLocalWorker(options(never, { python: '   ' })), (err) => (
    err?.code === RUNTIME_MISSING && err?.reason === LOCAL_PARSER_UNAVAILABLE && /worker python missing/.test(err.message)
  ))
  assert.equal(never.spawns.length, 0)
  // spawn ENOENT 也映射到 runtime_missing / local_parser_unavailable
  const enoent = makeFakeSpawn({
    onSpawn({ child }) {
      setImmediate(() => {
        const err = new Error('spawn ENOENT')
        err.code = 'ENOENT'
        child.emit('error', err)
      })
    },
  })
  await assert.rejects(runLocalWorker(options(enoent)), (err) => (
    err?.code === RUNTIME_MISSING && err?.reason === LOCAL_PARSER_UNAVAILABLE && /worker python not found/.test(err.message)
  ))
})

test('worker timeout and abort kill child and wait for close before rejecting', async () => {
  const request = {
    op: 'scan', protocol_version: WORKER_PROTOCOL_VERSION, identity_secret: 's'.repeat(64),
    home: '/synthetic/home', year: 2026, timezone: 'UTC',
  }
  const base = {
    python: '/synthetic/python', request, coreSrc: '/synthetic/core', diarySrc: '/synthetic/diary',
    env: {}, platform: 'linux',
  }
  const timedOut = makeFakeSpawn({})
  const timeoutPromise = runLocalWorker({ ...base, timeoutMs: 30, spawnImpl: timedOut.spawnImpl })
  let timeoutSettled = false
  timeoutPromise.then(() => { timeoutSettled = true }, () => { timeoutSettled = true })
  await waitFor(() => timedOut.spawns[0]?.child.killed.length === 1)
  assert.deepEqual(timedOut.spawns[0].child.killed, ['SIGKILL'])
  await new Promise((r) => setTimeout(r, 15))
  assert.equal(timeoutSettled, false, 'timeout 必须等子进程 close 才 settle')
  timedOut.spawns[0].child.close(null)
  await assert.rejects(timeoutPromise, /worker timeout/)

  const ac = new AbortController()
  const aborted = makeFakeSpawn({})
  const abortPromise = runLocalWorker({ ...base, timeoutMs: 5000, signal: ac.signal, spawnImpl: aborted.spawnImpl })
  ac.abort()
  await waitFor(() => aborted.spawns[0]?.child.killed.length === 1)
  assert.deepEqual(aborted.spawns[0].child.killed, ['SIGKILL'])
  aborted.spawns[0].child.close(null)
  await assert.rejects(abortPromise, (err) => err?.name === 'AbortError' && /worker aborted/.test(err.message))

  const pre = new AbortController()
  pre.abort()
  const never = makeFakeSpawn({})
  await assert.rejects(
    runLocalWorker({ ...base, timeoutMs: 5000, signal: pre.signal, spawnImpl: never.spawnImpl }),
    (err) => err?.name === 'AbortError',
  )
  assert.equal(never.spawns.length, 0)
})

test('anonymous payload allowlist: sanitizers keep only contract fields, drop private data, reject malformed fields', () => {
  const raw = {
    year: 2026, timezone: 'UTC', parser_version: 'parser-test-1', secret: 'PRIVATE_TOP',
    coverage: {
      status: 'complete', source: 'synthetic', sources: ['claude', 'claude', '', 'codex', 5],
      files: 3, sessions: 2, skipped: 1, errors: 0, started_at: 10, finished_at: 20,
      reason: '', path: '/private/coverage', extra: 'PRIVATE_COVERAGE',
    },
    sessions: [session('a'.repeat(64), 'claude', {
      text: 'PRIVATE_TEXT', estimated: true, usage_missing: 2, extra: 'PRIVATE_SESSION',
      slices: [slice({
        text: 'PRIVATE_SLICE',
        usage: { input: 1, cached_input: 2, cache_write: 3, output: 4, reasoning: 5, total: 99 },
        evidence: { reported: ['input', 'input', 'bogus'], derived: ['cache_write'], conflicts: ['output'], parser: 'PRIVATE_PARSER' },
        extra: 'PRIVATE_SLICE_EXTRA',
      })],
    })],
    extra: 'PRIVATE_RESULT',
  }
  const out = sanitizeWorkerResult(raw)
  assertNoForbidden(out)
  const blob = JSON.stringify(out)
  for (const marker of [
    'PRIVATE_TOP', 'PRIVATE_COVERAGE', 'PRIVATE_TEXT', 'PRIVATE_SESSION',
    'PRIVATE_SLICE', 'PRIVATE_PARSER', 'PRIVATE_RESULT', '/private/',
  ]) {
    assert.equal(blob.includes(marker), false, `${marker} 不能进入结果`)
  }
  assert.deepEqual(sortedKeys(out), ['coverage', 'parser_version', 'sessions', 'timezone', 'year'])
  assert.deepEqual(sortedKeys(out.coverage), [
    'errors', 'files', 'finished_at', 'reason', 'sessions', 'skipped', 'source', 'sources', 'started_at', 'status',
  ])
  assert.deepEqual(out.coverage.sources, ['claude', 'codex'])
  assert.deepEqual(sortedKeys(out.sessions[0]), [
    'ended_at', 'estimated', 'human', 'model', 'session_key', 'slices', 'source', 'started_at', 'turns', 'usage_missing',
  ])
  assert.deepEqual(sortedKeys(out.sessions[0].slices[0]), ['evidence', 'long_context', 'model', 'replay_key', 'service_tier', 'usage'])
  assert.deepEqual(sortedKeys(out.sessions[0].slices[0].usage), ['cache_write', 'cached_input', 'input', 'output', 'reasoning'])
  assert.deepEqual(out.sessions[0].slices[0].usage, { input: 1, cached_input: 2, cache_write: 3, output: 4, reasoning: 5 })
  assert.deepEqual(out.sessions[0].slices[0].evidence, { reported: ['input'], derived: ['cache_write'], conflicts: ['output'] })
  assert.equal(out.coverage.status, 'complete')

  assert.deepEqual(sanitizeCoverage({ sources: [] }), { status: 'complete', sources: [] })
  const fallback = sanitizeWorkerResult(
    { coverage: { sources: [] }, sessions: [] },
    { year: 2025, timezone: 'UTC', parser_version: 'fallback' },
  )
  assert.deepEqual([fallback.year, fallback.timezone, fallback.parser_version, fallback.sessions], [2025, 'UTC', 'fallback', []])
  assert.throws(() => sanitizeWorkerResult({ coverage: { sources: [] }, sessions: [] }), /worker result invalid: year/)
  assert.throws(() => sanitizeSession(session('a'.repeat(64), 'claude', { started_at: 200, ended_at: 1 })), /worker result invalid: session\.ended_at/)
  assert.throws(() => sanitizeSession(session('bad key', 'claude')), /worker result invalid: session\.session_key/)
  assert.throws(() => sanitizeSlice(slice({ long_context: 'no' })), /worker result invalid: slice\.long_context/)
  assert.throws(
    () => sanitizeSlice(slice({ usage: { input: -1, cached_input: 0, cache_write: 0, output: 0 } })),
    /worker result invalid: slice\.usage\.input/,
  )
  assert.throws(
    () => sanitizeSlice(slice({ usage: { input: 1.5, cached_input: 0, cache_write: 0, output: 0 } })),
    /worker result invalid: slice\.usage\.input/,
  )
  const tooMany = workerResult(Array.from({ length: MAX_AGGREGATE_SESSIONS + 1 }, (_, i) => session(key(i), 'claude')))
  assert.throws(() => sanitizeWorkerResult(tooMany), /worker result invalid: sessions/)
})

test('buildAggregatePayloads: per-source chunks, same generation, partial then only last complete, allowlist only', () => {
  const keys = Array.from({ length: 5 }, (_, i) => key(i + 1))
  const sessions = [
    session(keys[0], 'codex'),
    session(keys[1], 'claude'),
    session(keys[2], 'claude'),
    session(keys[3], 'codex'),
    session(keys[4], 'claude'),
  ]
  const result = sanitizeWorkerResult(workerResult(sessions, { status: 'complete', sources: ['claude', 'codex'] }))
  const payloads = buildAggregatePayloads({ deviceId: 'win-device-1', result, generation: 'gen-fixed-1', maxSessions: 2 })
  assert.equal(payloads.length, 3)
  assert.deepEqual(payloads.map((p) => p.sessions.map((s) => s.session_key)), [
    [keys[1], keys[2]],
    [keys[4]],
    [keys[0], keys[3]],
  ])
  assert.deepEqual(payloads.map((p) => p.complete), [false, false, true])
  assert.deepEqual(payloads.map((p) => p.coverage.status), ['partial', 'partial', 'complete'])
  for (const p of payloads) {
    assert.deepEqual(sortedKeys(p), ['complete', 'coverage', 'device_id', 'generation', 'parser_version', 'sessions', 'timezone', 'year'])
    assert.equal(p.device_id, 'win-device-1')
    assert.equal(p.generation, 'gen-fixed-1')
    assert.equal(p.year, 2026)
    assert.equal(p.timezone, 'UTC')
    assert.equal(p.parser_version, 'parser-test-1')
    assertNoForbidden(p)
  }
  // 按字节上限切（至少 1024 字节），不丢会话、只在最后一批 complete
  const byBytes = buildAggregatePayloads({ deviceId: 'win-device-1', result, generation: 'gen-bytes', maxBytes: 1024 })
  assert.ok(byBytes.length > 1)
  assert.deepEqual(byBytes.flatMap((p) => p.sessions.map((s) => s.session_key)).sort(), [...keys].sort())
  assert.deepEqual(byBytes.map((p) => p.complete), byBytes.map((_, i) => i === byBytes.length - 1))
  // 上游 coverage 本身不是 complete：任何一批都不标 complete
  const partialResult = sanitizeWorkerResult(workerResult(
    [session(keys[0], 'codex'), session(keys[1], 'claude')],
    { status: 'partial', sources: ['claude', 'codex'] },
  ))
  const partialPayloads = buildAggregatePayloads({ deviceId: 'win-device-1', result: partialResult, generation: 'gen-partial', maxSessions: 1 })
  assert.equal(partialPayloads.length, 2)
  assert.ok(partialPayloads.every((p) => p.complete === false && p.coverage.status === 'partial'))
  // 没有会话也发一批空 aggregate（不丢覆盖状态）
  const emptyResult = sanitizeWorkerResult(workerResult([], { status: 'complete', sources: [] }))
  const empty = buildAggregatePayloads({ deviceId: 'win-device-1', result: emptyResult, generation: 'gen-empty' })
  assert.equal(empty.length, 1)
  assert.deepEqual(empty[0].sessions, [])
  assert.equal(empty[0].complete, true)
  assert.equal(empty[0].coverage.status, 'complete')
})

test('runRound: plan -> local worker aggregate; empty transcript roots add no raw pages', () => withDir(async (dir) => {
  const { layout, python } = await prepareLockedLayout(dir)
  const home = join(dir, 'synthetic-home')
  await mkdir(home, { recursive: true })
  const secret = 's'.repeat(64)
  const rawSessions = [
    session('1'.repeat(64), 'claude', {
      text: 'PRIVATE_CLAUDE_1', cwd: '/private/cwd', project: 'private-project',
      title: 'PRIVATE_TITLE', session_id: 'PRIVATE_RAW_ID',
    }),
    session('2'.repeat(64), 'claude', { cwd: '/private/cwd', path: '/private/path' }),
    session('3'.repeat(64), 'codex', {
      path: '/private/codex.jsonl', session_id: 'PRIVATE_RAW_ID_2', transcript: 'PRIVATE_TRANSCRIPT',
    }),
  ]
  const response = workerResponse(
    rawSessions,
    { status: 'complete', sources: ['claude', 'codex'], files: 3, sessions: 3, skipped: 0, errors: 0, path: '/private/coverage' },
    { year: 2026, timezone: 'Asia/Shanghai', parser_version: 'parser-v1' },
  )
  const plan = {
    on: true, identity_secret: secret, year: 2026, timezone: 'Asia/Shanghai', parser_version: 'parser-v1',
    sources: [{ ...remoteSource('claude'), enabled: true }, { ...remoteSource('codex') }, { ...remoteSource('cursor'), enabled: false }],
    blocked: ['/synthetic-private'],
    advice: { wait_ms: 200_000 },
  }
  const calls = []
  const statuses = []
  const sleeps = []
  const call = async (method, params) => {
    calls.push({ method, params })
    if (method === 'agents.ingest.plan') return plan
    if (method === 'agents.ingest.aggregate') return { added: params.sessions.length }
    throw new Error(`unexpected RPC ${method}`)
  }
  const worker = makeFakeSpawn({
    onInput({ child, stdout, stderr }) {
      stderr.write('STDERR_SHOULD_NOT_ENTER_RPC\n')
      stdout.write(JSON.stringify(response) + '\n')
      setImmediate(() => child.close(0))
    },
  })
  const r = await runRound({
    call, deviceId: 'win-device-1', home, env: { SYNTHETIC_FLAG: '1' }, platform: 'windows', layout,
    spawnImpl: worker.spawnImpl, sleep: async (ms) => { sleeps.push(ms) },
    generation: () => 'gen-fixed-1', onStatus: (s) => statuses.push(s),
  })
  assert.equal(r.on, true)
  assert.equal(r.status, 'ok')
  assert.equal(r.state, 'ok')
  assert.equal(r.added, 3)
  assert.equal(r.pushed, 2)
  assert.equal(r.sessions, 3)
  assert.equal(r.batches, 2)
  assert.equal(r.generation, 'gen-fixed-1')
  assert.equal(r.yielded, false)
  assert.equal(r.more, false)
  assert.equal(r.runtimeMissing, undefined)
  assert.deepEqual(r.sources, ['claude', 'codex'])

  assert.equal(worker.spawns.length, 1)
  assert.equal(worker.spawns[0].command, python)
  const { coreSrc, diarySrc } = runtimeBundleSources(layout)
  assert.equal(worker.spawns[0].options.env.PYTHONPATH, `${coreSrc}${process.platform === 'win32' ? ';' : ':'}${diarySrc}`)
  assert.equal(worker.spawns[0].args.includes(secret), false)
  assert.equal(worker.spawns[0].options.env.PYTHONPATH.includes(secret), false)
  assert.equal(worker.inputs[0].endsWith('\n'), true)
  assert.deepEqual(JSON.parse(worker.inputs[0]), {
    op: 'scan', protocol_version: WORKER_PROTOCOL_VERSION, identity_secret: secret, home,
    year: 2026, timezone: 'Asia/Shanghai', sources: ['claude', 'codex'],
    blocked: ['/synthetic-private'], parser_version: 'parser-v1',
  })

  assert.deepEqual(calls.map((c) => c.method), ['agents.ingest.plan', 'agents.ingest.aggregate', 'agents.ingest.aggregate'])
  assert.equal(calls.some((c) => c.method === 'agents.ingest.diff' || c.method === 'agents.ingest.push'), false, '空的合成根目录没有 transcript pages')
  assert.deepEqual(calls[0].params, { device_id: 'win-device-1', platform: 'windows', home })
  const aggs = calls.slice(1).map((c) => c.params)
  for (const p of aggs) {
    assert.deepEqual(sortedKeys(p), ['complete', 'coverage', 'device_id', 'generation', 'parser_version', 'sessions', 'timezone', 'year'])
    assert.deepEqual(sortedKeys(p.coverage), ['errors', 'files', 'sessions', 'skipped', 'sources', 'status'])
    assert.equal(p.device_id, 'win-device-1')
    assert.equal(p.generation, 'gen-fixed-1')
    assert.equal(p.year, 2026)
    assert.equal(p.timezone, 'Asia/Shanghai')
    assert.equal(p.parser_version, 'parser-v1')
    assertNoForbidden(p)
  }
  assert.deepEqual(aggs.map((p) => p.sessions.map((s) => s.source)), [['claude', 'claude'], ['codex']])
  assert.deepEqual(aggs.map((p) => p.complete), [false, true])
  assert.deepEqual(aggs.map((p) => p.coverage.status), ['partial', 'complete'])
  const blob = JSON.stringify(aggs)
  for (const marker of [
    'PRIVATE_CLAUDE_1', 'PRIVATE_TITLE', 'PRIVATE_RAW_ID', 'PRIVATE_TRANSCRIPT',
    '/private/', 'STDERR_SHOULD_NOT_ENTER_RPC',
  ]) {
    assert.equal(blob.includes(marker), false, `${marker} 不能进入 aggregate`)
  }
  assert.deepEqual(sleeps, [120_000])
  assert.deepEqual(statuses.map((s) => s.status), ['scanning', 'ok'])
}))

test('runRound: plan off and yield stop before runtime/worker; invalid plan rejected', async () => {
  const layout = { runtime: '/synthetic/Core', home: '/synthetic/data', platform: process.platform, runtimeDir: '/synthetic/runtime' }
  let selectorCalls = 0
  const noSelector = () => { selectorCalls++; return '/synthetic/python' }
  const makeDeps = (planRaw) => {
    const calls = []
    return {
      calls,
      deps: {
        call: async (method, params) => {
          calls.push([method, params])
          if (method === 'agents.ingest.plan') return planRaw
          throw new Error(`unexpected RPC ${method}`)
        },
        deviceId: 'win-device-1', home: '/synthetic/home', env: {}, platform: 'windows', layout,
        runtimeSelector: noSelector, spawnImpl: makeFakeSpawn().spawnImpl, sleep: async () => {},
      },
    }
  }
  const statuses = []
  const offDeps = makeDeps({ on: false, reason: 'core_reads_local', sources: [] })
  const off = await runRound({ ...offDeps.deps, onStatus: (s) => statuses.push(s) })
  assert.equal(off.on, false)
  assert.equal(off.reason, 'core_reads_local')
  assert.equal(off.status, 'core_reads_local')
  assert.equal(off.state, 'off')
  assert.equal(off.added, 0)
  assert.equal(off.pushed, 0)
  assert.equal(off.yielded, false)
  assert.equal(selectorCalls, 0)
  assert.deepEqual(offDeps.calls.map(([m]) => m), ['agents.ingest.plan'])
  assert.deepEqual(statuses, [{ status: 'core_reads_local', state: 'off', reason: 'core_reads_local' }])

  const plainOffDeps = makeDeps({ on: false, sources: [] })
  const plainOff = await runRound(plainOffDeps.deps)
  assert.deepEqual([plainOff.on, plainOff.status, plainOff.state, plainOff.reason], [false, 'off', 'off', undefined])
  assert.deepEqual(plainOffDeps.calls.map(([m]) => m), ['agents.ingest.plan'])

  const yieldedDeps = makeDeps({ on: true, advice: { yield: true }, identity_secret: 's'.repeat(64), sources: [] })
  const yielded = await runRound(yieldedDeps.deps)
  assert.equal(yielded.on, true)
  assert.equal(yielded.status, 'yielded')
  assert.equal(yielded.state, 'yielded')
  assert.equal(yielded.yielded, true)
  assert.equal(yielded.more, true)
  assert.equal(selectorCalls, 0)
  assert.deepEqual(yieldedDeps.calls.map(([m]) => m), ['agents.ingest.plan'])

  const invalidDeps = makeDeps(null)
  await assert.rejects(runRound(invalidDeps.deps), /agents\.ingest\.plan returned invalid response/)
  assert.equal(selectorCalls, 0)
  assert.deepEqual(invalidDeps.calls.map(([m]) => m), ['agents.ingest.plan'])
})

test('runRound: runtime_missing / spawn ENOENT / worker failure never fall back to raw RPC', async () => {
  const layout = { runtime: '/synthetic/NoEnvCore', home: '/synthetic/data', platform: process.platform, runtimeDir: '/synthetic/no-runtime' }
  const plan = { on: true, identity_secret: 's'.repeat(64), sources: [remoteSource('claude')] }
  const planCall = (calls, value) => async (method, params) => {
    calls.push([method, params])
    if (method === 'agents.ingest.plan') return value
    throw new Error(`unexpected RPC ${method}`)
  }

  let calls = []
  let statuses = []
  const logs = []
  let selected = 0
  const missing = await runRound({
    call: planCall(calls, plan), deviceId: 'win-device-1', home: '/synthetic/home', env: {}, platform: 'windows', layout,
    runtimeSelector: () => { selected++; return null }, spawnImpl: makeFakeSpawn().spawnImpl,
    sleep: async () => {}, onStatus: (s) => statuses.push(s), log: (m) => logs.push(m),
  })
  assert.equal(selected, 1)
  assert.equal(missing.on, true)
  assert.equal(missing.status, RUNTIME_MISSING)
  assert.equal(missing.state, RUNTIME_MISSING)
  assert.equal(missing.reason, LOCAL_PARSER_UNAVAILABLE)
  assert.equal(missing.runtimeMissing, true)
  assert.equal(missing.added, 0)
  assert.equal(missing.pushed, 0)
  assert.deepEqual(statuses, [{ status: 'runtime_missing', state: 'runtime_missing', reason: 'local_parser_unavailable' }])
  assert.ok(logs.some((l) => l.includes('runtime_missing') && l.includes('local_parser_unavailable')))
  assert.deepEqual(calls.map(([m]) => m), ['agents.ingest.plan'])

  // 未注入 selector 时，layout 里没有匹配的 envs/<lock_hash> 也报 runtime_missing
  calls = []
  const noEnv = await runRound({
    call: planCall(calls, plan), deviceId: 'win-device-1', home: '/synthetic/home', env: {}, platform: 'windows', layout,
    sleep: async () => {},
  })
  assert.equal(noEnv.status, RUNTIME_MISSING)
  assert.equal(noEnv.reason, LOCAL_PARSER_UNAVAILABLE)
  assert.equal(noEnv.runtimeMissing, true)
  assert.deepEqual(calls.map(([m]) => m), ['agents.ingest.plan'])

  // worker spawn ENOENT 也是 runtime_missing，不发 aggregate
  calls = []
  const enoentSpawn = makeFakeSpawn({
    onSpawn({ child }) {
      setImmediate(() => {
        const err = new Error('spawn ENOENT')
        err.code = 'ENOENT'
        child.emit('error', err)
      })
    },
  })
  const enoent = await runRound({
    call: planCall(calls, plan), deviceId: 'win-device-1', home: '/synthetic/home', env: {}, platform: 'windows', layout,
    runtimeSelector: () => '/synthetic/python', spawnImpl: enoentSpawn.spawnImpl, sleep: async () => {},
  })
  assert.equal(enoent.status, RUNTIME_MISSING)
  assert.equal(enoent.reason, LOCAL_PARSER_UNAVAILABLE)
  assert.equal(enoent.runtimeMissing, true)
  assert.deepEqual(calls.map(([m]) => m), ['agents.ingest.plan'])

  // 缺 identity_secret：在 runtime 已就绪后报 local_parser_unavailable / identity_secret_missing
  calls = []
  const noSecret = await runRound({
    call: planCall(calls, { on: true, sources: [remoteSource('claude')] }),
    deviceId: 'win-device-1', home: '/synthetic/home', env: {}, platform: 'windows', layout,
    runtimeSelector: () => '/synthetic/python', spawnImpl: makeFakeSpawn().spawnImpl, sleep: async () => {},
  })
  assert.equal(noSecret.on, true)
  assert.equal(noSecret.status, LOCAL_PARSER_UNAVAILABLE)
  assert.equal(noSecret.state, LOCAL_PARSER_UNAVAILABLE)
  assert.equal(noSecret.reason, 'identity_secret_missing')
  assert.equal(noSecret.runtimeMissing, undefined)
  assert.deepEqual(calls.map(([m]) => m), ['agents.ingest.plan'])

  // worker 普通失败：报 local_parser_unavailable / worker_failed，不发 aggregate
  calls = []
  const failing = makeFakeSpawn({ onInput({ child }) { setImmediate(() => child.close(1)) } })
  const failed = await runRound({
    call: planCall(calls, plan), deviceId: 'win-device-1', home: '/synthetic/home', env: {}, platform: 'windows', layout,
    runtimeSelector: () => '/synthetic/python', spawnImpl: failing.spawnImpl, sleep: async () => {},
  })
  assert.equal(failed.status, LOCAL_PARSER_UNAVAILABLE)
  assert.equal(failed.state, LOCAL_PARSER_UNAVAILABLE)
  assert.equal(failed.reason, 'worker_failed')
  assert.equal(failed.runtimeMissing, undefined)
  assert.deepEqual(calls.map(([m]) => m), ['agents.ingest.plan'])
})

test('runRound: worker abort and aggregate yield preserve transcript sync ordering', async () => {
  const layout = { runtime: '/synthetic/Core', home: '/synthetic/data', platform: process.platform, runtimeDir: '/synthetic/runtime' }
  const secret = 's'.repeat(64)
  const sourceList = [remoteSource('claude'), remoteSource('codex')]
  const plan = {
    on: true, identity_secret: secret, sources: sourceList, year: 2026, timezone: 'UTC',
    parser_version: 'parser-v1', advice: { wait_ms: 0 },
  }
  const ac = new AbortController()
  const calls = []
  const hanging = makeFakeSpawn({})
  const pending = runRound({
    call: async (method, params) => {
      calls.push([method, params])
      if (method === 'agents.ingest.plan') return plan
      throw new Error(`unexpected RPC ${method}`)
    },
    deviceId: 'win-device-1', home: '/synthetic/home', env: {}, platform: 'windows', layout,
    runtimeSelector: () => '/synthetic/python', spawnImpl: hanging.spawnImpl, sleep: async () => {}, signal: ac.signal,
  })
  await waitFor(() => hanging.spawns.length === 1)
  ac.abort()
  await waitFor(() => hanging.spawns[0].child.killed.length === 1)
  hanging.spawns[0].child.close(null)
  const aborted = await pending
  assert.equal(aborted.on, true)
  assert.equal(aborted.status, 'aborted')
  assert.equal(aborted.state, 'aborted')
  assert.equal(aborted.reason, 'aborted')
  assert.equal(aborted.yielded, true)
  assert.equal(aborted.more, true)
  assert.equal(aborted.added, 0)
  assert.equal(aborted.pushed, 0)
  assert.deepEqual(calls.map(([m]) => m), ['agents.ingest.plan'])

  const ac2 = new AbortController()
  const calls2 = []
  const response = workerResponse([
    session('1'.repeat(64), 'claude'),
    session('2'.repeat(64), 'codex'),
  ], { status: 'complete', sources: ['claude', 'codex'] })
  const worker = makeFakeSpawn({
    onInput({ child, stdout }) {
      stdout.write(JSON.stringify(response) + '\n')
      setImmediate(() => child.close(0))
    },
  })
  const between = await runRound({
    call: async (method, params) => {
      calls2.push([method, params])
      if (method === 'agents.ingest.plan') return { ...plan, advice: { wait_ms: 5 } }
      if (method === 'agents.ingest.aggregate') return { added: params.sessions.length }
      throw new Error(`unexpected RPC ${method}`)
    },
    deviceId: 'win-device-1', home: '/synthetic/home', env: {}, platform: 'windows', layout,
    runtimeSelector: () => '/synthetic/python', spawnImpl: worker.spawnImpl,
    sleep: async () => { ac2.abort() }, generation: 'gen-abort', signal: ac2.signal,
  })
  assert.equal(between.on, true)
  assert.equal(between.status, 'aborted')
  assert.equal(between.state, 'aborted')
  assert.equal(between.reason, 'aborted')
  assert.equal(between.yielded, true)
  assert.equal(between.more, true)
  assert.equal(between.added, 1)
  assert.equal(between.pushed, 1)
  assert.equal(between.generation, 'gen-abort')
  assert.deepEqual(calls2.map(([m]) => m), ['agents.ingest.plan', 'agents.ingest.aggregate'])
})
