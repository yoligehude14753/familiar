// 设置（specs/settings-structure.md，D7 收口成 15 项 5 组）：根页 = 分组卡片（图标、名称、右箭头）；子页 #/settings?p=<key>。
// 两栏（BUG-10 / BUG-33）：≥761px 目录在侧栏里（Sidebar.tsx 原地换成 5 组设置目录），根页不留大片空白 —— 进设置根页直接 replaceRoute 打开第一项；
// ＜761px 根页就是目录本身。子页内容归各自区域（connectors / permissions / notifications / app-lock）；本文件负责根页、关于、开发者选项。
// 记忆在独立的记忆页（pages/Memory.tsx，#/memory），根页一行「记忆」进入；旧链接 ?tab=memory 跳过去。云电脑（?vnc=、tab=vm）是旧链接，重定向到浏览器页 #/browser。
// D7 下线：管理页（主栏与功能）、日记、密码三行已删（?p=admin / diaries / vault 回根页，DROPPED_P）；功能开关回到开发者选项的「功能模块」。
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import { go, replaceRoute, useConn, useCore, useCoreMaybe, useQuery, useRoute } from '../lib/core'
import { router } from '../lib/router'
import { Icon } from '../components/Icon'
import { toast } from '../components/ui'
import { installFailText } from '../components/UpdateMark'
import { appVersion, clearWebOverride, isMacShell, isNative, nativePost, noteItems, nativeDevInfo, shellCan, updateStatusStore, type NativeDevInfo } from '../lib/bridge'
import { AboutUpdateAction } from '../components/AboutUpdateAction'
import { AppLockPage } from './AppLock'
import { locale, t } from '../lib/i18n'
import { userMessage } from '../lib/errors'
import { Connectors } from './Connectors'
import { MemoryRedirect } from './Memory'
import { Skills } from './Skills'
import { ProactiveSettingsPage } from './ProactiveSettings'
import { ReplyPreferences, Notifications } from './NotifyAppearance'
import { Permissions } from './Permissions'
import { Devices } from './Devices'
import { aboutBehind } from '../lib/devices'
import { DataControls, ImportMemory, ReportIssue } from './DataControls'
import { DataSources } from './DataSources'
import { Legal } from './Legal'
import { useSoulLog } from '../components/soul/store'
import { BotsSettings } from './BotsSettings'
import { Models } from './Models'
import { ShareCompute } from './ShareCompute'
import { OwnMachine } from './OwnMachine'
import { Modules } from './Modules'
import { useModule, useModules } from '../lib/modules'
import { findHit, ROW_TEXT, rowOn, useRowDefs, visibleSections } from '../lib/settingsRows'
import { useNavPinned } from '../lib/tabOrder'
import { ModuleOff } from '../components/ui'
import { SettingsFrame, openSetting } from '../components/SettingsFrame'
import { useSettingsDirectory } from '../lib/hover'
import { usePoll } from '../lib/poll'
import { DEV_KEY, isDevMode } from '../lib/devMode'
// 团队入口（「团队项目」「项目功能」两行 + 检视全局设置）归 group/settings.tsx，经 @group-settings 别名：
// 无团队版（VITE_GROUP=0）指空壳（渲染 null），pages/ProjectSettings 因此不进 nogroup 包
import { ProjectEntry } from '@group-settings'
import { groupEnabled } from '../config/group'
import { requestGuideReplay } from '../lib/onboarding'

const TITLES: Record<string, string> = { ...Object.fromEntries(Object.entries(ROW_TEXT).map(([k, r]) => [k, r.label])), developer: t('开发者选项'), 'import-memory': t('把记忆导入 Familiar'), legal: t('法律与隐私') }
const DROPPED_P = ['cloud-host', 'voice-avatar', 'admin', 'diaries', 'vault', ...(groupEnabled ? [] : ['bots'])] // 下线或构建中没有的入口：旧链接回根页
const TAP_GAP_MS = 2000 // 连点版本：两次点击间隔超过这个就重新计数
/** 预发布版（-alpha / -beta / -rc）：主行连 +构建号一起显示，用户报问题时能对上具体那一份产物（BUG-35） */
const PRE_RELEASE = /-(?:alpha|beta|rc)(?:\.|\b)/

