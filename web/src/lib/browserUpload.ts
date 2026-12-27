// 云浏览器传文件的分块上传循环：接管时（pages/Browser.tsx → browser_task.set_files）和 Familiar 操作时的选文件卡（components/BrowserFileCard.tsx → browser.set_upload_files）共用。
// 一份状态 UpState：每个文件各自的 uploadId / 已传满的 file_id / 总进度；传失败留着状态，调用方点「重试」带着它再调一次，从 Core 已收到的位置接着传。
// 不依赖界面，web/test/browserFileCard.test.ts 直接测。
import type { CoreClient } from './client'
import { cancelUploadSession, uploadResumable, type UploadResult } from './resumable'

export interface UpState { files: File[]; ids: (string | undefined)[]; done: (string | undefined)[]; progress: number; failed: boolean }

export const newUp = (files: File[]): UpState => ({ files, ids: files.map(() => undefined), done: files.map(() => undefined), progress: 0, failed: false })

type Uploader = (c: CoreClient, f: File, o: { uploadId?: string; sessionId?: string; signal?: AbortSignal; onProgress?: (f: number) => void; onUploadId?: (u: string | undefined) => void }) => Promise<UploadResult>

/** 把 st.files 里还没传满的依次传完；每步通过 setUp 更新进度。返回 ok（全部传满，st.done 都有 file_id）/ too_large / failed（st 留着，可重试）/ cancelled（用户取消或组件卸载，不再更新状态）。 */
export async function runUploads(c: CoreClient, st: UpState, setUp: (f: (x: UpState | null) => UpState | null) => void, o: { sessionId?: string; uploader?: Uploader; signal?: AbortSignal } = {}): Promise<'ok' | 'too_large' | 'failed' | 'cancelled'> {
  const { files } = st
  const total = files.reduce((n, f) => n + f.size, 0) || 1
  const sent = (i: number, f: number) => files.slice(0, i).reduce((n, x) => n + x.size, 0) + files[i].size * f
  const up = o.uploader ?? uploadResumable
  if (o.signal?.aborted) return 'cancelled'
  setUp(() => ({ ...st, failed: false }))
  for (let i = 0; i < files.length; i++) {
    if (st.done[i]) continue
    if (o.signal?.aborted) return 'cancelled'
    const r = await up(c, files[i], {
      uploadId: st.ids[i], sessionId: o.sessionId, signal: o.signal, onUploadId: (u) => { st.ids[i] = u },
      onProgress: (f) => setUp((x) => x && { ...x, progress: sent(i, f) / total }),
    })
    if (!r.ok) {
      if (o.signal?.aborted || r.err === 'gone') return o.signal?.aborted ? 'cancelled' : 'failed'
      setUp(() => ({ ...st, progress: sent(i, 0) / total, failed: r.err !== 'too_large' }))
      return r.err === 'too_large' ? 'too_large' : 'failed'
    }
    st.done[i] = r.att.file_id
  }
  return 'ok'
}

/** 放弃没传完的上传会话（用户取消）：让 Core 清掉已收到的半截文件 */
export function cancelUploads(c: CoreClient, ids: (string | undefined)[]): Promise<boolean[]> {
  return Promise.all(ids.map((u) => (u ? cancelUploadSession(c, u) : Promise.resolve(false))))
}
