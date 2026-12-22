import { t } from '../lib/i18n'
import { QR_QUIET, qrModel } from '../lib/qrLayout'

/** 文本画成二维码（SVG，黑码白底、4 模块留白、每模块整数像素，版面见 lib/qrLayout）；dim = 过期（40% 透明）；text 为空时是「QR」占位 */
export function Qr({ text, size = 240, dim }: { text?: string | null; size?: number; dim?: boolean }) {
  if (!text) return <div className={`qr qr-empty ${dim ? 'dim' : ''}`} style={{ width: size, height: size }} aria-hidden><span className="t-body">QR</span></div>
  const m = qrModel(text, size)
  const o = QR_QUIET
  return (
    <svg className={`qr ${dim ? 'dim' : ''}`} width={m.side} height={m.side} viewBox={`0 0 ${m.n + 2 * o} ${m.n + 2 * o}`} shapeRendering="crispEdges" role="img" aria-label={t('二维码')}>
      <rect width={m.n + 2 * o} height={m.n + 2 * o} fill="#fff" /><path d={m.dark.map(([c, r]) => `M${c + o} ${r + o}h1v1h-1z`).join('')} fill="#000" />
    </svg>
  )
}
