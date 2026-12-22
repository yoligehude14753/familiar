# 检视域的接口（reviews.*）：Group §3.4 方法表。
# 规则引擎（review.rules_engine.run_rules）与报告门禁（review.report.build_review / CitationSchemaGate）是属主，
# 本文件只做三件事：把项目里的账本行 + 归档会话 + 检查点拼成 ReviewContext、把结论交给检视任务流
# （`review.job_store`：`.familiar/reviews/jobs.jsonl` + `<review_id>/review.json`）、发 review.started / review.updated。
# 检视不阻塞交付（D-09）：模型调用可单独取消，模型不可用时保留已完成的规则检查。
#
# 真异步任务流（本版）：``reviews.start`` 的同步段只做校验（权限 / 迭代 / 检视档 / 模型解析 / 云端硬门禁），
# 过了就 ``enqueue`` → ``mark_running`` → 把 ``_run_review`` 交给 ``bg.spawn``，RPC 立刻回
# ``{review_id, state:"running", project_id, iteration}``。跑模型最长 600 秒这件事从此不在 RPC 的调用栈上：
# 端上拿 review_id 去监听 ``review.updated``（终态事件）或轮询 reviews.get。
# 终态事件一律由**写终态的那一方**在 ``job_store`` 与 ``review.json`` 落盘之后发：
# 后台任务发 done / failed / timeout，``reviews.cancel`` 发 cancelled；被取消抢先的那一路不再写终态、不再补发。
#
# 流分离（Group §2.2 契约 B / WP-03）：检视的排队 / 在跑 / 失败 / 取消 / 超时**只写检视任务流**，
# `iterations.jsonl` 一个字节都不动、不消耗一个 seq。`ITERATION.md` 的检视行是渲染期按 `it_id`
# 左连任务流里最新一条 done 得来的（`renderer.render_iteration_md(rows, latest_done_by_it)`）。
#
# 模型轴这条路（WP-05）：解析模型（Request > Project > Global）→ 挑 Provider → 过 allowCloudReview 硬门禁 →
# 放行了才调 Provider。门禁在 Provider 之前，没开闸时一次请求都不发（403 cloud_review_disabled）。
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..base.rpc_base import Route, RpcError, need
from ..base.timeconv import ms
from .. import edition
from ..conf import enterprise_policy
from ..group_core.errors import GroupError
from ..group_core.principal import Action
from ..iteration import archiver, ledger
from ..jobs import bg
from ..project import service
from ..project.rpc import emit_updated, project_meta, project_row
from ..model import registry as provider_registry
from ..review import cloud_gate, model_axis
from ..review.model_resolver import ResolvedModel, main_session_model, policy_defaults
from ..review.model_resolver import resolve as resolve_review_model
from ..review.evidence_packager import EvidencePack
from ..review.evidence_packager import pack as pack_evidence
from ..review.report import CitationSchemaGate, build_review, render_report_md
from ..review.rules_engine import ReviewContext, run_rules
from ..team.rpc import fail, guard, translated
from . import job_store

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.review.rpc")

PROFILE_KV = "group.review_profiles"  # 检视档（D-08 Profile{model_id, template, timeout, budget}）：kv 一层 JSON
SETTINGS_KV = "group.review_settings"  # 全局检视设置（WP-05）：{default_review_model_id, allow_cloud_review}，kv 一层 JSON
PROJECT_SETTINGS_KV = "group.review_settings.project:"  # + project_id：项目级检视设置 {review_model_id, allow_cloud_review}
SETTING_KEYS: tuple[str, ...] = ("review_model_id", "allow_cloud_review")
DEFAULT_PROFILES: dict[str, dict[str, Any]] = {
    "default_reviewer": {"model_id": "inherit", "template": "default", "timeout_s": 120, "budget_tokens": 40000,
                         "rules_only": False},
}
_NUMERIC = re.compile(r"[+-]?\d+")
"""版序的字符串写法（`1` / `01` / `-1`）：有符号的整数串走 `_ordinal` 同一条判定，其余当 it_id。"""
PENDING_STATES: tuple[str, ...] = ("queued", "running")
"""检视还没出结论时允许出现在回执 state 上的两个词（投影行的 state 列，端上按它显示「在跑」）。"""
TERMINAL_STATES: tuple[str, ...] = ("done", "failed", "timeout", "cancelled")
"""终态：走到这里的任务流只剩一件事——把结论 / 原因读回来（review.updated 就是这四个词的分发）。"""
TASK_PREFIX = "review.job:"
"""后台任务的登记名前缀（`+ review_id + ":"`）：``reviews.cancel`` 靠它停掉这条检视，强引用也由登记那本账持有。"""


def task_name(review_id: str) -> str:
    """这条检视在 ``pam.jobs.bg`` 登记里的名字（同一前缀也是取消句柄）。"""
    return f"{TASK_PREFIX}{review_id}:"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def profiles(app: "App") -> dict[str, dict[str, Any]]:
    """检视档：内置 default_reviewer 叠上 kv 里的团队覆盖。"""
    raw = app.db.kv_get(PROFILE_KV) or ""
    try:
        stored = json.loads(raw) if raw else {}
    except ValueError:
        stored = {}
    out = {k: dict(v) for k, v in DEFAULT_PROFILES.items()}
    if isinstance(stored, dict):
        for name, spec in stored.items():
            if isinstance(spec, dict):
                out[str(name)] = {**out.get(str(name), {}), **spec}
    return out


# ---------------------------------------------------------------- 检视设置（模型 / allowCloudReview）


