// 访客只读版 /shared/:tok（T-131）：和项目首页、迭代详情看到的是同一批内容，但**没有任何写操作按钮**，
// 顶部固定一条「只读链接」。验收标准是 spec §5.5 的「30 秒看懂」：首屏就有项目名/成员/当前版本/最后更新，
// 10 秒内看得到 ⚠️ 标记，点一条迭代就看到当时的指令与文件，点「查看原会话」能展开工具调用。
//
// 数据只走 §3.4 的 5 个只读 HTTP 端点（GET /v1/shared/<tok>/*）：不带登录态、不认 Core，
// 所以未登录的访客打开这条链接也能渲染；单会话 Private 已下线（项目内全共享），会话只在链接本身失效时 404。
// 迭代详情与原始会话就地展开（不跳路由）：访客不该因为点开一条迭代就丢掉时间线位置。
import { useState } from 'react'
import { Icon } from '../components/Icon'
import { Empty, PageState } from '../components/ui'
import { t } from '../lib/i18n'
import { stepAction } from '../lib/trace'
import {
  asIteration, asIterationPage, asProject, asSessionRead, deliverablesOf, fmtAgo, fmtBytes, fmtWhen, fmtWords,
  projectHealth, scrub, sharedBase, useSharedQuery,
  type Deliverable, type Iteration, type SessionMessage,
} from '../lib/group'
import {
  changeOpLabel, groupErrorText, inputStateLabel, isLinkGone,
  projectKindLabel, visibilityLabel, GL,
} from '../lib/groupI18n'
import { FlagChips, GroupShell, LoadingCards, MemberChips, ReviewChip, SectionTitle } from './ProjectHome'

export function SharedProject({ tok }: { tok: string }) {
  const [openIt, setOpenIt] = useState<string | null>(null)
  const pj = useSharedQuery(tok, '/', asProject)
  const tl = useSharedQuery(tok, '/timeline?limit=20&offset=0', asIterationPage)
  const p = pj.data
  const items = tl.data?.items ?? []
  const total = tl.data?.total ?? 0
  const gone = isLinkGone(pj.code) || isLinkGone(tl.code)
  const lastAt = p?.updated_at ?? items[0]?.at
  const h = projectHealth(items)
  // 记录人显示名：只有 project.json 里写了 display_name 才有名字；没写就只显示成员身份
  const names: Record<string, string> = {}
  for (const m of p?.members ?? []) if (m.display_name) names[m.member_id] = m.display_name

  // 只读链接失效（过期 / 被撤销 / 转成私有）：一句人话，不回裸 404
  if (gone) {
    return (
      <div className="page-inner">
        <PageState
          fill="area" kind="info" graceMs={0} alert
          title={t('这条只读链接打不开了')}
          text={groupErrorText(pj.code ?? tl.code)}
        />
      </div>
    )
  }

  const banner = (
    <div className="connbar local t-caption" role="status" style={{ marginTop: 12, borderRadius: 12 }}>
      <Icon name="lock" size={14} />
      <span className="grow">{t('只读链接：你能看这个项目的版本记录，不能改任何东西。')}</span>
      <span className="chip">{GL.readOnlyLink}</span>
    </div>
  )

  return (
    <GroupShell title={p?.name || t('项目')} sub={p ? projectKindLabel(p.kind) : null} banner={banner}>
      {/* 头：成员、当前版本、最后更新（30 秒看懂第 1 步） */}
      {!p && pj.code
        ? <PageState kind="error" graceMs={0} title={t('没加载出来')} text={groupErrorText(pj.code)} action={GL.retry} onAction={pj.refetch} />
        : !p
          ? <LoadingCards n={1} lines={2} />
          : (
            <section className="card sq">
              <div className="row wrap" style={{ gap: 8 }}>
                <MemberChips members={p.members} />
                <span className="grow" />
                <span className="chip accent">{t('当前版本 {0}', items[0]?.version || t('还没记'))}</span>
              </div>
              <div className="row wrap" style={{ gap: 6, marginTop: 10 }}>
                <span className="chip ok">{t('通过 {0}', h.pass)}</span>
                <span className="chip warn">{t('存疑 {0}', h.suspect)}</span>
                <span className={`chip${h.fail ? ' bad' : ''}`}>{t('不通过 {0}', h.fail)}</span>
                {h.unchecked > 0 && <span className="chip">{t('未检视 {0}', h.unchecked)}</span>}
                {h.flagged > 0 && <span className="chip warn">{t('⚠️ 有标记 {0} 条', h.flagged)}</span>}
              </div>
              <div className="t-caption" style={{ marginTop: 8 }}>
                {lastAt ? t('最后更新 {0}（{1}）', fmtWhen(lastAt), fmtAgo(lastAt)) : t('还没有记过版本')}
              </div>
            </section>
          )}

      {/* 时间线：版本 / 时间 / 成员 / 摘要，点一条就地展开详情 */}
      <section>
        <SectionTitle right={<span className="t-caption">{tl.data ? t('共 {0} 条', total) : ''}</span>}>{GL.timeline}</SectionTitle>
        {!tl.data && tl.code
          ? <PageState kind="error" graceMs={0} title={t('时间线没加载出来')} text={groupErrorText(tl.code)} action={GL.retry} onAction={tl.refetch} />
          : !tl.data
            ? <LoadingCards n={2} lines={2} />
            : !items.length
              ? <Empty title={t('还没有记下任何一版')} text={t('这个项目还没有版本记录。')} />
              : (
                <div className="stack" role="list">
                  {items.map((it) => (
                    <div key={it.it_id} role="listitem">
                      <IterationCard
                        tok={tok} it={it} names={names}
                        open={openIt === it.it_id}
                        onToggle={() => setOpenIt(openIt === it.it_id ? null : it.it_id)}
                      />
                    </div>
                  ))}
                  {items.length < total && <div className="t-caption">{t('这里只列最近 {0} 条。', items.length)}</div>}
                </div>
              )}
      </section>

      {/* 交付物：只读下载，点了能看出它由哪一版产出（30 秒看懂第 5 步） */}
      <section>
        <SectionTitle>{GL.deliverables}</SectionTitle>
        <SharedDeliverables tok={tok} list={deliverablesOf(p)} onOpenIt={(it) => setOpenIt(it)} />
      </section>
    </GroupShell>
  )
}

