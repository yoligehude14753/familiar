// 设置 › 备份与重置、报告问题（F55 / D8）。照 Muse（settings-re/muse-android.md §9 §10、muse-desktop.md §13 §16）：
// 备份与重置 = 下载你的数据（点了就开始，不再确认：data.export → GET /v1/exports/{id}，进度和结果写在这一行里）、从下载的数据恢复（选 zip → 续传会话上传 → 确认 → data.import）、重置（输入助理名字确认 → data.reset）。
// 自动备份 = 恢复 / 重置前留在主机上的备份：data.backups.list → GET /v1/exports/{bak_id} 下载、data.backups.restore 用这份恢复、data.backups.delete 删除。
// 恢复完先列出哪些会接着自动跑、哪些先暂停（RestoredDialog），点「好」再重新载入；换库后失败 Core 已自动回到之前（rolled_back），原话照显示。
// 把记忆导入 Familiar（ImportMemory，照 Muse Import memory：添加记忆 / 导入聊天）= 复制提示词 → 粘贴回答 → data.imports.paste；
// 上传 ChatGPT 导出 zip → data.imports.chatgpt；已导入的批次 data.imports.list，整批撤销 data.imports.delete。
// 报告问题 = 描述 + 附件 + 可选运行记录 → reports.create，默认脱敏留档在这台电脑；
// 主机配了报告上传（reports.config.upload_configured）时，默认勾选「同步上传脱敏日志给 Familiar 团队排查」，
// 一次性交 reports.create({upload:true})，失败给「重试上传」（reports.upload {report_id}）；没配就只有一行实话：已脱敏保存到本机目录。
// 换库待决（data.recovery.status / decide）：上次恢复 / 导入 / 重置没得出结论时，页顶一块恢复面板，写入口关着，
// 要用户在「保留现在的数据」和「用这份备份恢复」里明确选一条（二次确认后才发，选完整页重载）。
import { useEffect, useRef, useState } from 'react'
import { go, useCore, useEvents, useQuery } from '../lib/core'
import { copyNow } from '../lib/clipboard'
import { Icon } from '../components/Icon'
import { Dialog, toast } from '../components/ui'
import { SharedLinks } from '../components/SharedLinks'
import { download, fileKey, fmtSize } from '../components/FileCard'
import { failText, fetchFile, nativeFiles, revealSaved, useFetch } from '../lib/fileFetch'
import { attach, useDrafts } from '../lib/attach'
import { appVersion, deviceVerify, hasDeviceVerify, isIosShell, isMacShell, isWindowsShell } from '../lib/bridge'
import { locale, t } from '../lib/i18n'
import { confirmParam, confirmReady, dataOpError, markDataOp, rawSkippedNote, recoveryActions, recoveryChoiceLabel, recoveryConfirm, recoveryDecideParams, recoveryHeldLine, recoveryWhat, restoreFitNote, salvageNote, shareAsk, storageVersionsLine, verifyMode, verifyParam, type Confirm, type ExportRaw, type ForgetPending, type RestoreFit, type ImportPreview, type RecoveryChoice, type RecoveryStatus, type Restored, type RestoredItem, type Salvage, type StorageVersions } from '../lib/dataOps'
import { Switch } from '../components/ui'

const LONG = 15 * 60_000 // 导出 / 导入 / 重置可能要几分钟

const IMPORT_KEY = 'data-import'
// 「下载你的数据」这一行的状态，留在行里直到下一次导出（对话框关掉后也看得到）
type ExportState = ({ state: 'preparing' } | { state: 'saving'; key: string } | { state: 'saved'; name: string } | { state: 'started'; name: string } | { state: 'failed'; text: string }) & { raw?: ExportRaw; fit?: RestoreFit; size?: number }
const REPORT_KEY = 'report-issue'

