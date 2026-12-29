// 记忆页（pam-muse-ref/specs/memory-ui.md）：#/memory 首页、#/memory?f=user|memory|soul|identity 全文编辑。
// 首页自上而下：搜索 → 「关于你」画像卡（USER.md）→「你记得我什么？」→ 长期记忆（MEMORY.md 每行一条，⋯ 删除）→ 记忆库（有才出）→ 人物（People.tsx）→ 性格与身份 → 最近的变化（夜间成长的人设改动，可撤销）。
// 用 Core memory.files.get/put（hash、base_hash 冲突）、memory.forget、事件 memory.files.updated；界面不出现文件名、标题行、id、分数。
// 陪伴层 #12（companion/design.md §3.6，Figma memory-page/*）：搜索下面先放「我了解的你」夜间画像（照 Today 记忆屏主卡），长期记忆换成五节 claims 条目
// （照 Pally 人物卡出处：正文 + 原话 + 日期，⋯ 修改 / 别再提 / 删除）；Core memory.page、memory.claims.update / mute、memory.forget{claim_id}。还没有 claims 时退回 MEMORY.md 按行列。
// 画像持续构建（docs/design/portrait.md §D）：搜索下面「正在读」（sources.list 里读取开着、读到过东西的来源，点了进 设置 › 数据源）；
// 推断的条目标「推断」+ 几份材料 +「确认」（memory.claims.confirm）；来自截图 / 照片的条目写出处、能看原图（GET /v1/ingest/image/{id}）；
// 长期记忆下面「最近的变化」（memory.page.changes）；画像有 sentences 时按句显示，点一句高亮它依据的条目。纯逻辑在 lib/sources.ts、lib/memoryPage.ts。
// 版式（0.3.9.3，和动态页同一套卡片）：搜索 →「我了解的你」每个主题一张卡（主题名 + 两三句 +「查看依据」）→「关于你」卡 →「你记得我什么？」→ 长期记忆一张卡
// （每节一行：节名 + 一句预览，点开才列条目）→「正在读」「记忆最近的变化」两张并排的卡 → 已撤回 → 记忆库 → 人物 → 性格与身份 → 最近的变化。只换版式，接口和操作不变。
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useChat } from '../App'
import { go, useConn, useCore, useEvents, useQuery, useRoute, type Identity } from '../lib/core'
import { MAIN } from '../lib/chat'
import type { CoreError } from '../lib/client'
import { md, stamp } from '../lib/format'
import { locale } from '../lib/i18n'
import { Icon, Avatar } from '../components/Icon'
import { FeedCard } from '../components/FeedCard'
import { Dialog, ErrorState, Menu, toast } from '../components/ui'
import { num, t } from '../lib/i18n'
import { DESKTOP_Q } from '../lib/hover'
import { router } from '../lib/router'
import { useEscapeConsumer } from '../lib/useLayer'
import { MemorySearch, PeopleHits, PeopleSection, PersonPage, usePeopleFind, type PKind } from './People'
import { moduleOn, useModule } from '../lib/modules'
import { ModuleOff } from '../components/ui'
import { ImageViewer } from '../components/ChatMedia'
import { SEC_KEYS } from '../lib/memoryPaging'
import { useMemoryPage } from '../lib/useMemoryPage'
import { changeRow, evidenceLabel, imageOrigin, portraitCards, sectionPreview, sectionRows, type Change, type ClaimGroup, type ClaimImage, type PortraitCard } from '../lib/memoryPage'
import { topicLine, unblockedToast, type BlockedTopic } from '../lib/forgetCard'

type Snap = { content: string; hash: string; updated_at: number | null }
type FileKey = 'user' | 'memory' | 'soul' | 'identity' | 'agents' | 'tools'
const FILE_NAME: Record<FileKey, string> = { user: 'USER', memory: 'MEMORY', soul: 'SOUL', identity: 'IDENTITY', agents: 'AGENTS', tools: 'TOOLS' }
const FILE_TITLE: Record<FileKey, string> = { user: t('关于你'), memory: t('长期记忆'), soul: t('说话方式'), identity: t('身份'), agents: t('做事的约定和教训'), tools: t('设备与工具备注') }
const ASK = t('你记得我什么？')
const UPDATED = ['memory.files.updated', 'memory.updated']
const PAGE_UPDATED = ['memory.updated', 'memory.files.updated']
// ---- 五节条目（memory.page）
// source：出处（Core memory_source.source_view）。user 他说的；tool 工具真实输出；external 外部资料；self mili 自己答应的；model 只有模型的说法（旧数据，标「未证实」）
// from：这条来自读到的哪类数据（「短信」「Chrome 浏览记录」「文件」…，Core memory_source.origin_name），有就写「来自 X」
// images：这条是从哪几张截图 / 照片读出来的（来自图片的条目才有）
type Source = { kind: 'user' | 'tool' | 'external' | 'self' | 'model' | ''; tools?: string[]; at?: number; session_id?: string; from?: string; images?: ClaimImage[] }
// hypothesis：只有一处来源、还没被印证的推断（标「推断」，给「确认」）；evidence：印证它的材料有几份（旧 Core 没有这个字段）
// pending：只在聊天截图里看到、还没有别的来源印证（标「待印证」，旧 Core 没有这个字段）
// 边界：display 是不露细节的一句或用户起的短标签（label），原文在 detail，点开才显示（旧 Core 没有这两项，照旧显示 display）
type Claim = { claim_id: string; kind: string; text: string; display?: string; detail?: string; label?: string; quote?: string; at?: number | null; valid_until?: number | null; source?: Source; unverified?: boolean; hypothesis?: boolean; pending?: boolean; confidence?: number; evidence?: number }
type Retracted = { claim_id: string; kind: string; display: string; at: number | null; reason?: string }
type SecKey = 'recent' | 'preference' | 'fact' | 'ongoing' | 'boundary'
// sentences：画像按句给出，每句标出依据的条目；changes：最近 30 天条目的变化（升级、降级、过期、合并…），新的在前。两者旧 Core 都没有
// themes：画像按主题分好的句子（在做的事、常联系的人…，Core page.portrait_themes）；groups：一节里同一来源的多条收成一组。旧 Core 都没有
type Sentence = { text: string; claims?: string[] }
type Theme = { key: string; label: string; sentences: Sentence[] }
type Portrait = { text: string; updated_at: number | null; sentences?: Sentence[]; themes?: Theme[] }
// sections 只有已经取到的节；totals 是每节的总条数（没取的节也有），next 是这一节还有没有下一页（memory.page 按需取，lib/memoryPaging.ts）
type MemPage = { portrait: Portrait; sections: { key: SecKey; items: Claim[]; groups?: ClaimGroup[]; total?: number; next?: string | null }[]; count?: number; totals?: Record<SecKey, number>; retracted?: Retracted[]; changes?: Change[] }
const SEC_TITLE: Record<SecKey, string> = { recent: t('近况'), preference: t('偏好'), fact: t('长期事实'), ongoing: t('进行中'), boundary: t('边界') }
const day = (ms?: number | null) => (ms ? new Date(ms).toLocaleDateString(locale, { month: 'short', day: 'numeric' }) : '')

