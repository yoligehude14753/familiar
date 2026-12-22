// 迭代详情 /p/:pid/i/:it（T-132）：当时的指令、当时用的文件（带 present 标记）、改动了哪些文件、摘要、检视徽标；
// 三个动作：查看原会话 / 发起检视 / 从这一版重跑。
// 数据：iterations.get（真实方法名）；动作 reviews.start、iterations.fork（FIX-12）。后端没接时页面出错误态，不给假内容。
// 发起检视是异步任务流：reviews.start 只建任务就回（不等报告落盘，也就没有 630s 那种超时补丁），
// 之后的状态全部来自 review.updated（lib/reviewTask.ts），页面只在「在跑」时多显示一枚状态徽标 + 去报告页看进度的入口。
//
// 从这一版重跑（FIX-12 / Review §2.6）分两步，都在同一个弹层里：
//   第一步「预填」：指令（可改）和整批输入版本，准备只创建新线并冻结原线。
//   第二步「核对」：调 iterations.fork 后，后端把它按快照搬走的那份列回来 —— 每个文件的 sha_status
//   （还是当时那份 / 后来改过 / 现在没有这份）、当时 sha 与现在 sha 的短对比、带过去的文件数、新线版本（v0.1-r1）。
//   核对后另行确认，才把编辑后的指令和可选模型来源发给新项目。
//   为什么预填要等后端回：现在磁盘上那份的 sha 只有后端算得出来（前端没有文件句柄），
//   而预填里的 current_sha / sha_status 就来自 fork 的回执（iteration/fork.py 的 ForkPrefillDTO），所以
//   「预填核对」这一步只能排在调用之后，中间不编造 sha、也不假装「精确复现」——按当时的指令与文件重来一遍。
import { useEffect, useRef, useState } from 'react'
import { go, replaceRoute, useCore, useQuery } from '../lib/core'
import { errorText, unknownOutcome, userError } from '../lib/errors'
import { newCmid } from '../lib/chat'
import { startProjectTask } from '../lib/projectTask'
import { emptyPlatform } from '../lib/modelStatus'
import { availabilityOf } from '../lib/modelRecovery'
import { needsModel, SETUP_ROUTE } from '../lib/modelSetup'
import type { Source } from './Models'
import { copyNow } from '../lib/clipboard'
import { Icon } from '../components/Icon'
import { Dialog, Empty, toast } from '../components/ui'
import { t } from '../lib/i18n'
import {
  fmtBytes, fmtWhen, fmtWords, groupLink, groupRpc, flagsOf, scrub, useGroupQuery, wordCount,
  sameReviewIteration, type CheckpointInput, type ForkInput, type ForkResult, type InputMode, type Iteration,
  type ReviewEnvelope, type ReviewStub,
} from '../lib/group'
import {
  flagLabel, groupErrorText, inputStateLabel, isNoPermission, reviewStateLabel, reviewStateTone, reviewStoppedText,
  shaStatusLabel, shaStatusTone, inputModeLabel, verdictLabel, visibilityLabel, GL,
} from '../lib/groupI18n'
import { reviewEventFor, reviewItFor, reviewStateOf, reviewUiBranch, useReviewProgress } from '../lib/reviewTask'
import { ChangeChip, FlagChips, GroupError, GroupForbidden, GroupShell, LoadingCards, ReviewChip, SectionTitle } from './ProjectHome'

