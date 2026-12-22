// 检视报告 /p/:pid/i/:it/review（T-132 / T-143）：结论 → 阻断 → 主要 → 提示 → 建议动作。
// 每条问题都必须带引用（文件:位置 + 原文片段），没有引用的问题后端会直接丢掉（T-142 CitationSchemaGate），
// 所以这里没引用可显示时会明说「这条没带引用」，而不是让读者以为已经核对过。
//
// 数据契约（FIX-06：后端是权威，前端不编字段）：
//   reviews.get 回 {review, iteration, state, report_md}——review 就是 `.familiar/reviews/<it>/review.json` 原文，
//   所以这里读 r.verdict / r.findings / r.cost.wall_ms / r.model.id 这些**真实产出**的键；
//   产品没存的（status / rules_only / updated_at / appeals）一律不读、按缺失降级，不兜底猜、不补默认值。
//   没检视过 = review=null + state="not_reviewed"（合法回执，不是错误）。
// 任务流（异步）：`reviews.start` 只建任务就回，报告页靠 review.updated 推进状态 ——
//   进页面先查一次 reviews.get 拿初值，之后由事件触发重拉（事件按 pid + iteration 过滤，别家的检视不惊动这一页）；
//   不再用定时轮询顶上（一版检视要跑几分钟，轮询会把同一份状态反复请求）。
// 动作：reviews.cancel（queued / running 时可取消）；reviews.appeal（写 review_feedback，理由必填）；不新造方法。
import { useEffect, useRef, useState } from 'react'
import { replaceRoute, useCore } from '../lib/core'
import { errorText } from '../lib/errors'
import { Icon } from '../components/Icon'
import { Dialog, Empty, PageState, toast } from '../components/ui'
import { num, t } from '../lib/i18n'
import {
  fmtWhen, groupLink, groupRpc, sameReviewIteration, scrub, useGroupQuery,
  type Evidence, type Finding, type Review, type ReviewEnvelope, type Severity, type Verdict,
} from '../lib/group'
import {
  axisLabel, evidenceLabel, groupErrorText, isNoPermission, reviewStateLabel, reviewStateTone, reviewStoppedText,
  severityLabel, severitySection, verdictLabel, verdictTone, GL,
} from '../lib/groupI18n'
import { reviewEventFor, reviewInFlight, reviewItFor } from '../lib/reviewTask'
import { GroupError, GroupForbidden, GroupShell, LoadingCards, SectionTitle } from './ProjectHome'
import { RerunDialog } from './IterationDetail'

const ORDER: Severity[] = ['blocker', 'major', 'minor']
/** 三档结论（§9.4 取消中间态）：徽标总是三档一起摆出来，当前那一档点亮 */
const VERDICTS: Verdict[] = ['pass', 'suspect', 'fail']

