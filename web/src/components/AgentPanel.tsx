// 由 TopBar 打开的助手介绍页，复用角色、记忆和定时任务的现有入口。
// 小窝启用时可以直接和角色互动，其他情况下仍显示实时表情。
// 工作状态由外壳提供，身份和日程分别来自 identity.get 和 tasks.list。
import { useId, useLayoutEffect, useRef, useState } from 'react'
import { go, useIdentity, useQuery } from '../lib/core'
import { when } from '../lib/clock'
import { useModule } from '../lib/modules'
import type { Task } from '../lib/types'
import { t } from '../lib/i18n'
import { Dialog } from './ui'
import { Icon } from './Icon'
import { SoulAvatar } from './soul/SoulAvatar'
import { DenAvatar, MiliDen, useDen } from './den/MiliDen'
import { OUTFITS, useWardrobe } from './soul/wardrobe'
import { openMemory } from '../lib/memoryNav'
import { taskName, taskSubtitle } from '../pages/TaskTracking'

export type Activity = 'idle' | 'working' | 'needs_approval'

// IDENTITY 模板的默认介绍无需重复，保留用户自己设的签名。
const defaultTaglines = new Set(['替你把事办了的私人 AI。', 'the personal AI that gets things done for you.', '你的个人助理'])

export function AgentPanel({ onClose, activity, background, pending }: { onClose: () => void; activity: Activity; background: number; pending: number }) {
  const id = useIdentity()
  const tasks = useQuery<{ tasks: Task[] }>('tasks.list', {}, ['tasks.updated'])
  const next = (tasks.data?.tasks ?? []).filter((x) => !x.is_heartbeat && x.enabled !== false && x.state !== 'paused' && x.state !== 'done').slice(0, 3)
  const tagline = id.tagline?.trim()
  const den = useDen()
  const live = useModule('soul')
  const waiting = activity === 'needs_approval' || pending > 0
  const cue = waiting ? 'waiting' : undefined
  const state = waiting ? 'waiting' : activity === 'working' || background > 0 ? 'working' : 'idle'
  const status = pending > 0 ? (pending === 1 ? t('有 1 件事要你批准') : t('有 {0} 件事要你批准', pending))
    : waiting ? t('等你确认')
    : background > 0 ? (background === 1 ? t('正在后台处理 1 件事…') : t('正在后台处理 {0} 件事…', background))
    : activity === 'working' ? t('努力工作中') : t('空闲中')
  const leave = (f: () => void) => { onClose(); f() }
  const file = (f: 'memory' | 'soul' | 'identity' | 'user') => leave(() => f === 'memory' ? openMemory() : openMemory('other', undefined, { f }))
  return (
    <Dialog title={id.name} onClose={onClose} side variant="companion-profile">
      <div className="agent-panel">
        <div className="agp-head">
          <div className="agp-portrait">
            {den ? <DenAvatar size={168} cue={cue} label={id.name} /> : <SoulAvatar size={168} live={live} className="avatar" cue={cue} label={id.name} />}
          </div>
          <h2>{id.name}</h2>
          <div className={`agp-activity ${state}`} role="status">{status}</div>
          {tagline && !defaultTaglines.has(tagline) && tagline !== id.name && tagline !== status && <p className="agp-tagline">{tagline}</p>}
          {den && <MiliDen />}
        </div>
        <Wardrobe />
        <section className="agp-section">
          <h3>{t('记忆与性格')}</h3>
          <Row icon="memory" title={t('记忆')} onClick={() => file('memory')} />
          <Row icon="chat" title={t('说话方式')} onClick={() => file('soul')} />
          <Row icon="assistant" title={t('身份')} onClick={() => file('identity')} />
          <Row icon="user" title={t('关于你')} onClick={() => file('user')} />
        </section>
        {next.length > 0 && <section className="agp-section">
          <h3>{t('接下来')}</h3>
          {next.map((x) => <Row key={x.job_id} icon="clock" title={taskName(x)} sub={x.state === 'running' ? taskSubtitle(x) : when(x.next_run_at) || taskSubtitle(x)} onClick={() => leave(() => go('goals', { job: x.job_id }))} />)}
          <Row icon="calendar" title={t('全部定时任务')} onClick={() => leave(() => go('goals', { v: 'tracking' }))} />
        </section>}
      </div>
    </Dialog>
  )
}