// ---- 长期记忆条目和「关于你」正文由 Core 的 memory.list 给（解析 USER.md / MEMORY.md 的固定格式在 Core，端上不拆 markdown）
/** 「关于你」还没写时的说法：下面已经有记忆条目就不能说「还不太了解你」（M24） */
export function profileEmpty(known: number, tr: (k: string, ...a: (string | number)[]) => string): string {
  return known > 0 ? tr('记忆条目 {0} 条', known) : tr('我还不太了解你。')
}
// memory.list：profile 是「关于你」正文；entries 是 MEMORY.md 的条目（orphan = 没被任何记忆条目收录，列在「其他」里；text 已是给他看的那句，raw 是删除时交回去的原文）
type Entry = { line: number; raw: string; text: string; section: string; orphan: boolean }
// about：AI 每天写的一段（Core mem/about_you.py，和用户手写的 profile 分开；auto=false 是他清除过 / 关了）
type About = { text: string; updated_at: number | null; auto: boolean; sentences?: { text: string; lines: string[] }[] }
type MemList = { hash: string; profile: { text: string; empty: boolean }; about?: About; entries: Entry[] }
const norm = (s: string) => s.normalize('NFKC').toLowerCase()
const matches = (q: string) => { const w = norm(q).split(/\s+/).filter(Boolean); return (s: string) => { const n = norm(s); return w.every((x) => n.includes(x)) } }

// ---- 页头：同设置子页（手机圆形返回 + 居中标题，桌面「‹ 标题」居左）；右侧可放一个动作
function Head({ title, back, right }: { title: string; back: () => void; right?: ReactNode }) {
  return (
    <div className="cn-head">
      <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={back}><Icon name="back" /></button>
      <h1 className="t-card-title">{title}</h1>
      {right ?? <span aria-hidden />}
    </div>
  )
}

export function Memory() {
  const { q } = useRoute()
  const f = q.get('f') as FileKey | null
  if (f === 'identity' && !q.get('edit')) {
    // 有未保存的身份草稿：直接进编辑页（同 Android MemoryFileScreen）；replace 不留历史，返回不会再弹回编辑页
    if (sessionStorage.getItem('pam.memory.draft.identity') != null) { location.replace('#/memory?f=identity&edit=1'); return null }
    return <IdentityPage />
  }
  if (f && FILE_NAME[f]) return <Editor key={f} file={f} exit={f === 'identity' ? () => go('memory', { f: 'identity' }) : home} />
  for (const k of ['person', 'group'] as PKind[]) { const slug = q.get(k); if (slug && !moduleOn('relationships')) return <ModuleOff />; if (slug) return <PersonPage key={k + slug} kind={k} slug={slug} head={(title, back) => <Head title={title} back={back} />} /> }
  return <Home />
}

/** 返回：从设置进来回设置，从搜索页进来回搜索页（带原来的查询，app-search S11），否则回聊天 */
const home = () => go('memory')
const leave = () => {
  const from = sessionStorage.getItem('pam.memory.from')
  if (from === 'settings') go('settings')
  else if (from === 'search' && matchMedia(DESKTOP_Q).matches && router.canGoBack()) router.back({ page: 'chat' }) // 桌面是从 ⌘K 面板点进来的：回到打开面板的那一页（再按 ⌘K 接着上次的词）
  else if (from === 'search') { const q = sessionStorage.getItem('pam.memory.search_q') || ''; go('search', q ? { q } : {}) }
  else go('chat')
}
export { openMemory } from '../lib/memoryNav'
/** 旧链接 #/settings?tab=memory → 记忆页 */
import { openMemory } from '../lib/memoryNav'
export function MemoryRedirect() { useEffect(() => openMemory('settings'), []); return null }