/** 一条迭代：折叠时是摘要行；展开后就地给出当时的指令、文件清单、变更文件、检视结论 */
function IterationCard({ tok, it, names, open, onToggle }: {
  tok: string; it: Iteration; names: Record<string, string>; open: boolean; onToggle: () => void
}) {
  const detail = useSharedQuery(tok, `/i/${encodeURIComponent(it.it_id)}`, asIteration)
  const row = detail.data ?? it
  const prompt = scrub(row.checkpoint?.prompt)
  const inputs = row.checkpoint?.inputs ?? []
  const changes = row.changes ?? []
  const by = it.by ? (names[it.by] || t('项目成员')) : ''
  return (
    <div className="card sq">
      <button
        onClick={onToggle}
        aria-expanded={open}
        style={{ width: '100%', textAlign: 'left', background: 'none', border: 0, font: 'inherit', padding: 0 }}
      >
        <div className="row" style={{ gap: 8, alignItems: 'baseline' }}>
          <span className="t-card-title">{it.version || t('一版')}</span>
          <span className="t-caption">{fmtWhen(it.at)}</span>
          {by && <span className="t-caption">· {by}</span>}
          <span className="grow" />
          <ReviewChip stub={it.review} />
          <Icon name="expand" size={14} />
        </div>
        <div className="t-body" style={{ marginTop: 4 }}>{scrub(it.summary) || t('这一版没有留下摘要')}</div>
        <div style={{ marginTop: 6 }}><FlagChips it={it} /></div>
      </button>

      {open && (
        <div className="stack" style={{ marginTop: 12 }}>
          {detail.code && !detail.data
            ? <PageState kind="error" graceMs={0} title={t('这一版没加载出来')} text={groupErrorText(detail.code)} action={GL.retry} onAction={detail.refetch} />
            : !detail.data && <LoadingCards n={1} lines={3} />}

          <div>
            <div className="row" style={{ justifyContent: 'space-between', alignItems: 'baseline' }}>
              <span className="t-section">{GL.prompt}</span>
              <span className="t-caption">{fmtWords(prompt)}</span>
            </div>
            {prompt
              ? <div className="t-body" style={{ whiteSpace: 'pre-wrap', marginTop: 4 }}>{prompt}</div>
              : <div className="t-caption">{t('这一版没留下当时的指令。')}</div>}
          </div>

          <div>
            <div className="t-section">{GL.inputs}</div>
            {inputs.length ? (
              <div role="list">
                {inputs.map((f) => (
                  <div key={f.path} role="listitem" className="row" style={{ gap: 8, padding: '4px 0', alignItems: 'baseline' }}>
                    <Icon name={f.present === false ? 'warn' : 'file'} size={14} />
                    <span className="grow ellipsis t-body" title={f.path}>{f.path}</span>
                    {f.bytes != null && <span className="t-caption">{fmtBytes(f.bytes)}</span>}
                    <span className={`chip${f.present === false ? ' warn' : ''}`}>{inputStateLabel(f.present)}</span>
                  </div>
                ))}
              </div>
            ) : <div className="t-caption">{t('这一版当时没有挂任何文件。')}</div>}
          </div>

          <div>
            <div className="t-section">{GL.changes}</div>
            {changes.length ? (
              <div role="list">
                {changes.map((ch) => (
                  <div key={`${ch.op ?? ''}:${ch.path}`} role="listitem" className="row" style={{ gap: 8, padding: '4px 0', alignItems: 'baseline' }}>
                    <span className="chip">{changeOpLabel(ch.op)}</span>
                    <span className="grow ellipsis t-body" title={ch.path}>{ch.path}</span>
                    {ch.bytes != null && <span className="t-caption">{fmtBytes(ch.bytes)}</span>}
                  </div>
                ))}
              </div>
            ) : <div className="t-caption">{t('这一版没有改动文件。')}</div>}
          </div>

          {row.visibility && row.visibility !== 'team' && <div className="chip warn">{visibilityLabel(row.visibility)}</div>}

          {/* 查看原会话：私有会话这里只会是「该会话为私有」 */}
          {row.session_id
            ? <SharedSession tok={tok} sid={row.session_id} />
            : <div className="t-caption">{t('这一版没有留下原始会话。')}</div>}
        </div>
      )}
    </div>
  )
}