export function ReviewReport({ pid, it }: { pid: string; it: string }) {
  const c = useCore()
  // 事件过滤用的「这一版」：地址可能是版序（i/2/review），事件里永远是 it_id；拿到 reviews.get 的权威 it_id 后就换它
  const itRef = useRef(it)
  // 进页面查一次拿初值；之后 review.updated 推进（review.started / review.done 照旧认）。
  // 三条事件都按 pid + iteration 过滤：总线是全网共用一条，别的项目的检视进度不该触发这一页的请求。
  const q = useGroupQuery<ReviewEnvelope>('reviews.get', { project_id: pid, iteration: it },
    (req) => groupRpc.getReview(req, pid, it),
    ['review.started', 'review.done', 'review.updated'],
    (e) => reviewEventFor(e.payload, pid, it, itRef.current))
  const [busy, setBusy] = useState(false)
  const [appealAt, setAppealAt] = useState<Finding | null>(null)
  // 「按建议改指令重跑」（FIX-12）：带上这条建议，接到当时的指令后面当这次重跑的起点
  const [rerunFrom, setRerunFrom] = useState<string | null>(null)
  const [reason, setReason] = useState('')
  const back = () => replaceRoute(groupLink.iteration(pid, it))
  // 这一版的权威 it_id：版序地址（i/2/review）靠 reviews.get 回执里的 iteration 落地（服务端按同一个参数解，见 reviewItFor）
  const itId = reviewItFor(q.data, it)
  itRef.current = itId ?? it
  // 错页防线（FIX-06 / Review §2.3）：只认「回执说的就是这一版」的那份数据。地址是 it_0003、回执却写着
  // iteration=it_0002（取数缓存串了 / 后端回了别的版本）时，一律当「还没加载出来」处理 —— 绝不把别的
  // 那一版的结论、分数、findings 摆在这一版的报告页上（错页比空页更坏：读者会照着错的结论改稿）。
  // 版序地址上 itId 就是服务端解出来的那一版，仍然是「同一份回执、同一个参数」，不是猜。
  const env = q.data && itId && sameReviewIteration(q.data, itId) ? q.data : null
  // 地址进入稳态：版序只被 reviews.* 认，其他接口与分享链接都写 it_id —— 拿到权威 it_id 就 replace 一次（不压历史）
  useEffect(() => {
    if (itId && itId !== it) replaceRoute(groupLink.review(pid, itId))
  }, [itId, it, pid])
  const r = env?.review ?? null
  // 状态只认回执上的 state（后端的状态词），不是前端猜出来的 status。
  // 「在跑」= queued / running：给取消入口、不给半截结论；「跑完了没报告」= failed / timeout / cancelled。
  const state = env?.state ?? null
  const running = reviewInFlight(state)
  const stopped = reviewStoppedText(state)
  const findings = r?.findings ?? []
  const reviewId = r?.review_id ?? null

  if (isNoPermission(q.errorCode)) {
    return <div className="page-inner"><GroupForbidden code={q.errorCode} onBack={() => replaceRoute(groupLink.project(pid))} /></div>
  }

  const cancelReview = async () => {
    if (!running || busy) return
    setBusy(true)
    try {
      const got = await groupRpc.cancelReview((m, p) => c.request(m, p) as Promise<unknown>, pid, it)
      // 已经出结论的那条取消不掉（cancelled:false + 真实状态）：说清楚，再刷新到真实状态上，不假装取消成功
      if (got.cancelled === false) toast(t('这条检视已经有结果了，取消不了，下面显示的就是它的结论。'), { tone: 'bad' })
    } catch (e) {
      toast(errorText(e, t('取消检视失败，请刷新后重试。')), { tone: 'bad' })
    } finally {
      setBusy(false)
      // 取消成功也会有一条 review.updated 推过来；这里同样重拉一次，事件没到（断线 / 旧核）时页面也不会卡在「在跑」
      q.refetch()
    }
  }

  const submitAppeal = async () => {
    const text = reason.trim()
    if (!reviewId || !appealAt || !text || busy) return
    setBusy(true)
    try {
      await groupRpc.appeal((m, p) => c.request(m, p) as Promise<unknown>, pid, reviewId, appealAt.id, text)
      toast(t('已记下「误报」，会一起算进检视质量'), { tone: 'ok' })
      setAppealAt(null); setReason('')
    } catch (e) {
      toast(errorText(e, groupErrorText((e as { code?: string })?.code)), { tone: 'bad' })
    } finally { setBusy(false) }
  }

  return (
    <GroupShell
      title={t('检视报告')}
      sub={r && !running && !stopped ? [fmtWhen(r.created_at), r.profile, modelSucceeded(r) && r.model?.id].filter(Boolean).join(' · ') : null}
      onBack={back}
      actions={<button className="btn sm ghost" onClick={q.refetch}><Icon name="refresh" size={14} />{t('刷新')}</button>}
    >
      {!env && q.error
        ? <GroupError text={q.error} onRetry={q.refetch} />
        : !env
          ? <LoadingCards n={2} lines={3} />
          : running
            // 加载态（后台还在跑）：说清跑到哪一步了、可以取消，不显示半截结论
            ? <PageState
              kind="connecting" graceMs={0}
              title={state === 'queued' ? t('检视已排队，马上开始。') : t('正在检视这一版…')}
              text={t('可以先去看别的，出结果会通知你。已经跑出来的部分结论会在完成时一起给你。')}
              action={t('刷新')} onAction={q.refetch}
            >
              <div className="row wrap" style={{ gap: 8, justifyContent: 'center' }}>
                <span className={`chip ${reviewStateTone(state)}`}>{reviewStateLabel(state)}</span>
                <button className="btn sm ghost" disabled={busy} onClick={() => void cancelReview()}>{t('取消检视')}</button>
              </div>
            </PageState>
            : stopped
              ? <Empty title={stopped.title} text={stopped.text}>
                <button className="btn sm" onClick={back}>{t('回到这一版')}</button>
              </Empty>
              : !r
                ? <Empty title={GL.noReview} text={t('回到这一版可以发起检视；检视不挡交付，只给结论。')}>
                  <button className="btn sm" onClick={back}>{t('回到这一版')}</button>
                </Empty>
                : (
                <>
                  <section className={`card sq`}>
                    <div className="row wrap" style={{ gap: 8, alignItems: 'baseline' }}>
                      <span className="t-caption">{t('结论')}</span>
                      <VerdictBadge v={r.verdict} />
                      {r.score != null && <span className="chip">{t('得分 {0}', num(Math.round(r.score * 100) / 100))}</span>}
                      <span className="grow" />
                      <span className="t-caption">{costLine(r.cost?.wall_ms, r.cost?.tokens)}</span>
                    </div>
                    <div className="t-body" style={{ marginTop: 8 }}>
                      {countLine(findings)}
                    </div>
                    {/* D-04：这次到底跑了几条轴。模型轴没跑（降级）时必须说清，绝不让读者以为「模型也看过了」 */}
                    <div className="t-caption" style={{ marginTop: 6 }}>{axesLine(r)}</div>
                    {degradedLine(r) && (
                      <div className="t-caption" style={{ marginTop: 4 }}>{degradedLine(r)}</div>
                    )}
                    {r.limits?.timeout && (
                      <div className="t-caption" style={{ marginTop: 6 }}>{t('这一轮超时了：结论只覆盖跑完的部分。')}</div>
                    )}
                  </section>

                  {ORDER.map((sev) => {
                    const rows = findings.filter((f) => (f.severity ?? 'minor') === sev)
                    return (
                      <section key={sev}>
                        <SectionTitle right={<span className="t-caption">{t('共 {0} 条', rows.length)}</span>}>
                          {severitySection(sev)}
                        </SectionTitle>
                        {rows.length
                          ? <div className="stack">{rows.map((f) => (
                            <FindingCard key={f.id} f={f}
                              onAppeal={reviewId ? () => { setReason(''); setAppealAt(f) } : undefined}
                              onRerun={() => setRerunFrom(scrub(f.fix_suggestion) || scrub(f.claim))}
                              busy={busy} />
                          ))}</div>
                          : <Empty text={sev === 'blocker' ? t('没有阻断项。') : t('这一类没有。')} />}
                      </section>
                    )
                  })}

                  <section>
                    <SectionTitle>{t('建议动作')}</SectionTitle>
                    <SuggestionList findings={findings} onGo={(f) => setRerunFrom(scrub(f.fix_suggestion) || scrub(f.claim))} />
                  </section>

                  {rerunFrom != null && (
                    <RerunDialog pid={pid} it={it} suggestion={rerunFrom} onClose={() => setRerunFrom(null)} />
                  )}

                  {appealAt && (
                    <Dialog title={t('申诉「误报」')} onClose={() => !busy && setAppealAt(null)}>
                      <div className="t-body">{scrub(appealAt.claim)}</div>
                      <div style={{ marginTop: 12 }}>
                        <div className="t-caption" style={{ marginBottom: 4 }}>{t('为什么是误报')}</div>
                        <textarea className="textarea t-body" rows={3} value={reason} maxLength={500}
                          placeholder={t('比如：这条数字在底稿第 3 页有出处，检查时漏挂了')}
                          onChange={(e) => setReason(e.target.value)} />
                      </div>
                      <div className="row" style={{ gap: 8, marginTop: 12, justifyContent: 'flex-end' }}>
                        <button className="btn sm ghost" onClick={() => setAppealAt(null)} disabled={busy}>{t('取消')}</button>
                        <button className="btn sm" onClick={() => void submitAppeal()} disabled={busy || !reason.trim()}>
                          {busy ? t('正在提交…') : t('提交申诉')}
                        </button>
                      </div>
                    </Dialog>
                  )}
                </>
              )}
    </GroupShell>
  )
}

