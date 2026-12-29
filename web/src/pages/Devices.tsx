// 设置 > 设备（specs/settings-devices.md）：本设备 / 其他设备两组，每台显示名称、手机或电脑、在线状态；点行进详情，可重命名、移除其他设备。
// 数据：devices.list（this_node_id 分组），devices.updated 到达时重拉；不显示 node_id（只在路由 d= 里）。
// 这台设备自己被移除时由 components/ReconnectGate.tsx 整屏接住（拿一条新的加入链接），设备页不再画那一屏。
// 路由：#/settings?p=devices、#/settings?p=devices&d=<node_id>
import { useEffect, useMemo, useRef, useState } from 'react'
import { go, useConn, useCore, useEvents, useQuery, useRoute } from '../lib/core'
import { usePoll } from '../lib/poll'
import { router } from '../lib/router'
import { deviceFamily, displayName, platform } from '../lib/client'
import { behindOf, groupRecentDevices, hardwareRows, purgeExpect, purgeRows, splitStale, staleNameGroups, taskStatusText, taskTimestamp, versionOf, viaOf, type PurgePreview, type RemovedDevice } from '../lib/devices'
import { appVersion, customEntry, isNative, keepAwakeGet, keepAwakeSet, loginItemGet, loginItemSet, shellCan, type KeepAwakeState } from '../lib/bridge'
import { useRunner, runnerSub, runnerTitle } from '../lib/ownMachine'
import { stamp } from '../lib/format'
import { approvedText } from '../lib/loginApproval'
import { copyNow } from '../lib/clipboard'
import { relayStatusLine } from '../lib/relayStatus'
import type { Device, DeviceAgentInfo, DeviceAgentTask, DeviceHostInfo } from '../lib/types'
import { Icon } from '../components/Icon'
import { Qr } from '../components/Qr'
import { PhoneTasks } from './PhoneTasks'
import './devices.css'
import { Dialog, RadioMark, toast } from '../components/ui'
import { Switch } from '../components/ui'
import { LoginEvents, LogoutRows } from '../components/LoginSecurity'
import { lang, t } from '../lib/i18n'
import { downloadHref, downloadUrl } from '../lib/installHint'
import { isRelayUrl } from '../lib/join'

type List = { this_node_id?: string | null; devices: Device[]; host?: DeviceHostInfo | null; unassigned_tasks?: DeviceAgentTask[]; orchestration_unlimited?: boolean }

function deviceName(d: Device | RemovedDevice) {
  const name = d.name?.trim()
  return name && name !== d.node_id ? name : ''
}
const nameOf = (d: Device | RemovedDevice) => deviceName(d) || t('未命名设备')
/** 缺 device_family 时按 platform 推（同 Core default_family：android / ios→手机，其余→电脑），与 Android 端一致 */
const isPhone = (d: Device) => (d.device_family ?? (d.platform === 'android' || d.platform === 'ios' ? 'phone' : 'computer')) === 'phone'
const familyOf = (d: Device) => (isPhone(d) ? t('手机') : t('电脑'))
const iconOf = (d: Device) => (isPhone(d) ? 'phone' : 'monitor')
/** settings-permissions SP-22：其他设备最近一次上报的系统授权（node.register permissions），只读；键名对应 Mac / Android 上报的项，不认识的键不显示 */
const PERM_LABEL: [string, string][] = [
  ['screen_recording', t('屏幕录制')], ['full_disk_access', t('完全磁盘访问权限')], ['accessibility', t('辅助功能')], ['automation', t('自动化')],
  ['location', t('位置')], ['calendar', t('日历')], ['contacts', t('通讯录')], ['background', t('后台运行')],
]
/** 只汇总上面列出的授权；通知在对应设备的「通知设置」中查看。 */
function permsOf(d: Device): string | null {
  const p = d.permissions ?? {}
  const known = PERM_LABEL.filter(([k]) => k in p)
  if (!known.length) return null
  const miss = known.filter(([k]) => p[k] !== 'granted').map(([, l]) => l)
  return miss.length ? t('缺少：{0}', miss.join(t('、'))) : t('都已开启')
}
/** 列表只显示连接方式，具体版本留在详情页。 */
const ROUTE_LABEL: Record<string, string> = { lan: t('局域网'), tailscale: t('Tailscale'), public: t('远程连接'), relay: t('远程连接'), local: t('本机') }
/** §4.6：在线在前，再按最近在线倒序，同时间按名称 */
const order = (a: Device, b: Device) =>
  Number(!!b.online) - Number(!!a.online) || Number(b.last_seen_at ?? 0) - Number(a.last_seen_at ?? 0) || nameOf(a).localeCompare(nameOf(b))

function useDevices() {
  const c = useCore()
  const { state } = useConn()
  const q = useQuery<List>('devices.list', {}, ['devices.updated', 'subagents.updated', 'models.updated'])
  // 配对电脑领取、完成任务时不发设备上下线事件。只在页面可见且已连接时刷新。
  usePoll(q.refetch, 5000, !!q.data && (state === 'connected' || state === 'local'))
  const me = q.data?.this_node_id || c.session.node_id
  const all = q.data?.devices ?? []
  // §3.4：列表里找不到本机（老 Core、刚连上）时用本端自己的名称和平台合成一行
  const mine: Device = all.find((d) => d.node_id === me) ?? { node_id: me, name: displayName(), device_family: deviceFamily(), platform: platform(), online: true }
  const others = all.filter((d) => d.node_id !== me).sort(order)
  return { q, me, mine, others }
}

export function Devices({ id, standalone = false }: { id: string | null; standalone?: boolean }) {
  const { q, me, mine, others } = useDevices()
  const { q: route } = useRoute()
  const { recent, stale } = useMemo(() => splitStale(others, Date.now()), [others])
  const { primary: recentPrimary, folded: recentFolded } = useMemo(() => groupRecentDevices(recent), [recent])
  const staleGroups = useMemo(() => staleNameGroups(stale), [stale])
  const [addPhone, setAddPhone] = useState(false)
  const rq = useQuery<{ devices: RemovedDevice[] }>('devices.removed', {}, ['devices.updated'])
  const removed = rq.data?.devices ?? []
  const d = id ? (id === me ? mine : others.find((x) => x.node_id === id)) : undefined
  const r = id && !d ? removed.find((x) => x.node_id === id) : undefined
  const gone = !!id && !d && !r && !!q.data && !!(rq.data || rq.error)
  useEffect(() => { if (gone) standalone ? router.replace('devices') : router.replace('settings', { p: 'devices' }) }, [gone, standalone])
  // Agent Computer 单独返回，没有 node_id。访问者和主机可能同名，也可能是同一台电脑。
  if (!id && route.get('view') === 'host' && q.data?.host) {
    const host = q.data.host
    return <div className="page-inner settings dev-detail">
      <Head title={host.name || t('运行中的 Agent Computer')} to={() => standalone ? router.back({ page: 'devices' }) : backToDevices()} />
      <DeviceFacts device={host} />
      <div className="list-rows sq set-group">
        <button className="set-row" onClick={() => go('settings', { p: 'own-machine' })}>
          <Icon name="monitor" size={20} /><span className="grow">{t('切换设备')}</span><span className="set-chev"><Icon name="chev" /></span>
        </button>
      </div>
    </div>
  }
  if (id) {
    if (!d && !q.data && q.error) return <DetailError retry={q.refetch} loading={q.loading} standalone={standalone} />
    if (r) return <RemovedDetail r={r} standalone={standalone} />
    if (!d) return <DetailSkel />
    return <Detail d={d} mine={id === me} standalone={standalone} />
  }
  return (
    <div className="page-inner settings dev-overview">
      {standalone
        ? <div className="cn-head"><h1 className="t-page-title">{t('设备')}</h1></div>
        : <Head title={t('设备')} to={() => router.back({ page: 'settings' })} />}
      {!q.data && q.error ? (
        <DeviceLoadError retry={q.refetch} loading={q.loading} />
      ) : (
        <>
          {typeof q.data?.orchestration_unlimited === 'boolean' && <UnlimitedStrip enabled={q.data.orchestration_unlimited} />}
          {q.data && (q.data.host ? <HostCard host={q.data.host} standalone={standalone} /> : <RunnerCard />)}
          {q.data?.unassigned_tasks?.length ? <TaskBlock title={t('等待分配的任务')} tasks={q.data.unassigned_tasks} /> : null}
          {!standalone && <MigrationConflict />}
          <h2 className="t-section">{t('本设备')}</h2>
          <div className="dev-grid">{!q.data && q.loading ? <div className="list-rows sq set-group"><SkelRow /></div> : <DeviceCard d={mine} mine standalone={standalone} />}</div>
          <LogoutRows othersCount={others.length} />
          {shellCan('keep_awake') && <KeepAwakeRow />}
          {shellCan('login_item') && <LoginItemRow />}
          <h2 className="t-section">{t('其他设备')}</h2>
          <div className="dev-grid">
            {!q.data && q.loading ? <div className="list-rows sq set-group"><SkelRow /></div> : recentPrimary.length ? recentPrimary.map((d) => <DeviceCard key={d.node_id} d={d} mine={false} standalone={standalone} />) : <div className="list-rows sq set-group"><div className="set-row dev-none t-body">{t(stale.length ? '最近 30 天没有其他设备在线' : '没有其他设备')}</div></div>}
          </div>
          {recentFolded.length > 0 && <div className="dev-stale-list">{recentFolded.map((group) => (
            <details key={`dup-${group.name}`} className="dev-stale-group">
              <summary><span>{group.name}</span><span className="t-caption dev-muted">{t('另有 {0} 条同名离线记录', group.devices.length)}</span></summary>
              <div className="dev-grid">{group.devices.map((d) => <DeviceCard key={d.node_id} d={d} mine={false} standalone={standalone} />)}</div>
            </details>
          ))}</div>}
          {stale.length > 0 && <>
            <h2 className="t-section">{t('30 天以上未在线')}</h2>
            <div className="dev-stale-list">{staleGroups.map((group) => group.devices.length > 1 && group.name
              ? <details key={group.name} className="dev-stale-group">
                <summary><span>{group.name}</span><span className="t-caption dev-muted">{t('另有 {0} 条同名离线记录', group.devices.length)}</span></summary>
                <div className="dev-grid">{group.devices.map((d) => <DeviceCard key={d.node_id} d={d} mine={false} standalone={standalone} />)}</div>
              </details>
              : group.devices.map((d) => <DeviceCard key={d.node_id} d={d} mine={false} standalone={standalone} />))}</div>
          </>}
          {removed.length > 0 && <>
            <h2 className="t-section">{t('已移除的设备')}</h2>
            <div className="list-rows sq set-group">{removed.map((x) => <RemovedRow key={x.node_id} r={x} standalone={standalone} />)}</div>
          </>}
          <div className="list-rows sq set-group">
            <button className="set-row dev-row" onClick={() => setAddPhone(true)}><Icon name="plus" size={20} /><span className="grow t-body">{t('添加手机或电脑')}</span><span className="set-chev"><Icon name="chev" /></span></button>
          </div>
          <LoginEvents />
          {addPhone && <AddPhone known={[me, ...others.map((x) => x.node_id)]} onClose={() => setAddPhone(false)} />}
          <PhoneTasks />
          {!standalone && <RemoteAccess />}
          {!standalone && <NetworkMode />}
        </>
      )}
    </div>
  )
}

