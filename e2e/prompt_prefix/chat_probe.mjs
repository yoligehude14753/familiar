#!/usr/bin/env node
// 干什么：同一个会话里按顺序发一组话，每轮打印一行 JSON：首字（第一段助手正文：stream.frame 或订阅快照）和整轮结束的毫秒数、回复正文。
//         配合 llm_tap.py（e2e/first_run/）看每个模型请求的 cached_tokens，用来比较改动前后前缀缓存命中和首字时间（docs/design/prompt-prefix.md）。
// 怎么跑：node chat_probe.mjs <免登录入口，如 http://127.0.0.1:18983> <每行一句话的文件> [--gap=秒，默认 2] [--side]（开一条旁聊发，不进主聊天）
// 需要：Node 22+（自带 fetch / WebSocket）；入口是局域网免登录的临时 Core。
import { readFileSync } from 'node:fs'

const base = (process.argv[2] || '').replace(/\/$/, '')
const file = process.argv[3]
if (!base || !file) { console.error('用法：node chat_probe.mjs <入口> <文件> [--gap=2] [--side]'); process.exit(2) }
const GAP = Number((process.argv.find((a) => a.startsWith('--gap=')) || '--gap=2').slice(6))
const SIDE = process.argv.includes('--side')
const texts = readFileSync(file, 'utf8').split('\n').map((x) => x.trim()).filter((x) => x && !x.startsWith('#'))
const nodeId = 'prompt-prefix-probe'
const s = await (await fetch(base + '/v1/auth/login', { method: 'POST', headers: { 'content-type': 'application/json' },
  body: JSON.stringify({ passphrase: '', node_id: nodeId, platform: 'web', display_name: '计时脚本' }) })).json()
const ws = new WebSocket(base.replace(/^http/, 'ws') + '/v1/ws')
let n = 0, t0 = 0, first = 0, done = null, sid = null
const pending = new Map()
const req = (method, params = {}) => new Promise((r) => { const id = 'p' + n++; pending.set(id, r); ws.send(JSON.stringify({ type: 'req', id, method, params })) })
// 聊天读者（同 web/src/lib/client.ts）：声明 stream v2；助手消息一开始就订阅（chat.stream.snapshot），正文按 stream.frame 的字节偏移拼，
// delta.message_done / message_patch 带 text 时以它为准（Core 入库前改过正文）
ws.onopen = () => ws.send(JSON.stringify({ type: 'hello', stream_modes: ['v2'], connection_role: 'reader', access_token: s.access_token, node_id: nodeId, platform: 'web', last_seq: 0 }))
const ready = new Promise((r) => { ws.addEventListener('message', (m) => { try { if (JSON.parse(m.data).type === 'hello_ok') r() } catch { /* ignore */ } }) })
let replyBytes = new Map() // message_id → 这条助手消息已拼好的正文（UTF-8 字节）
const putText = (messageId, start, bytes) => {
  const current = replyBytes.get(messageId) ?? Buffer.alloc(0)
  if (start > current.length || start + bytes.length <= current.length) return // 有缺口（丢帧）或已有：等快照 / 终态补
  replyBytes.set(messageId, Buffer.concat([current.subarray(0, start), bytes]))
}
const acceptSnapshot = (snap) => {
  const prefix = snap?.channels?.text?.text
  if (typeof prefix === 'string') putText(snap.message_id, 0, Buffer.from(prefix))
}
const markFirst = () => { if (!first && [...replyBytes.values()].some((b) => b.length)) first = Date.now() - t0 }
ws.addEventListener('message', (m) => {
  let f; try { f = JSON.parse(m.data) } catch { return }
  if (f.type === 'ping') return ws.send(JSON.stringify({ type: 'pong' }))
  if (f.type === 'res' && pending.has(f.id)) { pending.get(f.id)(f); pending.delete(f.id) }
  if (!t0) return
  if (f.type === 'event' && f.event === 'delta.message_start' && f.payload?.role !== 'user' && f.payload?.generation && (!sid || f.payload.session_id === sid)) {
    req('chat.stream.snapshot', { session_id: f.payload.session_id, message_id: f.payload.message_id, request_id: 'snap-' + f.payload.message_id })
      .then((res) => { if (res.ok) { acceptSnapshot(res.result); markFirst() } })
  }
  if (f.type === 'stream.frame' && f.channel === 'text' && (!sid || f.session_id === sid)) { putText(f.message_id, f.start, Buffer.from(f.text || '')); markFirst() }
  if (f.type === 'stream.snapshot' && (!sid || f.session_id === sid)) { acceptSnapshot(f); markFirst() }
  if (f.type !== 'event' || (sid && f.payload?.session_id && f.payload.session_id !== sid)) return
  if ((f.event === 'delta.message_done' || f.event === 'delta.message_patch') && typeof f.payload?.text === 'string') replyBytes.set(f.payload.message_id, Buffer.from(f.payload.text))
  if (f.event === 'delta.turn_done') done?.(f.payload)
})
await ready
for (const [i, text] of texts.entries()) {
  t0 = Date.now(); first = 0; replyBytes = new Map()
  const fin = new Promise((r) => { done = r })
  const res = await req('chat.stream', { text, ...(SIDE && !sid ? { side: true } : {}), ...(sid ? { session_id: sid } : {}) })
  sid = sid || res.result?.session_id || null
  const end = await Promise.race([fin, new Promise((r) => setTimeout(() => r({ status: 'timeout' }), 300000))])
  let reply = [...replyBytes.values()].map((b) => b.toString('utf8')).join('')
  if (!reply && sid) { // 订阅前这条消息就写完了（快照只回终态、不带正文）：同 web 端，以持久历史为准
    const hist = await req('chat.history', { session_id: sid, limit: 10 })
    const msgs = hist.result?.messages || []
    const userAt = msgs.findIndex((x) => x.message_id === res.result?.message_id)
    reply = msgs.slice(userAt + 1).filter((x) => x.role === 'assistant').map((x) => x.text || '').join('')
  }
  console.log(JSON.stringify({ i, at: new Date().toISOString(), text, first_ms: first, total_ms: Date.now() - t0, status: end.status, reply: reply.slice(0, 600) }))
  await new Promise((r) => setTimeout(r, GAP * 1000))
}
ws.close()
process.exit(0)
