// 麦克风取样（lib/dictation 的 core 引擎用）：getUserMedia → AudioContext → AudioWorklet 把原始 Float32 采样一块块交给回调。
// worklet 脚本内联成 Blob（不放 public/，不依赖静态文件路径和构建配置）。采样率取 AudioContext 的实际值，重采样到 16 kHz 在 lib/pcm。
// 出错原样抛（getUserMedia 的 NotAllowedError / NotFoundError / NotReadableError 由 dictation 映射成原因码）；失败时已打开的轨道一律停掉。
export interface MicHandle { rate: number; stop(): void }

const WORKLET = `
class PamPcm extends AudioWorkletProcessor {
  constructor() { super(); this.buf = new Float32Array(2048); this.n = 0 }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0]
    if (ch) {
      for (let i = 0; i < ch.length; i++) {
        this.buf[this.n++] = ch[i]
        if (this.n === this.buf.length) { this.port.postMessage(this.buf.slice(0)); this.n = 0 }
      }
    }
    return true
  }
}
registerProcessor('pam-pcm', PamPcm)
`

export async function openMic(onSamples: (x: Float32Array) => void): Promise<MicHandle> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
  let ctx: AudioContext | null = null
  let url = ''
  const release = () => {
    stream.getTracks().forEach((t) => { try { t.stop() } catch { /* 已停 */ } })
    try { void ctx?.close() } catch { /* 已关 */ }
    if (url) URL.revokeObjectURL(url)
  }
  try {
    const AC = (window as any).AudioContext ?? (window as any).webkitAudioContext
    ctx = new AC() as AudioContext
    if (ctx.state === 'suspended') await ctx.resume()
    url = URL.createObjectURL(new Blob([WORKLET], { type: 'application/javascript' }))
    await ctx.audioWorklet.addModule(url)
    const src = ctx.createMediaStreamSource(stream)
    const node = new AudioWorkletNode(ctx, 'pam-pcm')
    node.port.onmessage = (e: MessageEvent<Float32Array>) => onSamples(e.data)
    const mute = ctx.createGain(); mute.gain.value = 0 // 接到输出才会被每个浏览器持续拉取，静音不回放
    src.connect(node); node.connect(mute); mute.connect(ctx.destination)
    let stopped = false
    return { rate: ctx.sampleRate, stop() { if (stopped) return; stopped = true; node.port.onmessage = null; try { src.disconnect(); node.disconnect() } catch { /* 已断 */ } release() } }
  } catch (e) { release(); throw e }
}
