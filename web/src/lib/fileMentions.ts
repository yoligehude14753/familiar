// 回复正文里提到的本会话文件变成可点的芯片（只认会话里出过文件卡的产物）：「存成了 `notes/清单.md`」「见 清单.md」都能点开预览。
// 纯函数（不碰 DOM / DOMPurify，node 单测可直接 import）。用法：markFiles(markdown, paths) 先给裸文件名加反引号，md() 之后 chipFiles(html, paths)
// 出处：nanoMuse web/src/components/Markdown.tsx `matchFile` / `markFiles`（GPL-3.0-or-later，commit f86708a）；chipFiles 为本仓库补的 HTML 一步
import { createContext } from 'react'

/** 会话里出过的文件卡（Chat 线程按消息的 file 卡收集，ChatMarkdown 读） */
export interface FileRef { path: string; artifact_id: string; title?: string; ext?: string; viewer?: string; pages?: number; page_unit?: string }
export const FilesCtx = createContext<FileRef[]>([])

/** text 指的是 files 里的哪一个：完整路径、唯一的路径后缀、或唯一的文件名；认不准返回 null（.bak 之类不会撞上真文件） */
export function matchFile(text: string, files: readonly string[]): string | null {
  const t = text.trim().replace(/^\.?\//, '')
  if (!t || files.length === 0) return null
  if (files.includes(t)) return t
  const suffix = files.filter((f) => f.endsWith(`/${t}`))
  return suffix.length === 1 ? suffix[0] : null
}

const escapeRe = (s: string) => s.replace(/[.*+?^${}()|[\]\\/-]/g, '\\$&')

/** 裸提到的文件名加上反引号，和 `清单.md` 一样变芯片；代码块、行内代码、链接、HTML 里的不动；文件名对不上唯一一个文件时不加 */
export function markFiles(text: string, files: readonly string[]): string {
  if (!text || files.length === 0) return text
  const names = new Set<string>(files)
  for (const f of files) {
    const base = f.slice(f.lastIndexOf('/') + 1)
    if (base.includes('.') && matchFile(base, files) === f) names.add(base)
  }
  // 长的先配：路径优先于路径里的文件名
  const alts = [...names].sort((a, b) => b.length - a.length).map(escapeRe)
  const mention = new RegExp(`(?<![\\w./\\\\-])(${alts.join('|')})(?![\\w/-]|\\.\\w)`, 'g')
  const untouched = /(```[\s\S]*?```|`[^`\n]*`|\[[^\]]*\]\([^)]*\)|<[^>]*>)/
  return text.split(untouched).map((part, i) => (i % 2 === 1 ? part : part.replace(mention, '`$1`'))).join('')
}

const unesc = (s: string) => s.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&')

/** md() 输出里的行内代码（不是代码块）对得上文件的，加 md-file 类和按钮语义；只加固定属性，不引入新内容 */
export function chipFiles(html: string, files: readonly string[]): string {
  if (files.length === 0) return html
  return html.replace(/(<pre>)?<code>([^<\n]*)<\/code>/g, (all, pre, inner) =>
    !pre && matchFile(unesc(inner), files) ? `<code class="md-file" role="button" tabindex="0">${inner}</code>` : all)
}
