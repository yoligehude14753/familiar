# 年度报告的插件边界：模块注册表之外，所有与核心通用层的连接都在这里实现并登记。
# 三个通用 hook：
#   1) first_screen / direct_action：首屏推荐、直接动作校验与执行，以及旧主动卡的直接动作认领；
#   2) delegated_job：独立后台任务接入「交办的事」和只读过程查看；
#   3) deliverable_card / guest_view_owner：产物交付方、分享页、访客只读 HTML（默认隐藏完整长信）。
# 通用核心文件不认识 annual_report 这个名字，只通过这里登记的 provider / hooks 取值。
from __future__ import annotations

import json
import logging
import re
import sys
from types import SimpleNamespace
from urllib.parse import urlencode

from ..base import clock, locale as i18n, toolresult
from ..base.loop_contract import ToolCallRef
from ..chat import first_screen
from ..chat.presentations import card_id
from ..conf import familiar_env
from ..model.llm import ToolCall
from ..store.db import new_id

log = logging.getLogger("pam.annual_report.plugin")

OWNER = "annual_report"
MODULE_ID = "annual_report"
VIEWER_MODE = "annual_view"
VIEWER_PAGE = "/annual-report-viewer.html"
SHARE_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{24}")
VIEW_MAX_BYTES = 2 * 1024 * 1024
_DATA_SCRIPT = re.compile(
    r'<script\b[^>]*\bid=["\']pam-wrapped-data["\'][^>]*>(.*?)</script>',
    re.S | re.I,
)
STALE_SHARE = "这张年报卡片来自上一版，请打开最新报告后再分享"
STALE_SHARE_EN = "This annual-report card is from an earlier version. Open the latest report before sharing."
def _relay_view(app) -> tuple[str, str] | None:
    from ..works.artifacts import relay_origin

    if app is None:
        return None
    cfg = app.cfg
    if app.access.mode() == "lan" or not cfg.relay_active:
        return None
    site = (familiar_env.get("PAM_SITE_URL", cfg.data_dir) or "").rstrip("/")
    relay = relay_origin(cfg.relay_url)
    return (site, relay) if site.startswith("https://") and relay else None