/** Core devices.pairing.create 回的 reachability（core/src/pam/entry/nodes_rpc.py `_reachability`）：三条线路各自的地址和**真实**状态。
 *  lan 含 tailnet 入口（Core 把 kind=tailscale 也算局域网可达）；public 只有 https 公网入口；
 *  relay.state = disabled（这台电脑没开通道）/ connecting（名册里登记了中继、链路还没握上手）/ connected / error（连过但出错，error 里是错误码）。
 *  端上照它说话，不再拿 roster.kind 猜「远程能不能连」——中继只登记了地址并不等于通道通了（P1）。 */
export type RelayState = 'disabled' | 'connecting' | 'connected' | 'error'
export type PairingReachability = {
  lan?: string[]
  public?: string[]
  relay?: { url?: string; connected?: boolean; state?: RelayState; error?: string }
}

type Pairing = { token: string; expires_in: number; link: string; roster: { url: string; kind?: string }[]
  /** 名册里有 https:// 入口时 Core 另外给一条通用链接 <https_entry>#join=<b64u>（H5 直接打开，web 与 Shell / Android 同一份） */
  web_link?: string
  /** 三条线路的真实可用状况（P1）：lan / public 名册 + 中继的真实状态。新 Core 一定有；旧 Core 没有，端上退回按名册猜 */
  reachability?: PairingReachability
  /** 旧 Core 兜底字段（新 Core 改用 no_reachable_entry 在签发前就拦住，不再回这个）：名册里全是本机回环，别的设备照它连只会连到自己那台机器 */
  loopback_only?: boolean }
/** 画进二维码的链接：默认就是更紧凑、全端通用的 p.link（familiar://join#…，187 字符的 base64 载荷，扫起来比 https 写法稳）。
 *  web_link 只在 Core 给了真实非中继地址时作为下方「网页打开链接」的可选辅助，不再挤进二维码。 */
export const pairLink = (p: Pairing | null): string => p?.link || ''

/** 「网页打开链接」那一条辅助链接：中继地址（<relay>/h/<host>#join=…）扫进二维码只会更长更糊，也不适合手抄，直接不给 */
export const auxWebLink = (p: Pairing | null): string => {
  const w = p?.web_link ?? ''
  return w && w !== p?.link && !isRelayUrl(w) ? w : ''
}

/** 剩余有效期：≥ 1 小时说「X 小时 Y 分」（1 天有效期原来一律按分钟拼成 mm:ss，一天会显示成一串分钟数），不足 1 小时说 mm:ss */
export function fmtRemaining(sec: number): string {
  const s = Math.max(0, Math.floor(sec))
  if (s >= 3600) return t('{0} 小时 {1} 分', Math.floor(s / 3600), Math.floor((s % 3600) / 60))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

/** 这条加入链接现在能被哪些设备用上：同 Wi-Fi（reachability.lan 非空）+ 远程跨网（reachability.public 非空 **或** 中继真的连着） */
export type Reachability = 'both' | 'lan' | 'remote' | 'none'
/** 真实字段优先（Core `reachability`）。中继只在名册里登记了地址、链路还没握上（state=connecting / disabled）**不算**远程就绪：
 *  那种情况由 relayNoticeOf 分开说（connecting 说「准备中」，disabled 只说「打开通道」）。旧 Core 没有 reachability 时才退回按名册 kind 猜（那时也只有这一条线索）。 */
export function reachabilityOf(p: Pairing | null): Reachability {
  if (!p) return 'none'
  const r = p.reachability
  const kinds = (p.roster ?? []).map((x) => x.kind ?? '')
  const lan = r ? (r.lan ?? []).length > 0 : kinds.some((k) => k === 'lan' || k === 'local' || k === 'tailscale')
  const remote = r
    ? (r.public ?? []).length > 0 || r.relay?.connected === true
    : kinds.some((k) => k === 'public' || k === 'relay')
  return lan && remote ? 'both' : lan ? 'lan' : remote ? 'remote' : 'none'
}
export type RelayNotice = 'preparing' | 'disabled' | 'error'
/** 远程那一栏此刻的真实状况（终审 P1：disabled 原来被折成 preparing，纯局域网 / 关中继的场景永远显示「远程连接准备中…」，
 *  和下面 RelayOptIn 的「通道关着，打开后…」互相打架）：
 *  - connecting（名册里登记了中继、链路还没握上手）→ 'preparing'，说「远程连接准备中…」；
 *  - disabled（这台电脑压根没开通道）→ 'disabled'：**不**说「准备中」，只把 RelayOptIn（打开通道）摆出来；
 *  - error（握手过但出错）→ 'error'，说「出错」，并把 RelayOptIn 摆出来。
 *  已经就绪（public 入口在 / 中继 connected）返回 null——不重复说一句已经成了的话。旧 Core 没有这一栏，返回 null 不编状态。 */
export function relayNoticeOf(p: Pairing | null): RelayNotice | null {
  const r = p?.reachability
  if (!r) return null
  if ((r.public ?? []).length > 0 || r.relay?.connected === true) return null
  if (r.relay?.state === 'error') return 'error'
  if (r.relay?.state === 'connecting') return 'preparing'
  if (r.relay?.state === 'disabled') return 'disabled'
  return null
}
/** devices.pairing.create 失败时算哪一类（终审 P1）：relay_connecting = 远程通道正在握手中（Core nodes_rpc.py 回这个码 + retry_after_s=3），
 *  不是失败——照实说「远程连接准备中…」，别落到那句通用「没能生成，请稍后再试」；too_many 是待用链接堆满了。 */
export type PairFail = 'relay_connecting' | 'too_many' | 'other'
export function pairFailOf(e: unknown): PairFail {
  const code = (e as { code?: string } | null)?.code
  if (code === 'relay_connecting') return 'relay_connecting'
  return code === 'too_many' ? 'too_many' : 'other'
}
/** network.updated 的 payload 带不带 lan（Core entry/gateway.py：局域网地址变了广播 {"mode":…,"lan":[...]}）：
 *  带 lan 就是「这台电脑的局域网地址变了」——那天换 Wi-Fi / 插拔网线后，码里还是旧 LAN IP，必须重新生成（终审 P1）。 */
export const lanChanged = (e: { payload?: { lan?: unknown } } | null | undefined): boolean =>
  !!e?.payload && typeof e.payload === 'object' && 'lan' in e.payload
/** network.updated 到达时要不要静默重生成二维码：带 lan 的（局域网地址变了）、远程还没就绪、或当前一条入口都没有 */
export const pairingRefreshNeeded = (e: { payload?: { lan?: unknown } } | null | undefined, needRemote: boolean, noEntry: boolean): boolean =>
  lanChanged(e) || needRemote || noEntry
/** 一条别的设备连得上的入口都没有：新 Core 在签发前就用 no_reachable_entry 拦住（这时根本没有 pairing）；
 *  这里兜住旧 Core 的 loopback_only 与「名册全是本机回环」的竞态，别画一张谁也扫不通的码。 */
export function noEntryAtAll(p: Pairing | null): boolean {
  if (!p) return false
  const r = p.reachability
  if (r) return !(r.lan ?? []).length && !(r.public ?? []).length && !r.relay?.url
  if (p.loopback_only === true) return true
  return !!p.roster?.length && p.roster.every((x) => x.kind === 'local')
}
export function reachabilityText(r: Reachability): string {
  if (r === 'both') return t('同 Wi-Fi 直连已就绪 · 远程跨网已就绪')
  if (r === 'lan') return t('同 Wi-Fi 直连已就绪')
  if (r === 'remote') return t('远程跨网已就绪')
  return t('准备中…')
}

/** 页顶 Agent Computer 状态卡：这套 Familiar 现在跑在哪台机器上。
 *  主按钮进 #/settings?p=own-machine 换主机（那边的区 3 顺手把记忆与聊天搬过去）。
 *  外部主机没握上时按连接状态分两档：那台电脑自己不在（合盖 / 关机）照实说，只有本机断网才说「网络错误」（D11）——
 *  一句笼统的网络错会让人去查自己的 Wi-Fi，而真正没上线的是那台笔记本。 */
export function RunnerCard() {
  const conn = useConn()
  const r = useRunner(useCore(), conn, customEntry())
  // 旧服务端没有机器名时显示连接入口，回环转发也不据此推断为本机。
  const endpoint = r.k === 'external' && !r.name && URL.canParse(r.url) ? new URL(r.url).host : ''
  return (
    <>
      <h2 className="t-section">{t('Agent Computer')}</h2>
      <div className="list-rows sq set-group">
        <div className="set-row dev-row">
          <Icon name="monitor" size={20} />
          <span className="grow dev-text">
            <span className="t-body">{runnerTitle(r)}</span>
            <span className="t-caption dev-sub">{runnerSub(r.k === 'external' && endpoint ? { ...r, name: endpoint } : r)}</span>
          </span>
          <button className="btn sm" onClick={() => go('settings', { p: 'own-machine' })}>{t('切换设备 ›')}</button>
        </div>
      </div>
    </>
  )
}

/** 「保持这台电脑常开」：这台电脑在跑 Familiar（自己当主机）时才显示，放在「本设备」下面。默认开、不问；拨了交壳写开关，
 *  真正拦着系统空闲睡眠的是这台电脑上的 Familiar 服务自己（Mac run_core.sh、Windows core-keeper.ts），退出 Familiar 也照样不睡，关掉几秒内停。 */
function KeepAwakeRow() {
  const [st, setSt] = useState<KeepAwakeState | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let live = true
    void keepAwakeGet().then((s) => { if (live) setSt(s) })
    return () => { live = false }
  }, [])
  if (!st?.hosting) return null
  const label = t('保持这台电脑常开，让 Familiar 一直在线')
  const toggle = async () => {
    if (busy) return
    setBusy(true)
    const r = await keepAwakeSet(!st.on)
    setBusy(false)
    if (r) setSt(r)
  }
  return (
    <div className="list-rows sq set-group">
      <div className="set-row">
        <span className="grow t-body">{label}</span>
        <Switch on={st.on} label={label} disabled={busy} onChange={toggle} />
      </div>
    </div>
  )
}

