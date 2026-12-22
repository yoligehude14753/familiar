# upload_share 域模块（Group §2.2 抽象 3 / 抽象 6、§3.2 bundle.json；T-124 / T-130 / T-160 / T-161 / T-162）。
#
# 这个包只做三件事，各自一个文件，互不渗透：
#   sensitive_gate —— 统一的敏感闸（L1 路径 / L2 正文 / L3 工具参数）。归档、账本、打包三处都只调它，
#                     不许在别处再写一遍正则（R-06）。L3 复用 `guard/egress.py:redact` 的口径，落成 `hsurr:` 替身。
#   links          —— 只读链接（能力凭据）：库里只存 sha256(tok)，默认 7 天，可撤销、可换地址、有命中计数。
#   export_gate    —— 显式导出/打包脱敏闸（`ExportRedactionGate`）：同样的特征表，判的是「能不能发出去」
#                     （命中 → 整包拒发，或换 `hsurr:` / `<user>` 替身），并补一条家目录路径规则。
#   bundle         —— 内容寻址项目包（objects[] = sha256）+ 增量差集 + 幂等落地（按 it_id 去重）。
#   transport      —— 通道选择（localfs/lan/wan/relay，只按探测结果选，不猜网络）、分块计划、
#                     断点续传、离线队列（断网入队、恢复按序补传、重复发布幂等）。
#
# 用法：
#   from pam.share_sync import SensitiveGate
#   gate = SensitiveGate()
#   if gate.scan_path("config/prod.env"):            # Hit(layer="L1", rule="env_file", ...)
#       gate.verdict()                               # "block" → 调用方把会话降级 private 并写 audit_events
#   safe = gate.redact_args({"api_key": "sk-live-…"})  # {"api_key": "hsurr:openai_key"}，不阻断
#
#   from pam.share_sync import create_link, resolve, revoke, rotate, hit
#   from pam.share_sync import build_bundle, diff_bundle, apply_bundle
#   from pam.share_sync import pick_channel, plan_chunks, resume_point, OfflineQueue
#
# 说明：用户能看到的字只用「上传」「通道」「保持一致」，不出现 Core / 服务端 / 同步 / 中继（见 docs/design/glossary.md）。
from __future__ import annotations

from pam.share_sync.bundle import (
    BUNDLE_MAX_BYTES,
    BULK_BYTES,
    FILE_CHUNK_BYTES,
    apply_bundle,
    build_bundle,
    diff_bundle,
)
from pam.share_sync.export_gate import ExportDecision, ExportHit, ExportRedactionGate
from pam.share_sync.links import create_link, hit, resolve, revoke, rotate
from pam.share_sync.sensitive_gate import Hit, SensitiveGate
from pam.share_sync.transport import (
    CHANNELS,
    RELAY_BPS,
    SYNC_STATES,
    OfflineQueue,
    ensure_room,
    offline_queue,
    pick_channel,
    plan_chunks,
    resume_point,
    state_of,
)

__all__ = [
    "BULK_BYTES",
    "BUNDLE_MAX_BYTES",
    "CHANNELS",
    "FILE_CHUNK_BYTES",
    "RELAY_BPS",
    "SYNC_STATES",
    "ExportDecision",
    "ExportHit",
    "ExportRedactionGate",
    "Hit",
    "OfflineQueue",
    "SensitiveGate",
    "apply_bundle",
    "build_bundle",
    "create_link",
    "diff_bundle",
    "ensure_room",
    "hit",
    "offline_queue",
    "pick_channel",
    "plan_chunks",
    "resolve",
    "resume_point",
    "revoke",
    "rotate",
    "state_of",
]
