// 扫码加入的实时取景（components/QrLiveScan.tsx）与「相册」选图识码（decodeQrFromFile）用到的纯逻辑：
// 浏览器能不能实时认码、相机报错归类、多久没认到就提示粘贴、关相机，以及跨浏览器的解码回退。
// 认码优先用浏览器自带的 BarcodeDetector（Android 上的 Chrome / Edge 有）；iOS Safari、macOS Safari、桌面 Firefox 默认没有，
// 这些浏览器自动回落到 jsQR（纯 JS、无原生依赖、无原生编译步骤）：实时取景把 video 抽帧画到 canvas 再认，
// 相册选图则把整张图缩到长边 1600 再认（原图 + 反色各一次，深色底上浅色码的截图也能认）。
// jsQR 的体积与落点：vite.config.ts 的 manualChunks 把它单独切成一个 qr chunk（压缩后 ≈ 46 KB gzip），
// 只有扫码取景页（components/FirstOpen.tsx 里 lazy(() => import('./QrLiveScan'))）才会加载它——不进首屏，也不混进 vendor。
import jsQR from 'jsqr'
import { findJoinLink, parseJoinLink } from './join'

/** 扫了这么久还没认到加入链接，就在取景框下面提示「还可以粘贴链接」（和 Android ScanPolicy.PASTE_HINT_AFTER_MS 一致） */
export const PASTE_HINT_AFTER_MS = 15_000
/** 刚扫到别的二维码后，这段时间里提示「这不是 Familiar 的加入码」 */
export const FOREIGN_HINT_MS = 4_000
/** 相册识图：先缩到长边 ≤ 这个值再认（手机原图 4000 px 直接送进解码器要几十毫秒 ×2 次，还更容易糊） */
export const QR_MAX_EDGE = 1600
/** 实时取景抽帧的长边上限：1280×720 的取景缩到 720 认，和 BarcodeDetector 的输入量级一致，一帧几毫秒 */
export const QR_LIVE_EDGE = 720

export type ScanHint = 'none' | 'foreign' | 'paste'

export function scanHint(elapsedMs: number, foreignSeenAtMs: number | null, nowMs: number): ScanHint {
  if (foreignSeenAtMs !== null && nowMs - foreignSeenAtMs < FOREIGN_HINT_MS) return 'foreign'
  if (elapsedMs >= PASTE_HINT_AFTER_MS) return 'paste'
  return 'none'
}

/** 认出的内容算什么：我们的加入链接（带出整条）或别的二维码（别的码 / 残缺链接，继续扫） */
export type ScanHit = { kind: 'join'; link: string } | { kind: 'foreign' }

export function classifyScan(text: string | null | undefined): ScanHit {
  const link = findJoinLink(text)
  return link && parseJoinLink(link) ? { kind: 'join', link } : { kind: 'foreign' }
}

export type CameraFailure = 'denied' | 'no_camera' | 'busy' | 'insecure' | 'other'

/** getUserMedia 的错误 → 给用户看的几类 */
export function cameraFailureOf(error: unknown): CameraFailure {
  const name = (error as { name?: string } | null)?.name ?? ''
  if (name === 'NotAllowedError' || name === 'SecurityError' || name === 'PermissionDeniedError') return 'denied'
  if (name === 'NotFoundError' || name === 'OverconstrainedError' || name === 'DevicesNotFoundError') return 'no_camera'
  if (name === 'NotReadableError' || name === 'AbortError' || name === 'TrackStartError') return 'busy'
  return 'other'
}

export interface QrDetector { detect(source: CanvasImageSource): Promise<Array<{ rawValue?: string }>> }

type BarcodeDetectorConstructor = new (options: { formats: string[] }) => QrDetector

/** 一帧像素（和 canvas 的 ImageData 同形，node 里也能造出来喂测试） */
export type ImageDataLike = { data: Uint8ClampedArray; width: number; height: number }
export type JsQrOptions = { inversionAttempts?: 'dontInvert' | 'onlyInvert' | 'attemptBoth' | 'invertFirst' }
export type JsQrFn = (data: Uint8ClampedArray, width: number, height: number, options?: JsQrOptions) => { data: string } | null

/** 认码库本体（jsQR）：没有 BarcodeDetector 的浏览器全靠它；相册识图也用同一个 */
export const decodeWithJsQr: JsQrFn = jsQR as unknown as JsQrFn