/** 「开机自启」：和「保持常开」一样只在这台电脑自己当主机时显示。默认开、不问（壳第一次运行就登记了）；关掉壳移除开机登记，开回去重新登记。
 *  关掉后开机不会自己起来，要用时自己打开 Familiar。 */
function LoginItemRow() {
  const [st, setSt] = useState<KeepAwakeState | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let live = true
    void loginItemGet().then((s) => { if (live) setSt(s) })
    return () => { live = false }
  }, [])
  if (!st?.hosting) return null
  const label = t('开机自启')
  const toggle = async () => {
    if (busy) return
    setBusy(true)
    const r = await loginItemSet(!st.on)
    setBusy(false)
    if (r) setSt(r)
    if (!r?.ok) toast(t('没能保存，请再试一次'), { tone: 'bad' })
  }
  return (
    <div className="list-rows sq set-group">
      <div className="set-row">
        <span className="grow t-body">{label}</span>
        <Switch on={st.on} label={label} disabled={busy} onChange={toggle} />
      </div>
    </div>
  )
}

/** 「添加手机」：devices.pairing.create 出一次性加入链接（1 天、用一次），画成二维码 + 可复制的「设备加入链接」`familiar://join#…`。
 *  链接里只有令牌、这台 Core 当前名册和公钥（Core 生成，端上不加地址）。
 *  P0-2：二维码默认编码更紧凑的 p.link（familiar://join#…）；Core 给了真实非中继的 web_link 时，只在下方多一条可选的「网页打开链接」。
 *  P0-4：按 Core 回的 reachability 说话——局域网名册非空说「同 Wi-Fi 直连已就绪」，公网入口在或中继真连着说「远程跨网已就绪」；
 *  中继只是登记了地址、还没握上手（connecting）说「远程连接准备中…」；这台电脑压根没开通道（disabled）只摆 RelayOptIn、不说「准备中」；
 *  握手出错（error）说「远程连接出错（点下面打开通道）」并给 RelayOptIn。Core 回 relay_connecting 时只说「远程连接准备中…」，不显示「正在生成…」。
 *  network.updated 到达时静默重生成：中继刚连上（带完整线路）、或带着新 lan 列表（换 Wi-Fi 后旧 LAN IP 的码要换掉）都算。
 *  no_reachable_entry / 名册只有回环地址：阻断画码，说清要先连 Wi-Fi 或打开通道（RelayOptIn，开成功自动重生成）。
 *  这个链接只给用户自己的设备用，不能当算力口令发给朋友（P2-2 术语铁律）。
 *  新设备连上（devices.updated connected，node_id 不在打开时的列表里）就关掉并提示；令牌不进路由、不进 localStorage。 */
