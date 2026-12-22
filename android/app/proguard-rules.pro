# release 包的 R8 规则（只删用不到的代码、做优化；debug 包不跑 R8）。
# 依赖库自带规则的（OkHttp、ML Kit、Tink、WorkManager、Health Connect、kotlinx.serialization、Compose）不在这里重复。

# 不混淆类名和方法名：用户导出的日志、崩溃记录里的堆栈要能直接读（不另存 mapping），按类名反射、按类名比对服务的地方也不会失配
-dontobfuscate

# shell 助手：adb 用 app_process 按类名起 HelperMain（hands/shell/HelperHandoff.kt 的 HELPER_CLASS），main 只从命令行进来
-keep class dev.yoli.pam.shell.HelperMain { public static void main(java.lang.String[]); }
# 助手进程和 App 进程各自加载同一个 apk，经 IPamShell（AIDL）通信
-keep class dev.yoli.pam.shell.IPamShell { *; }
-keep class dev.yoli.pam.shell.IPamShell$** { *; }

# sherpa-onnx（libs/ 里的 aar 不带规则）：原生库按类名、字段名读写配置和结果对象
-keep class com.k2fsa.sherpa.onnx.** { *; }

# JSch（ownmachine/SshJsch.kt）：算法实现按配置里的类名 Class.forName 加载；可选依赖（日志库、BouncyCastle、JNA 等）没带
-keep class com.jcraft.jsch.** { *; }
-dontwarn com.jcraft.jsch.**

# 网页里调的 JS 接口（ui/Browser.kt）
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}

# BuildConfig 的构建期注入字段（net/JoinLink.kt 直接读 LEGACY_URL_SCHEMES 认历史 scheme 别名）：
# 常量字段照样参与裁剪 / 常量折叠，兜一条 keepclassmembers 防止哪天有人把它读回去（反射 / 配置表）时被裁掉。
-keepclassmembers class dev.yoli.pam.BuildConfig { public static final java.lang.String LEGACY_URL_SCHEMES; }
