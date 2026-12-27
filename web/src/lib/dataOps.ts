// 恢复 / 重置的结果与失败提示（备份与重置页用，account-data.md「恢复与重置」）。
import { locale, t } from './i18n'
import { errorText } from './errors'

/** data.import / data.backups.restore 的 restored：恢复后会自动跑的（用户建的定时任务、提醒、自己开的目标推进）和先暂停的（Familiar 自建的跟进、系统预设推进） */
export interface RestoredItem { kind: 'task' | 'goal'; id: string; title: string; next_run_at?: number | null; preset?: boolean }
export interface Restored { auto: RestoredItem[]; paused: RestoredItem[]; approvals_voided: number }

/** 备份与重置页语境下各码的说法（规则在 lib/errors errorText：backup_failed / rolled_back 等先照显示 Core 原话） */
const dataOpText = (): Record<string, string> => ({
  unsupported_archive: t('这个文件不是 Familiar 导出的数据，或者来自不兼容的版本。'),
  verify_failed: t('登录口令不对。'),
  verify_required: t('要先验证身份才能继续。'),
  too_many: t('口令输错太多次，10 分钟后再试。'),
  forbidden: t('这个登录不能做这件事。只有你自己的设备能恢复、重置、导出和下载备份。'),
  confirm_pending: t('还没在另一台设备上允许。'),
  confirm_denied: t('另一台设备上拒绝了。'),
  confirm_wait: t('倒计时还没结束，再等几秒。'),
  confirm_mismatch: t('输入的名称不一致，再核对一下。'),
  recovery_pending: t('上次换库还没定下来，先在上面选「保留现在的数据」或「用这份备份恢复」。'),
})

/** 恢复 / 重置 / 导出失败时给用户的话 */
export function dataOpError(e: unknown, fallback: string): string {
  return errorText(e, fallback, dataOpText())
}

/** 重置 / 恢复前怎么验证身份（R3-37）：壳能弹系统验证（指纹、触控 ID、开机密码）用 device；否则 Core 设了登录口令（data.reset_info.verify = passphrase）先输口令；
 *  没设口令（confirm）走 data.confirm.*：有别的已登录设备在那台上允许，没有就输入「删除全部数据」等 10 秒；旧 Core 回 none 就不用 */
export type VerifyMode = 'device' | 'passphrase' | 'confirm' | 'none'
export const verifyMode = (device: boolean, core?: string): VerifyMode =>
  (device ? 'device' : core === 'passphrase' ? 'passphrase' : core === 'confirm' ? 'confirm' : 'none')

/** data.confirm.request 的结果加上这端的进度：device 等别的设备允许（status 跟着 data.confirm.decided 变）；typed 要输对 phrase、倒计时走完（waited） */
export interface Confirm { id: string; mode: 'device' | 'typed'; devices?: string[]; phrase?: string; status: string; waited: boolean; typed: string }
export const confirmReady = (c: Confirm | null): boolean =>
  !!c && (c.mode === 'device' ? c.status === 'approved' : c.waited && c.typed.trim() === c.phrase)
export const confirmParam = (c: Confirm): Record<string, unknown> => (c.mode === 'typed' ? { confirm_id: c.id, phrase: c.typed } : { confirm_id: c.id })
/** 发给 Core 的 verify 参数；系统验证没过（取消、失败、壳没回）→ null，不发请求 */
export async function verifyParam(mode: VerifyMode, passphrase: string, native: () => Promise<{ ok: boolean } | null>): Promise<Record<string, unknown> | null> {
  if (mode === 'passphrase') return { passphrase }
  if (mode === 'none') return {}
  const r = await native()
  return r?.ok ? { device: true } : null
}

/** data.backups.list 的 salvage：数据库坏过、启动时自动抢救的结果（db_salvage.py） */
export interface Salvage { ok: boolean; copied: number; lost: number; unreadable?: string[]; at: number }

const SALVAGE_SHOWN_MS = 7 * 24 * 3600_000

/** 自动备份上方的一句提示：抢救不了的指去下面选一份恢复；救回来的说丢了多少。超过 7 天不再提 */
export function salvageNote(s: Salvage | undefined, nowMs: number): string | null {
  if (!s || nowMs - s.at > SALVAGE_SHOWN_MS) return null
  if (!s.ok) return t('你的数据文件坏了，我没能救回内容。可以在下面选一份备份，点「用这份恢复」。')
  if (!s.lost && !s.unreadable?.length) return null
  return t('你的数据文件坏过，我救回了 {0} 条，还有一些没救回来。丢的东西要紧的话，可以在下面选一份备份，点「用这份恢复」。', s.copied)
}

