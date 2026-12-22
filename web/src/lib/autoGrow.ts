// 主聊天与连接中的草稿共用。仅在原文末尾追加时沿用当前高度，避免输入法逐键重排消息列表。
// 替换（即使字数增加）、删除和宽度变化都会改变折行，必须从单行重新测量。
import { useLayoutEffect, useRef } from 'react'

export type Grows = { scrollHeight: number; clientHeight: number; style: { height: string } }

export function autoGrow(el: Grows, text: string, previous?: string) {
  if (previous === undefined || !text.startsWith(previous)) el.style.height = 'auto'
  else if (el.scrollHeight <= el.clientHeight) return
  const h = el.scrollHeight + 'px'
  if (el.style.height !== h) el.style.height = h
}

export function useAutoGrow(text: string) {
  const ref = useRef<HTMLTextAreaElement>(null)
  const previous = useRef<string | undefined>(undefined)
  useLayoutEffect(() => {
    if (ref.current) autoGrow(ref.current, text, previous.current)
    previous.current = text
  }, [text])
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    let width = el.clientWidth
    const resize = new ResizeObserver(() => {
      if (el.clientWidth === width) return
      width = el.clientWidth
      autoGrow(el, el.value)
    })
    resize.observe(el)
    return () => resize.disconnect()
  }, [])
  return ref
}
