// 设置 › 管理 › 某个功能 ›（#/admin?p=feature&id=<模块>）：这个功能的总开关、「在主栏显示」、子功能开关、它的设置去处。
// 管理页只放开关和放主栏，细项都在这里（用户 11-12 设置 IA 第 3 步）。开实验项（含实验子功能）先确认，关掉直接关（同 pages/Modules.tsx）。
// 数据：lib/featureDetail.ts（主栏页、设置去处）、lib/moduleGroups.ts（CHILD_OF 子功能）。Android 同一页是 ui/FeatureDetailScreen.kt。
import { useState } from 'react'
import { go, useConn, useCore } from '../lib/core'
import { t } from '../lib/i18n'
import { Icon } from '../components/Icon'
import { toast } from '../components/ui'
import { Switch } from '../components/ui'
import { ResourceStateView, isResourceReady, resourceError, resourceLoading, resourceNotFound, resourceReady } from '../components/ResourceStateView'
import type { ResourceState } from '../components/ResourceStateView'
import { ExperimentDialog, MergeRow, useSwitcher } from './Modules'
import { childrenOf, experimentAsk, groupOf, NO_SWITCH, PLAIN_CHILD } from '../lib/moduleGroups'
import { featureLinks, navPageOf } from '../lib/featureDetail'
import { ALL_NAV, MAIN_BAR_MAX, mainBar, NAV_MODULE, savePinned, togglePin, useNavPinned } from '../lib/tabOrder'
import { onOf, useModulesKnown } from '../lib/modules'
import type { ModuleInfo } from '../lib/modules'
import { CONN_UI } from '../lib/net'
import { router } from '../lib/router'
import { isDevMode } from '../lib/devMode'
import { groupEnabled } from '../config/group'

/** 「在主栏显示」下面那行：不放主栏时从哪进（侧栏只画主栏；移出主栏的功能在设置首页出现一行，lib/settingsRows.ts OWN_PAGE_ROWS） */
function offBarHint(page: string, label: string) {
  if (page === 'inspiration') return t('不放主栏时，从主要聊天里的「灵感」按钮进。所有设备一致')
  if (page === 'browser') return t('不放主栏时，从 设置 › 服务 进。所有设备一致')
  if (page === 'projects') return t('不放主栏时，从设置首页的「{0}」进。所有设备一致', t('团队项目'))
  if (['memory', 'skills', 'feed', 'goals', 'artifacts', 'diaries', 'workflows'].includes(page)) return t('不放主栏时，从设置首页的「{0}」进。所有设备一致', label)
  return t('所有设备一致')
}

