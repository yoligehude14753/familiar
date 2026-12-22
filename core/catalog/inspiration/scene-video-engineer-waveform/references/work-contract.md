# 工作契约

来源是 phase1-skill-contracts.json 与 phase1-prerequisites.json 的 `scene-video-engineer-waveform`。输入为波形文件、预期行为和比对规则，输出为定位到波形的差异报告。

契约明确剧情视频仅是场景参考，不能作为 Run demo 输入；真实波形、golden 和比对规则待定位。适配器实现了可执行的标量 VCD 与 JSON golden 对比接口，保留对向量和未知格式的显式阻塞。没有 synthetic fixture，也不宣称已有工程结论。