export function DataControls() {
  const c = useCore()
  const [ask, setAsk] = useState<'import' | 'reset' | 'privacy' | null>(null)
  const [busy, setBusy] = useState<'export' | 'import' | 'reset' | null>(null)
  const [restored, setRestored] = useState<Restored | null>(null)
  const pick = useRef<HTMLInputElement>(null)
  const drafts = useDrafts(c, IMPORT_KEY)
  const file = drafts[drafts.length - 1]
  // 包里有共享算力的分享、这台还没有时问一句要不要一起搬（DEC-103）；这台已有就留这台的
  const [peek, setPeek] = useState<ImportPreview | null>(null)
  const [moveShares, setMoveShares] = useState(false)
  const verify = useVerify('import')
  const importId = file?.status === 'done' ? file.att?.file_id : undefined
  useEffect(() => {
    setPeek(null); setMoveShares(false)
    if (!importId) return
    let live = true
    c.request<ImportPreview>('data.import.preview', { file_id: importId }).then((r) => { if (live) setPeek(r) }, () => {})
    return () => { live = false }
  }, [c, importId])

  // 上次换库留下的待决残留：有它时写入口关着，页顶先让用户选一条（data.recovery.status，Core 不自动回退）
  const rec = useQuery<RecoveryStatus>('data.recovery.status', {})
  const recPending = !!rec.data?.pending
  const [exp, setExp] = useState<ExportState | null>(null)
  const saving = useFetch(exp?.state === 'saving' ? exp.key : '')
  const doExport = async () => {
    setBusy('export'); setExp({ state: 'preparing' })
    const fail = (text: string) => { setExp({ state: 'failed', text }); toast(text, { tone: 'bad' }) }
    try {
      const r = await c.request<{ url: string; name: string; size: number; raw?: ExportRaw; restore?: RestoreFit }>('data.export', {}, LONG)
      const raw = r.raw, fit = r.restore, size = r.size
      const d = { url: r.url, name: r.name, download_name: r.name }
      if (nativeFiles()) {
        // macOS 壳：原生桥 file.open {mode: save} 下到“下载”，回最终路径（重名会加 (n)）
        const key = fileKey(d)
        setExp({ state: 'saving', key, raw, fit, size })
        const res = await fetchFile(c.httpUrl.bind(c), key, r.url, r.name, 'save', null, () => c.httpAuthHeaders())
        if (res.ok && res.path) {
          const path = res.path
          setExp({ state: 'saved', name: path.split('/').pop() || r.name, raw, fit, size })
          toast(t('已存到“下载”'), { tone: 'ok', action: { label: t('在 Finder 中显示'), run: () => revealSaved(path) } })
        } else fail(failText(res.reason ?? 'other'))
      } else {
        // 浏览器：交给浏览器下载，页面拿不到完成时刻
        download(c, d)
        setExp({ state: 'started', name: r.name, raw, fit, size })
      }
    } catch (e) { fail(dataOpError(e, t('导出失败。出现错误，请重试。'))) }
    setBusy(null)
  }
  const expText = !exp ? null
    : exp.state === 'preparing' ? t('正在准备导出…')
    : exp.state === 'saving' ? t('正在下载 {0}%', saving?.state === 'running' ? saving.percent : 0)
    : exp.state === 'saved' ? t('已存到“下载”文件夹：{0}', exp.name)
    : exp.state === 'started' ? t('已开始下载 {0}，在浏览器的下载列表里查看。', exp.name)
    : exp.text
  const rawNote = exp && exp.state !== 'failed' && exp.state !== 'preparing' ? rawSkippedNote(exp.raw, fmtSize) : null
  const fitNote = exp && exp.state !== 'failed' && exp.state !== 'preparing' ? restoreFitNote(exp.fit, exp.size ?? 0, fmtSize) : null
  const chooseFile = (fl: FileList | null) => {
    if (!fl?.length) return
    attach(c).clear(IMPORT_KEY)
    attach(c).add(IMPORT_KEY, [fl[0]])
    setAsk('import')
  }
  const doImport = async () => {
    if (!file?.att) return
    setBusy('import')
    const vp = await verify.get()
    if (!vp) { setBusy(null); return }
    markDataOp(true)
    try {
      const r = await c.request<{ restored?: Restored }>('data.import', { file_id: file.att.file_id, confirm: true, ...(shareAsk(peek) === 'ask' ? { shares: moveShares ? 'move' : 'leave' } : {}), verify: vp }, LONG)
      attach(c).clear(IMPORT_KEY); setAsk(null)
      setRestored(r.restored ?? { auto: [], paused: [], approvals_voided: 0 })
    } catch (e: any) {
      attach(c).clear(IMPORT_KEY); setAsk(null); setBusy(null); markDataOp(false)
      toast(dataOpError(e, t('恢复失败。出现错误，请重试。')), { tone: 'bad' })
    }
  }
  const closeImport = () => { if (busy) return; attach(c).clear(IMPORT_KEY); setAsk(null) }

  return (
    <>
      {rec.data?.pending && <RecoveryPanel st={rec.data} />}
      <Storage />
      <div className="list-rows sq set-group">
        {/* 导出是只读的，待决期间照常能用（先导一份出来再选，也是合理的） */}
        <div className="dc-export-row">
          <button className="set-row sna-row" disabled={!!busy} onClick={() => void doExport()}>
            <Icon name="down" size={20} />
            <span className="grow"><span className="t-body">{t('下载你的数据')}</span>
              <span className={'t-caption ' + (exp?.state === 'failed' ? 'dc-danger' : 'sna-desc')} role="status">{expText ?? t('图片和压缩包会原样导出，请妥善保管。')}</span>
              {fitNote && <span className="t-caption dc-danger">{fitNote}</span>}
              {rawNote && <span className="t-caption sna-desc">{rawNote}</span>}</span>
          </button>
          <button className="icon-btn" aria-label={t('导出范围与隐私')} title={t('导出范围与隐私')} aria-haspopup="dialog" onClick={() => setAsk('privacy')}><Icon name="info" size={20} /></button>
        </div>
        <button className="set-row sna-row" disabled={!!busy || recPending} onClick={() => pick.current?.click()}>
          <Icon name="unarchive" size={20} />
          <span className="grow"><span className="t-body">{t('从下载的数据恢复')}</span>
            <span className="t-caption sna-desc">{t('用之前下载的 .zip 替换现在的数据。替换前会先在这台电脑上自动备份当前数据。')}</span></span>
        </button>
      </div>
      <input ref={pick} type="file" accept=".zip,application/zip" hidden onChange={(e) => { chooseFile(e.target.files); e.target.value = '' }} />
      <div className="list-rows sq set-group">
        <button className="set-row sna-row" disabled={!!busy || recPending} onClick={() => go('settings', { p: 'import-memory' })}>
          <Icon name="memory" size={20} />
          <span className="grow t-body">{t('把记忆导入 Familiar')}</span>
          <Icon name="chev" size={16} />
        </button>
        <button className="set-row sna-row" onClick={() => go('settings', { p: 'legal' })}>
          <Icon name="info" size={20} />
          <span className="grow"><span className="t-body">{t('法律与隐私')}</span></span>
          <Icon name="chev" size={16} />
        </button>
      </div>
      <Backups disabled={!!busy || recPending} onRestored={setRestored} />
      <SharedLinks disabled={!!busy || recPending} />
      <div className="list-rows sq set-group">
        <button className="set-row sna-row" disabled={!!busy || recPending} onClick={() => setAsk('reset')}>
          <Icon name="trash" size={20} />
          <span className="grow"><span className="t-body dc-danger">{t('重置 Familiar')}</span>
            <span className="t-caption sna-desc">{t('删除你的 Familiar 数据，包括聊天记录、文件和正在进行的任务。')}</span></span>
        </button>
      </div>

      {ask === 'privacy' && (
        <Dialog title={t('导出范围与隐私')} onClose={() => setAsk(null)}>
          <p className="t-body">{t('下载聊天、记忆、文件和其他 Familiar 数据的副本。认得出的密码和密钥（API key、私钥这类）会先遮掉，云浏览器里各网站的登录不带；图片、压缩包里的内容原样带上。正在进行的分享会带上分享身份，换电脑后朋友不用重新拿口令。你填的 API key 是加密存放的，解密用的密钥文件和加密后的内容在同一个数据目录里，谁拿到整个目录就能还原。导出包不带这个密钥文件，换电脑后要重新填 API key。')}</p>
        </Dialog>
      )}
      {ask === 'import' && file && (
        <Dialog title={t('从下载的数据恢复？')} onClose={closeImport}>
          <p className="t-body">{t('现在的聊天记录、记忆、文件、目标和任务会被 {0} 里的内容替换。', file.name)}</p>
          <p className="t-body">{t('替换前会先在这台电脑上自动备份当前数据。登录的设备、服务和权限设置不受影响。')}</p>
          {shareAsk(peek) === 'ask' && (
            <label className="row t-body"><input type="checkbox" checked={moveShares} disabled={busy === 'import'} onChange={(e) => setMoveShares(e.target.checked)} />
              {t('把 {0} 个共享算力的分享一起搬到这台，朋友不用重新拿口令', peek!.shares)}</label>
          )}
          {shareAsk(peek) === 'local' && <p className="t-caption sna-desc">{t('这台已经有自己的共享算力分享，包里的 {0} 个分享不搬过来。', peek!.shares)}</p>}
          {shareAsk(peek) === 'same' && <p className="t-caption sna-desc">{t('这是这台自己的备份，包里的 {0} 个共享算力分享照常恢复。', peek!.shares)}</p>}
          {verify.field(busy === 'import')}
          <p className="t-caption sna-desc">
            {file.status === 'error' ? (file.err || t('没传上去，点一下重试')) : file.status === 'done' ? `${file.name} · ${fmtSize(file.size)}` : t('正在上传… {0}%', Math.round(file.progress * 100))}
          </p>
          <div className="row dev-actions">
            <button className="btn" disabled={busy === 'import'} onClick={closeImport}>{t('取消')}</button>
            <button className="btn danger" disabled={busy === 'import' || file.status !== 'done' || !verify.ready} onClick={() => void doImport()}>{busy === 'import' ? t('正在恢复…') : t('恢复')}</button>
          </div>
        </Dialog>
      )}
      {ask === 'reset' && <ResetDialog onClose={() => setAsk(null)} />}
      {restored && <RestoredDialog r={restored} />}
    </>
  )
}

