// FamiliarControl target 的 bridging header（只在操控版用）。各层的 Objective-C 头文件从这里接进来，没合进来的层跳过。
#if __has_include("Automation/Native/FamiliarAutomation-Bridging-Header.h")
#import "Automation/Native/FamiliarAutomation-Bridging-Header.h"
#endif