export function FeatureDetail({ id }: { id: string }) {
  const core = useCore()
  const conn = useConn()
  const s = useSwitcher()
  const known = useModulesKnown()
  const pinned = useNavPinned()
  const [ask, setAsk] = useState<string | null>(null)
  // 这一条模块：显式标成 undefined，因为 ModuleTable 是 Record<string, ModuleInfo>，strict 模式下索引访问不会自己带上 undefined（表里真没有这一条时运行时就是 undefined）
  const entry: ModuleInfo | undefined = s.table[id]
  const tableEmpty = Object.keys(s.table).length === 0
  // 四态（spec §4.4，根治 F-10：以前只有两态——表里有就画、没有就永远显示那句占位文案，`?id=<不存在>` 因此永久卡住）。
  // 先后顺序：这一条在不在 → 表到没到 → 连不上。缓存里的表是权威的，断线时照常画内容或「找不到」，不让连接状态盖掉它。
  const st: ResourceState<ModuleInfo> = entry
    ? resourceReady(entry)
    : known && !tableEmpty
      ? resourceNotFound(id) // 表已知且非空 = Core 明确没有这一条（新版本删掉了，或旧 Core 不认识这个 id）
      : conn.error && (conn.fails ?? 0) >= CONN_UI.unreachableFails
        ? resourceError(t('当前网络连不上你的 Familiar。检查一下网络，或换个网络再试。'), () => core.retryNow(true)) // 门槛同顶部连接条（lib/net.ts CONN_UI），换线路那几秒不闪错误
        : resourceLoading() // 表还没到（没有缓存、服务端还没回）：旧代码那句占位文案只剩这一态
  const m = isResourceReady(st) ? st.data : undefined
  // 这一页的出口：来源栈优先回上一页，直达深链落到 管理 › 高级（同 lib/router.ts defaultBack 的 admin?p=feature 规则）；
  // not_found 和标题栏的返回键都走这里，别写死 go('admin')（那会丢掉「从哪进来的」）
  const back = () => router.back({ page: 'admin', q: { p: 'advanced' } })
  const page = navPageOf(id)
  const isOn = (p: string) => !NAV_MODULE[p] || onOf(s.table, known, NAV_MODULE[p])
  const mb = mainBar(pinned, isOn)
  const inBar = !!page && mb.bar.some((n) => n.page === page)
  // 这四项各自有独立开关，不把它们写成 Core 依赖，也不随项目开关批量启用。
  const related = id === 'project' ? ['iteration', 'team', 'review', 'share_sync'] : childrenOf(id)
  const allKids = related.filter((k) => s.table[k] && !s.table[k].core && !s.table[k].hidden)
  const kids = allKids.filter((k) => !PLAIN_CHILD.has(k))
  const plain = allKids.filter((key) => PLAIN_CHILD.has(key) && m?.enabled && isDevMode()) // 运行演示只在开发者模式下显示
  const links = featureLinks(id)
  const flip = (k: string, v: boolean) => (v && groupOf(k, s.table[k]) === 'experiment' && !PLAIN_CHILD.has(k) ? setAsk(k) : void s.apply(k, v))
  const pin = (v: boolean) => {
    if (!page) return
    const next = togglePin(mb.pinned, isOn, page, v)
    if (next === 'full') { toast(t('主栏最多放 {0} 个，先移掉一个', MAIN_BAR_MAX), { tone: 'bad' }); return }
    savePinned(next)
  }
  const label = ALL_NAV.find((n) => n.page === page)?.label
  const a = ask ? experimentAsk(s.table, ask) : null
  return (
    <div className="page-inner settings admin">
      <div className="cn-head">
        <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={back}><Icon name="back" /></button>
        <h1 className="t-card-title">{m?.name || id}</h1>
      </div>
      <ResourceStateView
        state={st}
        loading={<p className="t-caption admin-note">{t('加载中…')}</p>}
        notFound={
          // 找不到不是错误：不给「重试」（再试也还是没有），给的是「返回」这个出口
          <div className="empty">
            <div className="t-card-title">{t('找不到这个功能模块')}</div>
            <div className="t-body empty-text">{t('可能已移除，或当前 Familiar 版本不支持')}</div>
            <div className="empty-act"><button className="btn sm" onClick={back}>{t('返回')}</button></div>
          </div>
        }
      >
        {/* ready ⟺ m 有值（st 就是按 entry 造的）：这里再收窄一次类型，下面直接用 m.name / m.enabled */}
        {m && <>
          {m.summary && <p className="t-caption admin-note">{m.summary}</p>}
          <div className="list-rows sq set-group">
            <div className="set-row sna-row">
              <span className="grow">
                <span className="t-body">{t('开启')}</span>
                {m.core ? <span className="t-caption sna-desc">{t('基础功能，总是开着')}</span>
                  : groupOf(id, m) === 'experiment' ? <span className="t-caption sna-desc">{t('这个功能不在支持范围内，可能不完整。')}</span> : null}
              </span>
              {!m.core && <Switch on={m.enabled} label={m.name} disabled={s.busy === id || (NO_SWITCH.has(id) && m.enabled)} onChange={(v) => flip(id, v)} />}
            </div>
            {page && page !== 'chat' && (
              <div className={'set-row sna-row' + (m.enabled ? '' : ' sna-off')}>
                <span className="grow">
                  <span className="t-body">{t('在主栏显示')}</span>
                  <span className="t-caption sna-desc">{m.enabled ? offBarHint(page, label ?? m.name) : t('功能已关闭')}</span>
                </span>
                <Switch on={inBar} label={t('{0}：在主栏显示', label ?? m.name)} disabled={!m.enabled} onChange={pin} />
              </div>
            )}
          </div>
          {kids.length > 0 && <>
            <h2 className="t-section admin-h">{id === 'project' ? t('项目功能') : t('子功能')}</h2>
            {id === 'project' && <p className="t-caption admin-note">{t('开启团队和迭代记录后，可以在项目中发起模型任务。检视和分享可按需开启。')}</p>}
            <div className="list-rows sq set-group">
              {kids.map((k) => {
                const c = s.table[k]
                return (
                  <div key={k} className={'set-row sna-row' + (m.enabled ? '' : ' sna-off')}>
                    <span className="grow">
                      <span className="t-body">{c.name}</span>
                      <span className="t-caption sna-desc">{m.enabled ? c.summary : t('先打开「{0}」', m.name)}</span>
                    </span>
                    <Switch on={c.enabled} label={c.name} disabled={!m.enabled || s.busy === k} onChange={(v) => flip(k, v)} />
                  </div>
                )
              })}
            </div>
          </>}
          {/* 无团队版（VITE_GROUP=0）没有项目页可去：#/projects 会落回聊天，这里就别给一个点了没反应的按钮 */}
          {id === 'project' && m.enabled && groupEnabled && (
            <button className="btn primary" onClick={() => go('projects')}>{t('打开项目')}</button>
          )}
          {id === 'bots' && s.table.bots?.enabled && s.table.groups?.enabled && <div className="list-rows sq set-group"><MergeRow /></div>}
          {(links.length > 0 || plain.length > 0) && <>
            <h2 className="t-section admin-h">{t('设置')}</h2>
            <div className="list-rows sq set-group">
              {links.map((l) => (
                <button key={l.label} className="set-row sna-row" onClick={() => go(l.page, l.q)}>
                  <span className="grow t-body">{l.label}</span>
                  <Icon name="chev" />
                </button>
              ))}
              {plain.map((k) => (
                <div key={k} className="set-row sna-row">
                  <span className="grow t-body">{s.table[k].name}</span>
                  <Switch on={s.table[k].enabled} label={s.table[k].name} disabled={s.busy === k} onChange={(v) => flip(k, v)} />
                </div>
              ))}
            </div>
          </>}
        </>}
      </ResourceStateView>
      {ask && a && <ExperimentDialog a={a} onYes={() => { const k = ask; setAsk(null); void s.apply(k, true) }} onNo={() => setAsk(null)} />}
    </div>
  )
}
