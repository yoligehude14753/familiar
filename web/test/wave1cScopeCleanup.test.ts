// 干什么：Wave 1-C 附件 / 上传取消 / 登出清理回归——
//   ① 移除上传中的附件会中止本端请求并通过当前连接取消半截上传；取消失败不产生未处理拒绝；
//   ② 取消上传经中继时走 Noise 隧道（P1-2），不再直连 httpFetch 落空；
//   ③ 退出登录清 bootCache / 主会话 / 会话草稿，并等待原生 session.clear（P1-5）；
//   ④ 恢复的附件图片预览走短期票据（P1-3）。
// 怎么跑（web/ 下）：bash test/run_all.sh wave1cScopeCleanup
import './env-stub'
import './dom-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { attach } from '../src/lib/attach'
import { cancelUploads, newUp, runUploads } from '../src/lib/browserUpload'
import { cancelUploadSession } from '../src/lib/resumable'
import { CoreClient } from '../src/lib/client'
import { Tunnel, setTunnel } from '../src/lib/tunnel'
import { bootClear, bootGet, bootSet } from '../src/lib/bootCache'
import { SignOutLocalError, signOutLocal } from '../src/lib/bridge'
import { ChatStore, MAIN, stopBootSaves } from '../src/lib/chat'
import { resetInterceptors, setHttpHandlers } from '../src/lib/http'
import { dragOut, fetchFile, fetchStateOf } from '../src/lib/fileFetch'

const tick = (ms = 10) => new Promise((r) => setTimeout(r, ms))
const waitFor = async (f: () => boolean, ms = 2000) => {
  const t0 = Date.now()
  while (!f()) { if (Date.now() - t0 > ms) throw new Error('timeout'); await tick(5) }
}
const RELAY = 'https://relay.example/h/aaaaaaaaaaaaaaaa'

/** 极简中继隧道：收到一条流式请求后按给定状态码 / JSON 回一条回应。 */
function replySock(status: number, payload: unknown) {
  const enc = new TextEncoder(), dec = new TextDecoder()
  const sock: any = {
    sent: [] as Uint8Array[], requests: [] as { method: string; path: string; headers: [string, string][] }[],
    onstream: null as ((f: Uint8Array) => void) | null, bufferedAmount: 0,
    sendStream(f: Uint8Array) {
      sock.sent.push(f.slice())
      const sid = new DataView(f.buffer, f.byteOffset).getUint32(0, false)
      if (f[4] !== 1) return
      const m = JSON.parse(dec.decode(f.subarray(5)))
      sock.requests.push(m)
      queueMicrotask(() => {
        const body = enc.encode(JSON.stringify(payload))
        const push = (kind: number, p: Uint8Array = new Uint8Array(0)) => {
          const out = new Uint8Array(5 + p.length)
          new DataView(out.buffer).setUint32(0, sid, false); out[4] = kind; out.set(p, 5)
          sock.onstream?.(out)
        }
        push(4, enc.encode(JSON.stringify({ status, headers: [['content-type', 'application/json']], length: body.length })))
        push(5, body)
        push(6)
      })
    },
  }
  return sock
}

