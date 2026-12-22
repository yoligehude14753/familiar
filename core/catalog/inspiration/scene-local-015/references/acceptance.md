# 验收与停止边界

已实施范围是可参数化、无外部调用的静态准备方法。每轮输入顺序、四动作编码、57/40 条件帧数、固定控制完整性及可选源码哈希必须可复算。模板必须显式识别，未读取的源码不得报告核验成功。

正式验收尚未发生。只有获准固定初始观察、prompt、版本、采样参数和 seed 后，才能按同一冻结 manifest 执行四种动作。未来状态或事件标签必须独立于候选输出，并在运行前注册，专用评分器需逐 rollout 给出正确、错误、缺失或失败及证据。输出差异只可作为描述性观测。历史部署 smoke 不得进入正式分母。

结果仅在声明的 Matrix 世界模型环境、动作空间和预测跨度有效，不能证明机器人真机成功率。每轮输出、日志和参数必须可回放。同一 lane 内比较，条件不同就列明不可比。

Run 解除条件包括明确许可、去标识化复查、冻结 manifest、独立判据、模型执行入口、资源调度及独立运行授权，以及 Core 市场 runner。Show 还需要同一任务版本的真实 Familiar run 验收、连续原始录屏与逐资产公开许可。当前所有这些条件未齐，run_id=null，Run/Show 禁用，无 GIF。

本包 tests 只生成临时字节与算法输入，验证篡改、缺参、映射漂移、哈希失配和结构边界，不是环境输入、媒体 fixture、动作标签或正式 demo。verification/template-preflight.json 是对实际现存研究模板执行后的静态报告，同样不是模型结果或 Familiar run。

运行独立测试：

```sh
python3 -I -B -m unittest discover -s core/catalog/inspiration/scene-local-015/tests -v
```

协调者可使用真实 `pam.skills.Skills.validate` 校验 skill.yaml 与 SKILL.md。本包保持 category 为内部枚举 Work and knowledge，市场类目为知识工作。catalog.json 尚为保守元数据，正式市场 schema 及接入须由协调者对齐。
