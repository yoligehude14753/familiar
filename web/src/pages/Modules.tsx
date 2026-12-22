// 设置 › 管理 › 功能开关（docs/design/modules.md）：按用途分组（B 方案，和设置根页同一套：主功能 / 助理能力 / 后台与主动 / 数据来源 / 模型与算力 / 安全与隐私 / 外观与人格），
// 一行名字 + 一句说明 + 开关，点名字或「›」进这个功能的详情页（pages/FeatureDetail.tsx）。子功能（moduleGroups.ts CHILD_OF）不在这里列，在所属功能的详情页里开关；
// 搜索不给关（NO_SWITCH，已经关着的仍列出来）。记忆、产物是基础功能，不能关，只给「›」进详情页（里面有子功能和放主栏）。
// 默认关的都在折叠的「实验」组（T-524）：底部「实验 ›」进二级页（#/admin?p=experiments），打开实验项先确认，关掉直接关。
// 关掉不再确认（数据保留，再开就回来），关完用提示说明一起关掉了哪些，并给「撤销」。
// 数据 modules.list / modules.set（proto/CONTRACT.md「功能模块」）；名字、说明、组由 Core 按实例语言下发，组名端上按 group id 显示。
import { Fragment, useState } from 'react'
import { go, useCore } from '../lib/core'
import { forPlatform, useModules, type ModuleTable } from '../lib/modules'
import { CHILD_OF, CORE_WITH_DETAIL, NO_SWITCH, experimentAsk, groupLabel, splitGroups } from '../lib/moduleGroups'
import { isIosShell, isMacShell } from '../lib/bridge'
import { t } from '../lib/i18n'
import { Dialog, toast } from '../components/ui'
import { Icon } from '../components/Icon'
import { isDevMode } from '../lib/devMode'
import { Switch } from '../components/ui'
import { useMerged } from '../lib/bots'

export function useSwitcher() {
  const c = useCore()
  const table = useModules()
  const [busy, setBusy] = useState<string | null>(null)
  const names = (ids: string[]) => ids.map((k) => table[k]?.name || k).join(t('、'))
  const apply = async (id: string, enabled: boolean, undoing = false) => {
    setBusy(id)
    try {
      // 表只认 hello_ok 和 modules.updated（事件流按 seq 有序）；回包里的 modules 不再整表替换，迟到的旧回包盖不掉新事件（r2 S21-F3）
      const r = await c.request<any>('modules.set', { id, enabled })
      if (enabled) {
        if (r?.requirements_enabled?.length) toast(t('已一并打开：{0}', names(r.requirements_enabled)), { tone: 'ok' })
        return
      }
      // 关掉不再先确认：数据都保留，再打开就回来。提示里写明一起关掉了哪些，「撤销」把它们都打开
      const down: string[] = r?.dependents_disabled ?? []
      const name = table[id]?.name || id
      toast(down.length ? t('已关掉「{0}」，一并关掉：{1}。数据都保留。', name, names(down)) : t('已关掉「{0}」，数据都保留。', name),
        undoing ? {} : { action: { label: t('撤销'), run: () => { void (async () => { await apply(id, true, true); for (const d of down) await apply(d, true, true) })() } } })
    } catch { toast(t('没改成，稍后再试'), { tone: 'bad' }) } finally { setBusy(null) }
  }
  const platform = isIosShell() ? 'ios' : isMacShell() ? 'macos' : 'web'
  // 只列这一端用得上的（安卓专属的「默认助理」在 Mac / 浏览器里不列）
  const rows = Object.entries(table).filter(([id, m]) => !m.core && !m.hidden && forPlatform(id, m, platform) && !CHILD_OF[id] && !(NO_SWITCH.has(id) && m.enabled))
  const split = splitGroups(rows)
  const cores = CORE_WITH_DETAIL.filter((id) => table[id]).map((id) => [id, table[id]] as [string, ModuleTable[string]])
  const groups = cores.length && !split.groups.some(([g]) => g === 'main') ? [['main', []] as (typeof split.groups)[number], ...split.groups] : split.groups
  return { table, busy, apply, names, platform, experiments: split.experiments, groups: groups.map(([g, r]) => [g, g === 'main' ? [...cores, ...r] : r] as typeof groups[number]) }
}

