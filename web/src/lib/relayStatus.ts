// 设置 › 设备 › 「在外面也能连回电脑」开关下面那行小字（pages/Devices.tsx RemoteAccess）。纯函数，测试直接调。
// 关着 = 不写；开着、本机服务还没连上中继 = 「已打开，正在连接…」；连上 = 「已连上」。
// relay.get 的 connected 变了，Core 发 network.updated（relay_link.py 连上 / 断开时），设备页据此重读，所以这行字会跟着变。
import { t } from './i18n'

export function relayStatusLine(on: boolean, connected: boolean): string {
  if (!on) return ''
  return connected ? t('已连上') : t('已打开，正在连接…')
}
