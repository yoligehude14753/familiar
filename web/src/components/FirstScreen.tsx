// 装完首屏（MVP A3）：主聊天空着时的聊天区（新装、清空对话后都一样）——一句问候 + 固定 3 个一键首问，点了直接发进主聊天（lib/firstScreen.ts）。
// 首次体验（2026-11-11「一上来就有东西」）已经收口：后台动态进度条（home.first_screen.doing）和「把 Familiar 装到手机上」的大卡片都不在这一屏了——
// 进度条会让人盯着等，装 App 卡在第一次打开时最挡路。手机互装建议改成首轮回复之后才浮出（pages/Chat.tsx 的 InstallPhoneHint）。
// 数据陆续进来时 Core 发 home.updated，这里重拉；拉的时候不调模型，不挡首屏。
// 宽和左缘同聊天里的卡片（.card-slot 的 --bubble-max），见 styles.css .first-screen
import { useEvents, useQuery } from '../lib/core'
import { greeting } from '../lib/firstSend'
import { SoulAvatar } from './soul/SoulAvatar'
import { FIRST_SCREEN_EVENTS, shownStarters, type FirstScreenData, type FirstScreenStarter } from '../lib/firstScreen'
import { t } from '../lib/i18n'

export function FirstScreen({ onRun }: { onRun: (s: FirstScreenStarter) => void }) {
  const { data, error, refetch, setData } = useQuery<FirstScreenData>('home.first_screen', {}, FIRST_SCREEN_EVENTS)
  useEvents(['home.updated'], (e) => {
    if ((e.payload as { change?: string } | undefined)?.change === 'first_screen_consumed') {
      setData((d) => (d ? { ...d, starters: [] } : d))
    }
  })
  // 只有三条：上限在 lib/firstScreen.ts 的 STARTERS_SHOWN，这里不留「再看几条」的展开入口
  const starters = shownStarters(data?.starters ?? [])
  return (
    <section className="first-screen" aria-label={t('从这里开始')}>
      <div className="prechat-hello">
        <span className="prechat-fig" aria-hidden="true"><SoulAvatar size={56} idle /></span>
        <h1 className="t-page-title">{greeting(new Date().getHours(), t)}</h1>
        <p className="t-body prechat-lead">{t('有什么能让我帮忙的，直接说就行')}</p>
      </div>
      {starters.length > 0 && <>
        <h2 className="t-caption fs-label">{t('你也可以这样跟我说')}</h2>
        <div className="fs-starters">
          {starters.map((s) => (
            <button key={s.id} type="button" className={'fs-starter' + (s.by === 'fallback' ? ' fallback' : '')} onClick={() => onRun(s)}>
              <span className="fs-text">{s.text}</span>
            </button>
          ))}
        </div>
      </>}
      {!data && error && (
        <p className="t-caption fs-failed" role="status">{t('我这边没加载出来')} <button type="button" className="link-btn" onClick={() => void refetch()}>{t('再试一次')}</button></p>
      )}
    </section>
  )
}
