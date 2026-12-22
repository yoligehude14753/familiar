// 静态 soul 形象（B:soul-avatar）：Icon.tsx 是生成文件，会 re-export 这里，所以保留。顶部 live 形象只在 TopBar 挂，不走这里。
import { SoulAvatar } from './soul/SoulAvatar'

/** 只画 idle 静态姿态；需要跟着 soul.state 动的形象请直接用 TopBar 的挂载点，不要在这里传 live。 */
export function Avatar({ size = 'md', live = false, onTap }: { size?: 'sm' | 'md' | 'lg'; live?: boolean; onTap?: () => void }) {
  const px = size === 'sm' ? 28 : size === 'lg' ? 56 : 40
  return <SoulAvatar size={px} live={live} onTap={onTap} className="avatar" />
}
