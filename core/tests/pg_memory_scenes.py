"""提示词治理（记忆与采集）的渲染工具：把后台步骤实际发给模型的系统提示拼出来。

- STEPS：这一块的全部步骤 →（管线名，步骤名）。管线名决定拼进哪张系统图（prompts/pipelines/<管线>.md）。
- system()：照 pipeline.Workflow._attempt 的拼法（pipeline_step 块集 + 本步任务 + 输出语言），不含按 schema 生成的结果形状示例。
- SCENES：六个典型场景，样例全是编的（脱敏假数据），不读任何真实记忆。
- 直接运行打印字数：python tests/pg_memory_scenes.py（改前改后各跑一次，贴进 PROMPTS-GOV.md）。

用例在 test_pg_memory_prompts.py。
"""
from __future__ import annotations

from pam.base import locale
from pam import prompts

# 步骤文件 →（管线，步骤名）
STEPS: dict[str, tuple[str, str]] = {
    "memory_extract": ("memory", "extract"), "memory_extract_import": ("memory", "extract_import"), "memory_verify": ("memory", "verify_claims"),
    "memory_reconcile": ("memory", "reconcile"), "memory_reconcile_user": ("memory", "user_reconcile"), "memory_reconcile_repair": ("memory", "repair"),
    "memory_review": ("memory", "review"), "memory_done": ("memory", "done"), "memory_flush": ("memory_flush", "flush"),
    "memory_portrait": ("memory_portrait", "portrait"), "memory_recheck": ("memory_review", "judge"), "coldstart_extract": ("coldstart", "extract"),
    "ingest_summarize": ("ingest_summarize", "one_file"), "ingest_summarize_digest": ("ingest_summarize", "digest_browsing"),
    "ingest_image": ("ingest_summarize", "image"),
    "rel_pages": ("relationships", "pages"), "rel_judge": ("relationships", "verify_pages"), "rel_repair": ("relationships", "repair"),
    "rel_rank": ("relationships", "rank"),
    "align_reflect": ("alignment", "reflect"), "align_verify": ("alignment", "verify_reflect"), "align_repair_plan": ("alignment", "repair_plan"),
    "align_verify_repair": ("alignment", "verify_repair"), "align_grow": ("alignment", "grow"),
    "study_note": ("studying", "study"), "study_brief": ("studying", "write_brief"), "study_brief_repair": ("studying", "repair_brief"),
    "study_verify": ("studying", "verify_brief_claims"), "study_leads": ("studying", "leads"), "study_verify_leads": ("studying", "verify_leads"),
    "skill_audit": ("skill_audit", "audit"), "skill_verify": ("skill_audit", "verify_proposals"), "skill_repair": ("skill_audit", "repair"),
    "quiet_lessons": ("quiet_moment", "quiet_lessons"),
}


def shared() -> dict[str, str]:
    """几个写手共用的片段（steps/memory_standard、steps/memory_material）；不用它们的步骤多传不影响渲染。"""
    out = {}
    for var, name in (("standard", "steps/memory_standard"), ("material_rule", "steps/memory_material")):
        try:
            out[var] = prompts.fill(prompts.load(name).strip(), {})  # 标准里「不要记的话题」那一句：没有话题时不出
        except (FileNotFoundError, OSError):
            pass
    return out


def system(workflow: str, step: str, task: str, lang: str = "zh") -> str:
    s = prompts.assemble("pipeline_step", {"workflow": workflow, "step": step, "task": task, "pipeline_map": prompts.pipeline_map(workflow),
                                           "example": "", "no_change_hint": ""})
    return s + "\n\n# 输出语言\n" + locale.lang_instruction(lang)


def frame(workflow: str) -> int:
    """这条管线每一步都带的固定部分：pipeline_step 块集 + 系统图 + 输出语言。"""
    return len(system(workflow, "x", ""))


def template(name: str) -> int:
    """步骤文件本身（变量留空）加上它拼进来的共用片段。"""
    return len(prompts.render(f"steps/{name}", **shared()))


