// 视频成果原地播放（docs/design/inline-video.md）的纯逻辑：哪些文件内嵌播放、聊天里一条消息的「成片 vs 过程文件」怎么分。
// 播放器本体在 components/InlineVideo.tsx；这里不碰 DOM，Android（ChatMessage.kt InlineVideoLogic）用同一套规则。

/** 浏览器 / WebView / 系统播放器都能直接播的容器；mkv、avi 等维持原来的文件卡（预览页 / 下载） */
export const INLINE_VIDEO_EXT = /^(mp4|m4v|mov|webm)$/

type FileData = { ext?: string; name?: string; path?: string; type?: string; kind?: string; viewer?: string; artifact_id?: string; file_id?: string; url?: string; count?: number }

const extOf = (d: FileData) => {
  const e = (d.ext || '').toLowerCase()
  if (e) return e
  const base = (d.name || d.path || '').split('/').pop() || ''
  const i = base.lastIndexOf('.')
  return i > 0 ? base.slice(i + 1).toLowerCase() : ''
}

/** 这份文件数据是不是能内嵌播放的视频（要有地址可取：artifact_id / file_id / url 之一） */
export const isInlineVideo = (d?: FileData | null): boolean => !!d && INLINE_VIDEO_EXT.test(extOf(d)) && !!(d.artifact_id || d.file_id || d.url)

type Card = { kind: string; data?: any }
/** 一条消息里的成片：kind=file 且是可内嵌视频 */
export const isVideoCard = (p: Card): boolean => p.kind === 'file' && isInlineVideo(p.data)

/** 一条消息有成片时，其余的文件卡（scan.json、plan、verify、署名、README、接触表 jpg、docx、清单卡…）都是过程文件，收进一行「过程文件 N 个」。
 *  只看「这条消息里有没有成片」，不按文件名猜；纯 image 卡（模型画的图）、选项卡等不是文件卡，原样留着。没有成片就什么都不折叠。 */
export function splitProcess<T extends Card>(ps: T[]): { keep: T[]; fold: T[] } {
  if (!ps.some(isVideoCard)) return { keep: ps, fold: [] }
  const keep: T[] = [], fold: T[] = []
  for (const p of ps) (p.kind === 'file' && !isVideoCard(p) ? fold : keep).push(p)
  return { keep, fold }
}

/** 折叠行上的数字：清单卡（viewer=bundle，「另外 n 个文件」）按它背后的个数算，其余一张一个 */
export const foldCount = (fold: Card[]): number => fold.reduce((n, p) => n + (p.data?.viewer === 'bundle' ? Math.max(1, Number(p.data?.count) || 1) : 1), 0)
