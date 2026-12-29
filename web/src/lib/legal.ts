// 设置 › 备份与重置 › 法律与隐私（Q6：静态入口，不弹窗、不要求勾选）。只写事实陈述，不写「同意」。
// 放在 lib：页面（pages/Legal.tsx）渲染、test/settingsIA.test.ts 查段落齐全。
import { t } from './i18n'

export type LegalPart = { title: string; body: string }

/** 四段：数据存储、传输、分享和开源许可。每段标题 + 一段话（不超过 2 句，长说明不放这里） */
export const legalParts = (): LegalPart[] => [
  { title: t('你的数据放在哪'), body: t('聊天、记忆和文件保存在你自己的电脑上。') },
  { title: t('内容会发到哪里'), body: t('你选择的模型服务会收到生成回复所需的内容。使用 Familiar 通道时，消息经该通道转发。') },
  { title: t('分享链接的访问权限'), body: t('任何拿到分享链接的人都能打开链接中的内容。') },
  { title: t('开源许可'), body: t('Familiar 使用 GPL-3.0 许可证。第三方代码和素材的许可见随附的开源许可声明。') },
]