test('移除上传中的附件：中止本地 signal 并经当前连接取消 Core 半截上传；草稿不复活', async () => {
  const realFetch = globalThis.fetch
  let putSignal: AbortSignal | undefined
  let putStarted = false
  const deletes: string[] = []
  ;(globalThis as any).fetch = async (input: any, init: RequestInit = {}) => {
    const u = new URL(String(input)); const method = (init.method || 'GET').toUpperCase()
    if (u.pathname === '/v1/uploads' && method === 'POST') {
      return new Response(JSON.stringify({ upload_id: 'up_1', offset: 0, chunk_size: 1024 }), { status: 200 })
    }
    if (method === 'PUT') {
      putStarted = true; putSignal = init.signal ?? undefined
      return await new Promise<Response>((_ok, fail) => {
        const sig = init.signal
        if (!sig) return
        const abort = () => fail(new DOMException('aborted', 'AbortError'))
        if (sig.aborted) abort(); else sig.addEventListener('abort', abort, { once: true })
      })
    }
    return new Response('{}', { status: 200 })
  }
  try {
    const c: any = {
      info: { state: 'connected' }, session: { node_id: 'n', access_token: 'tok' },
      onState: () => () => {}, request: async () => ({}),
      bulkRoute: (p: string) => ({ url: 'http://core' + p, direct: false }),
      bulkUrl: (p: string) => 'http://core' + p,
      deleteUpload: async (id: string) => { deletes.push(id); return true },
    }
    const a = attach(c)
    const file = new File([new Uint8Array(2048)], 'big.bin', { type: 'application/octet-stream' })
    a.add('k', [file])
    await waitFor(() => putStarted)
    const d = a.list('k')[0]
    assert.ok(d)
    assert.equal(d.uploadId, 'up_1')
    a.remove('k', d.id)
    assert.equal(putSignal?.aborted, true, '移除时中止本端上传请求')
    await waitFor(() => deletes.includes('up_1'))
    await tick(20)
    assert.deepEqual(deletes, ['up_1'], '用当前连接的 boot 取消 Core 半截上传')
    assert.equal(a.list('k').length, 0, '移除后迟到的上传结果不会把草稿复活')
  } finally {
    ;(globalThis as any).fetch = realFetch
  }
})

test('取消上传失败不静默吞异常：返回 false，不产生未处理拒绝', async () => {
  const c: any = { deleteUpload: async () => { throw new Error('network down') } }
  assert.equal(await cancelUploadSession(c, 'up_x'), false)
  const ids: string[] = []
  const c2: any = { deleteUpload: async (id: string) => { ids.push(id); return true } }
  assert.deepEqual(await cancelUploads(c2, ['up_1', undefined, 'up_2']), [true, false, true])
  assert.deepEqual(ids, ['up_1', 'up_2'])
})

test('上传取消 / 运行中的取消信号：中止后 runUploads 返回 cancelled，不再继续传下一个文件', async () => {
  const ac = new AbortController()
  const st = newUp([new File(['aaa'], 'a.txt'), new File(['bbb'], 'b.txt')])
  const seen: string[] = []
  const uploader = async (_c: any, f: File, o: any) => {
    seen.push(f.name)
    ac.abort()
    return { ok: true as const, att: { file_id: 'f_' + f.name, name: f.name, size: 3 } }
  }
  const r = await runUploads({} as any, st, () => {}, { uploader, signal: ac.signal })
  assert.equal(r, 'cancelled')
  assert.deepEqual(seen, ['a.txt'], '取消后不再传后面的文件')
  // 取消后再点重试（新 signal）能接着使用已有 done / uploadId
  const st2 = newUp([new File(['ccc'], 'c.txt')])
  const ac2 = new AbortController()
  assert.equal(await runUploads({} as any, st2, () => {}, { uploader: async () => ({ ok: true, att: { file_id: 'f_c', name: 'c.txt', size: 3 } }), signal: ac2.signal }), 'ok')
})

