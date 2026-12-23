# 低层向上的回调：作业账（delegated / jobs.delegation / run_center）、模块开关（modules.halt）、运行环境（runtime.pools / reconcile）、关停（shutdown）
# 只提供登记口，不 import 手机代操和浏览器；两者在 App 装配时由这里统一登记进去（登记口都是模块级、同名重复登记覆盖、没登记按「没有」处理、不抛错）。
# 登记点只有这一处，不放在各模块加载的副作用里，也不放在「第一次用浏览器时」：启动对账开机就跑，浏览器的端口基数必须在它之前就到位。
# 用法：App.__init__ 里调 register_all(self.tools, self)（顺带登记 phone.use 工具）；测试夹具先 reset_all() 再由 app 夹具重新装配。
from __future__ import annotations


def register_all(tools, app=None) -> None:
    from ..annual_report import runner as annual_report_runner
    from ..phone import phone_use
    from ..browser import runtime as browser_runtime

    phone_use.register_phone_use(tools, app)  # app：交回来源登记表（X34）按 app 登记手机这一家
    phone_use.register_callbacks()
    browser_runtime.register_callbacks()
    annual_report_runner.register_callbacks()


def reset_all() -> None:
    """清空全部登记口（测试夹具用）。"""
    from ..jobs import delegated
    from ..runtime import shutdown
    from ..jobs import delegation, native
    from ..modules import halt
    from ..runtime import pools, reconcile

    delegated.reset_sources()
    delegation.reset_probes()
    native.reset_alive()
    halt.reset_halters()
    pools.reset_counters()
    reconcile.reset_scanners()
    shutdown.clear_exit_hooks()
