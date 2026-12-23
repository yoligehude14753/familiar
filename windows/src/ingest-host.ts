// 本机采集（浏览记录、书签、文件）在壳里的运行时，翻译自 macos/Sources/PamMac/IngestRuntime.swift 的 IngestHub：
// 页面连上 Core 后（pam:agent-ingest-ready）开始按轮调度：sources.register 登记（platform = windows / linux）、sources.list 取开关、sources.publish 带游标上报。
// 开关查询带 control_only:true：旧 Core 忽略未知键仍回完整行，新 Core 只回控制字段，不反复跑历史统计。
// 调 Core 经页面转发（web lib/agentRelay.ts 放行 sources.register / publish / list）；页面把 agent.status、ingest.updated、ingest.sync_requested 转给这里。
// 开关以 Core 为准（设置 › 数据源）：读取关的源不读不推，持续同步关的只响应「立即同步」；Core 水位被清空（整源删除）→ 本机游标也清掉，重新回填。
// 用户有进行中的回合时，回填和往更早读停在批边界；往更早读的批间停顿照 Core 回的 history.wait_ms。
import { join } from 'node:path'
import { Call } from './agent-ingest'
import { Bookmarks, ChromiumHistory, sweepLeftovers } from './ingest-browser'
import { Cursor, CursorStore, Runner, Source, contract, epoch } from './ingest-core'
import { FilesSource } from './ingest-files'

const BACKOFF_S = 600

/** 报给 Core 的平台名：Linux 包报 linux（Core ingest.PLATFORMS 认这个），Windows 包报 windows；
 *  macOS 开发机没有 Linux 包，按 windows 报（同一个壳、同一套采集） */
export const hostPlatform = (platform: NodeJS.Platform = process.platform): 'windows' | 'linux' =>
  (platform === 'linux' ? 'linux' : 'windows')

/** 哪些 Core 错误码值得退避：整体不收 → "*"，这个来源不收 → 数据源 id；断线、超时照常下轮重试 */
export function backoffKey(code: string, source: string): string | null {
  if (['module_disabled', 'method_not_found', 'unknown_method', 'forbidden'].includes(code)) return '*'  // forbidden：页面是旧版，不转发 sources.*
  if (code === 'bad_request') return source
  return null
}

const codeOf = (e: unknown): string => String((e as Error)?.message ?? e)

/** 这台设备能不能读这个来源：整源开着，且数据源页里这台设备的行没关（缺单设备行代表开） */
export function readOn(row: any, device: string): boolean {
  if (row?.read_enabled === false) return false
  const mine = Array.isArray(row?.devices) ? row.devices.find((d: any) => d?.device_id === device) : undefined
  return mine?.read_enabled !== false
}

function sameCursor(got: unknown, want: Cursor): boolean {
  if (!got || typeof got !== 'object') return false
  const g = got as Record<string, unknown>
  const keys = Object.keys(want)
  return keys.length === Object.keys(g).length && keys.every((k) => g[k] != null && String(g[k]) === want[k])
}

export class IngestHub {
  readonly runner: Runner
  private call: Call | null = null
  private deviceId: () => string = () => ''
  private registered = new Map<string, string>()
  private listStale = true
  private readOff = new Set<string>()
  private syncOff = new Set<string>()
  private pausedUntil = new Map<string, number>()
  private working = new Set<string>()
  private hPause: number | null = null
  private running = false
  private started = false
  private timer: NodeJS.Timeout | null = null

  constructor(readonly sources: Source[], readonly store: CursorStore, readonly files: FilesSource | null = null, private readonly log: (m: string) => void = () => {},
              /** 报给 Core 的平台（sources.register / ingest.sync_requested 都按它核对） */
              readonly platform: 'windows' | 'linux' = hostPlatform()) {
    this.runner = new Runner(sources, store, (s, items, cursor) => this.publish(s, items, cursor))
    this.runner.isBusy = () => this.working.size > 0
    this.runner.historyPause = () => this.hPause
    this.runner.isEnabled = (n) => !this.readOff.has(n) && !this.paused(contract(n)[0])
    this.runner.autoSync = (n) => !this.syncOff.has(n)
    this.runner.onError = (n, e) => this.log(`ingest ${n}: ${e.message}`)
  }

  /** 这台电脑上的全部来源：Chrome / Edge / Brave 浏览记录、书签、家目录下的文件
   *  （Windows 的浏览器数据在 %LOCALAPPDATA%，Linux 在 ~/.config） */
  static create(o: { home: string; localAppData: string; dataDir: string; log?: (m: string) => void; platform?: NodeJS.Platform }): IngestHub {
    sweepLeftovers()  // 旧版本复制快照留下的临时目录
    const platform = o.platform ?? process.platform
    const browsers = platform === 'linux' ? ChromiumHistory.allLinux(o.home) : ChromiumHistory.all(o.localAppData)
    const files = new FilesSource(o.home)
    return new IngestHub([...browsers, new Bookmarks(browsers), files], new CursorStore(join(o.dataDir, 'cursors.json')), files, o.log, hostPlatform(platform))
  }

  paused(source: string, now = Date.now()): boolean {
    return [source, '*'].some((k) => (this.pausedUntil.get(k) ?? 0) > now)
  }

  private pause(key: string): void { this.pausedUntil.set(key, Date.now() + BACKOFF_S * 1000) }

