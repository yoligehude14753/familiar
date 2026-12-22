// 二维码怎么画（web 设备页「添加手机或电脑」）：编码 + 版面。纯函数，单测 test/qrLayout.test.ts。
// 手机摄像头扫屏幕靠的是「一个模块有几个像素」：留白够（QR 规范 4 模块）、每个模块是整数个屏幕像素（否则边缘被缩放抹糊）、
// 黑码白底（不跟深色主题反色——很多扫描库不认反色码）。size 是想要的边长上限，实际边长 = 整数像素 × 总模块数，不会超过 size 太多。
import qrcode from 'qrcode-generator'

export const QR_QUIET = 4          // 留白模块数（规范最低值）
export const QR_MIN_PX = 3         // 每个模块至少 3 个 CSS 像素；放不下就超出 size，不缩小
export const QR_LEVEL = 'M' as const // 实测（报告 扫码识别-生成端.md）：屏幕反光斑下 L 一遇到遮挡就全灭，M/Q 还能解；载荷已缩短到版本 13，不再靠降纠错省模块

export type QrModel = { n: number; px: number; side: number; dark: [number, number][] }

export function qrModel(text: string, size: number): QrModel {
  const qr = qrcode(0, QR_LEVEL)
  qr.addData(text)
  qr.make()
  const n = qr.getModuleCount()
  const px = Math.max(QR_MIN_PX, Math.floor(size / (n + 2 * QR_QUIET)))
  const dark: [number, number][] = []
  for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) if (qr.isDark(r, c)) dark.push([c, r])
  return { n, px, side: px * (n + 2 * QR_QUIET), dark }
}
