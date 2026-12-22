# Skill 审计（逆向 H6，每天）：load_evidence(code：水位之后的任务/子 agent/工具失败、管线修复、已发布改动的度量)
# → audit_branch（没新证据、学到的那批也没变过时计数跳过）→ audit（提案 = 完整文件 + 度量计划；多数时候 no_change）
# → verify_proposals（代码形状检查 + judge 两读 counterfactual / conflict，失败一次修复）→ install（只写 managed 的、校验 revision）→ gate。
# 学到的 skill 写进 workspace/skills/<name>/，skill.yaml 带 skill_improvement.managed=true；退役 = 重发整份并 status: retired。
# 度量按声明的 proxy_kind 计数（R-SK-16）；证据按形状聚合、附失败子 agent 的最后几步、skill 被读次数、学到的 skill 引用已不存在的工具或连接器（R-SK-17）。参数：policies/skills.toml。
# 用法：await app.skill_audit.run(trigger="manual", force=True)
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime
from typing import TYPE_CHECKING

from ...base import locale as i18n, design, yamlish
from ... import prompts
from ...store.db import now
from ...jobs.pipeline import NO_CHANGE, S, StepError, Workflow, obj
from .skills import Skills

if TYPE_CHECKING:
    from ...app import App
    from ...store.workspace import Workspace
    from ...store.db import DB

PROXY_KINDS = ("task_failures", "tool_errors", "subagent_failures", "pipeline_repairs")
DOC = obj({"kind": {"type": "string", "enum": ["skill", "connector"]}, "descriptor": {"type": "object"}, "markdown": S,
           "expected_revision": {"type": ["string", "null"]}}, ["kind", "descriptor", "markdown"])
PROPOSAL = obj({"finding": S, "rationale": S, "evidence": {"type": "array", "minItems": 1, "items": S}, "document": DOC,
                "measurement": obj({"proxy": S, "proxy_kind": {"type": "string", "enum": list(PROXY_KINDS)}, "match": S,
                                    "window_days": {"type": "integer"}, "success": S}, ["proxy", "proxy_kind", "window_days", "success"])})


def pol(key: str, default):
    return design.policy("skills").get(key, default)


def shape_of(err: str) -> str:
    """失败形状：去掉数字、id、引号里的具体值，只留模式，用来聚合同类失败。"""
    s = re.sub(r"\b[a-z]+_[0-9a-f]{6,}\b", "<id>", str(err or ""))
    s = re.sub(r"[\"'“”「」][^\"'“”「」]{0,80}[\"'“”「」]", "<值>", s)
    return re.sub(r"\d+", "N", s).strip()[:160]