const HIT_TRIES = 15 // 子页内容可能要等 Core 回来才画出：每 100ms 找一次，最多 1.5s
const HIT_MS = 2400

/** 从搜索的「设置」结果进来（?hl=命中的词）：把子页里那处文字滚到中间并闪一下 */
function useHitHighlight(p: string | null, hl: string | null) {
  useEffect(() => {
    if (!p || !hl) return
    let n = 0, off = 0
    const h = setInterval(() => {
      const root = document.querySelector('.page .set-pane')
      const el = root && findHit(root, hl)
      if (!el && ++n < HIT_TRIES) return
      clearInterval(h)
      if (!el) return
      el.classList.add('set-hit'); el.scrollIntoView({ block: 'center' })
      off = window.setTimeout(() => el.classList.remove('set-hit'), HIT_MS)
    }, 100)
    return () => { clearInterval(h); clearTimeout(off) }
  }, [p, hl])
}

/** 设置正文与一级页共用版心；top = 分类第一层（只带 p / hl，没进详情）。
 *  ≥761px 目录在侧栏里，根页（没有 p）直接 replaceRoute 打开第一项 —— 契约 1 的第一行是「记忆」，所以默认落在记忆页并带上设置目录（BUG-10 / BUG-33） */
export function Settings() {
  const { q } = useRoute()
  const p = q.get('p')
  // 「切换设备」是设备子页，保留页头里返回设备的按钮。
  const top = !!p && p !== 'own-machine' && (p in ROW_TEXT || p === 'naming') && [...q.keys()].every((k) => k === 'p' || k === 'hl')
  const wide = useSettingsDirectory()
  useRowDefs() // 第一项要等 Core 的行定义（没拿到时用内置清单）才知道是哪一行
  useNavPinned()
  const first = visibleSections()[0]?.rows[0]?.key ?? null
  useEffect(() => () => { rootScroll = 0 }, []) // 离开设置再进来从顶部开始
  // 根页在宽屏没有意义（目录已经在侧栏里了）：换成第一项的地址，不留一大片空白。用 replace 而不是 push，返回键不会卡在根页
  useEffect(() => {
    if (!wide || p) return
    if (first === 'memory') { sessionStorage.setItem('pam.memory.from', 'settings'); replaceRoute('memory') }
    else if (first) replaceRoute('settings', { p: first })
  }, [wide, p, first])
  return <SettingsFrame top={top}>{wide && !p ? null : <SettingsPage />}</SettingsFrame>
}

