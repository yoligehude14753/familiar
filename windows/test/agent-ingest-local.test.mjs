// Windows 本机年报解析 worker（windows/src/agent-ingest.ts）的合成回归：
// 运行时只认锁文件匹配的 envs/<lock_hash>/python；协议 v1 stdin/stdout JSONL；只发匿名计量给 agents.ingest.aggregate；
// transcript 同步在 agent-ingest-remote.test.mjs 单独验证；超时 / AbortSignal 杀子进程并等退出。
// 全部使用临时目录里的合成 fixture、注入的 runtime selector 与假 Core RPC；不联网、不碰真实家目录。
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { chmod, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { delimiter, dirname, join } from 'node:path'
import { test } from 'node:test'
import { inflateRawSync } from 'node:zlib'
import * as ingest from '../dist/agent-ingest.js'

const POSIX = process.platform !== 'win32'
const remoteSource = (id, root = '/synthetic/no-sessions') => ({
  id, agent: id, name: id, fmt: 'jsonl', roots: [root],
  match: { exts: ['.jsonl'], seg: '', names: [], prefix: '', skip_dirs: ['subagents', 'node_modules'] },
  lines: { keep: [], drop: [], cap: 2000 },
})
const withDir = async (fn) => {
  const dir = await mkdtemp(join(tmpdir(), 'familiar-agent-ingest-local-'))
  try { return await fn(dir) } finally { await rm(dir, { recursive: true, force: true }) }
}

async function writeExecutable(file, body) {
  await mkdir(dirname(file), { recursive: true })
  await writeFile(file, body)
  await chmod(file, 0o755)
}

async function fakeWorker(dir, response, { stderr = '' } = {}) {
  const script = join(dir, 'fake-python')
  const inputFile = join(dir, 'worker-input.json')
  const outputFile = join(dir, 'worker-output.jsonl')
  const argsFile = join(dir, 'worker-args.txt')
  const pythonPathFile = join(dir, 'worker-pythonpath.txt')
  const pidFile = join(dir, 'worker-pid.txt')
  await writeFile(outputFile, JSON.stringify(response) + '\n')
  const lines = [
    '#!/bin/sh',
    'echo $$ > "$FAKE_WORKER_PID"',
    "printf '%s' \"$*\" > \"$FAKE_WORKER_ARGS\"",
    "printf '%s' \"$PYTHONPATH\" > \"$FAKE_WORKER_PYTHONPATH\"",
    'cat > "$FAKE_WORKER_IN"',
  ]
  if (stderr) lines.push(`printf '%s\\n' '${stderr}' >&2`)
  lines.push('cat "$FAKE_WORKER_OUT"', '')
  await writeExecutable(script, lines.join('\n'))
  return {
    python: script,
    env: {
      FAKE_WORKER_IN: inputFile,
      FAKE_WORKER_OUT: outputFile,
      FAKE_WORKER_ARGS: argsFile,
      FAKE_WORKER_PYTHONPATH: pythonPathFile,
      FAKE_WORKER_PID: pidFile,
    },
    inputFile,
    argsFile,
    pythonPathFile,
    pidFile,
  }
}

async function hangWorker(dir) {
  const script = join(dir, 'hang-python')
  const pidFile = join(dir, 'hang-pid.txt')
  await writeExecutable(script, [
    '#!/bin/sh',
    'echo $$ > "$FAKE_WORKER_PID"',
    "trap '' TERM",
    'exec sleep 30',
    '',
  ].join('\n'))
  return { python: script, env: { FAKE_WORKER_PID: pidFile }, pidFile }
}

async function waitPid(file) {
  for (let i = 0; i < 150; i++) {
    try {
      const pid = Number((await readFile(file, 'utf8')).trim())
      if (Number.isInteger(pid) && pid > 0) return pid
    } catch { /* 还没写出来 */ }
    await new Promise((r) => setTimeout(r, 20))
  }
  throw new Error('synthetic worker did not write its pid')
}

function alive(pid) {
  try { process.kill(pid, 0); return true } catch (e) { return e?.code === 'EPERM' }
}

const layoutFor = (dir) => ({
  runtime: join(dir, 'Core'),
  home: join(dir, 'data'),
  platform: process.platform,
  runtimeDir: join(dir, 'runtime'),
})

const FORBIDDEN = new Set(['text', 'transcript', 'path', 'cwd', 'title', 'tool', 'session_id', 'project'])
function assertNoForbidden(value, path = 'payload') {
  if (Array.isArray(value)) {
    value.forEach((item, i) => assertNoForbidden(item, `${path}[${i}]`))
    return
  }
  if (!value || typeof value !== 'object') return
  for (const [key, item] of Object.entries(value)) {
    assert.equal(FORBIDDEN.has(key), false, `${path}.${key} 是不允许上传的字段`)
    assertNoForbidden(item, `${path}.${key}`)
  }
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

const session = (key, source, extra = {}) => ({
  session_key: key,
  source,
  started_at: 100,
  ended_at: 200,
  human: true,
  turns: 2,
  model: 'synthetic-model',
  slices: [slice()],
  ...extra,
})

test('runtime selector only accepts matching lock_hash env with .ready and python file; no seed / fallback', () => withDir(async (dir) => {
  const lockText = 'uv.lock synthetic fixture\n'
  const hash = createHash('sha256').update(lockText).digest('hex').slice(0, 12)
  await mkdir(join(dir, 'Core', 'core'), { recursive: true })
  await writeFile(join(dir, 'Core', 'core', 'uv.lock'), lockText)
  const layout = layoutFor(dir)
  const envDir = join(layout.runtimeDir, 'envs', hash)
  const py = join(envDir, process.platform === 'win32' ? 'Scripts' : 'bin', process.platform === 'win32' ? 'python.exe' : 'python')
  // 只有一份旧版本的 env 时不能拿它顶替
  const stale = join(layout.runtimeDir, 'envs', '000000000000', 'bin', 'python')
  await writeExecutable(stale, '#!/bin/sh\nexit 0\n')
  await writeFile(join(layout.runtimeDir, 'envs', '000000000000', '.ready'), 'ready')
  assert.equal(ingest.selectWorkerPython(layout), null)
  // 匹配但没有 .ready 不算完成
  await writeExecutable(py, '#!/bin/sh\nexit 0\n')
  assert.equal(ingest.selectWorkerPython(layout), null)
  await writeFile(join(envDir, '.ready'), 'ready')
  assert.equal(ingest.selectWorkerPython(layout), py)
  // 纯路径口径：Windows 就是 <runtime>/envs/<lock_hash>/Scripts/python.exe
  const win = { ...layout, platform: 'win32', runtimeDir: 'C:\\Users\\u\\AppData\\Local\\Familiar\\runtime' }
  assert.equal(ingest.workerPythonPath(win, hash), `C:\\Users\\u\\AppData\\Local\\Familiar\\runtime\\envs\\${hash}\\Scripts\\python.exe`)
  // 注入 selector null / 路径的行为
  assert.equal(await ingest.resolveWorkerRuntime({ layout, runtimeSelector: () => null }), null)
  const picked = await ingest.resolveWorkerRuntime({ layout, runtimeSelector: () => py })
  assert.equal(picked?.python, py)
  assert.equal(picked?.coreSrc, join(layout.runtime, 'core', 'src'))
  assert.equal(picked?.diarySrc, join(layout.runtime, 'diary', 'src'))
}))

test('worker v1 protocol: stdin JSON request, stdout JSONL result, stderr isolated, forbidden fields stripped, child cleaned up', { skip: !POSIX && 'POSIX shell fixture' }, () => withDir(async (dir) => {
  const secret = 'identity-secret-synthetic-1234567890'
  const request = {
    op: 'scan', protocol_version: 1, identity_secret: secret, home: join(dir, 'home'),
    year: 2026, timezone: 'UTC', sources: ['claude'], blocked: ['/synthetic-private'], parser_version: 'parser-test-1',
  }
  const response = {
    protocol_version: 1, ok: true, op: 'scan',
    result: {
      year: 2026, timezone: 'UTC', parser_version: 'parser-test-1',
      coverage: { status: 'complete', sources: ['claude'], files: 1, sessions: 1, skipped: 0, errors: 0, path: '/private/coverage' },
      sessions: [session('a'.repeat(64), 'claude', {
        estimated: true, usage_missing: 1,
        text: 'PRIVATE_TEXT', transcript: 'PRIVATE_TRANSCRIPT', path: '/private/path', cwd: '/private/cwd',
        title: 'PRIVATE_TITLE', tool: 'PRIVATE_TOOL', session_id: 'PRIVATE_SID', project: 'PRIVATE_PROJECT',
        slices: [slice({
          text: 'PRIVATE_SLICE_TEXT', path: '/private/slice',
          usage: { input: 10, cached_input: 2, cache_write: 1, output: 3, reasoning: 4, total: 999 },
          evidence: { reported: ['input'], derived: [], conflicts: [], parser: 'PRIVATE_PARSER' },
        })],
      })],
    },
  }
  const fake = await fakeWorker(dir, response, { stderr: 'STDERR_SHOULD_NOT_ENTER_RPC' })
  const layout = layoutFor(dir)
  const out = await ingest.runLocalWorker({
    python: fake.python, request, coreSrc: join(layout.runtime, 'core', 'src'), diarySrc: join(layout.runtime, 'diary', 'src'),
    env: fake.env, timeoutMs: 5_000, platform: process.platform,
  })
  assert.deepEqual(JSON.parse(await readFile(fake.inputFile, 'utf8')), request)
  assert.equal(await readFile(fake.argsFile, 'utf8'), '-m pam.agent_ingest.local_worker')
  assert.equal(await readFile(fake.pythonPathFile, 'utf8'), [join(layout.runtime, 'core', 'src'), join(layout.runtime, 'diary', 'src')].join(delimiter))
  assert.equal((await readFile(fake.argsFile, 'utf8')).includes(secret), false)
  assert.equal((await readFile(fake.pythonPathFile, 'utf8')).includes(secret), false)
  const blob = JSON.stringify(out)
  assert.equal(blob.includes('STDERR_SHOULD_NOT_ENTER_RPC'), false)
  for (const marker of ['PRIVATE_TEXT', 'PRIVATE_TRANSCRIPT', 'PRIVATE_TITLE', 'PRIVATE_TOOL', 'PRIVATE_SID', 'PRIVATE_PROJECT', 'PRIVATE_SLICE_TEXT', 'PRIVATE_PARSER']) {
    assert.equal(blob.includes(marker), false, `${marker} 不能进结果`)
  }
  assertNoForbidden(out)
  assert.deepEqual(Object.keys(out.sessions[0]).sort(), ['ended_at', 'estimated', 'human', 'model', 'session_key', 'slices', 'source', 'started_at', 'turns', 'usage_missing'].sort())
  assert.deepEqual(Object.keys(out.sessions[0].slices[0]).sort(), ['evidence', 'long_context', 'model', 'replay_key', 'service_tier', 'usage'].sort())
  assert.deepEqual(Object.keys(out.sessions[0].slices[0].usage).sort(), ['cache_write', 'cached_input', 'input', 'output', 'reasoning'].sort())
  assert.equal(out.sessions[0].slices[0].replay_key, 'b'.repeat(64))
  assert.equal(out.sessions[0].estimated, true)
  assert.equal(out.sessions[0].usage_missing, 1)
  assert.equal(alive(Number((await readFile(fake.pidFile, 'utf8')).trim())), false, 'worker child 已退出并回收')
}))

test('runRound: plan metadata -> local worker -> aggregate by source, last batch complete', { skip: !POSIX && 'POSIX shell fixture' }, () => withDir(async (dir) => {
  const secret = 's'.repeat(64)
  const fixtures = [
    session('1'.repeat(64), 'claude', { text: 'PRIVATE_CLAUDE_1', cwd: '/private/cwd', project: 'private-project' }),
    session('2'.repeat(64), 'claude', { cwd: '/private/cwd', title: 'PRIVATE_TITLE_2' }),
    session('3'.repeat(64), 'codex', { path: '/private/codex.jsonl', session_id: 'PRIVATE_RAW_ID' }),
  ]
  const response = {
    protocol_version: 1, ok: true, op: 'scan',
    result: {
      year: 2026, timezone: 'Asia/Shanghai', parser_version: 'parser-v1',
      coverage: { status: 'complete', sources: ['claude', 'codex'], files: 3, sessions: 3, skipped: 0, errors: 0 },
      sessions: fixtures,
    },
  }
  const fake = await fakeWorker(dir, response)
  const layout = layoutFor(dir)
  const home = join(dir, 'synthetic-home')
  await mkdir(home, { recursive: true })
  const plan = {
    on: true, identity_secret: secret, parser_version: 'parser-v1', year: 2026, timezone: 'Asia/Shanghai',
    sources: [{ ...remoteSource('claude'), enabled: true }, { ...remoteSource('codex') }, { ...remoteSource('cursor'), enabled: false }],
    blocked: ['/synthetic-private'], advice: { wait_ms: 0 },
  }
  const calls = []
  const statuses = []
  const call = async (method, params) => {
    calls.push({ method, params })
    if (method === 'agents.ingest.plan') return plan
    if (method === 'agents.ingest.aggregate') return { ok: true, added: params.sessions.length }
    throw new Error(`unexpected RPC ${method}`)
  }
  const r = await ingest.runRound({
    call, deviceId: 'win-device-1', home, env: fake.env, platform: 'windows', layout,
    runtimeSelector: () => fake.python, sleep: async () => {}, generation: () => 'gen-fixed-1',
    onStatus: (s) => statuses.push(s),
  })
  assert.equal(r.on, true)
  assert.equal(r.status, 'ok')
  assert.equal(r.added, 3)
  assert.equal(r.pushed, 2)
  assert.equal(r.generation, 'gen-fixed-1')
  assert.equal(calls[0].method, 'agents.ingest.plan')
  assert.deepEqual(calls[0].params, { device_id: 'win-device-1', platform: 'windows', home })
  assert.equal(calls.length, 3)
  assert.deepEqual(calls.slice(1).map((c) => c.method), ['agents.ingest.aggregate', 'agents.ingest.aggregate'])
  assert.equal(calls.some((c) => c.method === 'agents.ingest.diff' || c.method === 'agents.ingest.push'), false, '空的合成根目录没有 transcript pages')
  const aggs = calls.slice(1).map((c) => c.params)
  for (const p of aggs) {
    assert.deepEqual(Object.keys(p).sort(), ['complete', 'coverage', 'device_id', 'generation', 'parser_version', 'sessions', 'timezone', 'year'].sort())
    assertNoForbidden(p)
    assert.equal(p.device_id, 'win-device-1')
    assert.equal(p.year, 2026)
    assert.equal(p.timezone, 'Asia/Shanghai')
    assert.equal(p.parser_version, 'parser-v1')
    assert.equal(p.generation, 'gen-fixed-1')
  }
  assert.deepEqual(aggs.map((p) => p.sessions.map((s) => s.source)), [['claude', 'claude'], ['codex']])
  assert.deepEqual(aggs.map((p) => p.complete), [false, true])
  assert.deepEqual(aggs.map((p) => p.coverage.status), ['partial', 'complete'])
  const blob = JSON.stringify(aggs)
  for (const marker of ['PRIVATE_CLAUDE_1', 'PRIVATE_TITLE_2', 'PRIVATE_RAW_ID', '/private/']) assert.equal(blob.includes(marker), false)
  const workerReq = JSON.parse(await readFile(fake.inputFile, 'utf8'))
  assert.deepEqual(workerReq, {
    op: 'scan', protocol_version: 1, identity_secret: secret, home, year: 2026, timezone: 'Asia/Shanghai',
    sources: ['claude', 'codex'], blocked: ['/synthetic-private'], parser_version: 'parser-v1',
  })
  assert.equal(await readFile(fake.pythonPathFile, 'utf8'), [join(layout.runtime, 'core', 'src'), join(layout.runtime, 'diary', 'src')].join(delimiter))
  assert.deepEqual(statuses.map((s) => s.status), ['scanning', 'ok'])
}))

test('runRound syncs transcript pages and anonymous annual aggregates in the same pass', { skip: !POSIX && 'POSIX shell fixture' }, () => withDir(async (dir) => {
  const home = join(dir, 'synthetic-home')
  const root = join(home, '.claude', 'projects')
  const project = join(root, 'fixture-project')
  await mkdir(project, { recursive: true })
  const transcriptPath = join(project, 'session.jsonl')
  const userMarker = 'SYNTHETIC_USER_TRANSCRIPT'
  const assistantMarker = 'SYNTHETIC_ASSISTANT_TRANSCRIPT'
  await writeFile(transcriptPath, [
    JSON.stringify({ type: 'user', message: { content: userMarker } }),
    JSON.stringify({ type: 'assistant', message: { content: assistantMarker } }),
    '',
  ].join('\n'))

  const fake = await fakeWorker(dir, {
    protocol_version: 1,
    ok: true,
    op: 'scan',
    result: {
      year: 2026,
      timezone: 'UTC',
      parser_version: 'parser-v1',
      coverage: { status: 'complete', sources: ['claude'], files: 1, sessions: 1, skipped: 0, errors: 0 },
      sessions: [session('a'.repeat(64), 'claude')],
    },
  })
  const plan = {
    on: true,
    identity_secret: 's'.repeat(64),
    year: 2026,
    timezone: 'UTC',
    parser_version: 'parser-v1',
    sources: [remoteSource('claude', root)],
    limits: { chunk_bytes: 4096, push_bytes: 1 << 20, push_files: 10, diff_page: 20, sql_limit: 10, whole_bytes: 1 << 20 },
    advice: { wait_ms: 0 },
  }
  const calls = []
  let transcriptText = ''
  const call = async (method, params) => {
    calls.push({ method, params })
    if (method === 'agents.ingest.plan') return plan
    if (method === 'agents.ingest.diff') {
      return { want: params.files.map((file) => ({ source: file.source, path: file.path, offset: 0 })), advice: { wait_ms: 0 } }
    }
    if (method === 'agents.ingest.push') {
      transcriptText += params.files.map((file) => inflateRawSync(Buffer.from(file.z, 'base64')).toString('utf8')).join('')
      return { files: [], added: 1, advice: { wait_ms: 0 } }
    }
    if (method === 'agents.ingest.aggregate') return { added: params.sessions.length }
    throw new Error(`unexpected RPC ${method}`)
  }
  const result = await ingest.runRound({
    call,
    deviceId: 'win-synthetic-1',
    home,
    env: fake.env,
    platform: 'windows',
    layout: layoutFor(dir),
    runtimeSelector: () => fake.python,
    generation: () => 'gen-transcript-and-aggregate',
    sleep: async () => {},
  })

  assert.equal(result.on, true)
  assert.equal(result.added, 2)
  assert.equal(result.pushed, 2)
  assert.ok(transcriptText.includes(userMarker))
  assert.ok(transcriptText.includes(assistantMarker))
  assert.deepEqual(calls.map((item) => item.method), [
    'agents.ingest.plan',
    'agents.ingest.diff',
    'agents.ingest.diff',
    'agents.ingest.push',
    'agents.ingest.aggregate',
  ])
  const aggregate = calls.find((item) => item.method === 'agents.ingest.aggregate').params
  assertNoForbidden(aggregate)
  assert.equal(JSON.stringify(aggregate).includes(userMarker), false)
  assert.equal(JSON.stringify(aggregate).includes(assistantMarker), false)
}))

test('plan off stops before runtime/worker and never calls raw RPC', async () => {
  const calls = []
  let selected = 0
  const r = await ingest.runRound({
    call: async (method, params) => { calls.push([method, params]); return { on: false, reason: 'core_reads_local', sources: [] } },
    deviceId: 'win-device-1', home: '/synthetic/home', env: {}, platform: 'windows',
    layout: { runtime: '/synthetic/Core', home: '/synthetic/data', platform: process.platform, runtimeDir: '/synthetic/runtime' },
    runtimeSelector: () => { selected++; return '/synthetic/python' },
    sleep: async () => {},
  })
  assert.equal(r.on, false)
  assert.equal(r.reason, 'core_reads_local')
  assert.equal(selected, 0)
  assert.deepEqual(calls.map(([m]) => m), ['agents.ingest.plan'])
})

test('runtime missing reports runtime_missing/local_parser_unavailable and never falls back to raw RPC', async () => {
  const calls = []
  const statuses = []
  let selected = 0
  const layout = { runtime: '/synthetic/NoEnvCore', home: '/synthetic/data', platform: process.platform, runtimeDir: '/synthetic/no-runtime' }
  const r = await ingest.runRound({
    call: async (method, params) => {
      calls.push([method, params])
      if (method === 'agents.ingest.plan') return { on: true, identity_secret: 's'.repeat(64), sources: [remoteSource('claude')] }
      throw new Error(`unexpected RPC ${method}`)
    },
    deviceId: 'win-device-1', home: '/synthetic/home', env: {}, platform: 'windows', layout,
    runtimeSelector: () => { selected++; return null },
    sleep: async () => {}, onStatus: (s) => statuses.push(s),
  })
  assert.equal(selected, 1)
  assert.deepEqual(calls.map(([m]) => m), ['agents.ingest.plan'])
  assert.equal(r.status, 'runtime_missing')
  assert.equal(r.state, 'runtime_missing')
  assert.equal(r.reason, 'local_parser_unavailable')
  assert.equal(r.runtimeMissing, true)
  assert.equal(r.added, 0)
  assert.equal(r.pushed, 0)
  assert.ok(statuses.some((s) => s.status === 'runtime_missing' && s.reason === 'local_parser_unavailable'))
  // 没有注入 selector 时，layout 里没有匹配的 envs/<lock_hash> 也是 runtime_missing，不发 raw
  const calls2 = []
  const r2 = await ingest.runRound({
    call: async (method) => { calls2.push(method); return { on: true, identity_secret: 's'.repeat(64), sources: [remoteSource('claude')] } },
    deviceId: 'win-device-1', home: '/synthetic/home', env: {}, platform: 'windows', layout, sleep: async () => {},
  })
  assert.equal(r2.status, 'runtime_missing')
  assert.equal(r2.reason, 'local_parser_unavailable')
  assert.deepEqual(calls2, ['agents.ingest.plan'])
})

test('timeout kills worker and waits for close; AbortSignal kills worker and reports AbortError', { skip: !POSIX && 'POSIX shell fixture' }, () => withDir(async (dir) => {
  const request = { op: 'scan', protocol_version: 1, identity_secret: 's'.repeat(64), home: join(dir, 'home'), year: 2026, timezone: 'UTC' }
  const layout = layoutFor(dir)
  const hang = await hangWorker(dir)
  const child = ingest.runLocalWorker({
    python: hang.python, request, coreSrc: join(layout.runtime, 'core', 'src'), diarySrc: join(layout.runtime, 'diary', 'src'),
    env: hang.env, timeoutMs: 600, platform: process.platform,
  })
  const timeoutPid = await waitPid(hang.pidFile)
  await assert.rejects(child, /timeout/)
  assert.equal(alive(timeoutPid), false, 'timeout 后子进程必须已结束')
  await rm(hang.pidFile, { force: true })
  const ac = new AbortController()
  const aborted = ingest.runLocalWorker({
    python: hang.python, request, coreSrc: join(layout.runtime, 'core', 'src'), diarySrc: join(layout.runtime, 'diary', 'src'),
    env: hang.env, timeoutMs: 5_000, platform: process.platform, signal: ac.signal,
  })
  const abortPid = await waitPid(hang.pidFile)
  ac.abort()
  await assert.rejects(aborted, (e) => e?.name === 'AbortError')
  assert.equal(alive(abortPid), false, 'abort 后子进程必须已结束')
}))