/** 原始会话（就地折叠展开；工具调用一条一行，点开看参数与结果） */
function SharedSession({ tok, sid }: { tok: string; sid: string }) {
  const [open, setOpen] = useState(false)
  const q = useSharedQuery(tok, `/s/${encodeURIComponent(sid)}`, asSessionRead)
  const msgs = q.data?.messages ?? []
  const gone = isLinkGone(q.code)
  return (
    <div>
      <button className="btn sm" onClick={() => setOpen((x) => !x)} aria-expanded={open}>
        <Icon name="chat" size={14} />{GL.viewSession}
      </button>
      {open && (
        <div className="stack" style={{ marginTop: 8 }}>
          {!q.data && !q.code
            ? <LoadingCards n={1} lines={2} />
            : gone
              ? (
                <div className="card sq flat row" style={{ gap: 8 }}>
                  <Icon name="lock" size={16} />
                  <span className="t-body">{t('这条只读链接已经失效了。')}</span>
                </div>
              )
              : !msgs.length
                ? <div className="t-caption">{t('这段会话没有留下正文。')}</div>
                : msgs.map((m, i) => <SharedMessage key={i} m={m} />)}
        </div>
      )}
    </div>
  )
}

const CLAMP = 280

function SharedMessage({ m }: { m: SessionMessage }) {
  const [open, setOpen] = useState(false)
  const text = scrub(m.text)
  const long = text.length > CLAMP
  const shown = open || !long ? text : text.slice(0, CLAMP) + '…'
  if (m.role === 'tool') {
    return (
      <div className="card sq flat">
        <button
          className="row"
          onClick={() => setOpen((x) => !x)}
          aria-expanded={open}
          style={{ gap: 8, width: '100%', textAlign: 'left', background: 'none', border: 0, font: 'inherit', padding: 0 }}
        >
          <Icon name="tool" size={14} />
          <span className="grow ellipsis t-body">{m.tool?.name ? stepAction({ name: m.tool.name }) : t('工具调用')}</span>
          <Icon name="expand" size={12} />
        </button>
        {open && (
          <pre className="t-caption" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word', margin: '8px 0 0' }}>
            {pretty(m.tool?.args)}{m.tool?.result != null ? '\n\n' + pretty(m.tool.result) : ''}
          </pre>
        )}
      </div>
    )
  }
  return (
    <div className="card sq">
      <div className="row" style={{ gap: 8, alignItems: 'baseline' }}>
        <span className="chip accent">{m.role === 'user' ? t('发起的人') : 'mili'}</span>
        <span className="grow" />
        <span className="t-caption">{fmtWhen(m.at)}</span>
      </div>
      <div className="t-body" style={{ marginTop: 6, whiteSpace: 'pre-wrap' }}>{shown}</div>
      {long && <button className="btn sm ghost" style={{ marginTop: 6 }} onClick={() => setOpen((x) => !x)}>{open ? t('收起') : t('看全文')}</button>}
    </div>
  )
}

function pretty(v: unknown): string {
  if (v == null) return ''
  if (typeof v === 'string') return v.slice(0, 2000)
  try { return JSON.stringify(v, null, 2).slice(0, 2000) } catch { return String(v) }
}

/** 交付物只读下载：GET /v1/shared/<tok>/f/<path>；点了同时把对应的那一版展开 */
/** 访客页的交付物清单（导出给 web/test/noCoreContext.test.ts：契约→渲染的回归闸） */
export function SharedDeliverables({ tok, list, onOpenIt }: { tok: string; list: Deliverable[] | null; onOpenIt: (it: string) => void }) {
  if (list == null) return <Empty text={t('这一版只读链接没有带交付物清单。')} />
  if (!list.length) return <Empty text={t('还没有交付物。')} />
  return (
    <div role="list" className="card sq">
      {list.map((d) => (
        <div key={d.path} role="listitem" className="row" style={{ gap: 8, padding: '6px 0', alignItems: 'baseline' }}>
          <Icon name="file" size={16} />
          <a
            className="grow ellipsis t-body"
            href={sharedBase(tok) + '/f/' + d.path.split('/').map(encodeURIComponent).join('/')}
            target="_blank"
            rel="noreferrer noopener"
            title={d.path}
          >
            {d.path}
          </a>
          {fmtBytes(d.bytes) && <span className="t-caption">{fmtBytes(d.bytes)}</span>}
          {d.it_id
            ? <button className="chip" onClick={() => onOpenIt(d.it_id!)}>{t('看是哪一版做的')}</button>
            : <span className="t-caption">{t('还没对上哪一版')}</span>}
        </div>
      ))}
    </div>
  )
}