const outfitNames: Record<typeof OUTFITS[number], string> = {
  '00-white': t('原味白壳'), '01-bare': t('取下蛋壳'), '02-dots': t('彩虹波点'),
  '03-sprinkles': t('彩糖针'), '04-gingham': t('春日方格'), '05-stars': t('四色星星'),
  '06-plaid': t('糖果斜格'), '07-crayon': t('蜡笔星空'), '08-monochrome': t('黑白波点'),
  '09-stickers': t('星光贴纸'), '10-leopard': t('焦糖豹纹'), '11-christmas': t('圣诞菱格'),
  '12-new-year': t('新年金浪'),
}

const moodLabels = {
  idle: t('悠闲自在'), happy: t('今天很开心'), thinking: t('有点好奇'), playful: t('想玩一会儿'),
  proud: t('有点小得意'), sleepy: t('想打个盹'), excited: t('兴致勃勃'), listening: t('想听你说说'),
  surprised: t('满心惊喜'), working: t('干劲十足'), concerned: t('有点牵挂'), sad: t('想静一静'),
}

// 脱壳操作单列在最后，键盘顺序与屏幕一致。
const choices = [...OUTFITS.filter(key => key !== '01-bare'), '01-bare'] as const

function Wardrobe() {
  const { outfit, mood, manual, wear, localOnly, saving, error } = useWardrobe()
  const [open, setOpen] = useState(false)
  const grid = useId()
  const closet = useRef<HTMLElement>(null)
  // 打开衣橱和切换造型时让预览留在视口中。矮屏键盘选衣时保留当前焦点的位置。
  useLayoutEffect(() => {
    if (!open) return
    const sheet = closet.current?.closest<HTMLElement>('.dialog.companion-profile')
    if (!sheet || sheet.scrollTop === 0) return
    const focused = sheet.querySelector<HTMLElement>('.mili-swatch:focus-visible')
    if (focused && focused.getBoundingClientRect().bottom + sheet.scrollTop > sheet.getBoundingClientRect().bottom) return
    sheet.scrollTop = 0
  }, [open, outfit])
  const selected = OUTFITS.find((key) => key === outfit) ?? OUTFITS[0]
  const summary = selected === '01-bare' ? t('今天不穿蛋壳')
    : manual ? t('今天穿 · {0}', outfitNames[selected]) : t('{0} · {1}', moodLabels[mood], outfitNames[selected])
  return (
    <section className="mili-closet" ref={closet}>
      <button type="button" className="mili-closet-toggle" aria-expanded={open} aria-controls={grid} onClick={() => setOpen(!open)}>
        <img alt="" src={`./mili/swatch/${selected}.webp`} />
        <span className="mili-outfit">
          <strong>{t('蛋壳衣橱')}</strong>
          <span aria-live="polite" aria-busy={saving}>{summary}</span>
        </span>
        <span className="mili-change">{open ? t('收起') : t('换装')}<Icon name="expand" size={15} /></span>
      </button>
      <div id={grid} hidden={!open}>
        {open && <div className="mili-choices" role="group" aria-label={t('蛋壳衣橱')}>
          {choices.map((key) => (
            <button type="button" className="mili-swatch" key={key} data-outfit={key} aria-pressed={selected === key} onClick={() => wear(key)}>
              <img alt="" src={`./mili/swatch/${key}.webp`} />
              <span>{outfitNames[key]}</span>
              {selected === key && <i><Icon name="check" size={13} /></i>}
            </button>
          ))}
        </div>}
        <p className="mili-note">{t('每天按心情换一套。你选的会穿到今天结束。')}</p>
      </div>
      {localOnly && <p className="mili-note">{t('仅保存在这台设备上')}</p>}
      {error && <p className="mili-note" role="alert">{error}</p>}
    </section>
  )
}

function Row({ icon, title, sub, onClick }: { icon: string; title: string; sub?: string; onClick: () => void }) {
  return (
    <button type="button" className="agp-row" onClick={onClick}>
      <Icon name={icon} size={20} />
      <span><span className={sub ? 'agp-task' : undefined}>{title}</span>{sub && <span className="t-caption">{sub}</span>}</span>
      <Icon name="chev" size={16} />
    </button>
  )
}