/** 重置、恢复前的身份验证（R3-37）：Mac / Android 壳弹系统验证；网页（含 Windows 壳）在 Core 设了登录口令时先输口令，
 *  没设口令时走 ConfirmField（另一台设备上允许，或输入「删除全部数据」等 10 秒）。field() 放在确认框里：框打开才发起确认，关掉就撤回 */
function useVerify(op: 'import' | 'restore' | 'reset') {
  const info = useQuery<{ verify?: string }>('data.reset_info', {})
  const mode = verifyMode(hasDeviceVerify(), info.data?.verify)
  const [pw, setPw] = useState('')
  const [cf, setCf] = useState<Confirm | null>(null)
  const [round, setRound] = useState(0)
  return {
    ready: mode === 'passphrase' ? !!pw : mode === 'confirm' ? confirmReady(cf) : true,
    field: (disabled: boolean) => mode === 'passphrase' ? (
      <label className="dc-choice t-body">{t('先输入登录口令确认是你本人')}
        <input className="input sq t-body" type="password" value={pw} aria-label={t('登录口令')} disabled={disabled}
          autoComplete="current-password" onChange={(e) => setPw(e.target.value)} />
      </label>
    ) : mode === 'confirm' ? <ConfirmField key={round} op={op} value={cf} disabled={disabled} onChange={setCf} /> : null,
    /** 发给 Core 的 verify；系统验证没过 → null，已提示 */
    get: async () => {
      if (mode === 'confirm') return cf && confirmReady(cf) ? confirmParam(cf) : null
      const v = await verifyParam(mode, pw, deviceVerify)
      if (!v) toast(t('没有通过系统验证。'), { tone: 'bad' })
      return v
    },
    /** 一次确认只认一次：失败后还要再试（确认框没关）就重新发起 */
    renew: () => { if (mode === 'confirm') setRound((n) => n + 1) },
  }
}

/** 没设登录口令时的确认（data_confirm.py）：有别的已登录设备 → 等那台点「允许」；没有 → 输入 Core 给的那句话，倒计时走完才能点 */
function ConfirmField({ op, value, disabled, onChange }: { op: string; value: Confirm | null; disabled: boolean; onChange: (c: Confirm | null) => void }) {
  const c = useCore()
  const [left, setLeft] = useState(0)
  const [failed, setFailed] = useState(false)
  const latest = useRef(value)
  latest.current = value
  useEffect(() => {
    let live = true, id = '', tick: ReturnType<typeof setInterval> | undefined
    onChange(null)
    c.request<{ confirm_id: string; mode: 'device' | 'typed'; devices?: string[]; phrase?: string; wait_s?: number }>('data.confirm.request', { op }).then((r) => {
      if (!live) { void c.request('data.confirm.cancel', { confirm_id: r.confirm_id }).catch(() => {}); return }
      id = r.confirm_id
      onChange({ id, mode: r.mode, devices: r.devices, phrase: r.phrase, status: 'pending', waited: !r.wait_s, typed: '' })
      if (r.mode !== 'typed' || !r.wait_s) return
      const end = Date.now() + r.wait_s * 1000 // 倒计时以 Core 为准：早点了 Core 回 confirm_wait
      setLeft(r.wait_s)
      tick = setInterval(() => {
        const n = Math.max(0, Math.ceil((end - Date.now()) / 1000))
        setLeft(n)
        if (n) return
        clearInterval(tick)
        if (latest.current) onChange({ ...latest.current, waited: true })
      }, 250)
    }, () => { if (live) setFailed(true) })
    return () => {
      live = false
      clearInterval(tick)
      if (id) void c.request('data.confirm.cancel', { confirm_id: id }).catch(() => {})
      onChange(null)
    }
  }, [c, op])
  useEvents(['data.confirm.decided'], (e) => {
    const p = e.payload as { confirm_id?: string; status?: string }
    if (value && p.confirm_id === value.id) onChange({ ...value, status: p.status ?? value.status })
  })
  if (failed) return <p className="t-caption dc-danger">{t('没能发起确认，关掉再试一次。')}</p>
  if (!value) return <p className="t-caption sna-desc">{t('正在准备确认…')}</p>
  if (value.mode === 'device') {
    const where = value.devices?.filter(Boolean).join(t('、')) || t('你的其他设备')
    const note = value.status === 'approved' ? t('已在另一台设备上允许，可以继续。')
      : value.status === 'denied' ? t('另一台设备上拒绝了。要继续请关掉重新打开。')
      : value.status === 'pending' ? t('这台没有设登录口令，要在你已登录的另一台设备（{0}）上点「允许」才能继续。', where)
      : t('确认已过期，关掉重新打开。')
    return <p className={'t-caption ' + (value.status === 'denied' ? 'dc-danger' : 'sna-desc')} role="status">{note}</p>
  }
  return (
    <label className="dc-choice t-body">{t('这台没有设登录口令，也没有其他已登录的设备。请输入“{0}”确认。', value.phrase ?? '')}
      <input className="input sq t-body" value={value.typed} aria-label={t('确认文字')} placeholder={value.phrase} disabled={disabled}
        autoComplete="off" autoCapitalize="off" spellCheck={false} onChange={(e) => onChange({ ...value, typed: e.target.value })} />
      {!value.waited && <span className="t-caption sna-desc">{t('{0} 秒后可以继续', left)}</span>}
    </label>
  )
}

