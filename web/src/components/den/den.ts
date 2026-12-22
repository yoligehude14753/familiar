// 小窝的本机状态和手势判定（docs/design/pet/README.md）。纯逻辑：不碰 DOM、不画东西，可注入时钟和存储，单测见 test/den.test.ts。
// 小窝里的角色就是 mili（components/soul/SoulAvatar）：这里只决定「现在临时换哪张脸、冒哪句话、被拎到哪」，画由 SoulAvatar 做。
// 互动：轻点（冒一句话）、点脸蛋（怕痒）、3 秒内连点 3 下（开心）、连点 6 下（吓一跳）、来回摸（摸头，开心）、按住不动 0.35 秒（拎起来，跟着手指走）。
// 熟悉度只存在本机（localStorage 'pupu.bond'），不发给 Core。
const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v))
const BOND_KEY = 'pupu.bond'
export interface BondStore { readonly v: number; add(d: number): void }
export const bond: BondStore = {
  get v() { try { const n = +(localStorage.getItem(BOND_KEY) || 0.15); return Number.isFinite(n) ? clamp(n, 0, 1) : 0.15 } catch { return 0.15 } },
  add(d: number) { try { localStorage.setItem(BOND_KEY, clamp(this.v + d, 0, 1).toFixed(4)) } catch { /* 无痕模式 */ } },
}
/** 熟悉度分三档（阈值和旧小窝一样） */
export const bondLevel = (b: number): 'new' | 'friend' | 'close' => (b < 0.3 ? 'new' : b < 0.7 ? 'friend' : 'close')
/** 小窝开没开：功能模块表里明确开着才算。表还不知道、或表里没有这一项（更旧的 Core）都当关着——别的模块「表里没有当开着」，小窝默认关，不能跟着算开 */
export const denOn = (table: Record<string, { enabled?: boolean } | undefined>): boolean => table.pupu_avatar?.enabled === true

/** 气泡台词表的键：tap 轻点、tapShy 怕生、tickle 怕痒、pet 摸头、dizzy 连点、lifted 拎起、land 放下、heart 连点 3 下。文字由界面给（MiliDen.tsx，跟着语言走） */
export type Lines = Record<string, string[]>

export type Gesture = 'tap' | 'pet' | 'lift'
/** face：临时换的脸（mood 名），null = 不换；line：这次冒的话（n 每次加一，同一句连着冒也能重播）；lift：被拎起时的位移，单位是头像边长 */
export interface DenOut { face: string | null; line: { s: string; n: number } | null; lift: [number, number] }
interface Deps { now?: () => number; rng?: () => number; store?: BondStore; setTimer?: (f: () => void, ms: number) => unknown; clearTimer?: (h: unknown) => void }

const HOLD_S = 0.35      // 按住不动这么久算拎起
const STILL = 0.05       // 「不动」：手指走过的路不超过头像边长的 5%
const STROKE = 0.085     // 走过这么远算在摸
const TAP_WINDOW_S = 3
/** 腮红在头像框里的位置（待机全身图，按正方形容器归一化）：点在它附近算点脸蛋 */
const CHEEKS: [number, number][] = [[0.35, 0.40], [0.65, 0.40]]
export const zoneOf = (x: number, y: number): 'cheek' | 'face' => (CHEEKS.some(([cx, cy]) => Math.hypot(x - cx, y - cy) < 0.10) ? 'cheek' : 'face')

export class Den {
  out: DenOut = { face: null, line: null, lift: [0, 0] }
  private down: { at: number; x: number; y: number; lx: number; ly: number; path: number; mode: 'press' | Gesture } | null = null
  private taps: number[] = []
  private lineN = 0
  private lastLine = ''
  private faceT: unknown
  private holdT: unknown
  private now: () => number; private rng: () => number; private store: BondStore
  private setTimer: (f: () => void, ms: number) => unknown; private clearTimer: (h: unknown) => void

