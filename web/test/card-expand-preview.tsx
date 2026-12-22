// 处理过的卡「收起 / 点开看原文」测试夹具：假 client，不连 Core。各卡处理过的样子并排，截图见 test/card-expand-shots.mjs
//   默认：主动卡、旧主动产出卡；#phone：手机任务卡（发消息结束后、没做成、进行中）里答过的问题和批过的审批卡
// 怎么用：web/ 下 npx vite --port 5199，开 http://127.0.0.1:5199/test/card-expand-preview.html
import '../src/styles.css'
import { useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { CoreCtx } from '../src/lib/core'
import type { CoreClient } from '../src/lib/client'
import { ProactiveCard } from '../src/components/ProactiveCard'
import { PhoneCard, type PhoneCardActions } from '../src/components/PhoneCard'
import { Toasts } from '../src/components/ui'
import type { PhoneCardData } from '../src/lib/phoneCard'
import type { Approval, Presentation } from '../src/lib/types'

const T0 = Date.now()
const item = (id: string, over: Record<string, unknown>) => ({
  item_id: id, exit: 'one_step', seen: '', did: '', button: { label: '去解决', action: 'fix' }, dismiss: { label: '不要' }, status: 'acted', created_at: T0 - 600_000, ...over,
})
const pres = (id: string, kind: string, data: unknown): Presentation => ({ presentation_id: id, kind, data, state: {} } as any)

const cards: [string, Presentation][] = [
  ['主动卡 · 点了按钮、办成了', pres('p1', 'proactive_card', { items: [item('i1', {
    topic: '设备重连失败', seen: '客厅音箱从昨晚 23:10 起连不上，自动重连试了 3 次都失败', did: '要我现在重置它的网络并重新配对吗？',
    why: '来自：设备巡检 · 智能家居 · 今天 08:12', button: { label: '重新配对', action: 'confirm' }, progress: { state: 'done', label: '办成了' },
  })] })],
  ['主动卡 · 多项（点了 / 回了一句 / 过期）', pres('p2', 'proactive_card', { items: [
    item('i2', { exit: 'done', topic: '周报初稿', seen: '你说周五前要交周报', did: '按本周的提交和会议记录写好了初稿', why: '来自：目标 · 周报', button: { label: '打开', action: 'open' }, status: 'undone' }),
    item('i3', { topic: '桶装水', seen: '小周：家里水快喝完了', did: '要我在外卖上下单一桶吗？', why: '来自：消息 · 小周 · 昨天 21:40', button: { label: '好，帮我下单', action: 'confirm' }, dismiss: { label: '这周不买' }, status: 'declined', said: '这周先不买' }),
    item('i4', { exit: 'suggest', topic: '续费提醒', seen: '域名下周三到期', did: '建议今天续一年', why: '来自：邮件 · 注册商通知', button: { label: '就这么办', action: 'go' }, status: 'expired' }),
  ] })],
]

const step = (texts: string[]) => texts.map((text, i) => ({ n: i + 1, text, ts_ms: T0 - (texts.length - i) * 1000 }))
const phones: [string, PhoneCardData][] = [
  ['手机任务 · 发出去了（批过两次）', { run_id: 'prun_send', title: '飞书 · 给小周发重连说明', app: '飞书', state: 'done', started_ms: T0 - 700_000, ended_ms: T0 - 30_000, outcome: 'done',
    steps: step(['打开飞书，进了消息列表', '找到和小周的私信', '点了输入框', '把草稿粘进输入框', '你批准后点了「展开输入框」', '你批准后点了「发送」', '私信末尾出现刚发的那段']),
    line: '发出去了：那段说明已经在和小周的私信末尾。' }],
  ['手机任务 · 没做成（问过你一次）', { run_id: 'prun_fail', title: '打车 · 叫车去公司', app: '打车', state: 'not_done', started_ms: T0 - 120_000, ended_ms: T0 - 80_000, outcome: 'failed',
    steps: step(['打开打车，定位在家附近', '填了目的地，没找到收藏地址']), line: '没找到「公司」这个收藏地址，你告诉我具体地址我再叫。' }],
  ['手机任务 · 进行中（前面批过一次）', { run_id: 'prun_buy', title: '外卖 · 复购桶装水', app: '外卖', state: 'working', started_ms: T0 - 90_000,
    steps: step(['打开外卖，进了首页', '找到上次那单', '你批准后点了「提交订单」', '等商家接单']) }],
]
const sendCard = (id: string, label: string, body: string, at: number, status = 'approved'): Approval => ({
  approval_id: id, kind: 'send', status, session_id: 'main', created_at: at, decided_where: '在这台电脑上',
  card: { kind: 'send', channel: 'app', recipient_display: '飞书', intent: label, body, phone_run: 'prun_send' } as any,
} as any)
const approvals: Approval[] = [
  sendCard('apr_expand', '展开输入框', '（展开输入框，不发送）', T0 - 400_000),
  sendCard('apr_send', '发送', '设备移除后点「重新连接」会一直停在「正在重新连接…」，到不了确认码那一步。先在另一台已登录的设备上重新生成加入链接，再用新链接接上。', T0 - 200_000),
  { approval_id: 'apr_pay', kind: 'payment', status: 'approved', session_id: 'main', created_at: T0 - 60_000,
    card: { kind: 'payment', channel: 'app', merchant: '外卖', amount_minor: 1650, currency: 'CNY', items: ['桶装水 18.9L × 1　¥16.50'], phone_run: 'prun_buy',
      fields: [{ label: '店铺', value: '示例饮用水店' }, { label: '收货', value: '测试用户 示例小区 3 号楼' }] } as any } as any,
]
const phoneOpts: Presentation[] = [
  { presentation_id: 'pres_q', kind: 'option', data: { prompt: '收藏里没有「公司」，要用哪个地址？', options: [{ text: '用上次的地址' }, { text: '我来告诉你' }], phone: { run_id: 'prun_fail' } },
    state: { selectedText: '我来告诉你', selectedAt: T0 - 90_000 } } as any,
]
const phoneAct: PhoneCardActions = {
  approvals, findCard: (pid) => phoneOpts.find((p) => p.presentation_id === pid),
  cardsOf: (run) => phoneOpts.filter((p) => (p.data as any)?.phone?.run_id === run),
  onOption: async () => {}, onDecide: async () => {},
}

const client = {
  info: { state: 'connected' as const }, session: { owner_id: 'fixture', node_id: 'fixture-node', base: 'http://localhost' },
  httpUrl(path: string) { return new URL(path, location.origin).href },
  onState(fn: (info: any) => void) { fn({ state: 'connected' }); return () => {} },
  on() { return () => {} },
  async request() { return {} },
} as unknown as CoreClient

function Gallery() {
  useEffect(() => {
    document.body.style.background = 'var(--bg-primary)'
    const mq = matchMedia('(prefers-color-scheme: dark)')
    document.documentElement.classList.toggle('dark', mq.matches)
  }, [])
  return (
    <CoreCtx.Provider value={client}>
      <div className="thread" style={{ height: 'auto', overflow: 'visible' }}>
        <div className="thread-inner" style={{ paddingBottom: 40 }}>
          {location.hash === '#phone' ? phones.map(([label, d]) => (
            <div key={d.run_id}>
              <div className="ts-row">{label}</div>
              <div className="msg assistant first"><div className="card-slot phone-slot"><PhoneCard data={d} act={phoneAct} /></div></div>
            </div>
          )) : cards.map(([label, p]) => (
            <div key={p.presentation_id}>
              <div className="ts-row">{label}</div>
              <div className="msg assistant first"><div className="card-slot"><ProactiveCard p={p} /></div></div>
            </div>
          ))}
        </div>
      </div>
      <Toasts />
    </CoreCtx.Provider>
  )
}

createRoot(document.getElementById('root')!).render(<Gallery />)