/** 换库待决面板（data.recovery.status / data.recovery.decide）：上次恢复 / 导入 / 重置没得出结论，写入口一直关着。
 *  两条路说清楚：保留现在的数据（只做一致性收尾，一行数据都不动）/ 用那份旧备份覆盖（会丢掉备份之后的变化）；
 *  点哪条都先弹二次确认、按这台设备的方式验证身份，换完（Core 推 data.replaced）整页重载。 */
export function RecoveryPanel({ st }: { st: RecoveryStatus }) {
  const c = useCore()
  const [choice, setChoice] = useState<RecoveryChoice | null>(null)
  const [busy, setBusy] = useState(false)
  const verify = useVerify('restore')
  const pend = st.pending
  if (!pend) return null
  const held = recoveryHeldLine(st.held)
  const ui = choice ? recoveryConfirm(st, choice) : null
  const run = async (ch: RecoveryChoice) => {
    setBusy(true)
    const vp = await verify.get()
    if (!vp) { setBusy(false); return }
    markDataOp(true) // 换完 Core 推 data.replaced：这端自己在完成之后重载，不跟着事件再重载一次
    try {
      await c.request('data.recovery.decide', recoveryDecideParams(ch, vp), LONG)
      toast(ch === 'keep_current' ? t('已保留现在的数据，正在重新载入…') : t('已用这份备份恢复，正在重新载入…'), { tone: 'ok' })
      setTimeout(() => location.reload(), 800)
    } catch (e) {
      setBusy(false); markDataOp(false); setChoice(null); verify.renew()
      toast(dataOpError(e, t('没能完成，请重试。')), { tone: 'bad' })
    }
  }
  return (
    <>
      <h2 className="t-section">{t('上次换库没有做完')}</h2>
      <div className="list-rows sq set-group dc-recovery">
        <div className="set-row sna-row">
          <Icon name="warn" size={20} />
          <span className="grow">
            <span className="t-body">{recoveryWhat(pend)}</span>
            {held && <span className="t-caption dc-danger" role="status">{held}</span>}
            <span className="t-caption sna-desc">{st.backup
              ? t('可以回到的备份：{0} · {1}', when(st.backup.created_at), fmtSize(st.backup.size))
              : t('这条残留里没有能用的备份，只能选保留现在的数据。')}</span>
          </span>
        </div>
        <div className="row dev-actions">
          {recoveryActions(st).map((ch) => (
            <button key={ch} className={'btn' + (ch === 'keep_current' ? ' primary' : ' danger')} disabled={busy} onClick={() => setChoice(ch)}>{recoveryChoiceLabel(ch)}</button>
          ))}
        </div>
      </div>
      {ui && choice && (
        <Dialog title={ui.title} onClose={() => !busy && setChoice(null)}>
          {ui.body.map((x, i) => <p key={i} className="t-body">{x}</p>)}
          {verify.field(busy)}
          <div className="row dev-actions">
            <button className="btn" disabled={busy} onClick={() => setChoice(null)}>{t('取消')}</button>
            <button className={'btn ' + (choice === 'keep_current' ? 'primary' : 'danger')} disabled={busy || !verify.ready} onClick={() => void run(choice)}>{busy ? t('正在处理…') : ui.ok}</button>
          </div>
        </Dialog>
      )}
    </>
  )
}

/** 照 Muse ResetHatchConfirmationSheet：输入助理名字（完全一致，区分大小写）才能点「重置」 */
function ResetDialog({ onClose }: { onClose: () => void }) {
  const c = useCore()
  const info = useQuery<{ name: string; sources?: number }>('data.reset_info', {})
  const name = info.data?.name ?? ''
  const sources = info.data?.sources ?? 0
  const [v, setV] = useState('')
  const [busy, setBusy] = useState(false)
  const [dropBackups, setDropBackups] = useState(false)
  const [reread, setReread] = useState(true)
  const verify = useVerify('reset')
  const ok = !!name && v === name && !busy && verify.ready
  const run = async () => {
    setBusy(true)
    const vp = await verify.get()
    if (!vp) { setBusy(false); return }
    markDataOp(true)
    try {
      await c.request('data.reset', { confirm_name: v, delete_backups: dropBackups, sources: reread ? 'reread' : 'keep', verify: vp }, LONG)
      toast(t('已重置。正在重新载入…'), { tone: 'ok' })
      setTimeout(() => location.reload(), 800)
    } catch (e: any) { setBusy(false); markDataOp(false); verify.renew(); toast(dataOpError(e, t('重置失败。出错了，再试试吧。')), { tone: 'bad' }) }
  }
  return (
    <Dialog title={t('重置 Familiar？')} onClose={() => !busy && onClose()}>
      <p className="t-body">{t('这将重置 Familiar 并删除你的数据，包括聊天记录、记忆、文件、目标、点子、正在进行的任务和 mili 学到的技能。')}</p>
      <p className="t-body">{t('不会删除：登录的设备、服务和权限设置、模型和连接设置。删除前会先在这台电脑上自动备份一份。')}</p>
      {sources > 0 && (
        <fieldset className="dc-choice" disabled={busy}>
          <legend className="t-body">{t('已连着的 {0} 个数据来源：', sources)}</legend>
          <label className="row t-body"><input type="radio" name="dc-sources" checked={reread} onChange={() => setReread(true)} />{t('从头再读')}</label>
          <label className="row t-body"><input type="radio" name="dc-sources" checked={!reread} onChange={() => setReread(false)} />{t('只读以后的')}</label>
        </fieldset>
      )}
      <label className="row t-body"><input type="checkbox" checked={dropBackups} disabled={busy} onChange={(e) => setDropBackups(e.target.checked)} />{t('同时删除所有自动备份')}</label>
      {!dropBackups && <p className="t-caption sna-desc">{t('不勾的话，自动备份 30 天后自动删除。')}</p>}
      <p className="t-body">{t('请在下方输入“{0}”以确认。', name)}</p>
      <form onSubmit={(e) => { e.preventDefault(); if (ok) void run() }}>
        <input className="input sq t-body" autoFocus value={v} aria-label={t('助理名字')} placeholder={name} disabled={busy}
          autoComplete="off" autoCapitalize="off" spellCheck={false} onChange={(e) => setV(e.target.value)} />
        {verify.field(busy)}
        <div className="row dev-actions">
          <button type="button" className="btn" disabled={busy} onClick={onClose}>{t('取消')}</button>
          <button type="submit" className="btn danger" disabled={!ok}>{busy ? t('正在重置…') : t('重置')}</button>
        </div>
      </form>
    </Dialog>
  )
}