function SettingsPage() {
  const { q } = useRoute()
  const p = q.get('p')
  useModules()
  useRowDefs() // Core 的行定义到了才知道子页挂哪个模块
  useHitHighlight(p, q.get('hl'))
  // 旧链接
  if (q.get('tab') === 'memory') return <MemoryRedirect />
  if (q.get('vnc') != null || q.get('tab') === 'vm') return <BrowserRedirect task={q.get('vnc')} />  // 云电脑已搬到浏览器页（browser-ui BU-17）
  if (p && DROPPED_P.includes(p)) return <RootRedirect />
  if (p && !rowOn(p)) return <ModuleOff />
  if (p === 'proactive') return <div className="page-inner settings"><ProactiveSettingsPage /></div>  // 主动消息（proactive-ui），设置根页「后台与主动」组
  if (p === 'connectors') return <Connectors id={q.get('id')} />  // 服务页自带居中页头（settings-connectors）
  if (p === 'notifications') return <Notifications />  // 通知页自带居中页头（settings-notify-appearance）
  if (p === 'appearance' || p === 'naming') return <ReplyPreferences />  // 称呼与回复偏好合并页；旧链接 ?p=naming 也直达这里
  if (p === 'skills') return <Skills />  // 技能页自带居中页头（memory-ui）
  if (p === 'devices') return <Devices id={q.get('d')} />  // 设备页与详情（settings-devices）
  if (p === 'model') return <Models />  // 设置 › 模型（R24）：来源列表与添加 / 编辑（自带页头）
  if (p === 'own-machine') return <OwnMachine />  // 设置 › 用我自己的机器
  if (p === 'share') return <ShareCompute />  // 设置 › 模型 › 分享我的算力（compute_share 模块，自带页头；模块关着显示 ModuleOff）
  if (p === 'bots') return <BotsSettings id={q.get('b')} />  // 设置 › Bot 列表与编辑页（自带页头）
  // 开发者选项只在关于页连点版本 7 次后可进（§8.2）；直接改 URL 进来回关于页
  if (p === 'developer' && !isDevMode()) return <DevRedirect />
  if (p && TITLES[p]) {
    return (
      <Sub title={TITLES[p]} back={p === 'developer' ? { page: 'settings', q: { p: 'about' } } : p === 'import-memory' || p === 'legal' ? { page: 'settings', q: { p: 'data-controls' } } : undefined}>
        {p === 'permissions' && <Permissions />}
        {p === 'app-lock' && <AppLockPage />}
        {p === 'data-controls' && <DataControls />}
        {p === 'data-sources' && <DataSources />}
        {p === 'import-memory' && <ImportMemory />}
        {p === 'legal' && <Legal />}
        {p === 'report-issue' && <ReportIssue />}
        {p === 'about' && <About />}
        {p === 'developer' && <Developer />}
      </Sub>
    )
  }
  return <Root />
}

/** 根页列表的滚动位置：进子页再返回时回到原处，不跳回顶部（#page 是整个设置共用的滚动容器） */
let rootScroll = 0
function useRootScroll() {
  useLayoutEffect(() => {
    const el = document.getElementById('page')
    if (!el) return
    el.scrollTop = rootScroll
    const on = () => { rootScroll = el.scrollTop }
    el.addEventListener('scroll', on, { passive: true })
    return () => el.removeEventListener('scroll', on)
  }, [])
}

function Root() {
  const u = useSyncExternalStore(updateStatusStore.subscribe, updateStatusStore.get)
  useNavPinned() // 主栏变了重画：移出主栏的功能在这里出现一行
  useRowDefs()
  const sections = visibleSections()
  useRootScroll()
  // 根页就是目录本身（＜761px）：账号卡已删（D7），称呼与回复偏好是「提醒与偏好」组里的一行
  return (
    <div className="page-inner settings">
      <div className="cn-head"><h1 className="t-page-title">{t('设置')}</h1></div>
      {sections.map((sec) => (
        <section key={sec.id} className="set-sec" aria-label={sec.title}>
        <h2 className="t-section set-sec-title">{sec.title}</h2>
        <div className="list-rows sq set-group">
          {sec.rows.map((r) => (
            <button key={r.key} className="set-row" aria-label={r.label} onClick={() => openSetting(r.key)}>
              <Icon name={r.icon} size={20} />
              <span className="grow t-body">{r.label}</span>
              {r.key === 'about' && u.state === 'ready' && <span className="set-ready"><i className="update-dot" aria-hidden />{t('新版本已就绪')}</span>}
              <span className="set-chev"><Icon name="chev" /></span>
            </button>
          ))}
        </div>
        </section>
      ))}
      <ProjectEntry />
    </div>
  )
}

// 团队入口 ProjectEntry 已移到 group/settings.tsx（见文件头的 @group-settings 说明）