test('中继上取消半截上传走 Noise 隧道（DELETE /v1/uploads/{id}，Bearer 头），不走直连 HTTP', async () => {
  const enc = new TextEncoder(), dec = new TextDecoder()
  class FakeSock {
    sent: Uint8Array[] = []
    onstream: ((f: Uint8Array) => void) | null = null
    bufferedAmount = 0
    requests: { method: string; path: string; headers: [string, string][] }[] = []
    sendStream(f: Uint8Array) {
      this.sent.push(f.slice())
      const sid = new DataView(f.buffer, f.byteOffset).getUint32(0, false)
      if (f[4] !== 1) return
      const m = JSON.parse(dec.decode(f.subarray(5)))
      this.requests.push({ method: m.method, path: m.path, headers: m.headers ?? [] })
      queueMicrotask(() => {
        const body = enc.encode('{"ok":true}')
        this.push(sid, 4, enc.encode(JSON.stringify({ status: 200, headers: [], length: body.length })))
        this.push(sid, 5, body)
        this.push(sid, 6)
      })
    }
    private push(sid: number, kind: number, p: Uint8Array = new Uint8Array(0)) {
      const f = new Uint8Array(5 + p.length)
      new DataView(f.buffer).setUint32(0, sid, false); f[4] = kind; f.set(p, 5)
      this.onstream?.(f)
    }
  }
  const sock = new FakeSock()
  setTunnel(new Tunnel(sock as any))
  const realFetch = globalThis.fetch
  let fetchHits = 0
  ;(globalThis as any).fetch = async () => { fetchHits++; return new Response('{}') }
  try {
    const RELAY = 'https://relay.example/h/aaaaaaaaaaaaaaaa'
    const c = new CoreClient({ base: RELAY, roster: [], node_id: 'n', access_token: 'tok', refresh_token: 'r', owner_id: 'o', saved_at: 0 } as any)
    assert.equal(await c.deleteUpload('up 1'), true)
    assert.equal(fetchHits, 0, '经中继时不能落到直连 fetch')
    assert.equal(sock.requests.length, 1)
    assert.equal(sock.requests[0].method, 'DELETE')
    assert.equal(sock.requests[0].path, '/v1/uploads/up%201')
    const auth = Object.fromEntries(sock.requests[0].headers.map(([k, v]) => [k.toLowerCase(), v]))
    assert.equal(auth.authorization, 'Bearer tok')
  } finally {
    setTunnel(null)
    ;(globalThis as any).fetch = realFetch
  }
})

test('退出登录：清 bootCache / 主会话 / 会话草稿，并等原生 session.clear 后再返回', async () => {
  const g = globalThis as any
  bootSet('o1', 'main', [{ message_id: 'm1', role: 'assistant', text: '旧聊天', presentations: [], created_at: 1 } as any])
  localStorage.setItem('pam.main_session', 'main')
  sessionStorage.setItem('pam.draft.new', '上一账号的草稿')
  const messages: unknown[] = []
  let resolved = false
  g.webkit = {
    messageHandlers: {
      pam: {
        postMessage: async (m: unknown) => {
          messages.push(m)
          await tick(25)
          resolved = true
          return { ok: true, cleared: { transport: true, session: true, device_secret: true, tunnel: true, boot_cache: true }, generation: 1 }
        },
      },
    },
  }
  try {
    await signOutLocal()
    assert.equal(resolved, true, '等待原生 session.clear 完成')
    assert.deepEqual(messages, [{ type: 'session.clear', scope: 'local', clear_boot_cache: true }])
    assert.equal(bootGet('o1', 'main'), null, '清掉本机首屏聊天缓存')
    assert.equal(localStorage.getItem('pam.main_session'), null, '清掉旧主会话 id')
    assert.equal(sessionStorage.getItem('pam.draft.new'), null, '清掉旧账号草稿')
  } finally {
    delete g.webkit
    sessionStorage.clear()
  }
  // 浏览器路径同样清会话与首屏缓存
  localStorage.setItem('pam.session', JSON.stringify({ base: 'http://core', access_token: 'tok', refresh_token: 'r', node_id: 'n' }))
  bootSet('o1', 'main', [{ message_id: 'm2', role: 'assistant', text: '旧聊天2', presentations: [], created_at: 1 } as any])
  await signOutLocal()
  assert.equal(localStorage.getItem('pam.session'), null)
  assert.equal(bootGet('o1', 'main'), null)
  assert.match(readFileSync(resolve('src/components/LoginSecurity.tsx'), 'utf8'), /bootClear\(\)[\s\S]{0,80}signOutLocal\(\)/)
})

