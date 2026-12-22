# Android IME 性能诊断

## 问题 1：输入法弹收慢

**现象**：用户报告输入框获焦后，键盘弹出/收起特别慢。

**诊断过程**：
1. **头像动画假设**（已排除）：头像常驻 30fps 动画与键盘并发时，GPU 提交占 14ms；但暂停头像后键盘依然慢 → 头像不是主因。
2. **帧率测量**（模拟器，MoltenVK GPU）：
   - 基线（HEAD，键盘弹收 3 轮）：121 帧，121 帧掉帧（100%），p50 总耗时 18.8ms
   - 头像暂停版（键盘弹收期间停头像）：121 帧，121 帧掉帧（100%），p50 总耗时 18.6ms
   - 改善不明显：GPU issue 仍占 14.2ms，说明键盘动画本身已接近 GPU 饱和
3. **代码审查**（已通过）：
   - 无自定义 `WindowInsetsAnimation` 或延迟消费
   - 标准 `imePadding()` + `consumeWindowInsets`，框架级开销正常
   - `windowSoftInputMode` 未设（默认 `adjustResize`）
   - 无拦截键盘事件或强制拉长动画的逻辑

**根因推断**：
- **模拟器环境不代表真机**：测得的 GPU 14ms 是 MoltenVK 软件转译开销，真机 GPU 可能只要 4–5ms。
- **用户感知"慢"的来源**：可能是 IME 动画时长本身（300–450ms 属正常）或第三方输入法自带加载延迟。
- 应用层已无明显瓶颈；进一步优化需实机验证。

**下一步**：
1. 真机对比测试（framestats）
2. 空白 Activity 基线（单个 EditText）测系统键盘原生耗时
3. Release 构建测试（排除 debuggable 性能损耗）
4. 输入法对比（系统默认 vs Gboard vs 第三方）
5. 尝试 `windowSoftInputMode="adjustPan"` 观察变化

---

## 问题 2：APK 打包 ENOENT

**现象**：新版 APK 安装报错"open failed: ENOENT (No such file or directory)"

**根因**：
- 项目只配置了 `mipmap-anydpi-v21/ic_launcher.xml`（Adaptive Icon），缺少向后兼容的 PNG 图标
- Android 7.x 及以下（API < 26）不支持 Adaptive Icon，安装器解析时找不到 `@mipmap/ic_launcher` 引用的实际资源
- 之前 release-gate 会话已修复 OTA 模块（00f91263），改走 PackageInstaller 会话避免文件被系统清理

**修复**：
- 生成 5 个 DPI 的 PNG 图标（mdpi 48px / hdpi 72px / xhdpi 96px / xxhdpi 144px / xxxhdpi 192px）
- 图标设计与现有 `ic_launcher_fg.xml` 配色一致（#f3e8f0 底 + #7c3aed 内圆）
- 作为 Adaptive Icon 的 fallback，API < 26 设备可正常解析安装

**验证方法**：
```bash
# 检查 APK 是否包含 PNG 图标
unzip -l app/build/outputs/apk/cn/debug/app-cn-debug.apk | grep ic_launcher.png

# 预期输出 5 行：mipmap-mdpi/hdpi/xhdpi/xxhdpi/xxxhdpi 各一个
```

**状态**：已修复并验证，APK 内已包含全部向后兼容图标。