/** 这一端正在恢复 / 重置：Core 换完库后推 data.replaced，发起的这端自己在完成页之后重新载入，不跟着事件重载 */
let mine = false
export function markDataOp(on: boolean): void { mine = on }

/** 收到 data.replaced：别的设备恢复或重置了数据，这里显示的都是旧的，整页重拉（发起的这端除外） */
export function reloadOnReplaced(f: { type?: string; event?: string }, reload: () => void): boolean {
  if (f.type !== 'event' || f.event !== 'data.replaced' || mine) return false
  reload()
  return true
}

/** data.export 的 raw：仍被记忆引用的原图超过导出上限、没放进包里的，导出这一行补一句 */
export interface ExportRaw { files: number; bytes: number; skipped_files: number; skipped_bytes: number; limit: number }
export function rawSkippedNote(r: ExportRaw | undefined, size: (n: number) => string): string | null {
  if (!r?.skipped_files) return null
  return t('另有 {0} 张原图（{1}）超过导出包里原图 {2} 的上限，没有放进去；用这个包恢复后，这些在记忆页看不到原图。', r.skipped_files, size(r.skipped_bytes), size(r.limit))
}

/** data.import.preview：包里 / 这台各有几个还在用的共享算力分享 */
export interface ImportPreview { shares: number; local_shares: number; same_host?: boolean }
/** 恢复确认框里分享那一句：包里没有不提；这台已有就说留这台的（local）；是这台自己的备份就照常恢复、不问（same）；否则问要不要搬（ask） */
export function shareAsk(p: ImportPreview | null | undefined): 'ask' | 'local' | 'same' | null {
  if (!p?.shares) return null
  return p.local_shares ? 'local' : p.same_host ? 'same' : 'ask'
}

/** data.export 的 restore：包太大、恢复时传不回来或解不开（G-D30-10），导出这一行先说明 */
export interface RestoreFit { ok: boolean; upload_limit: number; unzip_limit: number; unzipped: number }
export function restoreFitNote(r: RestoreFit | undefined, size: number, fmt: (n: number) => string): string | null {
  if (!r || r.ok) return null
  if (size > r.upload_limit) return t('这个包有 {0}，超过了「从下载的数据恢复」能上传的 {1}，下载后传不回来。可以先清掉一些大文件再导出。', fmt(size), fmt(r.upload_limit))
  return t('这个包解开后有 {0}，超过了「从下载的数据恢复」能处理的 {1}，下载后恢复不了。可以先清掉一些大文件再导出。', fmt(r.unzipped), fmt(r.unzip_limit))
}

/** data.backups.list 的 forget_pending：磁盘不够，自动备份里忘掉 / 删掉的内容还没跟着删（forget_archive.py 空间闸）
 *  Core 已不再返回这个字段（改由 data.storage 报空间），端上不再读它；字段留作可选，老 Core 给了也不报错 */
export interface ForgetPending { pending: number; need: number; free: number; at?: number }

/** data.recovery.status：上次换库（恢复 / 导入 / 重置）留下的待决残留。有它时写入口一直关着（recovery_pending），
 *  要操作者在两条路里明确选一条：保留现在的数据（只做一致性收尾）/ 用那份旧备份覆盖（会丢掉备份之后的变化）。
 *  pending.legacy = 记录是旧版本写的、Core 不自动回退；why 是 Core 的稳定码（legacy_ambiguous / rollback_failed），不是给用户看的话 */
export interface RecoveryPending { legacy?: boolean; op?: string | null; phase?: string | null; why?: string | null; backup_id?: string | null }
export interface RecoveryBackup { backup_id: string; name: string; size: number; created_at: number }
export interface RecoveryStatus { pending: RecoveryPending | null; held?: Record<string, string> | null; backup?: RecoveryBackup | null }
export type RecoveryChoice = 'keep_current' | 'restore_backup'

/** 两条路的名字（与 Core 的 CONTRACT 同口径：保留现在的数据 / 用这份备份恢复） */
export const recoveryChoiceLabel = (choice: RecoveryChoice): string =>
  choice === 'keep_current' ? t('保留现在的数据') : t('用这份备份恢复')

/** 换库停在哪个阶段（Core 的 phase 词，端上不显示内部词） */
const PHASE: Record<string, string> = { prepared: t('还没动数据'), applying: t('正在换库'), committed: t('换完了、还没收尾'), rolled_back: t('回退过、还没收尾') }

