# Mika K20 Pro 记账任务实跑计划

**任务 ID**: `mika-k20-accounting-001`  
**Run ID**: `mika-k20-accounting-1794058040`  
**设备**: Redmi K20 Pro Premium（Android 11，Serial: 87be1e43）  
**日期**: 2026-11-07  
**目标**: 第二组可泛化任务材料 — 纯文字记账交互（非 root 用户场景）

## 执行步骤

1. **初始化**（已完成）
   - ✓ 目标文件：`goal-accounting.txt`（SHA: 54ac834793c5c56c601c551d6880b556b1fbe78a54a2660c9637706a0c08569a）
   - ✓ 授权文件：`authorization-accounting.json`（UserRedmiK20Pro 明确授权）
   - ✓ 无支付/下单/联系第三方限制

2. **设备连接**（待 Mika CLI）
   - 通过 ADB Serial `87be1e43` 连接 K20 Pro
   - 执行 `mika_task.py run --device 87be1e43 --authorization authorization-accounting.json --goal-file goal-accounting.txt --run-id $RUN_ID --out result.json`
   - 预期：task ID 被 Mika 服务接受，状态转 `queued` → `running`

3. **手机操作**（用户手动）
   - 打开 Mika App（已授权，已登录）
   - 输入：`记录消费 158.50 元，分类餐饮，日期 2026-11-07，核验账户总消费`
   - 等待 Mika 返回摘要

4. **结果核验**（自动）
   - Mika 返回记账摘要（包含金额、分类、日期、当前总消费）
   - 验证内容完整性
   - 状态转 `done`，`verified: true`（若返回完整）

5. **独立读回**（用户验证）
   - 在 Mika 内二次查询该笔记录，确认一致
   - 截屏证据存储为 `phone-screenshot-readback.png`

6. **提交报告**
   - 完整实跑报告：`final-report.json`
   - 包含 task_id、final_status、answer、verified 字段
   - 截图、日志归档

## 成功标准

- [ ] Mika 接受任务，返回 `task_id` 和 `conversation_id`
- [ ] 手机收到消息并处理
- [ ] Mika 返回完整记账摘要（金额、分类、日期、总消费）
- [ ] 独立读回一致
- [ ] 最终状态 `done`，`verified: true`
- [ ] 无支付、下单、联系他人发生

## 预期产出

```
device-run-2026-11-07-accounting/
├── goal-accounting.txt
├── authorization-accounting.json
├── EXECUTION_PLAN.md
├── init-report.json (queued)
├── a1.json (running status)
├── phone-screenshot-request.png
├── phone-screenshot-readback.png
├── final-report.json (done/verified)
└── EXECUTION_SUMMARY.md
```

## 注意

- 无需 root
- 纯聊天交互，无 App 操作（不触发 Android 12 限制）
- 与第一组（Chat 数学 + WeChat 微信）独立，验证泛化能力
