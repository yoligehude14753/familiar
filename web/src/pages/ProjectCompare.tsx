// 两线对比 /p/:pid/compare/:other（FIX-12 / Review §4.4）：原线与派生线并排看同一交付物的差别。
// 数据：iterations.compare（真实方法名，后端 core/src/pam/iteration/fork.py:compare_two_lines）：
//   base / fork（对齐到的那一版与各自一共几版）、aligned_version、pairs（按版本号配对）、
//   changes（每份交付物是新增 / 删除 / 修改，文本给 unified diff，二进制只标 binary）、summary（几增几删几改）。
// 规矩同其他 Group 页面：后端没接、或回执不是这一套形状时出错误态 + 重试，不摆一份「没有差别」的假结论；
// 界面上不出现版本管理动作的说法 —— 这里是两条并行的项目线，不是分支，也没有合并。
import type { CSSProperties } from 'react'
import { replaceRoute } from '../lib/core'
import { Icon } from '../components/Icon'
import { Empty } from '../components/ui'
import { t } from '../lib/i18n'
import {
  fmtBytes, groupLink, groupRpc, scrub, useGroupQuery,
  type CompareChange, type CompareDTO, type CompareLine, type ComparePair,
} from '../lib/group'
import { compareChangeLabel, isNoPermission, GL } from '../lib/groupI18n'
import { GroupError, GroupForbidden, GroupShell, LoadingCards, SectionTitle } from './ProjectHome'

export function ProjectCompare({ pid, other }: { pid: string; other: string }) {
  const q = useGroupQuery<CompareDTO>(
    'iterations.compare',
    { base_project_id: pid, fork_project_id: other },
    (req) => groupRpc.compare(req, pid, other),
    ['iteration.recorded'],
  )
  const back = () => replaceRoute(groupLink.project(pid))
  const d = q.data
  const changes = d?.changes ?? []

  if (isNoPermission(q.errorCode)) {
    return <div className="page-inner"><GroupForbidden code={q.errorCode} onBack={() => replaceRoute('projects')} /></div>
  }

  // 后端的三个码各有各的说法：说不清「为什么比不了」的时候让人去重试也没用
  const why = q.errorCode === 'not_implemented'
    ? t('这两条线现在比不了：还没有能对上的文件留存。版本库里找不到两条线各自对应的那一版。')
    : q.errorCode === 'bad_request'
      ? t('这两条线是同一个项目：对比要有两个不同的项目。')
      : null

  const sub = d
    ? [scrub(d.base?.name) || t('原线'), scrub(d.fork?.name) || t('派生线')].filter(Boolean).join(' · ')
    : null

  return (
    <GroupShell
      title={GL.compare}
      sub={sub}
      onBack={back}
      actions={<button className="btn sm ghost" onClick={q.refetch}><Icon name="refresh" size={14} />{t('刷新')}</button>}
    >
      {!d && q.error
        ? <GroupError text={why ?? q.error} onRetry={q.errorCode === 'bad_request' ? undefined : q.refetch} />
        : !d
          ? <LoadingCards n={2} lines={3} />
          : (
            <>
              <section className="card sq">
                <div className="row wrap" style={{ gap: 8, alignItems: 'baseline' }}>
                  <span className="t-caption">{d.aligned_version ? t('对齐到 {0} 这一版', d.aligned_version) : t('还没能对上同一版')}</span>
                  <span className="grow" />
                  <span className="chip">{t('共 {0} 份有差别', changes.length)}</span>
                </div>
                <div className="row wrap" style={{ gap: 6, marginTop: 8 }}>
                  <span className="chip ok">{t('新增 {0}', d.summary?.added ?? 0)}</span>
                  <span className="chip bad">{t('删除 {0}', d.summary?.deleted ?? 0)}</span>
                  <span className="chip warn">{t('修改 {0}', d.summary?.modified ?? 0)}</span>
                  <span className="chip">{t('文本 {0} 份', d.summary?.text ?? 0)}</span>
                  <span className="chip">{t('二进制 {0} 份', d.summary?.binary ?? 0)}</span>
                </div>
                <div className="row wrap t-caption" style={{ gap: 10, marginTop: 8 }}>
                  <span>{lineLabel(d.base, t('原线'))}</span>
                  <span>{lineLabel(d.fork, t('派生线'))}</span>
                </div>
              </section>

              <section>
                <SectionTitle right={<span className="t-caption">{t('共 {0} 组', d.pairs.length)}</span>}>
                  {t('按版本对起来')}
                </SectionTitle>
                {d.pairs.length
                  ? (
                    <div className="row wrap" style={{ gap: 6 }}>
                      {d.pairs.map((p) => <PairChip key={p.version} p={p} aligned={p.version === d.aligned_version} />)}
                    </div>
                  )
                  : <Empty text={t('两条线还没有能对上的版本。')} />}
              </section>

              <section>
                <SectionTitle right={<span className="t-caption">{t('共 {0} 份', changes.length)}</span>}>
                  {t('有差别的交付物')}
                </SectionTitle>
                {!changes.length
                  ? <Empty text={t('两边这一版一样，没有差别。')} />
                  : <div className="stack">{changes.map((c) => <ChangeCard key={c.path} c={c} />)}</div>}
              </section>
            </>
          )}
    </GroupShell>
  )
}

