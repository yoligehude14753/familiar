// 助理在聊天里替你开关功能（T-325）的卡上文案：确认卡（approval card.kind = module，D11–D16）和结果卡（presentation module_switch，D17–D20）。
// Core 只给 id / name / on / summary / experimental / also，话由端上按语言拼；Android ModuleSwitchText 同一套。
import { t } from './i18n'

export type ModuleRef = { id: string; name: string }
export type ModuleAsk = { id: string; name: string; on: boolean; summary?: string; experimental?: boolean; also?: ModuleRef[] }
export type ModuleResult = { id: string; name: string; on: boolean; also?: ModuleRef[] }

const names = (xs?: ModuleRef[]) => (xs || []).map((x) => x.name).filter(Boolean).join(t('、'))

/** 确认卡：标题 / 它做什么 / 会带来什么 / 本次只改什么 / 主按钮（一张卡只有一个主按钮，另一个是「先不」） */
export function askView(c: ModuleAsk): { title: string; lead: string; effect: string; scope: string } {
  const also = names(c.also)
  if (c.on) {
    return {
      title: t('打开「{0}」？', c.name),
      lead: c.summary || '',
      effect: also ? t('一并打开：{0}', also) : '',
      scope: also ? t('本次打开{0}和它需要的{1}，不打开其他实验项。', c.name, also) : t('本次打开{0}，不打开其他实验项。', c.name),
    }
  }
  const title = t('关掉「{0}」？', c.name)
  if (c.id === 'ingest') {
    return { title, lead: also ? t('一并关掉：{0}', also) : c.summary || '', effect: t('关着期间手机和电脑上的新内容不会读，之后再打开也不补读。'),
      scope: t('已经读到的都保留。相关工作立即停下。') }
  }
  if (c.id === 'proactive') {
    return { title, lead: t('mili 自己建的跟进和目标会暂停，不会删掉。'), effect: t('你要的提醒，以及模型坏了、来源断了这类提示照常发。'),
      scope: t('本次只关闭主动消息，不删除已有记录。') }
  }
  return { title, lead: c.summary || '', effect: also ? t('一并关掉：{0}', also) : '', scope: t('数据都保留。') }
}

/** 实验项多一句「不在支持范围内」（switch-experiment） */
export const experimentNote = (c: ModuleAsk) => (c.on && c.experimental ? t('这个功能不在支持范围内，可能不完整。') : '')

/** 确认卡决定后收成的一行 */
export function askDecided(c: ModuleAsk, status: string): string {
  if (status === 'approved') return c.on ? t('已打开「{0}」', c.name) : t('已关掉「{0}」', c.name)
  if (status === 'timed_out') return t('已过期，没改')
  if (status === 'denied') return t('没改')
  return ''
}

/** 结果卡的一行：改完 / 撤销后 / 撤销失败 */
export function resultText(d: ModuleResult, undone: boolean, failed = false): string {
  if (failed) return t('没改成，稍后再试')
  if (undone) return t('已撤销')
  const also = names(d.also)
  if (d.on) return also ? t('已打开「{0}」，一并打开：{1}', d.name, also) : t('已打开「{0}」', d.name)
  return also ? t('已关掉「{0}」，一并关掉：{1}。数据都保留。', d.name, also) : t('已关掉「{0}」，数据都保留。', d.name)
}
