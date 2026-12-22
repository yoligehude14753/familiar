// 有团队版（VITE_GROUP=1，默认）设置首页里的团队入口：vite.config.ts 把 @group-settings 别名指到这里。
// 两行/一块都在这里，不在 pages/Settings.tsx 里写 if —— Settings.tsx 是首屏入口，它 import 谁谁就进包：
// 挪出来以后无团队版可以用空壳顶上，pages/ProjectSettings（检视全局设置）与「团队项目」文案压根不进 nogroup 包。
// 无团队版用的是 group/settings-stub.tsx（渲染 null）；两边导出的 API 必须一致。
import { go } from '../lib/core'
import { Icon } from '../components/Icon'
import { t } from '../lib/i18n'
import { useModules } from '../lib/modules'
import { GlobalReviewSettings } from '../pages/ProjectSettings'

/** 项目功能初始关闭，入口仍可见。只由用户从功能详情明确开启，不替用户改主栏或分享设置。 */
export function ProjectEntry() {
  const { project, review } = useModules()
  const configure = () => go('admin', { p: 'feature', id: 'project' })
  return <>
    {project && !project.hidden && <div className="list-rows sq set-group">
      <button className="set-row" onClick={project.enabled ? () => go('projects') : configure}>
        <Icon name="folder" size={24} />
        <span className="grow t-body">{t('团队项目')}</span>
        {!project.enabled && <span className="t-caption">{t('去开启')}</span>}
        <span className="set-chev"><Icon name="chev" /></span>
      </button>
      {project.enabled && <button className="set-row" onClick={configure}>
        <Icon name="sliders" size={24} />
        <span className="grow t-body">{t('项目功能')}</span>
        <span className="set-chev"><Icon name="chev" /></span>
      </button>}
    </div>}
    {review?.enabled && <section className="set-sec" aria-label={t('检视与云端（全局默认）')}>
      <h2 className="t-section set-sec-title">{t('检视与云端（全局默认）')}</h2>
      <GlobalReviewSettings />
    </section>}
  </>
}