/** 浏览器自带的二维码识别器；不支持（或不支持 qr_code）返回 null */
export async function createBarcodeDetector(scope: { BarcodeDetector?: unknown } = globalThis as { BarcodeDetector?: unknown }): Promise<QrDetector | null> {
  const DetectorClass = scope.BarcodeDetector as (BarcodeDetectorConstructor & { getSupportedFormats?: () => Promise<string[]> }) | undefined
  if (typeof DetectorClass !== 'function') return null
  try {
    const supportedFormats = await DetectorClass.getSupportedFormats?.()
    if (supportedFormats && !supportedFormats.includes('qr_code')) return null
    return new DetectorClass({ formats: ['qr_code'] })
  } catch { return null }
}

/** 等比缩到长边 ≤ max（整数，最短边至少 1）；本来就不超就原样返回 */
export function fitEdge(width: number, height: number, max = QR_MAX_EDGE): { width: number; height: number } {
  const w = Math.max(0, Math.round(width)), h = Math.max(0, Math.round(height))
  const long = Math.max(w, h)
  if (!long || long <= max) return { width: w, height: h }
  const scale = max / long
  return { width: Math.max(1, Math.round(w * scale)), height: Math.max(1, Math.round(h * scale)) }
}

/** RGBA 反色（只反 RGB，alpha 不动）：深底浅码的截图，原图那次认不出来时用这一份 */
export function invertRgba(data: ArrayLike<number>): Uint8ClampedArray {
  const out = new Uint8ClampedArray(data.length)
  for (let i = 0; i < data.length; i += 4) {
    out[i] = 255 - (data[i] ?? 0)
    out[i + 1] = 255 - (data[i + 1] ?? 0)
    out[i + 2] = 255 - (data[i + 2] ?? 0)
    out[i + 3] = data[i + 3] ?? 255
  }
  return out
}

/** 没有 BarcodeDetector 的浏览器（iOS / macOS Safari、桌面 Firefox）用 jsQR 认：每帧把 video 画到 canvas 再解 */
class CanvasQrDetector implements QrDetector {
  constructor(private canvas: HTMLCanvasElement, private decode: JsQrFn) {}

  async detect(source: CanvasImageSource): Promise<Array<{ rawValue?: string }>> {
    const s = source as unknown as { videoWidth?: number; videoHeight?: number; width?: number; height?: number }
    const size = fitEdge(s.videoWidth || s.width || 0, s.videoHeight || s.height || 0, QR_LIVE_EDGE)
    if (!size.width || !size.height) return []
    const ctx = this.canvas.getContext('2d', { willReadFrequently: true } as CanvasRenderingContext2DSettings)
    if (!ctx) return []
    this.canvas.width = size.width
    this.canvas.height = size.height
    ctx.drawImage(source, 0, 0, size.width, size.height)
    const frame = ctx.getImageData(0, 0, size.width, size.height)
    // 实时取景只认正色（一帧多花的几十毫秒会让取景变卡）；反色留给相册选图那两次尝试
    const hit = this.decode(frame.data, size.width, size.height, { inversionAttempts: 'dontInvert' })
    return hit?.data ? [{ rawValue: hit.data }] : []
  }
}

/** 能不能在 canvas 上抽帧（没有 document.createElement 的环境，比如 node 单测，返回 null） */
function createCanvas(scope: { document?: { createElement?: (tag: string) => unknown } }): HTMLCanvasElement | null {
  try {
    const made = scope.document?.createElement?.('canvas')
    return made && typeof (made as HTMLCanvasElement).getContext === 'function' ? (made as HTMLCanvasElement) : null
  } catch { return null }
}

/** 认码器：先试浏览器自带的 BarcodeDetector；没有就回落到 jsQR + canvas 抽帧。
 *  没有 canvas（node 单测这类环境）返回 null，调用方只留「相册」和「粘贴加入链接」。 */
export async function createQrDetector(scope: {
  BarcodeDetector?: unknown
  document?: { createElement?: (tag: string) => unknown }
} = globalThis as never): Promise<QrDetector | null> {
  const native = await createBarcodeDetector(scope)
  if (native) return native
  const canvas = createCanvas(scope)
  return canvas ? new CanvasQrDetector(canvas, decodeWithJsQr) : null
}

