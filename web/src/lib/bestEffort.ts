// 只用于失败不影响后续决策的通知、统计等操作。
// 用法：await bestEffort(request(), '已读统计失败不影响内容和操作')。
// 需要 Promise；失败记录理由，不提供可被误当成业务结果的返回值。
export async function bestEffort(promise: Promise<unknown>, purpose: string): Promise<void> {
  try {
    await promise
  } catch (error) {
    console.warn(`[pam] Best-effort operation failed (${purpose})`, error)
  }
  if (!purpose.trim()) throw new Error('bestEffort 必须说明失败为什么不影响后续')
}
