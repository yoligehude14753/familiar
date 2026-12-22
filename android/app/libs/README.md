# app/libs

- `sherpa-onnx-2.0.1-arm64.aar`：语音输入（voice_input）系统本机识别认不了中文时用的自带流式识别（docs/design/voice-input.md「Android 自带模型」）。
  - 来源：k2-fsa/sherpa-onnx v2.0.1 release 的 `sherpa-onnx-static-link-onnxruntime-2.0.1.aar`（sha256 `07e042d97f3a6bd5b7fe74d4eef0513dc01a714b16c15a903250095aba43a575`，Apache-2.0）。
  - 只留 `jni/arm64-v8a`（真机；Apple 芯片 Mac 上的模拟器也是 arm64-v8a），其余 ABI 用 `zip -d` 删掉，classes.jar 等原样。Maven Central / Google Maven 上没有官方包，所以放在仓库里。32 位、x86 设备上没有这个库，引擎选择按「没有自带引擎」处理。
  - 升级：下新版同名 aar，按上面删掉其他 ABI，改 `app/build.gradle.kts` 里的文件名，更新这里的版本和 sha256。