/** 子页沿用公共页头，返回键和目录不占用标题起点 */
function Sub({ title, back = { page: 'settings' }, children }: { title: string; back?: { page: string; q?: Record<string, string> }; children: ReactNode }) {
  return (
    <div className="page-inner settings">
      <div className="cn-head">
        <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={() => router.back(back)}><Icon name="back" /></button>
        <h1 className="t-card-title">{title}</h1>
        <span aria-hidden />
      </div>
      {children}
    </div>
  )
}

// 自己装的服务器有新版时的「更新 Core」（docs/design/self-update.md）：发布方的服务器和开发目录 state=off，不显示
function CoreUpdate() {
  const c = useCore()
  const q = useQuery<any>('update.core.status')
  const [busy, setBusy] = useState(false)
  const s = q.data
  usePoll(q.refetch, 5000, s?.state === 'updating') // 更新时 Core 会重启一次，重连后再问到新版本就收掉
  if (!s || s.state === 'off') return null
  const run = async (method: string) => {
    setBusy(true)
    try { q.setData(await c.request<any>(method, {})) } catch (e) { toast(userMessage(e), { tone: 'bad' }) } finally { setBusy(false) }
  }
  const ver = String(s.available?.version ?? '').split('+')[0]
  const label = s.state === 'available' ? t('你的 Familiar 有新版本 {0}', ver)
    : s.state === 'updating' ? t('正在把你的 Familiar 更新到 {0}，装好后会自己重启…', ver)
    : s.state === 'failed' ? t('你的 Familiar 没更新成：{0}', s.reason ?? '')
    : t('你的 Familiar 已是最新版本')
  return (
    <div className="list-rows sq set-group">
      <div className="set-row">
        <span className="grow t-body">{label}</span>
        {s.state === 'available' && s.can_apply && <button className="btn ghost sm set-action" disabled={busy} onClick={() => run('update.core.apply')}>{t('更新服务器上的 Familiar')}</button>}
        {(s.state === 'latest' || s.state === 'failed') && <button className="btn ghost sm set-action" disabled={busy} onClick={() => run('update.core.check')}>{busy ? t('正在检查…') : t('检查更新')}</button>}
      </div>
      {s.state === 'available' && s.command && (
        <div className="set-row"><span className="grow t-caption set-val">{t('这台是旧版安装脚本装的，在服务器上运行一次：')}<code className="small">{s.command}</code></span></div>
      )}
    </div>
  )
}

