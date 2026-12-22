# 给截图对照 Figma「9 工作流」造数据：往一个临时 PAM_HOME 写已存工作流、各状态的运行和步骤、聊天里的运行卡和待批的工作流审批卡、子 agent 会话。
# 怎么跑：PAM_HOME=/tmp/wf-shot uv run --project core python prototype/figma-js/collab/workflows/seed_screens.py（先跑一次 pam serve 让它建库并打开 workflows 模块，再跑本脚本）
# 需要：core 依赖已装；只写本地临时目录，不连模型。重复跑会先清掉上次造的数据。
import json
import os
import time

from pam.app import App
from pam.conf.config import load_config
from pam.store.db import dumps

SCRIPT = '''meta = {"name": "三方对比", "description": "分头调研再汇总成对比表", "phases": [{"title": "调研"}, {"title": "汇总"}]}

phase("调研")
notes = await parallel([lambda t=t: agent(f"调研 {t} 的价格和限制，写清来源", label=t) for t in args.get("topics", ["A", "B", "C"])])
phase("汇总")
return await agent("把下面三份调研整理成对比表：\\n" + "\\n\\n".join(notes), label="汇总")
'''
WEEKLY = 'meta = {"name": "周报整理", "description": "按项目收集本周进展，写成周报", "phases": [{"title": "收集"}, {"title": "撰写"}]}\nreturn await agent("写周报")\n'
META = {"name": "三方对比", "description": "分头调研再汇总成对比表", "phases": [{"title": "调研"}, {"title": "汇总"}]}
TABLE = "| 方案 | 价格 | 限制 |\n|---|---|---|\n| A | ¥99/月 | 每天 100 次 |\n| B | ¥59/月 | 不支持导出 |\n| C | 按量 ¥2/千次 | 单次最长 30 秒 |"


def main() -> None:
    cfg = load_config(os.environ["PAM_HOME"])
    app = App(cfg)
    db, ag = app.db, app.agent
    with db.write() as c:
        c.execute("DELETE FROM wf_runs"); c.execute("DELETE FROM wf_steps")
        c.execute("DELETE FROM presentations WHERE kind='workflow_run'")
        c.execute("DELETE FROM approvals WHERE tool='workflow.run'")
        c.execute("DELETE FROM messages WHERE meta LIKE '%wf_seed%'")
    app.workflows.save("三方对比", SCRIPT)
    app.workflows.save("周报整理", WEEKLY)
    now = time.time()
    main_sid = ag.main_session_id()

    def run(rid, status, t0, *, done, total, phase=None, result=None, error=None, dur=None, resumed=None, steps=()):
        with db.write() as c:
            c.execute("INSERT INTO wf_runs(run_id,session_id,name,script_sha,script_path,args,status,result,error,resumed_from,created_at,started_at,ended_at,"
                      "agents_total,agents_done,saved,phase,meta,agents_estimate) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (rid, main_sid, "三方对比", "s", "workflows/三方对比.py", "{}", status, dumps(result) if result is not None else None, error, resumed,
                       t0, t0 if status != "pending" else None, (t0 + dur) if dur else None, total, done, 1, phase, dumps(META), 4))
        for i, (ph, label, st, sec, err, cached) in enumerate(steps, 1):
            sid = ag.new_session("workflow", title=label, parent_id=main_sid, depth=2, context={"workflow_run": rid})
            ag.add_message(sid, "user", f"[子任务]\n调研 {label} 的价格和限制，写清来源")
            if st == "done":
                ag.add_message(sid, "assistant", f"{label} 按量计费：每千次 ¥2，无月费；单次最长 30 秒。来源：{label.lower()}.example.com/pricing（10 月 30 日）。")
            with db.write() as c:
                c.execute("INSERT INTO wf_steps(step_id,run_id,seq,phase,label,cache_key,status,session_id,output,error,started_at,ended_at,cached) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (f"{rid}_{i}", rid, i, ph, label, "k", st, sid if st != "pending" else None, dumps("ok") if st == "done" else None, err,
                           t0 + i if st != "pending" else None, (t0 + i + sec) if st in ("done", "failed", "stopped") and sec else None, cached))
        return rid

    run("wfr_running", "running", now - 95, done=2, total=4, phase="调研", steps=[("调研", "A", "done", 48, None, 0), ("调研", "B", "done", 62, None, 0),
                                                                             ("调研", "C", "running", 0, None, 0), ("汇总", "汇总", "pending", 0, None, 0)])
    run("wfr_done", "done", now - 3600, done=4, total=4, result=TABLE, dur=192, steps=[("调研", x, "done", 50, None, 0) for x in "ABC"] + [("汇总", "汇总", "done", 40, None, 0)])
    run("wfr_failed", "failed", now - 7200, done=3, total=4, dur=130, resumed="wfr_done", error="「汇总」失败：结果两次都不符合要求的格式。",
        steps=[("调研", "A", "done", 0, None, 1), ("调研", "B", "done", 0, None, 1), ("调研", "D", "done", 52, None, 0),
               ("汇总", "汇总", "failed", 40, "结果两次都不符合 schema：$.rows 类型应为 array", 0)])
    run("wfr_stopped", "stopped", now - 86400 * 3, done=2, total=4, dur=42, error="用户停止",
        steps=[("调研", "A", "done", 48, None, 0), ("调研", "B", "done", 62, None, 0), ("调研", "C", "stopped", 10, None, 0)])
    # 聊天：一问一答 + 运行卡（运行中 / 完成）+ 一张待批审批卡
    ag.add_message(main_sid, "user", "用工作流并行调研 A、B、C 三家，再汇总成对比表", meta={"wf_seed": 1})
    for rid in ("wfr_running", "wfr_done", "wfr_failed", "wfr_stopped"):
        mid = ag.add_message(main_sid, "assistant", "好，三家各派一个 agent 调研，最后再派一个汇总。", meta={"wf_seed": 1})
        p = app.presentations.create("workflow_run", {"run_id": rid, "name": "三方对比", "title": "三方对比", "phases": ["调研", "汇总"]}, main_sid)
        with db.write() as c:
            c.execute("UPDATE presentations SET message_id=?, state=? WHERE presentation_id=?", (mid, dumps(app.workflows._card_state(rid)), p["presentation_id"]))
            c.execute("UPDATE wf_runs SET presentation_id=? WHERE run_id=?", (p["presentation_id"], rid))
    run("wfr_pending", "pending", now, done=0, total=4)
    mid = ag.add_message(main_sid, "assistant", "这次是已存的工作流，确认后在后台跑。", meta={"wf_seed": 1})
    card = {"kind": "workflow", "run_id": "wfr_pending", "name": "三方对比", "title": "三方对比", "description": META["description"], "phases": META["phases"],
            "agents_estimate": 4, "max_agents": 10, "args": {"topics": ["A", "B", "C"]}, "saved": True, "can_always": True, "resumed_from": None, "editable": False}
    with db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,card,message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  ("apr_wfseed", "workflow.run", json.dumps({"workflow": "x"}), "{}", "chat", main_sid, "pending", "运行工作流前确认", now, json.dumps(card, ensure_ascii=False), mid))
        c.execute("UPDATE wf_runs SET approval_id='apr_wfseed' WHERE run_id='wfr_pending'")
    print("seeded", db.one("SELECT COUNT(*) AS n FROM wf_runs")["n"], "runs")


if __name__ == "__main__":
    main()