// ---- 删除一条（长期记忆或记忆库）：确认框 → memory.forget；对不上时提示刚被改过并重拉
function useForget(after: () => void) {
  const c = useCore()
  const [pending, setPending] = useState<{ file: string; line: number; text: string; hash: string } | { claim_id: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const run = async () => {
    if (!pending) return
    setBusy(true)
    try {
      await c.request('memory.forget', 'claim_id' in pending ? { claim_id: pending.claim_id } : { file: pending.file, line: pending.line, text: pending.text, base_hash: pending.hash })
      toast(t('已删除'), { tone: 'ok' })
    } catch (e) {
      toast((e as CoreError).code === 'conflict' ? t('这条记忆刚刚被改过了，已刷新') : t('没能删除，稍后再试'), { tone: 'bad' })
    } finally { setBusy(false); setPending(null); after() }
  }
  const dialog = pending && (
    <Dialog title={t('删除这条记忆？')} onClose={() => !busy && setPending(null)}>
      <p className="t-body" style={{ margin: '0 0 16px' }}>{t('我会忘掉这条，以后整理也不会再记回来。聊天记录里的原话还在，要删可以去删那几条消息。')}</p>
      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button className="btn" onClick={() => setPending(null)} disabled={busy}>{t('取消')}</button>
        <button className="btn danger" onClick={run} disabled={busy}>{t('删除')}</button>
      </div>
    </Dialog>
  )
  return { ask: setPending, dialog }
}

function EntryRow({ text, tag, sub, onDelete }: { text: string; tag?: string; sub?: string; onDelete?: () => void }) {
  return (
    <div className="mem-row">
      <div className="grow mem-text">
        {tag && <span className="mem-tag t-caption">{tag}</span>}
        <div className="t-body">{text}</div>
        {sub && <div className="t-caption">{sub}</div>}
      </div>
      {onDelete && <Menu fixed label={t('更多')} items={[{ label: t('删除'), danger: true, onSelect: onDelete }]} />}
    </div>
  )
}

function LoadFailed({ retry }: { retry: () => void }) {
  return <ErrorState page onRetry={retry} />  // 记忆各页整页没加载出来：共用整页居中态（PageState）
}
const Skel = () => <div className="list-rows sq set-group" aria-hidden>{[60, 40, 50].map((w, i) => <div key={i} className="mem-row"><i className="skel" style={{ width: w + '%' }} /></div>)}</div>
// ---- 首页
function Home() {
  const { q: rq } = useRoute()
  const mem = useQuery<MemList>('memory.list', {}, UPDATED)  // 「关于你」正文和长期记忆条目（Core 拆好的）
  const page = useMemoryPage<Claim, ClaimGroup, Portrait, Retracted, Change, unknown>(PAGE_UPDATED)  // 首屏只取画像 + 第一节，其余节展开时再取
  const companionOn = useModule('companion') // 陪伴与成长模块关着：不显示「最近的变化」（docs/design/modules.md）
  const peopleOn = useModule('relationships') // 人物关系模块关着：不显示人物段和人物命中（docs/design/modules.md）
  const claims = useMemo(() => (page.data?.sections ?? []).flatMap((x) => x.items.map((it) => ({ ...it, sec: x.key }))), [page.data])
  const [s, setS] = useState(() => rq.get('q') ?? '')
  const top = useRef<HTMLDivElement>(null)
  const list = useMemo(() => (mem.data?.entries ?? []).filter((e) => e.orphan), [mem.data])  // 没被任何记忆条目收录的行
  const refresh = () => { mem.refetch(); page.refetch() }
  const forget = useForget(refresh)
  const claimAct = useClaimAct(forget, refresh)
  // 高亮的条目：点画像里的一句（sent 记下是哪一句，再点一下取消）或「最近的变化」里的一行，滚到页面上最靠前的那条
  // 页面上现有条目的 id（画像句子、最近的变化据此判断依据还在不在）；还有节没取全时，没见到的 id 先算在：点了再取到那一节定位
  const known = useMemo(() => {
    const ids = new Set(claims.map((x) => x.claim_id))
    const partial = SEC_KEYS.some((k) => (page.data?.totals?.[k] ?? 0) > (page.data?.sections.find((x) => x.key === k)?.items.length ?? 0))
    return partial ? Object.assign(new Set(ids), { has: () => true }) as Set<string> : ids
  }, [claims, page.data])
  const [hl, setHl] = useState<{ ids: string[]; sent: number | null }>({ ids: [], sent: null })
  const locating = useRef(0)
  const locate = async (ids: string[], sent: number | null = null) => {
    const n = ++locating.current
    if (sent != null && sent === hl.sent) { setHl({ ids: [], sent: null }); return }
    await page.ensureClaims(ids)
    if (n === locating.current) setHl({ ids, sent })
  }
  useLayoutEffect(() => {
    if (!hl.ids.length) return
    const row = [...(top.current?.querySelectorAll<HTMLElement>('[data-claim]') ?? [])].find((el) => hl.ids.includes(el.dataset.claim ?? ''))
    if (!row) { toast(t('没加载出来，稍后再试'), { tone: 'bad' }); return }
    row.querySelector<HTMLElement>('.mem-claim')?.focus({ preventScroll: true })
    row.scrollIntoView({ block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
  }, [hl])
  const delMem = (e: Entry) => mem.data && forget.ask({ file: 'MEMORY', line: e.line, text: e.raw, hash: mem.data.hash })
  const searching = s.trim() !== ''
  const hit = matches(s)
  const useClaims = (page.data?.count ?? 0) > 0
  const orphanLines = list  // Core 标了 orphan 的行
  const memHits = searching ? list.filter((e) => hit(e.text)) : []
  const claimHits = searching ? claims.filter((it) => hit(it.text + '\n' + (it.display ?? '') + '\n' + (it.quote ?? ''))) : []
  const people = usePeopleFind(s, peopleOn)  // 人和圈子由 Core 搜（名单不整份取回来）
  useEffect(() => { if (!searching) top.current?.closest('.page')?.scrollTo({ top: 0 }) }, [searching])
  const [collecting, setCollecting] = useState(searching)
  useEffect(() => {
    if (!searching || page.loading) return
    let active = true
    setCollecting(true)
    void page.ensureEverything().finally(() => { if (active) setCollecting(false) })
    return () => { active = false }
  }, [searching, page.loading, page.ensureEverything])
  const failed = !mem.data && mem.error
  // 画像排在「关于你」上方。首次一起显示，后台刷新保留已有内容。
  const initialLoading = (!mem.data && mem.loading) || (!page.data && page.loading)
  return (
    <div className="page-inner settings cn mem mem-home" ref={top}>
      <Head title={t('记忆')} back={leave} />
      <MemorySearch className="cn-search" label={t('搜索记忆')} value={s} onChange={setS} />
      {failed ? <LoadFailed retry={refresh} /> : searching ? <>
        {collecting || page.loading || mem.loading || people.loading ? <p className="t-body mem-muted" role="status">{t('加载中…')}</p>
          : page.error || people.error ? <ErrorState compact onRetry={() => { if (people.error) people.retry(); if (page.error) refresh() }} />
            : memHits.length + claimHits.length + people.rows.length === 0 && <p className="t-body mem-muted" role="status">{t('没有找到相关的记忆')}</p>}
          {(claimHits.length > 0 || memHits.length > 0) && <><h2 className="t-section">{t('长期记忆')}</h2>
            <div className="list-rows sq set-group">
              {claimHits.map((it) => <ClaimRow key={it.claim_id} it={it} sec={it.sec} act={claimAct} />)}
              {memHits.map((e) => <EntryRow key={e.line} text={e.text} onDelete={() => delMem(e)} />)}
            </div></>}
          <PeopleHits rows={people.rows} q={s.trim()} />
      </> : initialLoading ? <PortraitSection loading /> : <>
        <Portrait p={page.data?.portrait} known={known} picked={hl.sent} onPick={(i, ids) => locate(ids, i)} />
        <Profile q={mem} known={page.data ? page.data.count ?? page.data.sections.reduce((n, x) => n + x.items.length, 0) : 0} />
        <AskButton />
        <div className="mem-sec-head"><h2 className="t-section">{t('长期记忆')}</h2>
          <button className="link-btn t-body" onClick={() => go('memory', { f: 'memory' })}>{t('编辑')}</button></div>
        {useClaims ? (
          <div className="list-rows sq set-group mem-ltm">
            {SEC_KEYS.filter((k) => (page.data!.totals?.[k] ?? 0) > 0).map((k) => <ClaimSection key={k} k={k} sec={page.data!.sections.find((x) => x.key === k)} total={page.data!.totals![k]} act={claimAct} hl={hl.ids}
              onOpen={() => void page.ensure(k)} onMore={() => void page.more(k)} />)}
            {orphanLines.length > 0 && <Fold title={t('其他')} preview={orphanLines.slice(0, 2).map((e) => e.text).join(t('；'))}>
              {orphanLines.map((e) => <EntryRow key={e.line} text={e.text} onDelete={() => delMem(e)} />)}
            </Fold>}
          </div>
        ) : !list.length ? <p className="t-body mem-muted">{t('还没有长期记忆')}</p> : (
          <div className="list-rows sq set-group">{list.map((e, i) => <EntryRow key={e.line} text={e.text} tag={e.section && e.section !== list[i - 1]?.section ? e.section : undefined} onDelete={() => delMem(e)} />)}</div>
        )}
        <div className="mem-grid mem-side">
          <ClaimChanges rows={page.data?.changes ?? []} known={known} onLocate={(id) => locate([id])} />
        </div>
        <RetractedSection rows={page.data?.retracted ?? []} act={claimAct} />
        {peopleOn && <PeopleSection />}
        <h2 className="t-section">{t('性格与身份')}</h2>
        <div className="list-rows sq set-group">
          {(['soul', 'identity', 'agents', 'tools'] as const).map((k) => (
            <button key={k} className="set-row" onClick={() => go('memory', { f: k })}>
              <span className="grow t-body">{FILE_TITLE[k]}</span><span className="set-chev"><Icon name="chev" /></span>
            </button>
          ))}
        </div>
        {companionOn && <RecentChanges />}
        <BlockedTopics />
      </>}
      {forget.dialog}
      {claimAct.dialog}
    </div>
  )
}

// ---- 不再记的话题（T-097，原型 R2 72-memory，C28–C33）：在聊天里说「忘掉……」后屏蔽的话题，一行「话题 · 哪天说的」+「解除」；
// 解除后 10 分钟内提示条上能撤销（memory.topics.undo）；这里只能解除，不能新增
function BlockedTopics() {
  const c = useCore()
  const q = useQuery<{ topics?: BlockedTopic[] }>('memory.topics.blocked', {}, PAGE_UPDATED)
  const [busy, setBusy] = useState<string | null>(null)
  const rows = q.data?.topics ?? []
  const undo = (label: string) => c.request<{ topics: BlockedTopic[] }>('memory.topics.undo', { label })
    .then((r) => q.setData({ ...q.data, topics: r.topics }))
    .catch(() => toast(t('没能撤掉，请再试一次'), { tone: 'bad' }))
  const unblock = async (label: string) => {
    setBusy(label)
    try {
      const r = await c.request<{ topics: BlockedTopic[] }>('memory.topics.unblock', { label })
      q.setData({ ...q.data, topics: r.topics })
      toast(unblockedToast(label), { tone: 'ok', action: { label: t('撤销'), run: () => { void undo(label) } } })
    } catch { toast(t('没能解除，请再试一次'), { tone: 'bad' }); q.refetch() } finally { setBusy(null) }
  }
  if (q.data && !rows.length) return null
  return (
    <section aria-label={t('不再记的话题')}>
      <h2 className="t-section">{t('不再记的话题')}</h2>
      {rows.length > 0 && <p className="t-caption mem-muted">{t('解除后会重新记录，已忘掉的内容不会恢复。')}</p>}
      {!q.data && q.error ? <div className="list-rows sq set-group"><div className="mem-row"><span className="grow t-body mem-muted">{t('没加载出来')}</span>
        <button className="link-btn t-body" onClick={() => q.refetch()}>{t('重试')}</button></div></div>
        : !q.data && q.loading ? <Skel />
        : <div className="list-rows sq set-group">{rows.map((x) => (
          <div key={x.label} className="mem-row">
            <span className="grow t-body mem-text">{topicLine(x)}</span>
            <button className="link-btn t-body" disabled={!!busy} onClick={() => unblock(x.label)}>{busy === x.label ? t('正在解除…') : t('解除')}</button>
          </div>))}</div>}
    </section>
  )
}

// ---- 最近的变化（companion/design.md §1.6，Figma persona-undo/*）：照 iOS 设置历史记录行，一行人话 + 日期 · 原话，右侧「撤销」，先确认再 persona.changes.revert
type PChange = { change_id: string; summary: string; day: string; evidence: { count: number; quotes: string[] }; reverted: boolean }
const PC_SHOW = 4
const ymd = (d: string) => { const [y, m, dd] = d.split('-').map(Number); return new Date(y, m - 1, dd).toLocaleDateString(locale, { month: 'short', day: 'numeric' }) }
function RecentChanges() {
  const c = useCore()
  const q = useQuery<{ changes: PChange[] }>('persona.changes.list', { limit: 30 }, ['persona.changes.updated'])
  const [all, setAll] = useState(false)
  const [ask, setAsk] = useState<PChange | null>(null)
  const [busy, setBusy] = useState(false)
  const list = q.data?.changes ?? []
  if (!list.length) return null
  const run = async () => {
    if (!ask) return
    setBusy(true)
    try { await c.request('persona.changes.revert', { change_id: ask.change_id }); toast(t('已撤销'), { tone: 'ok' }) }
    catch { toast(t('没能撤销，稍后再试'), { tone: 'bad' }) }
    finally { setBusy(false); setAsk(null); q.refetch() }
  }
  const quotes = (x: PChange) => x.evidence.quotes.map((s) => `“${s}”`).join(locale.startsWith('en') ? ', ' : '')
  return <>
    <h2 className="t-section">{t('性格最近的调整')}</h2>
      <div className="list-rows sq set-group">
        {(all ? list : list.slice(0, PC_SHOW)).map((x) => (
          <div key={x.change_id} className={`mem-row pc-row ${x.reverted ? 'done' : ''}`}>
            <div className="grow mem-text">
              <div className="t-body pc-sum">{x.summary}</div>
              <div className="t-caption pc-sub">{[ymd(x.day), x.evidence.quotes.length ? t('因为你说过{0}', quotes(x)) : ''].filter(Boolean).join(' · ')}</div>
            </div>
            {x.reverted ? <span className="t-body pc-done">{t('已撤销')}</span>
              : <button className="link-btn t-body pc-undo" onClick={() => setAsk(x)}>{t('撤销')}</button>}
          </div>
        ))}
        {list.length > PC_SHOW && <button className="set-row link-btn t-body" aria-expanded={all} onClick={() => setAll(!all)}>{all ? t('收起@@memory') : t('显示更多')}</button>}
      </div>
    {ask && (
      <Dialog title={t('撤销这个变化？')} onClose={() => !busy && setAsk(null)}>
        <p className="t-body" style={{ margin: '0 0 8px' }}>“{ask.summary}”</p>
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          <button className="btn" onClick={() => setAsk(null)} disabled={busy}>{t('取消')}</button>
          <button className="btn primary" onClick={run} disabled={busy}>{t('撤销')}</button>
        </div>
      </Dialog>
    )}
  </>
}

/** 「记忆最近的变化」（portrait §D.4）：条目升级、降级、过期、被取代、合并…一张卡里一行一条——那句话，下面小字写动作、日期和原因（最多两行）；默认只显示前 3 条；那一条还在时点了定位过去。
 *  和页面最下面人设的「最近的变化」不是一回事：这里说的是上面这些记忆条目 */
const CC_SHOW = 3
function ClaimChanges({ rows, known, onLocate }: { rows: Change[]; known: Set<string>; onLocate: (claim_id: string) => void }) {
  const [all, setAll] = useState(false)
  const list = rows.flatMap((x) => { const r = changeRow(x); return r ? [{ ...x, ...r }] : [] })
  if (!list.length) return null
  return (
    <section className="card sq unit fcard" aria-label={t('记忆最近的变化')}>
      <h3 className="fcard-title">{t('记忆最近的变化')}</h3>
      <div className="mcard-rows">
        {(all ? list : list.slice(0, CC_SHOW)).map((x, i) => {
          const body = <><span className="mcard-row-t">{x.title}</span><span className="mcard-row-s wrap">{[x.action, day(x.at), x.reason].filter(Boolean).join(' · ')}</span></>
          const id = x.claim_id
          return id && known.has(id)
            ? <button key={i} className="mcard-row" title={t('定位到这条记忆')} onClick={() => onLocate(id)}>{body}</button>
            : <div key={i} className="mcard-row">{body}</div>
        })}
      </div>
      {list.length > CC_SHOW && <footer><button className="link-btn" aria-expanded={all} onClick={() => setAll(!all)}>{all ? t('收起@@memory') : t('显示更多')}</button></footer>}
    </section>
  )
}

// 首屏与画像共用节标题和网格，卡片按一行标题、三行摘要和一行操作占位。
function PortraitSection({ loading, updatedAt, children }: { loading?: boolean; updatedAt?: number | null; children?: ReactNode }) {
  return (
    <section className={loading ? 'mem-portrait-skel' : undefined} aria-hidden={loading} aria-label={loading ? undefined : t('我了解的你')}>
      <div className="mem-sec-head">
        <h2 className="t-section">{loading ? <i className="skel" /> : t('我了解的你')}</h2>
        {loading ? <span className="t-caption"><i className="skel" /></span>
          : updatedAt && <span className="t-caption">{t('更新于 {0}', stamp(updatedAt))}</span>}
      </div>
      <div className="mem-grid">{loading ? Array.from({ length: 4 }, (_, i) => (
        <article key={i} className="card sq unit fcard">
          <h3 className="fcard-title"><i className="skel" /></h3>
          <p className="fcard-sum"><i className="skel" /><i className="skel" /><i className="skel" /></p>
          <footer>
            <span className="link-btn"><i className="skel" /></span>
            <span className="link-btn"><i className="skel" /></span>
          </footer>
        </article>
      )) : children}</div>
    </section>
  )
}

/** 「我了解的你」（companion #12）：夜间由 USER.md + MEMORY.md 写的第二人称画像，不含边界和敏感内容。
 *  Core 按主题分好（themes）时一个主题一张卡：主题名 + 那几句话（超过三行收起）；依据的条目还在页面上的卡给「查看依据」，点了高亮那几条并滚过去，再点一下取消。
 *  只有按句或整段（旧 Core）时合成一张通栏的卡 */
function Portrait({ p, known, picked, onPick }: { p?: MemPage['portrait']; known: Set<string>; picked: number | null; onPick: (i: number, ids: string[]) => void }) {
  const cards = useMemo(() => portraitCards(p, known), [p, known])
  if (!cards.length) return null  // 还没写过：不占位，「关于你」卡在下面
  return (
    <PortraitSection updatedAt={p?.updated_at}>
      {cards.map((c, i) => <PortraitCardView key={c.key} c={c} on={picked === i} onPick={() => onPick(i, c.claims)} />)}
    </PortraitSection>
  )
}
function PortraitCardView({ c, on, onPick }: { c: PortraitCard; on: boolean; onPick: () => void }) {
  const ref = useRef<HTMLElement>(null)
  const [open, setOpen] = useState(false)
  const [long, setLong] = useState(false)
  useLayoutEffect(() => {
    const el = ref.current?.querySelector('.fcard-sum')
    if (!el || open) return
    const measure = () => setLong(el.scrollHeight > el.clientHeight + 1)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [c.text, open])
  // 卡片外壳用动态页的 FeedCard；这一页的卡没有类目那一行，话最多三行、能展开（样式见 .mem-home .fcard）
  return (
    <FeedCard cardRef={ref} id={`mp-${c.key}`} title={c.label} summary={c.text} className={open ? 'open' : ''}
      footer={(c.claims.length > 0 || long || open) && <>
        {c.claims.length > 0 && <button className={`link-btn ${on ? 'on' : ''}`} aria-pressed={on} onClick={onPick}>{t('查看依据')}</button>}
        {(long || open) && <button className="link-btn" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? t('收起@@memory') : t('展开')}</button>}
      </>} />
  )
}

type ClaimAct = ReturnType<typeof useClaimAct>
/** 条目的 确认 / 修改 / 别再提 / 不用记着了 / 删除 / 看原图：修改走对话框、确认和别再提直接做、删除走 useForget 的确认框、看原图用聊天里同一个全屏看图 */
function useClaimAct(forget: ReturnType<typeof useForget>, after: () => void) {
  const c = useCore()
  const [edit, setEdit] = useState<Claim | null>(null)
  const [draft, setDraft] = useState('')
  const [naming, setNaming] = useState<Claim | null>(null)  // 正在给边界起短标签
  const [label, setLabel] = useState('')
  const [view, setView] = useState<string[] | null>(null)  // 正在看的原图（观察 id）；地址带登录凭证由 ImageViewer 里的 httpUrl 加
  const [busy, setBusy] = useState(false)
  const call = async (method: string, params: Record<string, unknown>, ok?: string) => {
    setBusy(true)
    try { await c.request(method, params); if (ok) toast(ok, { tone: 'ok' }); return true }
    catch (e) { toast((e as CoreError).code === 'secret_rejected' ? t('这里不存密码、验证码、证件号、卡号这类内容') : t('没能保存，稍后再试'), { tone: 'bad' }); return false }
    finally { setBusy(false); after() }
  }
  const saveLabel = async () => { if (naming && await call('memory.claims.label', { claim_id: naming.claim_id, label: label.trim() })) setNaming(null) }
  const save = async () => { if (!edit) return; if (draft.trim() === edit.text || await call('memory.claims.update', { claim_id: edit.claim_id, text: draft.trim() })) setEdit(null) }
  const dialog = <>
    {edit && (
      <Dialog title={t('修改这条记忆')} onClose={() => !busy && setEdit(null)}>
        <textarea className="textarea mem-edit t-body" value={draft} maxLength={500} autoFocus aria-label={t('修改这条记忆')} onChange={(e) => setDraft(e.target.value)} />
        {edit.quote && <blockquote className="t-caption mem-quote">“{edit.quote}”</blockquote>}
        {edit.at && <div className="t-caption">{day(edit.at)}</div>}
        <div className="row" style={{ justifyContent: 'flex-end', marginTop: 16 }}>
          <button className="btn" onClick={() => setEdit(null)} disabled={busy}>{t('取消')}</button>
          <button className="btn primary" disabled={busy || !draft.trim()} onClick={save}>{t('保存')}</button>
        </div>
      </Dialog>
    )}
    {naming && (
      <Dialog title={t('给这条起个名字')} onClose={() => !busy && setNaming(null)}>
        <p className="t-body" style={{ margin: '0 0 12px' }}>{t('记忆页上只显示这个名字，不显示具体内容。写几个只有你看得懂的字就行，留空就显示通用的一句。')}</p>
        <input className="input t-body" value={label} maxLength={20} autoFocus aria-label={t('给这条起个名字')} onChange={(e) => setLabel(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229 && !busy) saveLabel() }} />
        <div className="row" style={{ justifyContent: 'flex-end', marginTop: 16 }}>
          <button className="btn" onClick={() => setNaming(null)} disabled={busy}>{t('取消')}</button>
          <button className="btn primary" disabled={busy} onClick={saveLabel}>{t('保存')}</button>
        </div>
      </Dialog>
    )}
    {view && <ImageViewer images={view.map((id) => ({ url: '/v1/ingest/image/' + encodeURIComponent(id), alt: t('原图') }))} onClose={() => setView(null)} />}
  </>
  return {
    dialog,
    busy,
    edit: (it: Claim) => { setEdit(it); setDraft(it.text) },
    // 确认一条推断：之后算你确认过的，不再是推测（portrait §D.2）
    confirm: (it: Claim) => call('memory.claims.confirm', { claim_id: it.claim_id }, t('好的，记住了')),
    view: setView,
    mute: (it: Claim) => call('memory.claims.mute', { claim_id: it.claim_id }, t('好的，我还记得，只是以后不主动提起')),
    // 不用记着了：这件事了结了（存法同撤回、不进「不再记」；可在「已撤回」里恢复）
    close: (it: Claim) => call('memory.claims.close', { claim_id: it.claim_id }, t('好的，不记着了。想找回来，在「已撤回」里恢复')),
    name: (it: Claim) => { setNaming(it); setLabel(it.label || '') },
    del: (it: Claim) => forget.ask({ claim_id: it.claim_id }),
    // 撤回同一来源（MC1）：这条和同一轮里派生出来的记忆一起撤下（他自己的原话除外），可在「已撤回」里恢复
    retract: (it: Claim) => call('memory.retract', { claim_id: it.claim_id, scope: 'source' }, t('已撤回，可以在「已撤回」里恢复')),
    restore: (it: Retracted) => call('memory.restore', { claim_id: it.claim_id }, t('已恢复')),
  }
}

/** 出处一行（MC1；FAMILIAR-主动性设计 §6 画像条目旁显示来源）：你说的 / mili 用工具确认过 / 来自外部资料 / mili 答应的 / 我推测的，还没证实 */
export function sourceLabel(s?: Source): string {
  switch (s?.kind) {
    case 'user': return t('你说的')
    case 'tool': return t('mili 用工具确认过')
    case 'external': return s.from ? t('来自{0}@@source', s.from) : t('来自外部资料')
    case 'self': return t('mili 答应的')
    case 'model': return t('我推测的，还没证实')
    default: return ''
  }
}

/** 长期记忆的一节：长期记忆整张卡里的一行，默认收起，只显示节名和前两行的句子，点开才在下面列出条目；同一来源的多条收成一组（GroupRow），再点开才看到每一条。
 *  点「查看依据」、「记忆最近的变化」里的一行要高亮的条目在这一节里时直接展开（同一次渲染里展开，滚动才找得到那一行） */
function ClaimSection({ k, sec, total, act, hl, onOpen, onMore }: { k: SecKey; sec?: MemPage['sections'][number]; total: number; act: ClaimAct; hl: string[]; onOpen: () => void; onMore: () => void }) {
  const items = sec?.items ?? []
  const rows = useMemo(() => sectionRows(items, sec?.groups), [sec]) // eslint-disable-line react-hooks/exhaustive-deps
  const rest = total - items.length
  return (
    <Fold title={SEC_TITLE[k]} preview={sectionPreview(rows)} force={items.some((it) => hl.includes(it.claim_id)) ? hl : undefined} onOpen={onOpen}>
      {rows.map((r) => r.kind === 'item'
        ? <ClaimRow key={r.item.claim_id} it={r.item} sec={k} act={act} hl={hl.includes(r.item.claim_id) ? hl : undefined} />
        : <GroupRow key={r.group.key} g={r.group} items={r.items} sec={k} act={act} hl={hl} />)}
      {sec?.next && rest > 0 && <button className="set-row pp-more" onClick={onMore}>
        <span className="grow t-body">{t('更多（还有 {0} 条）', rest)}</span>
        <span className="set-chev pp-more-chev"><Icon name="chev" /></span>
      </button>}
    </Fold>
  )
}

/** 用户可手动收起自动展开的依据。下一次定位即便仍在同一节，也要重新展开。 */
function useDisclosure(selection?: string[]) {
  const [open, setOpen] = useState(false)
  const [collapsed, setCollapsed] = useState<string[]>()
  const shown = open || (!!selection && selection !== collapsed)
  const toggle = () => { setCollapsed(shown ? selection : undefined); setOpen(!shown) }
  return { shown, toggle }
}

/** 收起的一节：整行是开关，写节名，收起时下面一行小字是前两行的句子；force 时直接展开。行和展开后的条目都直接放在外面那张卡里 */
function Fold({ title, preview, force, onOpen, children }: { title: string; preview: string; force?: string[]; onOpen?: () => void; children: ReactNode }) {
  const { shown, toggle } = useDisclosure(force)
  return <>
    <button className="set-row mem-sec-row" aria-expanded={shown} onClick={() => { if (!shown) onOpen?.(); toggle() }}>
      <span className="grow mem-text">
        <span className="mem-sec-name">{title}</span>
        {!shown && preview && <span className="t-caption mem-sec-preview">{preview}</span>}
      </span>
      <span className={`set-chev mem-chev ${shown ? 'open' : ''}`}><Icon name="chev" /></span>
    </button>
    {shown && children}
  </>
}

/** 同一来源的多条（屏幕记录一天好几条这类）：一行写最新那句 +「来自 X · N 条」，点开才列出每一条 */
function GroupRow({ g, items, sec, act, hl }: { g: ClaimGroup; items: Claim[]; sec: SecKey; act: ClaimAct; hl: string[] }) {
  const { shown, toggle } = useDisclosure(items.some((it) => hl.includes(it.claim_id)) ? hl : undefined)
  return <>
    <button className="mem-row mem-group" aria-expanded={shown} onClick={toggle}>
      <span className="grow mem-text">
        {!shown && <span className="t-body mem-line">{g.latest}</span>}
        <span className="t-caption mem-line">{[g.from ? t('来自{0}@@source', g.from) : '', t('{0} 条@@memgroup', num(g.count)), day(g.at)].filter(Boolean).join(' · ')}</span>
      </span>
      <span className={`set-chev mem-chev ${shown ? 'open' : ''}`}><Icon name="chev" /></span>
    </button>
    {shown && items.map((it) => <ClaimRow key={it.claim_id} it={it} sec={sec} act={act} hl={hl.includes(it.claim_id) ? hl : undefined} nested />)}
  </>
}

function ClaimRow({ it, sec, act, hl, nested }: { it: Claim; sec: SecKey; act: ClaimAct; hl?: string[]; nested?: boolean }) {
  // 默认只显示那一句；原话、出处、日期、推断和「看原图」点开才出现（高亮的那条直接展开）
  const { shown, toggle } = useDisclosure(hl)
  // 来自截图 / 照片的条目：出处写「来自截图 · 日期」（日期是那张图的），后面给「看原图」；原图过了保留期就说明不在了
  const img = imageOrigin(it.source?.images, day)
  // 推断下面已有「推断」标记，出处不再重复「我推测的」
  const src = it.hypothesis && it.source?.kind === 'model' ? (it.source.from ? t('来自{0}@@source', it.source.from) : '') : sourceLabel(it.source)
  const line = [img ? img.label : src, img ? '' : day(it.at), it.valid_until ? t('到 {0}', day(it.valid_until)) : ''].filter(Boolean).join(' · ')
  const ev = it.hypothesis ? evidenceLabel(it.evidence) : ''
  const text = it.display || it.text
  const detail = it.detail && it.detail !== text ? it.detail : ''
  const quote = it.quote && it.quote !== text && it.quote !== detail ? it.quote : ''
  const expandable = !!(line || detail || quote || it.hypothesis)
  const content = <span>{text}{it.unverified && it.source?.kind !== 'model' && <> <span className="chip warn mem-unverified">{t('未证实')}</span></>}{it.pending && <> <span className="chip mem-pending">{t('待印证')}</span></>}</span>
  return (
    <div className={`mem-row ${hl ? 'mem-hl' : ''} ${nested ? 'mem-nested' : ''}`} data-claim={it.claim_id}>
      <div className="grow mem-text">
        {expandable ? <button className="t-body mem-claim" aria-expanded={shown} onClick={toggle}>
          {content}
          <span className={`set-chev mem-chev ${shown ? 'open' : ''}`}><Icon name="chev" size={16} /></span>
        </button> : <div tabIndex={-1} className="t-body mem-claim">{content}</div>}
        {shown && detail && <div className="t-body mem-detail">{detail}</div>}
        {shown && quote && <blockquote className="t-caption mem-quote">“{quote}”</blockquote>}
        {shown && line && <div className="t-caption">{line}{img && <> · {img.open.length
          ? <button className="link-btn mem-inline" onClick={() => act.view(img.open)}>{t('看原图')}</button>
          : t('原图已经不在了')}</>}</div>}
        {shown && it.hypothesis && <div className="mem-guess">
          <span className="chip">{t('推断')}</span>
          {ev && <span className="t-caption">{ev}</span>}
          <button className="link-btn t-body" disabled={act.busy} onClick={() => act.confirm(it)}>{t('确认')}</button>
        </div>}
      </div>
      {/* fixed：行在 set-group 卡片（overflow:hidden）里，菜单挂 body 才不会被卡片底边裁掉（同权限页 B5） */}
      <Menu fixed label={t('更多')} items={[
        sec === 'boundary' && it.detail !== undefined && { label: it.label ? t('改名字') : t('起个名字'), hint: t('记忆页上只显示名字'), onSelect: () => act.name(it) },
        { label: t('修改'), onSelect: () => act.edit(it) },
        sec !== 'boundary' && { label: t('别再提'), hint: t('我还记得，只是不主动提起'), onSelect: () => act.mute(it) },
        sec !== 'boundary' && { label: t('不用记着了'), hint: t('这件事了结了。以后再说起，我照常会记'), onSelect: () => act.close(it) },
        it.source?.kind !== 'user' && { label: t('撤回同一来源的记忆'), onSelect: () => act.retract(it) },
        { label: t('删除'), hint: t('彻底忘掉，以后也不再记回来'), danger: true, onSelect: () => act.del(it) },
      ]} />
    </div>
  )
}

/** 已撤回（MC1）：被判编造那一轮连带撤下的、手动撤回的、说了不用记着的；30 天内可恢复 */
function RetractedSection({ rows, act }: { rows: Retracted[]; act: ClaimAct }) {
  if (!rows.length) return null
  return <section aria-label={t('已撤回')}>
    <div className="list-rows sq set-group">
      <Fold title={t('已撤回')} preview={rows.slice(0, 2).map((r) => r.display).join(t('；'))}>
        {rows.map((r) => (
          <div key={r.claim_id} className="mem-row done">
            <div className="grow mem-text"><div className="t-body mem-muted">{r.display}</div>{r.at && <div className="t-caption">{r.reason === 'closed' ? t('{0} 起不再记着', day(r.at)) : t('撤回于 {0}', day(r.at))}</div>}</div>
            <button className="link-btn t-body" onClick={() => act.restore(r)}>{t('恢复')}</button>
          </div>))}
      </Fold>
    </div>
  </section>
}

/** 「关于你」画像卡：先显示他自己写的（USER.md），再显示我每天整理的一段（标「更新于」，可清除 / 关闭自动更新）；两样都没有给空态 */
function Profile({ q, known }: { q: ReturnType<typeof useQuery<MemList>>; known: number }) {
  const c = useCore()
  const body = q.data?.profile.text ?? ''
  const about = q.data?.about
  const ref = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  const [long, setLong] = useState(false)
  const [ask, setAsk] = useState(false)
  const [busy, setBusy] = useState(false)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el || open) return
    const measure = () => setLong(el.scrollHeight > el.clientHeight + 2)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [body, about?.text, open])
  const act = async (method: string, params: Record<string, unknown>, ok: string) => {
    setBusy(true)
    try { await c.request(method, params); toast(ok, { tone: 'ok' }); q.refetch() }
    catch { toast(t('没能保存，稍后再试'), { tone: 'bad' }) }
    finally { setBusy(false); setAsk(false) }
  }
  const ai = about?.text ?? ''
  const showAiActions = !!ai && (!long || open)
  return (
    <section className="card sq unit fcard mem-about" aria-label={t('关于你')}>
      <div className="mem-card-head"><h3 className="fcard-title grow">{t('关于你')}</h3>
        <button className="link-btn t-body" onClick={() => go('memory', { f: 'user' })}>{t('编辑')}</button></div>
      {!body && !ai ? <>
          <p className="fcard-sum">{about && !about.auto ? t('已暂停自动整理') : profileEmpty(known, t)}</p>
          {about && !about.auto && <footer><button className="link-btn" disabled={busy} onClick={() => act('memory.about.set', { auto: true }, t('已打开'))}>{t('重新打开自动整理')}</button></footer>}
        </>
        : <>
          <div ref={ref} className={`md mem-profile ${open ? 'open' : ''} ${long && !open ? 'fade' : ''}`}>
            {body && <div dangerouslySetInnerHTML={{ __html: md(body) }} />}
            {ai && <p className="mem-ai" data-testid="about-ai">{ai}</p>}
          </div>
          {showAiActions && <p className="t-caption mem-sub mem-ai-meta">{t('AI 生成')}{about?.updated_at ? ` · ${t('更新于 {0}', stamp(about.updated_at))}` : ''}</p>}
          {(long || showAiActions) && <footer>
            {long && <button className="link-btn" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? t('收起@@memory') : t('展开')}</button>}
            {showAiActions && <button className="link-btn" disabled={busy} onClick={() => setAsk(true)}>{t('清除 AI 摘要')}</button>}
          </footer>}
        </>}
      {ask && <Dialog title={t('清除我整理的这段？')} onClose={() => setAsk(false)}
        actions={<><button className="btn" onClick={() => setAsk(false)}>{t('取消')}</button>
          <button className="btn danger" disabled={busy} onClick={() => act('memory.about.clear', {}, t('已清除，不再自动整理'))}>{t('清除')}</button></>}>
        <p className="t-body">{t('只清除我写的这一段，你自己写的不动。清除后我不会再自动补回来，之后可以随时重新打开。')}</p>
      </Dialog>}
    </section>
  )
}