/** 把图片文件读成可画的位图：优先 createImageBitmap（快、不占 DOM），没有就用 <img> + objectURL */
async function loadBitmap(file: Blob): Promise<{ source: CanvasImageSource; width: number; height: number; release?: () => void }> {
  const anyGlobal = globalThis as unknown as { createImageBitmap?: (f: Blob) => Promise<ImageBitmap> }
  if (typeof anyGlobal.createImageBitmap === 'function') {
    const bitmap = await anyGlobal.createImageBitmap(file)
    return { source: bitmap, width: bitmap.width, height: bitmap.height, release: () => { try { bitmap.close() } catch { /* 已关 */ } } }
  }
  const url = URL.createObjectURL(file)
  const img = new Image()
  img.src = url
  await new Promise<void>((resolve, reject) => {
    img.onload = () => resolve()
    img.onerror = () => reject(new Error('image'))
  })
  return { source: img, width: img.naturalWidth || img.width, height: img.naturalHeight || img.height, release: () => { try { URL.revokeObjectURL(url) } catch { /* 已撤 */ } } }
}

/** 按目标尺寸画进 canvas 取像素 */
function rasterize(source: CanvasImageSource, width: number, height: number): ImageDataLike {
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const ctx = canvas.getContext('2d', { willReadFrequently: true } as CanvasRenderingContext2DSettings)
  if (!ctx) throw new Error('canvas')
  ctx.drawImage(source, 0, 0, width, height)
  const frame = ctx.getImageData(0, 0, width, height)
  return { data: frame.data, width, height }
}

/** 默认认码：jsQR 一次（inversionAttempts 交给外面的「原图 + 反色」两次尝试，这里只认给定像素） */
function jsQrDecode(image: ImageDataLike): string | null {
  return decodeWithJsQr(image.data, image.width, image.height, { inversionAttempts: 'dontInvert' })?.data ?? null
}

export type QrFileDeps = {
  /** 读图（默认 createImageBitmap / <img>） */
  load?: (file: Blob) => Promise<{ source: unknown; width: number; height: number; release?: () => void }>
  /** 画进 canvas 取像素（默认真的 canvas） */
  rasterize?: (source: unknown, width: number, height: number) => ImageDataLike
  /** 认一帧（默认 jsQR；测试可注入） */
  decode?: (image: ImageDataLike) => string | null | Promise<string | null>
}

/** 相册选图识码（P0-7）：长边 ≤ 1600，先认原图，认不出再认一次反色。认到就返回整段文本，没有返回 null。
 *  不认「是不是加入链接」（那是 classifyScan 的事）：相册里挑到别的二维码也要能说「这不是 Familiar 的加入码」。 */
export async function decodeQrFromFile(file: Blob, deps: QrFileDeps = {}): Promise<string | null> {
  const load = deps.load ?? loadBitmap
  const draw: (source: unknown, width: number, height: number) => ImageDataLike =
    deps.rasterize ?? ((source, width, height) => rasterize(source as CanvasImageSource, width, height))
  const decode = deps.decode ?? jsQrDecode
  const img = await load(file)
  try {
    const size = fitEdge(img.width, img.height, QR_MAX_EDGE)
    if (!size.width || !size.height) return null
    const frame = draw(img.source, size.width, size.height)
    const first = await decode(frame)
    if (first) return first
    return (await decode({ data: invertRgba(frame.data), width: frame.width, height: frame.height })) || null
  } finally { img.release?.() }
}

/** 这个页面能不能开相机：没有 mediaDevices（非安全上下文 http:// 局域网地址就没有）时只能粘贴 / 相册 */
export function cameraUnavailableReason(scope: { isSecureContext?: boolean; navigator?: { mediaDevices?: { getUserMedia?: unknown } } } = globalThis as never): CameraFailure | null {
  if (typeof scope.navigator?.mediaDevices?.getUserMedia === 'function') return null
  return scope.isSecureContext === false ? 'insecure' : 'no_camera'
}

/** 关掉相机：停掉流里的每一条轨道（关页面 / 卸载 / 认到之后都要调，否则相机指示灯一直亮） */
export function stopMediaStream(stream: { getTracks(): Array<{ stop(): void }> } | null | undefined): void {
  if (!stream) return
  for (const track of stream.getTracks()) { try { track.stop() } catch { /* 已经停了 */ } }
}
