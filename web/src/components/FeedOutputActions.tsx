// 动态里「做好的结果」那条的两个操作：打开全文（产物页）、回到对话（那条消息）。放在动态卡片底栏里，样子跟底栏其他按钮一致。
import type { FeedUnit } from '../lib/types'
import { backRoute, canOpen } from '../lib/feedOutput'
import { go } from '../lib/core'
import { t } from '../lib/i18n'
import { openArtifact } from '../lib/artifactNav'

export function FeedOutputActions({ u }: { u: FeedUnit }) {
  const c = u.card
  if (!c) return null
  const back = backRoute(c)
  return <>
    {canOpen(c) && <button className="btn ghost sm" onClick={() => openArtifact(c.artifact_id, { title: u.title })}>{t('打开全文')}</button>}
    {back && <button className="btn ghost sm" onClick={() => go(back.page, back.q)}>{t('回到对话')}</button>}
  </>
}