class DeliveryHooks:
    """交付产物 / 访客查看 owner hooks（artifacts / widget / files_http / gateway 读取）。"""

    card_flag = "annual_report"
    token_re = SHARE_TOKEN_RE

    def __init__(self, app=None):
        self.app = app

    # ---------- 创建 / 更新产物元数据 ----------
    def initial_meta(self, title: str | None) -> dict:
        meta = {"title_source": "auto"}
        if title:
            meta["auto_title"] = title
        return meta

    def auto_title(self, meta: dict, title: str, *, language=None, year=None, sha256=None,
                   user_named: bool = False, row_title: str | None = None) -> tuple[str, int | None, str | None]:
        stored_title = str(row_title or "") if user_named else title
        version = int(meta.get("report_version") or 0) + 1
        return stored_title, version, None

    def card_meta(self, meta: dict) -> dict:
        return {"annual_report": True}

    def list_fields(self, meta: dict) -> dict:
        version = meta.get("report_version")
        return {"annual_report": True, "version": version, "artifact_version": version}

    def is_version_bound(self, meta: dict) -> bool:
        return meta.get("report_version") is not None or bool(meta.get("report_sha256"))

    def card_matches(self, data: dict, artifact_id: str) -> bool:
        return data.get("annual_report") is True and data.get("artifact_id") == artifact_id

    def share_conflict_message(self, lang: str) -> str:
        return STALE_SHARE_EN if lang == "en" else STALE_SHARE

    # ---------- 访客查看 / 分享 ----------
    def can_guest_view(self, row: dict, meta: dict) -> bool:
        return row.get("kind") == "html" and meta.get("delivery_owner") == OWNER

    def viewer_mode(self) -> str:
        return VIEWER_MODE

    def viewer_page(self) -> str:
        return VIEWER_PAGE

    def viewer_fragment(self, token: str) -> str | None:
        relay_view = _relay_view(self.app)
        if not relay_view or self.app is None:
            return None
        _site, relay = relay_view
        return urlencode({"relay": relay, "host_id": self.app.keys.host_id,
                          "core_pub": self.app.keys.pub_b64, "token": token})

    def max_bytes(self) -> int:
        return VIEW_MAX_BYTES

    def share_view_field(self) -> str:
        return "annual_view_url"

    def guest_html(self, body: bytes) -> bytes | None:
        """分享 / 导出 HTML 默认隐藏完整长信：完整委托 render.guest_html，识别出的年报注入点解析失败即拒绝，绝不返回原始完整字节。"""
        try:
            from . import render as annual_render
        except ImportError as exc:
            log.warning("年报分享：渲染模块不在，拒绝返回含完整长信的产物（%r）", exc)
            return None
        guest_html = getattr(annual_render, "guest_html", None)
        if callable(guest_html):
            try:
                html = guest_html(body, include_full_letter=False)
            except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError,
                    UnicodeError, LookupError, ArithmeticError, ImportError) as exc:
                log.warning("年报分享：guest_html 失败（%r），不返回含完整长信的版本", exc)
                return None
            if not isinstance(html, (bytes, bytearray)) or not html:
                return None
            # 已出现 pam-wrapped-data 注入点却原样返回原始字节：说明渲染器没能安全重出访客版，
            # 宁可拒绝也不能把可能含完整长信的原文交给访客。
            if bytes(html) == bytes(body) and b"pam-wrapped-data" in bytes(body):
                return None
            return bytes(html)
        # 老 render 没有 guest_html：保留等效重渲染兜底；识别出注入点但损坏 / 截断 / 缺 census
        # 时返回 None，绝不回退到含完整长信的原始字节。
        if not isinstance(body, (bytes, bytearray)):
            return None
        raw = bytes(body)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None if b"pam-wrapped-data" in raw else raw
        found = list(_DATA_SCRIPT.finditer(text))
        if not found:
            return None if "pam-wrapped-data" in text else raw
        if len(found) != 1:
            return None
        try:
            payload = json.loads(found[0].group(1))
        except (TypeError, ValueError):
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("census"), dict):
            return None
        render_html = getattr(annual_render, "render_html", None)
        if not callable(render_html):
            log.warning("年报分享：render.render_html 不在，拒绝返回含完整长信的产物")
            return None
        kwargs = {
            "census": payload.get("census"),
            "narrative": payload.get("narrative") or {},
            "semantic": payload.get("semantics") or {},
            "themes": payload.get("themes") or {},
            "angles": payload.get("angles") or {},
            "lang": payload.get("lang") or "zh",
            "theme": payload.get("theme") or "auto",
            "include_full_letter": False,
        }
        try:
            html = render_html(**kwargs)
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError,
                UnicodeError, LookupError, ArithmeticError, ImportError) as exc:
            log.warning("年报分享重渲染失败（%r），不返回含完整长信的版本", exc)
            return None
        if not isinstance(html, str) or not html:
            return None
        return html.encode("utf-8")


