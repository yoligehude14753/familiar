// 无团队版（VITE_GROUP=0）碰到**团队邀请**（familiar://invite#… 落到 H5 的 #invite= / ?invite=）时的那一页：固定文案 + 一个「返回首页」。
// 只有团队邀请走这里；`#join=` 是把浏览器加入一台 Core 的配对入口（core 能力，不属于 Group），两档都照旧兑换。
// 契约（各端共用）：标题「这个 Familiar 版本没有团队功能」、说明「当前版本只做个人使用；如需团队协作，请安装团队版」、按钮「返回首页」。
// 这里只画界面：不发 RPC、不建 WebSocket、不写 join 失败日志、不弹 toast；地址栏的 hash 在进来之前已经擦掉（lib/groupJoin.ts）。
// 结构照 components/ui.tsx 的 ModuleOff（同样是一页说明 + 一个按钮），并且不 import 任何重组件，服务端渲染单测能直接跑。
import { GROUP_DISABLED_KEY, groupDisabledText } from '../lib/groupDisabled'

export function NoGroupJoin({ onBack }: { onBack?: () => void }) {
  return (
    <div className="page-inner nogroup-join">
      <div className="empty" role="status">
        <div className="t-card-title">{groupDisabledText(GROUP_DISABLED_KEY.title)}</div>
        <div className="t-body empty-text">{groupDisabledText(GROUP_DISABLED_KEY.body)}</div>
        <div className="empty-act">
          <button className="btn primary" onClick={onBack}>{groupDisabledText(GROUP_DISABLED_KEY.back)}</button>
        </div>
      </div>
    </div>
  )
}
