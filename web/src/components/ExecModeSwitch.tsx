// 聊天框和设置共用的 Agent 执行权限菜单。
// 由 Composer 或 Permissions 渲染，使用当前 Core 的权限状态。
// 复用 Menu 和 Dialog 的键盘导航、焦点管理与弹层定位。
import { useEffect, useRef, useState } from 'react'
import { useCoreMaybe } from '../lib/core'
import { EXEC_MODES, EXEC_MODE_LABEL, fullModeConfirmed, fullModeKey, retryExecMode, setExecMode, useExecMode, type ExecMode } from '../lib/execMode'
import { t } from '../lib/i18n'
import { Dialog, Menu, toast } from './ui'
import './ExecModeSwitch.css'

export function ExecModeSwitch({ settings = false }: { settings?: boolean }) {
  const c = useCoreMaybe()
  const st = useExecMode(c)
  const [confirming, setConfirming] = useState<string | null | undefined>(undefined)
  const wrap = useRef<HTMLDivElement>(null)
  const selection = useRef(0)
  useEffect(() => () => { selection.current++ }, [c])
  if (!c || !st.supported) return null
  const key = fullModeKey(c)
  const title = t('默认 Agent 执行权限')
  const pick = async (mode: ExecMode, confirmed = false) => {
    const id = ++selection.current
    setConfirming(undefined)
    if (!st.mode || st.saving || st.mode === mode) return
    if (key !== fullModeKey(c)) { void retryExecMode(c); return }
    if (mode === 'full' && !confirmed) {
      const remembered = await fullModeConfirmed(key)
      if (selection.current !== id || key !== fullModeKey(c)) return
      if (!remembered) { setConfirming(key); return }
    }
    const ok = await setExecMode(c, mode, confirmed ? key : undefined, () => {
      toast(t('已开启完全权限，但未能保存确认记录，下次开启时需再次确认。'), { tone: 'bad' })
    })
    if (!ok) toast(t('权限切换失败，请重试'), { tone: 'bad' })
  }
  const label = st.saving ? t('正在切换…') : st.mode ? EXEC_MODE_LABEL[st.mode] : st.failed ? t('重试读取权限') : t('正在读取执行模式…')
  const control = (
    <div ref={wrap} className="exec-mode-wrap" data-state={st.mode ? 'ready' : st.failed ? 'unavailable' : 'loading'}>
      {st.mode ? (
        <Menu label={`${title} · ${label}`} text={label} icon="expand" btnClass={'exec-mode-trigger' + (st.mode === 'full' ? ' full' : '')}
          // 在聊天输入框里向上翻转时，菜单底落在整个输入框上沿：编辑区首行和操作栏都不被盖住。
          // 设置页不在 .composer 里，返回 null 走原来的 trigger 基准。
          above={() => wrap.current?.closest('.composer')?.getBoundingClientRect().top ?? null}
          items={st.saving ? [] : EXEC_MODES.map(mode => ({ label: EXEC_MODE_LABEL[mode], checked: st.mode === mode,
            radio: true, danger: mode === 'full', onSelect: () => void pick(mode) }))} />
      ) : (
        <button type="button" className="exec-mode-trigger" disabled={!st.failed} onClick={() => void retryExecMode(c)}>{label}</button>
      )}
      {confirming !== undefined && confirming === key && st.mode !== 'full' && (
        <Dialog title={t('开启完全权限？')} onClose={() => setConfirming(undefined)}>
          <p className="t-body exec-mode-warning">{t('Agent 将能读写工作区以外的文件并执行命令，可能造成数据丢失。软件权限、凭据保护和对外发送、付款审批仍然生效。')}</p>
          <div className="row exec-mode-actions">
            <button type="button" className="btn" data-autofocus onClick={() => setConfirming(undefined)}>{t('取消')}</button>
            <button type="button" className="btn danger" onClick={() => void pick('full', true)}>{t('开启完全权限')}</button>
          </div>
        </Dialog>
      )}
    </div>
  )
  if (!settings) return control
  return (
    <section className="list-rows sq set-group">
      <div className="set-row perm-row">
        <span className="grow perm-text">
          <span className="t-body perm-name">{title}</span>
          <span className="t-caption">{t('控制 Agent 可以读写的文件和执行的命令。')}</span>
        </span>
        {control}
      </div>
    </section>
  )
}