class DirectActionProvider:
    """首屏 / 直接动作 / 旧主动卡插件。"""

    main_only = True
    run_keys = ("annual_report_trigger", "annual_report_trigger_year")

    def __init__(self, app=None):
        self.app = app

    def recommendations(self, app, fs) -> list[dict]:
        mods = getattr(app, "modules", None)
        if mods is not None and not mods.enabled(MODULE_ID):
            return []
        year = clock.now_local().year
        return [{
            "owner": OWNER,
            "action": "generate",
            "args": {"year": year},
            "text_zh": f"帮我生成 {year} AI 年报",
            "text_en": f"Generate my {year} AI year in review",
            "independent_turn": True,
            "main_only": True,
            "projection": {"kind": OWNER, "by": "trigger", "id_prefix": "fs_annual_"},
        }]

    def owns_starter_id(self, starter_id: str) -> bool:
        return isinstance(starter_id, str) and (starter_id.startswith("fs_annual_")
                                                or starter_id.startswith(f"fs_action_{OWNER}_"))

    def validate(self, app, session_id: str, action: str, args: dict, prompt: str) -> bool:
        year = args.get("year")
        return (session_id == "main" and action == "generate"
                and isinstance(year, int) and year == clock.now_local().year
                and bool(str(prompt or "").strip()))

    def projection_run(self, action: dict, app) -> dict:
        year = (action.get("args") or {}).get("year")
        return {"annual_report_trigger": True, "annual_report_trigger_year": year}

    def queue_fields(self, action: dict) -> dict:
        return {"annual_report_trigger": True}

    def parse_projected_run(self, run: dict, meta: dict | None = None) -> dict | None:
        if not isinstance(run, dict) or run.get("annual_report_trigger") is not True:
            return None
        year = run.get("annual_report_trigger_year")
        if type(year) is not int:
            year = clock.now_local().year
        return {"owner": OWNER, "action": "generate", "args": {"year": year},
                "independent_turn": True, "main_only": True}

    def parse_extra_kwargs(self, kwargs: dict) -> dict | None:
        if not isinstance(kwargs, dict) or kwargs.get("annual_report_trigger") is not True:
            return None
        year = kwargs.get("annual_report_trigger_year")
        return {"action": "generate", "args": {"year": year if isinstance(year, int) else 0},
                "independent_turn": True, "main_only": True}

    def side_chat_blocked_reason(self) -> str:
        return "annual_report_trigger"

    def side_chat_blocked_message(self, lang: str) -> str:
        return ("This annual report starter can only run in the main chat. Edit it first to move it to a side chat."
                if lang == "en" else "这条专用年报入口只能留在主聊；如需移到旁聊，请先编辑内容。")

    def retry_reason(self) -> str:
        return OWNER

    def retry_delivered_message(self, lang: str) -> str:
        return ("This annual report has already been generated, so it doesn't need a retry."
                if lang == "en" else "这份年度总结已经生成，无需重试。")

    def delivery_from_presentation(self, p: dict, sid: str) -> dict | None:
        if not isinstance(p, dict) or p.get("session_id") not in (None, sid):
            return None
        data = p.get("data") if isinstance(p.get("data"), dict) else {}
        aid = data.get("artifact_id")
        if not isinstance(aid, str) or not aid:
            return None
        if ((p.get("kind") == "html_widget" and data.get("annual_report") is True)
                or (p.get("kind") == "file" and data.get("kind") == "html")):
            return {"delivered": True, "status": "delivered", "artifact_id": aid,
                    "presentation_id": p.get("presentation_id") or p.get("id"),
                    "message_id": p.get("host_message_id") or p.get("attached_to") or p.get("message_id")}
        return None

    # ---------- 旧主动卡直接动作 ----------
    def classify_proactive_card(self, row: dict) -> dict | None:
        if (row.get("kind") != OWNER or row.get("exit") != "suggest" or row.get("button_action") != "go"
                or row.get("artifact_id")):
            return None
        try:
            payload = json.loads(row.get("payload") or "{}")
        except (TypeError, ValueError):
            payload = {}
        year = payload.get("year") if isinstance(payload, dict) else None
        if type(year) is int and 1000 <= year <= 9999 and row.get("origin") == f"{OWNER}:{year}":
            return {"owner": OWNER, "action": "generate", "args": {"year": year},
                    "projection": {"annual_report_year": year}}
        return None

    def looks_like_proactive_snapshot(self, snapshot: dict) -> bool:
        if not isinstance(snapshot, dict):
            return False
        if "annual_report_year" in snapshot:
            return True
        action = snapshot.get("direct_action")
        return isinstance(action, dict) and action.get("owner") == OWNER

    def validate_proactive_snapshot(self, snapshot: dict, card: dict, action: dict) -> dict | None:
        if not isinstance(snapshot, dict):
            return None
        year = (action.get("args") or {}).get("year")
        shown_year = snapshot.get("annual_report_year", year)
        if (year is None or type(shown_year) is not int or shown_year != year
                or snapshot.get("exit") != "suggest" or snapshot.get("action") != "go"
                or snapshot.get("artifact_id") or not str(card.get("button_label") or "").strip()
                or snapshot.get("button_label") != card.get("button_label")):
            return None
        descriptor = {**action, "projection": {"annual_report_year": year}}
        return {**snapshot, "direct_action": descriptor, "annual_report_year": year}

    def proactive_snapshot_fields(self, action: dict) -> dict:
        return {"annual_report_year": (action.get("args") or {}).get("year")}

    def proactive_context_fields(self, action: dict, attempt_row: dict) -> dict:
        return {"annual_report_year": (action.get("args") or {}).get("year"),
                "annual_report_message_id": attempt_row.get("message_id")}

    # ---------- 直接动作执行 ----------
    def _cards(self, app, sid: str, result: dict) -> list[str]:
        aid = result.get("artifact_id")
        pid = result.get("presentation_id") or card_id(result.get("embed_token"))
        preview = result.get("preview")
        preview_pid = (preview.get("presentation_id") or card_id(preview.get("embed_token"))) if isinstance(preview, dict) else None
        if isinstance(preview_pid, str) and preview_pid:
            pid = preview_pid
        else:
            preview = None
        if not isinstance(aid, str) or not aid or not isinstance(pid, str) or not pid:
            return []
        try:
            card = app.presentations.get(pid)
            path, _ = app.artifacts.file_of(aid)
            expected_kind = "html_widget" if isinstance(preview, dict) else "file"
            if (card["kind"] != expected_kind or card["data"].get("artifact_id") != aid
                    or (expected_kind == "html_widget" and not card["data"].get("html"))
                    or card["message_id"] or card["session_id"] not in (None, sid)
                    or not path.is_file() or not path.stat().st_size):
                return []
        except (KeyError, OSError, ValueError):
            return []
        return [pid]

    async def execute(self, session, loop, action: dict, *, chat_accept: bool = False) -> None:
        from ..turn.session_loop import body_of

        r, app = session.turn, session.agent.app
        ctx = r.ctx
        ctx_turn = ctx.turn
        pc = ctx_turn.get("proactive") or {}
        exits = app.proactive_exits
        en = i18n.effective(app) == "en"
        year = (action.get("args") or {}).get("year")
        card_accept = bool(chat_accept or getattr(r, "card_accept_direct", False))
        direct_trigger = not pc and not card_accept
        step = loop.step_index + int(card_accept)
        invalid = (year != clock.now_local().year)
        if direct_trigger:
            invalid = invalid or r.sid != "main" or not ctx_turn.get("input_id")
        else:
            invalid = (invalid or (card_accept and (not r.state["tool_calls"] or r.state["tool_calls"][-1]["status"] != "ok"))
                       or (pc.get("direct_action") or {}).get("message_id") != r.uid
                       or pc != exits.confirm_context(pc["item_id"], pc["attempt_id"]))
        if invalid:
            text = "This invitation is no longer valid. I didn't generate a report." if en else "这次确认已失效，未生成年度总结。"
            self._message(session, r, step, text)
            return
        out = next((c for c in r.state["tool_calls"] if c["name"] == "annual_report.generate"), None)
        if out is None:
            tc = ToolCall(new_id("call"), OWNER, json.dumps({"action": "generate"}))
            call = {"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": tc.arguments}}
            ctx_turn.update(step_no=step, worked=True)
            mid = self._message(session, r, step, "", call=call)
            session.landed = SimpleNamespace(mid=mid, loop_notes=[])
            result = await session.execute(loop, ToolCallRef(tc.id, tc.name, tc.arguments, raw=tc))
            out = result.raw
            await session.record_tool(loop, result)
        body = body_of(out.get("content"))
        cards: list[str] = []
        if (out["status"] == "ok" and isinstance(body, dict) and body.get("ok") is True and not body.get("error")
                and body.get("year") == year and body.get("transport_ok", True) is True
                and body.get("business_status", toolresult.SUCCEEDED) == toolresult.SUCCEEDED):
            cards = self._cards(app, r.sid, body)
        if cards:
            text = f"Your {year} annual report is ready." if en else f"{year} 年的年度总结做好了。"
            if body.get("version_error"):
                text += " This copy isn't in version history." if en else "这份文件已保存，但没有记入版本历史。"
        elif (out["status"] == "ok" and isinstance(body, dict) and body.get("ok") is True
              and body.get("background") is True and not body.get("error") and body.get("year") == year):
            progress = body.get("progress")
            if en:
                text = (f"Your {year} annual report is continuing in the background ({progress}). Check progress in the task bar above the composer; the card will appear here when ready."
                        if progress else f"Your {year} annual report is continuing in the background. Check progress in the task bar above the composer; the card will appear here when ready.")
            else:
                text = (f"{year} 年度总结已转入后台继续生成（{progress}），可在输入框上方「交办的事」查看进度，做好后会自动把报告卡片发到这个对话。"
                        if progress else f"{year} 年度总结已转入后台继续生成，可在输入框上方「交办的事」查看进度，做好后会自动把报告卡片发到这个对话。")
        elif (isinstance(body, dict) and body.get("ok") is False and body.get("note")
              and body.get("reason") in {"llm_unavailable", "model_not_configured", "provider_error",
                                          "llm_output_invalid", "stage_rejected", "privacy_blocked"}):
            text = str(body["note"])
        else:
            text = (f"I couldn't deliver the annual report. Send “Generate my {year} AI year in review” to try again."
                    if en else f"这次没能交付年度总结。请重新发送「帮我生成 {year} AI 年报」再试一次。")
        self._message(session, r, step + 1, text, cards=cards)

    def _message(self, session, r, step: int, text: str, *, call: dict | None = None, cards: list[str] | None = None) -> str:
        attach_failed = ("I couldn't attach the report file." if i18n.effective(session.agent.app) == "en"
                         else "报告文件没能附到这条消息上。")
        return session.agent._direct_action_message(
            r, step, text, call=call, cards=cards, owner=OWNER, runtime=OWNER,
            attach_failed_text=attach_failed,
        )