export function IterationDetail({ pid, it }: { pid: string; it: string }) {
  const c = useCore()
  // 事件过滤用的「这一版」：地址可能是版序（i/2），事件里发出来的永远是 it_id（it_0002，rpc.py 的 bus.emit）。
  // 拿到 reviews.get 的权威 it_id 之后就用它（稀疏 it_id 的项目只有别名对得上），此前用地址段（P1-3）。
  const itRef = useRef(it)
  const q = useGroupQuery<Iteration>('iterations.get', { project_id: pid, it_id: it }, (req) => groupRpc.getIteration(req, pid, it),
    ['iteration.recorded', 'review.started', 'review.done', 'review.updated'],
    // 别的项目的检视进度不该把这一版的取数打出去；记了新版本照旧重拉（那条 payload 不带 iteration）
    (e) => e.event === 'iteration.recorded' || reviewEventFor(e.payload, pid, it, itRef.current))
  // 这一版的检视状态：进页面读一次 reviews.get，之后由 review.started / review.updated 推进（key 与报告页一致，
  // 来回切页复用缓存）。为什么必须读：iterations.get 的 review 只 Join `done` 那一条
  // （core/src/pam/iteration/rpc.py 的 iterations_get），只看它分不清「没检视过」和「已经在跑」——
  // 于是在跑的时候还给发起按钮，点两次就是两条并发 job（P1-1）。
  const rq = useGroupQuery<ReviewEnvelope>('reviews.get', { project_id: pid, iteration: it },
    (req) => groupRpc.getReview(req, pid, it),
    ['review.started', 'review.done', 'review.updated'],
    (e) => reviewEventFor(e.payload, pid, it, itRef.current))
  const [busy, setBusy] = useState<'review' | null>(null)
  const [askRerun, setAskRerun] = useState(false)
  const back = () => replaceRoute(groupLink.project(pid))
  const row = q.data
  // 检视是异步任务流：进页面那份 reviews.get 是初值，页面上跑起来之后由 review.updated 推进
  const progress = useReviewProgress(pid, it)
  // 这一版的权威 it_id：版序地址靠 reviews.get 回执里的 iteration（服务端按同一个参数、同一处 iteration_of 解的）
  const itId = reviewItFor(rq.data, it)
  const canonical = itId && itId !== it ? itId : null
  itRef.current = canonical ?? itId ?? it
  // 错页防线：回执说的必须就是这一版（地址 it_0003、回执写着 it_0002 时不认，见 sameReviewIteration）
  const env = rq.data && itId && sameReviewIteration(rq.data, itId) ? rq.data : null
  // 结论：先看 iterations.get 的检视存根，再看 reviews.get 里的 review.json
  const stub: ReviewStub | null = row?.review
    ?? (env?.review && env.review.verdict ? { verdict: env.review.verdict, score: env.review.score } : null)
  // 四支渲染（还在跑 / 出了结论 / 跑完没报告 / 还没检视）：分叉只认 reviewUiBranch，不在页面里各写一遍
  const state = reviewStateOf(env, progress, stub)
  const branch = reviewUiBranch(state)
  const stopped = reviewStoppedText(state)

  // 地址进入稳态：版序地址（i/2）只有 reviews.* 认，iterations.get / iterations.fork 只认 it_id ——
  // 不换的话这一页永远「没加载出来」，重跑还会被后端回 not_found。拿到权威 it_id 就 replace 一次（不压历史）。
  useEffect(() => {
    if (canonical) replaceRoute(groupLink.iteration(pid, canonical))
  }, [canonical, pid])

  if (isNoPermission(q.errorCode)) {
    return <div className="page-inner"><GroupForbidden code={q.errorCode} onBack={() => replaceRoute('projects')} /></div>
  }

  const startReview = async () => {
    if (!row || busy) return
    setBusy('review')
    let started = false
    try {
      // reviews.start 现在是异步任务流：前置校验通过就回 {review_id, state:"running"}，报告在后台跑，
      // 终态由 review.updated 推给报告页。这里就按常规 RPC 超时发（不再为「等报告落盘」把超时抬到 630s）。
      await groupRpc.startReview((m, p) => c.request(m, p) as Promise<unknown>, pid, it)
      started = true
      toast(t('已发起检视，正在后台跑，出结果会通知你。'), { tone: 'ok' })
    } catch (e) {
      toast(errorText(e, groupErrorText((e as { code?: string })?.code), {
        timeout: t('还没确认是否已发起，请先看这一版的检视进度。'),
        disconnected: t('还没确认是否已发起，请先看这一版的检视进度。'),
        cloud_review_disabled: t('这个项目未允许云端检视，请先查看项目设置。'),
        cancelled: t('检视已取消'),
        review_model_unconfigured: t('请先在项目设置里选择检视模型。'),
      }), { tone: 'bad' })
    } finally { setBusy(null) }
    // 发起成功就转到报告页看进度（那边订阅 review.updated，6 态都能看，也能取消）
    if (started) go(groupLink.review(pid, it))
  }

  const prompt = scrub(row?.checkpoint?.prompt)
  const summary = scrub(row?.summary)
  const inputs = row?.checkpoint?.inputs ?? []
  const changes = (row?.changes ?? []).filter((x) => x.path)

  return (
    <GroupShell
      title={row?.version ? t('{0} 这一版', row.version) : t('这一版')}
      sub={row ? [fmtWhen(row.at), row.by ? t('由 {0} 记下', row.by) : null, visibilityLabel(row.visibility)].filter(Boolean).join(' · ') : null}
      onBack={back}
      actions={branch === 'running' || branch === 'stopped'
        // 在跑 / 跑完没报告：这两支屏上必须说状态。只有「有结论」和「还没检视」才轮到结论徽标
        ? <span className={`chip ${reviewStateTone(state)}`}>{reviewStateLabel(state)}</span>
        : <ReviewChip stub={stub} />}
    >
      {!row && q.error
        ? <GroupError text={q.error} onRetry={q.refetch} />
        : !row
          ? <LoadingCards n={2} lines={4} />
          : (
            <>
              {/* 三个动作。项目内全共享：原会话对项目成员一律可看（单会话 Private 已下线，不再按人遮正文） */}
              <div className="row wrap" style={{ gap: 8 }}>
                <button
                  className="btn"
                  disabled={!row.session_id}
                  onClick={() => row.session_id && go(groupLink.session(pid, row.session_id))}
                >
                  <Icon name="chat" size={16} />{GL.viewSession}
                </button>
                {/* 在跑（queued / running）就不给「发起」：后端 enqueue 不去重，点两次是两条并发 job，屏上那条还可能不是权威那条 */}
                {branch === 'running' || busy === 'review'
                  ? <button className="btn" onClick={() => go(groupLink.review(pid, it))}>{t('查看检视进度')}</button>
                  : (
                    <button className="btn" onClick={() => void startReview()} disabled={busy === 'review'}>
                      <Icon name="shield" size={16} />{busy === 'review' ? t('正在发起…') : GL.startReview}
                    </button>
                  )}
                <button className="btn primary" onClick={() => setAskRerun(true)}>
                  <Icon name="retry" size={16} />{GL.rerun}
                </button>
              </div>

              <FlagChips it={row} />


              <section>
                <SectionTitle right={prompt ? <span className="t-caption">{fmtWords(prompt)}</span> : undefined}>{GL.prompt}</SectionTitle>
                {prompt
                  ? <div className="card sq"><div className="t-body" style={{ whiteSpace: 'pre-wrap' }}>{prompt}</div></div>
                  : <Empty text={t('这一版没留下当时的指令。')} />}
              </section>

              <section>
                <SectionTitle right={<span className="t-caption">{t('共 {0} 个', inputs.length)}</span>}>{GL.inputs}</SectionTitle>
                <InputList inputs={inputs} />
              </section>

              <section>
                <SectionTitle right={<span className="t-caption">{t('共 {0} 个', changes.length)}</span>}>{GL.changes}</SectionTitle>
                {changes.length
                  ? (
                    <div className="card sq" role="list">
                      {changes.map((ch) => (
                        <div key={`${ch.op ?? ''}:${ch.path}`} role="listitem" className="row" style={{ gap: 8, padding: '6px 0', alignItems: 'baseline' }}>
                          <ChangeChip op={ch.op} />
                          <span className="grow ellipsis t-body" title={ch.path}>{ch.path}</span>
                          {ch.bytes != null && <span className="t-caption">{fmtBytes(ch.bytes)}</span>}
                          {ch.summary && <span className="t-caption ellipsis" style={{ maxWidth: 220 }} title={scrub(ch.summary)}>{scrub(ch.summary)}</span>}
                        </div>
                      ))}
                    </div>
                  )
                  : <Empty text={t('这一版没有改动文件。')} />}
              </section>

              <section>
                <SectionTitle right={summary ? <span className="t-caption">{t('{0} 字', wordCount(summary))}</span> : undefined}>{GL.summary}</SectionTitle>
                {summary
                  ? <div className="card sq"><div className="t-body">{summary}</div></div>
                  : <Empty text={t('这一版没有留下摘要。')} />}
              </section>

              <section>
                <SectionTitle
                  right={<button className="btn sm ghost" onClick={() => go(groupLink.review(pid, it))}>{t('看检视报告')}</button>}
                >
                  {GL.review}
                </SectionTitle>
                {branch === 'running'
                  // 在跑（queued / running）：这一版还没有结论可看，说清「在后台跑」并给去报告页的入口，不给发起
                  ? (
                    <div className="card sq row wrap" style={{ gap: 8 }}>
                      <span className={`chip ${reviewStateTone(state)}`}>{reviewStateLabel(state)}</span>
                      <span className="t-body grow">{t('已发起检视，正在后台跑，出结果会通知你。')}</span>
                      <button className="btn sm" onClick={() => go(groupLink.review(pid, it))}>{t('看检视进度')}</button>
                    </div>
                  )
                  : branch === 'done'
                    // 出了结论：这一版的 verdict 摆出来，要细节就去报告页
                    ? (
                      <div className="card sq row" style={{ gap: 8 }}>
                        <ReviewChip stub={stub} />
                        <span className="t-body grow">{stub?.verdict
                          ? t('结论是「{0}」。', verdictLabel(stub.verdict))
                          : t('这一版的检视已经有结论了。')}</span>
                        <button className="btn sm" onClick={() => go(groupLink.review(pid, it))}>{stub?.verdict ? t('看原因') : t('看检视报告')}</button>
                      </div>
                    )
                    : branch === 'stopped'
                      // 跑完没报告（failed / timeout / cancelled）：终态文案照 reviewStoppedText 说，重来是另一轮任务，不是重复点
                      ? (
                        <div className="card sq row wrap" style={{ gap: 8 }}>
                          <span className={`chip ${reviewStateTone(state)}`}>{reviewStateLabel(state)}</span>
                          <span className="t-body grow">{stopped ? stopped.text : null}</span>
                          <button className="btn sm" onClick={() => void startReview()} disabled={busy === 'review'}>{
                            busy === 'review' ? t('正在发起…') : t('重新发起检视')
                          }</button>
                        </div>
                      )
                      : <Empty text={GL.noReview}><button className="btn sm" onClick={() => void startReview()} disabled={busy === 'review'}>{
                        busy === 'review' ? t('正在发起…') : GL.startReview
                      }</button></Empty>}
              </section>

              {/* 当时的记录里还带了什么，用得上就给出来；用不上不占地方 */}
              {(row.flags ?? []).length > 0 && (
                <section>
                  <SectionTitle>{t('记下的标记')}</SectionTitle>
                  <div className="row wrap" style={{ gap: 6 }}>
                    {flagsOf(row).map((f) => <span key={f} className="chip">{flagLabel(f)}</span>)}
                  </div>
                </section>
              )}
            </>
          )}

      {askRerun && <RerunDialog pid={pid} it={it} onClose={() => setAskRerun(false)} />}
    </GroupShell>
  )
}

