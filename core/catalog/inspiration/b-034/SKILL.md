# 演出摄影预演室

在用户需要确认一段连续人物调度、道具交接和声音同步，并比较不同机位时使用。所有机位看的是同一次演出，用同一条时间轴。交付可重开的场景源、连续排演视频和预演剪辑，并逐帧检查播放结果。静态分镜、抽帧或单张机位图不算连续预演。

## 界定完整行动

先读完用户的场景说明，再动手。把人物、道具、声音和机位放到同一条时间轴上，单位用秒和米。记下每个人物的身体位置、手的位置和高度，道具在每个时段由谁拿着，以及每个同步声音的时点。说明里缺数字时先问用户，不自己编。只要代理几何时，用 2D 侧视的代理人物，不做美术。

## 写出可重开的场景

把场景写成 work/b034/scene.json，格式如下。人物 keys 每项是 [秒, 身体x, 手x, 手高]，按时间递增，中间线性插值。prop.holders 每项是 [开始秒, 持有者]，持有者写人物名、both（两人一起托）或 table（放在桌上）。sounds 的 kind 只用 contact、thud、voice。edit 是剪辑表，每段 [机位, 开始秒, 结束秒]，从 0 连续到 duration。

```json
{"fps": 24, "duration": 4.5, "size": [640, 360],
 "space": {"width_m": 6.0, "table": {"x": 4.6, "top": 0.75}},
 "characters": {"人物名": {"tag": "A", "color": "#3b6fd8", "keys": [[0, 0.6, 0.85, 1.0], [1.7, 2.3, 2.55, 1.0]]}},
 "prop": {"color": "#ff7a00", "holders": [[0, "人物名"], [2.0, "both"]]},
 "sounds": [{"kind": "voice", "t": 1.0}],
 "cameras": {"wide": {"center": [3.0, 1.2], "width_m": 6.0}, "close": {"center": [3.2, 1.0], "width_m": 2.6}},
 "edit": [["wide", 0, 1.75], ["close", 1.75, 2.75], ["wide", 2.75, 4.5]]}
```

用 pam.exec 渲染。脚本会先检查交接时两只手是否重合、放下时手是否到桌面落点、手有没有伸出手臂长度，不合理就返回 status error 并说明哪一刻哪里不对，这时按报错改 scene.json 再跑：

```sh
"$PAM_PYTHON" skills/inspiration_b_034/scripts/previs.py --scene work/b034/scene.json --out work/b034/previs
```

输出 rehearsal.mp4（全景连续排演）、edit.mp4（按剪辑表切机位）、timeline.json，以及两份给播放检查用的 expect.json。

## 连续播放验收

对两段视频分别做连续播放检查。脚本逐帧解码，读画面左下烧入的帧号和机位码，查丢帧、重复帧和切点。它跟踪道具在每一帧的位置，查跨帧和跨机位是否连续。它再从声轨找出每个声音的起音，和画面上的接住、放下时刻对齐，偏差不能超过一帧：

```sh
"$PAM_PYTHON" skills/inspiration_b_034/scripts/check_playback.py --video work/b034/previs/rehearsal.mp4 --expect work/b034/previs/rehearsal.expect.json --report outputs/b034/rehearsal-check.json
"$PAM_PYTHON" skills/inspiration_b_034/scripts/check_playback.py --video work/b034/previs/edit.mp4 --expect work/b034/previs/edit.expect.json --report outputs/b034/edit-check.json
```

status 不是 ok 时，按报告里失败的项回到 scene.json 修改，重新渲染后再检查。导出成功或抽几帧看过都不能代替这一步。

## 交付说明

把 scene.json、rehearsal.mp4、edit.mp4 复制到 outputs/b034，再写 outputs/b034/previs-report.md，分四节写：排演可读性（动作起因和结果是否看得懂）、摄影方案（各机位覆盖了什么、切点在哪一帧）、生成服从性（场景是否照用户说明的时间和位置做）、后期可用性（声画偏差多少毫秒、能否直接给剪辑参考）。最后一节列出没有验证的内容，至少包括手指接触细节、面部表演、真实对白和口型。然后对 outputs/b034 下的六个文件逐个调用 artifact.publish，回复里写出切点、声画偏差和未验证项。

## Available connectors

不需要外部账号或渲染服务。只用 Familiar 的 pam.read、pam.exec、artifact.publish，以及本机的 ffmpeg。剧本、表演和声音参考由用户提供。

## Alternatives for better results

需要三维空间、真实遮挡或镜头焦段时，把同一份时间轴交给用户指定的 Blender 工程做，并在远端算力上渲染，再用 check_playback.py 同样的思路逐帧检查。需要真实对白和口型时，先拿到授权录音，把声音事件换成录音里的实际时点。
