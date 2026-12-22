import '../src/styles.css'
import { useState, useSyncExternalStore } from 'react'
import { App as ProductionApp } from '../src/App'
import { createRoot } from 'react-dom/client'
import { CoreCtx, useRoute } from '../src/lib/core'
import type { CoreClient } from '../src/lib/client'
import { Inspiration } from '../src/pages/Inspiration'
import { PublicInspiration } from '../src/pages/Inspiration'
import { Toasts, toast } from '../src/components/ui'
import { go } from '../src/lib/core'
import type { CatalogEntry, DetailResult, Fixture, InspirationRunData } from '../src/lib/inspiration'

const material = { id: 'slides', type: 'material' as const, required: true, description: '测试夹具：销售提案材料', setup: '仅用于界面试操作' }
const fixture = (id: string): Fixture => ({ id: 'fixture-test', version: 'fixture-1', prompt: '测试夹具提示：运行按钮只更新测试状态，不调用真实模型。', files: [{ path: `fixtures/${id}-sample.txt`, source: '本地测试夹具', license: '仅测试', public: false }], expected: ['测试预期结果'], acceptance: '测试夹具状态检查', restrictions: ['测试限定：无真实外发或执行'] })
const entries: CatalogEntry[] = [
  { id: 'b-318', version: 'fixture-1', name: '销售提案设计师', summary: '测试夹具：检查销售材料要求和添加状态。', market_category: '生产力', tags: ['测试夹具'], icon: 'presentation', prerequisites: [material], actions: { add: true, run_demo: true, show_demo: false }, adoption: null },
  { id: 'scope-smzdm', version: 'fixture-1', name: '值得买比价助手', summary: '测试夹具：检查 SKU 和地区要求。', market_category: '生活健康', tags: ['测试夹具'], icon: 'price', prerequisites: [{ id: 'sku', type: 'material', required: true, description: '测试夹具：商品链接和准确 SKU' }, { id: 'store', type: 'connection', required: true, description: '测试夹具：购物账号连接' }], actions: { add: true, run_demo: true, show_demo: false }, adoption: { catalog_id: 'scope-smzdm', version: 'fixture-1', enabled: false, added_at: 0, skill_ref: 'fixture_only', package_status: 'fixture' } },
  { id: 'scope-rea', version: 'fixture-1', name: 'REA逆向分析师', summary: '测试夹具：检查代码和分析环境要求。', market_category: '知识工作', tags: ['测试夹具'], icon: 'code', prerequisites: [{ id: 'target', type: 'material', required: true, description: '测试夹具：目标代码或二进制' }, { id: 'engine', type: 'runtime', required: true, description: '测试夹具：分析环境' }], actions: { add: true, run_demo: false, show_demo: false }, adoption: null },
]
let preparationReady = true
const runs = new Map<string, InspirationRunData>()
const listeners = new Set<(event: any) => void>()
const adoption = (entry: CatalogEntry) => entry.adoption
const detail = (entry: CatalogEntry): DetailResult => ({ entry: { ...entry, adoption: adoption(entry) }, prerequisites: entry.prerequisites ?? [], fixture: entry.id === 'b-318' ? fixture(entry.id) : null, media: null, runs: [...runs.values()].filter(r => r.catalog_id === entry.id) })
const now = () => Date.now()
let lastChatRequest = ''
const requestSubscribers = new Set<() => void>()
const fixtureMessages: { message_id: string; role: string; text: string; presentations: []; created_at: number }[] = []
const emit = (event: string, payload: Record<string, unknown>) => listeners.forEach(fn => fn({ type: 'event', event, payload, seq: now(), ts_ms: now() }))
const client = {
  info: { state: 'connected' as const }, session: { owner_id: 'fixture-owner', node_id: 'fixture-node', base: 'http://localhost' },
  httpUrl(path: string) { return new URL(path, location.origin).href },
  onState(fn: (info: any) => void) { fn({ state: 'connected' }); return () => {} },
  on(fn: (event: any) => void) { listeners.add(fn); return () => listeners.delete(fn) },
  async request<T = any>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    const id = String(params.catalog_id ?? '')
    const entry = entries.find(row => row.id === id)
    let result: unknown
    if (method === 'chat.stream') {
      const messageId = `fixture-message-${fixtureMessages.length + 1}`
      const sessionId = String(params.session_id ?? 'main')
      lastChatRequest = JSON.stringify(params, null, 2)
      requestSubscribers.forEach(fn => fn())
      fixtureMessages.push({ message_id: messageId, role: 'user', text: String(params.text ?? ''), presentations: [], created_at: now() })
      window.setTimeout(() => {
        emit('delta.turn_done', { session_id: sessionId, status: 'done' })
        emit('agent.status', { session_id: sessionId, activity: 'idle', background: 0 })
      }, 20)
      result = { message_id: messageId, session_id: sessionId, title: '测试聊天（无真实执行）' }
    }
    else if (method === 'chat.history') result = { messages: [...fixtureMessages] }
    else if (method === 'sessions.list') result = { sessions: [{ session_id: 'main', title: '测试主聊天', kind: 'main', is_primary: true, updated_at: now() }] }
    else if (method === 'sessions.get') result = { session_id: String(params.session_id ?? 'main'), title: '测试聊天', kind: 'main', updated_at: now() }
    else if (method === 'identity.get') result = { name: 'Familiar 测试夹具', emoji: null }
    else if (method === 'core.status') result = { features: { diaries: false }, modules: {} }
    else if (method === 'bots.list') result = { bots: [] }
    else if (method === 'groups.list') result = { groups: [] }
    else if (method === 'approvals.list') result = { approvals: [] }
    else if (method === 'login_requests.list') result = { requests: [] }
    else if (method === 'browser_task.active') result = { tasks: [] }
    else if (method === 'soul.state') result = { slots: [] }
    else if (method === 'design.get' || method === 'soul.typing' || method === 'chat.mark_seen' || method === 'client.register_capabilities') result = {}
    else if (method === 'inspiration.list') result = { catalog_version: 'test-fixture', entries: entries.map(e => ({ ...e, adoption: adoption(e) })) }
    else if (method === 'inspiration.get' && entry) result = detail(entry)
    else if (method === 'inspiration.add' && entry) { entry.adoption ??= { catalog_id: id, version: entry.version, enabled: true, added_at: now(), skill_ref: 'fixture_only', package_status: 'fixture' }; result = entry.adoption }
    else if (method === 'inspiration.set_enabled' && entry?.adoption) { entry.adoption.enabled = params.enabled === true; result = entry.adoption }
    else if (method === 'inspiration.demo.prepare' && entry) {
      const ready = preparationReady && id === 'b-318'
      result = { catalog_id: id, fixture: entry.id === 'b-318' ? fixture(id) : null, readiness: { catalog_id: id, ready, blockers: ready ? [] : [{ id: 'fixture-only', type: 'material', code: 'material_required', message: '测试夹具：这是模拟前置状态，不代表真实连接或材料检查。', setup: '此控件不会访问外部服务' }], checks: [] }, requires_confirmation: false }
    }
    else if (method === 'inspiration.demo.run' && entry) {
      const previous = [...runs.values()].find(run => run.request_id === params.request_id)
      if (previous) return { run: previous, reused: true } as T
      const run: InspirationRunData = { run_id: `fixture-run-${now()}`, catalog_id: id, catalog_version: entry.version, fixture_version: 'fixture-1', request_id: String(params.request_id), session_id: 'fixture-session', status: 'running', blockers: [], outputs: [], error: null, created_at: now(), updated_at: now() }
      runs.set(run.run_id, run); result = { run, reused: false }
    }
    else if (method === 'inspiration.demo.get') { const run = runs.get(String(params.run_id)); if (!run) throw new Error('Unknown fixture run'); result = { run } }
    else if (method === 'chat.cancel') {
      for (const run of runs.values()) if (run.session_id === params.session_id) run.status = 'cancelled'
      result = {}
    }
    else throw new Error(`Unsupported fixture request: ${method}`)
    return result as T
  },
} as unknown as CoreClient

