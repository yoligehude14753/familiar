// Admin Console（WP-12）：企业版的治理面向导，砍掉日常编码主视图，只留四块：
//   ① 实例与设备总览   ② 共享目录与项目交接   ③ 跨用户只读巡检   ④ 全局合规策略与审计
//
// 这个组件只呈现、不越权：所有动作都通过注入的 rpc 打到管理面（admin.*），
// 跨用户那一页的写入口一律是禁用态（管理面只读这条规矩在后端也是硬的：403 readonly_admin_violation）。
// 文案不包 t()：英文词典 web/src/i18n/en.ts 由 edition 门控那条线统一补；包了 t() 而字典没键会让 check:i18n 报缺译。
import { useCallback, useEffect, useState, type CSSProperties } from 'react'

import { BreakGlassBanner, type BreakGlassBannerProps } from './BreakGlassBanner'
import {
  ADMIN_METHODS,
  GOVERNANCE_VIEWS,
  type AdminRpc,
  type BreakGlassState,
  type GovernanceView,
  type InstanceRow,
} from './protocol'

const VIEW_TITLE: Record<GovernanceView, string> = {
  instances: '实例与设备总览',
  handover: '共享目录与项目交接',
  cross_user_readonly: '跨用户只读巡检',
  policy_and_audit: '全局合规策略与审计',
}

const VIEW_HINT: Record<GovernanceView, string> = {
  instances: '这台电脑上有几个人的实例、各自数据在哪、多久没动过；设备撤销也在这里。',
  handover: '把共享项目原样交给另一个人：先出清单和哈希，再复制，复制完逐文件比对。',
  cross_user_readonly: '查阅同事的项目与账本时只有读入口；每次查阅先写审计、再留透明记录。',
  policy_and_audit: '全局策略优先于本地设置；审计链可以随时校验，改一个字节就断。',
}

const CARD: CSSProperties = {
  border: '1px solid var(--fill-divider)',
  borderRadius: 10,
  padding: 14,
  background: 'var(--fill-primary)',
  marginBottom: 12,
}
const LABEL: CSSProperties = { display: 'block', fontSize: 12, opacity: 0.6, marginBottom: 4 }
const INPUT: CSSProperties = {
  width: '100%',
  padding: '6px 8px',
  border: '1px solid var(--fill-divider)',
  background: 'var(--fill-input)',
  borderRadius: 6,
  fontSize: 13,
  boxSizing: 'border-box',
}
const BUTTON: CSSProperties = {
  padding: '6px 12px',
  borderRadius: 6,
  border: '1px solid var(--fill-divider)',
  background: 'var(--fill-secondary)',
  fontSize: 13,
  cursor: 'pointer',
}
const TABLE: CSSProperties = { width: '100%', borderCollapse: 'collapse', fontSize: 13 }
const TH: CSSProperties = { textAlign: 'left', padding: '6px 8px', borderBottom: '1px solid var(--fill-divider)', fontWeight: 600 }
const TD: CSSProperties = { padding: '6px 8px', borderBottom: '1px solid var(--fill-divider)' }

export type AdminConsoleProps = {
  /** 管理面调用（CoreClient.request 的形状）。没接进来时页面只显示骨架与说明。 */
  rpc?: AdminRpc
  /** 管理员模式状态（后端 admin.break_glass.status）。 */
  breakGlass?: BreakGlassState
  /** 一键退出管理员模式（后端 admin.break_glass.exit）。 */
  onExitBreakGlass?: () => void | Promise<void>
  /** 实例发现扫哪个目录（测试 / 自建部署用；线上留空）。 */
  instancesRoot?: string
  /** 全局策略文件位置（线上留空 = 系统默认只读路径）。 */
  policyPath?: string
  /** 初始打开的视图。 */
  initialView?: GovernanceView
}

