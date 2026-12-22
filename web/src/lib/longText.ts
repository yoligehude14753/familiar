// 超长文字转成 txt 附件（纯逻辑，单测用）：粘贴或发送时正文超过 ATTACH_FROM 字就不当正文发，改成附件条里的一个 txt。
// 门槛与 Android ui/LongText.kt 一致（15000，按 UTF-16 长度）：Core 的正文上限是 60000 字（CONTRACT chat.stream，超过回 text_too_long），
// 而文本附件 Core 只给模型一行说明、要再读文件，短一些的长文直接当正文更直接。
import { MAX_COUNT } from './attach'
import { t as tr } from './i18n'

export const ATTACH_FROM = 15_000

export const shouldAttach = (text: string | null | undefined) => !!text && text.length > ATTACH_FROM

/** 要不要转附件：这个输入框收附件（群聊不收）且附件条没满；否则文字照原样走，真超上限时由 Core 的 text_too_long 提示 */
export const wantsAttach = (text: string | null | undefined, canAttach: boolean, draftCount: number) => canAttach && draftCount < MAX_COUNT && shouldAttach(text)

/** 附件文件名：pasted-text-<时刻>.txt / typed-text-<时刻>.txt */
export const fileName = (from: 'pasted' | 'typed', now = Date.now()) => `${from}-text-${now}.txt`

export const toFile = (text: string, from: 'pasted' | 'typed', now = Date.now()) => new File([text], fileName(from, now), { type: 'text/plain' })

export const attachNote = (from: 'pasted' | 'typed') => (from === 'pasted' ? tr('文字太长，已作为文本文件附上') : tr('文字太长，已转成文本文件附上，传完再点发送'))