const originalFetch = window.fetch.bind(window)
window.fetch = (input, init) => {
  const url = input instanceof Request ? input.url : String(input)
  const pathname = new URL(url, location.href).pathname
  if (pathname.startsWith('/v1/inspiration/catalog/')) {
    const entry = entries.find(item => item.id === decodeURIComponent(pathname.split('/').pop() ?? ''))
    if (!entry) return Promise.resolve(new Response('{}', { status: 404 }))
    const { adoption: _adoption, ...publicEntry } = entry
    return Promise.resolve(new Response(JSON.stringify({ entry: publicEntry, prerequisites: entry.prerequisites ?? [], fixture: entry.id === 'b-318' ? fixture(entry.id) : null, media: null }), { headers: { 'content-type': 'application/json' } }))
  }
  if (pathname === '/v1/inspiration/catalog') {
    const publicEntries = entries.map(({ adoption: _adoption, ...entry }) => ({ ...entry, fixture: entry.id === 'b-318' ? fixture(entry.id) : null, media: null }))
    return Promise.resolve(new Response(JSON.stringify({ catalog_version: 'test-fixture', entries: publicEntries }), { status: 200, headers: { 'content-type': 'application/json' } }))
  }
  return originalFetch(input, init)
}

function App() {
  const route = useRoute()
  const [publicPage, setPublicPage] = useState(false)
  const [ready, setReady] = useState(preparationReady)
  const [, refresh] = useState(0)
  const setRunStatus = (status: InspirationRunData['status']) => {
    const run = [...runs.values()].at(-1)
    if (!run) return
    const updated = { ...run, status, outputs: status === 'succeeded' ? [{ artifact_id: 'fixture-artifact', title: '测试成果（非真实产物）', kind: 'text' }] : [], updated_at: now() }
    runs.set(run.run_id, updated)
    listeners.forEach(fn => fn({ type: 'event', event: 'inspiration.run_updated', payload: { run_id: run.run_id }, seq: 1, ts_ms: now() }))
    refresh(x => x + 1)
  }
  return <CoreCtx.Provider value={client}><Banner /><div className="row wrap" style={{ padding: 12 }}><label><input type="checkbox" checked={ready} onChange={event => { preparationReady = event.target.checked; setReady(preparationReady) }} />测试夹具：销售提案前置就绪</label><button className="btn" onClick={() => { go(publicPage ? 'inspiration' : 'inspiration-public'); setPublicPage(x => !x) }}>{publicPage ? '切换到登录后视图（夹具）' : '切换到公开视图（夹具）'}</button><button className="btn" onClick={() => setRunStatus('needs_user')}>测试状态：待用户介入</button><button className="btn" onClick={() => setRunStatus('failed')}>测试状态：失败</button><button className="btn" onClick={() => setRunStatus('succeeded')}>测试状态：成功</button><button className="btn" onClick={() => { go('inspiration'); setRunStatus('running') }}>清除路由</button></div>{route.page === 'chat' ? <><ChatRequest /><div style={{ height: '70vh', minHeight: 420 }}><ProductionApp client={client} /></div></> : publicPage ? <PublicInspiration onLogin={() => toast('此测试夹具不提供登录')} /> : <Inspiration />}<Toasts /></CoreCtx.Provider>
}
function ChatRequest() {
  const request = useSyncExternalStore(fn => { requestSubscribers.add(fn); return () => { requestSubscribers.delete(fn) } }, () => lastChatRequest)
  return <section style={{ padding: 12, maxHeight: 180, overflow: 'auto' }} aria-label="测试请求，不是真实Core"><strong>测试请求，不是真实Core</strong><pre data-testid="fixture-chat-request">{request || '尚未发送测试消息'}</pre></section>
}
function Banner() { return <div role="alert" style={{ padding: 12, textAlign: 'center', color: 'var(--text-warning)', background: 'var(--fill-warning)' }}>组件测试夹具 · 不是真实Core联调或运行证据</div> }
const root = (window as any).__pamInspirationPreviewRoot ??= createRoot(document.getElementById('root')!)
root.render(<App />)
