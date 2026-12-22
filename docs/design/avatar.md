# mili 的衣橱和动作

Familiar 的内置助手是一只名叫 mili 的黄色小鸡。点顶栏头像或名字打开助手面板，可以查看今天的穿搭，展开衣橱切换 13 款造型。手选的衣服保留到当天结束。下一天由 mili 再选，聊天中短暂的表情变化不会把衣服换走。开关[小窝](pet/README.md)只影响互动和熟悉度。

## 动作怎样跟上对话

[Core 的 soul 引擎](soul.md)按会话发送 `soul.state`。客户端在 [avatar.toml](../../core/src/pam/prompts/policies/avatar.toml) 的 `mili.moods`、`mili.cues`、`mili.gestures` 中查找预装动作。任务提示由界面的实际状态决定，任务结果以文字为准。

| 状态 | 动作 |
|---|---|
| idle、thinking、listening、working | 依次为待机、思考、专注、执行中 |
| sleepy、sad | 休息 |
| concerned、surprised | 疑惑 |
| happy、excited | 开心 |
| playful | 流口水 |
| proud、任务提示 done | 完成 |
| 待确认 waiting | 提醒 |

`type` 和 `sleep` 跟随状态循环。`action.ms` 规定其余手势显示多久。气泡在右上角显示，停留时间限制在 1.2 至 4 秒。输入时本地先显示专注，停止输入后 1.5 秒释放。重连快照、补推和过期事件只恢复状态，不重播气泡和单次手势。未知情绪回到待机，未知手势忽略。

Web 和 Android 使用同一套透明图集。每个造型的每个动作对应一张 1680 × 428 像素的 WebP，五帧按原画布 336 × 428 横排，透明边距不变。按 `frames` 顺序播放，用当前**帧号**索引 `msByFrame`。例如思考先播 0 到 4，再播 3、2、1。换装只切换图集，沿用动作和帧号。小头像采用固定取景，面板展示全身。页面不可见时暂停。开启减弱动态时按 `mili.stills` 显示各动作的代表帧。

## 资源与更新

原始帧、动作清单和花纹来自 `Familiar-mili-Handoff`。交接说明要求正式商用前核实花纹授权。图集和色样位于 [web/public/mili](../../web/public/mili/)，可运行 `python3 scripts/build_mili_assets.py <交接包目录>` 重新生成。更新素材时一并核对 [motion.json](../../web/public/mili/motion.json) 与策略中的 `mili` 段。

两端首次启动时使用打包的默认配置。连接后通过 `design.policy.get` 读取 `avatar` 域，收到 `design.updated` 时重拉。`pam design where avatar.moods` 可查生效来源。修改包内策略后，在 `core` 目录执行以下命令。

```sh
uv run python -m pam.chat.avatar > ../web/src/components/soul/defaults.json
cp ../web/src/components/soul/defaults.json ../android/app/src/main/assets/soul_avatar.json
uv run pytest tests/test_avatar.py
```

动作、气泡去抖和省电判断所用的 OpenClaw 许可见 [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)。