test('退出登录只清 owner 草稿 / 导航键，保留 pam.participant.v1 独立凭据', async () => {
  const g = globalThis as any
  delete g.webkit
  const participant = JSON.stringify({ accessToken: 'ptabi', participantId: 'p1', sessionId: 's1', displayName: '访客' })
  const removed = [
    'pam.draft.new', 'pam.draft.ses_1', 'pam.memory.draft.identity', 'pam.first_send',
    'pam.memory.from', 'pam.memory.search_q', 'pam.search_back', 'pam.settings.page',
    'pam.open_agent_panel', 'pam.newside.prefill', 'pam.newgroup', 'pam.router.session',
  ]
  try {
    sessionStorage.setItem('pam.participant.v1', participant)
    for (const k of removed) sessionStorage.setItem(k, 'old')
    sessionStorage.setItem('pam.keep.unrelated', 'keep')
    await signOutLocal()
    assert.equal(sessionStorage.getItem('pam.participant.v1'), participant, 'participant 独立凭据不能被清掉')
    for (const k of removed) assert.equal(sessionStorage.getItem(k), null, `${k} 应被清掉`)
    assert.equal(sessionStorage.getItem('pam.keep.unrelated'), 'keep', '无关的会话存储不动')
    assert.doesNotMatch(readFileSync(resolve('src/lib/bridge.ts'), 'utf8'), /sessionStorage\.clear\(\)/)
  } finally { sessionStorage.clear() }
})

test('legacy 壳 signOutLocal 接受 true/{ok:true}，null / {ok:false} / rejection / 超时都失败', async () => {
  const g = globalThis as any
  const setup = (post: (m: any) => unknown) => { g.webkit = { messageHandlers: { pam: { postMessage: post } } } }
  try {
    const full = { ok: true, cleared: { transport: true, session: true, device_secret: true, tunnel: true, boot_cache: true }, generation: 1 }
    const failures: [string, (m: any) => unknown][] = [
      ['null', async () => null],
      ['{ok:false}', async () => ({ ok: false })],
      ['{ok:"true"}', async () => ({ ok: 'true' })],
      ['rejection', async () => { throw new Error('native reject') }],
      ['timeout', () => new Promise(() => {})],
    ]
    for (const [name, post] of failures) {
      setup(post)
      await assert.rejects(() => signOutLocal({ timeoutMs: 20 }), SignOutLocalError, name)
    }
    // Legacy native shells (no contract v1 transport descriptor) still log out with their old true/{ok:true} reply.
    for (const legacy of [true, { ok: true }] as unknown[]) {
      setup(async () => legacy)
      await signOutLocal({ timeoutMs: 20 })
    }
    let calls = 0
    setup(async (m) => {
      if (m.type !== 'session.clear') return false
      calls++
      bootSet('o1', 'main', [{ message_id: 'm1', role: 'assistant', text: '清理等待期间写回', presentations: [], created_at: 1 } as any])
      return full
    })
    await signOutLocal({ timeoutMs: 20 })
    assert.equal(calls, 1)
    assert.equal(bootGet('o1', 'main'), null, '确认成功后再清一次首屏缓存')
    setup(async () => full)
    await signOutLocal({ timeoutMs: 20 })
  } finally { delete g.webkit; sessionStorage.clear(); bootClear() }
})

test('退出清理顺序：auth.logout 成功即 c.stop / stopBootSaves，原生确认后再 bootClear + reload；失败只重试本机清理', () => {
  const src = readFileSync(resolve('src/components/LoginSecurity.tsx'), 'utf8')
  assert.match(src, /if \(!loggedOut\.current\) await c\.request\('auth\.logout', \{\}\)[\s\S]{0,120}loggedOut\.current = true[\s\S]{0,120}c\.stop\(\)[\s\S]{0,120}stopBootSaves\(\)[\s\S]{0,120}bootClear\(\)[\s\S]{0,160}await signOutLocal\(\)[\s\S]{0,120}bootClear\(\)[\s\S]{0,120}location\.reload\(\)/)
  assert.match(src, /loggedOut\.current \? t\('本机清理没有完成，再试一次'\) : t\('没退出成功，再试一次'\)/)
})