/** 三档结论徽标：三档一起摆出来，当前那一档点亮（tone 按档走，不靠文字颜色猜） */
function VerdictBadge({ v }: { v: Verdict | undefined }) {
  return (
    <span className="row wrap" style={{ gap: 6 }} role="group" aria-label={t('结论')}>
      {VERDICTS.map((x) => (
        <span key={x} className={`chip${x === v ? ' ' + verdictTone(x) : ''}`}
          aria-current={x === v ? 'true' : undefined}
          style={x === v ? undefined : { opacity: 0.4 }}>{verdictLabel(x)}</span>
      ))}
    </span>
  )
}

/** 成本：wall_ms 是毫秒、tokens 是额度；0 就是 0（规则检查当场跑完，没有模型额度） */
function costLine(wallMs: number | null | undefined, tokens: number | null | undefined): string {
  const parts: string[] = []
  if (typeof wallMs === 'number') parts.push(wallMs < 1000 ? t('不到 1 秒') : t('用了 {0} 秒', Math.round(wallMs / 1000)))
  if (typeof tokens === 'number') parts.push(t('{0} 额度', num(tokens)))
  return parts.join(' · ')
}

function countLine(findings: Finding[]): string {
  const n = (s: Severity) => findings.filter((f) => (f.severity ?? 'minor') === s).length
  return t('{0} 条阻断、{1} 条主要、{2} 条提示。', n('blocker'), n('major'), n('minor'))
}