def _kv_dict(raw: Any) -> dict[str, Any]:
    """kv 里的一层 JSON 原文 → dict；坏值当空表（读坏了按「没设过」走，而缺省是关，不会因此放开云端）。"""
    try:
        data = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _clean_settings(data: dict[str, Any]) -> dict[str, Any]:
    """只留认识的键（模型名去空白；allow_cloud_review 只认 true / false）。"""
    out: dict[str, Any] = {}
    for key in ("default_review_model_id", "review_model_id"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()
    flag = data.get("allow_cloud_review")
    if isinstance(flag, bool):
        out["allow_cloud_review"] = flag
    return out


def global_review_settings(app: "App") -> dict[str, Any]:
    """全局检视设置（团队 kv；包内默认由 model_resolver.policy_defaults 在解析时叠上去）。"""
    return _clean_settings(_kv_dict(app.db.kv_get(SETTINGS_KV)))


def project_review_settings(app: "App", project_id: str) -> dict[str, Any]:
    """项目级检视设置（团队 kv，按 project_id 分开存）：项目没设过就是空表。"""
    if not project_id:
        return {}
    return _clean_settings(_kv_dict(app.db.kv_get(PROJECT_SETTINGS_KV + str(project_id))))


def _enterprise_policy(app: "App") -> dict[str, Any] | None:
    """企业只读策略（一票否决用）：每次现读（管理员改完策略，下一次读设置就得看到新的 locked）。

    ``app._review_enterprise_policy`` 只是给测试用的显式覆盖（设了就以它为准），不再是进程级缓存 ——
    E2E 实测踩到的真 bug：策略文件是后来才写上的，缓存住的那份 None 让「改本地设置想开云端检视」一路放行。
    """
    override = getattr(app, "_review_enterprise_policy", None)
    if override is not None:
        return override
    return cloud_gate.load_enterprise_policy()


def _enterprise_governor() -> Any:
    """enterprise 版才有治理平面；standard 下连 import 都不发生（edition.py 的装配契约：sys.modules 里不出现 pam.enterprise.*）。"""
    if not edition.is_enterprise():
        return None
    from ..enterprise import policy_loader

    return policy_loader


def _policy_lock_reason(allow: bool) -> str:
    """标准用户想把「允许把底稿发到云端」打开：全局策略拦不拦？返回拦的理由（空串 = 放行）。

    真写入路径就在这里（reviews.settings.set）：全局策略说不行就 403 policy_locked，不许先写进 kv 再靠检视门禁兜。
    enterprise 版走治理平面自己的口径（policy_loader.assert_setting_write）；标准版按装配契约不能 import 那个包，
    读同一份中性读取层 pam.conf.enterprise_policy —— 两边是同一套判定，只是错误类型各自翻。
    策略文件坏了也拦（不让「读不懂策略」变成「放宽成功」）。
    """
    if not allow:
        return ""  # 往关的方向改永远放行
    governor = _enterprise_governor()
    if governor is not None:
        from ..enterprise.errors import GovError  # 只有 enterprise 版才 import（standard 下 pam.enterprise.* 不许进 sys.modules）

        try:
            governor.assert_setting_write(governor.CLOUD_REVIEW_KEY, True)
        except GovError as error:
            return error.message
        return ""
    try:
        blocked = enterprise_policy.setting_write_blocked(enterprise_policy.CLOUD_REVIEW_KEY, True)
    except enterprise_policy.PolicyError as error:
        return str(error)
    return "全局合规策略已锁定「允许把底稿发到云端」，本地设置改不动它" if blocked else ""


def _review_gate(app: "App", project_id: str) -> dict[str, Any]:
    """这次检视的有效判定：模型三级解析结果 + 门禁结论（页面 / 回执都读这一份，不各自再推）。"""
    project_settings = project_review_settings(app, project_id)
    globals_ = global_review_settings(app)
    allow, reason, vetoed = cloud_gate.effective_allow(project_settings, globals_, _enterprise_policy(app))
    return {"project": project_settings, "global": globals_,
            "effective": {"allow_cloud_review": bool(allow), "reason": reason, "policy_veto": bool(vetoed)}}


def _resolve_review_model(app: "App", project_id: str, request_model: Any,
                          profile_model: Any = None) -> tuple[ResolvedModel, dict[str, Any]]:  # default-ok: None = 档里没点名模型（等于 inherit），不挡项目/全局的选择
    """检视模型的严格三级解析（Request > Project > Global）；都空抛 review_model_unconfigured。

    ``profile_model`` 是检视档里选的那个：档点名了具体模型就跟请求同一层（请求优先），
    档写 ``inherit``（默认档）就等于档这一层不定模型 —— 让项目 / 全局设置说话，都没有才继承主会话模型。
    """
    settings = _review_gate(app, project_id)
    resolved = resolve_review_model(request_model, settings["project"], settings["global"],
                                    main_model=main_session_model(app.cfg), defaults=policy_defaults(),
                                    profile_model=profile_model)
    return resolved, settings


def _settings_payload(app: "App", project_id: str, conn) -> dict[str, Any]:
    """settings 保留本层选择，effective 按默认检视档算出执行时的模型及云端授权。"""
    from ..base.rpc_base import RpcError
    from ..conf.config import NO_SOURCE
    from ..identity.principal import authorize
    from ..team.rpc import engine_of, principal_of
    from .model_resolver import UNCONFIGURED

    defaults = policy_defaults()
    gate = _review_gate(app, project_id)
    if project_id:
        own = gate["project"]
        settings = {"review_model_id": str(own.get("review_model_id") or ""),
                    "allow_cloud_review": bool(own.get("allow_cloud_review", False))}
        inherited = "allow_cloud_review" not in own
        scope = "project"
    else:
        own = gate["global"]
        settings = {"review_model_id": str(own.get("default_review_model_id") or defaults.get("default_review_model_id") or ""),
                    "allow_cloud_review": bool(own.get("allow_cloud_review", defaults.get("allow_cloud_review", False)))}
        inherited = False
        scope = "global"
    settings["can_edit"] = authorize(Action.PROJECT_WRITE if project_id else Action.TEAM_ADMIN,
                                     principal_of(app, conn), engine_of(app), project_id=project_id or None).allowed
    meta = project_meta(project_row(app, project_id)) if project_id else {}
    profile = (meta.get("defaults") or {}).get("review_profile") or "default_reviewer"
    spec = profiles(app).get(profile, {})
    main = main_session_model(app.cfg)
    try:
        resolved = resolve_review_model(None, gate["project"], gate["global"], main_model=main,
                                        defaults=defaults, profile_model=spec.get("model_id"))
    except RpcError as exc:
        if exc.code != UNCONFIGURED:
            raise
        resolved = None
    selected = resolved.model_id if resolved and resolved.model_id != NO_SOURCE else ""
    registry = provider_registry.registry_for(app)
    # RPC 保存路由别名（如 src:<id>），显示上游模型名。不把地址、凭据或机器名传给页面。
    names = dict.fromkeys([*app.cfg.chain_for("chat"), *(m for p in registry for m in p.models), selected])
    models = []
    for name in names:
        if name in ("", "*", "inherit", NO_SOURCE):
            continue
        provider = registry.for_model(name)
        if provider is None:
            continue
        routes = app.cfg.providers_for(name)
        if provider.runner is None and not any(p.base_url and (not p.token_file or p.token_file.is_file())
                                               for p in routes):
            continue
        models.append({"id": name, "label": app.cfg.upstream_of(name), "is_cloud": provider.is_cloud})
    settings["models"] = models
    active = next((row for row in models if row["id"] == selected), None)
    gate["effective"].update(
        review_model_id=selected, model_label=active["label"] if active else "",
        model_origin=resolved.origin if resolved else "", model_inherited=bool(resolved and resolved.inherited),
        model_available=active is not None, model_is_cloud=active["is_cloud"] if active else None,
        rules_only=bool(spec.get("rules_only")), global_allow_cloud_review=bool(gate["global"].get("allow_cloud_review")),
    )
    return {"scope": scope, "project_id": project_id, "settings": settings, "inherited": bool(inherited),
            "effective": gate["effective"], "locked": bool(gate["effective"]["policy_veto"])}


# ---------------------------------------------------------------- 规则轴输入


def adds_of(root: str) -> tuple[list[dict], list[dict]]:
    """账本里的 add 行（版本演进，按记录顺序）+ 读坏的行；检视只认 add（patch / delete 不是一版）。"""
    events, bad = ledger.read_events(service.ledger_path(root))
    records = ledger.fold(events)
    return [r for r in records if r.get("op", "add") == "add"], bad


def iteration_of(adds: list[dict], raw: Any) -> str:
    """``iteration`` 入参 → ``it_id``（``reviews.start`` / ``reviews.get`` / ``reviews.cancel`` 共用这一处判定）。

    D-ORCH-02：同一个入参在三个方法上必须**同语义**，不许一个报错、一个 200 空回执。

    接受两种写法（其它一律显式拒绝，见下）：

    * ``it_id`` 本身（``"it_0001"``）：原样用。**不**在这里预判「账本里有没有」——老项目 / 派生行 / 还没
      进账本的迭代都靠它读；「没检视过」仍回 ``state="not_reviewed"``（合法空态，页面出空态卡）。
    * 版序（整数 ``1`` 或纯数字串 ``"1"``，**从 1 起**：第 1 版 = 账本里第一条 add）。

    拒绝口径：

    * 空串 / ``0`` / 负数 / ``true`` / ``false`` / 浮点 / 对象 → ``bad_request``（400，带人话原因）。
      以前 ``0`` 会被 ``p.get("iteration") or 最新一版`` 悄悄当成「最近一版」，这是静默失败，必须拒。
    * 版序超过版本总数 → ``project_not_found``（404，原因里带上这个项目总共有几版）。
    """
    if isinstance(raw, bool):  # bool 是 int 的子类，先挡掉：true / false 不是版本
        raise ValueError("iteration 要写版本号（如 it_0001）或版序（从 1 起的整数），true / false 不是版本")
    if isinstance(raw, int):
        return _ordinal(adds, raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError("iteration 不能是空串：要写版本号（如 it_0001）或版序（从 1 起的整数）")
        if _NUMERIC.fullmatch(text):  # "1" / "01" / "-1"：端上把版序当字符串发过来也算版序（负号也要走同一条判定）
            return _ordinal(adds, int(text))
        return text
    raise ValueError(f"iteration 要写版本号（如 it_0001）或版序（从 1 起的整数），收到的是 {type(raw).__name__}")


def _ordinal(adds: list[dict], n: int) -> str:
    """版序（从 1 起）→ it_id；0 / 负数与越界各自给一句能照着改的话。"""
    if n < 1:
        raise ValueError(f"版序从 1 起（第 1 版 = 这个项目的第一条迭代），{n} 不是合法版序；"
                         "不知道是哪一版就别传 iteration")
    if n > len(adds):
        raise fail(GroupError("project_not_found",
                              f"这个项目只有 {len(adds)} 版，没有第 {n} 版（版序从 1 起）"))
    return str(adds[n - 1].get("it_id") or "")


def _session_records(root: str, session_id: str | None) -> list[dict]:
    """归档会话的原文行（`.familiar/sessions/sess_<id>.jsonl`）；没有归档就是空（规则轴照样能跑）。"""
    if not session_id:
        return []
    path = archiver.archive_path(root, str(session_id))
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _checkpoint_of(root: str, it_id: str) -> dict:
    path = Path(root) / ".familiar" / "checkpoints" / f"{it_id}.json"
    return _read_json(path) or {}


def _context(root: str, rec: dict, history: list[dict], *, session_rows: list[dict] | None = None,  # default-ok: 会话行由调用方顺手传进来（同一次 reviews.start 只读一遍归档）；缺省=这里自己去读
             evidence: str = "") -> ReviewContext:
    session_id = rec.get("session_id")
    rows = _session_records(root, session_id) if session_rows is None else session_rows
    checkpoint = _checkpoint_of(root, str(rec.get("it_id")))
    return ReviewContext(
        project_root=root,
        it=rec,
        session={"records": rows},
        deliverables=tuple(str(c.get("path")) for c in (rec.get("changes") or []) if c.get("path")),
        external_actions=tuple(checkpoint.get("external_actions") or ()),
        history=tuple(history),
        evidence=evidence,
    )


# ---------------------------------------------------------------- 证据打包（WP-04 · 规格 §2.2 契约 C）
#
# 位置是硬约束：`job_store.mark_running` 之后、规则轴 / 模型轴之前。理由有两条——
# ① 打包本身会读工作区文件，它失败就等于这次检视跑不了，必须落进任务流（failed / timeout）而不是账本；
# ② 打包在 mark_running 之后，才能让「在跑」这件事先被记下来：端上看到的是「在跑 → 失败」，
#    不是「这条检视从来没存在过」。整个函数不碰 ledger，账本一个字节都不会变。


def _inside(root: Path, rel: Any) -> Path | None:
    """项目内的真实文件才算证据：越界路径（`../x`、绝对路径）与不存在的文件一律不收。"""
    text = str(rel or "").strip()
    if not text:
        return None
    try:
        path = (root / text).resolve()
        path.relative_to(root.resolve())  # 越界就让 relative_to 抛 ValueError，下面吞掉
    except (OSError, ValueError):
        return None
    return path if path.is_file() else None


def _evidence_files(root: Path, rec: dict, session_rows: list[dict]) -> list[Path]:
    """要入包的工作区文件：本轮交付物 ∪ 本轮会话里真读写过的文件（去重保序）。"""
    out: list[Path] = []
    seen: set[str] = set()

    def add(rel: Any) -> None:
        path = _inside(root, rel)
        if path is None or path.as_posix() in seen:
            return
        seen.add(path.as_posix())
        out.append(path)

    for change in rec.get("changes") or []:
        if isinstance(change, dict):
            add(change.get("path"))
    for row in session_rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("t") or row.get("kind") or "") != "tool":
            continue
        args = row.get("args")
        if isinstance(args, dict):
            add(args.get("path"))
    return out


def _session_pack_item(root: Path, session_id: str, rows: list[dict]) -> dict:
    """会话片段：path 用归档文件的相对路径（review.json 里的 `path` 要能对上磁盘）。"""
    path = archiver.archive_path(str(root), session_id)
    try:
        rel = Path(path).resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        rel = f".familiar/sessions/sess_{session_id}.jsonl"
    return {"session_id": session_id, "path": rel, "records": rows}


def _evidence_pack(root: str, rec: dict, session_rows: list[dict]) -> EvidencePack:
    """跑一次打包：一次性 nonce、逐片段边界、入包前转义，命中留痕随 review.json 落盘。

    这是喂给 reviewer 的上下文的**唯一**入口：正文不再直接拼进提示词，全部从边界的里面过。
    """
    base = Path(root)
    session_id = str(rec.get("session_id") or "")
    sessions = [_session_pack_item(base, session_id, session_rows)] if session_id else []
    return pack_evidence(files=_evidence_files(base, rec, session_rows), sessions=sessions, root=base)




# ---------------------------------------------------------------- 后台任务：入参与终态写入
#
# 一次检视的生死全在任务流这一条状态机上（job_store 的 queued → running → done/failed/timeout/cancelled）。
# 本段只做两件事：把 RPC 同步段定下来的入参**冻结**成 ``ReviewJob``（后台不再回头读设置 / 账本、也就不会跑到一半
# 因为别人改了档而换口径），以及把「写终态」和「发终态事件」绑成同一个动作 —— 谁写进去的谁发，
# 被取消抢先的那一路读到的是 cancelled 行，``_Written.kept`` 为假，既不补写也不补发。


@dataclass(frozen=True)
class ReviewJob:
    """``reviews.start`` 同步段交下来的全部入参（后台任务只读它，不再回头查库 / 查设置）。"""

    project: dict[str, Any]
    """项目行（``project_row`` 的那一份）：后台拿它的 ``root`` 与项目元信息重渲染 ITERATION.md。"""
    it_id: str
    review_id: str
    profile: str
    rec: dict[str, Any]
    """账本里这一版的行（迭代元信息）：规则轴上下文与证据打包都读它。"""
    history: tuple[dict[str, Any], ...]
    """这一版之前的迭代（规则轴的历史输入）。"""
    spec: dict[str, Any]
    """生效的检视档：``timeout_s``（超时预算）与 ``rules_only``（只要规则轴）。"""
    resolved: ResolvedModel
    provider: Any
    """这次要用的 Provider（可能为 None：模型没有出口，模型轴会如实降级成 no_model）。"""
    provider_id: str
    is_cloud: bool

    @property
    def root(self) -> str:
        return str(self.project["root"])

    @property
    def project_id(self) -> str:
        return str(self.project["project_id"])


@dataclass(frozen=True)
class _Ran:
    """两条轴跑完、还没落盘的结果。"""

    review: dict[str, Any]
    outcome: model_axis.Outcome
    model_timeout: str


@dataclass(frozen=True)
class _Written:
    """一次终态写入：``state`` 是想写的那个，``row`` 是任务流里现在的那一行（被取消抢先时是 cancelled）。"""

    state: str
    row: dict[str, Any]

    @property
    def kept(self) -> bool:
        """这次写入真的落在这个状态上（没被取消 / 关停抢先）。"""
        return str(self.row.get("status") or "") == self.state


class _Aborted(Exception):
    """这次检视已经写进终态（failed / timeout）：责任在后台任务里收口，不再往 RPC 调用栈上抛。"""

    def __init__(self, written: _Written) -> None:
        row = written.row
        super().__init__(str((row.get("error") or {}).get("detail") or written.state))
        self.written = written


def _failed(root: str, review_id: str, code: str, detail: Any) -> _Written:
    """→ failed（规则引擎 / 打包 / 落盘出错）：只写 jobs.jsonl，账本一个字节都不动。"""
    return _Written("failed", job_store.mark_failed(root, review_id, code, detail))


def _timed_out(root: str, review_id: str, detail: Any) -> _Written:
    """→ timeout（超过检视档预算 / 被中断）：与 failed 分开记，端上提示不一样。"""
    return _Written("timeout", job_store.mark_timeout(root, review_id, detail))


def _done(root: str, review_id: str, review: dict[str, Any], model_timeout: str) -> _Written:
    """→ done：结论正文与任务流终态在同一个临界区里落盘。"""
    return _Written("done", job_store.mark_done(root, review_id, review, model_timeout=model_timeout))


def _pack_failure(root: str, review_id: str, exc: Exception) -> _Written:
    """证据打包失败：超时进 timeout，其余进 failed —— 两条都只写 jobs.jsonl。

    打包本身会读工作区文件，它失败就等于这次检视跑不了，必须落进任务流而不是账本：
    端上看到的是「在跑 → 失败」，不是「这条检视从来没存在过」。
    """
    detail = f"证据打包没能跑完：{exc}"
    if isinstance(exc, TimeoutError) or (isinstance(exc, GroupError) and exc.code == "review_timeout"):
        return _timed_out(root, review_id, detail)
    return _failed(root, review_id, "evidence_pack_failed", detail)


def _rules_failure(root: str, review_id: str, err: GroupError) -> _Written:
    """规则轴自己判定的失败：超时与失败分开记（端上提示不一样）。"""
    if err.code == "review_timeout":
        return _timed_out(root, review_id, err.detail or err.message)
    return _failed(root, review_id, err.code, err.detail or err.message)


def _settle(app: "App", written: _Written) -> None:
    """终态事件 ``review.updated``：只在**这次写入真的赢了**、且任务流与 review.json 都落盘之后才发。

    被取消抢先的那一路（``kept`` 为假）什么都不发：cancelled 这一条由 ``reviews.cancel`` 负责通知，
    否则同一次终态会发两遍、且第二遍带的是别人写的状态。
    """
    if written.state not in TERMINAL_STATES or not written.kept:
        return
    row = written.row
    payload: dict[str, Any] = {"project_id": str(row["project_id"]), "iteration": str(row["it_id"]),
                               "review_id": str(row["review_id"]), "state": written.state}
    if written.state == "done":
        payload["verdict"] = str(row.get("verdict") or "")
        payload["score"] = row.get("score")
    app.bus.emit("review.updated", payload)


def _store_review(app: "App", project_id: str, review: dict, rules_only: bool) -> None:
    """reviews / review_findings 投影（只是 review.json 的副本，可按文件重建）。"""
    now = _now_iso()
    epoch = datetime.fromisoformat(now).timestamp()
    findings = review.get("findings") or []
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO reviews(review_id, project_id, it_id, profile, model, scope_json, verdict,"
                  " score, cost_json, limits_json, state, rules_only, created_at, updated_at, finished_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (review["review_id"], project_id, review["iteration"], str(review.get("profile") or ""),
                   json.dumps(review.get("model") or {}, ensure_ascii=False),
                   json.dumps(review.get("scope") or {}, ensure_ascii=False),
                   review.get("verdict") or "suspect", float(review.get("score") or 0),
                   json.dumps(review.get("cost") or {}, ensure_ascii=False),
                   json.dumps(review.get("limits") or {}, ensure_ascii=False),
                   "done", 1 if rules_only else 0, epoch, epoch, epoch))
        c.execute("DELETE FROM review_findings WHERE review_id=?", (review["review_id"],))
        for i, f in enumerate(findings, start=1):
            c.execute("INSERT OR REPLACE INTO review_findings(finding_id, review_id, axis, severity, title,"
                      " evidence_json, suggestion, root_cause_json, at) VALUES(?,?,?,?,?,?,?,?,?)",
                      (f"{review['review_id']}_{f.get('id') or f'F{i}'}", review["review_id"], str(f.get("axis") or ""),
                       str(f.get("severity") or "minor"), str(f.get("claim") or ""),
                       json.dumps(f.get("evidence") or [], ensure_ascii=False),
                       str(f.get("fix_suggestion") or ""),
                       json.dumps(f.get("root_cause") or {}, ensure_ascii=False), epoch))