// ---------------------------------------------------------------------------
// 从这一版重跑：预填弹层（迭代详情页与检视报告页共用）
// ---------------------------------------------------------------------------

/** sha 只给前 8 位：整串 64 位在上屏时没有信息量，要对比的是「是不是同一份」 */
const shortSha = (s: string | null | undefined) => (s ? String(s).slice(0, 8) : '')

/** 后端码 -> 这次重跑语境下的一句话（code 本身不上屏） */
function forkErrorText(code: string | null | undefined): string | null {
  switch (code) {
    case 'not_implemented': return t('这一版暂时搬不过来：这台机器上没有它当时的文件留存（账本里这一版也没记下任何文件），重跑要按当时那份文件来，取不到就不装作做成了。')
    case 'not_found': return t('找不到该版本或选定的输入，请恢复文件或切换输入版本后重试。')
    case 'timeout': case 'disconnected': case 'bad_shape': return t('未确认新项目是否已创建，请先查看项目列表，避免重复创建。')
    case 'bad_request': return t('这次没准备成：参数对不上，刷新这一页再试。')
    case 'project_frozen': return t('原线已经冻成只读，要接着做就在新线上做。')
    default: return null
  }
}

/**
 * fork 不可用时的下一步（不把「做不了」变成死路）：
 * 重跑按钮本身始终可点，这里给出这台机器上真能做的动作 —— 灰掉一个按钮只会让人不知道卡在哪。
 */
