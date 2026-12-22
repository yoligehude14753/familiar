// 引擎自检后五项（Core models.test 第 4–8 项，pam.engine_probe）：输出上限、上下文真实大小、闲置卸载、tool call 后超时取消、提前停止率。
// 都不是必过项；每项 Core 给 state（pass / fail / na / unknown）和一句人话 detail，端上照抄 detail，不自己编原因。Android ModelsScreen 同规则。
import { t } from './i18n'

export const ENGINE_IDS = ['output_limit', 'context', 'idle_unload', 'cancel', 'early_stop'] as const
export type EngineCheckId = (typeof ENGINE_IDS)[number]
export type EngineState = 'pass' | 'fail' | 'na' | 'unknown'

export const ENGINE_LABEL: Record<EngineCheckId, string> = {
  output_limit: t('输出上限'), context: t('上下文真实大小'), idle_unload: t('闲置卸载'), cancel: t('tool call 后超时取消'),
  early_stop: t('提前停止率'),
}

export const isEngineCheck = (id?: string): id is EngineCheckId => !!id && (ENGINE_IDS as readonly string[]).includes(id)

/** 行首标记和右侧小字：通过 ✓；不通过 !（提醒，不挡保存）；不适用 –；没测出 ? */
export function engineMark(state?: string | null, ok?: boolean): { cls: 'ok' | 'warn' | 'skip'; mark: string; word: string } {
  const st = state ?? (ok ? 'pass' : 'fail')
  if (st === 'pass') return { cls: 'ok', mark: '✓', word: '' }
  if (st === 'na') return { cls: 'skip', mark: '–', word: t('不适用') }
  if (st === 'unknown') return { cls: 'skip', mark: '?', word: t('没测出') }
  return { cls: 'warn', mark: '!', word: '' }
}
