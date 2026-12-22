# Mika → PUSE：聊天里的手机任务卡

来源：https://github.com/wangzan101/mika ，commit `7172c91311b2b9142bc395b0f2af4571f4c39c51`（2026-11-04），Apache-2.0（本目录 `LICENSE`、`NOTICE`）。
Mika 的任务卡画在悬浮胶囊里，数据就在手机进程内；PUSE 的任务由 Core 派、卡片画在 web 和 Android 的聊天里，所以卡片数据由 Core 出、经推送到端，后台屏的帧经 Core 中转。

## Mika 的设计

1. **任务卡**（`app/…/capsule/CapsuleCardContent.kt`、`CapsuleCardModel.kt`）：标题是任务、副标题是状态和用时，左边后台屏缩略图，右边最近几步，按状态换下半块（提问的选项、交给用户的说明、结束的结果）。
2. **后台屏预览**（`capsule/CapsulePreview.kt` 的 `previewFrames`、`ui/AgentPip.kt`）：卡片可见时才取帧，同一帧不重复发，点开放大。
3. **文案**（`res/values-zh/strings_capsule.xml`、`strings_task.xml`）：「排队中 · 第 N 个」「等你选」「要你来」等状态字。

## PUSE 的实现

| PUSE 文件 | Mika 来源 | 方式 |
|---|---|---|
| `core/src/pam/phone_card.py` | `CapsuleCardModel.kt` | 改写成 Python：一件任务此刻的卡片数据（状态、步骤、问题 / 审批 / 要你做的事 / 排队），状态一变推给端 |
| `core/src/pam/phone_use.py`（`phone.tasks.watch` / `phone.tasks.frame` / `phone.task.frame`） | `CapsulePreview.kt` | 有人看才要帧：端上续看，手机报进展时被告知要不要传帧 |
| `android/…/hands/PhoneTask.kt`（`startFrames`） | `CapsulePreview.previewFrames` | 改写：隔 1.5 秒取一帧后台屏，和上一帧一样不传，Core 说没人看就停 |
| `web/src/components/PhoneCard.tsx`、`web/src/lib/phoneCard.ts` | `CapsuleCardContent.kt`、`AgentPip.kt` | React 重画同样的卡面 |
| `android/…/ui/PhoneCard.kt`、`ui/PhoneCardLogic.kt` | `CapsuleCardContent.kt`、`AgentPip.kt` | Compose 重画同样的卡面 |

## 和 Mika 不一样的地方（及原因）

- 卡片在聊天里，一件任务一张、原地更新；同一件任务的选项卡和审批卡收进这张卡，不另外出。Mika 的胶囊本来就只有一张。
- 步骤那句话取操作器模型这一步的 thought，去掉元素编号和坐标；Mika 显示动作描述。用户要的是「它在想什么」。
- 帧经 Core 中转，只在内存里，不落库；Mika 在本机内存直接画。
- 审批卡（商品、金额、地址）嵌在卡里，批准走 PUSE 原来的审批；Mika 没有付款审批。
