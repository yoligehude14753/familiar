// 点子：列表页已并进目标页「主动发现」的「建议」栏（FAMILIAR-主动性设计 §7），#/ideas 只剩详情 #/ideas?i=<idea_id>；
// 旧入口（书签、通知、旧版本存的链接）落到 #/ideas 时换成主动发现二级页 #/goals?v=discovery。
import { useEffect } from 'react'
import { replaceRoute, useRoute } from '../lib/core'
import { DISCOVERY_ROUTE } from '../lib/goalsPage'
import { IdeaDetail } from './IdeaDetail'

export function Ideas() {
  const id = useRoute().q.get('i')
  useEffect(() => { if (!id) replaceRoute('goals', DISCOVERY_ROUTE) }, [id])
  return id ? <IdeaDetail key={id} id={id} /> : null
}
