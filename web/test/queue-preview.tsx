// 干什么：排队列表的界面夹具（T-019，docs/design/chat-queue.md）：真实 App 外壳 + 假 Core，一轮一直在跑，输入框上方排着 3 条，可点立即发送 / 编辑 / 删除 / 拖动 / 移到新旁聊。
// 怎么跑（web/ 下）：npx vite --port 5179，打开 http://127.0.0.1:5179/test/queue-preview.html；?n=1 只排一条（不出标题）
// 需要：web/node_modules；不连真实 Core。
import '../src/styles.css'
import { createRoot } from 'react-dom/client'
import { App as ProductionApp } from '../src/App'
import type { CoreClient } from '../src/lib/client'
import { Toasts } from '../src/components/ui'

const q = new URLSearchParams(location.search)
const now = () => Date.now()
const listeners = new Set<(e: unknown) => void>()
const emit = (event: string, payload: Record<string, unknown>) => listeners.forEach((fn) => fn({ type: 'event', event, payload, seq: now(), ts_ms: now() }))
const img = { file_id: 'f1', name: '发票截图.png', mime: 'image/png', size: 1000, kind: 'image', url: '/favicon.svg' }
type Item = { message_id: string; text: string; attachments?: unknown[] }
let queue: Item[] = [
  { message_id: 'q1', text: '顺便把上周的发票也整理一下' },
  { message_id: 'q2', text: '对了，酒店要能免费取消的' },
  { message_id: 'q3', text: '', attachments: [img, { ...img, file_id: 'f2' }] },
].slice(0, Number(q.get('n') || 3))
const messages = [
  { message_id: 'm1', role: 'user', text: '帮我安排下周二去深圳出差', presentations: [], created_at: now() - 60_000 },
  { message_id: 'm2', role: 'assistant', text: '我先查了周二上午的航班，有三班比较合适：', presentations: [], created_at: now() - 55_000, streaming: true },
]
const pushQ = () => emit('chat.queue.updated', { session_id: 'main', items: queue })
const client = {
  info: { state: 'connected' as const }, session: { owner_id: 'fixture-owner', node_id: 'fixture-node', base: 'http://localhost' },
  httpUrl(path: string) { return new URL(path, location.origin).href },
  bulkUrl(path: string) { return new URL(path, location.origin).href },
  onState(fn: (info: unknown) => void) { fn({ state: 'connected' }); return () => {} },
  on(fn: (e: unknown) => void) { listeners.add(fn); return () => listeners.delete(fn) },
  async request<T = unknown>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    let r: unknown = {}
    const id = String(params.message_id ?? '')
    if (method === 'chat.stream') {
      const it = { message_id: 'q' + now(), text: String(params.text ?? '') }
      queue = [...queue, it]
      setTimeout(pushQ, 30)
      r = { message_id: it.message_id, session_id: 'main', queued: true }
    }
    else if (method === 'chat.queue.reorder') { const ids = params.message_ids as string[]; queue = ids.map((x) => queue.find((y) => y.message_id === x)!).filter(Boolean); pushQ() }
    else if (method === 'chat.queue.edit') {
      if (!('text' in params) && !('items' in params)) throw Object.assign(new Error('不支持暂停排队消息'), { code: 'bad_request' })
      if (!queue.some((x) => x.message_id === id)) throw Object.assign(new Error('原条已处理'), { code: 'not_found' })
      queue = queue.map((x) => (x.message_id !== id ? x : { ...x, text: String(params.text ?? '') }))
      pushQ()
    }
    else if (method === 'chat.queue.send_now') {
      const it = queue.find((x) => x.message_id === id)!
      queue = queue.filter((x) => x !== it)
      emit('delta.turn_done', { session_id: 'main', status: 'cancelled' })
      setTimeout(() => { emit('delta.message_start', { session_id: 'main', message_id: id, role: 'user', text: it.text, dequeued: true }); pushQ(); emit('agent.status', { session_id: 'main', activity: 'working', background: 0 }) }, 50)
    }
    else if (method === 'messages.delete') { queue = queue.filter((x) => x.message_id !== id); emit('message.deleted', { session_id: 'main', message_id: id }); pushQ() }
    else if (method === 'chat.queue.to_side') { queue = queue.filter((x) => x.message_id !== id); pushQ(); r = { session_id: 'side_x', message_id: id, from_session_id: 'main' } }
    else if (method === 'chat.history') r = { messages: [...messages], has_more: false, queue }
    else if (method === 'sessions.list') r = { sessions: [{ session_id: 'main', title: '主聊天', kind: 'main', is_primary: true, updated_at: now() }] }
    else if (method === 'sessions.get') r = { session_id: 'main', title: '主聊天', kind: 'main', updated_at: now() }
    else if (method === 'identity.get') r = { name: 'Familiar', emoji: null }
    else if (method === 'models.list') r = { usable: true, sources: [] }
    else if (method === 'naming.get') r = { asked: true, defaults: { user: '', assistant: 'Familiar' }, suggestions: { user: [], assistant: [] } }
    else if (method === 'core.status') r = { features: {}, modules: {} }
    else if (method === 'bots.list') r = { bots: [] }
    else if (method === 'groups.list') r = { groups: [] }
    else if (method === 'approvals.list') r = { approvals: [] }
    else if (method === 'login_requests.list' || method === 'data.confirm.list') r = { requests: [] }
    else if (method === 'browser_task.active') r = { tasks: [] }
    else if (method === 'soul.state') r = { slots: [] }
    else if (method === 'inspiration.list') r = { catalog_version: 'x', entries: [] }
    else if (!method.startsWith('chat.') && method !== 'messages.delete') throw Object.assign(new Error('unknown_method'), { code: 'unknown_method' })
    return r as T
  },
} as unknown as CoreClient

if (!location.hash) location.hash = '#/chat'
createRoot(document.getElementById('root')!).render(<><ProductionApp client={client} /><Toasts /></>)
setTimeout(() => emit('agent.status', { session_id: 'main', activity: 'working', background: 0 }), 400)
