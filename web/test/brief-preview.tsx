// 干什么：任务理解条的界面夹具（docs/design/intent.md）：真实 App 外壳 + 假 Core，截图看对齐、截断、展开、改一下。
// 怎么跑（web/ 下）：npx vite，打开 /test/brief-preview.html；?long=1 看长目的，?multi=1 看并发与停止。
// 需要：web/node_modules；不连真实 Core。
import '../src/styles.css'
import { createRoot } from 'react-dom/client'
import { App as ProductionApp } from '../src/App'
import type { CoreClient } from '../src/lib/client'
import type { Brief } from '../src/lib/brief'
import { Toasts } from '../src/components/ui'

const q = new URLSearchParams(location.search)
const now = () => Date.now()
const listeners = new Set<(e: unknown) => void>()
const emit = (event: string, payload: Record<string, unknown>) => listeners.forEach((fn) => fn({ type: 'event', event, payload, seq: now(), ts_ms: now() }))
const feed: Brief = {
  input_message_id: 'm1',
  kind: 'dev',
  goal: q.get('long') ? '给个人博客加 RSS 和 Atom 订阅，首页和每篇文章底部都放订阅入口，旧的 /feed 链接继续能用，并且把生成逻辑接到现有的构建流程里' : '给个人博客加 RSS 订阅',
  deliverables: ['/rss.xml，构建时生成', '首页底部加订阅链接'],
  acceptance: ['用 NetNewsWire 能订阅并看到最近的文章', '现有构建命令不报错'],
  constraints: ['不加新的依赖'],
  assumptions: [{ item: '条目数', default: '最近 20 篇' }, { item: '格式', default: 'RSS 2.0' }],
  question: null, revision: 1, updated_at: now(), by: 'familiar',
}
const briefs = [feed]
const items = [
  { kind: 'subagent', key: 'docs', title: '核对文章发布日期', state: 'queued', view: { session_id: 'side' } },
  { kind: 'command', key: 'build', title: 'npm run build', state: 'running', started_at: now() - 125000, view: { proc_id: 'build' } },
]
const messages = [
  { message_id: 'm1', role: 'user', text: '博客加个rss吧', presentations: [], created_at: now() - 60_000 },
  { message_id: 'm2', role: 'assistant', text: '好，我先看一下博客现在的构建脚本，然后生成 `/rss.xml`。', presentations: [], created_at: now() - 55_000 },
]
if (q.has('multi')) {
  messages.push({ message_id: 'm3', role: 'user', text: '再整理一份本周文章目录', presentations: [], created_at: now() - 25000 })
  briefs.push({ ...feed, input_message_id: 'm3', goal: '整理本周文章目录', deliverables: ['按日期排列的文章目录'], acceptance: ['每篇文章都附原文链接'], constraints: [], assumptions: [] })
}
const client = {
  info: { state: 'connected' as const }, session: { owner_id: 'fixture-owner', node_id: 'fixture-node', base: 'http://localhost' },
  httpUrl(path: string) { return new URL(path, location.origin).href },
  onState(fn: (info: unknown) => void) { fn({ state: 'connected' }); return () => {} },
  on(fn: (e: unknown) => void) { listeners.add(fn); return () => listeners.delete(fn) },
  async request<T = unknown>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    let r: unknown = {}
    if (method === 'brief.get') r = { briefs: [...briefs] }
    else if (method === 'chat.delegated') r = { items: q.has('multi') ? [...items] : [] }
    else if (method === 'chat.delegated.view') r = { kind: params.kind, messages: [], output: '正在生成文章索引…' }
    else if (method === 'runs.stop') {
      const i = items.findIndex((x) => x.key === params.key && x.kind === params.kind)
      if (i < 0) throw new Error('任务不存在')
      if (params.kind === 'command') {
        items[i] = { ...items[i], state: 'stopping' }
        r = { status: 'stopping' }
      } else {
        items.splice(i, 1)
        r = { status: 'cancelled' }
      }
    }
    else if (method === 'brief.revise') {
      const i = briefs.findIndex((b) => b.input_message_id === params.input_message_id)
      if (i < 0) throw new Error('任务不存在')
      const [old] = briefs.splice(i, 1)
      const brief: Brief = { ...old, input_message_id: 'm' + (messages.length + 1), ...(params.goal ? { goal: String(params.goal) } : {}), ...(params.assumptions ? { assumptions: params.assumptions as Brief['assumptions'] } : {}), by: 'user', revision: old.revision + 1 }
      briefs.push(brief)
      const text = `按这个理解重新来：\n目的：${brief.goal}\n没说的按这个：${brief.assumptions.map((a) => `${a.item}：${a.default}`).join('；')}${params.note ? `\n补充：${params.note}` : ''}`
      messages.push({ message_id: 'm' + (messages.length + 1), role: 'user', text, presentations: [], created_at: now() })
      setTimeout(() => { emit('brief.updated', { session_id: 'main', briefs: [...briefs] }); emit('delta.turn_done', { session_id: 'main', turn_id: old.input_message_id, status: 'cancelled' }) }, 30)
      r = { message_id: messages.at(-1)!.message_id, session_id: 'main', user_text: text }
    }
    else if (method === 'chat.stream') {
      messages.push({ message_id: 'm' + (messages.length + 1), role: 'user', text: String(params.text ?? ''), presentations: [], created_at: now() })
      setTimeout(() => emit('delta.turn_done', { session_id: 'main', status: 'done' }), 30)
      r = { message_id: messages.at(-1)!.message_id, session_id: 'main' }
    }
    else if (method === 'chat.history') r = { messages: [...messages] }
    else if (method === 'sessions.list') r = { sessions: [{ session_id: 'main', title: '主聊天', kind: 'main', is_primary: true, updated_at: now() }] }
    else if (method === 'sessions.get') r = { session_id: 'main', title: '主聊天', kind: 'main', updated_at: now() }
    else if (method === 'identity.get') r = { name: 'Familiar', emoji: null }
    else if (method === 'models.list') r = { usable: true, sources: [] }
    else if (method === 'naming.get') r = { asked: true, defaults: { user: '', assistant: 'Familiar' }, suggestions: { user: [], assistant: [] } }
    else if (method === 'core.status') r = { features: {}, modules: {} }
    else if (method === 'bots.list') r = { bots: [] }
    else if (method === 'groups.list') r = { groups: [] }
    else if (method === 'approvals.list') r = { approvals: [] }
    else if (method === 'data.confirm.list') r = { requests: [] }
    else if (method === 'permissions.execution_mode.get') r = { execution_mode: 'workspace' }
    else if (method === 'browser_task.active') r = { tasks: [] }
    else if (method === 'soul.state') r = { slots: [] }
    else if (method === 'inspiration.list') r = { catalog_version: 'x', entries: [] }
    return r as T
  },
} as unknown as CoreClient

if (!location.hash) location.hash = '#/chat'
createRoot(document.getElementById('root')!).render(<><ProductionApp client={client} /><Toasts /></>)