function Row({ id, m, table, busy, names, onFlip }: { id: string; m: ModuleTable[string]; table: ModuleTable; busy: string | null; names: (ids: string[]) => string; onFlip: (v: boolean) => void }) {
  return (
    <Fragment>
      <div className="set-row sna-row">
        <button className="grow mod-open" aria-label={t('{0} 详情', m.name)} onClick={() => go('admin', { p: 'feature', id })}>
          <span className="t-body">{m.name}</span>
          <span className="t-caption sna-desc">{m.core ? t('基础功能，总是开着') : m.summary}{m.requires?.length ? ` · ${t('需要：{0}', names(m.requires))}` : ''}</span>
        </button>
        {!m.core && <Switch on={m.enabled} label={m.name} disabled={busy === id} onChange={onFlip} />}
        <button className="icon-btn mod-chev" aria-label={t('{0} 详情', m.name)} title={t('详情')} onClick={() => go('admin', { p: 'feature', id })}><Icon name="chev" /></button>
      </div>
    </Fragment>
  )
}

export function Modules() {
  const s = useSwitcher()
  return (
    <div className="stack mod-groups">
      {s.groups.map(([g, rows]) => (
        <section key={g}>
          <h3 className="t-caption admin-cat">{groupLabel(g)}</h3>
          <div className="list-rows sq set-group">
            {rows.map(([id, m]) => <Row key={id} id={id} m={m} table={s.table} busy={s.busy} names={s.names} onFlip={(v) => void s.apply(id, v)} />)}
          </div>
        </section>
      ))}
      {s.experiments.length > 0 && isDevMode() && ( // 实验组只给开发者模式（D-SET-05）：普通用户看不到「不在支持范围内」的入口
        <div className="list-rows sq set-group">
          <button className="set-row sna-row" onClick={() => go('admin', { p: 'experiments' })}>
            <span className="grow">
              <span className="t-body">{t('实验')}</span>
              <span className="t-caption sna-desc">{t('这些不在支持范围内，可能不完整。')}</span>
            </span>
            <Icon name="chev" />
          </button>
        </div>
      )}
    </div>
  )
}

/** 设置 › 管理 › 功能开关 › 实验：默认关的功能，打开前先确认（只开这一项和它需要的），关掉直接关 */
export function Experiments() {
  const s = useSwitcher()
  const [ask, setAsk] = useState<string | null>(null)
  const a = ask ? experimentAsk(s.table, ask) : null
  return (
    <div className="page-inner settings admin">
      <div className="cn-head">
        <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={() => go('admin')}><Icon name="back" /></button>
        <h1 className="t-card-title">{t('实验')}</h1>
      </div>
      <p className="t-caption admin-note">{t('这些不在支持范围内，可能不完整。全部默认关闭。')}</p>
      <div className="list-rows sq set-group">
        {s.experiments.map(([id, m]) => <Row key={id} id={id} m={m} table={s.table} busy={s.busy} names={s.names} onFlip={(v) => (v ? setAsk(id) : void s.apply(id, false))} />)}
      </div>
      {!s.experiments.length && <p className="t-caption admin-note">{t('加载中…')}</p>}
      {ask && a && <ExperimentDialog a={a} onYes={() => { const id = ask; setAsk(null); void s.apply(id, true) }} onNo={() => setAsk(null)} />}
    </div>
  )
}

/** 打开实验项前的确认（管理 › 实验、功能详情页里的实验子功能共用） */
export function ExperimentDialog({ a, onYes, onNo }: { a: ReturnType<typeof experimentAsk>; onYes: () => void; onNo: () => void }) {
  return (
    <Dialog title={a.title} onClose={onNo}>
      <div className="mod-ask">
        <p className="t-caption sna-desc">{a.title}</p>
        {a.lead && <p className="t-card-title">{a.lead}</p>}
        {a.also && <p className="t-body">{a.also}</p>}
        <p className="t-body">{a.note}</p>
        <p className="t-caption sna-desc">{a.scope}</p>
        <div className="mod-ask-btns">
          <button className="btn primary" autoFocus onClick={onYes}>{t('打开')}</button>
          <button className="btn" onClick={onNo}>{t('先不')}</button>
        </div>
      </div>
    </Dialog>
  )
}

/** 「多 Bot」「群聊」都开着时的本机偏好：抽屉里把两区并成一个「Bot 与群聊」区（collab.md §0「合并」，只在入口层）；在 Bot 的详情页里 */
export function MergeRow() {
  const [merged, setMerged] = useMerged()
  return (
    <div className="set-row sna-row">
      <span className="grow">
        <span className="t-body">{t('合并显示')}</span>
        <span className="t-caption sna-desc">{t('抽屉里把「Bot」和「群聊」并成一个「Bot 与群聊」区，只影响这台设备')}</span>
      </span>
      <Switch on={merged} label={t('合并显示')} onChange={setMerged} />
    </div>
  )
}