/** 恢复完成页：列出恢复了哪些会自动跑的事、哪些先暂停了；点「好」重新载入 */
export function RestoredDialog({ r }: { r: Restored }) {
  const item = (x: RestoredItem) => (
    <li key={x.kind + x.id} className="t-body">{x.kind === 'task' ? t('定时任务') : t('目标推进')}{t('：')}{x.title}{x.next_run_at ? t('（下次 {0}）', when(x.next_run_at)) : ''}</li>
  )
  return (
    <Dialog title={t('已恢复')} onClose={() => location.reload()}>
      {r.auto.length ? <><p className="t-body">{t('这些会接着按时自动运行：')}</p><ul>{r.auto.map(item)}</ul></> : <p className="t-body">{t('备份里没有会自动运行的定时任务或目标推进。')}</p>}
      {!!r.paused.length && <><p className="t-body">{t('这些是我自己建的跟进和推进，我先停下了，需要的话到任务或目标里重新打开：')}</p><ul>{r.paused.map(item)}</ul></>}
      {!!r.approvals_voided && <p className="t-caption sna-desc">{t('备份里还没处理的审批我作废了，需要的话让我重新发起。')}</p>}
      <div className="row dev-actions">
        <button className="btn primary" onClick={() => location.reload()}>{t('好')}</button>
      </div>
    </Dialog>
  )
}

const when = (ms: number) => new Date(ms).toLocaleString(locale, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })

interface Backup { backup_id: string; reason: string; name: string; size: number; created_at: number; url: string; expires_at?: number }

type StoragePart = { key: string; bytes: number }
const PART_LABEL: Record<string, string> = { db: t('聊天和记忆'), workspace: t('文件和附件'), raw: t('收进来的图片和原始数据'), backups: t('自动备份'), exports: t('导出') }
// 存储（D35 §2.4）：Familiar 占用多少、Familiar 那台机器还剩多少（data.storage）；快满时标红
function Storage() {
  const q = useQuery<{ used: number; free: number; level: 'ok' | 'low' | 'critical' | 'readonly'; parts: StoragePart[]; versions?: StorageVersions | null }>('data.storage', {})
  const d = q.data
  const versionsLine = storageVersionsLine(d?.versions)
  const low = d?.level === 'critical' || d?.level === 'readonly'
  return (
    <div className="list-rows sq set-group">
      <div className="set-row sna-row">
        <Icon name="database" size={20} />
        <span className="grow"><span className="t-body">{t('存储')}</span>
          <span className={'t-caption ' + (low ? 'dc-danger' : 'sna-desc')} role="status">{d ? t('Familiar 占用 {0}，这台机器还剩 {1}', fmtSize(d.used), fmtSize(d.free)) : q.status === 'error' ? t('没加载出来') : t('正在量占用…')}</span>
          {versionsLine && <span className="t-caption sna-desc">{versionsLine}</span>}
          {d && <span className="t-caption sna-desc">{d.parts.filter((p) => p.bytes > 0 && PART_LABEL[p.key]).map((p) => `${PART_LABEL[p.key]} ${fmtSize(p.bytes)}`).join(' · ')}</span>}</span>
        {q.status === 'error' && <button className="btn sm ghost" onClick={q.refetch}>{t('重试')}</button>}
      </div>
    </div>
  )
}