export function AddPhone({ known, onClose }: { known: string[]; onClose: () => void }) {
  const c = useCore()
  const [p, setP] = useState<Pairing | null>(null)
  const [err, setErr] = useState<string | null>(null)
  /** 这台电脑自己就是 Agent Computer（壳的 keep_awake.get：hosting）时，加入码旁边得先说清合盖 / 关机的后果：
   *  笔记本当常开主机（solo）合盖就睡，手机上这时是「离线」而不是网坏了 */
  const [hosting, setHosting] = useState(false)
  useEffect(() => { let live = true; void keepAwakeGet().then((s) => { if (live) setHosting(!!s?.hosting) }); return () => { live = false } }, [])
  /** 剩余秒数由**绝对截止时间**算（P2）：以前每秒 setLeft(x - 1)，标签页切到后台 / 电脑睡眠后定时器被节流，
   *  回到前台时倒计时还停在旧数上（真过期了却显示还剩十几分钟）。deadline = 签发时刻 + expires_in，left 永远是 deadline - now。 */
  const deadline = useRef(0)
  const [left, setLeft] = useState(0)
  const syncLeft = () => setLeft(deadline.current ? Math.max(0, Math.ceil((deadline.current - Date.now()) / 1000)) : 0)
  /** Core 说「一条能让别的设备连上的入口都没有」（no_reachable_entry）：这时画出来的码谁也扫不通，不画 */
  const [noEntry, setNoEntry] = useState(false)
  /** Core 说「远程通道正在握手中」（relay_connecting + retry_after_s=3，core nodes_rpc.py）：
   *  这不是失败，也不能同时显示「正在生成…」（终审 P1）——只说「远程连接准备中…」，network.updated 到了自动重来 */
  const [relayWait, setRelayWait] = useState(false)
  const making = useRef(false)
  /** 静默自动重生成的次数（network.updated 可能连着来几条；Core 每次 create 都新出一条一次性令牌，刷多了会撞 too_many） */
  const autoRefresh = useRef(0)
  const make = async (silent = false) => {
    if (making.current) return
    making.current = true
    if (!silent) { setErr(null); setP(null); setRelayWait(false); autoRefresh.current = 0 }
    try {
      const r = await c.request<Pairing>('devices.pairing.create')
      setP(r); setErr(null); deadline.current = Date.now() + r.expires_in * 1000; syncLeft(); setNoEntry(false); setRelayWait(false)
    } catch (e) {
      const fail = pairFailOf(e)
      if (fail === 'relay_connecting') { setRelayWait(true); setP(null); setErr(null); setNoEntry(false) }
      else if ((e as any)?.code === 'no_reachable_entry') { setNoEntry(true); setP(null); setErr(null); setRelayWait(false) }
      else { setRelayWait(false); setP(null); setNoEntry(false); setErr(fail === 'too_many' ? t('待使用的加入链接太多，等几分钟再试。') : t('没能生成，请稍后再试')) }
    } finally { making.current = false }
  }
  useEffect(() => { void make() }, []) // eslint-disable-line react-hooks/exhaustive-deps
  // 每秒按真实时间重算一次；回到前台（visibilitychange）立刻再算一遍——后台被节流掉的那几秒不能靠「每秒 -1」补
  useEffect(() => {
    if (!p) return
    const tick = () => syncLeft()
    tick()
    const id = setInterval(tick, 1000)
    const onVisible = () => { if (document.visibilityState !== 'hidden') syncLeft() }
    document.addEventListener('visibilitychange', onVisible)
    return () => { clearInterval(id); document.removeEventListener('visibilitychange', onVisible) }
  }, [p]) // eslint-disable-line react-hooks/exhaustive-deps
  useEvents(['devices.updated'], (e) => {
    if (p && e.payload?.change === 'connected' && !known.includes(e.payload?.node_id)) { toast(t('新设备已接入'), { tone: 'ok' }); onClose() }
  })
  // 打开时中继还在连（码里只有局域网入口），随后 network.updated 说它通了：静默重生成一条带完整线路的码。
  // 名册已经齐全、或还在等生成时不重来（Core 每次 create 都新出一条一次性令牌，白刷会把待用链接堆到 too_many）。
  // 另外：**任何带 lan 的 network.updated 都要重生成**（终审 P1）——换 Wi-Fi / 插拔网线后局域网地址变了，
  // 只在 needRemote 时刷会让旧 LAN IP 的码一直挂在屏幕上，别人的设备照着扫根本连不上（800 ms 去抖 + 最多 3 次）。
  const reach = reachabilityOf(p)
  const relayNotice = relayNoticeOf(p)
  const needRemote = !!p && (noEntry || reach === 'lan' || reach === 'none' || !!relayNotice)
  const refreshTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEvents(['network.updated'], (e) => {
    if (!pairingRefreshNeeded(e, needRemote || relayWait, noEntry) || autoRefresh.current >= 3) return
    if (refreshTimer.current) clearTimeout(refreshTimer.current)
    refreshTimer.current = setTimeout(() => { refreshTimer.current = null; autoRefresh.current += 1; void make(true) }, 800)
  })
  useEffect(() => () => { if (refreshTimer.current) clearTimeout(refreshTimer.current) }, [])
  const expired = !!p && left <= 0
  // 一条别的设备连得上的入口都没有（no_reachable_entry / 旧 Core 的 loopback_only）：复制出去别的设备也连不上，不画码
  const blocked = noEntry || noEntryAtAll(p)
  const showJoinHelp = !blocked && !expired && !err && !relayWait
  const aux = auxWebLink(p)
  /** 复制 + 一句成功提示（提示文案由调用处用 t('…') 给字面量：t(变量) 在英文构建里替换不了） */
  const copyText = (text: string, ok: string) => copyNow(text).then(() => toast(ok, { tone: 'ok' })).catch(() => toast(t('复制失败'), { tone: 'bad' }))
  return (
    <Dialog title={t('添加手机或电脑')} variant="dev-pairing" onClose={onClose}>
      <div className="qr-block">
        {err ? <p className="t-body dev-muted" role="alert">{err}</p> : blocked || relayWait ? null : <Qr text={pairLink(p)} size={360} dim={expired} />}
        {/* relay_connecting：Core 还在握远程通道，这一句顶掉「正在生成…」（两句同时出现会让人以为卡住了，终审 P1） */}
        <span className="t-caption dev-muted">{!p
          ? (noEntry ? t('Agent Computer 暂时无法接受其他设备连接') : relayWait ? t('远程连接准备中…') : err ? '' : t('正在生成…'))
          : blocked ? t('Agent Computer 可连接后会自动生成二维码') : expired ? t('二维码已过期') : t('{0}内有效，只能用一次', fmtRemaining(left))}</span>
        {p && !expired && !blocked && <span className="t-caption dev-muted dev-reach" role="status">{reachabilityText(reach)}</span>}
        {/* disabled（这台电脑没开通道）不说「准备中」：只把那句「打开通道」交给下面的 RelayOptIn，不然两句话互相打架（终审 P1） */}
        {p && !expired && !blocked && (relayNotice === 'preparing' || relayNotice === 'error') && (
          <span className={relayNotice === 'error' ? 't-caption dev-warn' : 't-caption dev-muted'} role="status">
            {relayNotice === 'error' ? t('远程连接出错（点下面打开通道）') : t('远程连接准备中…')}
          </span>
        )}
      </div>
      {showJoinHelp && (
        <p className="t-caption dev-muted dev-pair-note">{t('设备加入链接仅供自己的设备使用，有效期最长 1 天。')}</p>
      )}
      {/* 这台电脑自己就是 Agent Computer：先把合盖 / 关机的后果说在前面（solo 笔记本不然会以为「手机连不上」是坏了） */}
      {showJoinHelp && hosting && (
        <p className="t-caption dev-muted">{t('Agent Computer 合盖或关机时，手机会暂时离线。Agent Computer 恢复后会自动重连。')}</p>
      )}
      {blocked && <>
        <p className="t-caption dev-warn">{noEntry
          ? t('请为 Agent Computer 开启局域网或远程通道，二维码会自动更新。')
          : t('Agent Computer 还没有对外地址，其他网络上的设备暂时无法加入。')}</p>
        {/* D9：不再只给一句「去打开通道」——局域网 / 远程通道两个开关就在这一页，开完自动刷二维码 */}
        <NoEntryFix onEnabled={() => void make()} />
      </>}
      {/* 中继还在连（preparing）/ 连过但出错（error）/ 压根没开（disabled）：说明一句，并把「打开通道」的入口摆在下面
          （RelayOptIn 自己判断能不能在这里改） */}
      {!blocked && !expired && p && relayNotice && <RelayOptIn onEnabled={() => void make()} />}
      {!blocked && (p || relayWait || err) && <div className="row dev-actions">
        {p && !expired && <button className="btn primary" disabled={!pairLink(p)}
          onClick={() => copyText(pairLink(p), t('已复制加入链接，发到你自己的新设备上粘贴进 Familiar'))}><Icon name="copy" size={16} />{t('复制加入链接')}</button>}
        {relayWait
          ? <button className="btn primary" onClick={() => void make()}>{t('再试一次')}</button>
          : (expired || err) && <button className="btn primary" onClick={() => void make()}>{t('再生成一个')}</button>}
      </div>}
      {showJoinHelp && (
        <details className="dev-steps">
          <summary>{t('如何扫码加入？')}<Icon name="expand" size={16} /></summary>
          <p className="t-caption">{t('在新设备打开 Familiar，点「扫码」对准上面的二维码；二维码是截图发过去的，在扫码页点「相册」也能识别')}</p>
          {/* 二维码只放短载荷 pairLink(p)（BUG-30/31）：网页写法只在这里当一句地址放着，不另占一个按钮 */}
          {aux && <p className="t-caption dev-muted">{t('也可以在新设备的浏览器里直接打开：{0}', aux)}</p>}
          <p className="t-caption dev-dl">{t('还没装？用手机浏览器打开')} <a href={downloadUrl(lang)} target="_blank" rel="noreferrer">{downloadHref().replace(/^https?:\/\//, '')}</a></p>
        </details>
      )}
    </Dialog>
  )
}

type Relay = { relay_url: string; managed: boolean; configured: boolean; suggested: string; connected: boolean; available?: boolean; source?: 'file' | 'default'; error?: string; custom?: string; custom_key?: boolean }

/** 联网方式（relay.get / relay.enable / relay.disable / relay.custom.set，Core self_relay.py）。
 *  Core 默认自动接上官方连接服务（没配公网入口、用户没关过时），这里给「局域网和公网 / 只用局域网」单选组。
 *  自建地址收在「高级」：填了立刻写进 Core 的 familiar.env（唯一来源，没有别的层）并重新连、验证，连不上就还原、说原因；留空 = 删掉这一行，用默认的。
 *  配置文件管着连接、或有自己的 https 入口时（available=false）不显示，交给 NetworkMode。 */
export const RELAY_ERRORS: Record<string, string> = {
  bad_request: t('地址要写成 https://域名'),
  relay_unreachable: t('连不上这个地址，检查地址和网络后再试。'),
  relay_refused: t('这个地址没有接受连接，检查地址和访问口令。'),
  relay_claimed: t('Agent Computer 已使用这个地址，请换一个。'),
  configured: t('请在 Agent Computer 上修改连接设置。'),
}
export const relayErrorText = (e: unknown) => {
  const code = (e as { code?: string } | null)?.code
  return code && Object.hasOwn(RELAY_ERRORS, code) ? RELAY_ERRORS[code] : t('连接失败，请稍后重试。')
}

function useRelay() {
  const c = useCore()
  const q = useQuery<Relay>('relay.get', {}, ['network.updated'])
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const run = async (f: () => Promise<unknown>, onErr: (e: unknown) => string = relayErrorText) => {
    setBusy(true); setErr('')
    try { await f(); toast(t('已保存'), { tone: 'ok' }); return true } catch (e) { setErr(onErr(e)); return false } finally { setBusy(false) }
  }
  const set = (on: boolean) => run(() => c.request(on ? 'relay.enable' : 'relay.disable', on ? { relay_url: q.data?.suggested || '' } : {}),
    (e) => ((e as any)?.code === 'relay_unreachable' ? t('现在连不上，检查网络后再试。') : relayErrorText(e)))
  /** 存自建地址（空 = 回到默认）；key 只在填了或要清掉时传。写的是 Core 的 familiar.env，网页端自己不另存一份 */
  const saveCustom = (url: string, key?: string) => run(async () => {
    await c.request<Relay>('relay.custom.set', key === undefined ? { url: url.trim() } : { url: url.trim(), key: key.trim() })
  })
  return { r: q.data, busy, err, set, saveCustom }
}

/** 这台电脑的联网方式是否由 RemoteAccess 接管：中继能由用户开关，且不是配置文件管着。
 *  NetworkMode 同屏时靠它让位，避免两个「联网方式」区块同时出现。 */
export function relayControlsHere(r: Relay | null | undefined): boolean {
  return !!r && r.available !== false && !r.configured
}

export function RemoteAccess() {
  const { r, busy, err, set, saveCustom } = useRelay()
  const [adv, setAdv] = useState(false)
  const [url, setUrl] = useState<string | null>(null)
  const [key, setKey] = useState('')
  if (!r || !relayControlsHere(r)) return null
  const on = !!r.relay_url
  const cur = url ?? r.custom ?? ''
  const changed = cur.trim() !== (r.custom ?? '') || !!key.trim()
  const choosePublic = () => { if (busy || on) return; void set(true) }
  const chooseLan = () => { if (busy || !on) return; void set(false) }
  return (
    <>
      <h2 className="t-section net-title">{t('联网方式')}</h2>
      <div className="list-rows sq set-group" role="radiogroup" aria-label={t('联网方式')}>
        <button type="button" className="set-row net-opt" role="radio" aria-checked={on} disabled={busy} onClick={choosePublic}>
          <RadioMark on={on} />
          <span className="grow dev-text">
            <span className="t-body">{t('局域网和公网')}</span>
            {on && <span className="t-caption dev-sub">{relayStatusLine(on, r.connected)}</span>}
          </span>
        </button>
        <button type="button" className="set-row net-opt" role="radio" aria-checked={!on} disabled={busy} onClick={chooseLan}>
          <RadioMark on={!on} />
          <span className="grow t-body">{t('只用局域网')}</span>
        </button>
      </div>
      {err && <p className="t-caption dev-warn">{err}</p>}
      <button className="btn ghost sm" aria-expanded={adv} onClick={() => setAdv(!adv)}>{t('高级')}</button>
      {adv && (
        <>
          <p className="t-caption dev-muted">{r.error ? relayErrorText({ code: r.error }) : t('自建连接地址：填你自己搭的服务地址，保存后马上改用它；留空就用默认的。')}</p>
          <div className="row dev-actions">
            <input className="form-input grow" placeholder="https://" value={cur} disabled={busy} autoCapitalize="none" autoCorrect="off" spellCheck={false}
              aria-label={t('自建连接地址')} onChange={(e) => setUrl(e.target.value)} />
            <button className="btn" disabled={busy || !changed} onClick={() => void saveCustom(cur, key.trim() ? key : undefined).then((ok) => { if (ok) { setUrl(null); setKey('') } })}>{t('保存')}</button>
            {!!r.custom && <button className="btn ghost" disabled={busy} onClick={() => void saveCustom('', '').then((ok) => { if (ok) { setUrl(null); setKey('') } })}>{t('恢复默认')}</button>}
          </div>
          <div className="row dev-actions">
            <input className="form-input grow" type="password" placeholder={r.custom_key ? t('访问口令（已设置，不改就留空）') : t('访问口令（没有就留空）')} value={key} disabled={busy}
              autoCapitalize="none" autoCorrect="off" spellCheck={false} aria-label={t('访问口令')} onChange={(e) => setKey(e.target.value)} />
          </div>
        </>
      )}
    </>
  )
}

/** 「添加手机」里还没有对外地址时：说明一句 + 打开通道的入口；打开后重新生成二维码（带上新地址）。
 *  连接已由配置文件管着 / 自己填过地址 / 通道本来就开着（available=false、configured、relay_url）时不显示开关，只照实说
 *  「这里改不了、得在那台电脑上改」——旧指引会把人推去别处，已经过期：
 *  那两个开关现在就在这一页（NoEntryFix / 本组件的按钮），改不了的情况也不该再把人指去别处。 */
function RelayOptIn({ onEnabled }: { onEnabled: () => void }) {
  const { r, busy, err, set } = useRelay()
  if (!r) return null
  if (r.available === false || r.configured || r.relay_url) return (
    <p className="t-caption dev-warn">{t('远程通道由 Agent Computer 自己管着（配置文件或自填地址），这里改不了；在那台电脑上改好以后，上面的二维码会自动换一张。')}</p>
  )
  return (
    <div className="dev-relay">
      <p className="t-caption dev-warn">{t('「局域网和公网」已关闭，手机无法从其他网络连接 Agent Computer。开启后二维码会自动更新。')}</p>
      <div className="row dev-actions">
        <button className="btn primary" disabled={busy} onClick={() => void set(true).then((ok) => { if (ok) onEnabled() })}>{t('打开通道')}</button>
      </div>
      {err && <p className="t-caption dev-warn">{err}</p>}
    </div>
  )
}

type Net = { mode: 'public' | 'lan'; public_available: boolean; via_public: boolean }

/** WP-2（修 D9）：Core 回 no_reachable_entry —— 一条别的设备连得上的入口都没有，二维码谁也扫不通。
 *  以前这里只有一句「先连同一个 Wi-Fi，或去打开通道」，开关却在别的页面。现在页内直给两条：
 *  ① 局域网：联网方式被设成「只用局域网」时，别的设备经公网 / 远程通道一律连不上（network.get / network.set）；
 *  ② 远程通道：直接复用既有的 RelayOptIn（relay.get / relay.enable，局域网和公网），不复制第二套开关。
 *  任何一个开关成功后立刻重生成二维码；打开期间 Core 发 network.updated，上面那个监听也会自动刷（不需要用户再点一次）。 */
function NoEntryFix({ onEnabled }: { onEnabled: () => void }) {
  const c = useCore()
  const q = useQuery<Net>('network.get', {}, ['network.updated'])
  const [lanBusy, setLanBusy] = useState(false)
  const [lanErr, setLanErr] = useState('')
  const lanOnly = q.data?.mode === 'lan'
  const toPublic = async () => {
    setLanBusy(true); setLanErr('')
    try { await c.request('network.set', { mode: 'public' }); toast(t('已保存'), { tone: 'ok' }); onEnabled() }
    catch { setLanErr(t('没能保存，请稍后再试')) } finally { setLanBusy(false) }
  }
  return (
    <>
      <div className="list-rows sq set-group">
        <div className="set-row dev-row">
          <span className="grow dev-text"><span className="t-body">{t('局域网')}</span>
            <span className="t-caption dev-sub">{lanOnly
              ? t('Agent Computer 仅允许同一局域网内的设备连接。')
              : t('在同一个 Wi-Fi 里就能连上；换 Wi-Fi 或插拔网线后，上面的二维码会自动换一张新的。')}</span></span>
          {lanOnly
            ? <button className="btn sm" disabled={lanBusy} onClick={() => void toPublic()}>{t('改成局域网和公网')}</button>
            : <span className="chip ok">{t('已打开')}</span>}
        </div>
        {lanErr && <p className="t-caption dev-warn">{lanErr}</p>}
      </div>
      {/* 远程通道继续用既有的 RelayOptIn（relay.get / relay.enable；被配置文件管着 / 自己填过地址时它自己会改成一句指引），
          开着它这里不重复摆第二个开关 */}
      <RelayOptIn onEnabled={onEnabled} />
    </>
  )
}

/** 联网方式：只局域网（完全不经公网） / 局域网 + 公网（默认）。从公网连着时切到只局域网会马上断开，先确认。
 *  放在设备页「其他设备」下面：用户 11-01 定要普通用户能看到能选（规格 unknowns 10） */

export function NetworkMode() {
  const c = useCore()
  const q = useQuery<Net>('network.get', {}, ['network.updated'])
  const rq = useQuery<Relay>('relay.get', {}, ['network.updated'])
  const [ask, setAsk] = useState(false)
  const n = q.data
  if (relayControlsHere(rq.data)) return null
  if (!n || (!n.public_available && n.mode === 'public')) return null
  const set = async (mode: Net['mode']) => {
    try { await c.request('network.set', { mode }); toast(t('已保存'), { tone: 'ok' }) } catch { toast(t('没能保存，请稍后再试'), { tone: 'bad' }) }
  }
  const pick = (mode: Net['mode']) => { if (mode === n.mode) return; if (mode === 'lan') setAsk(true); else void set(mode) }
  const opt = (mode: Net['mode'], title: string) => (
    <button className="set-row net-opt" role="radio" aria-checked={n.mode === mode} onClick={() => pick(mode)}>
      <RadioMark on={n.mode === mode} />
      <span className="grow t-body">{title}</span>
    </button>
  )
  return (
    <>
      <h2 className="t-section net-title">{t('联网方式')} <span className="t-caption dev-muted">{t('已连接 · {0}', viaOf(c.session.base))}</span></h2>
      <div className="list-rows sq set-group" role="radiogroup" aria-label={t('联网方式')}>
        {opt('public', t('局域网和公网'))}
        {opt('lan', t('只用局域网'))}
      </div>
      {ask && (
        <Dialog title={t('只用局域网？')} onClose={() => setAsk(false)}>
          <p className="t-body">{n.via_public ? t('你现在是经公网连着的，切换后这台设备会马上断开，回到局域网才能再连上。') : t('切换后，不在这个局域网里的设备都会断开，回到局域网才能再连上。')}</p>
          <div className="row dev-actions">
            <button className="btn" onClick={() => setAsk(false)}>{t('取消')}</button>
            <button className="btn primary" onClick={() => { setAsk(false); void set('lan') }}>{t('只用局域网')}</button>
          </div>
        </Dialog>
      )}
    </>
  )
}

function backToDevices() { router.back({ page: 'settings', q: { p: 'devices' } }) }

function Head({ title, to }: { title: string; to: () => void }) {
  return (
    <div className="cn-head">
      <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={to}><Icon name="back" /></button>
      <h1 className="t-card-title dev-title" title={title}>{title}</h1>
      <span aria-hidden />
    </div>
  )
}

/** §3.6：详情无缓存加载中 / 将要回列表时的骨架（同 Android） */
function DetailSkel() {
  return (
    <div className="page-inner settings" aria-busy>
      <Head title={t('设备')} to={backToDevices} />
      <div className="list-rows sq set-group"><SkelRow /></div>
    </div>
  )
}

function DeviceLoadError({ retry, loading }: { retry: () => void; loading: boolean }) {
  return <div role="alert" className="dev-load-error">
    <span className="t-body dev-muted">{t('加载失败')}</span>
    <button className="btn" disabled={loading} onClick={retry}>{t('重试@@加载')}</button>
  </div>
}

function DetailError({ retry, loading, standalone }: { retry: () => void; loading: boolean; standalone: boolean }) {
  return (
    <div className="page-inner settings">
      <Head title={t('设备')} to={() => standalone ? router.back({ page: 'chat' }) : backToDevices()} />
      <DeviceLoadError retry={retry} loading={loading} />
    </div>
  )
}

function SkelRow() {
  return <div className="set-row dev-row" aria-hidden><i className="skel" style={{ width: 24, height: 24 }} /><span className="grow"><i className="skel" style={{ width: '40%' }} /><i className="skel" style={{ width: '25%' }} /></span></div>
}

function Status({ d, mine }: { d: Device | DeviceHostInfo; mine: boolean }) {
  const on = mine || d.online
  const via = on && ROUTE_LABEL[d.route || ('seen_route' in d && d.seen_route) || '']
  return <><i className={'dev-dot' + (on ? ' online' : ' offline')} aria-hidden />{on ? t('在线') : t('离线')}{via && ` · ${via}`}</>
}

function Row({ d, mine, standalone = false }: { d: Device; mine: boolean; standalone?: boolean }) {
  const behind = behindOf(d)
  return (
    <button className="set-row dev-row" onClick={() => standalone ? go('devices', { d: d.node_id }) : go('settings', { p: 'devices', d: d.node_id })}>
      <Icon name={iconOf(d)} size={20} />
      <span className="grow dev-text">
        <span className="t-body">{nameOf(d)}</span>
        <span className="t-caption dev-sub">{familyOf(d)}<Status d={d} mine={mine} /></span>
        {!mine && !d.online && !!d.last_seen_at && <span className="t-caption dev-muted">{t('上次在线 {0}', stamp(d.last_seen_at))}</span>}
        {behind && <span className="t-caption dev-behind">{behind}</span>}
      </span>
      <span className="set-chev"><Icon name="chev" /></span>
    </button>
  )
}

function hardwareItems(hardware: Device['hardware']) {
  return hardwareRows(hardware).map(({ label, value }) => {
    const gpu = label === t('显卡与显存')
    if (gpu) value = value.replaceAll(' GB / ', ` GB ${t('已用')} / `)
    if (label === t('芯片') && hardware?.cpu_cores != null) value = value.replace(/ (\S+)$/, '\u00a0$1')
    return <div key={label} className={gpu ? 'dev-hw-wide' : undefined}>
      <dt>{label}</dt>
      {gpu ? value.split('；').map((line, i) => (
        <dd key={i}>{line.split(' · ').map((part, j) => <span key={j}>{part}</span>)}</dd>
      )) : <dd>{value}</dd>}
    </div>
  })
}

function DeviceCard({ d, mine, standalone }: { d: Device; mine: boolean; standalone: boolean }) {
  const hardware = hardwareItems(d.hardware)
  return <article className="dev-card">
    <Row d={d} mine={mine} standalone={standalone} />
    {hardware.length > 0 && <section className="dev-card-section" aria-label={t('硬件配置')}>
      <h3>{t('硬件配置')}</h3><dl>{hardware}</dl>
    </section>}
    <DeviceActivity device={d} />
  </article>
}

function UnlimitedStrip({ enabled }: { enabled: boolean }) {
  return <section className="dev-unlimited">
    <span className="dev-unlimited-mark" aria-hidden>∞</span>
    <span className="grow"><strong>{enabled ? t('无限模式：开启') : t('无限模式：关闭')}</strong></span>
    <button className="btn sm" onClick={() => go('settings', { p: 'permissions' })}>{t('管理无限模式')}</button>
  </section>
}

function HostCard({ host, standalone }: { host: DeviceHostInfo; standalone: boolean }) {
  const hardware = hardwareItems(host.hardware)
  return <section className="dev-host">
    <div className="dev-host-head">
      <h2 className="dev-host-title">
        <button onClick={() => standalone ? go('devices', { view: 'host' }) : go('settings', { p: 'devices', view: 'host' })}>
          <span><small>{t('Agent Computer')}</small><span className="dev-status"><Status d={host} mine={false} /></span></span>
          <span>{host.name || t('运行中的 Agent Computer')}<Icon name="chev" size={16} /></span>
        </button>
      </h2>
      <span className="dev-host-actions">
        <button className="btn sm" onClick={() => go('settings', { p: 'own-machine' })}>{t('切换设备 ›')}</button>
      </span>
    </div>
    {hardware.length > 0 && <dl className="dev-host-specs">{hardware}</dl>}
    <DeviceActivity device={host} />
  </section>
}

function DeviceActivity({ device, detail = false }: { device: Device | DeviceHostInfo; detail?: boolean }) {
  const agents = device.agents ?? []
  // 设备总表还包含各助手卡片里已经列出的任务。
  const listed = new Map(agents.flatMap(agent => agent.tasks ?? []).map(task => [task.task_id, task]))
  const remaining = device.active_tasks?.filter(task => !listed.has(task.task_id)) ?? []
  const tasks = [...listed.values(), ...remaining]
  const running = device.running_tasks_count ?? tasks.filter(task => task.status === 'running').length
  const queued = device.queued_tasks_count ?? tasks.filter(task => task.status === 'queued').length
  const counts = running || queued ? <p className="dev-task-counts">{t('运行中 {0} 项 · 排队中 {1} 项', running, queued)}</p> : null
  return <>
    {agents.length > 0 ? <section className="dev-card-section dev-agents">
      <div className="dev-activity-heading">
        {detail ? <h2 className="t-section dev-detail-section">{t('协作助手')}</h2> : <h3>{t('协作助手')}</h3>}
        {counts}
      </div>
      <AgentBlock agents={agents} />
    </section> : counts}
    {remaining.length > 0 && <TaskBlock title={t('设备任务')} tasks={remaining} />}
  </>
}

function AgentBlock({ agents }: { agents: DeviceAgentInfo[] }) {
  return <div className="dev-agent-list">{agents.map((agent) => {
    const rawKind = (agent.kind || '').trim()
    const kindLow = rawKind.toLowerCase()
    const displayName = kindLow === 'subagent' && (!agent.name || agent.name.trim().toLowerCase() === 'subagent' || agent.name === '本机子任务')
      ? t('本机子任务')
      : (agent.name || rawKind)
    const nameLow = (displayName || '').trim().toLowerCase()
    const showKind = !!rawKind && kindLow !== 'subagent' && !nameLow.includes(kindLow)
    const isOffline = agent.status === 'offline'
    const active = agent.active ?? agent.tasks?.filter(task => task.status === 'running').length ?? 0
    const queued = agent.tasks?.filter(task => task.status === 'queued').length ?? 0
    const state = isOffline ? t('离线') : active > 0 ? t('运行中 {0}', active)
      : agent.status === 'running' ? t('运行中') : queued ? '' : agent.status === 'busy' ? t('忙碌') : t('空闲')
    const label = queued ? [state, t('排队中 {0}', queued)].filter(Boolean).join(' · ') : state
    return <article key={agent.id} className="dev-agent">
      <div className="dev-agent-head">
        <span><strong>{displayName}</strong>{showKind ? <small>{rawKind}</small> : null}</span>
        <span className="dev-agent-state">{label}</span>
      </div>
      {agent.tasks?.length ? <TaskBlock tasks={agent.tasks} /> : null}
    </article>
  })}</div>
}

function TaskBlock({ title, tasks }: { title?: string; tasks: DeviceAgentTask[] }) {
  return <section className="dev-card-section">{title && <h3>{title}</h3>}<ul className="dev-task-list">{tasks.map((task) => <li key={task.task_id}>
    <span><strong>{task.title || t('未命名任务')}</strong>{task.status === 'running' && taskTimestamp(task) && <small>{t('开始于 {0}', taskTimestamp(task))}</small>}</span>
    <span className="chip">{taskStatusText(task.status)}</span>
  </li>)}</ul></section>
}

function DeviceFacts({ device, mine = false }: { device: Device | DeviceHostInfo; mine?: boolean }) {
  const hardware = hardwareItems(device.hardware)
  const paired = 'node_id' in device
  const version = paired && versionOf(device, mine ? appVersion() : null)
  return <>
    <h2 className="t-section dev-detail-section">{hardware.length ? t('设备状态与硬件配置') : t('设备状态')}</h2>
    <div className="list-rows sq set-group">
      <div className="set-row dev-kv"><span className="t-body dev-key">{t('类型')}</span><span className="t-body grow">{paired ? familyOf(device) : t('Agent Computer')}</span></div>
      <div className="set-row dev-kv"><span className="t-body dev-key">{t('状态')}</span><span className="t-body grow">
        <span className="dev-status"><Status d={device} mine={mine} /></span>
        {!mine && !device.online && !!device.last_seen_at && <span className="t-caption dev-muted">{t('上次在线 {0}', stamp(device.last_seen_at))}</span>}
      </span></div>
      {version && <div className="set-row dev-kv"><span className="t-body dev-key">{t('版本')}</span><span className="t-body grow">{version}</span></div>}
    </div>
    {hardware.length > 0 && <section className="dev-detail-hardware"><dl>{hardware}</dl></section>}
    <DeviceActivity device={device} detail />
  </>
}

function Detail({ d, mine, standalone }: { d: Device; mine: boolean; standalone: boolean }) {
  const c = useCore()
  const [dlg, setDlg] = useState<'rename' | 'remove' | 'purge' | null>(null)
  const perms = permsOf(d)
  const back = () => standalone ? router.back({ page: 'devices' }) : backToDevices()
  return (
    <div className="page-inner settings dev-detail">
      <Head title={nameOf(d)} to={back} />
      <DeviceFacts device={d} mine={mine} />
      <h2 className="t-section dev-detail-section">{t('权限与设备管理')}</h2>
      {!mine && perms && <div className="list-rows sq set-group"><div className="set-row dev-kv"><span className="t-body dev-key">{t('授权')}</span><span className="t-body grow">{perms}</span></div></div>}
      {!mine && d.permissions?.notifications && (
        <div className="list-rows sq set-group"><div className="set-row dev-kv"><span className="t-body dev-key">{t('通知')}</span><span className="t-caption grow">{t('请在这台设备上查看通知设置。')}</span></div></div>
      )}
      {approvedText(d.approved, stamp) && <div className="list-rows sq set-group"><div className="set-row dev-kv"><span className="t-body dev-key">{t('确认')}</span><span className="t-body grow">{approvedText(d.approved, stamp)}</span></div></div>}
      <div className="list-rows sq set-group">
        <button className="set-row" onClick={() => setDlg('rename')}><Icon name="edit" size={20} /><span className="grow t-body">{t('重命名')}</span><span className="set-chev"><Icon name="chev" /></span></button>
        {mine && (
          <button type="button" className="set-row" onClick={() => go('settings', { p: 'notifications' })}><Icon name="bell" size={20} /><span className="grow t-body">{t('通知设置')}</span><span className="set-chev"><Icon name="chev" /></span></button>
        )}
        {mine && isNative() && (
          <button className="set-row" onClick={() => go('settings', { p: 'permissions' })}><Icon name="hand" size={20} /><span className="grow t-body">{t('管理权限')}</span><span className="set-chev"><Icon name="chev" /></span></button>
        )}
        {!mine && <button className="set-row dev-remove" onClick={() => setDlg('remove')}><Icon name="close" size={20} /><span className="grow t-body">{t('移除此设备')}</span></button>}
        {mine && <button className="set-row dev-remove" onClick={() => setDlg('purge')}><Icon name="trash" size={20} /><span className="grow t-body">{t('删除这台设备传来的数据')}</span></button>}
      </div>
      {dlg === 'rename' && <Rename d={d} onClose={() => setDlg(null)} />}
      {dlg === 'purge' && <Purge nodeId={d.node_id} name={nameOf(d)} onClose={() => setDlg(null)} onDone={() => setDlg(null)} />}
      {dlg === 'remove' && (
        <Confirm name={nameOf(d)} onClose={() => setDlg(null)} onConfirm={async () => {
          try {
            await c.request('devices.remove', { node_id: d.node_id })
            toast(t('已移除'), { tone: 'ok' }); back()
          } catch { toast(t('没能移除，请稍后再试'), { tone: 'bad' }) }
          setDlg(null)
        }} />
      )}
    </div>
  )
}

const removedFamily = (r: RemovedDevice) => ((r.device_family ?? (r.platform === 'android' ? 'phone' : 'computer')) === 'phone' ? t('手机') : t('电脑'))

/** 已移除但还留着它传来数据的设备（devices.removed）：点进去只能删数据，不能重命名或恢复 */
function RemovedRow({ r, standalone = false }: { r: RemovedDevice; standalone?: boolean }) {
  return (
    <button className="set-row dev-row" onClick={() => standalone ? go('devices', { d: r.node_id }) : go('settings', { p: 'devices', d: r.node_id })}>
      <Icon name={r.device_family === 'phone' || r.platform === 'android' ? 'phone' : 'monitor'} size={20} />
      <span className="grow dev-text">
        <span className="t-body">{nameOf(r)}</span>
        <span className="t-caption dev-sub">{t('{0} 移除 · 留着 {1} 条记录', stamp(r.removed_at), r.observations + r.sessions)}</span>
      </span>
      <span className="set-chev"><Icon name="chev" /></span>
    </button>
  )
}

function RemovedDetail({ r, standalone = false }: { r: RemovedDevice; standalone?: boolean }) {
  const [ask, setAsk] = useState(false)
  return (
    <div className="page-inner settings">
      <Head title={nameOf(r)} to={() => standalone ? router.back({ page: 'devices' }) : backToDevices()} />
      <div className="list-rows sq set-group">
        <div className="set-row dev-kv"><span className="t-body dev-key">{t('类型')}</span><span className="t-body grow">{removedFamily(r)}</span></div>
        <div className="set-row dev-kv"><span className="t-body dev-key">{t('状态')}</span><span className="t-body grow">{t('{0} 移除', stamp(r.removed_at))}</span></div>
      </div>
      <div className="list-rows sq set-group">
        <button className="set-row dev-remove" onClick={() => setAsk(true)}><Icon name="trash" size={20} /><span className="grow t-body">{t('删除这台设备传来的数据')}</span></button>
      </div>
      <p className="t-caption dev-muted">{t('这台设备已经移除，但它之前传来的记录还在这台 Familiar 里。')}</p>
      {ask && <Purge nodeId={r.node_id} name={nameOf(r)} onClose={() => setAsk(false)} onDone={() => standalone ? router.back({ page: 'devices' }) : backToDevices()} />}
    </div>
  )
}

/** 删除这台设备传来的数据：先 devices.purge_data 预览（每类几条、样本，只列不删的单独写），用户确认才带 confirm + expect 删 */
function Purge({ nodeId, name, onClose, onDone }: { nodeId: string; name: string; onClose: () => void; onDone: () => void }) {
  const c = useCore()
  const [pv, setPv] = useState<PurgePreview | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const load = async () => {
    setErr(null); setPv(null)
    try { setPv((await c.request<{ preview: PurgePreview }>('devices.purge_data', { node_id: nodeId })).preview) } catch { setErr(t('没能算出要删什么，请稍后再试')) }
  }
  useEffect(() => { void load() }, [nodeId]) // eslint-disable-line react-hooks/exhaustive-deps
  const run = async () => {
    if (!pv) return
    setBusy(true)
    try {
      await c.request('devices.purge_data', { node_id: nodeId, confirm: true, expect: purgeExpect(pv) })
      toast(t('已删除'), { tone: 'ok' }); onDone()
    } catch (e) {
      const code = (e as any)?.code
      if (code === 'changed') { toast(t('数据刚刚有变化，已重新算了一遍，请再看一下'), { tone: 'bad' }); setBusy(false); void load(); return }
      toast(code === 'no_space' ? t('磁盘空间不够做删除前的备份，没有删') : code === 'busy' ? t('正在处理另一项数据操作，稍后再试') : t('没能删除，请稍后再试'), { tone: 'bad' })
      setBusy(false)
    }
  }
  const del = pv ? purgeRows(pv, 'delete') : []
  const keep = pv ? purgeRows(pv, 'keep') : []
  return (
    <Dialog title={t('删除“{0}”传来的数据？', name)} onClose={() => !busy && onClose()}>
      {err ? <p className="t-body dev-muted">{err}</p> : !pv ? <p className="t-body dev-muted">{t('正在清点…')}</p> : pv.total === 0 ? (
        <p className="t-body">{t('这台设备传来的数据已经没有可删的了。')}</p>
      ) : <>
        <p className="t-body">{t('会删掉下面这些，删之前自动做一份备份：')}</p>
        <ul className="t-body dev-purge">
          {del.map((x) => <li key={x.key}>{t('{0}：{1} 条', x.label, x.count)}{x.samples.length > 0 && <span className="t-caption dev-sub">{t('比如：{0}', x.samples.slice(0, 3).join(t('；')))}</span>}</li>)}
        </ul>
        {keep.length > 0 && <>
          <p className="t-body">{t('下面这些也和它有关，但混着你自己的内容，不会删，需要的话你自己去处理：')}</p>
          <ul className="t-body dev-purge">{keep.map((x) => <li key={x.key}>{t('{0}：{1} 条', x.label, x.count)}</li>)}</ul>
        </>}
        <p className="t-caption dev-muted">{t('只删能确定是这台设备传来的；其他设备的数据不动。')}</p>
      </>}
      <div className="row dev-actions">
        <button className="btn" disabled={busy} onClick={onClose}>{t('取消')}</button>
        {err && <button className="btn" onClick={() => void load()}>{t('重试')}</button>}
        {pv && pv.total > 0 && <button className="btn danger" disabled={busy} onClick={() => void run()}>{t('删除')}</button>}
      </div>
    </Dialog>
  )
}

/** §6 重命名：预填当前名称并全选（未命名设备没有名称可填，输入框为空、显示占位「未命名设备」）；去首尾空白后 1-40 字，空时「保存」置灰；失败保留输入 */
function Rename({ d, onClose }: { d: Device; onClose: () => void }) {
  const c = useCore()
  const [v, setV] = useState(deviceName(d))
  const [busy, setBusy] = useState(false)
  const name = v.trim()
  const ok = name.length >= 1 && name.length <= 40 && !busy
  const save = async () => {
    if (!ok) return
    setBusy(true)
    try {
      await c.request('devices.rename', { node_id: d.node_id, name })
      toast(t('已重命名'), { tone: 'ok' }); onClose()
    } catch { toast(t('没能重命名，请稍后再试'), { tone: 'bad' }); setBusy(false) }
  }
  return (
    <Dialog title={t('重命名设备')} onClose={onClose}>
      <form onSubmit={(e) => { e.preventDefault(); void save() }}>
        <input className="input sq" autoFocus value={v} maxLength={40} aria-label={t('名称')} placeholder={t('未命名设备')} onFocus={(e) => e.currentTarget.select()} onChange={(e) => setV(e.target.value)} />
        <div className="row dev-actions">
          <button type="button" className="btn" onClick={onClose}>{t('取消')}</button>
          <button type="submit" className="btn primary" disabled={!ok}>{t('保存')}</button>
        </div>
      </form>
    </Dialog>
  )
}

/** §7.1 移除确认 */
function Confirm({ name, onClose, onConfirm }: { name: string; onClose: () => void; onConfirm: () => Promise<void> }) {
  const [busy, setBusy] = useState(false)
  return (
    <Dialog title={t('移除“{0}”？', name)} onClose={() => !busy && onClose()}>
      <p className="t-body">{t('这台设备会退出 Familiar。要再连上，在那台设备上点「重新连接」。')}</p>
      <div className="row dev-actions">
        <button className="btn" disabled={busy} onClick={onClose}>{t('取消')}</button>
        <button className="btn danger" disabled={busy} onClick={async () => { setBusy(true); await onConfirm() }}>{t('移除')}</button>
      </div>
    </Dialog>
  )
}

// §7.4 这台设备已被移除的整屏已搬到 components/DeviceRemoved.tsx：App/main 启动期就要它，不能靠本页把它带进首屏
// （本页整块是独立 chunk，以前被 entry 静态 import 一个函数就整块进首屏）。这里留着 re-export，旧引用（测试 / 别处）照常可用。
export { DeviceRemoved } from '../components/DeviceRemoved'

/** 改名迁移留下的历史数据目录（core.status.migration_notices，Core 只读上报） */
type MigrationNotice = { kind: 'duplicate' | 'renamed' | 'sibling-data'; path?: string; source?: string; share_rows?: number; current_db_empty?: boolean; bundle_id?: string }
type MigrationResolved = { ok: boolean; action: string; changed: boolean; restart: boolean; backup?: string | null; errors?: Record<string, string> }

/** 两份数据都在这台电脑上（软阻塞 two-databases）：当前库也有内容、旁边的历史数据目录里也还有数据。
 *  Core 不会自己挑一份用，必须人明确二选一（migration.resolve）：
 *   - 用旧数据：takeover_old —— 当前目录先落只读快照、整目录挪到旁边的 .replaced-*，一个字节不删；
 *   - 就用现在的：keep_current —— 以后不再自动使用那个旧目录。
 *  换过库时 Core 要重开才用得到新的那份，这里说明一句（不自己刷新，免得把用户正在看的东西弄丢）。 */
function MigrationConflict() {
  const c = useCore()
  const q = useQuery<{ migration_notices?: MigrationNotice[] }>('core.status', {})
  const [busy, setBusy] = useState<'' | 'takeover_old' | 'keep_current'>('')
  const [done, setDone] = useState<string | null>(null)
  const two = (q.data?.migration_notices ?? []).filter((n) => n.kind === 'sibling-data' && (n.share_rows ?? 0) > 0 && n.current_db_empty !== true)
  if (done) return <p className="t-caption dev-muted" role="status">{done}</p>
  if (!two.length) return null
  const run = async (action: 'takeover_old' | 'keep_current') => {
    setBusy(action)
    try {
      const r = await c.request<MigrationResolved>('migration.resolve', { action }, 120_000)
      setDone(action === 'takeover_old'
        ? (r.restart ? t('已改成用旧数据：重开 Familiar 后生效。原来的数据目录留了一份，没有删。') : t('已改成用旧数据。原来的数据目录留了一份，没有删。'))
        : t('就用现在的数据，那个旧目录以后不再自动使用。'))
    } catch { toast(t('没能处理，请稍后再试'), { tone: 'bad' }); setBusy('') }
  }
  return (
    <div className="list-rows sq set-group dev-conflict" role="alert">
      <div className="set-row dev-row"><Icon name="info" size={24} /><span className="grow dev-text">
        <span className="t-body shr-strong">{t('Agent Computer 上有两份 Familiar 数据')}</span>
        <span className="t-caption dev-sub">{t('一份正在使用，另一份保存在 Agent Computer 的旧目录中（共 {0} 份分享记录）。请选择要使用的数据，另一份会备份。', two.reduce((n, x) => n + (x.share_rows ?? 0), 0))}</span></span></div>
      <div className="row dev-actions">
        <button className="btn" disabled={!!busy} onClick={() => void run('keep_current')}>{t('就用现在的')}</button>
        <button className="btn primary" disabled={!!busy} onClick={() => void run('takeover_old')}>{t('用旧数据')}</button>
      </div>
    </div>
  )
}
