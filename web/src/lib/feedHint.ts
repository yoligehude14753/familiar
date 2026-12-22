// 动态卡黄色提醒框（verify_hint）的文字：模型在「没有要核验的」时会填「无 / 没有 / 暂无 / N/A / none / -」这类占位词（0.3.8 B1），
// 这些和空串一样不画提醒框。Core 新版已在入库和 feed.list 里归一，这里兜住旧 Core 和旧卡。词表与 core/src/pam/feeds/feed.py clean_hint 一致。
const NO_HINT = new Set(['', '无', '没有', '暂无', '并无', '无需', '不需要', '空', '无需核验', '无需核实', '不需要核验', '不需要核实', '没有需要核验的', '没有需要核实的',
  '暂无需要核验的内容', 'none', 'null', 'nil', 'n/a', 'na', 'no', 'nothing', 'not applicable', 'nothing to verify', 'none needed'])
const EDGE = '[\\s(（\\[【「『"\'“”‘’)）\\]】」』。.．，,;；:：!！?？\\-—–_/\\\\~～*·]+'
const TRIM = new RegExp(`^${EDGE}|${EDGE}$`, 'g')

/** 要显示的提醒文字；只是占位词或为空时返回 ''（不渲染提醒框）。 */
export function feedHint(v: string | null | undefined): string {
  const s = String(v ?? '').trim()
  return NO_HINT.has(s.replace(TRIM, '').toLowerCase()) ? '' : s
}
