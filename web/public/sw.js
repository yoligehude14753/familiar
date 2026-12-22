// Familiar Service Worker：把同源的数据请求（附件、产物、安装包、浏览器截图、网页产物）转进页面已有的 Noise 加密连接（web/src/lib/tunnel.ts），
// 这样 Cloudflare / 中继只看到密文。页面没有 Noise 连接、1.5 s 内没应答、或请求不在名单里时，照常走网络（和没有 SW 时一样）。
// 不缓存任何东西；页面本身（index.html、js、css）也照常走网络。
const TUNNELED = /^\/v1\/(files|artifacts|uploads|sites|app|browser\/screenshot|browser\/vnc|browser\/novnc)\b/
const ACK_MS = 1500
let ready = new Set() // 报过「Noise 已连上」的页面 clientId

self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()))
self.addEventListener('message', (e) => {
  if (e.data?.type !== 'pam-tunnel-ready' || !e.source) return
  if (e.data.ready) ready.add(e.source.id); else ready.delete(e.source.id)
})

self.addEventListener('fetch', (e) => {
  const u = new URL(e.request.url)
  if (u.origin !== self.location.origin || !TUNNELED.test(u.pathname)) return
  // X-Pam-Bulk: 1 大文件直连（lib/bulkRoute.ts）：不进隧道，走网络；X-Pam-Bulk: conn 照常转给页面，页面按头走第二条加密连接（lib/bulkConn.ts）
  const bulk = e.request.headers.get('x-pam-bulk')
  if (bulk && bulk !== 'conn') return
  // 带请求体的（上传）：viaTunnel 会读走请求体，退回网络时原请求已不能再发（WebKit：Request input is disturbed or locked），先留一份
  const spare = e.request.method === 'GET' || e.request.method === 'HEAD' ? e.request : e.request.clone()
  e.respondWith(viaTunnel(e.request, u).catch(() => fetch(spare)))
})

async function pages() {
  const all = await self.clients.matchAll({ type: 'window' })
  const live = new Set(all.map((c) => c.id))
  ready = new Set([...ready].filter((id) => live.has(id)))
  // SW 被回收后 ready 丢了：先试报过的，再试其他顶层页面
  return [...all.filter((c) => ready.has(c.id)), ...all.filter((c) => !ready.has(c.id) && c.frameType === 'top-level')]
}

async function viaTunnel(req, u) {
  const body = req.method === 'GET' || req.method === 'HEAD' ? null : await req.arrayBuffer()
  const headers = [...req.headers.entries()].filter(([k]) => !/^(host|connection|content-length)$/i.test(k))
  for (const page of await pages()) {
    const r = await ask(page, { type: 'pam-tunnel-fetch', method: req.method, path: u.pathname + u.search, headers, body }, req.signal)
    if (r) return r
  }
  throw new Error('no tunnel')
}

/** 交给一个页面；它 1.5 s 内回 ack 就等它的回应（大文件上传要很久，不设上限），回 notunnel / 没回就返回 null */
function ask(page, msg, signal) {
  return new Promise((resolve, reject) => {
    const ch = new MessageChannel()
    let ctrl = null, acked = false, done = false
    const t = setTimeout(() => { if (!acked) { done = true; ch.port1.close(); resolve(null) } }, ACK_MS)
    signal?.addEventListener('abort', () => { ch.port1.postMessage({ t: 'cancel' }); ctrl?.error(new DOMException('aborted', 'AbortError')) })
    ch.port1.onmessage = (e) => {
      const m = e.data
      if (done) return
      if (m.t === 'notunnel') { clearTimeout(t); done = true; resolve(null) }
      else if (m.t === 'ack') { acked = true; clearTimeout(t) }
      else if (m.t === 'head') {
        const nobody = [101, 204, 205, 304].includes(m.status) || msg.method === 'HEAD'
        const stream = nobody ? null : new ReadableStream({ start: (c) => { ctrl = c }, cancel: () => ch.port1.postMessage({ t: 'cancel' }) })
        resolve(new Response(stream, { status: m.status, headers: m.headers }))
        if (nobody) done = true
      } else if (m.t === 'data') ctrl?.enqueue(new Uint8Array(m.b))
      else if (m.t === 'end') { done = true; ctrl?.close() }
      else if (m.t === 'error') { done = true; if (ctrl) ctrl.error(new TypeError('tunnel ' + m.code)); else reject(new TypeError('tunnel ' + m.code)) }
    }
    page.postMessage(msg, [ch.port2, ...(msg.body ? [msg.body] : [])])
  })
}
