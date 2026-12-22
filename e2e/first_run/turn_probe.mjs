#!/usr/bin/env node
// 干什么：直接走 WS 发一句话，打印这一轮每类事件第一次到达的时刻（毫秒），用来看「首字前的时间花在哪」。
// 怎么跑：node turn_probe.mjs <免登录入口，如 http://127.0.0.1:18561> [一句话] [--n=3] [--feed]（先拉首屏让第一期动态在后台开写，2 秒后再发，看后台生成拖慢首字多少）
//         [--wait=4]（连上后等几秒再发第一句，模拟用户看屏、打字；Core 在这段时间里预热前缀）
// 需要：Node 22+（自带 fetch / WebSocket）；入口是局域网免登录的临时 Core。
const base = (process.argv[2] || '').replace(/\/$/, '')
const text = process.argv.slice(3).find((a) => !a.startsWith('--')) || '你好，用一句话说说你能帮我做什么'
const N = Number((process.argv.find((a) => a.startsWith('--n=')) || '--n=1').slice(4))
const WAIT = Number((process.argv.find((a) => a.startsWith('--wait=')) || '--wait=0').slice(7))
if (!base) { console.error('用法：node turn_probe.mjs <入口> [一句话] [--n=次数]'); process.exit(2) }
const nodeId = 'first-run-probe'
const s = await (await fetch(base + '/v1/auth/login', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ passphrase: '', node_id: nodeId, platform: 'web', display_name: '计时脚本' }) })).json()
const ws = new WebSocket(base.replace(/^http/, 'ws') + '/v1/ws')
let n = 0, t0 = 0, seen = new Map(), done = null
const req = (method, params = {}) => ws.send(JSON.stringify({ type: 'req', id: 'p' + n++, method, params }))
// 聊天读者（同 web/src/lib/client.ts）：声明 stream v2，正文只经 stream.frame 推给订阅了这条消息的连接
ws.onopen = () => ws.send(JSON.stringify({ type: 'hello', stream_modes: ['v2'], connection_role: 'reader', access_token: s.access_token, node_id: nodeId, platform: 'web', last_seq: 0 }))
const ready = new Promise((r) => { ws.addEventListener('message', (m) => { try { if (JSON.parse(m.data).type === 'hello_ok') r() } catch { /* ignore */ } }) })
const subscribeStream = (p) => req('chat.stream.snapshot', { session_id: p.session_id, message_id: p.message_id, request_id: 'snap-' + p.message_id })
ws.addEventListener('message', (m) => {
  let f; try { f = JSON.parse(m.data) } catch { return }
  if (f.type === 'ping') return ws.send(JSON.stringify({ type: 'pong' }))
  // 助手流式消息一开始就订阅，首字以第一帧 stream.frame 计
  if (f.type === 'event' && f.event === 'delta.message_start' && f.payload?.role !== 'user' && f.payload?.generation) subscribeStream(f.payload)
  if (!t0) return
  if (f.type === 'res' && String(f.id).startsWith('p') && f.result?.type === 'stream.snapshot') return // 订阅回执不算 chat.stream 的 ack
  const key = f.type === 'event' ? f.event + (f.payload?.kind ? ':' + f.payload.kind : '') : f.type === 'res' ? 'ack' : f.type
  if (!seen.has(key)) seen.set(key, Date.now() - t0)
  if (f.type === 'event' && f.event === 'delta.turn_done') done?.()
})
await ready
if (process.argv.includes('--feed')) { req('home.first_screen', {}); await new Promise((r) => setTimeout(r, 2000)) }
if (WAIT > 0) await new Promise((r) => setTimeout(r, WAIT * 1000))
for (let i = 0; i < N; i++) {
  seen = new Map(); t0 = Date.now()
  const fin = new Promise((r) => { done = r })
  req('chat.stream', { text })
  await Promise.race([fin, new Promise((r) => setTimeout(r, 120000))])
  console.log(`第 ${i + 1} 遍：` + [...seen].map(([k, v]) => `${k} ${v}`).join('  '))
}
ws.close()