def register(tools=None, app=None) -> None:
    """在 App 装配时登记年度报告的全部插件 hook（可重复调用；测试 reset 后会重新登记）。"""
    owner_hooks = DeliveryHooks(app)
    provider = DirectActionProvider(app)
    first_screen.register_direct_action(OWNER, provider)
    from ..works import artifacts as artifacts_mod

    artifacts_mod.register_delivery_owner(OWNER, owner_hooks)
    from ..jobs import delegated

    def _view(_app, key):
        from . import runner

        return runner.delegated_view(key)

    delegated.register_view(OWNER, _view)
    # 承接旧调用方：旧方法名 / 旧标记由插件提供，不写回通用核心代码。
    artifacts_cls = artifacts_mod
    annual_tools = sys.modules.get("pam.tools.annual_report")
    if annual_tools is not None:
        annual_tools.NO_OPTIONS = annual_tools.DELIVERABLE_DELIVERED
    artifacts_cls.Artifacts.shared_annual_html = artifacts_cls.Artifacts.shared_guest_html
    artifacts_cls.Artifacts.annual_view_url = artifacts_cls.Artifacts.guest_view_url


def boot_hooks() -> list[dict]:
    from . import runner

    return [{
        "id": "annual_report.pending",
        "phase": "after_net",
        "after": ("workflows.after_restart",),
        "callback": lambda c: runner.schedule_pending_recovery(c.app),
    }]
