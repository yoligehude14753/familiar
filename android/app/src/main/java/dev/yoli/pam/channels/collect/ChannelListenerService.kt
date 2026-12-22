// 系统的通知使用权按组件全名记在用户手机上，这个类名发布后不能改（改了已授权的用户要重新开通知使用权），所以原全名处保留这个空子类，清单仍登记它。
// 实现在 dev.yoli.pam.notify.NotificationListener。不是兼容垫片，不要当待删项清掉。
package dev.yoli.pam.channels.collect

class ChannelListenerService : dev.yoli.pam.notify.NotificationListener()
