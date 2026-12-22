# Core 内部操作结果：成功返回，失败或结果未知抛异常。
# 用法：raise OperationFailed("failed", "原因")；with best_effort("不影响后续的理由", log): ...
# 仅依赖标准库；best_effort 不吞取消、退出等 BaseException。
from contextlib import contextmanager
import logging


class OperationFailed(Exception):
    """明确没做成；reason_code 复用调用域已有原因码。
    
    recoverable=True 表示当前项失败但不应阻止队列继续处理（如单个图片损坏、临时网络问题）。
    recoverable=False（默认）表示致命错误，调用者应停止批处理（如权限问题、配置错误）。
    """

    def __init__(self, reason_code: str, detail: str = "", recoverable: bool = False):
        super().__init__(f"{reason_code}: {detail}")
        self.reason_code = reason_code
        self.detail = detail
        self.recoverable = recoverable


class OutcomeUnknown(OperationFailed):
    """可能已生效：停止后续动作，不得清凭据或自动重做。"""


@contextmanager
def best_effort(purpose: str, logger: logging.Logger):
    """仅用于失败不影响任何后续决策的操作，必须说明理由。"""
    if not purpose.strip():
        raise ValueError("best_effort 必须说明失败为什么不影响后续")
    try:
        yield
    except Exception as error:
        logger.warning("尽力而为的操作失败（%s）：%r", purpose, error, exc_info=True)
