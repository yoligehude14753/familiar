// 无团队版（VITE_GROUP=0）碰到团队邀请时那三句固定文案：key 各端统一（变体契约），中文原文是 web 的 i18n key（en 构建由 i18n 插件
// 按 src/i18n/en.ts 换成英文），所以这里保留 t('中文') 的字面量写法，别改成变量间接调用 —— 构建期换不掉。
// 用到的地方只有两处：components/NoGroupJoin.tsx（页面本体）与它自己的单测。
import { t } from './i18n'

/** 各端共用的 key（Android / iOS / macOS / Web 同一份契约，改这里等于改契约） */
export const GROUP_DISABLED_KEY = {
  title: 'group.disabled.title',
  body: 'group.disabled.body',
  back: 'group.disabled.back',
} as const

export type GroupDisabledKey = (typeof GROUP_DISABLED_KEY)[keyof typeof GROUP_DISABLED_KEY]

/** key → 当前构建语言的文案 */
const TEXT: Record<GroupDisabledKey, string> = {
  'group.disabled.title': t('这个 Familiar 版本没有团队功能'),
  'group.disabled.body': t('当前版本只做个人使用；如需团队协作，请安装团队版'),
  'group.disabled.back': t('返回首页'),
}

export const groupDisabledText = (k: GroupDisabledKey): string => TEXT[k]
