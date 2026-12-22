export function previewRequest(path: string, electron: boolean): RequestInit {
  return electron && /^\/v1\/artifacts\/[^/?]+\/file(?:\?|$)/.test(path)
    ? { headers: { Range: 'bytes=0-' }, cache: 'no-store' } : {}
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