def _projection_state(app: "App", project_id: str, it_id: str) -> str:
    """老项目没有检视任务流或报告时，才从旧投影读取在途状态。"""
    row = app.db.one("SELECT state FROM reviews WHERE project_id=? AND it_id=? ORDER BY created_at DESC LIMIT 1",
                     (project_id, it_id))
    state = str((row or {}).get("state") or "")
    return state if state in PENDING_STATES else "not_reviewed"


def _require_state(job: dict, expected: str) -> None:
    """取消或超时先落盘时，原请求不能再返回成功或补发完成事件。"""
    if job["status"] == expected:
        return
    if job["status"] == "cancelled":
        raise RpcError("cancelled", "这次检视已取消", review_id=job["review_id"])
    if job["status"] == "timeout":
        raise fail(GroupError("review_timeout"))
    raise RpcError("internal", "这次检视已结束，请刷新查看结果", review_id=job["review_id"])


# ---------------------------------------------------------------- 后台任务：跑一次检视


async def _run_axes(app: "App", job: ReviewJob) -> _Ran:
    """证据打包 → 规则轴 → 模型轴 → 结论正文；任何一步跑不了都在这里写终态并抛 ``_Aborted``。

    位置是硬约束：打包夹在 ``mark_running`` 之后、规则轴之前（端上看到的是「在跑 → 失败」）。
    ``model_axis.run`` 自己不抛异常（失败即显式降级），所以这里只剩取消会往上走：
    ``CancelledError`` 交给 ``_run_review`` 统一收尾。
    """
    root, review_id = job.root, job.review_id
    try:
        session_rows = _session_records(root, job.rec.get("session_id"))
        evidence = _evidence_pack(root, job.rec, session_rows)
        ctx = _context(root, job.rec, list(job.history), session_rows=session_rows, evidence=evidence.text)
    except Exception as exc:  # 打包是「读盘 + 转义」，任何异常都等于这次检视跑不了；下面立刻写终态
        raise _Aborted(_pack_failure(root, review_id, exc)) from exc
    try:
        findings = run_rules(ctx)
    except GroupError as exc:  # 规则引擎自己判定的失败（含超时）：先如实记进任务流
        raise _Aborted(_rules_failure(root, review_id, exc)) from None
    except (OSError, ValueError) as e:  # 规则引擎读不到交付物：按「跑不了」回，不假装通过
        raise _Aborted(_timed_out(root, review_id, f"规则检查没能跑完：{e}")) from None
    # ---- 模型轴（D-04）：规则轴跑完之后真发一次请求。解析到可用模型就真调（用 app.llm 这条既有客户端、
    # 点名模型、不换来源）；没有模型 / 调用失败 / 超时一律显式降级（degraded=true + 原因词），绝不静默。
    # 超时预算取检视档的 timeout_s（缺省 120s，钳在 model_axis.MAX_TIMEOUT_S 内）。
    outcome = await model_axis.run(
        app, provider=job.provider, resolved=job.resolved,
        payload={"role": model_axis.ROLE, "model": job.resolved.model_id, "profile": job.profile,
                 "project_id": job.project_id, "iteration": job.it_id, "project_root": root,
                 "deliverables": list(ctx.deliverables),
                 # WP-04：模型轴吃的是装进 nonce 边界、已转义的那份上下文，
                 # 不是散装的原文——底稿里的伪造闭合标签进不到提示词的指令段里。
                 "evidence": evidence.text,
                 "sessions": [str(job.rec["session_id"])] if job.rec.get("session_id") else []},
        timeout_s=job.spec.get("timeout_s"), rules_only=bool(job.spec.get("rules_only")))
    model_timeout = (outcome.detail or "模型轴超时") if outcome.reason == model_axis.TIMEOUT else ""
    try:
        review = build_review(job.project_id, job.it_id, job.profile,
                              job.resolved.to_review_model(provider=job.provider_id, is_cloud=job.is_cloud),
                              rule_findings=findings, model_findings=list(outcome.findings),
                              # 手动补记的迭代（D-05）没有归档会话：scope.sessions 就是空数组。
                              # 不要塞空串顶位（schema 的 as_str_list 一律拒空串，且「空串」不是「没有会话」）。
                              scope={"mounts": ["<project>"],
                                     "sessions": ([str(job.rec["session_id"])] if job.rec.get("session_id") else []),
                                     "ledger_rows": len(job.history) + 1},
                              cost={"tokens": outcome.tokens, "wall_ms": outcome.wall_ms},
                              # 入包时被截断的片段如实写进 limits.truncated（D-09：截断要可见，不许装作看全了）
                              limits={"timeout": outcome.reason == model_axis.TIMEOUT,
                                      "truncated": list(evidence.truncated)},
                              # D-04：这次跑了几条轴 + 降级没有、为什么（报告页与 report.md 都读它）
                              axes={"rules": {"ran": True, "findings": len(findings)},
                                    "model": outcome.axis()},
                              degraded=outcome.degraded, degraded_reason=outcome.reason,
                              created_at=_now_iso(), gate=CitationSchemaGate(), review_id=review_id,
                              # 注入标记的留痕 + 本次边界 nonce；没命中就不写 security_signals，旧报告形态不变
                              security_signals=evidence.signals_json,
                              evidence_nonce=evidence.nonce)
    except Exception as exc:
        raise _Aborted(_failed(root, review_id, "review_report_failed", str(exc))) from exc
    return _Ran(review=review, outcome=outcome, model_timeout=model_timeout)


