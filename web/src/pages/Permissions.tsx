// 设置 > 权限（specs/settings-permissions.md）：macOS 壳里显示。「操作」三档（每次询问 / 始终允许 / 始终拒绝）按能力分 5 行；
// 「系统授权」列出本机用到的授权，实时读状态，点了弹系统授权框或跳系统设置；「记住的选择」列出审批卡上记下的长期选择，可撤销。
// 「被屏蔽的文件夹」（SP-24，照 Muse Blocked folders）：即使开了完全磁盘访问也不碰，存在原生，老版本壳不显示；判断在 macos BlockedPaths.swift。
// 三档和授权状态都在原生（bridge.ts permissions.*），Core 断线照常显示、照常能改；记住的选择走 Core grants.list / grants.revoke。
// 「这件事里不再问」（T-188）：还在做的事里的临时授权，走 grants.task.list / grants.revoke；没有时整段不显示。
// 「无限模式」单一开关（edition.get / edition.set，订阅 edition.updated 与 orchestration.updated）：同时管跨设备 / 跨 Agent 自主编排、
// 网页人机验证与手机系统授权；保留付费防火墙，绝不悄悄消耗付费 API key。
import { useEffect, useState, useSyncExternalStore } from 'react'
import { go, useCore, useEvents, useQuery } from '../lib/core'
import { Icon } from '../components/Icon'
import { Dialog, Menu, Switch, toast } from '../components/ui'
import {
  addBlockedFolder, isMacShell, openPermission, removeBlockedFolder, permissionsStore, refreshPermissions, relaunchApp, requestPermission, setPermission,
  type PermPolicy, type SysState,
} from '../lib/bridge'
import { locale, t } from '../lib/i18n'
import { userMessage } from '../lib/errors'
import { stamp } from '../lib/format'
import { phoneGrantText } from '../lib/approvalOptions'
import { taskGrantDetail, taskGrantTitle, type TaskGrant } from '../lib/taskGrants'
import { ExecModeSwitch } from '../components/ExecModeSwitch'
import { orchestrationSummary } from '../lib/orchestration'

const POLICY: [PermPolicy, string][] = [['ask', t('每次询问')], ['allow', t('始终允许')], ['deny', t('始终拒绝')]]

// 4.3：行名照 Muse，能力映射自定；needs = 始终允许时还要开的系统授权（4.7 联动），按顺序提示第一项没开的。
// 运行命令：辅助功能（osascript 点击、按键）、自动化（操作其他 App）都只在部分命令里用到，提示但不拦
const ACTIONS: { key: string; label: string; icon: string; needs?: string[] }[] = [
  { key: 'computer_control', label: t('操作电脑'), icon: 'monitor', needs: ['screen_recording'] },
  { key: 'system_run', label: t('运行命令'), icon: 'cmd', needs: ['accessibility', 'automation'] },
  { key: 'files_read', label: t('读取文件'), icon: 'file', needs: ['full_disk_access'] },
  { key: 'files_write', label: t('修改文件'), icon: 'edit', needs: ['full_disk_access'] },
  { key: 'clipboard_read', label: t('读取剪贴板'), icon: 'copy' },
]

// 4.5：只列当前能力用到的授权
const SYSTEM: { key: string; label: string; icon: string }[] = [
  { key: 'screen_recording', label: t('屏幕录制'), icon: 'monitor' },
  { key: 'full_disk_access', label: t('完全磁盘访问权限'), icon: 'file' },
  // 运行命令里用 osascript 点击、按键要辅助功能，操作其他 App 要自动化（-25211 / -1743）
  { key: 'accessibility', label: t('辅助功能'), icon: 'keyboard' },
  { key: 'automation', label: t('自动化'), icon: 'grid' },
]
const NEED_HINT: Record<string, string> = {
  screen_recording: t('还要开启屏幕录制。'),
  full_disk_access: t('还要开启完全磁盘访问权限。'),
  accessibility: t('还要开启辅助功能。'),
  automation: t('还要开启自动化。'),
}

/** 设置 › 权限：本机能力开关、系统授权、被屏蔽的文件夹与记住的选择。
 *  Agent 执行模式（read_only | workspace | full）只决定 Agent 读写本机文件与跑命令的自主范围。 */