/** 恢复 / 重置前自动做的备份：能直接用它恢复、下载到本机（导出包格式，可以再拿来恢复），也能删掉 */
function Backups({ disabled, onRestored }: { disabled: boolean; onRestored: (r: Restored) => void }) {
  const c = useCore()
  // forget_pending 是旧 Core 的字段（磁盘不够、备份里的内容还没跟着删）：现在不再返回，也不再读它，字段留着不报错
  const q = useQuery<{ backups: Backup[]; rolled_back?: { backup_id: string }; salvage?: Salvage; forget_pending?: ForgetPending }>('data.backups.list', {})
  const [del, setDel] = useState<Backup | null>(null)
  const [use, setUse] = useState<Backup | null>(null)
  const [restoring, setRestoring] = useState(false)
  const verify = useVerify('restore')
  const list = q.data?.backups ?? []
  const rolled = q.data?.rolled_back?.backup_id
  const salvage = salvageNote(q.data?.salvage, Date.now())
  const restore = async (b: Backup) => {
    setRestoring(true)
    const vp = await verify.get()
    if (!vp) { setRestoring(false); return }
    markDataOp(true)
    try {
      const r = await c.request<{ restored?: Restored }>('data.backups.restore', { backup_id: b.backup_id, confirm: true, verify: vp }, LONG)
      setUse(null)
      onRestored(r.restored ?? { auto: [], paused: [], approvals_voided: 0 })
    } catch (e: any) {
      setRestoring(false); setUse(null); markDataOp(false); void q.refetch()
      toast(dataOpError(e, t('恢复失败。出现错误，请重试。')), { tone: 'bad' })
    }
  }
  const [fetching, setFetching] = useState<string | null>(null)
  /** 下载前 Core 先做一份和导出一样遮过密钥的副本（备份本身只遮配置过的 key，回退要用原文） */
  const save = async (b: Backup) => {
    setFetching(b.backup_id)
    try {
      const r = await c.request<{ url: string; name: string }>('data.backups.download', { backup_id: b.backup_id }, LONG)
      download(c, { url: r.url, name: r.name, download_name: r.name })
    } catch (e) { toast(dataOpError(e, t('没能下载，请重试。')), { tone: 'bad' }) }
    setFetching(null)
  }
  const remove = async (b: Backup) => {
    setDel(null)
    try { await c.request('data.backups.delete', { backup_id: b.backup_id }); void q.refetch() } catch { toast(t('没能删除，请重试。'), { tone: 'bad' }) }
  }
  return (
    <>
      <h2 className="t-section">{t('自动备份')}</h2>
      {salvage && <p className={'t-caption ' + (q.data?.salvage?.ok ? 'sna-desc' : 'dc-danger')} role="status">{salvage}</p>}
      <div className="list-rows sq set-group">
        {list.map((b) => (
          <div key={b.backup_id} className="set-row sna-row dc-backup">
            <Icon name="zipfile" size={20} />
            <span className="grow"><span className="t-body">{b.reason === 'reset' ? t('重置前的备份') : b.reason === 'import' || b.reason === 'restore' ? t('恢复前的备份') : t('备份')}</span>
              <span className="t-caption sna-desc">{when(b.created_at)} · {fmtSize(b.size)}{b.expires_at ? t(' · {0} 自动删除', when(b.expires_at)) : ''}{b.backup_id === rolled ? t(' · 上次没做完，已用这份回到之前') : ''}</span></span>
            <button className="btn sm" disabled={disabled || restoring} onClick={() => setUse(b)}>{t('用这份恢复')}</button>
            <button className="icon-btn" disabled={disabled || fetching === b.backup_id} aria-label={t('下载')} title={t('下载')}
              onClick={() => void save(b)}><Icon name="down" size={16} /></button>
            <button className="icon-btn" disabled={disabled} aria-label={t('删除')} title={t('删除')} onClick={() => setDel(b)}><Icon name="trash" size={16} /></button>
          </div>
        ))}
        {!list.length && <div className="set-row sna-row">
          <span className="grow t-caption sna-desc" role="status">{q.loading ? t('正在加载…') : q.error ? t('没加载出来') : t('还没有')}</span>
          {q.status === 'error' && <button className="btn sm ghost" onClick={q.refetch}>{t('重试')}</button>}
        </div>}
      </div>
      {use && (
        <Dialog title={t('用这份备份恢复？')} onClose={() => !restoring && setUse(null)}>
          <p className="t-body">{t('现在的聊天记录、记忆、文件、目标和任务会被 {0} 的备份替换。', when(use.created_at))}</p>
          <p className="t-body">{t('替换前会先在这台电脑上自动备份当前数据。登录的设备、服务和权限设置不受影响。')}</p>
          {verify.field(restoring)}
          <div className="row dev-actions">
            <button className="btn" disabled={restoring} onClick={() => setUse(null)}>{t('取消')}</button>
            <button className="btn danger" disabled={restoring || !verify.ready} onClick={() => void restore(use)}>{restoring ? t('正在恢复…') : t('恢复')}</button>
          </div>
        </Dialog>
      )}
      {del && (
        <Dialog title={t('删除这份备份？')} onClose={() => setDel(null)}>
          <p className="t-body">{t('{0} 的备份会从这台电脑上删除，删除后无法用它恢复。', when(del.created_at))}</p>
          <div className="row dev-actions">
            <button className="btn" onClick={() => setDel(null)}>{t('取消')}</button>
            <button className="btn danger" onClick={() => void remove(del)}>{t('删除')}</button>
          </div>
        </Dialog>
      )}
    </>
  )
}

const CHATGPT_KEY = 'import-chatgpt'
const MEMORY_PROMPT = t('请把你记得的关于我的信息整理成一份清单，每条一行，用“- ”开头。包括：我的称呼和基本情况、工作和正在做的事、兴趣爱好、偏好和习惯、生活里重要的人、我让你记住的事。只写你确实记得或我亲口告诉过你的，不要推测；不要写密码、证件号、银行卡号这类信息。')

interface ImportBatch { import_id: string; kind: 'paste' | 'chatgpt'; provider: string; name: string; items: number; consolidated: number; created_at: number; conversations?: number | null; over_limit: number }

