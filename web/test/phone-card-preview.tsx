// 手机任务卡排版测试夹具（假 client，不连 Core）：步骤很长 / 很多 / 没有画面 / 横屏画面 / 长问题 / 长结果 / 每 3 秒多走一步，
// 放在和聊天页一样的 .chat.main-chat > .thread 里（.thread 带 mask-image，放大层不挂到 body 会被裁）。
// 怎么用：web/ 下 npx vite --port 5199，开 http://127.0.0.1:5199/test/phone-card-preview.html（?only=<run_id> 只看一张）
import '../src/styles.css'
import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { CoreCtx } from '../src/lib/core'
import type { CoreClient } from '../src/lib/client'
import { PhoneCard, type PhoneCardActions } from '../src/components/PhoneCard'
import { Toasts } from '../src/components/ui'
import type { PhoneCardData, PhoneStep } from '../src/lib/phoneCard'
import type { Presentation } from '../src/lib/types'

const T0 = Date.now()
const LONG = [
  '打开美团，首页顶部是搜索框，下面是外卖、超市便利、买菜这些入口，先点搜索框准备找上次那家水站，看看它今天还在不在营业',
  '搜索结果里第一家就是「示例饮用水店（示例小区店）」，评分 4.8，起送 20 元，配送费 3 元，点进去看商品列表有没有 18.9L 桶装水',
  '商品页地址 https://waimai.example.com/shop/1234567890/item/abcdefghijklmnopqrstuvwxyz0123456789?from=reorder&spm=a.b.c.d 打不开，改从订单页进',
  '进了「我的订单」，上次那单是 11 月 20 日的 18.9L × 2，点「再来一单」',
  '购物车里已经有 2 桶，合计 33 元，另加配送费 3 元，收货地址是示例小区 3 号楼',
  '把数量从 2 改成 1，合计变成 16.5 元',
  '点了「去结算」，到了确认订单页，核对地址、电话和送达时间',
  '送达时间默认是「尽快送达」，改成明天上午 9 点到 11 点',
  '等你批准后提交订单',
]
const step = (texts: string[], t0 = T0 - 60_000): PhoneStep[] => texts.map((text, i) => ({ n: i + 1, text, ts_ms: t0 + i * 1000 }))
const base = (id: string, over: Partial<PhoneCardData>): PhoneCardData => ({
  run_id: id, title: '美团 · 复购桶装水', app: '美团', state: 'working', task_state: 'running', ended: false, elapsed_ms: 95_000, shows_screen: true,
  outcome_kind: null, steps_total: over.steps?.length ?? 0, started_ms: T0 - 95_000, steps: [], ...over,
})
const steered: PhoneStep[] = [...step(LONG.slice(0, 5)), { n: 5, text: '只要一桶就行，别买两桶', ts_ms: T0 - 50_000, kind: 'steer', as: 'steer', state: 'delivered' }, ...step(LONG.slice(5), T0 - 40_000).map((s) => ({ ...s, n: s.n + 5 }))]

const cards: [string, PhoneCardData][] = [
  ['进行中 · 每 3 秒多走一步（展开后看自动滚到最新、往上翻不被拽回）', base('prun_live', { steps: step(LONG.slice(0, 2)), frame_ts: T0 })],
  ['进行中 · 9 步，句子很长，有网址，有一句聊天里送进来的话', base('prun_long', { steps: steered, frame_ts: T0 })],
  ['进行中 · 只有 2 步但都很长（不到 3 步也要能展开看全）、没有画面', base('prun_noframe', { steps: step(LONG.slice(0, 2)), frame_note: '在手机屏幕上直接做，画面在手机上；看截图的步骤会显示在这里' })],
  ['进行中 · 横屏画面', base('prun_wide', { title: '视频 · 找上次看到一半的那集', app: '视频', steps: step(LONG.slice(0, 6)), frame_ts: T0, frame_w: 800, frame_h: 360 })],
  ['进行中 · 还没有步骤', base('prun_empty', { steps: [], frame_ts: T0 })],
  ['等你选 · 问题很长', base('prun_choose', { state: 'choose', task_state: 'awaiting_user', steps: step(LONG.slice(0, 4)), frame_ts: T0, option_card: 'pres_q',
    question: '这家店今天 18.9L 的桶装水有两种：一种是「示例山泉」16.5 元一桶，上次买的就是它；另一种是「示例纯净水」12 元一桶，正在做第二桶半价的活动，买两桶合计 18 元。另外还有一个押金选项，首次下单要付 30 元桶押金，上次已经付过了应该不用再付，但页面上默认又勾上了，我先帮你取消了。你要哪一种，要几桶？',
    options: ['示例山泉 1 桶', '示例纯净水 2 桶', '都不要'] })],
  ['要你来 · 原因很长', base('prun_hands', { state: 'hands_on', task_state: 'awaiting_user', steps: step(LONG.slice(0, 3)), frame_ts: T0, option_card: 'pres_h', card_options: ['好了', '不做了'], foreground: true,
    reason: '提交订单后跳到了支付页，要输入六位支付密码，这一步只能你自己在手机上做。输完以后页面会回到订单详情，那时候点「好了」我接着核对订单状态和预计送达时间，没扣款成功的话我会告诉你' })],
  ['已完成 · 结果很长、9 步', base('prun_done', { state: 'done', task_state: 'succeeded', ended: true, shows_screen: false, ended_ms: T0 - 5_000, steps: steered,
    line: '下好单了：示例饮用水店的 18.9L 示例山泉 1 桶，16.5 元加 3 元配送费，合计 19.5 元，已经用上次的支付方式付了。收货地址是示例小区 3 号楼，送达时间明天上午 9 点到 11 点。订单号 20261201000012345678，订单页写着「商家已接单」。押金这次没有再收。' })],
  ['没做成 · 2 步', base('prun_fail', { state: 'not_done', task_state: 'failed', outcome_kind: 'failed', ended: true, shows_screen: false, ended_ms: T0 - 5_000, steps: step(LONG.slice(0, 2)), line: '这家店今天休息，下不了单。' })],
  ['已停下 · 没有步骤', base('prun_stop', { state: 'not_done', task_state: 'cancelled', outcome_kind: 'stopped', ended: true, shows_screen: false, ended_ms: T0 - 5_000, steps: [] })],
]