export function Permissions() {
  // 无限模式在所有端都有（网页/桌面/手机同一份 Core 契约），所以放在外层：本机能力那几段各有各的空态，这一行照常在最底下
  return (
    <div className="stack perm">
      <PermissionsBody />
      <ExecModeSwitch settings />
      <UnrestrictedRow />
    </div>
  )
}

function PermissionsBody() {
  const p = useSyncExternalStore(permissionsStore.subscribe, permissionsStore.get)
  const legacy = useSyncExternalStore(permissionsStore.subscribe, permissionsStore.legacy)
  useEffect(() => {
    refreshPermissions()
    const vis = () => { if (document.visibilityState === 'visible') refreshPermissions() }
    document.addEventListener('visibilitychange', vis); window.addEventListener('focus', vis)
    return () => { document.removeEventListener('visibilitychange', vis); window.removeEventListener('focus', vis) }
  }, [])
  // 普通浏览器没有本机能力可管，只显示「记住的选择」（Muse 权限页的已保存授权，三端都有）
  if (!isMacShell()) return <><TaskGrants /><SavedChoices /></>
  // 老版本 Mac App 读不到档位和授权状态：只提示更新，记住的选择照常（Core 那边的）
  if (legacy && !p) return (
    <>
      <p className="t-caption perm-desc">{t('更新 Familiar 后才能在这里查看和修改本机权限。')}</p>
      <TaskGrants /><SavedChoices />
    </>
  )
  if (!p) return <><TaskGrants /><SavedChoices /></>  // 还没读到：不先画空白行和猜的档位
  const sys = p.system
  const restart = new Set(p?.needs_restart ?? [])
  const tapSystem = (key: string) => {
    const st = sys[key]
    if (restart.has(key)) return relaunchApp()
    if (st === 'restricted') return
    if (st === 'not_determined') return requestPermission(key)
    openPermission(key)
  }
  return (
    <>
      <section>
        <h2 className="t-section">{t('操作')}</h2>
        <div className="list-rows sq set-group">
          {ACTIONS.map((a) => {
            const v = p.actions[a.key] ?? 'ask'
            // 读不到的（unknown，如系统事件没在运行时的自动化）不提示，免得开了也一直提示
            const missing = v === 'allow' ? a.needs?.find((n) => sys[n] && sys[n] !== 'granted' && sys[n] !== 'unknown') ?? null : null
            return (
              <div key={a.key} className="set-row perm-row">
                <Icon name={a.icon} size={20} />
                <span className="grow perm-text">
                  <span className="t-body perm-name">{a.label}</span>
                  {missing && <button className="t-caption perm-need" onClick={() => tapSystem(missing)}>{NEED_HINT[missing]}</button>}
                </span>
                {/* fixed：挂到 body。set-group 卡片 overflow:hidden，挂在行内会被卡片底边裁掉（0.3.7 B5：「始终拒绝」看不到） */}
                <Menu fixed label={a.label} icon="expand" btnClass="perm-pick t-caption" text={POLICY.find(([k]) => k === v)?.[1]}
                  items={POLICY.map(([k, l]) => ({ label: l, checked: k === v, radio: true, onSelect: () => { if (k !== v) setPermission(a.key, k) } }))} />
              </div>
            )
          })}
        </div>
      </section>
      <section>
        <h2 className="t-section">{t('系统授权')}</h2>
        <div className="list-rows sq set-group">
          {SYSTEM.filter((s) => sys[s.key]).map((s) => <SystemRow key={s.key} label={s.label} icon={s.icon} state={sys[s.key]} restart={restart.has(s.key)} onTap={() => tapSystem(s.key)} />)}
          <button type="button" className="set-row perm-row" onClick={() => go('settings', { p: 'notifications' })}>
            <Icon name="bell" size={20} />
            <span className="grow t-body">{t('通知设置')}</span>
            <span className="set-chev"><Icon name="chev" /></span>
          </button>
        </div>
      </section>
      {p.blocked_folders && (
        <section>
          <h2 className="t-section">{t('被屏蔽的文件夹')}</h2>
          <div className="list-rows sq set-group">
            {p.blocked_folders.length === 0 && <div className="set-row perm-row"><span className="grow t-caption perm-desc">{t('还没有屏蔽的文件夹。')}</span></div>}
            {p.blocked_folders.map((f) => (
              <div key={f.path} className="set-row perm-row">
                <Icon name="folder" size={20} />
                <span className="grow t-body perm-path" title={f.name}>{f.name}</span>
                <button className="perm-revoke t-caption" aria-label={`${t('移除@@blocked')} ${f.name}`} onClick={() => unblock(f)}>{t('移除@@blocked')}</button>
              </div>
            ))}
            <button className="set-row perm-row" onClick={() => addBlocked()}>
              <Icon name="plus" size={20} />
              <span className="grow t-body perm-name perm-add">{t('添加文件夹')}</span>
            </button>
          </div>
        </section>
      )}
      <TaskGrants /><SavedChoices />
    </>
  )
}

