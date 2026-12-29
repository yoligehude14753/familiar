// 「朋友分享了算力给你」落地页（FirstOpen ShareFirst）上写的话：算力链接是哪条、有没有核对过、下一步做什么。纯函数，测试：web/test/shareLanding.test.ts
// 背景（线上网页冒烟 B3 / P0-2）：网页以前没法在装本机服务之前核对算力链接，任何格式对的算力链接都会进这一页。现在浏览器支持 WebCrypto 的 Ed25519 时，
// 页面自己带设备签名问分享通道（lib/shareWebCheck.ts，通道只对 /share/peek 开了 CORS）：算力链接不能用就当场说原因（ShareFirst 的 bad 状态）；
// 浏览器不支持 / 连不上 / 通道还没发带跨域的版本时仍然没核对过——页面要明说「还没核对」，不能让人以为已经通过；也要说清下一步，别让人停在原地。
import { lang, t } from './i18n'
import { shortCode } from './shareCode'
import type { LocalCoreOffer } from './noServer'

/** 预检结果：none 没有预检能力（网页、旧壳）；checking 正在问；ok 壳已核对通过；bad 不能用（页面另有整页说明） */
export type LandingCheck = 'none' | 'checking' | 'ok' | 'bad'

export interface Landing {
  /** 「算力链接 FAMILIAR-XXXX-…-XXXX」；没有暂存算力链接时为空 */
  codeLine: string
  /** 核对状态：只有「没核对过」才有这一句，核对过 / 正在核对 / 不能用时为空 */
  status: string
  /** 下一步；壳里能直接装的由 RunHere 自己说，这里为空 */
  next: string
}

/** 手机（Android 壳 / 手机浏览器）：装不了本机服务，只能先去电脑上完成配置（同 FirstOpen isPhone） */
export function landing(o: { code: string | null; check: LandingCheck; offer: LocalCoreOffer; phone: boolean }): Landing {
  const codeLine = o.code ? t('算力链接 {0}', shortCode(o.code)) : ''
  const status = o.check === 'none' && o.offer.k !== 'run-here' ? t('装好 Familiar 后会核对这条算力链接。') : ''
  let next = ''
  if (o.phone) next = t('请先在电脑上打开 Familiar 完成配置，再用这个算力链接。')
  else if (o.offer.k === 'download') next = t('下一步：下载并安装电脑版 Familiar。点下载时会顺手复制这个算力链接，装好打开就能认出来。')
  else if (o.offer.k === 'linux') next = lang === 'en'
    ? 'If you don’t have the Familiar app, open this link on a Mac or Windows PC, or select “I have my own server” to set up an Agent Computer.'
    : '如果没有 Familiar 客户端，请在 Mac 或 Windows 上打开算力链接，或点「我有自己的服务器」设置 Agent Computer。'
  return { codeLine, status, next }
}