function forkErrorSteps(code: string | null | undefined): string[] {
  switch (code) {
    case 'not_implemented':
      return [
        t('在这个项目页跑一次「重建」（iterations.rebuild）：它会按账本重排历史，并顺手把这个项目的版本库补建起来，之后再回来重跑。'),
        t('或者换一版有文件变更的迭代来重跑：这一版当时什么都没改，没有可搬的文件树。'),
        t('这台机器要是连 git 都没有，只有上面第一步补建不上——那就先用有版本库的项目重跑，或把这台机器的 git 装好。'),
      ]
    case 'project_frozen': return [t('打开派生出来的那条线，在那边接着做；原项目只读。')]
    case 'bad_request': return [t('刷新这一页再试；还不行就去项目页看一眼账本有没有坏行。')]
    default: return []
  }
}

function sourceLabel(source: Source) {
  const title = [source.name || source.id, source.model].filter(Boolean).join(' · ')
  return source.paid ? t('{0}（付费）', title) : title
}

export function RerunDialog({ pid, it, suggestion, onClose }: {
  pid: string
  it: string
  /** 检视报告里那条建议：有就接在指令后面当这次重跑的起点（只是起点，这一版的原话不会因此被改） */
  suggestion?: string | null
  onClose: () => void
}) {
  const c = useCore()
  const req = (m: string, p?: Record<string, unknown>) => c.request(m, p) as Promise<unknown>
  const q = useGroupQuery<Iteration>('iterations.get', { project_id: pid, it_id: it }, (r) => groupRpc.getIteration(r, pid, it))
  const row = q.data
  const inputs = row?.checkpoint?.inputs ?? []
  // 编辑区必须保留用户的实际指令，展示层的术语替换不能改变发送内容。
  const originPrompt = row?.checkpoint?.prompt ?? ''
  const [draft, setDraft] = useState('')
  const [batchMode, setBatchMode] = useState<InputMode>('pinned')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [errorCode, setErrorCode] = useState<string | null>(null)
  const [result, setResult] = useState<ForkResult | null>(null)
  const seeded = useRef(false)

  // 指令初值：当时的原话 + （有没有建议）接在后面的那段。只在第一次拿到这一版时填一次，之后按用户改的来。
  useEffect(() => {
    if (seeded.current || !row) return
    seeded.current = true
    setDraft(withSuggestion(originPrompt, suggestion))
  }, [row, originPrompt, suggestion])

  const [sourceId, setSourceId] = useState('')
  const [unconfirmed, setUnconfirmed] = useState(false)
  // fork 的结果未知（可能已经建好了）：这时不给「重试」，先查一次真实状态（P1-2）
  const [forkUnknown, setForkUnknown] = useState(false)
  const [probing, setProbing] = useState(false)
  /** 查出来的「已经建成的那条线」（按原项目冻结时记的 forked_to 对上） */
  const [landed, setLanded] = useState<{ project_id: string; name?: string } | null>(null)
  const models = useQuery<{ usable?: boolean; sources?: Source[] }>('models.list', {}, ['models.updated'])
  const sources = (models.data?.sources ?? []).filter((s) => s.id && s.enabled && (s.availability
    ? availabilityOf(s) === 'ready'
    : !s.unreadable && !s.state && !s.cooling && !emptyPlatform(s)))
  const source = sources.find((s) => s.id === sourceId)
  const modelReady = !!models.data && !needsModel(models.data) && (!sourceId || !!source)
  const requestId = useRef<string | null>(null)
  const sending = useRef(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const submit = async () => {
    if (busy || !row || result || sending.current) return
    sending.current = true
    setBusy(true); setError(null); setErrorCode(null); setForkUnknown(false); setLanded(null)
    try {
      const r = await groupRpc.fork(req, pid, it, { input_mode: batchMode })
      if (r.project_id === pid || r.origin_project_id !== pid || r.target_it_id !== it) {
        throw Object.assign(new Error('bad_shape'), { code: 'bad_shape' })
      }
      setResult(r)
      toast(t('已从 {0} 派生 {1}', r.target_version || t('这一版'), r.version || t('新的一条线')), { tone: 'ok' })
    } catch (e) {
      const code = (e as { code?: string })?.code ?? null
      setErrorCode(code)
      // 没拿到确定的失败码 = 结果未知（可能已经建成）：不给「重试」，改成「先查一次」（unknownOutcome）
      const unknown = unknownOutcome(code)
      setForkUnknown(unknown)
      setError(unknown
        ? forkErrorText('timeout') ?? t('未确认新项目是否已创建，请先查看项目列表，避免重复创建。')
        : forkErrorText(code) ?? errorText(e, groupErrorText(code)))
    } finally { sending.current = false; setBusy(false) }
  }

  /**
   * 结果未知时先查一次真实状态，而不是再写一次：fork 成功会把原项目冻成只读并记下 `forked_to`（iteration/fork.py 的
   * 冻结写法 + projects 投影），所以项目列表里「forked_to 指向这一条」就是那条新线 —— 看见它就是已经建成了。
   * 查明白确实没建，才允许重新准备（这一次是知道结果之后的重来，不是盲点一次）。
   */
  const probeFork = async () => {
    if (probing) return
    setProbing(true)
    try {
      const page = await groupRpc.listProjects(req)
      const hit = page.items.find((p) => p.forked_to === pid)
      if (hit) {
        setLanded({ project_id: hit.project_id, name: hit.name })
        setError(t('已经建好了：新线在项目列表里，别在这条线上重来。'))
      } else {
        setLanded(null)
        setForkUnknown(false)
        setErrorCode(null)
        setError(t('查过了：还没有新建出来的线，可以重新准备。'))
      }
    } catch (e) {
      const code = (e as { code?: string })?.code ?? null
      setError(errorText(e, groupErrorText(code)))
    } finally { setProbing(false) }
  }

  const run = async () => {
    if (busy || sending.current || !result || !draft.trim() || !modelReady) return
    sending.current = true
    setBusy(true); setError(null)
    requestId.current ??= newCmid()
    try {
      const sid = await startProjectTask(c, result.project_id, draft, requestId.current, sourceId || undefined)
      if (mounted.current) {
        onClose()
        go('chat', { s: sid })
      }
    } catch (e) {
      const code = (e as { code?: string })?.code
      const pending = t('还没确认任务是否已发送。可用同一条指令重试，或先查看会话列表。')
      if (!code || ['timeout', 'disconnected', 'bad_shape', 'in_progress'].includes(code)) setUnconfirmed(true)
      setError(errorText(e, isNoPermission(code) ? groupErrorText(code) : userError(e), {
        timeout: pending, disconnected: pending, bad_shape: pending, in_progress: pending,
        project_frozen: t('原项目已冻结，请刷新后到新项目线继续。'),
        bad_request: t('请检查指令和模型来源，再重新发送。'),
      }))
    } finally { sending.current = false; setBusy(false) }
  }

  const steps = forkErrorSteps(errorCode)
  // 「可能已经建成了」：没拿到确定的失败码（!code → unknownOutcome）或查出来确实建了 —— 两种情况都不给「重试」。
  // 从前这里是 `!!errorCode && [...]`：不带 code 的 bad_shape 落在「已知失败」那一侧，页面就把可能成功的 fork
  // 当失败并邀请重试，第二次 fork 会把原线的 forked_to 覆盖掉（P1-2）。
  const unknownFork = forkUnknown || !!landed

  const openNewLine = (projectId: string) => {
    replaceRoute(groupLink.project(projectId))
    onClose()
  }

  return (
    <Dialog title={result ? t('预填核对') : GL.rerun} onClose={() => !busy && onClose()} wide>
      {!row && q.error
        ? <GroupError text={q.error} onRetry={q.refetch} />
        : !row
          ? <LoadingCards n={1} lines={3} />
          : result
            ? <>
              <RerunPrefill result={result} editedPrompt={draft} />
              <section style={{ marginTop: 12 }}>
                <label className="t-caption" htmlFor="rerun-model">{t('本轮模型来源')}</label>
                <select className="input sq" id="rerun-model" value={sourceId} disabled={busy || unconfirmed}
                  onChange={(e) => { setSourceId(e.target.value); setError(null) }}>
                  <option value="">{t('按当前模型设置自动选择')}</option>
                  {sourceId && !source && <option value={sourceId} disabled>{t('所选来源暂不可用')}</option>}
                  {sources.map((s) => <option key={s.id} value={s.id}>{sourceLabel(s)}</option>)}
                </select>
                {models.error && <GroupError text={models.error} onRetry={models.refetch} />}
                {needsModel(models.data) && <button className="btn sm" onClick={() => go(SETUP_ROUTE.page, SETUP_ROUTE.q)}>{t('添加模型来源')}</button>}
                <p className="t-caption">{t('确认后将在「{0}」开启新会话，可能消耗模型额度。仅本轮使用所选来源。', result.name || result.project_id)}</p>
                {!draft.trim() && <p className="t-caption">{t('没有可发送的指令。可以进入新项目后再新建任务。')}</p>}
                {error && <p role="alert" className="err-inline">{error}</p>}
              </section>
              <div className="row wrap" style={{ justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
                <button className="btn" disabled={busy} onClick={onClose}>{t('留在这一页')}</button>
                <button className="btn" disabled={busy} onClick={() => openNewLine(result.project_id)}>{t('去新项目线')}</button>
                <button className="btn primary" disabled={busy || !draft.trim() || !modelReady} onClick={() => void run()}>
                  {busy ? t('正在发送…') : t('确认发送并重跑')}
                </button>
              </div>
            </>
            : (
              <>
                <p className="t-body" style={{ margin: '0 0 8px' }}>
                  {t('准备重跑会新建一条项目线，原项目随即变为只读。核对后再确认发送。')}
                </p>
                <p className="t-caption" style={{ margin: '0 0 16px' }}>
                  {t('重跑是「按当时那份重来一遍」：文件后来改过的，这里可以先定这次用当时那份还是现在这份。')}
                </p>

                <div className="t-caption" style={{ marginBottom: 4 }}>{GL.prompt}</div>
                <textarea
                  className="textarea t-body"
                  rows={5}
                  value={draft} disabled={busy}
                  onChange={(e) => setDraft(e.target.value)}
                  placeholder={t('把这次要怎么跑写清楚')}
                />
                <div className="t-caption" style={{ marginTop: 4 }}>
                  {suggestion
                    ? t('已把这条建议接在指令后面，可以继续改。')
                    : t('改的是这次重跑的起点；这一版记下的原话不会被改。')}
                </div>

                <div style={{ marginTop: 14 }}>
                  <div className="row" style={{ gap: 8, alignItems: 'baseline' }}>
                    <span className="t-caption grow">{t('当时用的文件')}</span>
                    <span className="chip">{t('这批会按「{0}」重来', inputModeLabel(batchMode))}</span>
                  </div>
                  {inputs.length > 0 && (
                    <div className="row wrap" style={{ gap: 4, margin: '6px 0' }} role="group" aria-label={t('这次用哪份')}>
                      {(['pinned', 'latest'] as InputMode[]).map((m) => (
                        <button key={m} className={`btn sm${batchMode === m ? ' accent' : ' ghost'}`}
                          disabled={busy} aria-pressed={batchMode === m} onClick={() => setBatchMode(m)}>{inputModeLabel(m)}</button>
                      ))}
                    </div>
                  )}
                  <InputList inputs={inputs} />
                </div>

                {error && (
                  <div className="err-inline sq" role="status" style={{ marginTop: 12, display: 'block' }}>
                    <div className="row" style={{ gap: 8, alignItems: 'baseline' }}>
                      <span className="t-caption grow">{error}</span>
                      {landed
                        // 已经查出来建成了：直接去那条线，这条路上不再写第二次
                        ? <button className="btn sm ghost" onClick={() => openNewLine(landed.project_id)}>{t('去新项目线')}</button>
                        : unknownFork
                          // 结果未知：不重试，先查一次（fork 会把原线冻住并记 forked_to，查得到就是成了）
                          ? (
                            <>
                              <button className="btn sm ghost" onClick={() => void probeFork()} disabled={probing || busy}>
                                {probing ? t('正在查…') : t('查一次是否已建')}
                              </button>
                              <button className="btn sm ghost" onClick={() => { onClose(); go('projects') }}>{t('查看项目列表')}</button>
                            </>
                          )
                          : <button className="btn sm ghost" onClick={() => void submit()} disabled={busy}>{GL.retry}</button>}
                    </div>
                    {steps.length > 0 && (
                      <ol className="t-caption" style={{ margin: '8px 0 0', paddingLeft: 18 }}>
                        {steps.map((line) => <li key={line} style={{ marginBottom: 4 }}>{line}</li>)}
                      </ol>
                    )}
                  </div>
                )}

                <div className="row" style={{ justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
                  <button className="btn" onClick={onClose} disabled={busy}>{t('先不重跑')}</button>
                  <button className="btn primary" onClick={() => void submit()} disabled={busy || unknownFork}>
                    {busy ? t('正在准备…') : t('准备重跑')}
                  </button>
                </div>
              </>
            )}
    </Dialog>
  )
}

/** 把「按这条建议改」接在当时的指令后面：空指令时不要留下两行空段 */
function withSuggestion(prompt: string, suggestion?: string | null): string {
  const s = (suggestion ?? '').trim()
  if (!s) return prompt
  const head = prompt.trim()
  return [head, t('按这条建议改：{0}', s)].filter(Boolean).join('\n\n')
}

/** 预填核对：后端搬过来的那份如实列出来（sha_status 与当时/现在两份 sha），不承诺「一模一样」之外的任何事 */
function RerunPrefill({ result, editedPrompt }: { result: ForkResult; editedPrompt: string }) {
  const prefill = result.prefill
  const rows: ForkInput[] = (prefill?.inputs ?? []).filter((x) => !!x && !!x.path)
  const drift = prefill?.drift ?? {}
  const count = (k: 'match' | 'changed' | 'missing') => (typeof drift[k] === 'number' ? drift[k] : rows.filter((x) => x.sha_status === k).length)
  const live = prefill?.prompt ?? ''
  const mode = prefill?.input_mode
  // 这个项目没有版本库时，后端按账本清单 + 当前工作区搬文件（snapshot=ledger）：这件事必须写在脸上，
  // 「清单里有、现在找不到」的文件也如实列出来 —— 不说的话，用户会以为派生线是 v0.1 的逐字节副本。
  const ledgerMode = result.snapshot === 'ledger'
  const missing = (result.missing ?? []).filter(Boolean)
  const changedPrompt = editedPrompt !== live

  return (
    <>
      <div className="card sq flat">
        <div className="row wrap" style={{ gap: 8, alignItems: 'baseline' }}>
          <span className="chip ok">{t('已从 {0} 派生 {1}', result.target_version || t('这一版'), result.version || t('新的一条线'))}</span>
          {typeof result.files === 'number' && <span className="chip">{t('带过去 {0} 个文件', result.files)}</span>}
          {mode && <span className="chip">{t('这批按「{0}」重来', inputModeLabel(mode))}</span>}
          {ledgerMode && <span className="chip warn">{t('按账本清单搬的')}</span>}
        </div>
        <div className="t-caption" style={{ marginTop: 6 }}>
          {t('共 {0} 份：{1} 份没变、{2} 份后来改过、{3} 份现在没有', rows.length, count('match'), count('changed'), count('missing'))}
        </div>
        {ledgerMode && (
          <div className="t-caption" style={{ marginTop: 6 }}>
            {t('这一版没有完整快照，已按当时的文件清单从当前项目取回内容。')}
          </div>
        )}
        {missing.length > 0 && (
          <div className="card sq flat" style={{ marginTop: 8 }} role="status">
            <div className="row" style={{ gap: 8, alignItems: 'baseline' }}>
              <Icon name="warn" size={16} />
              <span className="t-body grow">{t('这 {0} 份文件账本里有、现在这台机器上找不到了，没有搬过去', missing.length)}</span>
            </div>
            <div className="t-caption" style={{ marginTop: 4 }}>
              {missing.map((rel) => <div key={rel} className="ellipsis" title={rel}>{rel}</div>)}
            </div>
            <div className="t-caption" style={{ marginTop: 4 }}>
              {t('要连它们一起重跑，先把这些文件补回原项目的工作区，再从这里重跑一次。')}
            </div>
          </div>
        )}
      </div>

      <section style={{ marginTop: 12 }}>
        <div className="t-caption" style={{ marginBottom: 4 }}>{changedPrompt ? GL.prompt : t('指令')}</div>
        <div className="card sq">
          <div className="t-body" style={{ whiteSpace: 'pre-wrap' }}>{live || t('这一版没留下当时的指令。')}</div>
        </div>
        {changedPrompt && (
          <div className="card sq flat" style={{ marginTop: 8 }}>
            <div className="row" style={{ gap: 8, alignItems: 'baseline' }}>
              <span className="t-caption grow">{t('本次将发送的指令')}</span>
              <button
                className="btn sm ghost"
                onClick={() => void copyNow(editedPrompt).then(() => toast(t('已复制'), { tone: 'ok' })).catch(() => toast(t('没能复制，手动选一下'), { tone: 'bad' }))}
              ><Icon name="copy" size={14} />{t('复制')}</button>
            </div>
            <div className="t-body" style={{ whiteSpace: 'pre-wrap', marginTop: 4 }}>{editedPrompt}</div>
          </div>
        )}
      </section>

      <section style={{ marginTop: 12 }}>
        <div className="t-caption" style={{ marginBottom: 4 }}>{t('当时用的文件，现在还是不是那份')}</div>
        {rows.length
          ? (
            <div className="card sq" role="list">
              {rows.map((f) => (
                <div key={f.path} role="listitem" style={{ padding: '6px 0' }}>
                  <div className="row wrap" style={{ gap: 8, alignItems: 'baseline' }}>
                    <Icon name={f.current_present === false ? 'warn' : 'file'} size={16} />
                    <span className="grow ellipsis t-body" title={f.path}>{f.path}</span>
                    <span className={`chip ${shaStatusTone(f.sha_status)}`}>{shaStatusLabel(f.sha_status)}</span>
                  </div>
                  <div className="row wrap t-caption" style={{ gap: 10, marginTop: 2 }}>
                    <span>{t('当时 {0}', shortSha(f.sha) || t('没读到'))}</span>
                    <span>{t('现在 {0}', shortSha(f.current_sha) || t('没有这份'))}</span>
                    {f.bytes != null && <span>{fmtBytes(f.bytes)}</span>}
                  </div>
                </div>
              ))}
            </div>
          )
          : <Empty text={t('这一版当时没有挂任何文件。')} />}
      </section>

      <section style={{ marginTop: 12 }}>
        <div className="t-caption" style={{ marginBottom: 4 }}>{t('模型')}</div>
        <div className="row wrap" style={{ gap: 8 }}>
          <span className="chip">
            {prefill?.model?.id
              ? t('当时用的 {0}', prefill.model.id)
              : t('这一版没记模型')}
          </span>
        </div>
      </section>
    </>
  )
}

/** 当时用的文件清单：present=false 是「当时文件已不在」，不是数据错误 */
function InputList({ inputs }: { inputs: CheckpointInput[] }) {
  if (!inputs.length) {
    return <Empty text={t('这一版当时没有挂任何文件。')} />
  }
  return (
    <div className="card sq" role="list">
      {inputs.map((f) => (
        <div key={f.path} role="listitem" className="row" style={{ gap: 8, padding: '6px 0', alignItems: 'baseline' }}>
          <Icon name={f.present === false ? 'warn' : 'file'} size={16} />
          <span className="grow ellipsis t-body" title={f.path}>{f.path}</span>
          {f.bytes != null && <span className="t-caption">{fmtBytes(f.bytes)}</span>}
          <span className={`chip${f.present === false ? ' warn' : ''}`}>{inputStateLabel(f.present)}</span>
        </div>
      ))}
    </div>
  )
}
