// 入口：读已保存的登录态，没有则按浏览器当前站点或壳指定的 Core 地址登录，连不上每 3 s 重试。
// 进门只有 4 条路（全端 0 口令 / 0 恢复码 / 0 6 位确认）：本机免登录 auto_login → Noise 加入链接（含 H5 的 #join=）→
// POST /v1/auth/device（设备凭据 pds_ + HttpOnly cookie pam_device）→ refresh。要加入链接的整屏门是 components/ReconnectGate.tsx。
// 首次体验（2026-11-11）：会话没建好时不再整屏遮罩，400 ms 后先给能打字的聊天页（components/PreChat），连接状态放在输入框上方。
import { StrictMode, Suspense, lazy, useEffect, useMemo, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { installTunnelBridge } from './lib/tunnel'
import './styles.css'
import './desktop.css'
import { clearSession, isNative, isNativeTransportShell, isShellFirstOpen, isElectronShell, persistSession, SessionSaveError, loadSession, nativePost, nativeSessionPending, notifyPageReady, onNativeSession, type StoredSession } from './lib/bridge'
import { CoreClient, deviceLogin, DeviceRemovedError, NeedsJoinError, WrongCoreError, autoLogin, loginCandidate, defaultBase, failureReason, type ConnError } from './lib/client'
import { backoffDelay } from './lib/net'
import { bootClear } from './lib/bootCache'
import { browserResetPending, finishBrowserSetup } from './lib/deviceSecret'
import { ConnExits, FIRSTOPEN_EVENT, goOtherEntry } from './components/OtherEntry'
import type { EventFrame } from './lib/types'
import { FirstOpen, finishShellFirstOpen } from './components/FirstOpen'
import { ReconnectGate, reconnectFailText } from './components/ReconnectGate'
import { App } from './App'
import { ChatStore } from './lib/chat'
import { FirstRunGuide } from './components/FirstRunGuide'
import { hostRouteOf, tourBlocksUnderlying, useTour } from './lib/onboarding'
const PublicInspiration = lazy(() => import('./pages/Inspiration').then(m => ({ default: m.PublicInspiration })))
import { useRoute } from './lib/core'
import { attachModules } from './lib/modules'
import { attachSettingsRows } from './lib/settingsRows'
import { attachDictation } from './lib/dictation'
import { attachDisk } from './lib/disk'
import { attachClientConfig } from './lib/clientConfig'
import { attachDeps } from './lib/deps'
import { attachNavBar } from './lib/tabOrder'
import { attach } from './lib/attach'
import { Toasts, Loading, BootHold, PageState, toast } from './components/ui'
import { ShareAccept } from './components/ShareAccept'
import { PreChat } from './components/PreChat'
import { backTarget, holdBoot, lastHealth, rememberHealth, type BackTo } from './lib/privateGate'
import { beginJoin, endJoin, joinRoundActive, joinWithLink, parseJoinLink, resetJoinGate, watchHashJoin, JoinCancelled } from './lib/join'
import { takeBootJoin } from './lib/groupJoin'
import { groupEnabled } from './config/group'
import { NoGroupJoin } from './components/NoGroupJoin'
import { readClipboardCode, stashPendingCode, askPendingOnce, findCode, rememberFrom } from './lib/shareCode'
import { t } from './lib/i18n'
import { reloadOnReplaced } from './lib/dataOps'
import { setHttpHandlers } from './lib/http'
import { AppErrorBoundary, installChunkReload } from './components/AppErrorBoundary'
import { ParticipantPage } from './pages/Participant'
import { startupMode } from './lib/participant'

let wake: (() => void) | null = null
/** 首次连接的失败计数（「立即重试」中止的那次不算），PreChat 据此判断连续 3 次失败（onboarding-empty §8.1 S5） */
const failSubs = new Set<(why?: ConnError) => void>()
const onLoginFail = (f: (why?: ConnError) => void) => { failSubs.add(f); return () => { failSubs.delete(f) } }
/** 「立即重试」分两半：wake 中止挂着的那次请求 / 跳过正在等的退避；Root 里另外再让连接 effect 真跑一遍
 *  （ensureSession 已经因为非重试类错误结束时 wake 是 null，只 wake 的话按钮点了什么都不会发生）。 */
async function ensureSession(signal?: AbortSignal): Promise<StoredSession | null> {
  if (!isNative() && browserResetPending()) return null
  const saved = await loadSession()
  if (saved) return saved
  const base = defaultBase()
  if (!base) return null
  // 浏览器凭据按站点隔离。包内页面共用一个源，不能把上一台主机的设备凭据交给新选的地址。
  if (location.protocol.startsWith('http')) {
    const byDevice = await deviceLogin(base, signal)
    if (byDevice) return byDevice
  }
  for (let n = 0; ; n++) {
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
    const ac = new AbortController()
    const abort = () => ac.abort()
    signal?.addEventListener('abort', abort, { once: true })
    wake = abort
    try {
      // Electron 在换地址和本机安装期间只注入候选地址，原绑定仍在磁盘上。
      if (isElectronShell()) {
        const s = await loginCandidate(base, ac.signal)
        if (ac.signal.aborted) throw new DOMException('Aborted', 'AbortError')
        await persistSession(s, { url: s.base, host_id: s.host_id, core_pub: s.core_pub, saved_at: s.saved_at })
        return s
      }
      return await autoLogin(base, { signal: ac.signal })
    } catch (e) {
      if (signal?.aborted || e instanceof NeedsJoinError || e instanceof DeviceRemovedError || e instanceof WrongCoreError || e instanceof SessionSaveError) throw e
      if (!ac.signal.aborted) {
        const why = failureReason(e)
        failSubs.forEach((f) => f(why))
        await new Promise<void>((resolve) => {
          const finish = () => { clearTimeout(timer); signal?.removeEventListener('abort', finish); resolve() }
          const timer = setTimeout(finish, Math.max(3000, why === 'too_many' ? 30_000 : backoffDelay(n))) // 退避：3 s 起、最长 15 s；太频繁时 30 s 一次
          wake = finish
          signal?.addEventListener('abort', finish, { once: true })
        })
      }
    } finally { signal?.removeEventListener('abort', abort) }
  }
}

/** 浏览器打开的页面不是 Familiar Core 托管的（静态站、公开包）且没有保存的会话：显示分流页（components/FirstOpen）。
 *  /v1/health 不是 Core 的 JSON（404、网页回退）才算；网络出错按是 Core 处理，交给原来的重试循环 */
async function needFirstOpen(): Promise<boolean> {
  if (isNative() || !location.protocol.startsWith('http')) return false
  if (browserResetPending()) return true
  if (await loadSession()) return false
  const ac = new AbortController()
  const to = setTimeout(() => ac.abort(), 5000)
  try {
    const r = await fetch(defaultBase() + '/v1/health', { cache: 'no-store', signal: ac.signal })
    const h = await r.json().catch(() => null)
    rememberHealth(h)
    return !(r.ok && h && typeof h.core_id === 'string')
  } catch { return false } finally { clearTimeout(to) }
}

/** 连上前那一页（PreChat）退场：真的显示过（超过 400 ms 宽限）且这次是连上了，才放 300 ms 淡出，同时主界面 scale .98→1 进场；
 *  没显示过（连得快）就直接进主界面，不闪 */
function useLeaving(covering: boolean, ready: boolean) {
  const since = useRef(0) // 遮罩开始挂的时刻
  const until = useRef(0) // 淡出结束时刻
  const [, tick] = useState(0)
  // 在渲染里同步判定（幂等），连上的那一帧就带着 leaving 渲染，遮罩不会先卸载再挂回来
  if (covering) { if (!since.current) since.current = Date.now() }
  else if (since.current) { if (ready && Date.now() - since.current >= 400) until.current = Date.now() + 300; since.current = 0 }
  const left = until.current - Date.now()
  useEffect(() => { if (left <= 0) return; const h = setTimeout(() => tick((n) => n + 1), left); return () => clearTimeout(h) })
  return left > 0
}

/** H5 扫码打开 /h/<host_id>#join=<b64u>：进来先把地址栏的 hash 擦掉（令牌不留在地址栏、历史和后端日志里），
 *  再走 Noise 加入 + 种 Cookie。取链接必须在模块加载时就做，晚了 hash 已经被路由读到。
 *  `#join=` 是把浏览器加入一台 Core 的配对入口（core 能力，**不属于 Group**）：有团队版、无团队版都照旧兑换。
 *  落到固定页（components/NoGroupJoin.tsx）的只有团队邀请 `familiar://invite#…`（`member.join`），且只在无团队版（VITE_GROUP=0）：
 *  那种情况不兑换、不发 RPC、不建 WebSocket、不写失败日志、不弹 toast —— 判定在 lib/groupJoin.ts。 */
const bootJoin = takeBootJoin(groupEnabled)
const hashJoin = bootJoin.kind === 'join' ? bootJoin.link : null
/** 无团队版碰到团队邀请：只画固定页 */
const bootNoGroup = bootJoin.kind === 'no_group'
/** 这条地址栏加入链接**只兑换一次**（P2）：StrictMode 会把 effect 卸了再挂，以前第二遍又拿同一条一次性令牌去兑，
 *  Core 那边已经用掉 → 回来一个「过期 / 已用过」，把一次成功误报成失败。Promise 在模块加载时建好，effect 只消费它。 */
/** 冷启动这一条也占闸：hashchange 之后再来的不重复兑；轮次号交给 endJoin，reset 之后晚到的结果不算数 */
const hashJoinRound = hashJoin ? beginJoin() : -1
const hashJoinRun = hashJoin ? joinWithLink(hashJoin, undefined, { stillWanted: () => joinRoundActive(hashJoinRound) }) : null
if (hashJoinRun) hashJoinRun.then(() => endJoin(true, hashJoinRound), () => endJoin(false, hashJoinRound))

/** WP-2（CONTRACT §3.1 可选 s 字段）：加入链接自带的算力链接补进**既有**待兑换队列。
 *  joinWithLink 成功后已经写过一遍（lib/join），这里兜住「会话已经存好、但那次 promise 的后续被丢掉」的边角
 *  （换轮 / 壳重放同一条链接）：写的还是同一个键 stashPendingCode + 同一个壳暂存通道 share.pending.set，不新增第二套状态。
 *  连上之后由下面 `_connected` → askShare 弹「接受算力分享」，所以这里只落暂存、不弹窗（不重复问）。 */
function carryJoinShareCode(link: string | null) {
  const code = link ? parseJoinLink(link)?.shareCode : null
  if (!code) return
  stashPendingCode(code)
  nativePost({ type: 'share.pending.set', code })
}

/** 非重试类失败的一句人话：这些错误停下来等用户处理，说错方向（「连不上，请重试」）比不说更糟。
 *  只有真不认识的原因才退回「没能连上 Familiar」。 */
function connectFailText(e: unknown): string {
  if (e instanceof WrongCoreError) return t('这台设备加入的是另一台 Familiar。想连这一台，先在那一台上移除它，或换一台设备加入这一台。')
  const code = (e as { code?: unknown } | null)?.code
  if (code === 'client_too_old') return t('这个 App 版本太旧，连不上这台 Familiar，先把 App 升级到最新版。')
  if (code === 'core_too_old') return t('这台 Familiar 的版本太旧，先把它升级到最新版。')
  const msg = (e as { message?: unknown } | null)?.message
  return typeof msg === 'string' && msg ? t('没能连上 Familiar：{0}', msg) : t('没能连上 Familiar，请稍后重试。')
}

/** 连接卡在非重试类错误上时的一行说明 + 一个真的会重跑的「重试」。
 *  贴在顶部：底部是 PreChat 的输入框，别挡住打字。用内联样式——它只在这里出现一次，不值得为它往 styles.css 里加一条。 */
function ConnectFailNote({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  return (
    <div role="alert" style={{ position: 'fixed', left: 12, right: 12, top: 12, zIndex: 40, display: 'flex', gap: 8, alignItems: 'center',
      padding: '8px 12px', borderRadius: 8, background: 'var(--fill-secondary)', border: '1px solid var(--fill-divider)', color: 'var(--text-secondary)' }}>
      <span className="t-caption grow">{connectFailText(error)}</span>
      <button className="link-btn" onClick={onRetry}>{t('重试')}</button>
    </div>
  )
}

function Root() {
  const route = useRoute()
  // WP-3：导览运行期间底层根节点 inert —— 遮罩只吃鼠标，Tab + Alt+↑/↓ / Shift+F10 仍能经侧栏与菜单真写 Core
  const tourRun = useTour()
  const publicPreview = route.page === 'inspiration-public'
  const [session, setSession] = useState<StoredSession | null>(null)
  const [joinReason, setJoinReason] = useState<'needs_join' | 'removed' | null>(null)
  const reconnect = joinReason !== null
  const pending = !session && !isShellFirstOpen() && nativeSessionPending()
  useEffect(() => {
    const off = pending ? onNativeSession(setSession) : undefined
    notifyPageReady()
    return off
  }, [pending])
  // 分流页：null = 还在判断（needFirstOpen），true = 显示，false = 照常自动连接
  // 无团队版碰到团队邀请时先停在固定页（noGroupJoin），此时连 /v1/health 都不探：不进任何联网分支
  const [noCore, setNoCore] = useState<boolean | null>(bootNoGroup ? true : hashJoin ? false : isShellFirstOpen() ? true : isNative() ? false : null)
  /** 无团队版（VITE_GROUP=0）碰到团队邀请（#invite=）的那一页；「返回首页」放掉它，照常走自动连接（首页 = 聊天）。
   *  配对加入链接（#join=）不在这里 —— 那是 core 能力，两种构建都照旧兑换。 */
  const [noGroupJoin, setNoGroupJoin] = useState(bootNoGroup)
  // 从加入页 / 连不上页点「换个地址」进的分流页：记下是从哪一页来的，分流页的「← 返回」据此回去（线上冒烟 P0-1）
  const [backTo, setBackTo] = useState<BackTo | null>(null)
  const [loginFailed, setLoginFailed] = useState(false) // 连接失败过：不再用中性占位挡住「连不上」的页面
  // 非重试类失败（换到了别的 Familiar、版本对不上……）的**原始错误**：保留着说清是哪一种，不再只 setLoginFailed(true) 一句话吞掉（P2）
  const [loginErr, setLoginErr] = useState<unknown>(null)
  // 「重试」真重跑：tick 进连接 effect 的 deps。ensureSession 已经结束时 wake 是 null，只 wake 的话按钮点了没反应（P2）
  const [retryTick, setRetryTick] = useState(0)
  const retryConnect = () => { wake?.(); setRetryTick((n) => n + 1) }
  const [joining, setJoining] = useState(!!hashJoin) // 地址栏带来的加入链接正在兑换
  // 地址栏 #join= 兑换失败的原因（P1-10）：原样交给 ReconnectGate，过期 / 已用 / 设备标识冲突 / 线路全不通各说各的
  const [joinFail, setJoinFail] = useState<{ link: string; error: unknown } | null>(null)
  const [finishing, setFinishing] = useState<'waiting' | 'failed' | null>(null)
  const cancelFinish = useRef<(() => void) | null>(null)
  useEffect(() => () => cancelFinish.current?.(), [])
  const completeJoin = (s?: StoredSession) => {
    setJoining(false); setJoinFail(null); setJoinReason(null); setLoginFailed(false); setBackTo(null)
    if (isShellFirstOpen()) {
      setNoCore(true); setFinishing('waiting')
      cancelFinish.current?.()
      cancelFinish.current = finishShellFirstOpen(() => setFinishing('failed'))
      return
    }
    if (s) {
      if (!isNative()) finishBrowserSetup()
      setSession(s); setNoCore(false)
    } else setNoCore(true)
  }
  const viewRef = useRef({ reconnect })
  viewRef.current = { reconnect }
  // 已经连着一台 Familiar（App 正在跑）：热启动时又来一条加入链接，失败的说明没法交给整屏门（它只在没有 client 时才画），改成弹一句
  const connected = useRef(false)
  connected.current = !!session
  // 「接受算力分享」确认框（口令仍存在，它和登录无关）：同一个口令只问一次（lib/shareCode.ts askPendingOnce）
  const [redeemCode, setRedeemCode] = useState<string | null>(null)
  const [redeemBusy, setRedeemBusy] = useState(false)
  const busyRef = useRef(false)
  busyRef.current = redeemBusy
  const handledNote = useRef(false) // 点开的口令链接已处理过：连上后（Toasts 挂上了）提示一句
  const up = (c: CoreClient) => c.info.state === 'connected' || c.info.state === 'local' // 没连上的留着暂存，连上时（_connected）再问
  // 全局 401/403 拦截器（lib/http.ts）在界面层的两只手：判据与节流都在 lib/http.ts，这里只决定「怎么办」。
  //   401（token_invalid / token_expired / device_revoked）= 这台设备不再被认 → 清会话、清缓存、回加入页重新接；
  //   403（围栏 / 角色 / OS 权限 / 云端检视 / 策略锁定 / 项目冻结 / 管理员只读）= 认得你，只是这件事不归你做 →
  //       只弹一句提示，不清会话、不回配对页。
  const hasSession = useRef(false)
  hasSession.current = !!session
  useEffect(() => {
    setHttpHandlers({
      relogin: () => { if (!hasSession.current) return; clearSession(); bootClear(); setSession(null); setJoinReason('needs_join') },
      notice: (text) => { toast(text, { tone: 'bad' }) },
    })
    return () => setHttpHandlers(null)
  }, [])
  const askShare = (c: CoreClient) => {
    askPendingOnce(async (code) => !!(await c.request<{ known?: boolean }>('models.share_known', { code }, 5_000)).known)
      .then((code) => { if (code) setRedeemCode(code) })
  }
  // 启动时保存 FAMILIAR 口令：Mac 壳记下的（首次分流页 / 口令链接 / 启动时的剪贴板）优先，否则读剪贴板。
  // 处理过的口令不存（stashPendingCode / readClipboardCode 都查已处理清单）
  useEffect(() => {
    const native = findCode((window as any).__PAM_NATIVE__?.pending_share_code)
    rememberFrom((window as any).__PAM_NATIVE__?.pending_share_code) // Mac 壳记下的是「口令&from=署名」
    // 壳那份暂存不在这里清：它是口令从「首次打开页」（app://familiar）带到「本机服务页」（另一个源，localStorage 不通）的唯一通道
    if (native) { if (!stashPendingCode(native)) nativePost({ type: 'share.pending.clear' }); return }
    readClipboardCode().then((code) => { if (code) stashPendingCode(code) })
  }, [])
  // H5：#join= 已经擦掉了，这里只负责兑换。成功直接进主界面；失败（过期 / 用过 / 设备标识冲突 / 线路全不通）把 JoinError
  // 原样带进加入页（ReconnectGate），让原因和逐条诊断直接显示出来，而不是只落到一页没有上下文的重连提示
  useEffect(() => {
    if (!hashJoin || !hashJoinRun) return
    let live = true
    hashJoinRun.then(
      (s) => {
        if (!live || !joinRoundActive(hashJoinRound)) return
        carryJoinShareCode(hashJoin) // WP-2：载荷带 s 时算力链接已经进待兑换队列（见 lib/join 的那一处）
        completeJoin(s)
      },
      (error: unknown) => { if (!live || error instanceof JoinCancelled || !joinRoundActive(hashJoinRound)) return; setJoining(false); setJoinFail({ link: hashJoin, error }); setJoinReason('needs_join') },
    )
    return () => { live = false }
  }, [])
  // 窗口已经停在首屏时又点 familiar://join#…（P1）：Windows 壳收到深链只 loadURL 一个「同路径、只换 hash」的地址
  // （windows/src/main.ts receiveLink → entry.joinLoadUrl：app://familiar/index.html#join=…），文档不重载 →
  // 模块顶层那一次 takeHashJoinLink() 早跑过了，以前这里毫无反应、令牌还留在地址栏。现在每次 hash 变化都擦掉 hash、走同一套兑换：
  // 成功和冷启动一样进主界面（壳里交给 firstopen.done 换到会话入口），失败把 JoinError 原样交给整屏门。
  // 一条链接只发起一次（beginJoin / endJoin 的闸）：令牌被 Core 用掉后再兑只会得到「过期 / 已用」，把一次成功误报成失败。
  const redeemHashJoin = (link: string) => {
    // 这里没有 Group 开关：#join= 是「把浏览器加入一台 Core」的配对入口（core 能力），有团队版、无团队版都照旧兑换。
    // 属于 Group 的只有团队邀请（familiar://invite#…），它走启动时那一条（lib/groupJoin.ts），不经过这里。
    const round = beginJoin()
    if (round < 0) return
    setJoining(true); setJoinFail(null)
    joinWithLink(link, undefined, { stillWanted: () => joinRoundActive(round) }).then(
      (s) => {
        endJoin(true, round)
        if (!joinRoundActive(round)) return
        carryJoinShareCode(link) // WP-2：同上——一条加入链接把算力一起带进来，不再让用户贴第二条
        completeJoin(s)
      },
      (error: unknown) => {
        endJoin(false, round)
        if (error instanceof JoinCancelled || !joinRoundActive(round)) return
        setJoining(false)
        if (connected.current) { toast(t('这条加入链接没能用上：{0}', reconnectFailText(error)), { ms: 6000 }); return }
        // 首屏还开着（壳里 app://familiar 那一页）：先放掉分流页，否则 `noCore && !session && !joining` 那一条会先画出来、
        // 把失败原因和逐条诊断挡在后面。reconnect 同一批设上，连接 effect 这一轮不会再跑
        setNoCore(false); setJoinFail({ link, error }); setJoinReason('needs_join')
      },
    )
  }
  useEffect(() => watchHashJoin(redeemHashJoin), [])
  useEffect(() => {
    if (publicPreview || hashJoin || noCore !== null) return
    let live = true
    needFirstOpen().then((v) => { if (live) setNoCore(v) })
    return () => { live = false }
  }, [publicPreview, noCore])
  useEffect(() => {
    if (publicPreview || hashJoin || pending || session) return
    if (noCore !== false) return          // 分流页还没走完：不往当前网址自动登录
    if (reconnect) return                 // 已经在加入页：不再反复重试（重试＝重新申请，没意义）
    const ac = new AbortController()
    setLoginErr(null)                     // 这一轮重新开始：旧的那条错误不再挂着
    ensureSession(ac.signal).then((s) => {
      if (ac.signal.aborted) return
      if (s) setSession(s)
      else setNoCore(true)
    }, (e) => {
      if (ac.signal.aborted) return
      if (e instanceof NeedsJoinError || e instanceof DeviceRemovedError) {
        bootClear()
        setJoinReason(e instanceof DeviceRemovedError ? 'removed' : 'needs_join')
        return
      }
      // 留原始错误：WrongCoreError 之类不是「连不上」一句话能说清的（说错方向比不说更糟）
      setLoginErr(e)
      setLoginFailed(true)
    })
    return () => ac.abort()
  }, [publicPreview, noCore, reconnect, retryTick, pending, session])
  // 「没有其他设备？扫码、粘贴加入链接或换个地址」（components/OtherEntry.tsx）：浏览器里回首次分流页，明确重置才丢弃磁盘上的旧会话
  // 兑换闸（lib/join 的 beginJoin / endJoin）也在这里拨回初始（P2）：闸只防**同一次**加入重入（一次性令牌不兑第二遍），
  // 不阻止换会话之后的新加入。不拨的话 joinedOnce 跟着整个 SPA 生命周期不放——加入成功后点「换个地址」回首屏、
  // 或者热启动再点一条新 #join=，watchHashJoin 先擦掉 hash 又被 joinBlocked() 静默丢掉，看起来就是「点了没反应」。
  useEffect(() => {
    const on = () => {
      const reset = browserResetPending()
      setBackTo(reset ? null : backTarget(viewRef.current))
      if (reset) setJoinReason(null)
      resetJoinGate()
      setJoining(false); setJoinFail(null)
      // 分流页打开期间保留加入原因，返回时仍能说明设备被移除。
      if (reset) { clearSession(); bootClear() }
      setSession(null); setNoCore(true)
    }
    window.addEventListener(FIRSTOPEN_EVENT, on)
    return () => window.removeEventListener(FIRSTOPEN_EVENT, on)
  }, [])
  useEffect(() => onLoginFail(() => setLoginFailed(true)), [])
  const client = useMemo(() => { const c = session ? new CoreClient(session) : null; if (c) { attachModules(c); attachDictation(c); attachDisk(c); attachClientConfig(c); attachDeps(c); attachNavBar(c); attachSettingsRows(c) } return c }, [session]) // 功能模块表在 start() 之前挂上，第一份 hello_ok 就能收到
  // 聊天状态（lib/chat）：App 和主聊天页共用这一份（WP-3：导览只读展示预制气泡，不再借这份 store 真发消息）
  const store = useMemo(() => (client ? new ChatStore(client) : null), [client])
  // holdBoot 会放行已有的加入页。无会话时若正在兑换 #join，先卸掉旧表单，避免同时再提交一条链接。
  const hold = (!client && joining) || holdBoot({ client: !!client, reconnect, failed: loginFailed, native: isNative(), noCore, base: defaultBase(), health: lastHealth() })
  const leaving = useLeaving(!client && !hold, !!client)
  useEffect(() => {
    if (!client) return
    client.start()
    return () => client.stop()
  }, [client])
  // 附件草稿挂在连接上（lib/attach）：StrictMode 下 effect 成对跑，mount / dispose 必须可重入；
  // 换地址 / 退出登录时旧 store 一起卸掉（退订、中止正在传的、放掉 blob:、清空草稿），不把上一台的附件带过来
  useEffect(() => {
    if (!client) return
    const store = attach(client)
    store.mount()
    return () => store.dispose()
  }, [client])
  // 别的设备恢复或重置了数据（data.replaced）：整页重拉，不再显示旧数据
  useEffect(() => {
    if (!client) return
    return client.on((msg: EventFrame) => { reloadOnReplaced(msg, () => location.reload()) })
  }, [client])
  // Core 就绪后检查暂存口令，弹隐私提示
  useEffect(() => {
    if (!client) return
    return client.on((msg: EventFrame) => {
      if (msg.type !== 'event' || msg.event !== '_connected') return
      if (handledNote.current) { handledNote.current = false; toast(t('这个口令已经处理过了，要添加请到 设置 › 模型 里填口令'), { ms: 5000 }) }
      askShare(client)
    })
  }, [client])
  // 切到后台（窗口隐藏 / 切走标签页）也算已处理：不在兑换中就关掉确认框
  useEffect(() => {
    const on = () => { if (document.visibilityState === 'hidden' && !busyRef.current) setRedeemCode(null) }
    document.addEventListener('visibilitychange', on)
    return () => document.removeEventListener('visibilitychange', on)
  }, [])
  // 口令链接打开了 Mac App（Shell.shareCode；冷启动时页面就绪后补发）：暂存，已连上就直接弹确认；这个口令处理过就只提示一句、不再弹
  useEffect(() => {
    const on = (e: Event) => {
      const code = findCode((e as CustomEvent<string>).detail)
      if (!code) return
      rememberFrom((e as CustomEvent<string>).detail)
      nativePost({ type: 'share.pending.clear' })
      if (!stashPendingCode(code)) {
        if (client && up(client)) toast(t('这个口令已经处理过了，要添加请到 设置 › 模型 里填口令'), { ms: 5000 }); else handledNote.current = true
        return
      }
      if (client && up(client)) askShare(client)
    }
    window.addEventListener('pam-share-code', on)
    return () => window.removeEventListener('pam-share-code', on)
  }, [client])
  if (publicPreview) return <Suspense fallback={<Loading />}><PublicInspiration onLogin={(intent, id) => { location.hash = '#/inspiration' + (id ? `?i=${encodeURIComponent(id)}&intent=${intent}` : '') }} /><Toasts /></Suspense>
  // 无团队版（VITE_GROUP=0）碰到 #join= / familiar://invite#…：地址栏已经擦干净，这里只画一页固定说明，不连、不兑、不弹。
  // 「返回首页」= 放掉这一页，照常走「这台页是不是 Core 托管的」判断再自动连接（首页就是聊天）。
  if (noGroupJoin) return <><NoGroupJoin onBack={() => { setNoGroupJoin(false); setNoCore(null) }} /><Toasts /></>
  if (finishing) return <PageState fill="screen" graceMs={0} kind={finishing === 'failed' ? 'error' : 'connecting'}
    title={finishing === 'failed' ? t('这次登录没有进行下去，请重试') : t('正在连接…')}
    action={finishing === 'failed' ? t('重试') : undefined} onAction={() => completeJoin()}>
    <button className="btn ghost" onClick={() => {
      cancelFinish.current?.(); setFinishing(null); resetJoinGate(); goOtherEntry()
    }}>{t('其他连接方式')}</button>
  </PageState>
  // 探测与握手可能跨过多条线路。用户退出后让旧轮次失效，迟到的结果不能覆盖下一次选择。
  if (!client && joining) return <PageState kind="connecting" fill="screen" graceMs={0} title={t('正在加入…')}
    action={t('其他连接方式')} onAction={() => {
      if (isNative()) { resetJoinGate(); setJoining(false); setJoinFail(null); setNoCore(true) }
      goOtherEntry()
    }} />
  if (hold) return <BootHold />
  // Mac 正在恢复已绑定的会话。原生负责刷新令牌，页面不再发起第二次登录。
  if (pending && !reconnect && !noCore) return (
    <main className="first-run entry-page">
      <h1 className="t-page-title" role="status">{t('正在连接…')}</h1>
      <div className="entry-actions">
        <button className="btn block primary" onClick={() => nativePost({ type: 'session.retry' })}>{t('立即重试')}</button>
        <ConnExits />
      </div>
    </main>
  )
  // 配对完成后通知壳注入新会话，页面仍从本地加载。
  if (noCore && !session && !joining) return <><FirstOpen onDone={() => {
    if (isShellFirstOpen()) completeJoin()
    else void loadSession().then((s) => completeJoin(s ?? undefined))
  }} onExit={backTo && !isNative() ? () => {
    setBackTo(null); setNoCore(false)
  } : undefined} /><Toasts /></>
  if (!client && reconnect) return <><ReconnectGate failed={joinFail} removed={joinReason === 'removed'} onDone={completeJoin} /><Toasts /></>
  // 同一个 PreChat 实例从「连接中 / 连不上」一直留到淡出结束（不重挂，状态不跳）；App 外层结构固定，leaving 结束时不重挂
  return (
    <div className="app-stack">
      {/* WP-3：导览（.tour-root 是它的兄弟节点，不受影响）挂载期间给底层整块加 inert：不可点、不可聚焦 */}
      {client && <div className="app-root" inert={tourBlocksUnderlying(tourRun) ? true : undefined}><App client={client} store={store ?? undefined} /></div>}
      {/* 首次打开导览（计划 §三 WP-3）：覆盖层，不是路由；3 步 Spotlight 真实页面跳转（数据源 → 目标 → 主聊天）。
          hostRoute 按当前路由算（§2.1、§7「导览只服务本机主人首次打开」）：访客只读页 #/shared/<tok> 与公开预览 #/inspiration-public 判 guest，
          这一层在那两种路由上不挂（连 onboarding.state 都不读）；hostRoute 跟着 useRoute 走，离开访客路由会自动恢复。
          WP-3：不再传 store / bound —— 旧的 5 屏配置弹窗（含第 5 屏「试一句话」）已整块删除，模型配置只归 ModelGate。 */}
      {client && !leaving && <FirstRunGuide client={client} hostRoute={hostRouteOf(route.page)} />}
      {(!client || leaving) && <PreChat onRetry={retryConnect} onFail={onLoginFail} leaving={!!client} />}
      {!client && loginErr != null && <ConnectFailNote error={loginErr} onRetry={retryConnect} />}
      {client && redeemCode && <ShareAccept client={client} code={redeemCode} onBusy={setRedeemBusy} onClose={() => setRedeemCode(null)} />}
      {client && <Toasts />}
    </div>
  )
}

/** Branch at the component boundary so moving between a public invite and Core routes never changes Root's hook order. */
function Entry() {
  const route = useRoute()
  if (startupMode(route.page) === 'participant_public') return <ParticipantPage />
  return <Root />
}

installChunkReload() // 部署后旧 chunk 404：自动整页刷新一次
if (!isNativeTransportShell()) installTunnelBridge() // Service Worker：数据请求转进 Noise 加密连接（lib/tunnel.ts）；native transport 模式由原生命中隧
createRoot(document.getElementById('root')!).render(<StrictMode><AppErrorBoundary><Entry /></AppErrorBoundary></StrictMode>)
