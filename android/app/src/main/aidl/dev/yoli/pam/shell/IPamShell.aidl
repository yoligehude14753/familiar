// 出处：Mika app/src/main/aidl/com/wangzan101/mika/shell/IMikaShell.aidl（Apache-2.0，Copyright 2026 wangzan101，commit 7172c91；见 third_party/mika/）。
// 改动：包名和接口名换成 Familiar 的；只留 Familiar 用到的方法（建屏 / 放屏、启动 App、任务查询与挪屏、按键 / 点按 / 划动注入、shell 命令、收尾），事务号沿用原来的。
package dev.yoli.pam.shell;

import android.os.Bundle;
import android.view.Surface;

// 运行在 shell 身份(uid 2000)进程里的常驻服务:经无线调试(或电脑 adb)拉起的内置助手。
interface IPamShell {
    int createDisplay(in Surface surface, int width, int height, int dpi) = 1;
    void releaseDisplay(int displayId) = 2;
    // 0=已启动 1=用户正在主屏使用该 App(不启动,不打扰主屏) 2=没有可启动的入口 3=出错
    int startApp(int displayId, String packageName) = 3;
    int topTaskId(int displayId) = 4;
    boolean moveTask(int taskId, int displayId) = 5;
    boolean injectKey(int displayId, int keyCode) = 6;
    boolean injectTap(int displayId, int x, int y) = 7;
    // 任务所在的屏;任务已不存在返回 -1
    int displayOfTask(int taskId) = 12;
    // 任务最上面页面所属的包;任务不存在返回 null
    String packageOfTask(int taskId) = 13;
    // 服务所在进程的 [uid, pid];Familiar 收下内置助手的 Binder 前据此确认它就在来交接的那个进程里
    int[] identity() = 21;
    // 撤掉 Familiar 这次绑定留下的改动(释放所有虚拟屏),进程不退出
    void releaseAll() = 22;
    // 在 Familiar 自己的屏上按一根手指的一笔触摸:times[i] 毫秒(相对按下)时手指在 (xs[i], ys[i]);第一个点按下,最后一个点抬起。
    // 按时间逐个注入,注完才返回(至多约 10 秒);不是 Familiar 的屏、参数不对或按下没注入成功返回 false
    boolean injectStroke(int displayId, in int[] xs, in int[] ys, in long[] times) = 34;
    // 以 shell 身份跑一条设置用的命令(授权、无障碍列表等);返回 exitCode 和 output
    Bundle runCommand(String command) = 36;
    // Familiar 的进程被杀后助手要不要把它拉起来(RestoreWish:1=拉起来 2=拉起来前写回无障碍服务)。
    // 助手读不到 Familiar 的设置,只记最后交来的这一份;Familiar 每次交接后和无障碍开关变了时都交一次
    void setRestoreWish(int flags) = 37;
    // 把一个链接(ACTION_VIEW)启动到 Familiar 的屏上;packageName 非空时只交给这个包。返回值同 startApp。Familiar 新增,Mika 没有
    int startLink(int displayId, String uri, String packageName) = 38;
    // 往 Familiar 屏上拿着输入焦点的框里打字(节点树里看不到那个框时):ASCII 逐键注入,其余经剪贴板粘贴(存下、放进去、Ctrl+V、还原)。
    // 返回 0=没发出 1=已发出 2=拿不准 3=用户的剪贴板读不到(没动、没粘)。旧助手没有这个方法,调用方读到 0。Familiar 新增,Mika 拆成 setClipText / injectCtrlKey / injectAsciiText
    int typeText(int displayId, String text) = 39;
    // 把主屏上的一个任务放回最前面(任务结束、把 Familiar 屏上的 App 还回最近任务后,恢复用户原来眼前的界面)。taskId<0 只问支不支持,回 true。
    // 只动主屏上的任务;旧助手没有这个方法,调用方读到 false。Familiar 新增,Mika 没有
    boolean moveTaskToFront(int taskId) = 40;
    // 沿用早先定下的销毁事务号;AIDL 要求要么全部方法编号要么都不编号
    void destroy() = 16777114;
}