/** 「你记得我什么？」：切到主要聊天直接发出；正在回复就放进输入框 */
function AskButton() {
  const store = useChat()
  const conn = useConn()
  const ask = () => {
    const offline = conn.state !== 'connected' && conn.state !== 'local'
    if (offline || store.busy(MAIN) !== 'idle') {  // 断线或正在回复：放进主聊天输入框，不发
      sessionStorage.setItem('pam.draft.' + MAIN, ASK)
      go('chat')
      setTimeout(() => window.dispatchEvent(new Event('pam:focus-composer')), 80)
      toast(offline ? t('连接断了，恢复后再发') : t('我还在回复，等会儿再发'))
      return
    }
    go('chat')
    store.send(MAIN, ASK).catch(() => {})  // 发送失败时消息留在聊天里，带出错标记和重试（chat.ts send）
  }
  return <button className="btn mem-ask" onClick={ask}>{ASK}</button>
}

// ---- 身份页（memory-ui E22，Muse IDENTITY 字段 + Edit，M1）：identity.get 逐字段只读，「编辑」进同一个全文编辑页（#/memory?f=identity&edit=1），保存或返回回到本页
const ID_FIELDS: { key: keyof Identity; label: string }[] = [
  { key: 'name', label: t('名字') }, { key: 'creature', label: t('形态') }, { key: 'vibe', label: t('气质') },
  { key: 'emoji', label: t('签名 emoji') }, { key: 'tagline', label: t('一句话') }, { key: 'description', label: t('描述') },
  { key: 'avatar', label: t('头像') },
]
/** 头像值：https 图片显示成图（同设置账号卡），emoji 原样，空 =「默认形象」（IDENTITY 模板：留空用默认形象），其他值只写「已设置」，网址不露 */
function AvatarValue({ v }: { v: string }) {
  const [bad, setBad] = useState(false)
  if (!v) return <span className="row"><Avatar size="md" /><span className="t-body mem-sub">{t('默认形象')}</span></span>
  if (/^https:\/\//.test(v) && !bad) return <span className="set-avatar" aria-label={t('头像')}><img src={v} alt="" referrerPolicy="no-referrer" onError={() => setBad(true)} /></span>
  if (v && /\p{Extended_Pictographic}/u.test(v) && [...v].length <= 4) return <span className="t-body mem-sub">{v}</span>
  return <span className="t-body mem-sub">{t('已设置')}</span>
}
function IdentityPage() {
  const q = useQuery<Identity>('identity.get', {}, ['identity.updated'])
  return (
    <div className="page-inner settings cn mem">
      <Head title={FILE_TITLE.identity} back={home}
        right={<button className="link-btn t-body mem-save" onClick={() => go('memory', { f: 'identity', edit: '1' })}>{t('编辑')}</button>} />
      {!q.data && q.error ? <LoadFailed retry={q.refetch} /> : !q.data ? <Skel /> : (
        <div className="list-rows sq set-group">
          {ID_FIELDS.map(({ key, label }) => {
            const v = (q.data![key] as string | null | undefined)?.trim()
            return (
              <div key={key} className="set-row mem-row">
                <span className="grow"><span className="t-caption mem-sub">{label}</span>{key === 'avatar' ? <AvatarValue v={v ?? ''} /> : <span className={`t-body mem-sub${v ? '' : ' dev-muted'}`}>{v || t('还没定')}</span>}</span>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

// ---- 全文编辑页（USER / MEMORY / SOUL / IDENTITY 共用）：第一行 # 标题不进输入框，保存时补回；
// 带 base_hash 保存，冲突时让用户选；有未保存修改时返回要确认，草稿存 sessionStorage（切到别的页再回来还在）；断线只读。
const PLACEHOLDER: Record<FileKey, string> = {
  user: t('比如：怎么称呼你、你在哪个时区、你在意的事'),
  memory: t('每行写一件值得记住的事'),
  soul: '', identity: '', agents: '', tools: '',
}
const isTemplateNote = (s: string) => /^[（(][^）)]*[）)]$/.test(s.trim())  // 编辑页：整段只剩括号说明就当没写
// 不进输入框的开头：--- frontmatter ---（性格旋钮数字）、第一行 # 标题、紧跟的 <!-- 说明 -->（写给助理的，含文件名），保存时原样补回（P-FILE-5）
export function splitEditor(file: FileKey, text: string): { head: string; body: string } {
  const m = text.match(/^(\s*---\n[\s\S]*?\n---[ \t]*\n)?(\s*#\s[^\n]*\n?)?((?:\s*<!--[\s\S]*?-->)*)([\s\S]*)$/)!
  const raw = (m[1] || '') + (m[2] || '') + (m[3] || '')
  if (file === 'user') {
    const gap = m[4].match(/^(?:\r?\n)*/)![0]
    return { head: raw + gap, body: m[4].slice(gap.length) }
  }
  const head = raw ? raw.replace(/\s*$/, '\n') : '', body = m[4].replace(/^\n+/, '')
  return { head, body: isTemplateNote(body) ? '' : body }
}
export function editorContent(file: FileKey, parts: { head: string; body: string }, value: string): string {
  if (file === 'user') {
    // textarea 输入统一为 LF。按原文逐行还原换行符，保留 Markdown 行末空格。
    const endings = parts.body.match(/\r?\n/g) ?? []
    let line = 0
    const body = value.replace(/\r?\n/g, () => endings[line++] ?? endings[0] ?? '\n')
    const gap = parts.head && !parts.head.endsWith('\n') && body ? '\n' : ''
    return parts.head + gap + body
  }
  const body = value.replace(/\s+$/, '')
  return (parts.head ? parts.head + (body ? '\n' + body : '') : body) + '\n'
}
function Editor({ file, exit }: { file: FileKey; exit: () => void }) {
  const c = useCore()
  const conn = useConn()
  const online = conn.state === 'connected' || conn.state === 'local'
  const name = FILE_NAME[file]
  const dk = 'pam.memory.draft.' + file
  const [snap, setSnap] = useState<Snap | null>(null)
  const [base, setBase] = useState<Snap | null>(null) // 开始编辑时的版本
  const [failed, setFailed] = useState(false)
  const [draft, setDraftRaw] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [ask, setAsk] = useState<'leave' | 'conflict' | null>(null)
  const load = () => {
    setFailed(false)
    return c.request<Snap>('memory.files.get', { name }).then((d) => { setSnap(d); return d }).catch(() => { setFailed(true); return null })
  }
  useEffect(() => { void load() }, [c, name])
  // 首次成功可能来自重试或更新事件。已有编辑基线时，后台刷新只更新 snap。
  useEffect(() => {
    if (!snap || base) return
    try {
      const saved = JSON.parse(sessionStorage.getItem(dk) || 'null') as { hash: string; text: string } | null
      if (saved) { setDraftRaw(saved.text); setBase({ ...snap, hash: saved.hash }); return }
    } catch { /* 坏草稿丢掉 */ }
    setBase(snap)
  }, [snap, base, dk])
  useEvents(UPDATED, (e) => { if ((e.payload as { name?: string })?.name === name) load() })
  const parts = splitEditor(file, (base ?? snap)?.content ?? '')
  const initial = parts.body
  const value = draft ?? initial
  const dirty = value !== initial
  const setDraft = (v: string) => { setDraftRaw(v); if (base) sessionStorage.setItem(dk, JSON.stringify({ hash: base.hash, text: v })) }
  const clear = () => { setDraftRaw(null); sessionStorage.removeItem(dk) }
  const changed = !!(snap && base && snap.hash !== base.hash) // 编辑期间别处改过
  const takeLatest = () => { clear(); setBase(snap); setAsk(null) }
  useEffect(() => { if (changed && !dirty) takeLatest() }, [changed, dirty])
  useEffect(() => {
    if (!dirty) return
    const f = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = '' }
    window.addEventListener('beforeunload', f); return () => window.removeEventListener('beforeunload', f)
  }, [dirty])
  // 应用内导航先由路由守卫拦下，确认放弃后再执行原操作，包括浏览器前进和后退。
  const target = useRef<(() => void) | null>(null)  // null = 回记忆页
  const leaving = useRef(false)
  useEffect(() => {
    if (!dirty) return
    return router.registerLeaveGuard((retry) => {
      if (leaving.current) return true
      target.current = retry; setAsk('leave'); return false
    })
  }, [dirty])
  const leaveNow = () => {
    leaving.current = true
    const proceed = target.current ?? exit
    target.current = null
    proceed()
  }
  const back = () => { target.current = null; if (dirty) setAsk('leave'); else { clear(); exit() } }  // 没改动（含改了又改回）的草稿一并清掉，身份页才不会再跳回编辑
  const editor = useRef<HTMLDivElement>(null)
  useEscapeConsumer(!ask, () => {
    if (!editor.current?.contains(document.activeElement)) return false
    back(); return true
  })
  const save = async (force = false) => {
    if (!base || busy || !online) return
    setBusy(true)
    try {
      const content = editorContent(file, parts, value)
      await c.request('memory.files.put', { name, content, ...(force ? {} : { base_hash: base.hash }) })
      leaving.current = true; clear(); toast(t('已保存'), { tone: 'ok' }); exit()
    } catch (e) {
      if ((e as CoreError).code === 'conflict') { await load(); setAsk('conflict') } else toast(t('没能保存，稍后再试'), { tone: 'bad' })
    } finally { setBusy(false) }
  }
  const careful = file === 'soul' || file === 'identity'
  return (
    <div className="page-inner settings cn mem mem-edit" ref={editor}>
      <Head title={FILE_TITLE[file]} back={back}
        right={<button className="link-btn t-body mem-save" disabled={!dirty || busy || !online} onClick={() => save()}>{t('保存')}</button>} />
      {!online && <p className="t-caption mem-note">{t('连接断了，恢复后才能修改')}</p>}
      {changed && dirty && <div className="mem-note row"><span className="grow t-caption">{t('刚刚被改过了')}</span><button className="link-btn t-caption" onClick={takeLatest}>{t('载入最新')}</button></div>}
      {careful && <p className="t-caption mem-note">{t('谨慎修改：改动从下一条消息起生效，会改变我说话的方式和我是谁。')}</p>}
      {failed && !snap ? <LoadFailed retry={load} /> : !base ? <Skel /> : (
        <textarea className="textarea sq t-body mem-area" value={value} placeholder={PLACEHOLDER[file]} readOnly={!online || busy} aria-label={FILE_TITLE[file]}
          onChange={(e) => setDraft(e.target.value)} autoFocus />
      )}
      {ask === 'leave' && (
        <Dialog title={t('放弃修改？')} onClose={() => setAsk(null)}>
          <p className="t-body" style={{ margin: '0 0 16px' }}>{t('你改的内容还没保存。')}</p>
          <div className="row" style={{ justifyContent: 'flex-end' }}>
            <button className="btn" onClick={() => setAsk(null)}>{t('继续编辑')}</button>
            <button className="btn danger" onClick={() => { clear(); setAsk(null); leaveNow() }}>{t('放弃')}</button>
          </div>
        </Dialog>
      )}
      {ask === 'conflict' && (
        <Dialog title={t('刚刚被改过了')} onClose={() => setAsk(null)}>
          <p className="t-body" style={{ margin: '0 0 16px' }}>{t('你编辑的时候，我也改了这里。用最新的内容，还是用你的修改覆盖？')}</p>
          <div className="row" style={{ justifyContent: 'flex-end' }}>
            <button className="btn" onClick={takeLatest}>{t('用最新的')}</button>
            <button className="btn primary" disabled={busy} onClick={() => { setAsk(null); save(true) }}>{t('用我的覆盖')}</button>
          </div>
        </Dialog>
      )}
    </div>
  )
}
