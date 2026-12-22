// 群信息面板（collab §3.6，照 Grok sand-info-pane 的成员段；布局照 Figma「8b Bot 与群聊」I1/I2）：头像（更换头像 = 上传图片）、群名可改；成员列表每行「移除」；「添加成员」选已有 Bot；「归档群聊」。
// 移除到一个 Bot 都不剩时不发请求，直接提示「群里至少要有一个 Bot」（Core 同样回 group_needs_bot）
import { useState } from 'react'
import { go, useCore } from '../lib/core'
import { t } from '../lib/i18n'
import { useBots, type Group } from '../lib/bots'
import { AvatarPicker, BotAvatar } from './BotAvatar'
import { Icon } from './Icon'
import { Dialog, toast } from './ui'

export function GroupInfo({ group, onClose, onChanged }: { group: Group; onClose: () => void; onChanged: (g: Group) => void }) {
  const c = useCore()
  const bots = useBots()
  const [name, setName] = useState(group.name)
  const [note, setNote] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  const call = async (method: string, params: Record<string, unknown>) => {
    setNote(null)
    try {
      const r = await c.request<{ group: Group }>(method, { group_id: group.group_id, ...params })
      onChanged(r.group)
      return r.group
    } catch (e) {
      const code = (e as { code?: string })?.code
      setNote(code === 'group_needs_bot' ? t('群里至少要有一个 Bot') : t('没改成，稍后再试'))
      return null
    }
  }
  const saveName = () => { if (name.trim() !== group.name) call('groups.update', { name: name.trim() }) }
  const remove = (id: string) => {
    if (group.members.length <= 1) { setNote(t('群里至少要有一个 Bot')); return }
    call('groups.remove_members', { bot_ids: [id] })
  }
  const candidates = (bots.data ?? []).filter((b) => !b.archived && !group.members.some((m) => m.bot_id === b.bot_id))
  const archive = async () => {
    if (await call('groups.archive', {})) { onClose(); go('chat'); toast(t('群聊已归档')) }
  }
  return (
    <Dialog title={t('群信息')} onClose={onClose} side>
      <div className="group-info">
        <AvatarPicker name={group.display_name} avatar={group.avatar} onChange={(a) => call('groups.update', { avatar: a })} />
        <label className="gi-field">
          <span className="t-caption gi-label">{t('群名')}</span>
          <input className="input t-body" value={name} maxLength={60} placeholder={group.display_name} onChange={(e) => setName(e.target.value)} onBlur={saveName}
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); saveName() } }} />
          <span className="t-caption">{t('不填就按成员名字显示')}</span>
        </label>
        <div className="gi-field">
          <span className="t-caption gi-label">{t('成员')}</span>
          {group.members.map((m) => (
            <div key={m.bot_id} className="gi-member">
              <BotAvatar botId={m.bot_id} name={m.name} avatar={m.avatar} size="md" />
              <span className="grow bs-text">
                <span className="t-body ellipsis">{m.name}{m.is_main && <span className="t-caption gi-tag">{t('主 Bot')}</span>}</span>
                {m.label && <span className="t-caption ellipsis">{m.label}</span>}
              </span>
              <button className="link-btn t-body gi-remove" onClick={() => remove(m.bot_id)}>{t('移除')}</button>
            </div>
          ))}
          {adding ? (
            <div className="list-rows sq set-group gi-add">
              {candidates.length ? candidates.map((b) => (
                <button key={b.bot_id} className="set-row gi-member" onClick={async () => { if (await call('groups.add_members', { bot_ids: [b.bot_id] })) setAdding(false) }}>
                  <BotAvatar botId={b.bot_id} name={b.name} avatar={b.avatar} size="sm" /><span className="t-body grow ellipsis">{b.name}</span>
                </button>
              )) : <div className="set-row t-body">{t('没有可以加的 Bot 了，先在设置 › Bot 里新建')}</div>}
            </div>
          ) : <button className="gi-row link-btn t-body" onClick={() => setAdding(true)}><Icon name="plus" />{t('添加成员')}</button>}
          {note && <p className="gi-note t-body" role="alert"><Icon name="warn" size={18} />{note}</p>}
        </div>
        <hr className="sb-sep" />
        {/* 已经归档的群不再画「归档群聊」：归档状态只在群上有一份，恢复走已归档页 / 聊天页顶部那一条 */}
        {!group.archived && <button className="gi-row t-body" onClick={archive}><Icon name="archive" />{t('归档群聊')}</button>}
      </div>
    </Dialog>
  )
}