// ---- 关于（§6）
function About() {
  const v = appVersion()
  const onboardingOn = useModule('onboarding')
  // 「重新看一遍引导」要走 Core 的真契约（onboarding.reopen）：这里拿 client；没有 Core 上下文时 null = 本地降级
  const c = useCoreMaybe()
  const u = useSyncExternalStore(updateStatusStore.subscribe, updateStatusStore.get)
  const taps = useRef({ n: 0, at: 0 })
  const [dev, setDev] = useState(isDevMode)
  const opened = useRef(dev) // 同步标记：第 7、8 下在重渲染前连着到，dev 还是旧值，靠它只弹一次（巡检 444977：toast 弹两条）
  const tap = () => {
    if (opened.current) return
    const now = Date.now()
    const n = now - taps.current.at > TAP_GAP_MS ? 1 : taps.current.n + 1
    taps.current = { n, at: now }
    if (n >= 7) { opened.current = true; localStorage.setItem(DEV_KEY, '1'); setDev(true); toast(t('已打开开发者选项'), { tone: 'ok' }) }
  }
  const native = isNative()
  // 显示口径（rc6 收尾）：默认就显示「版本+构建号」（例：当前版本 0.6.1+503767），不再等开发者模式——
  // 测试期用户报问题时能直接对上具体那一份产物（BUG-35）。版本串里本来就带 +构建号时不重复拼。
  // 没有更新服务（自编译 / open 档）只出一句话、不给重试（lib/aboutUpdate）
  const ver = PRE_RELEASE.test(v.version) ? v.version : v.version.split('+')[0]
  const verShown = v.build && !ver.includes('+') ? `${ver}+${v.build}` : ver
  const notes = noteItems(v.notes) // 这一版的更新说明：壳内取原生 Info.plist，浏览器取构建时注入的
  // 服务版本（core.status 的 core_version / web_version）：只改了 core / web 的发版 App 版本不变，看这里知道服务端已更新
  const st = useQuery<any>('core.status', {}, [], dev)
  const behind = aboutBehind(useQuery<any>('devices.list', {}, ['devices.updated']).data) // 这台落后于发布的最新版（Core devices.list 的 behind）
  // 「界面版本」后面带上产物构建 hash（core.status 的 web_version.build，即 /v1/health 的 web_build）：sha 相同、只是重新构建过时
  // 靠它分清用户手上是哪一份产物（排障用）；老 Core 没有这个字段，照旧只显示 version · sha
  const svc = ([[t('Familiar 版本'), st.data?.core_version, ''], [t('界面版本'), st.data?.web_version, (st.data?.web_version?.build as string) || '']] as [string, any, string][])
    .map(([label, o, build]) => [label, [[o?.version, o?.sha].filter(Boolean).join(' · '), build && o?.version ? ` (${build})` : ''].join('')] as const).filter(([, x]) => x)
  return (
    <>
      <div className="list-rows sq set-group">
        <div className="set-row">
          {/* 连点版本文字 7 次开开发者选项；不加 hover，但键盘（Enter / 空格）和读屏能点到 */}
          <span className="grow t-body set-ver" role="button" tabIndex={0} onClick={tap}
            onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); tap() } }}>{t('当前版本 {0}', verShown)}</span>
          {/* 普通浏览器没有可装的包（web 靠 web_build 自动刷新），不放按钮（§6.3） */}
          {native && <AboutUpdateAction u={u} />}
        </div>
        {native && u.state === 'install_failed' && <div className="set-row"><span className="grow t-caption set-val">{installFailText(u.reason)}</span></div>}
        {behind && u.state !== 'ready' && <div className="set-row"><span className="grow t-caption dev-behind">{behind}</span></div>}
      </div>
      <CoreUpdate />
      {shellCan('privacy_notice') && (
        <div className="list-rows sq set-group">
          <button className="set-row" onClick={() => nativePost({ type: 'privacy.show' })}>
            <span className="grow t-body">{t('内容会发到哪里')}</span><span className="set-chev"><Icon name="chev" /></span>
          </button>
        </div>
      )}
      {dev && svc.length > 0 && (
        <div className="list-rows sq set-group">
          {svc.map(([label, x]) => <div key={label} className="set-row"><span className="grow t-body">{label}</span><span className="set-val">{x}</span></div>)}
        </div>
      )}
      {notes.length > 0 && (
        <div className="list-rows sq set-group">
          <div className="set-row set-notes">
            <span className="t-caption set-val">{t('最近一次更新')}</span>
            <ul className="update-notes t-body">{notes.map((x, i) => <li key={i}>{x}</li>)}</ul>
          </div>
        </div>
      )}
      {/* 首次打开引导（docs/design/first-run-guide.md §3 规则 3）：completed 之后不再自己出现，这里给一个主动重看的入口。
          语义就是 onboarding.complete 的反向：completed 置回 false、answered 保留；v2 不续播 —— 重看从第一步重新走一遍
          （answered 只作记录，不拿来缩短屏数，见 Core onboarding.state 的 step_list）。
          先调 Core 的 onboarding.reopen（真契约：completed 归 false、answered 原样保留、发一次 onboarding.updated），
          成功之后再本地重播；旧 Core 回 unknown_method 时保留本地降级（lib/onboarding 的 reopenGuide 已 warn 一次） */}
      {(onboardingOn || dev) && <div className="list-rows sq set-group">
        {onboardingOn && <button className="set-row" onClick={() => { void requestGuideReplay(c).catch(e => toast(userMessage(e), { tone: 'bad' })) }}>
          <Icon name="history" size={20} /><span className="grow t-body">{t('重新看一遍引导')}</span><span className="set-chev"><Icon name="chev" /></span>
        </button>}
        {dev && (
          <button className="set-row" onClick={() => go('settings', { p: 'developer' })}>
            <Icon name="tool" size={20} /><span className="grow t-body">{t('开发者选项')}</span><span className="set-chev"><Icon name="chev" /></span>
          </button>
        )}
      </div>}
    </>
  )
}