/** ran 只表示发出过请求，降级时报告没有可用的模型结论。 */
function modelSucceeded(r: Review): boolean {
  const model = r.axes?.model
  return !!model?.ran && !model.degraded && !r.degraded
}

function axesLine(r: Review): string {
  if (modelSucceeded(r)) return t('这次是规则轴 + 模型轴：模型另给了 {0} 条结论。', r.axes?.model?.findings ?? 0)
  return t('本次结论仅依据规则检查。')
}

/** 模型轴降级的原因（D-04：降级必须可见）；没降级就是空串，不占一行 */
function degradedLine(r: Review): string {
  if (!r.degraded && !r.axes?.model?.degraded) return ''
  const reason = r.degraded_reason || r.axes?.model?.reason || ''
  if (reason === 'no_model') return t('原因：没有可用的检视模型（去项目检视设置里选一个）。')
  if (reason === 'timeout') return t('原因：模型调用超时。')
  if (reason === 'bad_output') return t('原因：模型的回答里取不到结构化结论。')
  if (reason.startsWith('provider_error')) return t('原因：模型调用失败（{0}）。', reason)
  return reason ? t('原因：{0}', reason) : ''
}

/** 一条问题：哪一类问题 + 说了什么 + 依据（文件:位置 + 原文）+ 建议怎么改 */
function FindingCard({ f, onAppeal, onRerun, busy }: { f: Finding; onAppeal?: () => void; onRerun?: () => void; busy?: boolean }) {
  const ev = f.evidence ?? []
  return (
    <article className="card sq">
      <div className="row wrap" style={{ gap: 6, alignItems: 'baseline' }}>
        <span className={`chip${f.severity === 'blocker' ? ' bad' : f.severity === 'major' ? ' warn' : ''}`}>{severityLabel(f.severity)}</span>
        <span className="chip">{axisLabel(f.axis)}</span>
        <span className="grow" />
        {onRerun && <button className="btn sm ghost" onClick={onRerun} disabled={busy}>{GL.rerunBySuggestion}</button>}
        {onAppeal && <button className="btn sm ghost" onClick={onAppeal} disabled={busy}>{t('标记误报')}</button>}
      </div>
      <div className="t-body" style={{ marginTop: 8 }}>{scrub(f.claim)}</div>
      {rootCauseLine(f.root_cause) && (
        <div className="t-caption" style={{ marginTop: 6 }}>{t('原因：{0}', rootCauseLine(f.root_cause))}</div>
      )}

      <div style={{ marginTop: 10 }}>
        <div className="t-caption" style={{ marginBottom: 4 }}>{t('依据')}</div>
        {ev.length ? ev.map((e, i) => <EvidenceRow key={i} e={e} />) : <div className="t-caption">{t('这条没带引用。')}</div>}
      </div>

      {f.fix_suggestion && (
        <div className="card sq flat" style={{ marginTop: 10 }}>
          <div className="t-caption">{t('建议怎么改')}</div>
          <div className="t-body">{scrub(f.fix_suggestion)}</div>
        </div>
      )}
    </article>
  )
}