  /** 页面连上 Core：换了连接（可能换了 Core / 用户刚开了模块）重新登记、重新试 */
  attach(call: Call, deviceId?: () => string): void {
    this.call = call
    if (deviceId) this.deviceId = deviceId
    this.registered.clear()
    this.listStale = true
    this.working.clear()
    this.pausedUntil.clear()
    if (this.started) return
    this.started = true
    if (this.files) {
      // fs.watch 补不回停机期间的变动：回填做完了的，先补一次对账，只看上次增量之后改过的
      const c = this.store.get(this.files.name)
      if (c.backfill_done === '1') { this.files.since = epoch(c.forward_at) ?? null; this.runner.want(this.files.name, 'reconcile') }
      this.files.watch(() => this.runner.trigger('files'))
    }
  }

  /** 每 15 秒一轮；连上先等 5 秒让页面和审批补推跑完 */
  start(tickMs = 15_000): void {
    if (this.timer) return
    const loop = () => { void this.tick().finally(() => { this.timer = setTimeout(loop, tickMs) }) }
    this.timer = setTimeout(loop, 5_000)
  }

  stop(): void {
    if (this.timer) clearTimeout(this.timer)
    this.timer = null
    this.files?.unwatch()
  }

  async tick(now?: number): Promise<void> {
    if (!this.call || this.running) return
    this.running = true
    try {
      if (await this.prepare()) await this.runner.runOnce(now)
    } catch (e) {
      this.log(`ingest round failed: ${codeOf(e)}`)
    } finally {
      this.running = false
    }
  }

  /** 每轮之前：登记可用性变了的源，开关过期就重拉 sources.list；Core 整体不收回 false */
  async prepare(): Promise<boolean> {
    const call = this.call
    if (!call || this.paused('*')) return false
    for (const s of this.runner.status()) {
      const state = s.available ? 'idle' : 'unavailable'
      if (this.registered.get(s.name) === state) continue
      const [id, origin] = contract(s.name)
      try {
        await call('sources.register', { source: id, platform: this.platform, origin_kind: origin, permission: 'not_required', state, control_only: true })
        this.registered.set(s.name, state)
        this.listStale = true
      } catch (e) {
        const k = backoffKey(codeOf(e), id)
        if (k) this.pause(k)
        return !this.paused('*')
      }
    }
    if (this.listStale) await this.refresh()
    return true
  }

  /** 拉 sources.list：开关照抄；Core 水位空了而本机回填过 = 被整源删除（或换了 Core），清本机游标重来 */
  async refresh(): Promise<void> {
    const call = this.call
    if (!call) return
    let list: any[]
    try { list = (await call('sources.list', { control_only: true }))?.sources ?? [] } catch { return }
    this.listStale = false
    const byID = new Map(this.sources.map((s) => [contract(s.name)[0], s.name]))
    const device = this.deviceId()
    for (const row of list) {
      const name = byID.get(row?.source)
      if (!name) continue
      const was = !this.readOff.has(name)
      if (!readOn(row, device)) this.readOff.add(name); else this.readOff.delete(name)
      if (row.sync_enabled === false) this.syncOff.add(name); else this.syncOff.delete(name)
      const local = this.store.get(name)
      if (row.cursor == null && (local.backfill_done === '1' || local.published !== undefined)) {
        this.store.reset(name)
        if (this.files && name === this.files.name) this.files.resetQueue()
      }
      if (!was && !this.readOff.has(name)) this.runner.trigger(name)
    }
  }

  private async publish(source: string, items: Record<string, unknown>[], cursor: Cursor | null): Promise<boolean> {
    const call = this.call
    if (!call) throw new Error('offline')
    const p: Record<string, unknown> = { source, items }
    const nodeId = this.deviceId()
    if (nodeId) p.device_id = nodeId  // 观察记上是哪台电脑报的：按设备删除、按设备关读取才找得到（S18-F1）
    if (cursor) p.cursor = cursor
    let r: any
    try {
      r = await call('sources.publish', p)
    } catch (e) {
      const code = codeOf(e)
      const k = backoffKey(code, source)
      if (k) this.pause(k)
      if (code === 'not_found') for (const [n] of this.registered) if (contract(n)[0] === source) this.registered.delete(n)
      throw e
    }
    const ms = Number(r?.history?.wait_ms)
    if (Number.isFinite(ms)) this.hPause = Math.min(600, Math.max(0, ms / 1000))
    // 读取已关时 Core 回旧水位、什么都不写：本机据此停读，等 sources.list 刷新开关
    if (!cursor || sameCursor(r?.cursor, cursor)) return true
    this.listStale = true
    return false
  }

  /** 页面转来的 Core 事件 */
  noteEvent(name: string, payload: any): void {
    if (name === 'agent.status') {
      const sid = payload?.session_id
      if (typeof sid !== 'string') return
      if (['idle', 'needs_approval'].includes(payload?.activity ?? 'idle')) this.working.delete(sid); else this.working.add(sid)
    } else if (name === 'ingest.sync_requested') {
      if (payload?.platform !== this.platform) return
      const n = this.sources.find((s) => contract(s.name)[0] === payload?.source)?.name
      if (n) void this.runner.sync(n, null).catch(() => {})
    } else if (name === 'ingest.updated') {
      if (['settings', 'forgotten'].includes(payload?.change)) this.listStale = true
    }
  }
}
