import assert from 'node:assert/strict'
import { appendFile, mkdir, mkdtemp, readFile, rm, utimes, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { inflateRawSync, zstdCompressSync } from 'node:zlib'
import { NewestFiles, TURN, accepts, createConcurrencyGate, discover, isZstPath, readRange, rootsFor, runQuery, runTranscriptRound, sqliteAvailable, trimLine, trimLines, zstSegments } from '../dist/agent-ingest-remote.js'

// 读本机其他 AI 工具的会话（src/agent-ingest-remote.ts）：发现、按偏移读整行、裁剪、一轮 plan → diff → push。假 Core，不连网。
const CLAUDE = { keep: [{ type: ['user', 'assistant'] }], drop: ['toolUseResult', 'snapshot'], cap_in: ['tool_result'], cap: 20 }
const MATCH = { exts: ['.jsonl'], seg: '', names: [], prefix: '', skip_dirs: ['subagents', 'node_modules'] }

async function withDir(fn) {
  const dir = await mkdtemp(join(tmpdir(), 'familiar-agent-ingest-'))
  try { await fn(dir) } finally { await rm(dir, { recursive: true, force: true }) }
}

const line = (o) => JSON.stringify(o) + '\n'

test('file predicate mirrors Core accepts (seg / names / prefix, Windows separators)', () => {
  const codex = { exts: ['.jsonl', '.jsonl.zst'], seg: '', names: [], prefix: 'rollout-', skip_dirs: [] }
  assert.equal(accepts(codex, 'C:\\Users\\me\\.codex\\sessions\\2026\\rollout-a.jsonl.zst'), true)
  assert.equal(accepts(codex, 'C:\\Users\\me\\.codex\\sessions\\2026\\x.jsonl'), false)
  const cursor = { exts: ['.jsonl'], seg: 'agent-transcripts', names: [], prefix: '', skip_dirs: [] }
  assert.equal(accepts(cursor, 'C:\\Users\\me\\.cursor\\projects\\p\\agent-transcripts\\a.jsonl'), true)
  assert.equal(accepts(cursor, 'C:\\Users\\me\\.cursor\\projects\\p\\other\\a.jsonl'), false)
  assert.equal(accepts({ ...MATCH, names: ['wire.jsonl'] }, '/h/.kimi/s/wire.jsonl'), true)
  assert.equal(accepts({ ...MATCH, names: ['wire.jsonl'] }, '/h/.kimi/s/other.jsonl'), false)
})

test('newest files and concurrency gate (from Orca)', async () => {
  const n = new NewestFiles(2)
  for (const [p, m] of [['a', 1], ['b', 3], ['c', 2], ['d', 0]]) n.add({ path: p, mtimeMs: m, size: 0 })
  assert.deepEqual(n.newest().map((f) => f.path), ['b', 'c'])
  const all = new NewestFiles(Infinity)
  for (const [p, m] of [['a', 1], ['b', 3], ['c', 2]]) all.add({ path: p, mtimeMs: m, size: 0 })
  assert.deepEqual(all.newest().map((f) => f.path), ['b', 'c', 'a'])
  const gate = createConcurrencyGate(2)
  let live = 0, peak = 0
  await Promise.all(Array.from({ length: 6 }, () => gate(async () => { live++; peak = Math.max(peak, live); await new Promise((r) => setTimeout(r, 5)); live-- })))
  assert.equal(peak, 2)
})

test('discover walks roots newest first and skips skip_dirs', () => withDir(async (dir) => {
  const root = join(dir, 'projects')
  await mkdir(join(root, 'p', 'subagents'), { recursive: true })
  await writeFile(join(root, 'p', 'old.jsonl'), line({ type: 'user' }))
  await writeFile(join(root, 'p', 'new.jsonl'), line({ type: 'user' }))
  await writeFile(join(root, 'p', 'subagents', 'x.jsonl'), line({ type: 'user' }))
  await writeFile(join(root, 'p', 'note.txt'), 'x')
  await utimes(join(root, 'p', 'old.jsonl'), 1000, 1000)
  const files = await discover({ id: 'claude', roots: [root, join(dir, 'missing')], match: MATCH })
  assert.deepEqual(files.map((f) => f.path), [join(root, 'p', 'new.jsonl'), join(root, 'p', 'old.jsonl')])
}))

test('readRange stops at the last newline, resets after truncation, skips nothing short', () => withDir(async (dir) => {
  const p = join(dir, 'a.jsonl')
  await writeFile(p, line({ a: 1 }) + line({ b: 2 }) + '{"partial":')
  const r = await readRange(p, 0, 1024)
  assert.equal(r.buf.toString(), line({ a: 1 }) + line({ b: 2 }))
  assert.equal(r.end, r.buf.length)
  assert.equal(r.reset, false)
  // 一块装不下一整行：往后找换行，不截半行
  const small = await readRange(p, 0, 4)
  assert.equal(small.buf.toString(), line({ a: 1 }) + line({ b: 2 }))
  // 只剩没写完的一行：什么都不读
  const tail = await readRange(p, r.end, 1024)
  assert.equal(tail.buf.length, 0)
  assert.equal(tail.end, r.end)
  // 截短了：从头读
  await writeFile(p, line({ a: 1 }))
  assert.equal((await readRange(p, r.end, 1024)).reset, true)
}))

test('trim keeps parser lines, drops big fields, caps strings (same rules as Core parse.trim_line)', () => {
  assert.equal(trimLine(CLAUDE, { type: 'file-history-snapshot', snapshot: {} }), null)
  assert.deepEqual(trimLine(CLAUDE, { type: 'user', message: { content: 'x'.repeat(30) }, toolUseResult: { big: 1 } }),
    { type: 'user', message: { content: 'x'.repeat(30) } })  // 用户说的话不截
  assert.deepEqual(trimLine(CLAUDE, { type: 'user', message: { content: [{ type: 'tool_result', content: [{ type: 'text', text: 'y'.repeat(30) }] }] } }),
    { type: 'user', message: { content: [{ type: 'tool_result', content: [{ type: 'text', text: 'y'.repeat(20) }] }] } })  // 工具结果截到 cap
  const codex = { keep: [{ type: ['session_meta'] }, { type: ['response_item'], 'payload.type': ['message'] }], drop: [], cap: 100 }
  assert.ok(trimLine(codex, { type: 'response_item', payload: { type: 'message' } }))
  assert.equal(trimLine(codex, { type: 'response_item', payload: { type: 'reasoning' } }), null)
  assert.equal(trimLine(codex, { type: 'event_msg' }), null)
  const out = trimLines(CLAUDE, Buffer.from(line({ type: 'user', message: { content: 'hi' } }) + 'not json\n' + line({ type: 'progress' })))
  assert.equal(out.toString(), line({ type: 'user', message: { content: 'hi' } }))
})

/** 假 Core：记下调用，want 全部从 Core 记的 offset 读 */
function fakeCore({ yieldAfter = Infinity, on = true, chunk = 1 << 20, codex = false } = {}) {
  const offsets = new Map(), calls = []
  let pushes = 0
  const call = async (method, p) => {
    calls.push([method, p])
    if (method === 'agents.ingest.plan') {
      return on ? { on: true, env_keys: ['CLAUDE_CONFIG_DIR'], limits: { chunk_bytes: chunk, push_bytes: 1 << 20, push_files: 1, diff_page: 2, sql_limit: 10, whole_bytes: 1 << 20 }, advice: { wait_ms: 0 },
        sources: [codex ? { id: 'codex', agent: 'codex', name: 'Codex', fmt: 'jsonl', roots: [call.root], match: { ...MATCH, exts: ['.jsonl', '.jsonl.zst'] } }
          : { id: 'claude', agent: 'claude', name: 'Claude Code', fmt: 'jsonl', roots: [p.root ?? call.root], match: MATCH, lines: CLAUDE },
          { id: 'opencode', agent: 'opencode', name: 'OpenCode', fmt: 'sqlite', roots: ['/nope/opencode.db'], match: MATCH, sqlite: {} }] }
        : { on: false, reason: 'core_reads_local', sources: [], limits: {} }
    }
    if (method === 'agents.ingest.diff') {
      return { want: p.files.filter((f) => (offsets.get(f.path) ?? 0) < f.size).map((f) => ({ source: f.source, path: f.path, offset: offsets.get(f.path) ?? 0 })) }
    }
    if (method === 'agents.ingest.push') {
      pushes++
      for (const f of p.files ?? []) offsets.set(f.path, f.end)
      return { files: [], added: (p.files ?? []).length, advice: { wait_ms: 0, yield: pushes >= yieldAfter } }
    }
    throw new Error(method)
  }
  return { call, calls, offsets }
}

test('one round: totals, newest first, trimmed + deflated, incremental, yields when Core says so', () => withDir(async (dir) => {
  const root = join(dir, '.claude', 'projects', 'p')
  await mkdir(root, { recursive: true })
  const a = join(root, 'a.jsonl'), b = join(root, 'b.jsonl'), c = join(root, 'c.jsonl')
  await writeFile(a, line({ type: 'user', message: { content: 'old' } }))
  await writeFile(b, line({ type: 'assistant', message: { content: 'mid' } }) + line({ type: 'progress' }))
  await writeFile(c, line({ type: 'user', message: { content: 'new' }, toolUseResult: { x: 1 } }))
  await utimes(a, 1000, 1000); await utimes(b, 2000, 2000)
  const core = fakeCore()
  core.call.root = join(dir, '.claude', 'projects')
  const deps = { call: core.call, deviceId: 'win1', home: dir, env: { CLAUDE_CONFIG_DIR: 'D:\\claude', SECRET: 'x' }, sleep: async () => {} }
  const r = await runTranscriptRound(deps)
  assert.equal(r.on, true)
  const plans = core.calls.filter(([m]) => m === 'agents.ingest.plan')
  assert.deepEqual(plans[1][1].env, { CLAUDE_CONFIG_DIR: 'D:\\claude' })  // 只带 Core 要的环境变量
  const totals = core.calls.find(([m, p]) => m === 'agents.ingest.diff' && p.totals)[1].totals
  assert.equal(totals.claude.files, 3)
  const pushed = core.calls.filter(([m]) => m === 'agents.ingest.push').map(([, p]) => p.files[0])
  assert.deepEqual(pushed.map((f) => f.path), [c, b, a])  // 从新到旧
  assert.equal(inflateRawSync(Buffer.from(pushed[0].z, 'base64')).toString(), line({ type: 'user', message: { content: 'new' } }))
  assert.equal(inflateRawSync(Buffer.from(pushed[1].z, 'base64')).toString(), line({ type: 'assistant', message: { content: 'mid' } }))
  assert.equal(pushed[1].end, (line({ type: 'assistant', message: { content: 'mid' } }) + line({ type: 'progress' })).length)
  // 第二轮：只有追加的那份
  await appendFile(a, line({ type: 'assistant', message: { content: 'more' } }))
  core.calls.length = 0
  await runTranscriptRound(deps)
  const again = core.calls.filter(([m]) => m === 'agents.ingest.push').map(([, p]) => p.files[0])
  assert.deepEqual(again.map((f) => [f.path, f.offset]), [[a, line({ type: 'user', message: { content: 'old' } }).length]])
  // Core 说让路：这一轮停下，标 more
  const busy = fakeCore({ yieldAfter: 1 })
  busy.call.root = core.call.root
  const y = await runTranscriptRound({ ...deps, call: busy.call })
  assert.equal(y.yielded, true)
  assert.equal(busy.calls.filter(([m]) => m === 'agents.ingest.push').length, 1)
}))

test('sources take turns: each gets TURN pushes per round, the rest comes next round (T-358)', () => withDir(async (dir) => {
  const croot = join(dir, '.claude', 'projects', 'p'), xroot = join(dir, '.codex', 'sessions')
  await mkdir(croot, { recursive: true }); await mkdir(xroot, { recursive: true })
  for (let i = 0; i < 5; i++) {
    await writeFile(join(croot, `c${i}.jsonl`), line({ type: 'user', message: { content: `c${i}` } }))
    await writeFile(join(xroot, `x${i}.jsonl`), line({ type: 'user', message: { content: `x${i}` } }))
  }
  const offsets = new Map(), pushed = []
  const call = async (method, p) => {
    if (method === 'agents.ingest.plan') return { on: true, limits: { chunk_bytes: 4096, push_bytes: 1 << 20, push_files: 1, diff_page: 10, sql_limit: 10, whole_bytes: 1 << 20 }, advice: { wait_ms: 0 },
      sources: [{ id: 'claude', agent: 'claude', fmt: 'jsonl', roots: [join(dir, '.claude', 'projects')], match: MATCH, lines: CLAUDE },
        { id: 'codex', agent: 'codex', fmt: 'jsonl', roots: [xroot], match: MATCH }] }
    if (method === 'agents.ingest.diff') return { want: p.files.filter((f) => (offsets.get(f.path) ?? 0) < f.size).map((f) => ({ source: f.source, path: f.path, offset: offsets.get(f.path) ?? 0 })) }
    for (const f of p.files) { offsets.set(f.path, f.end); pushed.push(f.source) }
    return { files: [], added: 1, advice: { wait_ms: 0 } }
  }
  const r = await runTranscriptRound({ call, deviceId: 'w', home: dir, env: {}, sleep: async () => {} })
  assert.equal(r.more, true)
  assert.deepEqual(pushed, ['claude', 'claude', 'claude', 'codex', 'codex', 'codex'])
  await runTranscriptRound({ call, deviceId: 'w', home: dir, env: {}, sleep: async () => {} })
  assert.deepEqual(pushed.slice(6), ['claude', 'claude', 'codex', 'codex'])
}))

test('Core reads this machine itself: round stops right after plan', async () => {
  const core = fakeCore({ on: false })
  const r = await runTranscriptRound({ call: core.call, deviceId: 'w', home: 'C:\\Users\\me', env: {}, sleep: async () => {} })
  assert.deepEqual([r.on, r.reason], [false, 'core_reads_local'])
  assert.deepEqual(core.calls.map(([m]) => m), ['agents.ingest.plan'])
})

test('SQLite sources: read-only + query_only, rows as arrays, original file untouched', { skip: !sqliteAvailable() && 'node:sqlite 不可用（Node < 22.5）' }, () => withDir(async (dir) => {
  const { DatabaseSync } = await import('node:sqlite')
  const p = join(dir, 'x.db')
  const db = new DatabaseSync(p)
  db.exec("CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT); INSERT INTO t(v) VALUES ('a'), ('b'), ('c')")
  db.close()
  assert.deepEqual(runQuery(p, { sql: 'SELECT id, v FROM t WHERE id > ? ORDER BY id LIMIT ?', params: [1, 5], cursor: {} }), [[2, 'b'], [3, 'c']])
  const before = await readFile(p)
  assert.throws(() => runQuery(p, { sql: 'DELETE FROM t', params: [], cursor: {} }))
  assert.deepEqual(await readFile(p), before)
  const check = new DatabaseSync(p)
  assert.equal(check.prepare('SELECT COUNT(*) AS n FROM t').get().n, 3)
  check.close()
}))

/** 生成的假会话：n 行，每行一两百字节 */
const fakeLines = (n) => Array.from({ length: n }, (_, i) => line({ type: 'response_item', payload: { type: 'message', role: i % 2 ? 'assistant' : 'user', text: `第 ${i} 句 ` + 'x'.repeat(100 + (i % 7) * 13) } })).join('')

test('big .jsonl: read in segments within one round, each cut on a line, next starts at the previous end', () => withDir(async (dir) => {
  const root = join(dir, 'sessions')
  await mkdir(root, { recursive: true })
  const p = join(root, 'rollout-big.jsonl'), text = fakeLines(300)
  await writeFile(p, text + '{"partial":')
  const core = fakeCore({ chunk: 2000, codex: true })
  core.call.root = root
  await runTranscriptRound({ call: core.call, deviceId: 'w', home: dir, env: {}, sleep: async () => {} })
  const segs = core.calls.filter(([m]) => m === 'agents.ingest.push').flatMap(([, q]) => q.files ?? [])
  assert.ok(segs.length > 10)
  for (let i = 1; i < segs.length; i++) assert.equal(segs[i].offset, segs[i - 1].end)
  const got = segs.map((s) => inflateRawSync(Buffer.from(s.z, 'base64')).toString()).join('')
  assert.equal(got, text)  // 没写完的半行不传
  assert.ok(segs.every((s) => s.end - s.offset <= 2000))
}))

test('.jsonl.zst: decompress as a stream, segment on lines, offsets in decompressed bytes, eof at the end, resume and reset', () => withDir(async (dir) => {
  const root = join(dir, 'archived_sessions')
  await mkdir(root, { recursive: true })
  const p = join(root, 'rollout-arch.jsonl.zst'), text = fakeLines(2000)
  await writeFile(p, zstdCompressSync(Buffer.from(text + '{"tail-without-newline":1}')))
  const all = []
  for await (const s of zstSegments(p, 0, 4096)) all.push(s)
  assert.ok(all.length > 20)
  for (let i = 1; i < all.length; i++) assert.equal(all[i].offset, all[i - 1].end)
  assert.equal(Buffer.concat(all.map((s) => s.buf)).toString(), text)
  assert.ok(all.slice(0, -1).every((s) => !s.eof && s.buf.at(-1) === 0x0a) && all.at(-1).eof)
  assert.equal(all.at(-1).end, Buffer.byteLength(text))
  // 从水位接着读
  const mid = all[5].end, rest = []
  for await (const s of zstSegments(p, mid, 1 << 20)) rest.push(s)
  assert.equal(rest[0].offset, mid)
  assert.equal(Buffer.concat(rest.map((s) => s.buf)).toString(), Buffer.from(text).subarray(mid).toString())
  // 归档被重写、比水位短：从头读
  const gone = []
  for await (const s of zstSegments(p, Buffer.byteLength(text) + 999, 4096)) gone.push(s)
  assert.deepEqual(gone.map((s) => [s.reset, s.end]), [[true, 0]])
  // 一行比一段长：整行带上，不切半行
  const wide = join(root, 'rollout-wide.jsonl.zst'), long = line({ v: 'y'.repeat(10000) }) + line({ v: 1 })
  await writeFile(wide, zstdCompressSync(Buffer.from(long)))
  const w = []
  for await (const s of zstSegments(wide, 0, 100)) w.push(s)
  assert.deepEqual(w.map((s) => s.buf.toString()).filter(Boolean), [line({ v: 'y'.repeat(10000) }), line({ v: 1 })])
  // 一轮里整份按段推，最后一段带 eof
  const core = fakeCore({ chunk: 4096, codex: true })
  core.call.root = root
  await runTranscriptRound({ call: core.call, deviceId: 'w', home: dir, env: {}, sleep: async () => {} })
  const pushed = core.calls.filter(([m]) => m === 'agents.ingest.push').flatMap(([, q]) => q.files ?? []).filter((f) => f.path === p)
  assert.equal(pushed.length, all.length)
  assert.deepEqual(pushed.map((f) => [f.offset, f.end, f.eof]), all.map((s) => [s.offset, s.end, s.eof]))
  // 读到一半 Core 说让路：下一轮从 Core 记的水位接着，拼起来还是整份
  const mark = new Map(), got = []
  let n = 0
  const yieldy = async (method, q) => {
    if (method === 'agents.ingest.plan') return { on: true, limits: { chunk_bytes: 4096, push_bytes: 1 << 20, push_files: 1, diff_page: 10, sql_limit: 10, whole_bytes: 1 << 20 }, advice: { wait_ms: 0 },
      sources: [{ id: 'codex', agent: 'codex', name: 'Codex', fmt: 'jsonl', roots: [root], match: { ...MATCH, exts: ['.jsonl.zst'], names: ['rollout-arch.jsonl.zst'] } }] }
    if (method === 'agents.ingest.diff') return { want: q.files.filter((f) => mark.get(f.path) !== 'eof').map((f) => ({ source: f.source, path: f.path, offset: mark.get(f.path) ?? 0 })) }
    for (const f of q.files ?? []) { got.push(f); mark.set(f.path, f.eof ? 'eof' : f.end) }
    return { files: [], added: 0, advice: { wait_ms: 0, yield: ++n % 7 === 0 } }
  }
  let rounds = 0
  while (mark.get(p) !== 'eof' && rounds < 100) { rounds++; await runTranscriptRound({ call: yieldy, deviceId: 'w', home: dir, env: {}, sleep: async () => {} }) }
  assert.ok(rounds > 3)
  for (let i = 1; i < got.length; i++) assert.equal(got[i].offset, got[i - 1].end)
  assert.equal(got.map((f) => inflateRawSync(Buffer.from(f.z, 'base64')).toString()).join(''), text)
}))

test('DSH 的 .jsonl.zstd 也算压缩归档：判据与 Core scanner.ZST_SUFFIXES 一致，推上去的是解压后的 JSONL', () => withDir(async (dir) => {
  // 判据：.zst 与 .zstd 都算（Core 的 sources.py 给 DSH 登记的是 exts=[".jsonl.zstd"]），大小写不敏感，别的后缀不算
  assert.equal(isZstPath('/h/.codex/sessions/rollout-1.jsonl.zst'), true)
  assert.equal(isZstPath('C:\\Users\\me\\.dsh\\sessions\\p\\u\\session.v4.jsonl.zstd'), true)
  // 大小写敏感，与 Core scanner._is_archive 的 endswith 同口径（Core 下发的 exts 也大小写敏感，这种名字进不来）
  assert.equal(isZstPath('/h/x/session.V4.JSONL.ZSTD'), false)
  assert.equal(isZstPath('/h/x/session.v4.jsonl'), false)
  assert.equal(isZstPath('/h/x/session.v4.jsonl.gz'), false)
  assert.equal(isZstPath(''), false)

  // 真跑一轮：只认 .zst 时这份 .jsonl.zstd 会被当纯文本读，推上去的就是压缩字节（解压出来是乱码、水位也错）
  const root = join(dir, '.dsh', 'sessions', 'proj', 'uuid')
  await mkdir(root, { recursive: true })
  const p = join(root, 'session.v4.jsonl.zstd')
  const text = line({ role: 'user', text: '帮我把没做完的想法整理一下' }) + line({ role: 'assistant', text: '好' })
  await writeFile(p, zstdCompressSync(Buffer.from(text + '{"tail-without-newline":1}')))
  const offsets = new Map(), pushed = []
  const call = async (method, q) => {
    if (method === 'agents.ingest.plan') {
      return { on: true, limits: { chunk_bytes: 4096, push_bytes: 1 << 20, push_files: 10, diff_page: 10, sql_limit: 10, whole_bytes: 1 << 20 }, advice: { wait_ms: 0 },
        sources: [{ id: 'dsh', agent: 'dsh', fmt: 'jsonl', roots: [join(dir, '.dsh', 'sessions')],
          match: { exts: ['.jsonl.zstd'], seg: '', names: [], prefix: 'session.', skip_dirs: [] } }] }
    }
    if (method === 'agents.ingest.diff') {
      return { want: q.files.filter((f) => (offsets.get(f.path) ?? 0) < f.size).map((f) => ({ source: f.source, path: f.path, offset: offsets.get(f.path) ?? 0 })) }
    }
    for (const f of q.files ?? []) { offsets.set(f.path, f.end); pushed.push(f) }
    return { files: [], added: (q.files ?? []).length, advice: { wait_ms: 0 } }
  }
  await runTranscriptRound({ call, deviceId: 'w', home: dir, env: {}, sleep: async () => {} })
  const mine = pushed.filter((f) => f.path === p)
  assert.ok(mine.length >= 1, '这份文件要真的被推到')
  assert.equal(Buffer.concat(mine.map((f) => inflateRawSync(Buffer.from(f.z, 'base64')))).toString(), text, '推上去的是解压后的整行 JSONL（没写完的半行不传）')
  assert.equal(mine.at(-1).eof, true, '读到底标 eof')
  assert.equal(mine.at(-1).end, Buffer.byteLength(text), '水位是解压后的字节数')
  assert.ok(mine.every((f) => f.size > 0 && f.mtime > 0), 'size / mtime 照旧带上（Core 用来判重读）')
}))


test('yield 不饿死后序来源：来源游标跨轮轮转', () => withDir(async (dir) => {
  const roots = ['codex', 'dsh', 'workbuddy'].map((name) => join(dir, 'rot', name))
  const sourceOf = new Map(), offsets = new Map(), pushed = []
  for (const name of ['codex', 'dsh', 'workbuddy']) {
    const root = join(dir, 'rot', name)
    await mkdir(root, { recursive: true })
    for (let i = 0; i < 4; i++) {
      const p = join(root, `${name}-${i}.jsonl`)
      await writeFile(p, line({ i }))
      sourceOf.set(join(root, `${name}-${i}.jsonl`), name)
    }
  }
  const call = async (method, q) => {
    if (method === 'agents.ingest.plan') return {
      on: true, env_keys: [], advice: { wait_ms: 0 },
      limits: { chunk_bytes: 1 << 20, push_bytes: 1 << 20, push_files: 1, diff_page: 50, sql_limit: 10, whole_bytes: 1 << 20 },
      sources: ['codex', 'dsh', 'workbuddy'].map((id, i) => ({ id, agent: id, name: id, fmt: 'jsonl', roots: [roots[i]], match: MATCH })),
    }
    if (method === 'agents.ingest.diff') {
      return { want: q.files.filter((f) => (offsets.get(f.path) ?? 0) < f.size).map((f) => ({ source: f.source, path: f.path, offset: offsets.get(f.path) ?? 0 })) }
    }
    for (const f of q.files ?? []) { offsets.set(f.path, f.end); pushed.push(sourceOf.get(f.path)) }
    return { files: [], added: 0, advice: { wait_ms: 0, yield: true } }
  }
  const deps = { call, deviceId: 'win-rot', home: dir, env: {}, sleep: async () => {} }
  for (let i = 0; i < 6; i++) {
    const r = await runTranscriptRound(deps)
    assert.ok(r.yielded && r.more)
  }
  assert.deepEqual(pushed, ['codex', 'dsh', 'workbuddy', 'codex', 'dsh', 'workbuddy'])
}))

test('同一来源：活跃 .jsonl 与历史 .jsonl.zst backlog 交替推进', () => withDir(async (dir) => {
  const root = join(dir, 'lane', 'codex', 'sessions')
  await mkdir(root, { recursive: true })
  const active = join(root, 'rollout-active.jsonl')
  const old1 = join(root, 'rollout-old1.jsonl.zst'), old2 = join(root, 'rollout-old2.jsonl.zst')
  let text = Array.from({ length: 200 }, (_, i) => line({ a: i })).join('')
  const ztext = line({ a: 1 }) + line({ b: 2 }) + line({ c: 3 })
  await writeFile(active, text)
  await writeFile(old1, zstdCompressSync(Buffer.from(ztext)))
  await writeFile(old2, zstdCompressSync(Buffer.from(ztext)))
  await utimes(old1, 1000, 1000); await utimes(old2, 1100, 1100)
  const offsets = new Map(), done = new Set(), pushes = []
  const call = async (method, q) => {
    if (method === 'agents.ingest.plan') return {
      on: true, advice: { wait_ms: 0 },
      limits: { chunk_bytes: 100, push_bytes: 1 << 20, push_files: 1, diff_page: 50, sql_limit: 10, whole_bytes: 1 << 20 },
      sources: [{ id: 'codex', agent: 'codex', name: 'Codex', fmt: 'jsonl', roots: [root], match: { ...MATCH, exts: ['.jsonl', '.jsonl.zst'], prefix: 'rollout-' } }],
    }
    if (method === 'agents.ingest.diff') {
      return { want: q.files.filter((f) => !(f.path.endsWith('.zst') && done.has(f.path)) && (offsets.get(f.path) ?? 0) < f.size)
        .map((f) => ({ source: 'codex', path: f.path, offset: offsets.get(f.path) ?? 0 })) }
    }
    const out = []
    for (const f of q.files ?? []) {
      offsets.set(f.path, f.end)
      if (f.path.endsWith('.zst') && f.eof) done.add(f.path)
      pushes.push(f)
      out.push({ path: f.path, offset: f.end, done: f.path.endsWith('.zst') ? done.has(f.path) : f.end >= f.size })
    }
    return { files: out, added: 0, advice: { wait_ms: 0 } }
  }
  const deps = { call, deviceId: 'win-lane', home: dir, env: {}, sleep: async () => {} }
  await runTranscriptRound(deps)
  const r1 = pushes.map((f) => f.path)
  assert.ok(r1.length > 0 && r1.every((p) => p === active), '第一轮先推增量明文（占满份额），归档留到下一轮')
  pushes.length = 0
  text += line({ a: 201 }); await writeFile(active, text)
  await runTranscriptRound(deps)
  const r2 = pushes.map((f) => f.path)
  const z2 = r2.filter((p) => p.endsWith('.jsonl.zst'))
  assert.equal(z2.length, 2, '下一轮先推历史 .zst backlog')
  assert.equal(z2[0], r2[0], '归档优先于持续增长的 .jsonl')
  pushes.length = 0
  text += line({ a: 202 }); await writeFile(active, text)
  await runTranscriptRound(deps)
  const r3 = pushes.map((f) => f.path)
  assert.ok(r3.length > 0 && r3.every((p) => p === active), '第三轮又回到增量 .jsonl')
}))

test('DSH_HOME 指向临时目录：同时扫 DSH_HOME/sessions 与默认 ~/.dsh/sessions 并去重', () => withDir(async (dir) => {
  const home = join(dir, 'dsh-real-home'), tmpDsh = join(dir, 'dsh-tmp-home')
  const real = join(home, '.dsh', 'sessions', 'proj', 'u1', 'session.v4.jsonl.zstd')
  const temp = join(tmpDsh, 'sessions', 'proj', 'u2', 'session.v4.jsonl.zstd')
  const text = line({ role: 'user', text: 'hi' })
  await mkdir(join(real, '..'), { recursive: true }); await mkdir(join(temp, '..'), { recursive: true })
  await writeFile(real, zstdCompressSync(Buffer.from(text)))
  await writeFile(temp, zstdCompressSync(Buffer.from(text)))
  const src = { id: 'dsh', agent: 'dsh', name: 'DSH', fmt: 'jsonl', roots: [join(tmpDsh, 'sessions')], match: { ...MATCH, exts: ['.jsonl.zstd'], prefix: 'session.' } }
  assert.deepEqual(rootsFor(src, home, { DSH_HOME: tmpDsh }).sort(), [join(home, '.dsh', 'sessions'), join(tmpDsh, 'sessions')].sort())
  assert.deepEqual(rootsFor({ ...src, roots: [join(home, '.dsh', 'sessions')] }, home, { DSH_HOME: join(home, '.dsh') }), [join(home, '.dsh', 'sessions')])
  const diffed = [], pushed = []
  const call = async (method, q) => {
    if (method === 'agents.ingest.plan') return {
      on: true, env_keys: ['DSH_HOME'], advice: { wait_ms: 0 },
      limits: { chunk_bytes: 1 << 20, push_bytes: 1 << 20, push_files: 40, diff_page: 50, sql_limit: 10, whole_bytes: 1 << 20 },
      sources: [src],
    }
    if (method === 'agents.ingest.diff') {
      for (const f of q.files ?? []) diffed.push(f.path)
      return { want: (q.files ?? []).map((f) => ({ source: 'dsh', path: f.path, offset: 0 })) }
    }
    for (const f of q.files ?? []) pushed.push(f.path)
    return { files: [], added: 0, advice: { wait_ms: 0 } }
  }
  await runTranscriptRound({ call, deviceId: 'win-dsh', home, env: { DSH_HOME: tmpDsh }, sleep: async () => {} })
  assert.equal(diffed.length, 2)
  assert.deepEqual(new Set(diffed), new Set([real, temp]))
  assert.deepEqual(new Set(pushed), new Set([real, temp]))
}))

test('SQLite 来源也受 TURN 上限：大 opencode 单轮最多 3 批，立刻轮转到 workbuddy 并入库', { skip: !sqliteAvailable() && 'node:sqlite 不可用（Node < 22.5）' }, () => withDir(async (dir) => {
  const { DatabaseSync } = await import('node:sqlite')
  const dbPath = join(dir, 'opencode.db')
  const db = new DatabaseSync(dbPath)
  db.exec('CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT)')
  const ins = db.prepare('INSERT INTO t(v) VALUES (?)')
  for (let i = 0; i < 20; i++) ins.run(`v${i}`)
  db.close()
  const wbRoot = join(dir, 'workbuddy')
  await mkdir(wbRoot, { recursive: true })
  const wbFile = join(wbRoot, 'wb.jsonl')
  await writeFile(wbFile, line({ type: 'user', message: { content: 'wb' } }))
  const query = (last) => ({ sql: 'SELECT id, v FROM t WHERE id > ? ORDER BY id LIMIT ?', params: [last, 2], cursor: { id: last } })
  const dbPushes = [], filePushes = [], order = []
  const call = async (method, q) => {
    if (method === 'agents.ingest.plan') return {
      on: true, env_keys: [], advice: { wait_ms: 0 },
      limits: { chunk_bytes: 1 << 20, push_bytes: 1 << 20, push_files: 1, diff_page: 50, sql_limit: 2, whole_bytes: 1 << 20 },
      sources: [
        { id: 'opencode', agent: 'opencode', name: 'OpenCode', fmt: 'sqlite', roots: [dbPath], match: MATCH, sqlite: { [dbPath]: query(0) } },
        { id: 'workbuddy', agent: 'workbuddy', name: 'WorkBuddy', fmt: 'jsonl', roots: [wbRoot], match: MATCH },
      ],
    }
    if (method === 'agents.ingest.diff') {
      return { want: q.files.filter((f) => f.path === wbFile && !filePushes.some((x) => x.path === f.path)).map((f) => ({ source: f.source, path: f.path, offset: 0 })) }
    }
    if (q.db) {
      const item = q.db[0]
      dbPushes.push(item); order.push('opencode')
      const rows = item.rows ?? []
      const last = rows.at(-1)?.[0] ?? 0
      return { added: rows.length, advice: { wait_ms: 0 }, db: [{ more: true, query: query(last) }] }
    }
    for (const f of q.files ?? []) { filePushes.push(f); order.push('workbuddy') }
    return { added: (q.files ?? []).length, files: [], advice: { wait_ms: 0 } }
  }
  const r = await runTranscriptRound({ call, deviceId: 'win-sqlite-turn', home: dir, env: {}, sleep: async () => {} })
  assert.equal(dbPushes.length, TURN)
  assert.equal(filePushes.length, 1)
  assert.equal(filePushes[0].path, wbFile)
  assert.deepEqual(order, ['opencode', 'opencode', 'opencode', 'workbuddy'])
  assert.equal(r.more, true)
  assert.equal(r.yielded, false)
}))
