// 品牌矢量标（Core brand_marks.py 生成）：圆角底板 + 内联 SVG；art 来自受信任的生成物，
// 生成脚本已禁止 script/外链/事件属性/defs/id/url()，这里不再接触任何外部资源或业务 HTML。
import { brandMark, type BrandKind } from '../lib/brandMarks'

export function BrandMark({ kind, brandId, size = 24, className = '', title }: {
  kind: BrandKind
  brandId?: string | null
  size?: number
  className?: string
  title?: string
}) {
  const mark = brandMark(kind, brandId)
  const style = {
    width: size,
    height: size,
    backgroundColor: mark.color,
    color: mark.light ? '#49250f' : '#ffffff',
  }
  return (
    <span
      className={`brand-mark ${mark.plate} ${className}`.trim()}
      style={style}
      data-brand-kind={kind}
      data-brand-id={String(brandId ?? 'unknown')}
      data-brand-fallback={mark.label === 'Unknown' ? 'true' : undefined}
      title={title}
      aria-hidden={title ? undefined : true}
      aria-label={title}
      role={title ? 'img' : undefined}
    >
      <svg viewBox="0 0 100 100" aria-hidden="true" focusable="false" dangerouslySetInnerHTML={{ __html: mark.art }} />
    </span>
  )
}