/** 设置 › 备份与重置 › 把记忆导入 Familiar */
export function ImportMemory() {
  const c = useCore()
  const q = useQuery<{ imports: ImportBatch[] }>('data.imports.list', {}, ['memory.updated'])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState<'paste' | 'chatgpt' | null>(null)
  const [undo, setUndo] = useState<ImportBatch | null>(null)
  const pick = useRef<HTMLInputElement>(null)
  const drafts = useDrafts(c, CHATGPT_KEY)
  const file = drafts[drafts.length - 1]

  const copy = () => { copyNow(MEMORY_PROMPT).then(() => toast(t('已复制提示词'), { tone: 'ok' }), () => toast(t('复制失败'), { tone: 'bad' })) }
  const addPaste = async () => {
    setBusy('paste')
    try {
      const r = await c.request<{ items: number; over_limit: number; limit: number }>('data.imports.paste', { text })
      setText('')
      toast(r.over_limit ? t('已记下 {0} 条，其余 {1} 条超过一次 {2} 条的上限，没有记下。', r.items, r.over_limit, r.limit)
        : r.items ? t('已记下 {0} 条，mili 正在整理进记忆。', r.items) : t('这段内容里没有可以记下的信息。'), { tone: r.items ? 'ok' : 'bad' })
      void q.refetch()
    } catch (e: any) {
      toast(e?.code === 'bad_request' ? t('这段内容里没有可以记下的信息，或者太长了。') : t('没能导入，请重试。'), { tone: 'bad' })
    }
    setBusy(null)
  }
  const chooseZip = (fl: FileList | null) => {
    if (!fl?.length) return
    attach(c).clear(CHATGPT_KEY)
    attach(c).add(CHATGPT_KEY, [fl[0]])
  }
  const summarize = async () => {
    if (!file?.att) return
    setBusy('chatgpt')
    try {
      const r = await c.request<{ items: number; over_limit: number; limit: number }>('data.imports.chatgpt', { file_id: file.att.file_id }, LONG)
      attach(c).clear(CHATGPT_KEY)
      toast(r.over_limit ? t('已导入最近 {0} 个对话；更早的 {1} 个没有导入。', r.items, r.over_limit) : t('已导入 {0} 个对话，mili 正在整理进记忆。', r.items), { tone: 'ok' })
      void q.refetch()
    } catch (e: any) {
      toast(e?.code === 'unsupported_archive' ? t('认不出这个文件。请上传 ChatGPT 导出的 .zip，或其中的 conversations.json。') : t('没能导入，请重试。'), { tone: 'bad' })
    }
    setBusy(null)
  }
  const doUndo = async (b: ImportBatch) => {
    setUndo(null)
    try {
      const r = await c.request<{ items: number; claims: number }>('data.imports.delete', { import_id: b.import_id })
      toast(t('已撤销：删掉 {0} 条导入的内容、{1} 条整理出的记忆。', r.items, r.claims), { tone: 'ok' })
      void q.refetch()
    } catch { toast(t('没能撤销，请重试。'), { tone: 'bad' }) }
  }
  const list = q.data?.imports ?? []

  return (
    <>
      <h2 className="t-section">{t('添加记忆')}</h2>
      <p className="t-body sna-desc">{t('把下面这段提示词复制到你和其他 AI（ChatGPT、豆包、Kimi 等）的聊天里，再把它的回答粘贴到下方。')}</p>
      <div className="list-rows sq set-group">
        <div className="set-row sna-row"><span className="grow t-body">{MEMORY_PROMPT}</span></div>
        <button className="set-row" onClick={copy}><Icon name="copy" size={20} /><span className="grow t-body">{t('复制提示词')}</span></button>
      </div>
      <textarea className="textarea sq t-body" value={text} maxLength={50000} placeholder={t('把回答粘贴到这里…')} aria-label={t('粘贴回答')}
        disabled={busy === 'paste'} onChange={(e) => setText(e.target.value)} />
      <p className="t-caption sna-foot dc-foot">{t('mili 会读取这段内容，记住其中长期有用的信息；不是逐字保存。')}</p>
      <div className="row dev-actions">
        <button className="btn primary" disabled={!text.trim() || !!busy} onClick={() => void addPaste()}>{busy === 'paste' ? t('正在添加…') : t('添加记忆')}</button>
      </div>

      <h2 className="t-section">{t('导入聊天')}</h2>
      <p className="t-body sna-desc">{t('在 ChatGPT 的设置 › 数据控制里导出数据，把收到的 .zip 上传到这里。目前支持：ChatGPT。')}</p>
      <div className="list-rows sq set-group">
        {file && (
          <div className="set-row sna-row">
            <Icon name="zipfile" size={20} />
            <span className="grow"><span className="t-body">{file.name}</span>
              <span className="t-caption sna-desc">{file.status === 'error' ? (file.err || t('没传上去，点一下重试')) : file.status === 'done' ? t('已上传 · {0}', fmtSize(file.size)) : t('正在上传… {0}%', Math.round(file.progress * 100))}</span></span>
            <button className="icon-btn" disabled={busy === 'chatgpt'} aria-label={t('移除')} title={t('移除')} onClick={() => attach(c).clear(CHATGPT_KEY)}><Icon name="close" size={16} /></button>
          </div>
        )}
        <button className="set-row" disabled={!!busy} onClick={() => pick.current?.click()}>
          <Icon name="clip" size={20} /><span className="grow t-body">{file ? t('换一个文件') : t('选择文件')}</span>
        </button>
      </div>
      <input ref={pick} type="file" accept=".zip,.json,application/zip,application/json" hidden onChange={(e) => { chooseZip(e.target.files); e.target.value = '' }} />
      <div className="row dev-actions">
        <button className="btn primary" disabled={!file || file.status !== 'done' || !!busy} onClick={() => void summarize()}>{busy === 'chatgpt' ? t('正在导入…') : t('总结到记忆中')}</button>
      </div>

      <h2 className="t-section">{t('已导入')}</h2>
      <div className="list-rows sq set-group">
        {list.map((b) => (
          <div key={b.import_id} className="set-row sna-row">
            <Icon name={b.kind === 'chatgpt' ? 'zipfile' : 'memory'} size={20} />
            <span className="grow"><span className="t-body">{b.kind === 'chatgpt' ? t('ChatGPT 聊天') : b.provider ? t('粘贴的记忆 · {0}', b.provider) : t('粘贴的记忆')}</span>
              <span className="t-caption sna-desc">{when(b.created_at)} · {b.kind === 'chatgpt' ? t('{0} 个对话', b.items) : t('{0} 条', b.items)} · {b.consolidated < b.items ? t('整理中') : t('已整理')}</span></span>
            <button className="icon-btn" aria-label={t('撤销导入')} title={t('撤销导入')} onClick={() => setUndo(b)}><Icon name="undo" size={16} /></button>
          </div>
        ))}
        {!list.length && <div className="set-row sna-row"><span className="grow t-caption sna-desc">{q.loading ? t('正在加载…') : t('还没有导入过。')}</span></div>}
      </div>
      {undo && (
        <Dialog title={t('撤销这次导入？')} onClose={() => setUndo(null)}>
          <p className="t-body">{t('这次导入的内容、由它整理出的记忆和原始文件都会删除。')}</p>
          <p className="t-body">{t('整理时已经改写、合并进其他记忆的内容可能删不干净，可以在记忆页里逐条删。')}</p>
          <div className="row dev-actions">
            <button className="btn" onClick={() => setUndo(null)}>{t('取消')}</button>
            <button className="btn danger" onClick={() => void doUndo(undo)}>{t('撤销导入')}</button>
          </div>
        </Dialog>
      )}
    </>
  )
}

/** reports.create / reports.upload 的回包（C11）：本机留档 + 有没有配上传 + 这次上传的结果 */
export type ReportUpload = { report_id?: string; upload_configured?: boolean; upload_status?: 'uploaded' | 'failed' | 'skipped' | string; error?: string }

/** 提交后面向用户的那一句：上传了 / 上传失败（可重试）/ 只存在本机（自托管，不装样子） */
export function uploadLine(r: ReportUpload, asked: boolean): { text: string; retry: boolean; local: boolean } {
  if (r.upload_configured === false) return { text: t('已脱敏保存到本机目录'), retry: false, local: true }
  if (r.upload_status === 'uploaded') return { text: t('已脱敏上传给 Familiar 团队排查'), retry: false, local: false }
  if (r.upload_status === 'failed') return { text: t('上传没成功，报告已经脱敏保存在本机'), retry: true, local: true }
  if (!asked || r.upload_status === 'skipped') return { text: t('这次没有上传，报告已脱敏保存在本机目录'), retry: false, local: true }
  return { text: t('还没上传，可以再试一次'), retry: true, local: true }
}

/** 上传开关：只有主机配了报告上传才露（读 reports.config.upload_configured）；没配就说实话，不给假开关 */
export function ReportUploadSwitch({ configured, on, disabled, onChange }: { configured: boolean; on: boolean; disabled: boolean; onChange: (v: boolean) => void }) {
  const label = t('同步上传脱敏日志给 Familiar 团队排查（不含聊天内容与密钥）')
  if (!configured) return <p className="t-caption sna-foot dc-foot" role="status">{t('已脱敏保存到本机目录')}</p>
  return (
    <div className="list-rows sq set-group">
      <div className="set-row sna-row">
        <span className="grow"><span className="t-body">{label}</span>
          <span className="t-caption sna-desc">{t('报告和运行记录先在本机脱敏打包，再上传；上传失败会留在本机。')}</span></span>
        <Switch disabled={disabled} on={on} label={label} onChange={onChange} />
      </div>
    </div>
  )
}

