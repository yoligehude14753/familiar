# 来源与边界

- `file://~/.agents/skills/ai-video-editor/SKILL.md`：已读取的本地工作流。要求先理解授权素材、建立 canonical timeline、记录操作覆盖率并读回渲染。
- `file://~/.codex/skills/ai-video-editor/SKILL.md`：本地同名副本路径，未比较哈希，不能推断与 agents 版本一致。
- `file://~/.codex/plugins/cache/chatcut-inc/chatcut/0.2.18`：指定插件缓存目录。未确认其中代码的分发许可，也未把插件缓存代码复制进本包。
- `https://api.skillhub.cn/user_176cb31c/video-auto-editor-skill`：公开技能页面引用，未核实具体版本、内容或许可证。
- `file://~/Documents/pam-wt-inspiration/inspiration/catalog/demos/cx-video-rough-cut`：历史目录。其素材和 `demo.gif` 不作为本包已授权夹具或本次执行证据。

额外约束：HyperFrames 是新视频和动效的默认入口。只有既有剪辑项目明确指定其他渲染链时才复用它，Remotion 项目不迁移。所有源与媒体授权状态仍为 unknown。