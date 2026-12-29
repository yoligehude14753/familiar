// @ts-nocheck
// Slash command lifecycle tests: running ack removes the optimistic user bubble, waits on completion,
// supports the legacy synchronous reply, and falls back when an older Core rejects client_command_id.
import { afterEach, describe, expect, it } from 'vitest'

const g = globalThis as any
const mem = new Map<string, string>()
g.localStorage = {
  getItem: (k: string) => mem.get(k) ?? null,
  setItem: (k: string, v: string) => { mem.set(k, v) },
  removeItem: (k: string) => { mem.delete(k) },
  key: (i: number) => Array.from(mem.keys())[i] ?? null,
  get length() { return mem.size },
}
const smem = new Map<string, string>()
g.sessionStorage = {
  getItem: (k: string) => smem.get(k) ?? null,
  setItem: (k: string, v: string) => { smem.set(k, v) },
  removeItem: (k: string) => { smem.delete(k) },
  clear: () => { smem.clear() },
}
g.window = g
g.addEventListener ??= () => {}
g.removeEventListener ??= () => {}
g.document ??= { addEventListener: () => {}, removeEventListener: () => {}, visibilityState: 'visible', hidden: false }
g.location ??= { href: 'http://localhost/', hash: '', search: '', protocol: 'http:', host: 'localhost', origin: 'http://localhost/' }
g.navigator ??= { userAgent: 'node', onLine: true }
g.__PAM_LOCALE__ ??= 'zh'
g.__PAM_VERSION__ ??= '0.0.0-test'
g.__PAM_BUILD__ ??= ''
g.__PAM_NOTES__ ??= ''

const { ChatStore, isSlashCommand } = await import('./chat')
const { clientConfigSupportsOrchestration } = await import('./client')

class FakeClient {
  info = { state: 'connected' }
  session = { owner_id: 'test-owner' }
  listeners = new Set<(e: any) => void>()
  requests: { method: string; params: Record<string, any>; timeout?: number }[] = []
  handler: (method: string, params: Record<string, any>) => Promise<any> = async () => ({})
  on(fn: (e: any) => void) { this.listeners.add(fn); return () => { this.listeners.delete(fn) } }
  onStop() { return () => {} }
  request(method: string, params: Record<string, any> = {}, timeout?: number) {
    this.requests.push({ method, params: { ...params }, timeout })
    return this.handler(method, params)
  }
  emit(event: string, payload: Record<string, any>) {
    for (const fn of this.listeners) fn({ type: 'event', event, payload, seq: 0, ts_ms: Date.now() })
  }
}

const stores: ChatStore[] = []
function makeStore(client: FakeClient) {
  const store = new ChatStore(client as any)
  stores.push(store)
  return store
}

afterEach(() => {
  for (const s of stores.splice(0)) s.stop()
  mem.clear(); smem.clear()
})