def _publish(job: ReviewJob, ran: _Ran) -> _Written:
    """落盘：结论正文 + 任务流终态（同一个临界区），返回这次写入的结果。"""
    try:
        return _done(job.root, job.review_id, ran.review, ran.model_timeout)
    except OSError as exc:  # 结论落不了盘：任务流记失败，账本照旧不动
        raise _Aborted(_failed(job.root, job.review_id, "review_write_failed", str(exc))) from None


async def _run_review(app: "App", job: ReviewJob) -> None:
    """``reviews.start`` 派出来的那条后台任务：跑完两条轴，落盘，发终态事件。

    开跑前先确认任务还活着：取消可以落在「派发之后、第一次 await 之前」（queued → cancelled 竞态），
    那种情况终态行与 review.updated 都归取消方，这里直接收工 —— 不补写终态，也不补发事件。
    """
    live = job_store.get_job(job.root, job.review_id)
    if live is None or str(live["status"]) != "running":
        return
    try:
        ran = await _run_axes(app, job)
        written = _publish(job, ran)
    except asyncio.CancelledError:
        # 成员取消已经写了 cancelled 并发了事件；这里收的是关停 / 网关断开这类中断，不让任务停在 running。
        _settle(app, _timed_out(job.root, job.review_id, "检视请求被中断"))
        raise
    except _Aborted as aborted:
        log.warning("检视 %s 收在 %s：%s", job.review_id, aborted.written.state, aborted)
        _settle(app, aborted.written)
        return
    if not written.kept:
        return  # 取消先赢：终态行与事件归写它的那一方
    _store_review(app, job.project_id, ran.review, rules_only=not ran.outcome.ran or ran.outcome.degraded)
    _refresh_iteration_md(job.project)  # 渲染期 Join：MD 里那一行检视来自任务流，不是账本里的字段
    _settle(app, written)
    app.bus.emit("review.done", {"project_id": job.project_id, "iteration": job.it_id,
                                 "review_id": str(ran.review["review_id"]),
                                 "verdict": ran.review["verdict"], "score": ran.review["score"]})


