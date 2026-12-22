// 设置 › 关于版本行右边的那个动作（specs/settings-structure.md §6.3）：有要点的动作就给按钮（检查更新 / 安装更新），
// 没有就只出一句话（正在检查 / 下载中 / 没有更新服务）。判断与文案在 lib/aboutUpdate，这里只决定按钮还是文字。
import { updateAction } from '../lib/aboutUpdate'
import type { UpdateStatus } from '../lib/bridge'

export function AboutUpdateAction({ u }: { u: UpdateStatus }) {
  const a = updateAction(u)
  return a.run ? <button className="btn ghost sm set-action" onClick={a.run}>{a.label}</button> : <span className="set-val">{a.label}</span>
}