/** 一条线的一行元信息：名字 · 对到的那一版 · 一共几版 */
function lineLabel(line: CompareLine | null | undefined, fallback: string): string {
  if (!line) return fallback
  const name = scrub(line.name) || fallback
  const version = line.version || t('没有对应的一版')
  return typeof line.iterations === 'number'
    ? t('{0}（{1}，共 {2} 版）', name, version, line.iterations)
    : t('{0}（{1}）', name, version)
}

/** 一组版本对：同一个版本号在两条线上各是哪一版；对齐用的那一组点亮 */
function PairChip({ p, aligned }: { p: ComparePair; aligned: boolean }) {
  const left = p.base?.version || t('没有')
  const right = p.fork?.version || t('没有')
  return (
    <span className={`chip${aligned ? ' accent' : ''}`} title={p.base?.summary ? scrub(p.base.summary) : undefined}>
      {p.version}{t('：')}{left} ↔ {right}
    </span>
  )
}

function ChangeCard({ c }: { c: CompareChange }) {
  const sizes = [c.base_bytes == null ? null : fmtBytes(c.base_bytes), c.fork_bytes == null ? null : fmtBytes(c.fork_bytes)]
    .filter(Boolean)
    .join(' → ')
  return (
    <article className="card sq">
      <div className="row wrap" style={{ gap: 8, alignItems: 'baseline' }}>
        <span className={`chip${c.change === 'added' ? ' ok' : c.change === 'deleted' ? ' bad' : ' warn'}`}>
          {compareChangeLabel(c.change)}
        </span>
        <span className="grow ellipsis t-body" title={c.path}>{c.path}</span>
        {sizes && <span className="t-caption">{sizes}</span>}
      </div>

      {c.binary
        ? (
          <div className="card sq flat row" style={{ gap: 8, marginTop: 10 }}>
            <Icon name="file" size={16} />
            <span className="t-caption grow">{t('二进制文件，无法对比')}</span>
          </div>
        )
        : c.diff
          ? <DiffView text={c.diff} />
          : <div className="t-caption" style={{ marginTop: 10 }}>{t('这份没有可看的差异文本。')}</div>}

      {c.truncated && <div className="t-caption" style={{ marginTop: 6 }}>{t('这条差异太长，只显示前面一段。')}</div>}
    </article>
  )
}

/** unified diff：增行绿底、删行红底、@@ 段落头灰字；文件头（--- / +++）比正文轻一点 */
function DiffView({ text }: { text: string }) {
  const lines = text.split('\n')
  return (
    <div style={{ marginTop: 10, maxHeight: 420, overflow: 'auto', border: '1px solid var(--fill-divider)', borderRadius: 10 }}>
      <div style={{ fontFamily: 'var(--mono)', fontSize: 12, lineHeight: 1.5, minWidth: 'max-content' }}>
        {lines.map((ln, i) => (
          <div key={i} style={lineStyle(ln)}>{ln === '' ? ' ' : ln}</div>
        ))}
      </div>
    </div>
  )
}

function lineStyle(ln: string): CSSProperties {
  const base: CSSProperties = { padding: '0 8px', whiteSpace: 'pre' }
  if (ln.startsWith('+++') || ln.startsWith('---')) return { ...base, color: 'var(--text-secondary)', fontWeight: 600 }
  if (ln.startsWith('@@')) return { ...base, color: 'var(--text-tertiary)' }
  if (ln.startsWith('+')) return { ...base, background: 'var(--fill-success)', color: 'var(--text-success)' }
  if (ln.startsWith('-')) return { ...base, background: 'var(--fill-destructive)', color: 'var(--text-destructive)' }
  return { ...base, color: 'var(--text-secondary)' }
}
