// 统一卡片外壳测试夹具：各类卡并排，看恒可见的「…」位置与点开的菜单（假 client，不连 Core）。
// 怎么用：web/ 下 npx vite --port 5199，开 http://127.0.0.1:5199/test/card-frame-preview.html
import '../src/styles.css'
import { createRoot } from 'react-dom/client'
import { CoreCtx } from '../src/lib/core'
import type { CoreClient } from '../src/lib/client'
import { ApprovalFrame, CardShell } from '../src/components/CardShells'
import { PresentationCard } from '../src/components/Cards'
import { ApprovalCard } from '../src/components/ApprovalCard'
import { DiscoveryRow } from '../src/components/DiscoveryWindow'
import { fromCard } from '../src/lib/discovery'
import { Toasts } from '../src/components/ui'

const calls: string[] = []
const core = { request: async (m: string, p: unknown) => { calls.push(m + ' ' + JSON.stringify(p)); console.log('CALL', m, JSON.stringify(p)); return {} }, on: () => () => {}, onState: () => () => {}, info: { state: 'connected' }, session: { node_id: 'n' } } as unknown as CoreClient
const DEL = (m: string, params: object) => ({ id: 'delete', label: '删除', danger: true, confirm: { title: '删除这张卡片？', body: '只从聊天里删掉这张卡。' }, call: { method: m, params } })
const MUTE = { id: 'mute', label: '不再提醒这类', call: { method: 'proactive.mute', params: { message_id: 'm1' } } }
const item = { item_id: 'pci_1', exit: 'one_step', seen: '你在看耳机', did: '帮你比了价，A 店便宜 ¥30', button: { label: '去看看', action: 'confirm' }, dismiss: { label: '不用管' }, status: 'new', created_at: 1 }
const acts: any = { role: 'assistant', time: Date.now(), reaction: null, canReact: true, canReply: true, canCopy: false, onReact: () => {}, onReply: () => {}, onCopy: async () => true }
const P: any[] = [
  { presentation_id: 'p1', kind: 'proactive_card', data: { items: [item] }, state: {}, menu: [MUTE, DEL('messages.delete', { message_id: 'm1', presentation_id: 'p1' })] },
  { presentation_id: 'p2', kind: 'option', data: { prompt: '要哪种？', options: [{ text: '甲', option_id: 'o1' }, { text: '乙', option_id: 'o2' }] }, state: {}, menu: [] },
  { presentation_id: 'p3', kind: 'idea', data: { idea_id: 'i1', title: '做个周报', summary: '每周一汇总' }, state: {}, menu: [DEL('messages.delete', { message_id: 'm1', presentation_id: 'p3' })] },
]
const apr = (status: string, menu: unknown[]): any => ({ approval_id: 'apr_' + status, kind: 'payment', status, session_id: 'main', created_at: 1, menu,
  card: { kind: 'payment', channel: 'app', merchant: '外卖', amount_minor: 1650, currency: 'CNY', items: ['桶装水 18.9L × 1'], fields: [], summary: '在「外卖」里点「提交订单」付 ¥16.50' } })
const pending = apr('pending', []), done = apr('approved', [DEL('approvals.delete', { approval_id: 'apr_approved' })])

createRoot(document.getElementById('root')!).render(
  <CoreCtx.Provider value={core}>
    <div className="msg assistant" style={{ maxWidth: 560, margin: '20px auto', display: 'flex', flexDirection: 'column', gap: 16 }}>
      {P.map((p) => <div key={p.presentation_id} className="card-slot"><CardShell p={p} acts={acts} menu={p.menu} rail onQuote={() => {}}><PresentationCard p={p} busy={false} onOption={async () => {}} onList={async () => {}} /></CardShell></div>)}
      <ApprovalFrame a={pending}><ApprovalCard a={pending} onDecide={async () => {}} /></ApprovalFrame>
      <ApprovalFrame a={done}><ApprovalCard a={done} onDecide={async () => {}} /></ApprovalFrame>
      <ul className="dw-list" style={{ listStyle: 'none', padding: 0 }}><li><DiscoveryRow r={fromCard({ ...item, menu: [{ id: 'mute', label: '不再提醒这类', call: { method: 'proactive.card.act', params: { item_id: 'pci_1', action: 'mute' } } }, DEL('proactive.card.act', { item_id: 'pci_1', action: 'no' })] } as any)!} onChanged={() => {}} /></li></ul>
    </div>
    <Toasts />
  </CoreCtx.Provider>,
)