function asInstances(payload: unknown): InstanceRow[] {
  if (!payload || typeof payload !== 'object') return []
  const rows = (payload as { instances?: unknown }).instances
  if (!Array.isArray(rows)) return []
  return rows.filter((row): row is InstanceRow => !!row && typeof row === 'object' && typeof (row as InstanceRow).user === 'string')
}

function asRecord(payload: unknown): Record<string, unknown> {
  return payload && typeof payload === 'object' ? (payload as Record<string, unknown>) : {}
}

export function AdminConsole({
  rpc,
  breakGlass,
  onExitBreakGlass,
  instancesRoot,
  policyPath,
  initialView = 'instances',
}: AdminConsoleProps) {
  const [view, setView] = useState<GovernanceView>(initialView)
  const [rows, setRows] = useState<InstanceRow[]>([])
  const [overview, setOverview] = useState<Record<string, unknown>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string>('')

  const active = breakGlass?.active === true

  const call = useCallback(
    async (method: string, params?: Record<string, unknown>): Promise<unknown> => {
      if (!rpc) throw new Error('还没有接上管理面')
      return rpc(method, params)
    },
    [rpc],
  )

  const refreshInstances = useCallback(async () => {
    setBusy(true)
    setError('')
    try {
      const payload = await call(ADMIN_METHODS.instances, instancesRoot ? { instances_root: instancesRoot } : undefined)
      setRows(asInstances(payload))
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure))
    } finally {
      setBusy(false)
    }
  }, [call, instancesRoot])

  const refreshOverview = useCallback(async () => {
    try {
      setOverview(asRecord(await call(ADMIN_METHODS.overview, policyPath ? { policy_path: policyPath } : undefined)))
    } catch {
      setOverview({})
    }
  }, [call, policyPath])

  useEffect(() => {
    if (!rpc) return
    if (view === 'instances') void refreshInstances()
    if (view === 'policy_and_audit') void refreshOverview()
  }, [view, rpc, refreshInstances, refreshOverview])

  const bannerProps: BreakGlassBannerProps = {
    state: { active, admin_id: breakGlass?.admin_id, reason: breakGlass?.reason,
             remaining_seconds: breakGlass?.remaining_seconds, expires_at: breakGlass?.expires_at ?? undefined },
    onExit: onExitBreakGlass ?? (() => undefined),
  }

  return (
    <div style={{ minHeight: '100%', background: 'var(--bg-primary)', paddingTop: active ? 44 : 0 }}>
      <BreakGlassBanner {...bannerProps} />

      <div style={{ maxWidth: 980, margin: '0 auto', padding: 18 }}>
        <header style={{ marginBottom: 14 }}>
          <h1 style={{ fontSize: 19, margin: 0 }}>管理面</h1>
          <p style={{ margin: '4px 0 0', fontSize: 13, opacity: 0.66 }}>
            这里只有治理视图，没有日常编码界面。{active ? '' : '进入管理员模式后各项才可操作。'}
          </p>
        </header>

        <nav style={{ display: 'flex', gap: 8, marginBottom: 14, flexWrap: 'wrap' }}>
          {GOVERNANCE_VIEWS.map((item) => (
            <button
              key={item}
              type="button"
              onClick={() => setView(item)}
              aria-pressed={view === item}
              style={view === item ? { ...BUTTON, background: 'var(--button-primary)', color: 'var(--on-accent)' } : BUTTON}
            >
              {VIEW_TITLE[item]}
            </button>
          ))}
        </nav>

        <section style={CARD}>
          <h2 style={{ fontSize: 15, margin: '0 0 6px' }}>{VIEW_TITLE[view]}</h2>
          <p style={{ margin: '0 0 12px', fontSize: 13, opacity: 0.66 }}>{VIEW_HINT[view]}</p>

          {view === 'instances' ? (
            <div>
              <div style={{ display: 'flex', gap: 8, marginBottom: 10 }}>
                <button type="button" style={BUTTON} disabled={busy || !rpc} onClick={() => void refreshInstances()}>
                  {busy ? '读取中…' : '刷新总览'}
                </button>
              </div>
              <table style={TABLE}>
                <thead>
                  <tr>
                    <th style={TH}>使用这台电脑的人</th>
                    <th style={TH}>数据目录</th>
                    <th style={TH}>版本</th>
                    <th style={TH}>多久没动</th>
                    <th style={TH}>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.length === 0 ? (
                    <tr>
                      <td style={TD} colSpan={5}>{rpc ? '还没有读到实例' : '骨架：接上管理面后这里列出本机各人的实例'}</td>
                    </tr>
                  ) : (
                    rows.map((row) => (
                      <tr key={row.user}>
                        <td style={TD}>{row.user}</td>
                        <td style={TD}>{row.data_dir || '-'}</td>
                        <td style={TD}>{row.version || '-'}</td>
                        <td style={TD}>{row.idle_seconds == null ? '-' : `${Math.round(row.idle_seconds)} 秒`}</td>
                        <td style={TD}>撤销设备（进管理员模式后可点）</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          ) : null}

          {view === 'handover' ? (
            <div style={{ display: 'grid', gap: 10 }}>
              <label style={LABEL}>
                项目目录
                <input style={INPUT} placeholder="要交出去的项目根目录" disabled={!active} />
              </label>
              <label style={LABEL}>
                交给谁（目标目录）
                <input style={INPUT} placeholder="目标位置（另一个人或另一个共享根）" disabled={!active} />
              </label>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" style={BUTTON} disabled={!active}>先出清单与哈希</button>
                <button type="button" style={BUTTON} disabled={!active}>执行交接</button>
              </div>
              <p style={{ margin: 0, fontSize: 12, opacity: 0.6 }}>
                交接先写审计再复制，复制完逐文件比对哈希；目标目录会留下交接凭据。
              </p>
            </div>
          ) : null}

          {view === 'cross_user_readonly' ? (
            <div style={{ display: 'grid', gap: 10 }}>
              <label style={LABEL}>
                看谁的项目
                <input style={INPUT} placeholder="同事的项目根目录" disabled={!active} />
              </label>
              <label style={LABEL}>
                看哪个资源
                <input style={INPUT} placeholder="项目内相对路径，例如 ledger.jsonl" disabled={!active} />
              </label>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" style={BUTTON} disabled={!active}>只读查看</button>
                <button type="button" style={{ ...BUTTON, opacity: 0.5, cursor: 'not-allowed' }} disabled>
                  写入（管理面只读）
                </button>
              </div>
              <p style={{ margin: 0, fontSize: 12, opacity: 0.6 }}>
                查阅前先写审计链并落盘；写不进去就直接拒绝返回数据。查阅成功后目标项目会多一条透明记录。
              </p>
            </div>
          ) : null}

          {view === 'policy_and_audit' ? (
            <div style={{ display: 'grid', gap: 10 }}>
              <div style={{ fontSize: 13 }}>
                <div style={{ marginBottom: 6 }}>
                  全局策略：
                  {typeof overview.policy === 'object' && overview.policy
                    ? ` ${JSON.stringify(overview.policy)}`
                    : ' 还没读到（接上管理面后显示策略快照与来源路径）'}
                </div>
                <div>
                  管理员模式：
                  {active ? ` 进行中，理由「${breakGlass?.reason || '未填写'}」` : ' 未启用'}
                </div>
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" style={BUTTON} disabled={!rpc} onClick={() => void refreshOverview()}>刷新策略快照</button>
                <button type="button" style={BUTTON} disabled>校验审计链（命令行 pam-admin audit verify）</button>
              </div>
              <p style={{ margin: 0, fontSize: 12, opacity: 0.6 }}>
                全局策略在受保护路径上只读，优先级高于本地设置；本地想开云端检视会被锁住。
              </p>
            </div>
          ) : null}

          {error ? <p style={{ margin: '10px 0 0', fontSize: 12, color: '#c2181f' }}>{error}</p> : null}
        </section>
      </div>
    </div>
  )
}