// 添加：重复或已被上级覆盖时给提示；移除会放开访问，给 5 秒撤销。Muse 这两处的交互未取证，自定
async function addBlocked() {
  const r = await addBlockedFolder()
  if (r?.status === 'exists') toast(t('{0} 已经在屏蔽列表里了', r.name))
  else if (r?.status === 'covered') toast(t('已屏蔽的 {0} 包含这个文件夹，不用再加', r.name))
}

async function unblock(f: { path: string; name: string }) {
  await removeBlockedFolder(f.path)
  toast(t('已不再屏蔽 {0}', f.name), { action: { label: t('撤销'), run: () => { void addBlockedFolder(f.path) } } })
}

function SystemRow({ label, icon, state, restart, onTap }: { label: string; icon: string; state: SysState; restart: boolean; onTap: () => void }) {
  // 4.7 状态表
  const [text, on, chev] = restart ? [t('重新打开'), true, false]
    : state === 'granted' ? [t('已开启'), false, true]
    : state === 'restricted' ? [t('已被限制'), false, false]
    : state === 'unknown' ? [t('去设置'), false, true]
    : [t('去开启'), true, false]
  return (
    <button className="set-row perm-row" disabled={state === 'restricted'} aria-label={`${label}${text ? t('，') + text : ''}`} onClick={onTap}>
      <Icon name={icon} size={20} />
      <span className="grow perm-text">
        <span className="t-body perm-name">{label}</span>
        {restart && <span className="t-caption">{t('打开 Familiar 后才会生效。')}</span>}
      </span>
      <span className={`t-caption perm-state ${on ? 'on' : ''}`}>{text}</span>
      <span className="set-chev" aria-hidden style={chev ? undefined : { visibility: 'hidden' }}><Icon name="chev" /></span>
    </button>
  )
}

