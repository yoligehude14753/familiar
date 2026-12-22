// 设置 › 备份与重置 › 法律与隐私（#/settings?p=legal）：四段静态说明（lib/legal.ts），不弹窗、不勾选（Q6）。
import { legalParts } from '../lib/legal'

export function Legal() {
  return (
    <div className="stack">
      {legalParts().map((x) => (
        <section key={x.title}>
          <h2 className="t-section">{x.title}</h2>
          <p className="t-body legal-body">{x.body}</p>
        </section>
      ))}
    </div>
  )
}