export function ReportIssue() {
  const c = useCore()
  const [desc, setDesc] = useState('')
  const [logs, setLogs] = useState(false)
  const [busy, setBusy] = useState(false)
  const [reportId, setReportId] = useState('')
  const [sent, setSent] = useState<{ asked: boolean; r: ReportUpload } | null>(null)
  const [retrying, setRetrying] = useState(false)
  const pick = useRef<HTMLInputElement>(null)
  const files = useDrafts(c, REPORT_KEY)
  const uploading = files.some((f) => f.status !== 'done' || !f.att)
  const ok = desc.trim().length > 0 && !busy && !uploading
  // 主机配了报告上传才露开关；没加载出来（老 Core 没有这条只读路由）按「没配」处理
  const cfg = useQuery<{ upload_configured?: boolean }>('reports.config', {})
  const configured = cfg.data?.upload_configured === true
  const [upload, setUpload] = useState(true) // 默认勾选

  const submit = async () => {
    setBusy(true)
    const asked = configured && upload
    try {
      const ids = files.map((f) => f.att!.file_id)
      const v = appVersion()
      const r = await c.request<ReportUpload & { report_id: string }>('reports.create', {
        description: desc.trim(), file_ids: ids, include_logs: logs, upload: asked,
        client: { platform: isIosShell() ? 'ios' : isMacShell() ? 'macos' : isWindowsShell() ? 'windows' : 'web', app_version: v.version, build: v.build, os: navigator.platform, locale: navigator.language },
      })
      for (const f of files) attach(c).remove(REPORT_KEY, f.id)
      setReportId(r.report_id); setSent({ asked, r }); setDesc(''); setLogs(false)
    } catch { toast(t('没能保存报告，请重试。'), { tone: 'bad' }) }
    setBusy(false)
  }

  /** 上传失败的重试：报告已经在本机，只补上传那一步 */
  const retry = async () => {
    if (!sent || !reportId) return
    setRetrying(true)
    try {
      const r = await c.request<ReportUpload>('reports.upload', { report_id: reportId }, LONG)
      setSent({ asked: true, r })
    } catch { toast(t('还是没传上去，请稍后再试。'), { tone: 'bad' }) } finally { setRetrying(false) }
  }

  if (reportId) {
    const line = uploadLine(sent?.r ?? {}, sent?.asked ?? false)
    return (
      <div className="list-rows sq set-group dc-done">
        <div role="status">
          <span className="grow"><span className="t-card-title">{t('报告已保存')}</span>
            <span className="t-body sna-desc">{line.text}</span>
            {line.local && <span className="t-body sna-desc">{t('如需排查，请把报告编号交给帮你排查的人。')}</span>}</span>
        </div>
        <div className="row wrap">
          <button className="btn primary" onClick={() => void copyNow(reportId).then(
            () => toast(t('已复制'), { tone: 'ok' }), () => toast(t('复制失败'), { tone: 'bad' })
          )}><Icon name="copy" size={16} />{t('复制报告编号')}</button>
          {line.retry && <button className="btn" disabled={retrying} onClick={() => void retry()}>{retrying ? t('正在上传…') : t('重试上传')}</button>}
          <button className="btn ghost" onClick={() => { setReportId(''); setSent(null) }}>{t('再报告一个问题')}</button>
        </div>
      </div>
    )
  }
  return (
    <>
      <h2 className="t-section">{t('出了什么问题？')}</h2>
      <textarea className="textarea sq t-body" disabled={busy} value={desc} maxLength={5000} placeholder={t('描述你遇到的问题…')} aria-label={t('出了什么问题？')}
        onChange={(e) => setDesc(e.target.value)} />
      <h2 className="t-section">{t('附件')}</h2>
      <div className="list-rows sq set-group">
        {files.map((f) => (
          <div key={f.id} className="set-row sna-row">
            <Icon name={f.kind === 'image' ? 'image' : 'file'} size={20} />
            <span className="grow"><span className="t-body">{f.name}</span>
              <span className="t-caption sna-desc">{f.status === 'error' ? f.err : f.status === 'done' ? fmtSize(f.size) : t('正在上传… {0}%', Math.round(f.progress * 100))}</span></span>
            {f.status === 'error' && <button className="btn sm" disabled={busy} onClick={() => attach(c).retry(REPORT_KEY, f.id)}>{t('重试')}</button>}
            <button className="icon-btn" disabled={busy} aria-label={t('移除')} title={t('移除')} onClick={() => attach(c).remove(REPORT_KEY, f.id)}><Icon name="close" size={16} /></button>
          </div>
        ))}
        <button className="set-row" disabled={busy} onClick={() => pick.current?.click()}>
          <Icon name="clip" size={20} />
          <span className="grow t-body">{t('添加附件')}</span>
        </button>
        <input ref={pick} type="file" multiple hidden onChange={(e) => { if (e.target.files) attach(c).add(REPORT_KEY, e.target.files); e.target.value = '' }} />
      </div>
      <div className="list-rows sq set-group">
        <div className="set-row sna-row">
          <span className="grow"><span className="t-body">{t('附上这台电脑最近的运行记录')}</span>
            <span className="t-caption sna-desc">{t('记录中的已知密码和密钥会被遮盖。')}</span></span>
          <Switch disabled={busy} on={logs} label={t('附上这台电脑最近的运行记录')} onChange={setLogs} />
        </div>
      </div>
      {!cfg.loading && <ReportUploadSwitch configured={configured} on={upload} disabled={busy} onChange={setUpload} />}
      <p className="t-caption sna-foot dc-foot">{configured
        ? t('描述、附件和运行记录先在本机脱敏打包；上传的内容里不含聊天内容与密钥。')
        : t('描述、附件、应用版本和系统信息仅保存在这台电脑，不会外发。')}</p>
      <div className="row dev-actions">
        <button className="btn primary" disabled={!ok} onClick={() => void submit()}>{busy ? (configured && upload ? t('正在保存并上传…') : t('正在保存…')) : t('保存报告')}</button>
      </div>
    </>
  )
}
