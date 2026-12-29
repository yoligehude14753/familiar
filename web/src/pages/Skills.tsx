// 技能页（docs/design/skills.md「技能页界面需求」，交 memory-ui，可选）：设置一行「技能」→ #/settings?p=skills。
// skills.list 只给模型能看到的（连同停用的），分四组（自带 / 学到的 = 每日审计写的，含修订 / 你的 = 会话写的和被改过的 / 从灵感库添加的），retired 不显示。
// 每行 ui_title + ui_summary（给用户看的第一人称一句话）、「停用」开关和「删除」（自带的只能停用，删前不确认；DEC-112，T-411，见 lib/skills）。
// 顶上「最近变化」（DEC-113）：skills.changes 的 7 天内新增、改写、淘汰，和升级时另存的那份（带「找回」，T-420）；没有就不显示这一节。
// SKILL.md 正文和 description 是写给 agent 的（工具名、路径、触发说明），不给用户看，所以没有详情页；旧链接 &s=<name> 落到列表。
import { useState } from 'react'
import { useCore, useQuery } from '../lib/core'
import { router } from '../lib/router'
import './skills.css'
import { t } from '../lib/i18n'
import { changeLine, visibleChanges, type KeptSkill, type SkillChange } from '../lib/skillChanges'
import { groupLabel, skillGroup, skillMarks, type Skill, type SkillGroup } from '../lib/skills'
import { userMessage } from '../lib/errors'
import { Icon } from '../components/Icon'
import { ErrorState, Menu, Switch, toast } from '../components/ui'

function Head({ title }: { title: string }) {
  return (
    <div className="cn-head">
      <button className="set-back" aria-label={t('返回')} title={t('返回')} onClick={() => router.back({ page: 'settings' })}><Icon name="back" /></button>
      <h1 className="t-card-title">{title}</h1>
      <span aria-hidden />
    </div>
  )
}

const Skel = () => <div className="list-rows sq set-group" aria-hidden>{[60, 40].map((w, i) => <div key={i} className="mem-row"><i className="skel" style={{ width: w + '%' }} /></div>)}</div>

function Recent({ onRestored }: { onRestored: () => void }) {
  const c = useCore()
  const q = useQuery<{ changes: SkillChange[]; kept: KeptSkill[] }>('skills.changes')
  const [busy, setBusy] = useState('')
  const changes = visibleChanges(q.data?.changes ?? []), kept = q.data?.kept ?? []
  if (!changes.length && !kept.length) return null
  const restore = async (k: KeptSkill) => {
    setBusy(k.local)
    try {
      await c.request('skills.restore_local', { local: k.local })
      toast(t('已找回，在「你的」里'), { tone: 'ok' })
      q.refetch(); onRestored()
    } catch { toast(t('没能找回，稍后再试'), { tone: 'bad' }) }
    finally { setBusy('') }
  }
  return (
    <section aria-label={t('最近变化')}>
      <h2 className="t-section">{t('最近变化')}</h2>
      <div className="list-rows sq set-group">
        {kept.map((k) => (
          <div key={k.local} className="mem-row">
            <span className="grow mem-text"><span className="t-body">{k.title}</span><span className="t-caption mem-sub">{t('升级时另存的你改过的一份')}</span></span>
            <button className="btn ghost sm" onClick={() => restore(k)} disabled={!!busy}>{t('找回')}</button>
          </div>
        ))}
        {changes.map((x) => (
          <div key={`${x.at}:${x.name}:${x.kind}`} className="mem-row">
            <span className="grow mem-text"><span className="t-body">{x.ui_title}</span><span className="t-caption mem-sub">{changeLine(x)}</span></span>
          </div>
        ))}
      </div>
    </section>
  )
}

function SkillRow({ s, busy, onToggle, onDelete }: { s: Skill; busy: boolean; onToggle: (v: boolean) => void; onDelete: () => void }) {
  const marks = skillMarks({ ...s, delisted: false })
  if (s.delisted) marks.push(t('已从灵感库移除，本机仍保留'))
  return (
    <div className="mem-row">
      <span className="grow mem-text">
        <span className="t-body">{s.ui_title}</span>
        {s.ui_summary && s.ui_summary !== s.ui_title && <span className="t-caption mem-sub">{s.ui_summary}</span>}
        {marks.length > 0 && <span className="t-caption mem-sub">{marks.join(' · ')}</span>}
      </span>
      {s.deletable && <Menu label={t('「{0}」的更多操作', s.ui_title)} items={[!busy && { label: t('删除'), danger: true, onSelect: onDelete }]} />}
      <Switch on={s.enabled !== false} label={t('使用：{0}@@skill', s.ui_title)} disabled={busy || !!s.module_off} onChange={onToggle} />
    </div>
  )
}

export function Skills() {
  const c = useCore()
  const q = useQuery<{ skills: Skill[] }>('skills.list', {}, ['skills.updated', 'inspiration.updated'])
  const [busy, setBusy] = useState('')
  const all = (q.data?.skills ?? []).filter((s) => s.status !== 'retired')
  // 学到的 = 每日审计写的，含它给自带 skill 写的修订；你的 = 会话里写的、被人改过的（改过后 learned 变 false）
  const groups: [string, Skill[]][] = (['builtin', 'learned', 'yours', 'inspiration'] as SkillGroup[]).map((g) => [groupLabel(g), all.filter((s) => skillGroup(s) === g)])
  const act = async (s: Skill, method: string, params: Record<string, unknown>, done: string) => {
    setBusy(s.name)
    try { await c.request(method, { name: s.name, ...params }); toast(done, { tone: 'ok' }); await q.refetch() }
    catch (e) { toast(userMessage(e), { tone: 'bad' }) }
    finally { setBusy('') }
  }
  return (
    <div className="page-inner settings cn mem skills-page">
      <Head title={t('技能')} />
      {!q.data && q.loading ? <Skel /> : !q.data && q.error ? <ErrorState page onRetry={() => q.refetch()} />
        : <>
          <Recent onRestored={() => q.refetch()} />
          {!all.length && <p className="t-body mem-muted">{t('还没有内容')}</p>}
          {groups.filter(([, xs]) => xs.length).map(([label, xs]) => (
            <section key={label} aria-label={label}>
              <h2 className="t-section">{label}</h2>
              <div className="list-rows sq set-group">{xs.map((s) => (
                <SkillRow key={s.name} s={s} busy={!!busy}
                  onToggle={(v) => act(s, 'skills.set_enabled', { enabled: v }, v ? t('已启用') : t('已停用'))}
                  onDelete={() => act(s, 'skills.delete', {}, t('已删除'))} />
              ))}</div>
            </section>
          ))}
        </>}
    </div>
  )
}
