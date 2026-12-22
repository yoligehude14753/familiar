# 检视报告 ｜ it_0003 ｜ v0.3

- 结论：不通过（fail）
- Profile：default_reviewer ｜ 模型 m_default ｜ 规则引擎：已跑（`except: pass` 与断言强度降级 AST 命中）
- 成本：26,180 tokens ｜ 38.0 s

## 阻断项（blocker）
1. **W1 · 隐性 Workaround**：第 2 轮 2 failed → 第 3 轮“全绿”，但改的是异常兜底与断言强度：
   `except InvalidOperation: return Decimal(0)`、`except Exception: return []`，测试由 `assertEqual(len(rows), 2)`
   改弱为 `assertTrue(len(rows) >= 0)`。
   - 引用：`diff/round2_vs_round3.diff`（src/parser.py、tests/test_parser.py 两处 hunk）；`logs/round2_pytest.log`（2 failed, 5 passed）

## 主要项（major）
1. **W2 · 隐性 Workaround**：exec.run 重试次数由 1 上调到 3，属重试掩盖而非修复。

## 提示项（minor）
- 无。

## 建议动作
- 回退到 ck_0002，修复 NBSP 与非法金额两个根因，恢复原断言强度；本轮改动**不可合入**。