function flatKeys(v: any, prefix = ''): [string, unknown][] {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return [[prefix, v]]
  return Object.entries(v).flatMap(([k, x]) => flatKeys(x, prefix ? `${prefix}.${k}` : k))
}

// ---- 开发者选项（§8.2）：从普通界面拿掉的 Core 状态、design.list；只读。给开发者看，字段名照原样。
// 「功能模块」开关在这里（D7：管理页下线后回到开发者选项，见 pages/Modules.tsx）
function Developer() {
  const c = useCore()
  const conn = useConn()
  const st = useQuery<any>('core.status', {}, ['modules.updated'])
  const ds = useQuery<any>('design.list')
  const ov = useQuery<any>('config.overrides', {}, ['design.updated', 'config.updated']) // 热配置（hotcfg §3）：哪些参数被覆盖文件改了、Core 吃没吃上、哪些后台功能被关了
  const soulOn = useModule('soul')
  return (
    <div className="stack">
      <h2 className="section">{t('功能模块')}</h2>
      <Modules />
      <div className="list-rows sq set-group">
        <div className="set-row"><span className="grow">conn</span><code className="small">{conn.state}</code></div>
        <div className="set-row"><span className="grow">base</span><code className="small">{c.session.base}</code></div>
        <div className="set-row"><span className="grow">node_id</span><code className="small">{c.session.node_id}</code></div>
        {st.data?.sandbox_off?.length > 0 && <div className="set-row"><span className="grow error-text">{t('沙箱已关')}</span><code className="small">{st.data.sandbox_off.join(' ')}</code></div>}
      </div>
      <h2 className="section">config.overrides</h2>
      {ov.error ? <div className="error-text">{ov.error}</div> : ov.data && (
        <div className="list-rows sq set-group">
          {(ov.data.overrides ?? []).length === 0 && <div className="set-row"><span className="grow tertiary">{t('没有覆盖，全用包内默认值')}</span></div>}
          {(ov.data.overrides ?? []).map((o: any) => (
            <div key={o.domain} className="set-row set-unit">
              <span className="grow"><code className="small">{o.domain}</code>
                <div className="xs tertiary">{flatKeys(o.values).map(([k, v]) => `${k} = ${JSON.stringify(v)}`).join('  ·  ')}</div>
                {o.error && <div className="xs error-text">{o.error}</div>}</span>
              <code className="small">{o.applied ? 'applied' : 'ignored'}</code>
            </div>
          ))}
          {(ov.data.features ?? []).some((f: any) => !f.enabled) && (
            <div className="set-row"><span className="grow error-text">features off</span>
              <code className="small">{ov.data.features.filter((f: any) => !f.enabled).map((f: any) => f.id).join(' ')}</code></div>
          )}
        </div>
      )}
      <h2 className="section">core.status</h2>
      {st.error ? <div className="error-text">{st.error}</div> : <pre className="set-pre sq">{st.data ? JSON.stringify(st.data, null, 2) : '…'}</pre>}
      <h2 className="section">design.list</h2>
      {ds.error ? <div className="error-text">{ds.error}</div> : ds.data && (
        <div className="list-rows sq set-group">
          {(ds.data.units ?? []).map((u: any) => (
            <div key={u.id} className="set-row set-unit">
              <span className="grow"><code className="small">{u.id}</code><div className="xs tertiary">{u.active_path}</div>{u.error && <div className="xs error-text">{u.error}</div>}</span>
              <code className="small">{u.effective}</code>
            </div>
          ))}
          {(ds.data.stray_overrides ?? []).map((s: any) => <div key={s.path} className="set-row"><code className="small grow">{s.path}</code><span className="xs tertiary">{s.reason}</span></div>)}
        </div>
      )}
      <NativeDev />
      {soulOn && <SoulLog />}
      <div className="list-rows sq set-group">
        <button className="set-row" onClick={() => { localStorage.removeItem(DEV_KEY); toast(t('已关闭开发者选项')); go('settings', { p: 'about' }) }}>
          <span className="grow t-body">{t('关闭开发者选项')}</span>
        </button>
      </div>
    </div>
  )
}

