// 聊天里 Familiar 自己发起的消息顶上的标签（components/MsgLabel.tsx）测试夹具：假 client，不连 Core；标签数据照 Core msg_label.py 的输出写。
//   默认：目标推进的话（带整条链 / 等你定 / 做完了 / 已删除）、主动卡（单项、早先合并的旧卡不标）、定时任务（挂在目标下面）/ 跟进 / 提醒的结果、主动消息、长标题、很长的链；#en：英文实例
// 怎么用：web/ 下 npx vite --port 5199，开 http://127.0.0.1:5199/test/labels-preview.html；截图见 test/labels-shots.mjs
import '../src/styles.css'
import { useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { CoreCtx } from '../src/lib/core'
import type { CoreClient } from '../src/lib/client'
import { LabelCtx, MsgLabel } from '../src/components/MsgLabel'
import { ProactiveCard } from '../src/components/ProactiveCard'
import { discoveryMessage } from '../src/lib/discovery'
import { Toasts } from '../src/components/ui'
import type { MsgLabel as Label, Presentation } from '../src/lib/types'

const T0 = Date.now()
const item = (id: string, over: Record<string, unknown>) => ({
  item_id: id, exit: 'one_step', seen: '', did: '', button: { label: '就这么办', action: 'confirm' }, dismiss: { label: '不要' }, status: 'new', created_at: T0 - 600_000, ...over,
})
const pres = (id: string, data: unknown): Presentation => ({ presentation_id: id, kind: 'proactive_card', data, state: {} } as any)
type Row = { note: string; label?: Label; text?: string; card?: Presentation }

const zh: Row[] = [
  { note: '目标推进的话 · 从别的 AI 工具发现的目标 · 带整条链', text: '这轮没能动手：你的电脑此刻没连上，我读不到那份代码，也跑不了测试。今天在你 Mac 上核实过的记录说修复已经合进主分支了，所以这件事很可能不用再修。你打开电脑上的 Familiar 后我再去核对一遍；如果你就想把它了结，跟我说一声。',
    label: { kind: 'goal', cat: '目标', chain: [{ node_id: 'n1', name: 'Familiar 开发' }, { node_id: 'n2', name: '发版流程' }], title: '把 520 号改动的冲突修完', status: '进行中', tone: 'accent', from: '来自：跟上你在做的事 · Claude Code · 11-12 01:53', open: { type: 'goal', id: 'g1' }, text: '目标 · Familiar 开发 › 把 520 号改动的冲突修完 · 进行中' } },
  { note: '目标推进的话 · 停下等他定', text: '快递员问放门口还是丰巢，你定一下，我照你说的回他。',
    label: { kind: 'goal', cat: '目标', title: '盯猫抓板的快递到签收', status: '等你定', tone: 'warn', open: { type: 'goal', id: 'g2' }, text: '目标 · 盯猫抓板的快递到签收 · 等你定' } },
  { note: '目标推进的话 · 做完了', text: '猫抓板到了，今天 14:02 签收，放在丰巢。',
    label: { kind: 'goal', cat: '目标', chain: [{ node_id: 'n3', name: '家里的事' }], title: '盯猫抓板的快递到签收', status: '做完了', tone: 'ok', open: { type: 'goal', id: 'g2' }, text: '目标 · 家里的事 › 盯猫抓板的快递到签收 · 做完了' } },
  { note: '主动卡 · 单项（卡内显示主题、来源和状态）',
    label: { kind: 'proactive', cat: '主动发现', title: '耳机退货', status: '等你定', tone: 'warn', from: '来自：短信 · 手机短信 · 11-12 09:30', open: { type: 'discovery' }, text: '主动发现 · 耳机退货 · 等你定' },
    card: pres('p1', { items: [item('i1', { topic: '耳机退货', seen: '短信说耳机已发货，但你昨天说过想退', did: '填好了退货单，点一下就提交', why: '来自：短信 · 手机短信 · 11-12 09:30' })] }) },
  { note: '早先合并的旧卡（不标；每项的来路留在卡里）',
    card: pres('p2', { items: [
      item('i2', { exit: 'done', topic: '周报初稿', seen: '你说周五前要交周报', did: '按本周的会议记录写好了初稿', why: '来自：聊天 · 主聊天 · 昨天 21:40', button: { label: '打开', action: 'open' } }),
      item('i3', { exit: 'done', topic: '域名续费', seen: '域名下周三到期', did: '把续费页面找出来了', why: '来自：邮件 · 注册商通知 · 今天 08:12', button: { label: '打开', action: 'open' } }),
    ] }) },
  { note: '定时任务的结果 · 挂在一个目标下面', text: '今天美元兑人民币 7.12，比昨天低 0.3%。',
    label: { kind: 'task', cat: '定时任务', chain: [{ node_id: 'n4', name: '明年去日本' }, { goal_id: 'g5', name: '攒够机票钱' }], title: '每天看一眼汇率', open: { type: 'task', id: 'j1', run_id: 'r1' }, text: '定时任务 · 明年去日本 › 每天看一眼汇率' } },
  { note: '跟进的结果（Familiar 自己建的）', text: '你那副耳机到驿站了，取件码 6-2-1。',
    label: { kind: 'follow', cat: '跟进', title: '跟进耳机快递', status: '进行中', tone: 'accent', from: '来自：短信 · 手机短信 · 11-12 09:30', open: { type: 'task', id: 'j2', run_id: 'r2' }, text: '跟进 · 跟进耳机快递 · 进行中' } },
  { note: '答应的事到点提醒', text: '该给房东回电话了。',
    label: { kind: 'reminder', cat: '提醒', title: '明早九点给房东回电话', open: { type: 'task', id: 'j3', run_id: 'r3' }, text: '提醒' } },
  { note: '主动消息', text: '你上周说想带爸妈去体检，这周六上午那家医院还有号。',
    label: { kind: 'proactive', cat: '主动消息', title: '你提过的事', text: '主动消息 · 你提过的事' } },
  { note: '目标删了（不能点）', text: '报销单贴了一半，缺两张发票。',
    label: { kind: 'goal', cat: '目标', status: '已删除', tone: '', text: '目标 · 已删除' } },
  { note: '标题很长', text: '第三章的图表都换成新数据了。',
    label: { kind: 'goal', cat: '目标', title: '把去年写的那份年度总结按今年的新模板重新排一遍并且把所有图表换成最新数据再导出一份 PDF', status: '卡住了', tone: 'warn', from: '来自：跟上你在做的事 · Cursor · 11-10 22:15', open: { type: 'goal', id: 'g3' }, text: '' } },
  { note: '链很长', text: '导出的乱码找到原因了，是表头的编码没跟着改，我改完跑了一遍，文件打开正常。',
    label: { kind: 'goal', cat: '目标', chain: [{ node_id: 'm1', name: '给家里做的记账小应用' }, { node_id: 'm2', name: '每月对账和报表' }, { node_id: 'm3', name: '导出给会计看的表格' }, { node_id: 'm4', name: '手机上的导出入口' }],
      title: '修掉导出文件在别人电脑上打开是乱码的问题', status: '等你定', tone: 'warn', from: '来自：跟上你在做的事 · Claude Code · 11-12 01:53', open: { type: 'goal', id: 'g6' }, text: '' } },
]
const en: Row[] = [
  { note: 'Goal message · picked up from another tool', text: 'I could not touch this today: your computer is offline, so I cannot read that code or run the tests. I will check again once Familiar is open on your Mac.',
    label: { kind: 'goal', cat: 'Goal', chain: [{ node_id: 'n1', name: 'Building Familiar' }, { node_id: 'n2', name: 'Release pipeline' }], title: 'Finish the merge conflicts in change 520', status: 'In progress', tone: 'accent', from: 'From: Keep up with what you are working on · Claude Code · 11-12 01:53', open: { type: 'goal', id: 'g1' }, text: '' } },
  { note: 'Goal message · waiting for you', text: 'The courier asks whether to leave it at the door or in the locker. Tell me which and I will reply.',
    label: { kind: 'goal', cat: 'Goal', title: 'Track the cat scratcher until delivered', status: 'Your call', tone: 'warn', open: { type: 'goal', id: 'g2' }, text: '' } },
  { note: 'Proactive card · single item',
    label: { kind: 'proactive', cat: 'Found for you', title: 'Headphone return', status: 'Your call', tone: 'warn', from: 'From: SMS · Phone messages · 11-12 09:30', open: { type: 'discovery' }, text: '' },
    card: pres('p9', { items: [item('i9', { topic: 'Headphone return', seen: 'A text says the headphones shipped, but you said you wanted to return them', did: 'Return form filled in, one tap to submit', why: 'From: SMS · Phone messages · 11-12 09:30', button: { label: 'Do it', action: 'confirm' }, dismiss: { label: 'No' } })] }) },
  { note: 'Scheduled task result', text: 'USD/CNY is 7.12 today, 0.3% lower than yesterday.',
    label: { kind: 'task', cat: 'Scheduled task', chain: [{ node_id: 'n4', name: 'Japan trip next year' }, { goal_id: 'g5', name: 'Save up for the flights' }], title: 'Check the exchange rate daily', open: { type: 'task', id: 'j1' }, text: '' } },
  { note: 'Follow-up result', text: 'Your headphones are at the pickup point, code 6-2-1.',
    label: { kind: 'follow', cat: 'Follow-up', title: 'Follow the headphone delivery', status: 'In progress', tone: 'accent', from: 'From: SMS · Phone messages · 11-12 09:30', open: { type: 'task', id: 'j2' }, text: '' } },
  { note: 'Reminder', text: 'Time to call the landlord back.',
    label: { kind: 'reminder', cat: 'Reminder', title: 'Call the landlord back at 9', open: { type: 'task', id: 'j3' }, text: '' } },
]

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
    document.documentElement.classList.toggle('dark', matchMedia('(prefers-color-scheme: dark)').matches)
  }, [])
  const only = new URLSearchParams(location.search).get('only') // 只看第几条（从 0 数），截单张用
  const rows = (location.hash === '#en' ? en : zh).filter((_, i) => only == null || String(i) === only)
  return (
    <CoreCtx.Provider value={client}>
      <div className="thread" style={{ height: 'auto', overflow: 'visible' }}>
        <div className="thread-inner" style={{ paddingBottom: 40 }}>
          {rows.map((r, i) => {
            const { label, cardLabel } = discoveryMessage(r.card ? [r.card] : [], r.label, false)
            return (
              <div key={i}>
                <div className="ts-row">{r.note}</div>
                <div className="msg assistant first">
                  {label && <MsgLabel label={label} />}
                  {r.text && <div className="bubble">{r.text}</div>}
                  {r.card && <div className="card-slot"><LabelCtx.Provider value={cardLabel}><ProactiveCard p={r.card} /></LabelCtx.Provider></div>}
                </div>
              </div>
            )
          })}
        </div>
      </div>
      <Toasts />
    </CoreCtx.Provider>
  )
}

createRoot(document.getElementById('root')!).render(<Gallery />)