// ---- 4.14 记住的选择（Core grants.list / grants.revoke）
export type Grant = {
  grant_id: string; tool: string; effect: 'allow' | 'deny'; scope_kind: string; scope_value: string | null; lifetime: 'durable'; scope_type: string | null; scope_title?: string
  channel?: string | null; created_at?: number; source_approval?: { approval_id: string; origin: string } | null
  /** C3：危险命令授权的有效期与次数上限（W02 的 grants 表新增 uses / max_uses；expires_at 由 grants.list 转成毫秒，
   *  老库 / 存量永久授权是 null）。界面必须把剩余时间与剩余次数写出来——「以后不用问」不再等于永久全局放权。 */
  expires_at?: number | null; uses?: number | null; max_uses?: number | null
  /** 手机 App 里的发送 / 删除放权（app 为 null = 所有 App）；scope_value 形如 com.tencent.mm:outbound，不显示 */
  phone?: { app: string | null; risk: 'outbound' | 'destructive' } | null
  /** 危险命令的类（T-041）：「这一类以后不用问」，所有设备生效；在「危险命令的类」一段单列 */
  danger?: { key: string; label: string } | null
}
const TOOL_LABEL: Record<string, string> = {
  'message.send': t('发消息@@grant'), 'device.invoke': t('用手机发送'), 'browser.submit': t('在网页上提交'), 'browser.files': t('在网页上传文件'),
}
// 按渠道记下的选择（grants.list 的 channel）：「所有邮件」这类；按收件人的在后面补一个「（短信）」之类的尾注
const CHANNEL_ALL: Record<string, string> = { email: t('所有邮件'), sms: t('所有短信'), call: t('所有电话'), message: t('所有消息'), notification: t('所有通知回复') }
const CHANNEL_NAME: Record<string, string> = { email: t('邮件'), sms: t('短信'), call: t('电话'), message: t('消息'), notification: t('通知回复') }
const ORIGIN_LABEL: Record<string, string> = {
  chat: t('聊天里的审批卡'), schedule: t('定时任务的审批卡'), idea: t('点子的审批卡'), feed: t('动态的审批卡'), proactive: t('主动提醒的审批卡'),
}
/** 第二行：动作类型 · 什么时候记下的 · 来自哪张审批卡 */
export function grantDetail(g: Grant): string {
  const act = g.phone ? t('在手机 App 里操作') : TOOL_LABEL[g.tool] ?? (g.channel === 'web' ? TOOL_LABEL['browser.submit'] : g.channel ? CHANNEL_NAME[g.channel] : g.tool.startsWith('connector:') ? t('服务') : undefined) ?? ''
  const src = g.source_approval ? ORIGIN_LABEL[g.source_approval.origin] : ''
  return [act.charAt(0).toUpperCase() + act.slice(1), g.created_at ? t('{0} 记下', stamp(g.created_at)) : '', src && t('来自{0}', src)].filter(Boolean).join(' · ')
}
export function grantLabel(g: Grant): string {
  const v = g.scope_value || ''
  const ch = g.channel ? CHANNEL_NAME[g.channel] : ''
  const what = g.scope_kind === 'recipient' ? (ch ? t('发给 {0}（{1}）', v, ch) : t('发给 {0}', v))
    : g.scope_kind === 'channel' ? (CHANNEL_ALL[v] ?? t('这类操作'))
    : g.scope_kind === 'connector_all_actions' && v ? t('{0} 的操作', v)
    : g.scope_kind === 'workflow' && v ? t('运行工作流 {0}', v.split('@')[0])
    : g.scope_kind === 'domain' ? t('在 {0} 上', v)
    : g.scope_kind === 'destination' ? t('发到 {0}', v)
    : g.scope_kind === 'entity' && v ? v
    : TOOL_LABEL[g.tool] ?? t('这类操作')
  const phone = g.phone ? phoneGrantText(g.phone.app, g.phone.risk, g.effect) : ''
  const head = phone || ( g.effect === 'allow' ? t('始终允许：{0}', what) : t('始终拒绝：{0}', what))
  // 和审批卡的说法一致（cards-approval）：定时任务 / 点子 / 动态来源的写明是哪一个
  if (g.scope_type === 'schedule') return head + (g.scope_title ? t('（只对定时任务「{0}」）', g.scope_title) : t('（只对这个定时任务）'))
  if (g.scope_type === 'idea') return head + (g.scope_title ? t('（只对点子「{0}」）', g.scope_title) : t('（只对这个点子）'))
  if (g.scope_type === 'feed') return head + t('（只对动态）')
  return g.scope_type ? head + t('（只对这个任务）') : head
}

/** 还剩多久到期 / 还能免问几次（C3：会话级 8 小时 + 20 次）。
 *  expires_at 是毫秒（Core grants.list 已经用 ms() 转过）；两个字段都没有（老 Core、存量永久授权）→ 空串，不编。 */
export function grantLeft(g: Pick<Grant, 'expires_at' | 'uses' | 'max_uses'>, now = Date.now()): string {
  const out: string[] = []
  if (g.expires_at != null && Number.isFinite(g.expires_at)) {
    const left = g.expires_at - now
    if (left <= 0) out.push(t('已到期，下次会重新问你'))
    else {
      const mins = Math.ceil(left / 60_000)
      out.push(mins >= 60 ? t('还剩约 {0} 小时', Math.floor(mins / 60)) : t('还剩约 {0} 分钟', Math.max(1, mins)))
    }
  }
  if (g.max_uses != null && Number.isFinite(g.max_uses)) {
    const used = g.uses != null && Number.isFinite(g.uses) ? Math.max(0, g.uses) : 0
    const left = Math.max(0, Math.round(g.max_uses) - Math.round(used))
    out.push(left > 0 ? t('还能免问 {0} 次', left) : t('次数用完了，下次会重新问你'))
  }
  return out.join(' · ')
}