class SkillAudit:
    def __init__(self, app: "App", db: "DB", ws: "Workspace"):
        self.app = app
        self.db = db
        self.ws = ws

    def evidence(self, since: float) -> dict:
        db = self.db
        runs = db.all("SELECT r.run_id, r.status, r.error, r.finished_at, t.title FROM task_runs r JOIN tasks t ON t.job_id=r.job_id"
                      " WHERE t.is_heartbeat=0 AND r.finished_at>? ORDER BY r.finished_at DESC LIMIT 30", (since,))
        subs = db.all("SELECT agent_id, title, status, error, substr(task,1,300) AS task, substr(result,1,400) AS result FROM subagents"
                      " WHERE finished_at>? ORDER BY finished_at DESC LIMIT 20", (since,))
        steps = db.all("SELECT s.run_id, w.workflow, s.step, s.kind, s.status, substr(s.error,1,300) AS error FROM workflow_steps s JOIN workflow_runs w ON w.run_id=s.run_id"
                       " WHERE s.finished_at>? AND (s.status='failed' OR s.kind='repair') ORDER BY s.id DESC LIMIT 30", (since,))
        tool_err = db.all("SELECT name, substr(content,1,300) AS content, created_at FROM messages WHERE role='tool' AND created_at>?"
                          " AND (meta LIKE '%\"status\": \"error\"%' OR meta LIKE '%\"status\": \"denied\"%') ORDER BY created_at DESC LIMIT 30", (since,))
        shapes = Counter(shape_of(r["error"]) for r in [*runs, *subs, *steps] if r.get("error"))
        shapes.update(shape_of(r["content"]) for r in tool_err)
        n, tc = int(pol("audit.subagent_tail_messages", 6)), int(pol("audit.tail_chars", 400))
        for s in subs:  # 失败的子 agent：附失败前的最后几步，光看 task 和 result 看不出卡在哪
            if s["status"] == "failed":
                tail = db.all("SELECT role, name, substr(content,1,?) AS content FROM messages m JOIN subagents a ON a.session_id=m.session_id"
                              " WHERE a.agent_id=? ORDER BY m.created_at DESC LIMIT ?", (tc, s["agent_id"], n))
                s["last_steps"] = list(reversed(tail))
        return {"task_runs": runs, "subagents": subs, "pipeline_failures": steps, "tool_errors": tool_err,
                "failure_shapes": [{"shape": k, "count": v} for k, v in shapes.most_common(10) if k],
                "skill_reads": self.skill_reads(since), "stale_refs": self.stale_refs(), "amends_to_review": self.amends_to_review()}

    def amends_to_review(self) -> list[dict]:
        """修订的 reviewed_revision 和它修订的那份现在的 revision 对不上（自带的升级过）：待复核（Muse audit_branch）。"""
        out = []
        for s in self.app.skills.list():
            a = s["amends"] if isinstance(s["amends"], dict) else None
            base = self.app.skills.get(str(a.get("skill") or "")) if a else None
            if base and str(a.get("reviewed_revision") or "") != base["revision"]:
                out.append({"amendment": s["name"], "base": base["name"], "base_revision": base["revision"]})
        return out

    def skill_reads(self, since: float) -> dict[str, int]:
        """每个 skill 的 SKILL.md 被 file.read（旧名 pam.read）读了几次（从助理消息的 tool_calls 数）。"""
        out: Counter = Counter()
        for r in self.db.all("SELECT tool_calls FROM messages WHERE role='assistant' AND tool_calls LIKE '%SKILL.md%' AND created_at>?", (since,)):
            for c in json.loads(r["tool_calls"] or "[]"):
                f = c.get("function") or {}
                name, args = f.get("name") or "", f.get("arguments") or ""
                if name not in ("pam.read", "pam__read", "file.read", "file__read") and not (name == "file" and re.search(r'"action"\s*:\s*"read"', args)):
                    continue
                m = re.search(r"skills/([a-z0-9_]+)/SKILL\.md", args)
                if m:
                    out[m.group(1)] += 1
        return dict(out)

    def stale_refs(self) -> list[dict]:
        """学到的 skill 里用反引号写的工具名、连接器 id，现在已经不存在的。"""
        tools = set(self.app.tools.names()) | set(self.app.tools.aliases())
        tools |= {f"{t.name}.{a}" for t in self.app.tools.all() for a in t.actions or {}}
        conns = {c["id"] for c in self.app.connectors.list()}
        out = []
        for s in self.app.skills.list():
            if not s["learned"]:
                continue
            refs = set(re.findall(r"`([a-z_]+\.[a-z_]+)`", s["body"]))
            gone = sorted(r for r in refs if r.split(".")[0] in {t.split(".")[0] for t in tools} and r not in tools)
            gone += sorted(c for c in re.findall(r"connectors/([a-z0-9_.\-]+)/", s["body"]) if c not in conns)
            if gone:
                out.append({"skill": s["name"], "missing": gone})
        return out

    def proxy_count(self, kind: str, match: str, start: float, end: float) -> int | None:
        """按声明的 proxy_kind 在 [start, end) 里计数；match 是标题、名字或报错里要包含的词（空 = 不过滤）。不认识的 kind 返回 None。"""
        like = f"%{match}%" if match else "%"
        q = {"task_failures": ("SELECT COUNT(*) AS n FROM task_runs r JOIN tasks t ON t.job_id=r.job_id WHERE r.status='failed' AND t.is_heartbeat=0"
                               " AND r.finished_at>=? AND r.finished_at<? AND (t.title LIKE ? OR IFNULL(r.error,'') LIKE ?)"),
             "tool_errors": ("SELECT COUNT(*) AS n FROM messages WHERE role='tool' AND created_at>=? AND created_at<?"
                             " AND (meta LIKE '%\"status\": \"error\"%' OR meta LIKE '%\"status\": \"denied\"%') AND (IFNULL(name,'') LIKE ? OR content LIKE ?)"),
             "subagent_failures": ("SELECT COUNT(*) AS n FROM subagents WHERE status='failed' AND finished_at>=? AND finished_at<?"
                                   " AND (IFNULL(title,'') LIKE ? OR IFNULL(error,'') LIKE ?)"),
             "pipeline_repairs": ("SELECT COUNT(*) AS n FROM workflow_steps s JOIN workflow_runs w ON w.run_id=s.run_id WHERE (s.status='failed' OR s.kind='repair')"
                                  " AND s.finished_at>=? AND s.finished_at<? AND (w.workflow LIKE ? OR s.step LIKE ?)")}.get(kind)
        return None if q is None else int(self.db.one(q, (start, end, like, like))["n"])

    def calibration(self) -> list[dict]:
        """已发布改动在度量窗口里的情况（H6 calibration，R-SK-16）：按声明的 proxy_kind + match 数发布前后各一个窗口。
        没声明 proxy_kind 的（旧版提案）标 comparable=false，不能据此退役。"""
        out = []
        for s in self.app.skills.list(include_retired=True):
            m = (s["meta"].get("skill_improvement") or {}).get("measurement") or {}
            at = float(m.get("installed_at") or 0)
            if not at:
                continue
            win = int(m.get("window_days") or 7) * 86400
            kind, match = str(m.get("proxy_kind") or ""), str(m.get("match") or "")
            before, after = self.proxy_count(kind, match, at - win, at), self.proxy_count(kind, match, at, at + win)
            row = {"skill": s["name"], "status": s["status"], "proxy": m.get("proxy"), "proxy_kind": kind or None, "match": match,
                   "window_open": now() < at + win, "before": before, "after": after, "comparable": before is not None}
            if before is None:
                row["verdict"] = "undeclared"
            elif row["window_open"]:
                row["verdict"] = "measuring"
            elif before == 0 and after == 0:
                row["verdict"] = "no_signal"  # 窗口里没有相关的事：不能据此退役
            else:
                row["verdict"] = "ended"  # 窗口过了：有没有改善由审计看 before / after 两个数自己判断，程序不按比例下结论
            out.append(row)
        return out

    async def run(self, trigger: str = "manual", force: bool = False) -> dict:
        app = self.app
        wf = Workflow(app, "skill_audit", trigger)
        since = float(self.db.kv_get("skill_audit.watermark") or 0)
        ev = self.evidence(since)
        learned = [s for s in app.skills.list() if s["learned"]]
        fp = json.dumps(sorted((s["name"], s["revision"]) for s in learned))
        landed = sum(len(ev[k]) for k in ("task_runs", "subagents", "pipeline_failures", "tool_errors", "amends_to_review"))
        changed = bool(learned) and fp != (self.db.kv_get("skill_audit.learned_fp") or "")  # 学到的那批变过：值得让审计再看一眼要不要合并
        wf.code("load_evidence", {"since": since, "landed": landed, "learned": len(learned), "learned_changed": changed})
        if not landed and not changed and not force:
            self.db.kv_set("skill_audit.skipped", str(int(self.db.kv_get("skill_audit.skipped") or 0) + 1))
            return wf.end("skipped", "上次审计以来没有新的运行证据")
        inv = "\n".join(f"- [{'学到的' if s['learned'] else ('自带' if s['builtin'] else ('被人改过的' if s['edited_by_user'] else '用户写的'))}] {s['name']} rev={s['revision']}"
                        f" include_in_prompt={str(s['include_in_prompt']).lower()}" + (f" amends={s['amends'].get('skill')}" if isinstance(s['amends'], dict) else "") + f"：{s['description']}"
                        for s in app.skills.list(include_retired=True)) or "（无）"
        cinv = "\n".join(f"- {c['id']} rev={c['revision'][:12]}：{c['description']}" for c in app.connectors.visible()) or "（无）"
        task = prompts.render("steps/skill_audit", language=i18n.locale_name(i18n.effective(app)), ui_lang=i18n.effective(app), evidence=json.dumps(ev, ensure_ascii=False, default=str, indent=1)[:int(pol("audit.evidence_chars", 12000))],
                              calibration=json.dumps(self.calibration(), ensure_ascii=False) or "[]", skills=inv, connectors=cinv,
                              learned_count=len(learned))
        tools = ["file.read", "skill_search", "connector_search"]
        out = await wf.model("audit", role="skills_writer", llm_kind="skills.write", allow_no_change=True, tools=tools, max_tool_rounds=4,
                             schema=obj({"proposals": {"type": "array", "maxItems": 3, "items": PROPOSAL}}), task=task)
        props = [] if out.get("outcome") == NO_CHANGE else out.get("proposals") or []
        proposed = len(props)
        installed = []
        if props:
            props = await self._verify(wf, props, tools)
            installed = self._install(wf, props)
        self.db.kv_set("skill_audit.watermark", str(now()))
        self.db.kv_set("skill_audit.learned_fp", json.dumps(sorted((s["name"], s["revision"]) for s in app.skills.list() if s["learned"])))
        return {**wf.end("installed" if installed else ("none_passed" if proposed else "no_change"), f"提案 {proposed}，发布 {len(installed)}"),
                "installed": installed}

    def _shape(self, p: dict) -> list[str]:
        d = p["document"]
        probs = Skills.validate(d["descriptor"], d["markdown"], d["kind"])
        m = p.get("measurement") or {}
        if not str(m.get("proxy") or "").strip() or not str(m.get("success") or "").strip():
            probs.append("缺度量计划（proxy / proxy_kind / window_days / success）")
        if m.get("proxy_kind") not in PROXY_KINDS:
            probs.append(f"measurement.proxy_kind 要从 {' / '.join(PROXY_KINDS)} 里选")
        cur = self.app.skills.get(str(d["descriptor"].get("name") or "")) if d["kind"] == "skill" else None
        if cur and cur["builtin"]:
            probs.append(f"{cur['name']} 是自带的，不能改：另写一份新 skill，skill.yaml 里写 amends")
        elif cur and "include_in_prompt" not in d["descriptor"]:
            d["descriptor"]["include_in_prompt"] = cur["include_in_prompt"]  # 改现有的沿用原来的 include_in_prompt
        lang = i18n.effective(self.app)  # 按 [locale] language：提案和它写的文档正文都要用这个语言
        if d["kind"] == "skill":  # 技能页只显示 ui_title_<lang> / ui_summary_<lang>：改现有的没交就沿用原来的，新写的必须交本实例语言那一份
            for k in (f"ui_title_{lang}", f"ui_summary_{lang}"):
                if not str(d["descriptor"].get(k) or "").strip() and cur and str(cur["meta"].get(k) or "").strip():
                    d["descriptor"][k] = cur["meta"][k]
                v = str(d["descriptor"].get(k) or "").strip()
                if not v:
                    probs.append(f"descriptor 缺 {k}（技能页给用户看的{'名字' if 'title' in k else '一句话'}）")
                elif bool(re.search(r"[\u3400-\u9fff]", v)) != (lang == "zh") or re.fullmatch(r"[a-z0-9_\-]+", v):
                    probs.append(f"descriptor.{k} 要用{'简体中文' if lang == 'zh' else '英文'}的日常说法，不用内部名")
        for field, text in (("finding", p.get("finding")), ("rationale", p.get("rationale")), ("document.markdown", d.get("markdown")),
                            ("descriptor.description", str(d["descriptor"].get("description") or ""))):
            if (bad := i18n.language_problem(str(text or ""), lang, field)):
                probs.append(bad)
        return probs

    async def _verify(self, wf: Workflow, props: list[dict], tools: list[str]) -> list[dict]:
        async def judge(items, step):
            v = await wf.model(step, role="skills_judge", llm_kind="skills.judge", kind="judge", tools=tools, max_tool_rounds=2,
                               schema=obj({"verdicts": {"type": "array", "items": obj({"index": {"type": "integer"}, "lens": {"type": "string", "enum": ["counterfactual", "conflict"]},
                                                                                      "verdict": {"type": "string", "enum": ["pass", "fail", "hold"]}, "reason": S}, ["index", "lens", "verdict"])}}),
                               task=prompts.render("steps/skill_verify", proposals="\n\n".join(f"{i}. {json.dumps(p, ensure_ascii=False)[:5000]}" for i, p in enumerate(items))))
            res: dict[int, list[str]] = {i: [] for i in range(len(items))}
            seen: dict[int, set] = {i: set() for i in range(len(items))}
            for x in v.get("verdicts") or []:
                if x["index"] in res:
                    seen[x["index"]].add(x["lens"])
                    if x["verdict"] != "pass":
                        res[x["index"]].append(f"{x['lens']}: {x.get('reason', '')}")
            for i in res:
                res[i] += [f"{lens}: 没有给出判定" for lens in {"counterfactual", "conflict"} - seen[i]]
            return res

        probs = {i: self._shape(p) for i, p in enumerate(props)}
        wf.code("verify_shape", {str(i): v for i, v in probs.items() if v})
        bad = await judge(props, "verify_proposals")
        for i, ps in probs.items():
            bad[i] = ps + bad[i]
        good = [p for i, p in enumerate(props) if not bad[i]]
        fix = [(i, p) for i, p in enumerate(props) if bad[i]]
        if fix:
            try:
                rep = await wf.model("repair_proposals", role="skills_writer", llm_kind="skills.write", kind="repair", schema=obj({"proposals": {"type": "array", "items": PROPOSAL}}),
                                     task=prompts.render("steps/skill_repair", language=i18n.locale_name(i18n.effective(self.app)), items="\n\n".join(f"{json.dumps(p, ensure_ascii=False)[:5000]}\n问题：{'；'.join(bad[i])}" for i, p in fix)))
                again = [p for p in rep.get("proposals") or [] if not self._shape(p)]
                if again:
                    bad2 = await judge(again, "verify_proposals_recheck")
                    good += [p for i, p in enumerate(again) if not bad2[i]]
            except StepError:
                pass
        return good

    def _install(self, wf: Workflow, props: list[dict]) -> list[dict]:
        done = []
        for p in props:
            d = p["document"]
            meas = {**(p.get("measurement") or {}), "finding": p["finding"][:300], "installed_at": now(),
                    "installed_on": datetime.now(self.app.tasks.tz).strftime("%Y-%m-%d")}
            try:
                if d["kind"] == "skill":
                    done.append(self.app.skills.publish(d["descriptor"], d["markdown"], d.get("expected_revision"), meas, wf.run_id))
                else:
                    done.append(self._publish_connector(d, meas))
            except (PermissionError, ValueError) as e:
                wf.code("install_skip", {"name": d["descriptor"].get("name") or d["descriptor"].get("id"), "error": str(e)})
        wf.code("install", {"published": done})
        return done

    def _publish_connector(self, d: dict, meas: dict) -> dict:
        cid = d["descriptor"]["id"]
        root = self.app.connectors.root / cid
        cur = self.app.connectors.get(cid)
        if cur and not cur["learned"]:
            raise PermissionError(f"{cid} 不是审计管理的连接器，不能替换")
        if cur and d.get("expected_revision") != cur["revision"]:
            raise ValueError(f"{cid} 的 revision 对不上")
        meta = {**{k: v for k, v in d["descriptor"].items() if k != "skill_improvement"},
                "skill_improvement": {"managed": True, "status": (d["descriptor"].get("skill_improvement") or {}).get("status", "active"), "measurement": meas}}
        root.mkdir(parents=True, exist_ok=True)
        (root / "connector.yaml").write_text(yamlish.dumps(meta), encoding="utf-8")
        (root / "CONNECTOR.md").write_text(d["markdown"].rstrip() + "\n", encoding="utf-8")
        self.ws.commit(f"skill audit: connector {cid}").result()
        return {"id": cid, "path": f"connectors/{cid}/CONNECTOR.md"}
