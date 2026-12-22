# 模型层的端口（X30）：LLMClient 构造时收下这几个，之后不再有事后赋值的槽。只放协议和常量，不放实现。
#   SourcePolicy：用户模型来源那一头（pam.model_sources.ModelSources 实现）——调用前同步来源、来源信息、付费闸门、朋友共享失效、读得了多少字、看图适配。
#   UsageSink：用量去向（bg_paid.record 记账、background.filter_chain 过后台候选）。
#   ImagePolicy：带图请求发之前把图换成看得了的样子（pam.vision_route.Images 实现）。
# 没有来源管理 / 记账的场合（测试、脚本）LLMClient 用 llm.py 里什么都不做的默认实现，不传 None。
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

# 探活问答（来源「测试」、source.probe、引擎自检共用这一份）；带 schema 的变体是第二个常量
PROBE_QUESTION = "17+25 等于几？只回答数字。"
PROBE_MESSAGES: list[dict] = [{"role": "user", "content": PROBE_QUESTION}]
PROBE_SCHEMA_QUESTION = "17+25 等于几？unit 填「个」。"
PROBE_SCHEMA_MESSAGES: list[dict] = [{"role": "user", "content": PROBE_SCHEMA_QUESTION}]


def probe_messages() -> list[dict]:
    """每次给一份新的列表（调用方可能往里追加消息）。"""
    return [dict(m) for m in PROBE_MESSAGES]


def probe_schema_messages() -> list[dict]:
    return [dict(m) for m in PROBE_SCHEMA_MESSAGES]


@runtime_checkable
class ImagePolicy(Protocol):
    async def prepare(self, messages: list[dict], model: str, context: dict | None = None) -> list[dict]: ...

    def failed(self, model: str, messages: list[dict], err: BaseException) -> None: ...


@runtime_checkable
class SourcePolicy(Protocol):
    managed: bool  # 有没有来源管理（False = 默认实现：没有付费闸门、失败说明里不逐个来源讲）
    images: ImagePolicy  # 看图适配

    def sync(self, force: bool = False) -> None:
        """每次调用前同步用户模型来源（备核收到复制来的改动后生效）。"""

    def source_info(self, model: str) -> dict | None:
        """模型 -> {id, kind, name, paid}；不是用户来源返回 None。"""

    def paid_policy(self) -> str:
        """ask / allow / never。"""

    def on_paid_block(self, err: BaseException, role: str = "chat") -> None:
        """拦下付费来源、报错前调一次（后台调用由它在主聊天里提示）。"""

    def lost_share(self, model: str) -> dict | None:
        """这个付费来源前面有没有失效的朋友共享 {id, name, state}。"""

    def on_share_lost_bg(self, lost: dict, err: BaseException) -> None:
        """共享失效后后台没有能用的来源：主聊天说一次。"""

    def ctx_chars(self, model: str) -> int:
        """这个来源一次能读多少字（测试实测 / 引擎自报；0 = 不知道）。
        LLMClient.ctx_limit 按 engine_probe.CHARS_PER_TOKEN 换算成 token 后再与撞超长学到的上限（token，LLMClient 自己记、落在 data_dir）取小。"""

    def call_identity(self, prov, model: str) -> dict | None:
        """固定一次真实请求的来源 / 分享会话 / 凭据版本身份（内部使用，不进入公开响应或日志）。"""

    def rebind_call_identity(self, identity: dict, *, allow_user_key_change: bool = False) -> dict | None:
        """核对调用身份是否仍属于当前来源；用户来源排队期间仅换 key 时允许更新到新凭据。"""

    def provider_identities(self) -> dict[str, str]:
        """当前各 Provider 路径的身份指纹：配置变化时只失效真正变化的路径健康。"""

    def observe_health(self, prov, model: str, event: str) -> None:
        """真实调用健康变化时按需发 models.updated（相同故障不重复广播）。"""

    def paid_backup(self, model: str) -> bool:
        """这个候选是否属于用户付费备用（完整启用顺序中位于至少一个非付费来源之后）。"""

    def source_order(self) -> list[dict]:
        """完整启用来源顺序（无网络副作用）：保留凭据失效 / 离线 / 冷却 / 分享撤销等来源身份。"""

    def platform_chat_target(self, save: dict | None = None) -> dict | None:
        """平台组里用户明确选择的聊天路径标识；只用于默认前台聊天进入 platform 组时优先。"""


@runtime_checkable
class UsageSink(Protocol):
    def record(self, source: str, kind: str, model: str, usage: dict | None, bg: bool, preempted: bool = False, **meta: Any) -> int | None:
        """按来源记一次用量，返回 usage 行号。"""

    def bg_filter(self, models: list[str]) -> tuple[list[str], str | None, str | None]:
        """后台调用的候选过一遍：(剩下的, 原因, 类型)。"""