/** 危险命令的类一行的第二行：哪天记下 · 还剩多久 / 几次 · 在审批卡上点的 / 在聊天里说的 */
export function dangerDetail(g: Grant): string {
  const day = g.created_at ? new Date(g.created_at).toLocaleDateString(locale, { month: 'short', day: 'numeric' }) : ''
  return [day ? t('{0}记下', day) : '', grantLeft(g), g.source_approval ? t('在审批卡上点的') : t('在聊天里说的')].filter(Boolean).join(' · ')
}

function SavedChoices() {
  const c = useCore()
  const q = useQuery<{ grants: Grant[] }>('grants.list', {}, ['approval.decided'])
  const all = q.data?.grants ?? []
  const list = all.filter((g) => !g.danger)
  const danger = all.filter((g) => !!g.danger)
  const revoke = async (g: Grant) => {
    q.setData({ grants: all.filter((x) => x.grant_id !== g.grant_id) })
    try { await c.request('grants.revoke', { grant_id: g.grant_id }); toast(t('已撤销，下次会重新弹审批卡问你')) } catch (e) {
      // 已经不在了（别处撤过）：结果一样，不提示；其他失败用按渠道语言的文案（userMessage 不透出 Core 原文），再按 Core 重排
      if ((e as { code?: string })?.code !== 'not_found') toast(g.danger ? t('没能撤掉，请再试一次') : userMessage(e), { tone: 'bad' })
      q.refetch()
    }
  }
  if (q.error && !q.data) return null  // 断线时只隐藏这一段，上面两段照常（4.8）
  return (
    <>
    {danger.length > 0 && (
      <section>
        <h2 className="t-section">{t('危险命令的类')}</h2>
        <div className="list-rows sq set-group">
          {danger.map((g) => (
            <div key={g.grant_id} className="set-row perm-row">
              <span className="grow perm-text">
                <span className="t-body">{t('{0} · 以后不用问', g.danger!.label)}</span>
                <span className="t-caption">{dangerDetail(g)}</span>
              </span>
              <button className="perm-revoke t-caption" aria-label={t('撤掉「{0}」', g.danger!.label)} onClick={() => revoke(g)}>{t('撤掉')}</button>
            </div>
          ))}
        </div>
      </section>
    )}
    <section>
      <h2 className="t-section">{t('记住的选择')}</h2>
      {q.data && !list.length
        ? <div className="list-rows sq set-group"><div className="set-row perm-row"><span className="grow perm-text"><span className="t-body perm-none">{t('还没有记住的选择')}</span></span></div></div>
        : (
          <div className="list-rows sq set-group">
            {list.map((g) => {
              const label = grantLabel(g), detail = grantDetail(g)
              return (
                <div key={g.grant_id} className="set-row perm-row">
                  <span className="grow perm-text">
                    <span className="t-body">{label}</span>
                    {detail && <span className="t-caption">{detail}</span>}
                  </span>
                  <button className="perm-revoke t-caption" aria-label={`${t('撤销@@grant')} ${label}`} onClick={() => revoke(g)}>{t('撤销@@grant')}</button>
                </div>
              )
            })}
          </div>
        )}
    </section>
    </>
  )
}

