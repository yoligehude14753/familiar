// 续传会话上传（POST/PUT /v1/uploads，CONTRACT「分块续传上传」）：所有上传都走它（整传 POST /v1/files 已删）——聊天附件（attach.ts）、头像、云浏览器传文件（pages/Browser.tsx）共用。
// 断了从 Core 已收到的字节接着传；调用方留着 uploadId（onUploadId 给的），下次带上就从断点续。不依赖界面，web/test/uploadResumable.test.ts 直接测。
// 用法：const r = await uploadResumable(client, file, { uploadId, onUploadId, onProgress, alive })；r.ok 时 r.att 是附件一项
import { isRelay, type CoreClient } from './client'
import { isNativeTransportShell } from './bridge'
import { BULK_CONN, BULK_DIRECT, BULK_HEADER, BulkFailover, busyWaitMs } from './bulkRoute'
import { failureCode, httpFetch, interceptFailure } from './http'
import { isRelayUrl } from './net'
import { hasTunnel, tunnelFetch } from './tunnel'

export interface UploadedFile { file_id: string; name: string; mime?: string; size: number; [k: string]: unknown }

export type UploadResult = { ok: true; att: UploadedFile } | { ok: false; err: 'too_large' | 'failed' | 'gone' }

/** 取消半截上传会话（DELETE /v1/uploads/{id}，P1-2）：跟真实上传走同一套选路——
 *  经中继必须走 Noise 隧道（中继不转普通 HTTP），令牌每次现读走 Authorization，失败也记一条 console.warn 不静默吞掉。
 *  真实 CoreClient 用 deleteUpload；单测替身 / 老调用形状退回 bulkRoute/bulkUrl。 */
export async function cancelUploadSession(c: CoreClient, uploadId: string): Promise<boolean> {
  const id = String(uploadId || '').trim()
  if (!id) return false
  if (typeof (c as unknown as { deleteUpload?: unknown }).deleteUpload === 'function') {
    try { return await (c as CoreClient).deleteUpload(id) }
    catch (e) { console.warn('[pam] Upload cancellation failed:', e); return false }
  }
  const path = `/v1/uploads/${encodeURIComponent(id)}`
  const headers = typeof (c as unknown as { httpAuthHeaders?: unknown }).httpAuthHeaders === 'function'
    ? c.httpAuthHeaders()
    : { authorization: 'Bearer ' + c.session.access_token }
  try {
    const route = typeof (c as unknown as { bulkRoute?: unknown }).bulkRoute === 'function'
      ? c.bulkRoute(path, -1)
      : { url: c.bulkUrl(path), direct: false, conn: false }
    if (!route.direct && !route.conn && (isRelay(route.url) || isRelayUrl(route.url)) && hasTunnel()) {
      const r = await tunnelFetch(path, { method: 'DELETE', headers })
      if (!r.ok && (r.status === 401 || r.status === 403)) void failureCode(r).then((code) => interceptFailure(r.status, code))
      return r.ok || r.status === 404
    }
    const r = await httpFetch(route.url, { method: 'DELETE', headers })
    return r.ok || r.status === 404
  } catch (e) {
    console.warn('[pam] Upload cancellation failed:', e)
    return false
  }
}

/** 这一块的 SHA-256（十六进制）；页面不在安全上下文（局域网 http）时没有 crypto.subtle，不带，Core 只按 offset / 大小收 */
async function chunkSha256(b: Blob): Promise<string | undefined> {
  const s = globalThis.crypto?.subtle
  if (!s) return undefined
  try { return Array.from(new Uint8Array(await s.digest('SHA-256', await b.arrayBuffer())), (x) => x.toString(16).padStart(2, '0')).join('') } catch { return undefined }
}