# ---------- 典型场景（样例全是编的）----------
CHAT = """[m1 user 11-10 09:02] 我下周四下午三点去星河科技面试，产品经理岗
[m2 assistant 11-10 09:02] 好，我记着。要不要周三晚上提醒你准备？
[m3 user 11-10 09:03] 要。另外以后别给我推咖啡相关的，我戒了
[m4 user 11-10 09:05] 我妹妹林小满月底来北京，住我这儿"""
MATERIALS = """[n1 file:mac 2026-11-08] 2026-11 用户在整理一份川藏线自驾的行程表
[n2 device:android 2026-11-09] 他和「奶奶」9 到 10 月通话 5 次
[n3 browser:chrome 2026-11-09] 2026-11 第一周他在比较几家 AI 编程工具的价格，注册了其中一家"""
OUTLINE = "## 近况\n## 偏好\n## 长期事实\n## 进行中\n## 边界"
USER_MD = "# USER\n名字：林一\n称呼：一一\n时区：Asia/Shanghai\n## 他在意的事\n- 在准备换工作"
MEMORY_MD = "# MEMORY\n## 近况\n- 最近在准备换工作（到 2026-11-30）\n## 偏好\n- 不喝咖啡\n## 长期事实\n- 住在北京\n## 进行中\n## 边界"
OCR = "订单详情\n北京南 → 成都东 G89\n11-15 07:00 出发\n二等座 ¥778\n已支付"


def scenes() -> dict[str, tuple[str, str, str]]:
    """场景名 →（管线，步骤名，本步任务）。变量照各调用点传的那几个填。"""
    sh = shared()
    r = prompts.render
    return {
        "聊天后整理（memory/extract）": ("memory", "extract", r(
            "steps/memory_extract", **sh, memory_outline=OUTLINE, today="2026-11-10", event_after_days=3, state_days=14, user=USER_MD,
            transcript=CHAT, recent_claims="- clm_a1 [state] 最近在准备换工作")),
        "材料整理（memory/extract_import）": ("memory", "extract_import", r(
            "steps/memory_extract_import", **sh, memory_outline=OUTLINE, today="2026-11-10", recent_claims="- clm_a1 [state] 最近在准备换工作",
            event_after_days=3, state_days=14, materials=MATERIALS, max_claims=12)),
        "一周浏览记录摘要（ingest/digest）": ("ingest_summarize", "digest_browsing", r(
            "steps/ingest_summarize_digest", **sh, kind="browsing", kind_hint="浏览器里一周内各网站的访问次数和页面标题（已按网站合并）。", count=3,
            max_rows=8, today="2026-11-10", material="[o1] browser:chrome · 某编程工具官网 定价页 4 次（11-03 至 11-07）\n\n[o2] browser:chrome · 另一家工具 注册页 2 次（11-06）",
            no_change_rule="只有整批都是系统提示、广告、测试产物时才返回 no_change。")),
        "读一张截图（ingest/image）": ("ingest_summarize", "image", r(
            "steps/ingest_image", **sh, today="2026-11-10", facts="手机截图，2026-11-10 08:30，来自购票应用", origin_note="",
            input_note="下面附了这张图；以图为准，取出的文字只是帮你认小字。", ocr=OCR, max_rows=4)),
        "人物页（relationships/pages）": ("relationships", "pages", r(
            "steps/rel_pages", user_label="用户", roster="（还没有页）", existing="（无）", transcript=CHAT, user=USER_MD, memory=MEMORY_MD,
            max_bytes=8192, max_updates=6)),
        "我了解的你（memory_portrait/portrait）": ("memory_portrait", "portrait", r(
            "steps/memory_portrait", user="[1] 名字：林一\n[2] 在准备换工作", memory="[3] 住在北京\n[4] 不喝咖啡", chars=400, per_theme=3,
            themes="- work：工作与项目\n- life：生活与习惯\n- people：身边的人")),
    }


if __name__ == "__main__":
    print("== 各步骤：步骤文件（含共用片段，变量留空） / 这条管线的固定部分（块集 + 系统图 + 输出语言） / 合计")
    total = 0
    for name, (wf, _) in STEPS.items():
        t, f = template(name), frame(wf)
        total += t
        print(f"{name}\t{t}\t{f}\t{t + f}")
    print(f"步骤文件合计\t{total}")
    print("== 典型场景：模型收到的系统提示全文（含样例数据），中文实例 / 英文实例")
    for title, (wf, step, task) in scenes().items():
        print(f"{title}\t{len(system(wf, step, task))}\t{len(system(wf, step, task, 'en'))}")