// ---- 这件事里不再问（Core grants.task.list / grants.revoke）
function TaskGrants() {
  const c = useCore()
  const q = useQuery<{ grants: TaskGrant[] }>('grants.task.list')
  const list = q.data?.grants ?? []
  const revoke = async (g: TaskGrant) => {
    q.setData({ grants: list.filter((x) => x.grant_id !== g.grant_id) })
    try { await c.request('grants.revoke', { grant_id: g.grant_id }); toast(t('已撤销，这件事里再做同类的会重新问你')) } catch (e) {
      if ((e as { code?: string })?.code !== 'not_found') toast(userMessage(e), { tone: 'bad' })
      q.refetch()
    }
  }
  if (!list.length) return null  // 没有在做的事带着这类授权：整段不显示（断线时同样不显示）
  return (
    <section>
      <h2 className="t-section">{t('这件事里不再问')}</h2>
      <div className="list-rows sq set-group">
        {list.map((g) => (
          <div key={g.grant_id} className="set-row perm-row">
            <span className="grow perm-text">
              <span className="t-body">{taskGrantTitle(g)}</span>
              <span className="t-caption">{taskGrantDetail(g)}</span>
            </span>
            <button className="perm-revoke t-caption" aria-label={`${t('撤销@@grant')} ${taskGrantTitle(g)}`} onClick={() => revoke(g)}>{t('撤销@@grant')}</button>
          </div>
        ))}
      </div>
    </section>
  )
}

// ---- 无限模式（edition.get / edition.set，proto/CONTRACT.md）：edition.unrestricted 与 orchestration.unlimited 统一成同一个开关，
// 用 edition.set 读写（v0.6.3 Core 与当前 Core 都支持），同时订阅 edition.updated / orchestration.updated。
// 打开前先确认，关掉直接生效；Core 没有 edition.get 时整行不显示。
type EditionState = { unrestricted: boolean; overridden: boolean }

export function UnrestrictedRow() {
  const core = useCore()
  const [edition, setEdition] = useState<EditionState | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    core.request<EditionState>('edition.get', {}).then(setEdition, () => setEdition(null))
  }, [core])
  useEvents(['edition.updated', 'orchestration.updated'], (event) => {
    const payload = event.payload as { unrestricted?: unknown; unlimited?: unknown; overridden?: unknown } | undefined
    if (!payload) return
    let next: boolean
    if (typeof payload.unrestricted === 'boolean') next = payload.unrestricted
    else if (typeof payload.unlimited === 'boolean') next = payload.unlimited
    else return
    setEdition((prev) => ({
      unrestricted: next,
      overridden: typeof payload.overridden === 'boolean' ? payload.overridden : (prev?.overridden ?? false),
    }))
  })
  if (!edition) return null
  const apply = async (enabled: boolean) => {
    setConfirming(false); setSaving(true)
    try {
      setEdition(await core.request<EditionState>('edition.set', { unrestricted: enabled }))
      toast(enabled ? t('已开启无限模式') : t('已关闭无限模式'), { tone: 'ok' })
    } catch (error) {
      toast(userMessage(error), { tone: 'bad' })
    } finally {
      setSaving(false)
    }
  }
  return (
    <>
      <section>
        <h2 className="t-section">{t('无限模式')}</h2>
        <div className="list-rows sq set-group">
          <div className="set-row sna-row">
            <span className="grow">
              <span className="t-body">{t('无限模式')}</span>
              <span className="t-caption sna-desc">{orchestrationSummary({ unlimited: edition.unrestricted, overridden: edition.overridden }, t)}</span>
            </span>
            <Switch on={edition.unrestricted} label={t('无限模式')} disabled={saving} onChange={(next) => { if (next) setConfirming(true); else void apply(false) }} />
          </div>
        </div>
      </section>
      {confirming && (
        <Dialog title={t('开启无限模式？')} onClose={() => setConfirming(false)}>
          <p className="t-body" style={{ margin: '0 0 16px' }}>
            {t('开启后，Familiar 可以在本机免费模型、已配对设备和外部 Agent 之间自主编排（跨设备 / 跨 Agent），并自动处理网页人机验证、在手机上替你打开无障碍等系统授权。绝不会悄悄消耗你的付费 API key：付费 API 授权、设备授权和并发上限都保持不变。随时可以在这里关掉。')}
          </p>
          <div className="row" style={{ justifyContent: 'flex-end' }}>
            <button className="btn" onClick={() => setConfirming(false)}>{t('取消')}</button>
            <button className="btn primary" onClick={() => void apply(true)}>{t('开启')}</button>
          </div>
        </Dialog>
      )}
    </>
  )
}