test('停止 / 退出时取消待触发的 chat bootCache 写回计时器，迟到回调与后续 emit 都不再写回', async () => {
  bootClear()
  let notifyStop: (() => void) | undefined
  const c: any = {
    on: () => () => {}, onStop: (f: () => void) => { notifyStop = f; return () => {} }, onState: () => () => {},
    info: { state: 'connected' }, session: { node_id: 'n', access_token: 'pat', owner_id: 'o1' },
    request: async (m: string) => m === 'chat.history'
      ? { messages: [{ message_id: 'm1', role: 'assistant', text: '旧聊天', presentations: [], created_at: 1 }] }
      : {},
  }
  const store = new ChatStore(c)
  const realSetTimeout = globalThis.setTimeout
  const timers: (() => void)[] = []
  const captureTimers = () => {
    ;(globalThis as any).setTimeout = ((fn: any, _ms?: number, ...args: any[]) => {
      timers.push(() => fn(...args))
      return timers.length as any
    }) as any
  }
  captureTimers()
  try { await store.load(MAIN) } finally { (globalThis as any).setTimeout = realSetTimeout }
  assert.equal(timers.length, 1, 'load 之后安排了一次首屏缓存写回')
  notifyStop?.() // 模拟 CoreClient.stop()
  timers[0]()
  assert.equal(bootGet('o1', 'main'), null, 'client.stop 取消后迟到的计时器不能写回')
  stopBootSaves()
  captureTimers()
  try { (store as any).emit() } finally { (globalThis as any).setTimeout = realSetTimeout }
  assert.equal(timers.length, 1, '退出后新的 emit 也不能重新安排写回')
})

test('旧连接 / 旧绑定的附件取消 DELETE 遇 401/403 不触发全局重新登录或授权提示', async () => {
  const realFetch = globalThis.fetch
  resetInterceptors()
  let relogins = 0, notices = 0
  setHttpHandlers({ relogin: () => { relogins++ }, notice: () => { notices++ } })
  try {
    ;(globalThis as any).fetch = async () => new Response(JSON.stringify({ error: { code: 'token_expired' } }), { status: 401, headers: { 'content-type': 'application/json' } })
    const old = new CoreClient({ base: 'http://192.168.1.9:18810', roster: [], node_id: 'n', access_token: 'old', refresh_token: 'r', owner_id: 'old', saved_at: 0 } as any)
    old.stop()
    assert.equal(await old.deleteUpload('up_old'), false)
    await tick()
    assert.equal(relogins, 0, '旧连接的 401 不能把新账号踢出去')
    assert.equal(notices, 0)

    ;(globalThis as any).fetch = async () => new Response(JSON.stringify({ error: { code: 'fence_denied' } }), { status: 403, headers: { 'content-type': 'application/json' } })
    const old2 = new CoreClient({ base: 'http://192.168.1.9:18810', roster: [], node_id: 'n', access_token: 'old', refresh_token: 'r', owner_id: 'old', saved_at: 0 } as any)
    assert.equal(await old2.deleteUpload('up_old2'), false)
    await tick()
    assert.equal(relogins, 0)
    assert.equal(notices, 0, '后台清理请求不弹全局授权提示')

    setTunnel(new Tunnel(replySock(401, { error: { code: 'token_expired' } }) as any))
    const relay = new CoreClient({ base: RELAY, roster: [], node_id: 'n', access_token: 'old', refresh_token: 'r', owner_id: 'old', saved_at: 0 } as any)
    assert.equal(await relay.deleteUpload('up_relay'), false)
    await tick()
    assert.equal(relogins, 0, '中继隧道 401 同样不触发全局重新登录')
    assert.equal(notices, 0)
  } finally {
    resetInterceptors(); setTunnel(null); (globalThis as any).fetch = realFetch
  }
})

