// 语音上行的音频处理（纯函数，lib/dictation 的 core 引擎用）：任意采样率的 Float32 → 16 kHz → 16 位有符号小端字节 → Core 的二进制帧。
// 帧格式（proto/CONTRACT.md「二进制上行帧」）：0x56 | stream_no（uint32 大端）| PCM（s16le 单声道）；与 Android ServerDictationEngine.frame 同一字节。

/** Core 要的采样率（voice.dictation.start 的 sample_rate_hz） */
export const RATE = 16000
/** 一帧 100 ms（同 Android ServerDictationEngine.CHUNK） */
export const CHUNK_SAMPLES = RATE / 10

/** 流式线性插值重采样到 16 kHz：一块一块 push，块与块之间不断档；采样率已是 16 kHz 就原样返回 */
export class Resampler {
  private step: number
  private pos = 0
  private rest: Float32Array = new Float32Array(0)
  constructor(public from: number) { this.step = from / RATE }
  push(x: Float32Array): Float32Array {
    if (this.from === RATE) return x
    const buf = new Float32Array(this.rest.length + x.length)
    buf.set(this.rest); buf.set(x, this.rest.length)
    const out: number[] = []
    let p = this.pos
    while (p + 1 < buf.length) {
      const i = Math.floor(p), f = p - i
      out.push(buf[i] + (buf[i + 1] - buf[i]) * f)
      p += this.step
    }
    const drop = Math.min(Math.floor(p), buf.length)
    this.rest = buf.slice(drop); this.pos = p - drop
    return Float32Array.from(out)
  }
}

/** 一次性重采样（整段） */
export const resampleTo16k = (x: Float32Array, from: number): Float32Array => new Resampler(from).push(x)

/** Float32（-1..1）→ 16 位有符号小端字节；超出范围截断 */
export function toPcm16(x: Float32Array): Uint8Array {
  const o = new Uint8Array(x.length * 2), v = new DataView(o.buffer)
  for (let i = 0; i < x.length; i++) {
    const s = Math.max(-1, Math.min(1, x[i]))
    v.setInt16(i * 2, Math.round(s < 0 ? s * 32768 : s * 32767), true)
  }
  return o
}

/** 一帧：0x56 | stream_no（uint32 大端）| PCM 字节（长度须为偶数） */
export function frame(streamNo: number, pcm: Uint8Array): Uint8Array {
  if (pcm.length % 2) throw new Error('pcm byte length must be even')
  const f = new Uint8Array(5 + pcm.length)
  f[0] = 0x56
  new DataView(f.buffer).setUint32(1, streamNo >>> 0, false)
  f.set(pcm, 5)
  return f
}

/** 把一段 PCM 字节切成若干帧，每帧最多 maxSamples 个采样（默认 100 ms） */
export function frames(streamNo: number, pcm: Uint8Array, maxSamples = CHUNK_SAMPLES): Uint8Array[] {
  const n = maxSamples * 2, out: Uint8Array[] = []
  const even = pcm.length - (pcm.length % 2)
  for (let i = 0; i < even; i += n) out.push(frame(streamNo, pcm.subarray(i, Math.min(i + n, even))))
  return out
}