/** root_cause 是结构化对象（checkpoint / detail / gate），不是一句话：只显示产品真存了的那两段 */
function rootCauseLine(rc: Finding['root_cause']): string {
  if (!rc) return ''
  return [rc.detail, rc.checkpoint].filter(Boolean).map((x) => scrub(String(x))).join(' · ')
}

/** 引用：文件 + 位置 + 原文片段；「查过没有出处」这类要连查过的列一起说 */
function EvidenceRow({ e }: { e: Evidence }) {
  const where = [e.path, e.loc].filter(Boolean).join(':')
  return (
    <div className="row" style={{ gap: 8, alignItems: 'flex-start', padding: '4px 0' }}>
      <span className="chip">{evidenceLabel(e.type)}</span>
      <div className="grow" style={{ minWidth: 0 }}>
        {where && <div className="t-caption ellipsis" title={where}>{where}</div>}
        {e.quote && (
          <blockquote
            className="t-body"
            style={{ margin: '4px 0 0', paddingLeft: 10, borderLeft: '3px solid var(--fill-tertiary)', whiteSpace: 'pre-wrap' }}
          >
            {scrub(e.quote)}
          </blockquote>
        )}
        {e.searched_cols?.length ? (
          <div className="t-caption">{t('查过这些列：{0}', e.searched_cols.join(t('、')))}</div>
        ) : null}
        {e.detail && <div className="t-caption">{scrub(e.detail)}</div>}
      </div>
    </div>
  )
}

/** 建议动作：把各条的 fix_suggestion 收成一张清单；点一条就带上这条建议去重跑 */
function SuggestionList({ findings, onGo }: { findings: Finding[]; onGo: (f: Finding) => void }) {
  const rows = findings.filter((f) => !!f.fix_suggestion)
  if (!rows.length) return <Empty text={t('没有额外建议。')} />
  return (
    <div className="stack">
      {rows.map((f) => (
        <div key={f.id} className="card sq row" style={{ gap: 8, alignItems: 'flex-start' }}>
          <span className={`chip${f.severity === 'blocker' ? ' bad' : f.severity === 'major' ? ' warn' : ''}`}>{severityLabel(f.severity)}</span>
          <div className="grow" style={{ minWidth: 0 }}>
            <div className="t-body">{scrub(f.fix_suggestion)}</div>
            <div className="t-caption" style={{ marginTop: 4 }}>{scrub(f.claim)}</div>
          </div>
          <button className="btn sm" onClick={() => onGo(f)}><Icon name="retry" size={14} />{GL.rerunBySuggestion}</button>
        </div>
      ))}
    </div>
  )
}