/** 续传会话上传：没有会话就 begin；有 uploadId 先问 Core 已收到多少再接着传（已传满的直接拿回附件）；
 *  每块带 X-Chunk-Sha256，Core 校验不过回 422 按它给的 offset 重传；
 *  文件达到 bulk_min_mb 且有 https 入口 / 局域网时走直连（带 X-Pam-Bulk，不占聊天那条连接）、没有直连入口时走第二条加密连接（X-Pam-Bulk: conn，lib/bulkConn.ts），连续失败两次换回聊天隧道，同一个会话、偏移不归零（lib/bulkRoute.ts）；
 *  一块失败原地重试 5 次（1/2/4/8/8 s），还不行返回 failed，调用方留着 uploadId（onUploadId 给的）下次接着传；会话过期（404）从头来 */
export async function uploadResumable(c: CoreClient, file: File, o: { uploadId?: string; sessionId?: string; signal?: AbortSignal; alive?: () => boolean; onProgress?: (f: number) => void; onUploadId?: (u: string | undefined) => void } = {}): Promise<UploadResult> {
  if (o.signal?.aborted) return { ok: false, err: 'gone' }
  const first = c.bulkRoute('', file.size)
  const fo = new BulkFailover(first.direct, !!first.conn)
  // 直连时请求带 X-Pam-Bulk: 1，第二条连接带 X-Pam-Bulk: conn；换回聊天隧道后用当前地址（大小传 -1 = 不直连、不开第二条）。
  // 口令和 signal 每次请求现读：传大文件时换了会话 / 续签了新口令照用新的，dispose 时立刻中止（signal 由调用方给，见 attach.ts）
  const req = (p: string, init: RequestInit = {}, abortable = true): Promise<Response> => {
    if (isNativeTransportShell()) {
      const headers: Record<string, string> = {}
      const hi = init.headers as Record<string, string> | undefined
      if (hi) for (const [k, v] of Object.entries(hi)) if (!/^(authorization|cookie|x-pam-local|x-pam-bulk)$/i.test(k)) headers[k] = v
      return c.httpFetchAuth(p, { ...init, ...(abortable && o.signal ? { signal: o.signal } : {}), headers })
    }
    const r = c.bulkRoute(p, fo.off ? file.size : -1)
    const headers = { authorization: 'Bearer ' + c.session.access_token, ...(init.headers as Record<string, string> | undefined), ...(r.direct ? { [BULK_HEADER]: BULK_DIRECT } : r.conn ? { [BULK_HEADER]: BULK_CONN } : {}) }
    if (!r.direct && !r.conn && (isRelay(r.url) || isRelayUrl(r.url)) && hasTunnel()) {
      return tunnelFetch(p, { ...init, ...(abortable && o.signal ? { signal: o.signal } : {}), headers }).then((res) => {
        if (!res.ok && (res.status === 401 || res.status === 403)) void failureCode(res).then((code) => interceptFailure(res.status, code))
        return res
      })
    }
    return httpFetch(r.url, { ...init, ...(abortable && o.signal ? { signal: o.signal } : {}), headers })
  }
  // 开头的 status / begin 直连就连不上（TLS、跨域被拒、混合内容）：马上换回隧道再来一次
  const open = async (p: string, init: RequestInit = {}, abortable = true) => { try { return await req(p, init, abortable) } catch (e) { if (!fo.off) throw e; fo.toTunnel(); return req(p, init, abortable) } }
  const alive = o.alive || (() => true)
  const wait = (ms: number) => new Promise<void>((res) => {
    if (o.signal?.aborted) { res(); return }
    let timer: ReturnType<typeof setTimeout> | undefined
    const done = () => { if (timer !== undefined) clearTimeout(timer); o.signal?.removeEventListener('abort', done); res() }
    timer = setTimeout(done, ms)
    o.signal?.addEventListener('abort', done, { once: true })
  })
  let uploadId = o.uploadId
  try {
    let off = 0, chunk = 8 * 1024 * 1024
    if (uploadId) {
      const r = await open('/v1/uploads/' + uploadId)
      if (r.ok) {
        const b = await r.json()
        if (b.file) { o.onUploadId?.(undefined); return { ok: true, att: b.file as UploadedFile } } // 上次最后一块其实到了，只是响应丢了
        off = b.offset; o.onProgress?.(off / (file.size || 1))
      } else uploadId = undefined // 过期了：从头开始
    }
    if (!uploadId) {
      // begin 会创建服务端上传会话，不能把 abort 直接套在它上面：即使已中止也要等它返回 upload_id，
      // 再立刻 cancelUploadSession，否则会留下没人管的半截上传占着 Core 的空间。
      const r = await open('/v1/uploads', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ name: file.name, size: file.size, ...(o.sessionId ? { session_id: o.sessionId } : {}) }) }, false)
      if (r.status === 413) return { ok: false, err: 'too_large' }
      if (!r.ok) return { ok: false, err: 'failed' }
      const b = await r.json(); uploadId = b.upload_id as string; chunk = b.chunk_size || chunk
      o.onUploadId?.(uploadId)
      if (o.signal?.aborted) {
        await cancelUploadSession(c, uploadId)
        o.onUploadId?.(undefined)
        return { ok: false, err: 'gone' }
      }
    }
    for (let tries = 0, empty = file.size === 0; off < file.size || empty;) { // 0 字节：PUT 一个空块就传满
      if (o.signal?.aborted || !alive()) return { ok: false, err: 'gone' }
      let r: Response | null = null
      const body = file.slice(off, off + chunk), sum = await chunkSha256(body)
      try { r = await req(`/v1/uploads/${uploadId}?offset=${off}`, { method: 'PUT', headers: sum ? { 'x-chunk-sha256': sum } : {}, body }) } catch { r = null }
      if (r && (r.status === 409 || r.status === 422)) { off = (await r.json()).offset; o.onProgress?.(off / (file.size || 1)); if (r.status === 422 && ++tries > 5) return { ok: false, err: 'failed' }; continue } // 409 收到的和我们以为的不一样、422 内容没对上：按 Core 给的 offset 来
      if (r && r.status === 404) { o.onUploadId?.(undefined); return { ok: false, err: 'failed' } }
      // 同时写块的太多（不是网络坏）：等 Retry-After 原地重试同一块，不换路、不算失败（S07-F1）
      if (r && r.status === 429) {
        // 同时写块的太多（不是网络坏）：等 Retry-After 原地重试同一块；必须可中止、有上限，不能无限空转
        if (o.signal?.aborted || !alive()) return { ok: false, err: 'gone' }
        if (++tries > 5) return { ok: false, err: 'failed' }
        await wait(busyWaitMs(r!.headers.get('retry-after')))
        continue
      }
      if (!r || !r.ok) {
        fo.failed() // 直连连续两次失败：下一轮起走隧道
        if (++tries > 5) return { ok: false, err: 'failed' }
        await wait(1000 * Math.min(8, 2 ** (tries - 1)))
        if (o.signal?.aborted || !alive()) return { ok: false, err: 'gone' }
        const st = await req('/v1/uploads/' + uploadId).catch(() => { fo.failed(); return null }) // 断在半块：问清楚收到多少
        if (st?.ok) {
          const b = await st.json()
          if (b.file) { o.onUploadId?.(undefined); return { ok: true, att: b.file as UploadedFile } } // 最后一块到了、响应丢了
          off = b.offset
        }
        continue
      }
      tries = 0; fo.ok(); empty = false
      const b = await r.json(); off = b.offset
      o.onProgress?.(off / (file.size || 1))
      if (b.file) { o.onUploadId?.(undefined); return { ok: true, att: b.file as UploadedFile } }
    }
  } catch {
    // 网络错：按失败返回，uploadId 还在，下次接着传；调用方已经走了（signal 中止，换连接 / 卸载）就当这条不在了
    if (o.signal?.aborted) return { ok: false, err: 'gone' }
  }
  return { ok: false, err: 'failed' }
}