  constructor(private onChange: (o: DenOut) => void, private lines: () => Lines, d: Deps = {}) {
    this.now = d.now ?? (() => Date.now() / 1000); this.rng = d.rng ?? Math.random; this.store = d.store ?? bond
    this.setTimer = d.setTimer ?? ((f, ms) => setTimeout(f, ms)); this.clearTimer = d.clearTimer ?? ((h) => clearTimeout(h as ReturnType<typeof setTimeout>))
  }
  private emit() { this.onChange({ ...this.out }) }
  private say(key: string) {
    const all = this.lines()[key] ?? []
    const pool = all.length > 1 ? all.filter((s) => s !== this.lastLine) : all // 同一句不连着说
    const s = pool[Math.floor(this.rng() * pool.length)] ?? all[0]
    if (!s) return
    this.lastLine = s
    this.out.line = { s, n: ++this.lineN }
  }
  /** 临时换脸；secs > 0 到点换回去，0 = 一直到下次改 */
  private face(name: string | null, secs = 0) {
    this.clearTimer(this.faceT)
    this.out.face = name
    if (name && secs > 0) this.faceT = this.setTimer(() => { this.out.face = null; this.emit() }, secs * 1000)
  }

  /** 坐标都是头像框里的 0–1（左上是 0,0） */
  pointerDown(x: number, y: number) {
    this.down = { at: this.now(), x, y, lx: x, ly: y, path: 0, mode: 'press' }
    this.clearTimer(this.holdT)
    this.holdT = this.setTimer(() => {
      const d = this.down
      if (!d || d.mode !== 'press' || d.path > STILL) return
      d.mode = 'lift'; this.face('surprised'); this.say('lifted'); this.emit()
    }, HOLD_S * 1000)
  }
  pointerMove(x: number, y: number) {
    const d = this.down
    if (!d) return
    const step = Math.hypot(x - d.lx, y - d.ly)
    d.path += step; d.lx = x; d.ly = y
    if (d.mode === 'press' && d.path > STROKE) { d.mode = 'pet'; this.face('happy'); this.say('pet'); this.emit() }
    else if (d.mode === 'pet') this.store.add(step * 0.0024)
    else if (d.mode === 'lift') { this.out.lift = [clamp(x - d.x, -0.25, 0.25), clamp(y - d.y, -0.33, 0.03)]; this.emit() }
  }
  /** 返回这次是什么手势；不是 tap 时宿主要吞掉随后的 click（不然头像还会再做一次点击反应） */
  pointerUp(): Gesture | null {
    const d = this.down
    this.down = null
    this.clearTimer(this.holdT)
    if (!d) return null
    if (d.mode === 'pet') { this.face('happy', 4); this.emit(); return 'pet' }
    if (d.mode === 'lift') { this.out.lift = [0, 0]; this.face(null); this.say('land'); this.emit(); return 'lift' }
    if (this.now() - d.at >= HOLD_S) return null // 按久了又没算拎起（中途挪了一点）：什么也不做
    this.tap(zoneOf(d.x, d.y))
    return 'tap'
  }
  private tap(zone: 'cheek' | 'face') {
    const t0 = this.now()
    this.taps = [...this.taps.filter((x) => t0 - x < TAP_WINDOW_S), t0]
    const n = this.taps.length
    if (n >= 6) { this.face('surprised', 2.4 + (n - 6) * 0.6); this.say('dizzy') }
    else if (n === 3) { this.face('happy', 2); this.say('heart'); this.store.add(0.01) }
    else if (zone === 'cheek') { this.face('playful', 0.9); this.say('tickle'); this.store.add(0.004) }
    else { this.say(this.store.v < 0.3 && this.rng() < 0.5 ? 'tapShy' : 'tap'); this.store.add(0.003) } // 不熟时一半概率怕生
    this.emit()
  }
  dispose() { this.clearTimer(this.faceT); this.clearTimer(this.holdT); this.down = null }
}
