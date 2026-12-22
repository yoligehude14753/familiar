// 设置 › 备份与重置 › 法律与隐私（Q6：静态入口，不弹窗、不要求勾选）。只写事实陈述，不写「同意」。
// 放在 lib：页面（pages/Legal.tsx）渲染、test/legal.test.ts 查段落齐全。
import { t } from './i18n'

export type LegalPart = { title: string; body: string }

/** 四段：数据放哪里、会发到哪里、AI 可能出错、开源许可。每段标题 + 一段话（不超过 2 句，长说明不放这里） */
export const legalParts = (): LegalPart[] => [
  { title: t('你的数据放在哪'), body: t('聊天、记忆和文件存在你自己的电脑上，这个界面本身不保存它们。') },
  { title: t('内容会发到哪里'), body: t('你发的内容会交给你选的模型服务来生成回复；通过 Familiar 通道连接时，消息会经通道转发。读取个人数据源和主动功能默认关闭，开启时会再说明一次；生成的分享链接任何拿到的人都能打开。') },
  { title: t('AI 可能出错'), body: t('Familiar 会替你操作、也会在后台做事，但 AI 可能出错，重要的事请自己核对。会花钱、会发给别人、会改动文件的操作，需要你批准才会执行。') },
  { title: t('开源许可'), body: t('Familiar 以 GPL-3.0 许可证开源，使用到的第三方代码和素材见仓库里的 THIRD_PARTY_NOTICES.md。') },
]
