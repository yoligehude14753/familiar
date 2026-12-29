import type { CoreClient } from './client'

export function previewRequest(path: string, electron: boolean): RequestInit {
  return electron && /^\/v1\/artifacts\/[^/?]+\/file(?:\?|$)/.test(path)
    ? { headers: { Range: 'bytes=0-' }, cache: 'no-store' } : {}
}

// 原生壳限制单次 HTTP 的总时长。51 kbit/s 传一段约 7.7 秒，留出往返和同屏卡片的带宽。
const WIDGET_PART = 48 * 1024

/** 限定到这张卡的快照。先拼字节再解码，避免截断跨段的汉字。 */
export async function fetchWidgetHtml(c: Pick<CoreClient, 'httpFetchAuth'>, id: string, path: string, signal: AbortSignal, native: boolean) {
  if (!/^[A-Za-z0-9_-]+$/.test(id) || path !== `/v1/presentations/${id}/html`) throw new Error('Invalid widget path')
  const chunks: ArrayBuffer[] = []
  let offset = 0, total = 0
  do {
    const headers = native ? { Range: `bytes=${offset}-${offset + WIDGET_PART - 1}` } : undefined
    const response = await c.httpFetchAuth(path, { headers, signal })
    if (!response.ok) throw new Error('Widget unavailable')
    if (response.status !== 206) {
      const html = await readText(response)
      if (!html) throw new Error('Empty widget')
      return html
    }
    const range = /^bytes (\d+)-(\d+)\/(\d+)$/.exec(response.headers.get('Content-Range') || '')
    const chunk = await response.arrayBuffer()
    if (!range || +range[1] !== offset || !chunk.byteLength || +range[2] + 1 !== offset + chunk.byteLength
      || +range[2] >= +range[3] || (offset && +range[3] !== total)) throw new Error('Invalid widget range')
    chunks.push(chunk)
    total = +range[3]
    offset += chunk.byteLength
  } while (offset < total)
  return readText(new Response(new Blob(chunks)))
}

export async function readText(response: Response): Promise<string> {
  let buffer = await response.arrayBuffer()
  const bytes = new Uint8Array(buffer)
  if (bytes[0] === 0x1f && bytes[1] === 0x8b && bytes[2] === 8) {
    try {
      const stream = new Blob([buffer]).stream().pipeThrough(new DecompressionStream('gzip'))
      buffer = await new Response(stream).arrayBuffer()
    } catch {
      throw Object.assign(new Error('Invalid gzip preview'), { bad: true })
    }
  }
  try { return new TextDecoder('utf-8', { fatal: true }).decode(buffer) }
  catch { return new TextDecoder('gb18030').decode(buffer) }
}

export function previewSource(html: string | null, error: string, fallback: string) {
  return html ?? (error && fallback ? fallback : null)
}