describe('slash command lifecycle', () => {
  it('recognizes only commands from the Familiar slash-command table', () => {
    expect(isSlashCommand('/compact')).toBe(true)
    expect(isSlashCommand('  /status now')).toBe(true)
    expect(isSlashCommand('/foo')).toBe(false)
    expect(isSlashCommand('/usr/bin/env')).toBe(false)
    expect(isSlashCommand('hello')).toBe(false)
  })

  it('running ack drops optimistic user bubble and clears on compaction_done / note done', async () => {
    const client = new FakeClient()
    let history: any[] = []
    client.handler = async (method) => {
      if (method === 'chat.history') return { messages: history }
      return { message_id: null, session_id: 'main', command_id: 'cmd_compact_1', status: 'running', text: '正在整理较早的对话…' }
    }
    const store = makeStore(client)
    await store.send(null, '/compact')
    let st = store.get(null)
    expect(st.messages).toEqual([])
    expect(st.pendingSlash?.id).toBe('cmd_compact_1')
    expect(st.compacting).toBe(true)
    expect(st.streaming).toBe(true)
    const req = client.requests.find((r) => r.method === 'chat.stream')!
    expect(req.params.client_command_id).toBe(req.params.client_message_id)
    expect(req.timeout).toBeGreaterThan(30_000)

    client.emit('delta.compaction_done', { session_id: 'main', trigger: 'manual', compacted: 4 })
    st = store.get(null)
    expect(st.compacting).toBe(false)
    expect(st.pendingSlash).toBeFalsy()
    expect(st.streaming).toBe(false)

    history = [{ message_id: 'msg_note_1', role: 'assistant', text: '已把 4 条较早的消息整理成摘要', presentations: [], created_at: Date.now() }]
    client.emit('delta.message_start', {
      session_id: 'main', message_id: 'msg_note_1', role: 'assistant',
      meta: { slash_note: true, slash_command_id: 'cmd_compact_1' }, slash_note: true, command_id: 'cmd_compact_1',
    })
    client.emit('delta.message_done', {
      session_id: 'main', message_id: 'msg_note_1', status: 'complete',
      text: '已把 4 条较早的消息整理成摘要', slash_note: true, command_id: 'cmd_compact_1',
      meta: { slash_note: true, slash_command_id: 'cmd_compact_1' },
    })
    await store.load(null)
    st = store.get(null)
    expect(st.messages.map((m) => m.role)).toEqual(['assistant'])
    expect(st.messages[0].text).toContain('4')
    expect(st.messages.some((m) => m.role === 'user' && m.text.includes('/compact'))).toBe(false)
    await store.load(null)
    expect(store.get(null).messages.some((m) => m.role === 'user' && m.text.includes('/compact'))).toBe(false)
  })

  it('shows the legacy synchronous text reply without keeping the slash bubble', async () => {
    const client = new FakeClient()
    let history: any[] = []
    client.handler = async (method) => {
      if (method === 'chat.history') return { messages: history }
      return { message_id: null, session_id: 'main', text: '已把 2 条较早的消息整理成摘要' }
    }
    const store = makeStore(client)
    await store.send(null, '/compact')
    const st = store.get(null)
    expect(st.messages.map((m) => m.role)).toEqual(['assistant'])
    expect(st.messages[0].text).toContain('2')
    expect(st.pendingSlash).toBeFalsy()
    expect(st.compacting).toBe(false)
    expect(st.streaming).toBe(false)
    history = [{ message_id: 'msg_legacy_note', role: 'assistant', text: '已把 2 条较早的消息整理成摘要', presentations: [], created_at: Date.now() }]
    await store.load(null)
    expect(store.get(null).messages.some((m) => m.role === 'user' && m.text.includes('/compact'))).toBe(false)
  })

  it('retries without client_command_id when an older Familiar rejects the new parameter', async () => {
    const client = new FakeClient()
    let calls = 0
    client.handler = async (method, params) => {
      if (method === 'chat.history') return { messages: [] }
      calls += 1
      if (calls === 1) throw Object.assign(new Error('参数不认识'), { code: 'bad_request', data: { code: 'bad_request', param: 'client_command_id' } })
      expect(params.client_command_id).toBeUndefined()
      return { message_id: null, session_id: 'main', text: '已把 1 条较早的消息整理成摘要' }
    }
    const store = makeStore(client)
    await store.send(null, '/compact')
    expect(calls).toBe(2)
    expect(client.requests[0].params.client_command_id).toBeTruthy()
    expect(client.requests[1].params.client_command_id).toBeUndefined()
    const st = store.get(null)
    expect(st.messages.map((m) => m.role)).toEqual(['assistant'])
    expect(st.messages[0].text).toContain('1')
  })

  it('keeps slash state cleared when completion arrives before the running ack resolves', async () => {
    const client = new FakeClient()
    const cmid = 'cm_compact_early_01'
    const noteId = 'msg_early_note_1'
    const noteText = '已把 4 条较早的消息整理成摘要'
    let history: any[] = []
    let release!: (value: any) => void
    client.handler = (method) => {
      if (method === 'chat.history') return Promise.resolve({ messages: history })
      return new Promise((resolve) => { release = resolve })
    }
    const store = makeStore(client)
    const pending = store.send(null, '/compact', false, undefined, undefined, undefined, undefined, 'chat.stream', cmid)
    await Promise.resolve()
    history = [{ message_id: noteId, role: 'assistant', text: noteText, presentations: [], created_at: Date.now() }]
    client.emit('delta.message_start', {
      session_id: 'main', message_id: noteId, role: 'assistant',
      meta: { slash_note: true, slash_command_id: cmid }, slash_note: true, command_id: cmid,
    })
    client.emit('delta.message_done', {
      session_id: 'main', message_id: noteId, status: 'complete', text: noteText,
      meta: { slash_note: true, slash_command_id: cmid }, slash_note: true, command_id: cmid,
    })
    release({ message_id: null, session_id: 'main', command_id: cmid, status: 'running', text: '正在整理较早的对话…' })
    await pending
    const st = store.get(null)
    expect(st.pendingSlash).toBeFalsy()
    expect(st.compacting).toBe(false)
    expect(st.streaming).toBe(false)
    expect(st.messages.map((m) => m.message_id)).toEqual([noteId])
    expect(st.messages[0].text).toContain('4')
  })

  it('does not add a duplicate local note when retrying a completed compact with the same client_command_id', async () => {
    const client = new FakeClient()
    const cmid = 'cm_compact_retry_01'
    const noteId = 'msg_compact_done_1'
    const noteText = '已把 4 条较早的消息整理成摘要'
    const history: any[] = [{ message_id: noteId, role: 'assistant', text: noteText, presentations: [], created_at: Date.now() }]
    let streamCalls = 0
    client.handler = async (method) => {
      if (method === 'chat.history') return { messages: history }
      streamCalls += 1
      if (streamCalls === 1) {
        return { message_id: null, session_id: 'main', command_id: cmid, status: 'running', text: '正在整理较早的对话…' }
      }
      return { message_id: null, session_id: 'main', command_id: cmid, status: 'done', text: noteText, note_message_id: noteId }
    }
    const store = makeStore(client)
    await store.send(null, '/compact', false, undefined, undefined, undefined, undefined, 'chat.stream', cmid)
    client.emit('delta.message_done', {
      session_id: 'main', message_id: noteId, status: 'complete', text: noteText,
      meta: { slash_note: true, slash_command_id: cmid }, slash_note: true, command_id: cmid,
    })
    await store.send(null, '/compact', false, undefined, undefined, undefined, undefined, 'chat.stream', cmid)
    const st = store.get(null)
    expect(st.messages.filter((m) => m.message_id.startsWith('local_note_'))).toEqual([])
    expect(st.messages.filter((m) => m.role === 'assistant').map((m) => m.message_id)).toEqual([noteId])
    expect(st.pendingSlash).toBeFalsy()
    expect(st.compacting).toBe(false)
    expect(st.streaming).toBe(false)
  })

  it('waits for the durable slash_note when a running ack omits text', async () => {
    const client = new FakeClient()
    const cmid = 'cm_compact_notext_01'
    const noteId = 'msg_compact_notext_1'
    const noteText = '已把 3 条较早的消息整理成摘要'
    const history: any[] = []
    client.handler = async (method) => {
      if (method === 'chat.history') return { messages: history }
      return { message_id: null, session_id: 'main', command_id: cmid, status: 'running' }
    }
    const store = makeStore(client)
    await store.send(null, '/compact', false, undefined, undefined, undefined, undefined, 'chat.stream', cmid)
    let st = store.get(null)
    expect(st.messages).toEqual([])
    expect(st.pendingSlash?.id).toBe(cmid)
    expect(st.compacting).toBe(true)
    expect(st.streaming).toBe(true)
    history.push({ message_id: noteId, role: 'assistant', text: noteText, presentations: [], created_at: Date.now() })
    client.emit('delta.message_start', {
      session_id: 'main', message_id: noteId, role: 'assistant',
      meta: { slash_note: true, slash_command_id: cmid }, slash_note: true, command_id: cmid,
    })
    client.emit('delta.message_done', {
      session_id: 'main', message_id: noteId, status: 'complete', text: noteText,
      meta: { slash_note: true, slash_command_id: cmid }, slash_note: true, command_id: cmid,
    })
    st = store.get(null)
    expect(st.messages.filter((m) => m.message_id.startsWith('local_note_'))).toEqual([])
    expect(st.messages.map((m) => m.message_id)).toEqual([noteId])
    expect(st.pendingSlash).toBeFalsy()
    expect(st.compacting).toBe(false)
    expect(st.streaming).toBe(false)
  })

  it('detects orchestration presence from hello client_config for the mixed-version guard', () => {
    expect(clientConfigSupportsOrchestration({ values: { orchestration: { unlimited: false } }, rev: 'x' })).toBe(true)
    expect(clientConfigSupportsOrchestration({ values: { edition: { unrestricted: true } }, rev: 'x' })).toBe(false)
    expect(clientConfigSupportsOrchestration({})).toBe(false)
    expect(clientConfigSupportsOrchestration(undefined)).toBe(false)
  })
})