const opts: Presentation[] = [
  { presentation_id: 'pres_q', kind: 'option', data: { prompt: '要哪一种？', options: [{ text: '示例山泉 1 桶' }, { text: '示例纯净水 2 桶' }, { text: '都不要' }], phone: { run_id: 'prun_choose' } }, state: {} } as any,
  { presentation_id: 'pres_h', kind: 'option', data: { prompt: '', options: [{ text: '好了' }, { text: '不做了' }], phone: { run_id: 'prun_hands' } }, state: {} } as any,
]
const act: PhoneCardActions = { approvals: [], findCard: (pid) => opts.find((p) => p.presentation_id === pid), cardsOf: () => [], onOption: async () => {}, onDecide: async () => {} }

/** 一张假的手机画面（竖 360×800 / 横 800×360），每取一次画上取的序号，看得出画面在更新 */
let shots = 0
function fakeFrame(wide: boolean): string {
  const [w, h] = wide ? [800, 360] : [360, 800]
  const cv = Object.assign(document.createElement('canvas'), { width: w, height: h })
  const g = cv.getContext('2d')!
  g.fillStyle = '#f4f5f7'; g.fillRect(0, 0, w, h)
  g.fillStyle = '#ffd100'; g.fillRect(0, 0, w, 96)
  g.fillStyle = '#111'; g.font = '600 28px sans-serif'; g.fillText(`示例饮用水店 #${++shots}`, 20, 60)
  for (let i = 0; i < 12; i++) { g.fillStyle = '#fff'; g.fillRect(16, 120 + i * 84, w - 32, 68); g.fillStyle = '#c9ccd1'; g.fillRect(28, 132 + i * 84, 44, 44); g.fillRect(88, 136 + i * 84, w * 0.5, 12); g.fillRect(88, 160 + i * 84, w * 0.3, 12) }
  return cv.toDataURL('image/jpeg', 0.7).split(',')[1]
}

const client = {
  info: { state: 'connected' as const }, session: { owner_id: 'fixture', node_id: 'fixture-node', base: 'http://localhost' },
  httpUrl(path: string) { return new URL(path, location.origin).href },
  onState(fn: (info: any) => void) { fn({ state: 'connected' }); return () => {} },
  on() { return () => {} },
  async request(method: string, params: { run_id?: string } = {}) {
    if (method === 'phone.tasks.frame') return { frame_ts: Date.now(), jpeg_b64: fakeFrame(params.run_id === 'prun_wide') }
    return {}
  },
} as unknown as CoreClient

/** 每 3 秒多走一步、换一帧画面 */
function Live({ data }: { data: PhoneCardData }) {
  const [d, setD] = useState(data)
  useEffect(() => {
    const id = setInterval(() => setD((x) => {
      const n = x.steps.length + 1
      return { ...x, steps: [...x.steps, { n, text: `第 ${n} 步：${LONG[n % LONG.length]}`, ts_ms: Date.now() }], frame_ts: Date.now() }
    }), 3000)
    return () => clearInterval(id)
  }, [])
  return <PhoneCard data={d} act={act} />
}

function Gallery() {
  useEffect(() => {
    document.body.style.background = 'var(--bg-primary)'
    const dark = new URLSearchParams(location.search).get('dark')
    document.documentElement.classList.toggle('dark', dark === null ? matchMedia('(prefers-color-scheme: dark)').matches : dark === '1')
  }, [])
  const only = new URLSearchParams(location.search).get('only')
  return (
    <CoreCtx.Provider value={client}>
      <div className="chat main-chat" style={{ display: 'flex', flexDirection: 'column', height: '100vh', paddingTop: 44 }}>
        <div className="thread">
          <div className="thread-inner" style={{ paddingBottom: 40 }}>
            {cards.filter(([, d]) => !only || d.run_id === only).map(([label, d]) => (
              <div key={d.run_id}>
                <div className="ts-row">{label}</div>
                <div className="msg assistant first"><div className="card-slot phone-slot">{d.run_id === 'prun_live' ? <Live data={d} /> : <PhoneCard data={d} act={act} />}</div></div>
              </div>
            ))}
          </div>
        </div>
      </div>
      <Toasts />
    </CoreCtx.Provider>
  )
}

createRoot(document.getElementById('root')!).render(<Gallery />)
