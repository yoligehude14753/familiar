// 互装建议（电脑端，Core home.install_hint）：设备表里没有装了 App 的手机时，首屏和动态页顶部一张小卡「把 Familiar 装到手机上」（主按钮 +「不用了」，T-109），
// 按钮直接打开「设置 › 设备 › 添加手机」那个二维码弹窗；关掉记在 Core，换台电脑也不再出。浏览器在手机上打开的不出（deviceFamily）。
import { lazy, Suspense, useState } from 'react'
import { useCore, useQuery } from '../lib/core'
import { deviceFamily } from '../lib/client'
import { INSTALL_HINT_EVENTS, hidden, hintWant, type InstallHint } from '../lib/installHint'
import { Icon } from './Icon'
import { t } from '../lib/i18n'
import { ccText, useClientConfig } from '../lib/clientConfig'
import { tourOwnsPhoneCard, useTour } from '../lib/onboarding'

/** 首屏（空的主聊天）和动态页顶部各放一张；老用户主聊天不空也能在动态页看到 */
// 二维码弹窗在设备页里（带整页依赖）：点开才加载，不进首屏
const AddPhone = lazy(() => import('../pages/Devices').then((m) => ({ default: m.AddPhone })))

export function InstallPhoneHint({ className = '' }: { className?: string }) {
  // WP-3（复审 6）：导览自己的扫码卡（pages/Chat.tsx 的 TourPhoneCard）接管这件事期间 —— 以及用户已经点掉过它之后 ——
  // 这张旧卡一律不出，否则第一条助手回复一到，两张「装到手机上」会同时挂在主聊天顶部。
  const tour = useTour()
  if (tourOwnsPhoneCard(tour)) return null
  if (hintWant(deviceFamily()) !== 'phone') return null
  return <PhoneHint className={className} />
}

function PhoneHint({ className }: { className: string }) {
  useClientConfig()  // 下发的文案改了跟着重画
  const c = useCore()
  const { data, setData } = useQuery<InstallHint>('home.install_hint', { want: 'phone' }, INSTALL_HINT_EVENTS)
  const devs = useQuery<{ this_node_id: string | null; devices: { node_id: string }[] }>('devices.list', {}, ['devices.updated']).data
  const [open, setOpen] = useState(false)
  // 打开二维码时已有的设备：新接入的那台不在里面，AddPhone 据此提示「手机已接入」并关掉
  const known = [...(devs?.devices ?? []).map((d) => d.node_id), ...(devs?.this_node_id ? [devs.this_node_id] : [])]
  const dialog = open && <Suspense fallback={null}><AddPhone known={known} onClose={() => setOpen(false)} /></Suspense>
  if (!data?.show) return dialog || null
  const dismiss = () => {
    setData(hidden(data))
    c.request<InstallHint>('home.install_hint.dismiss', { want: 'phone' }).then(setData).catch(() => setData(data))
  }
  return (
    <div className={'fs-doing fs-hint ' + className}>
      <span className="t-card-title">{ccText('install_hint.phone.title', t('把 Familiar 装到手机上'))}</span>
      <div className="t-caption fs-doing-progress">{ccText('install_hint.phone.body', t('装到手机上，它能看通知和短信、替你在 App 里办事，出门也能随时找它。'))}</div>
      <div className="fs-hint-actions">
        <button type="button" className="btn sm primary" onClick={() => setOpen(true)}><Icon name="phone" size={16} />{t('扫码装到手机')}</button>
        <button type="button" className="btn sm ghost" onClick={dismiss}>{t('不用了')}</button>
      </div>
      {dialog}
    </div>
  )
}