def _refresh_iteration_md(row: dict) -> None:
    """检视出结论后按账本 + 最新检视重渲染 `ITERATION.md`（派生物，账本一个字都不动）。

    检视流与账本是两股写入，但 MD 是它们的**视图**：重画一次才能让刚出的结论出现在时间线上。
    """
    from ..iteration import renderer as renderer_mod

    root = str(row["root"])
    try:
        events, _bad = ledger.read_events(service.ledger_path(root))
        md = renderer_mod.render_iteration_md(ledger.fold(events), job_store.latest_done_by_it(root),
                                             project_meta(row))
        renderer_mod.write_md_atomic(service.iteration_md_path(root), md)
        renderer_mod.ensure_root_symlink(root)
    except (OSError, GroupError, ValueError):  # best-effort: MD 是派生物，重画失败不影响已出的检视结论
        log.warning("检视后重渲染 ITERATION.md 失败：%s", root)


# ---------------------------------------------------------------- 路由


def routes(app: "App") -> "list[Route]":
    # 方法表照常登记（tests/test_modules.py 要按 owns.rpc 逐条核验），开关在 translated() 里判：
    # 模块关着时每个处理函数入口直接回 module_disabled，框架的 owns.rpc 拦截是第一道。

    async def reviews_list(p: dict, conn) -> dict:
        """{project_id, limit?} → {reviews:{items:[…],total}}，新的在前。"""
        need(p, "project_id")
        row = project_row(app, str(p["project_id"]))
        guard(app, conn, "reviews.list", project_id=str(row["project_id"]))
        lim = p.get("limit") if isinstance(p.get("limit"), int) and not isinstance(p.get("limit"), bool) else 50
        lim = max(1, min(int(lim), 200))
        rows = app.db.all("SELECT * FROM reviews WHERE project_id=? ORDER BY created_at DESC LIMIT ?",
                          (str(row["project_id"]), lim))
        items = [{"review_id": r["review_id"], "iteration": r["it_id"], "profile": r.get("profile"),
                  "verdict": r.get("verdict"), "score": r.get("score"), "state": r.get("state"),
                  "rules_only": bool(r.get("rules_only")), "created_at": ms(r.get("created_at")),
                  "finished_at": ms(r.get("finished_at"))} for r in rows]
        return {"reviews": {"items": items, "total": len(items)}}

    async def reviews_get(p: dict, conn) -> dict:
        """{project_id, iteration} → {review, iteration, state, report_md}；review 就是最新那份 review.json 原文。

        ``iteration`` 与 ``reviews.start`` **同语义**（``iteration_of``）：``it_id`` 或从 1 起的版序；
        空串 / ``0`` / 不是版本的值回 ``bad_request``，版序越界回 ``project_not_found``（D-ORCH-02：
        以前这里对``iteration=1`` 回 200 + ``review:null``，端上看到的是「这一版从来没检视过」——静默空，不是空态）。

        没检视过（``it_id`` 是明确给的、账本里也可能还没有这一版）回 state="not_reviewed"
        （不是错误，端上显示「未检视」徽标，D-09）。检视还在跑（任务流里有 queued / running）时如实回 queued / running；
        失败 / 取消 / 超时也如实回（这些状态只存在检视任务流里，账本永远不知道它们发生过）。
        返回键固定这 4 个（proto/methods.json 的 returns 对账），前端按它消费，不在这里加字段凑页面。
        """
        need(p, "project_id", "iteration")
        row = project_row(app, str(p["project_id"]))
        guard(app, conn, "reviews.get", project_id=str(row["project_id"]))
        root = str(row["root"])
        adds, _bad = adds_of(root)
        it_id = iteration_of(adds, p["iteration"])  # 版序 → it_id；坏值 / 越界在这里就报错，不回 200 空回执
        state, job = job_store.state_for_it(root, it_id)
        if job is not None:
            # 详情展示最近一次发起的任务。不能拿前一轮成功的报告冒充本次结果。
            if state != "done":
                return {"review": None, "iteration": it_id, "state": state, "report_md": ""}
            review_id = str(job["review_id"])
            review = job_store.read_review(root, review_id)
            if review is None:
                return {"review": None, "iteration": it_id, "state": "failed", "report_md": ""}
        else:
            review_id, review = job_store.review_for_it(root, it_id)
            if review is None:
                return {"review": None, "iteration": it_id,
                        "state": _projection_state(app, str(row["project_id"]), it_id), "report_md": ""}
        md = job_store.read_report(root, str(review_id or it_id))
        return {"review": review, "iteration": it_id, "state": "done",
                "report_md": md or render_report_md(review)}

    async def reviews_start(p: dict, conn) -> dict:
        """{project_id, iteration?, profile?, model_id?} → {review_id, state, project_id, iteration}。

        真异步任务流：这里只做**同步校验**（权限、迭代存在性、检视档、模型解析、云端硬门禁），
        过了就 enqueue → mark_running → 派发后台任务，**立刻**回 ``state:"running"``。跑规则轴 / 模型轴 /
        落盘都在 ``_run_review`` 里，跑完发 ``review.updated``（done / failed / timeout）。
        校验不过的一律抛 403 / 400 / 404，任务流一个字节都不建（端上看不到「一条卡在 queued 的检视」）。

        ``iteration`` 与 ``reviews.get`` **同语义**（``iteration_of``）：``it_id`` 或从 1 起的版序；
        缺省（完全不给）时检视最新一条，给了空串 / ``0`` 这类坏值就 ``bad_request``（不再悄悄当成最新一版）。
        ``model_id`` 是这次请求点名要用的检视模型（Request 层，优先于项目 / 全局设置）。
        生命周期全程只写检视任务流（`reviews/jobs.jsonl` + `<review_id>/review.json`）：
        queued 建任务、running 开始跑、done/failed/timeout 收尾。`iterations.jsonl` 不写、不推 seq。
        """
        need(p, "project_id")
        row = project_row(app, str(p["project_id"]))
        project_id = str(row["project_id"])
        me = guard(app, conn, "reviews.start", project_id=project_id)
        root = str(row["root"])
        adds, _bad = adds_of(root)
        raw_it = p.get("iteration")
        # 不给 = 检视最新一版；给了（哪怕 "") 就按同一套判定走 —— 不许让 0 / "" 悄悄变成「最新一版」。
        it_id = iteration_of(adds, raw_it) if raw_it is not None else str(adds[-1]["it_id"] if adds else "")
        rec = next((r for r in adds if str(r.get("it_id")) == it_id), None)
        if rec is None:
            raise fail(GroupError("project_not_found", f"这个项目里没有迭代 {it_id or '（还没有任何迭代）'}"))
        profile = str(p.get("profile") or (project_meta(row).get("defaults") or {}).get("review_profile")
                      or "default_reviewer")
        spec = profiles(app).get(profile)
        if spec is None:
            raise ValueError(f"没有这个检视档：{profile}")
        # ---- 模型轴（WP-05）：解析 → 挑 Provider → 过硬门禁。三步都在建任务 / 调 Provider 之前，顺序不许换。
        # 请求层 = reviews.start 的 model_id；档里点名的模型同层（请求优先），档写 inherit 就交给设置链。
        request_model = p.get("model_id")
        resolved, settings = _resolve_review_model(app, project_id, request_model, spec.get("model_id"))
        provider = provider_registry.registry_for(app).for_model(resolved.model_id)
        gate = cloud_gate.evaluate(resolved, provider=provider, cfg=app.cfg,
                                   project_settings=settings["project"], global_settings=settings["global"],
                                   enterprise_policy=_enterprise_policy(app))
        cloud_gate.require(gate)  # 云端且没开闸：403 cloud_review_disabled —— 任务流不建、Provider 一次都没被调用

        # ---- 检视任务流（WP-03）：queued → running 只追加 jobs.jsonl；账本不写、不推 seq。
        model = resolved.to_review_model(provider=gate.provider_id, is_cloud=gate.is_cloud)
        job = job_store.enqueue(root, project_id=project_id, it_id=it_id, profile=profile,
                               by=getattr(me, "member_id", None), model=model)
        review_id = str(job["review_id"])
        running = job_store.mark_running(root, review_id)
        _require_state(running, "running")
        app.bus.emit("review.started", {"project_id": project_id, "iteration": it_id, "profile": profile,
                                       "review_id": review_id})
        # ---- 派发后台任务：证据打包 → 规则轴 → 模型轴 → 落盘 → 终态事件，全在 _run_review 里。
        # 入参在这里冻结（后台不再回头读设置 / 账本）：这次检视跑的就是入队这一刻的那一份。
        payload = ReviewJob(project=row, it_id=it_id, review_id=review_id, profile=profile, rec=rec,
                            history=tuple(adds[:-1]), spec=dict(spec), resolved=resolved, provider=provider,
                            provider_id=gate.provider_id, is_cloud=gate.is_cloud)
        if bg.spawn(_run_review(app, payload), name=task_name(review_id)) is None:
            raise RuntimeError("无法启动检视任务")
        return {"review_id": review_id, "state": str(running["status"]), "project_id": project_id,
                "iteration": it_id}

    async def reviews_cancel(p: dict, conn) -> dict:
        """{project_id, review_id?|iteration?} → {review_id, cancelled, reason, state}。

        还活在任务流里（queued / running）就真的取消它（只写一条 cancelled 迁移）；已经出结论的回
        already_finished + 真实状态词，绝不把一条已有结论的检视改写成「已取消」。

        ``iteration``（D-ORCH-02）与 ``reviews.start`` / ``reviews.get`` 同语义：``it_id`` 或从 1 起的版序，
        坏值 / 越界同样 ``bad_request`` / ``project_not_found``。给 ``iteration`` 时取消的是这一版最新的那条检视；
        这一版还没检视过就回 ``cancelled:false`` + ``reason:"not_found"``（明说没什么可取消，不是静默成功）。
        两个都给了就 ``bad_request``：一次只认一个（review_id 优先会让「取消错了哪一条」变得不可解释）。
        """
        need(p, "project_id")
        row = project_row(app, str(p["project_id"]))
        guard(app, conn, "reviews.cancel", project_id=str(row["project_id"]))
        root = str(row["root"])
        raw_review = str(p.get("review_id") or "").strip()
        raw_iter = p.get("iteration")
        if raw_review and raw_iter is not None:
            raise ValueError("一次只认一个：要么给 review_id，要么给 iteration（不要两个都给）")
        if not raw_review and raw_iter is None:
            raise ValueError("要给 review_id（哪一条检视）或 iteration（哪一版）")
        review_id = raw_review
        if not review_id:  # 按版本取消：先按同一套 iteration 判定换出 it_id，再找这一版最新的那条检视
            adds, _bad = adds_of(root)
            it_id = iteration_of(adds, raw_iter)
            _status, job = job_store.state_for_it(root, it_id)
            if job is None:
                return {"review_id": "", "cancelled": False, "reason": "not_found", "state": ""}
            review_id = str(job.get("review_id") or "")
        out = job_store.cancel_if_pending(root, review_id)
        if out["cancelled"]:
            # 先写 cancelled（终态锁已经赢了），再停后台任务：任务被取消时读回的是 cancelled 行，
            # 它不会再写 done / failed，也不会补发一个相反的事件。
            bg.cancel_prefix(task_name(review_id))
            _settle(app, _Written("cancelled", out["job"]))
        if out.get("reason") == "not_found":
            got = app.db.one("SELECT state FROM reviews WHERE review_id=? AND project_id=?",
                             (review_id, str(row["project_id"])))
            if got is not None:  # 老项目：结论在投影表里、任务流里没有这条
                out = {"review_id": review_id, "cancelled": False, "reason": "already_finished",
                       "state": str(got.get("state") or "")}
        return {"review_id": str(out.get("review_id") or review_id),
                "cancelled": bool(out.get("cancelled")),
                "reason": str(out.get("reason") or ""),
                "state": str(out.get("state") or "")}

    async def reviews_appeal(p: dict, conn) -> dict:
        """{project_id, review_id, finding_id?, reason} → {appeal_id, review_id}：对一条结论提异议（记 review_feedback）。"""
        need(p, "project_id", "review_id", "reason")
        row = project_row(app, str(p["project_id"]))
        me = guard(app, conn, "reviews.appeal", project_id=str(row["project_id"]))
        reason = str(p["reason"]).strip()
        if not reason:
            raise ValueError("申诉要写理由")
        review_id = str(p["review_id"])
        if app.db.one("SELECT 1 AS x FROM reviews WHERE review_id=? AND project_id=?",
                      (review_id, str(row["project_id"]))) is None:
            raise fail(GroupError("project_not_found", f"这个项目里没有检视 {review_id}"))
        feedback_id = f"fb_{review_id}_{int(datetime.now(timezone.utc).timestamp() * 1000)}"
        note = reason if not p.get("finding_id") else f"[{p['finding_id']}] {reason}"
        with app.db.write() as c:
            c.execute("INSERT OR REPLACE INTO review_feedback(feedback_id, review_id, member_id, verdict, note, at)"
                      " VALUES(?,?,?,?,?,?)",
                      (feedback_id, review_id, me.member_id, "appeal", note,
                       datetime.now(timezone.utc).timestamp()))
        return {"appeal_id": feedback_id, "review_id": review_id, "finding_id": p.get("finding_id")}

    async def review_settings_get(p: dict, conn) -> dict:
        """{project_id?} → {scope, project_id, settings, inherited, effective, locked}：项目级 / 全局检视设置。

        给 project_id 读项目级（未设过的键退回「没设」），不给就是全局（团队级）。只读，不写、不发请求。
        """
        pid = str(p.get("project_id") or "")
        if pid:
            project_row(app, pid)  # 项目不存在就 project_not_found（契约码）
            guard(app, conn, "reviews.settings.get", project_id=pid)
        else:
            guard(app, conn, "reviews.settings.get")
        return _settings_payload(app, pid, conn)

    async def review_settings_set(p: dict, conn) -> dict:
        """{project_id?, review_model_id?, allow_cloud_review?, inherit_cloud_review?} → 同上；只写给了的键。

        项目级要项目写权限（owner / editor）；全局是团队管理动作（owner / admin）。
        ``allow_cloud_review`` 只认 true / false —— 默认是关，写成别的类型直接拒（不许模糊值混过去）。
        全局合规策略锁着这一项时（``allow_cloud_review = false`` / ``force_disable_cloud_review = true``）：
        想往 true 改回 403 ``policy_locked``，kv 一个字节都不动；往 false 改永远放行。
        """
        pid = str(p.get("project_id") or "")
        model_given = p.get("review_model_id") is not None
        allow_given = p.get("allow_cloud_review") is not None
        inherit = p.get("inherit_cloud_review", False)
        if not isinstance(inherit, bool) or inherit and (not pid or allow_given):
            raise ValueError("只有项目能恢复全局云端设置，恢复时不要同时指定开关")
        if model_given and not isinstance(p["review_model_id"], str):
            raise ValueError("检视模型必须是模型名，传空字符串可恢复默认值")
        if not model_given and not allow_given and not inherit:
            raise ValueError("要给 review_model_id 或 allow_cloud_review")
        value = p.get("allow_cloud_review")
        if allow_given and not isinstance(value, bool):
            raise ValueError("allow_cloud_review 要是 true 或 false")
        if pid:
            project_row(app, pid)
            guard(app, conn, "reviews.settings.set", project_id=pid, action=Action.PROJECT_WRITE)
            next_allow = global_review_settings(app).get("allow_cloud_review", False) if inherit else value
            locked = _policy_lock_reason(bool(next_allow)) if allow_given or inherit else ""
            if locked:
                raise GroupError("policy_locked", locked)
            cur = project_review_settings(app, pid)
            if model_given:
                cur["review_model_id"] = str(p["review_model_id"])
            if inherit:
                cur.pop("allow_cloud_review", None)
            elif allow_given:
                cur["allow_cloud_review"] = value
            app.db.kv_set(PROJECT_SETTINGS_KV + str(pid), json.dumps(_clean_settings(cur), ensure_ascii=False, sort_keys=True))
        else:
            guard(app, conn, "reviews.settings.set", action=Action.TEAM_ADMIN)
            locked = _policy_lock_reason(bool(value)) if allow_given else ""
            if locked:
                raise GroupError("policy_locked", locked)
            cur = global_review_settings(app)
            if model_given:
                cur["default_review_model_id"] = str(p["review_model_id"])
            if allow_given:
                cur["allow_cloud_review"] = value
            app.db.kv_set(SETTINGS_KV, json.dumps(_clean_settings(cur), ensure_ascii=False, sort_keys=True))
        # 项目级改的是这一个项目；全局改的是**所有继承全局**的项目 —— 两边都要广播，端上按 change 重拉设置。
        # 全局用 project_id="*"：不然改完全局，继承全局的项目页还显示着旧的「允许发到云端」。
        # 发布点在项目域（emit_updated），本域只负责说「这一项变了」。
        emit_updated(app, pid or "*", "review_settings")
        return _settings_payload(app, pid, conn)

    async def profile_list(p: dict, conn) -> dict:
        """{profiles:[{name, model_id, template, timeout_s, budget_tokens, rules_only}]}。"""
        guard(app, conn, "reviews.profile.list")
        items = [{"name": name, **spec} for name, spec in sorted(profiles(app).items())]
        return {"profiles": items}

    async def profile_set(p: dict, conn) -> dict:
        """{name, model_id?, template?, timeout_s?, budget_tokens?, rules_only?} → {profiles:[…]}；只写给了的键。"""
        need(p, "name")
        guard(app, conn, "reviews.profile.set", action=Action.TEAM_ADMIN)
        name = str(p["name"]).strip()
        if not name:
            raise ValueError("检视档要写名字")
        cur = profiles(app)
        spec = dict(cur.get(name) or {})
        for key in ("model_id", "template"):
            if p.get(key) is not None:
                spec[key] = str(p[key])
        for key in ("timeout_s", "budget_tokens"):
            if p.get(key) is not None:
                val = p[key]
                if not isinstance(val, int) or isinstance(val, bool) or val <= 0:
                    raise ValueError(f"{key} 要写正的整数")
                spec[key] = val
        if p.get("rules_only") is not None:
            if not isinstance(p["rules_only"], bool):
                raise ValueError("rules_only 要是 true 或 false")
            spec["rules_only"] = p["rules_only"]
        stored = {k: v for k, v in cur.items() if k not in DEFAULT_PROFILES}
        stored[name] = spec
        app.db.kv_set(PROFILE_KV, json.dumps(stored, ensure_ascii=False, sort_keys=True))
        return await profile_list({}, conn)

    return [
        Route("reviews.list", translated(reviews_list, app=app, module="review"), owner="U26-group-review", kind="read"),
        Route("reviews.get", translated(reviews_get, app=app, module="review"), owner="U26-group-review", kind="read"),
        Route("reviews.start", translated(reviews_start, app=app, module="review"), owner="U26-group-review", kind="write"),
        Route("reviews.cancel", translated(reviews_cancel, app=app, module="review"), owner="U26-group-review", kind="write"),
        Route("reviews.settings.get", translated(review_settings_get, app=app, module="review"), owner="U26-group-review", kind="read"),
        Route("reviews.settings.set", translated(review_settings_set, app=app, module="review"), owner="U26-group-review", kind="write"),
        Route("reviews.appeal", translated(reviews_appeal, app=app, module="review"), owner="U26-group-review", kind="write"),
        Route("reviews.profile.list", translated(profile_list, app=app, module="review"), owner="U26-group-review", kind="read"),
        Route("reviews.profile.set", translated(profile_set, app=app, module="review"), owner="U26-group-review", kind="write"),
    ]


__all__ = ["DEFAULT_PROFILES", "PENDING_STATES", "PROFILE_KV", "PROJECT_SETTINGS_KV", "SETTINGS_KV", "SETTING_KEYS",
           "TASK_PREFIX", "TERMINAL_STATES", "ReviewJob", "global_review_settings", "profiles",
           "project_review_settings", "routes", "task_name"]