test('中继线路但隧道不在（例如 client.stop() 后）：deleteUpload 返回 false，绝不落到普通 HTTP 的中继 404', async () => {
  const realFetch = globalThis.fetch
  let fetchHits = 0
  ;(globalThis as any).fetch = async () => { fetchHits++; return new Response('{}', { status: 404 }) }
  try {
    setTunnel(null)
    const relay = new CoreClient({ base: RELAY, roster: [], node_id: 'n', access_token: 'tok', refresh_token: 'r', owner_id: 'o', saved_at: 0 } as any)
    assert.equal(await relay.deleteUpload('up_1'), false)
    assert.equal(fetchHits, 0)
    setTunnel(new Tunnel(replySock(200, { ok: true }) as any))
    relay.stop()
    assert.equal(await relay.deleteUpload('up_2'), false)
    assert.equal(fetchHits, 0, '隧道被 stop 清掉后仍不能退化成普通 HTTP 删除')
  } finally { setTunnel(null); (globalThis as any).fetch = realFetch }
})

test('begin POST /v1/uploads 未返回就移除附件：等 begin 完成拿到 uploadId 后立刻取消服务端会话，不继续传块', async () => {
  const realFetch = globalThis.fetch
  let beginStarted = false
  let beginAborted = false
  let resolveBegin!: () => void
  let putStarted = false
  const deletes: string[] = []
  const begin = new Promise<Response>((resolve) => {
    resolveBegin = () => resolve(new Response(JSON.stringify({ upload_id: 'up_begin', offset: 0, chunk_size: 1024 }), { status: 200 }))
  })
  ;(globalThis as any).fetch = async (input: any, init: RequestInit = {}) => {
    const u = new URL(String(input)); const method = (init.method || 'GET').toUpperCase()
    if (u.pathname === '/v1/uploads' && method === 'POST') {
      beginStarted = true
      beginAborted = !!init.signal?.aborted
      return begin
    }
    if (method === 'PUT') { putStarted = true; return new Response('{}', { status: 200 }) }
    return new Response('{}', { status: 200 })
  }
  try {
    const c: any = {
      info: { state: 'connected' }, session: { node_id: 'n', access_token: 'tok' }, onState: () => () => {},
      request: async () => ({}),
      bulkRoute: (p: string) => ({ url: 'http://core' + p, direct: false }),
      bulkUrl: (p: string) => 'http://core' + p,
      deleteUpload: async (id: string) => { deletes.push(id); return true },
    }
    const a = attach(c)
    a.add('k', [new File([new Uint8Array(2048)], 'big.bin', { type: 'application/octet-stream' })])
    await waitFor(() => beginStarted)
    const d = a.list('k')[0]
    assert.ok(d)
    a.remove('k', d.id)
    assert.equal(beginAborted, false, 'begin 请求不跟草稿 abort 取消绑定')
    resolveBegin()
    await waitFor(() => deletes.includes('up_begin'))
    await tick(20)
    assert.deepEqual(deletes, ['up_begin'], 'begin 返回的 uploadId 被立即取消')
    assert.equal(putStarted, false, '已中止，不再继续传块')
    assert.equal(a.list('k').length, 0, '移除后草稿不复活')
  } finally { (globalThis as any).fetch = realFetch }
})