/** 这块面板顶上那句话：为什么会有它、Core 为什么不自己决定（旧记录证明不了当时有没有换过库） */
export function recoveryWhat(pend: RecoveryPending): string {
  const phase = pend.phase ? PHASE[pend.phase] : ''
  if (pend.legacy) return t('上次换库没做完，留下一条旧版本的记录。当时有没有换过库、有没有取消之后又收下的新内容，都没法确认，所以 Familiar 不会自己回退。')
  if (pend.why === 'rollback_failed') return phase ? t('上次换库（{0}）失败，回退也没做成。现在的数据和开始前的备份都还在，要你选一条。', phase) : t('上次换库失败，回退也没做成。现在的数据和开始前的备份都还在，要你选一条。')
  return phase ? t('上次换库停在「{0}」，没有得出结论。要你选一条。', phase) : t('上次换库没有得出结论。要你选一条。')
}

/** 待决期间写入口关着：只说用户看得到的影响，不摆 Core 内部的资源名 */
export function recoveryHeldLine(held: Record<string, string> | null | undefined): string | null {
  return held && Object.keys(held).length > 0 ? t('在选好之前，写数据的入口是关着的：聊天、记忆、文件现在只能读。') : null
}

/** 能选的那几条路：备份还在就有「用这份备份恢复」；没有备份时只能保留现在的数据 */
export function recoveryActions(st: RecoveryStatus): RecoveryChoice[] {
  const backup = st.backup || st.pending?.backup_id
  return backup ? ['keep_current', 'restore_backup'] : ['keep_current']
}

/** 二次确认框：说明这条路的后果，确认按钮用同一句话（不会一点就换库） */
export function recoveryConfirm(st: RecoveryStatus, choice: RecoveryChoice): { title: string; body: string[]; ok: string } {
  if (choice === 'keep_current') return {
    title: t('保留现在的数据？'),
    body: [
      t('保留现在的数据，只做一致性收尾：数据库里的任何一行都不动，也不会动开始前的那份备份。'),
      t('清掉上次留下的半截记录和临时文件，换一代重新载入。取消之后又收下的聊天和记录都会留着。'),
    ],
    ok: t('保留现在的数据'),
  }
  const when = st.backup ? new Date(st.backup.created_at).toLocaleString(locale, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : ''
  return {
    title: t('用这份备份恢复？'),
    body: [
      when ? t('用 {0} 的这份备份覆盖现在的数据，备份之后的变化会丢掉。', when) : t('用残留里记下的那份旧备份覆盖现在的数据，备份之后的变化会丢掉。'),
      t('覆盖前会先在这台电脑上自动备份当前状态。登录的设备、服务和权限设置不受影响。'),
    ],
    ok: t('用这份备份恢复'),
  }
}

/** data.recovery.decide 的参数：必须带 confirm（Core 拒不带 confirm 的），verify 由页面按这台设备的方式给 */
export const recoveryDecideParams = (choice: RecoveryChoice, verify: Record<string, unknown>): Record<string, unknown> =>
  ({ confirm: true, choice, verify })

/** data.storage.versions（T1 契约）：主库 / Agent 会话库的表结构版本；旧 Core 没这个方法时返回 null 不显示 */
export interface StorageVersions {
  pam?: number | null
  agent_sessions?: number | null
  main?: number | null
  main_db?: number | null
  agent?: number | null
  agent_db?: number | null
  versions?: StorageVersions | null
}
export function storageVersionItems(v: StorageVersions | null | undefined): { key: 'main' | 'agent'; version: number }[] {
  if (!v || typeof v !== 'object') return []
  const src = v.versions && typeof v.versions === 'object' ? v.versions : v
  const out: { key: 'main' | 'agent'; version: number }[] = []
  const main = src.pam ?? src.main ?? src.main_db
  const agent = src.agent_sessions ?? src.agent ?? src.agent_db
  if (typeof main === 'number' && Number.isFinite(main)) out.push({ key: 'main', version: main })
  if (typeof agent === 'number' && Number.isFinite(agent)) out.push({ key: 'agent', version: agent })
  return out
}
export function storageVersionsLine(v: StorageVersions | null | undefined): string | null {
  const items = storageVersionItems(v)
  if (!items.length) return null
  return items.map((it) => it.key === 'main' ? t('主库 v{0}', it.version) : t('Agent 会话库 v{0}', it.version)).join(' · ')
}
