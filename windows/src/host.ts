/** 窗口当前显示的入口；导航、权限、桥消息都按它的 origin 校验。没有出厂入口（entry.ts startUrl） */
let current = ''

export const hostUrl = (): string => current
export const setHostUrl = (url: string): void => { current = url }
