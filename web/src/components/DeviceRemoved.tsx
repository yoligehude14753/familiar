// §7.4 这台设备已被移除：整屏说明 + 「重新连接」（带 rejoin 登录）。
// 为什么单独一个文件：App.tsx / main.tsx 都要在启动期判断「已被移除」，但那一屏只用到 PageState + toast + OtherEntry。
// 以前它挂在 pages/Devices.tsx 里，entry 静态 import 一个函数就把整页设备管理（列表 / 添加手机 / 中继 / 授权明细 / PhoneTasks）拉进首屏图，
// 那块是 Devices-*.js 独立 chunk 且被 modulepreload —— 首屏白付十几 KB gzip（E2 首屏预算）。页面自己在 pages/Devices 里 re-export 保持旧引用可用。
import { useState } from 'react'
import { failureReason } from '../lib/client'
import { PageState, toast } from './ui'
import { OtherEntry } from './OtherEntry'
import { t } from '../lib/i18n'

export function DeviceRemoved({ onReconnect }: { onReconnect: () => Promise<unknown> }) {
  const [busy, setBusy] = useState(false)
  const go_ = async () => {
    setBusy(true)
    try { await onReconnect() } catch (e) {
      const why = failureReason(e)
      toast(why === 'lan_only' ? t('这台 Familiar 只允许局域网连接，回到同一个局域网后再试。') : why === 'too_many' ? t('登录尝试太频繁，过几分钟再试。')
        : t('暂时连不上 Familiar，请稍后再试。'), { tone: 'bad' })
    } finally { setBusy(false) }
  }
  // 公网上点「重新连接」转确认码（client.rejoin）；没有别的设备能确认时走「扫码、粘贴加入链接或换个地址」
  return (
    <PageState fill="screen" kind="info" alert graceMs={0} title={t('这台设备已从 Familiar 移除')} text={t('要重新连上，点下面的按钮。')}>
      <button className="btn page-state-btn" disabled={busy} onClick={go_}>{t('重新连接')}</button>
      <OtherEntry lead />
    </PageState>
  )
}