test('恢复的附件图片预览经短期票据加载，不把无票相对 URL 直接放进 <img>（P1-3）', () => {
  const chat = readFileSync(resolve('src/pages/Chat.tsx'), 'utf8')
  assert.match(chat, /function DraftImage\([\s\S]{0,600}?useTicketSrc\(/)
  assert.match(chat, /<DraftImage preview=\{d\.preview\}/)
  assert.doesNotMatch(chat, /<img src=\{d\.preview\}/)
})

test('原生 file.open / dragOut 每次取最新会话鉴权头（令牌刷新后不再用旧快照）', async () => {
  const g = globalThis as any
  const posted: any[] = []
  let token = 'tok-old'
  const c = {
    httpUrl: (p: string) => 'http://core.local' + p,
    httpAuthHeaders: () => ({ authorization: 'Bearer ' + token }),
  } as any
  g.webkit = { messageHandlers: { pam: { postMessage: async (m: any) => { posted.push(m); return { ok: true } } } } }
  try {
    token = 'tok-open'
    assert.deepEqual(await fetchFile(c.httpUrl.bind(c), 'k-fresh-open', '/v1/files/f1', 'a.txt', 'open', null, () => c.httpAuthHeaders()), { ok: true })
    const open = posted.find((m) => m.type === 'file.open' && m.key === 'k-fresh-open')
    assert.equal(open?.headers?.authorization, 'Bearer tok-open', 'file.open 必须带当前会话 Authorization 头')

    // dragstart 时才取头：渲染时创建回调、拖动前令牌已换，也要用新头
    token = 'tok-before-drag'
    const onDragStart = dragOut(c.httpUrl.bind(c), 'k-drag', '/v1/files/f2', 'b.txt', () => c.httpAuthHeaders())
    token = 'tok-after-refresh'
    onDragStart({ preventDefault() {} } as any)
    await tick(5)
    const drag = posted.find((m) => m.type === 'file.drag' && m.key === 'k-drag')
    assert.equal(drag?.headers?.authorization, 'Bearer tok-after-refresh', 'dragOut 必须带当前会话 Authorization 头')
  } finally {
    delete g.webkit
  }
})

test('fetchFile 两条重试路径（auth 自动重试 / 失败后手动重试）都重新读取最新鉴权头', async () => {
  const g = globalThis as any
  const posted: any[] = []
  let token = 'tok-start'
  const c = {
    httpUrl: (p: string) => 'http://core.local' + p,
    httpAuthHeaders: () => ({ authorization: 'Bearer ' + token }),
  } as any
  const openCalls = (key: string) => posted.filter((m) => m.type === 'file.open' && m.key === key)
  g.webkit = {
    messageHandlers: {
      pam: {
        postMessage: async (m: any) => {
          posted.push(m)
          if (m.type !== 'file.open') return null
          if (m.key === 'k-auth-retry') {
            if (openCalls('k-auth-retry').length === 1) {
              token = 'tok-refreshed'
              return { ok: false, reason: 'auth' }
            }
            return { ok: true }
          }
          if (m.key === 'k-manual-retry') {
            if (openCalls('k-manual-retry').length === 1) return { ok: false, reason: 'network' }
            return { ok: true }
          }
          return { ok: true }
        },
      },
    },
  }
  const realSetTimeout = g.setTimeout
  g.setTimeout = ((fn: any, ms?: number, ...args: any[]) => realSetTimeout(fn, ms === 1500 ? 0 : ms, ...args)) as any
  try {
    // 路径 1：auth 失败 -> 等令牌刷新 -> 自动重试应带新头
    token = 'tok-before-auth-retry'
    assert.deepEqual(await fetchFile(c.httpUrl.bind(c), 'k-auth-retry', '/v1/files/a', 'a.txt', 'open', null, () => c.httpAuthHeaders()), { ok: true })
    assert.deepEqual(openCalls('k-auth-retry').map((m) => m.headers?.authorization), ['Bearer tok-before-auth-retry', 'Bearer tok-refreshed'])

    // 路径 2：失败态里的 retry() 是迟到点击，令牌已再次刷新，也必须用新头
    token = 'tok-before-manual'
    assert.deepEqual(await fetchFile(c.httpUrl.bind(c), 'k-manual-retry', '/v1/files/b', 'b.txt', 'save', null, () => c.httpAuthHeaders()), { ok: false, reason: 'network' })
    const failed = fetchStateOf('k-manual-retry')
    assert.ok(failed && failed.state === 'failed')
    token = 'tok-after-manual-refresh'
    failed.retry()
    await waitFor(() => openCalls('k-manual-retry').length >= 2)
    assert.deepEqual(openCalls('k-manual-retry').map((m) => m.headers?.authorization), ['Bearer tok-before-manual', 'Bearer tok-after-manual-refresh'])
  } finally {
    g.setTimeout = realSetTimeout
    delete g.webkit
  }
})