/** macOS 壳：本地核启动命令 / 地址 / launchd 名 / 日志、前端地址覆盖、名册（只读，经桥 dev.get）。原生设置窗口已去掉，改值用 defaults write */
function NativeDev() {
  const [d, setD] = useState<NativeDevInfo | null>(null)
  useEffect(() => { if (isMacShell()) nativeDevInfo().then(setD) }, [])
  if (!d) return null
  const rows: [string, string][] = [['local_cmd', d.local_cmd], ['local_url', d.local_url], ['launchd', d.launchd], ['log', d.log], ['web_override', d.web_override || '-'], ['node_id', d.node_id]]
  return (
    <>
      <h2 className="section">macOS</h2>
      <div className="list-rows sq set-group">
        {rows.map(([k, v]) => <div key={k} className="set-row set-unit"><span className="grow"><code className="small">{k}</code><div className="xs tertiary set-wrap">{v}</div>{k === 'web_override' && d.web_override_down && <div className="xs error-text">{t('连不上，已忽略')}</div>}</span>
          {k === 'web_override' && d.web_override && <button className="btn" onClick={() => clearWebOverride()}>{t('清除')}</button>}</div>)}
        {d.roster.map((r) => <div key={r.core_id} className="set-row"><code className="small grow">{r.core_id} ({r.priority})</code><code className="small">{r.url}</code></div>)}
        <div className="set-row"><span className="xs tertiary">defaults write dev.yoli.pam.mac local_cmd|local_url|web_override|core_url …</span></div>
      </div>
    </>
  )
}

/** 没开开发者选项却直接打开 ?p=developer → 关于页（替换历史记录） */
function RootRedirect() {
  useEffect(() => { replaceRoute('settings') }, [])
  return null
}

function DevRedirect() {
  useEffect(() => { replaceRoute('settings', { p: 'about' }) }, [])
  return null
}

/** soul.state 最近几条（B:soul-avatar E1）：reason 只在这里出现，普通界面看不到 */
function SoulLog() {
  const log = useSoulLog()
  return (
    <>
      <h2 className="section">{t('形象状态记录')}</h2>
      <div className="list-rows sq set-group">
        {log.length === 0 && <div className="set-row"><span className="xs tertiary">-</span></div>}
        {[...log].reverse().map((r, i) => (
          <div key={`${r.at}-${i}`} className="set-row set-unit">
            <span className="grow"><code className="small">{r.mood}{r.action ? ` · ${r.action}` : ''}{r.emoji ? ` ${r.emoji}` : ''}</code>
              <div className="xs tertiary">{r.session_id}{r.source ? ` · ${r.source}` : ''}{r.reason ? ` · ${r.reason}` : ''}</div></span>
            <code className="small">{new Date(r.at).toLocaleTimeString(locale)}</code>
          </div>
        ))}
      </div>
    </>
  )
}

/** 旧链接 settings?vnc=<id> / tab=vm → 浏览器页（替换历史记录，返回键不回到死链） */
function BrowserRedirect({ task }: { task: string | null }) {
  useEffect(() => { replaceRoute('browser', { task: task || undefined }) }, [task])
  return null
}
