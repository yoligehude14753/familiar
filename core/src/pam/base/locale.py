# 语言：一个 Core 实例只服务一种语言版本，由 config.toml 的 [locale] language（zh | en）决定；客户端不设置
# 用法：lang = effective(app)；lang_instruction(lang) 拼进提示词；t("slash.unknown", lang, cmd=...) 取斜杠命令/系统消息文案
# 依赖：标准库
from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..app import App

CHOICES = ("zh", "en")


def check(language: str) -> str:
    """校验配置值；auto 或其他值报错（cn 渠道配 zh，global 渠道配 en）。"""
    if language not in CHOICES:
        raise ValueError(f"[locale] language 只能是 zh 或 en，收到 {language!r}（一个 Familiar 实例只服务一种语言版本，不支持 auto）")
    return language


def effective(app: "App") -> str:
    """生效语言 = 配置值。"""
    return app.cfg.language


def lang_instruction(lang: str) -> str:
    """拼进提示词的输出语言要求（提示词本身不翻译）。"""
    if lang == "en":
        return ("Output language: write every natural-language string you produce (titles, summaries, body text, messages, findings, rationales, "
                "document bodies you author) in English, even though these instructions are in Chinese. Respond in English. "
                "Keep ids, enum values, snake_case names, quoted source text and fixed section headings exactly as given.")
    return ("输出语言：你产出的所有自然语言文字（标题、摘要、正文、消息、发现、理由、你写的文档正文）都用简体中文，即使材料或证据是英文。"
            "id、枚举值、snake_case 名字、引用的原文和规定好的固定小节标题保持原样。")


_CODE = re.compile(r"`[^`]*`|'[^']*'|\"[^\"]*\"|“[^”]*”|https?://\S+|^#+ .*$", re.M)


def language_problem(text: str, lang: str, field: str = "") -> str | None:
    """自然语言字段是不是目标语言：去掉代码、引号里的原文、URL、Markdown 标题后，zh 要求汉字占字母类字符 ≥ 50%，en 要求 ≤ 10%。
    太短（< 12 个字母类字符）不判。返回问题描述或 None。"""
    body = _CODE.sub(" ", text or "")
    cjk = len(re.findall(r"[\u4e00-\u9fff]", body))
    latin = len(re.findall(r"[A-Za-z]", body)) / 4  # 英文按约 4 个字母一个词折算，和汉字一字一词对齐
    total = cjk + latin
    if total < 12:
        return None
    ratio = cjk / total
    if lang == "zh" and ratio < 0.5:
        return f"{field or '文本'}应该用简体中文写（现在主要是英文）"
    if lang == "en" and ratio > 0.1:
        return f"{field or 'text'} must be written in English (it is mostly Chinese now)"
    return None


def locale_name(lang: str) -> str:
    return "English" if lang == "en" else "简体中文"


STRINGS: dict[str, dict[str, str]] = {
    # 斜杠命令结果（chat-composer §2.11）：不出现会话 id、模型名、英文内部词、原始事件
    # 运行中心里排队 / 等算力的那一行的说明（pam.jobs.admission）：不出现 Core、中继、同步、token 这类内部词
    "gate.why.full": {"zh": "同时在做的事已经有 {n} 件（上限 {cap} 件），等前面的做完就轮到它", "en": "{n} things are already running (the limit is {cap}). This one starts as soon as another finishes"},
    "gate.why.kind": {"zh": "同类的事（{kind}）同时只做几件，等前面的做完就轮到它", "en": "Only a few tasks of this kind ({kind}) run at once. This one starts as soon as another finishes"},
    "gate.why.busy": {"zh": "模型这会儿正忙（{n} 个请求在算，上限 {cap} 个），等它们空出来就轮到它", "en": "The model is busy right now ({n} requests running, the limit is {cap}). This one starts as soon as there is room"},
    "gate.why.user": {"zh": "你正在等回复，后台的事先让它一步：这一轮说完就接着做", "en": "You are waiting for a reply, so background work steps aside. It picks up as soon as this round is done"},
    "gate.why.bg": {"zh": "后台已经有 {n} 件在同时用模型（上限 {cap} 件），等前面的做完就轮到它", "en": "Background already has {n} things using the model at once (the limit is {cap}). This one starts as soon as another finishes"},
    "gate.cancelled": {"zh": "你取消了这件事", "en": "You cancelled this"},
    # 运行中心里「任务」那几行的统一文案（pam.jobs.view，docs/design/task-system.md）：不出现 Core、中继、同步、token；用 额度 / 模型来源 / 通道 / Familiar
    "job.kind.card_gen": {"zh": "生成卡片", "en": "Preparing cards"},
    "job.stage.judge": {"zh": "在判断要不要提醒你", "en": "Deciding whether to nudge you"},
    "job.stage.make": {"zh": "在准备要给你看的内容", "en": "Preparing something to show you"},
    "job.kind.delegated": {"zh": "交办的事", "en": "Delegated task"},
    "job.state.queued": {"zh": "排队中，前面还有 {n} 件", "en": "Queued, {n} ahead"},
    "job.state.queued.pinned_front": {"zh": "你把它提前了", "en": "You moved this up"},
    "job.state.queued.pinned_back": {"zh": "你把它往后放了", "en": "You moved this back"},
    "job.action.front": {"zh": "先做", "en": "Do this first"},
    "job.action.back": {"zh": "往后放", "en": "Do this later"},
    "job.state.parked.phone": {"zh": "在等手机做完", "en": "Waiting for the phone"},
    "job.state.parked.approval": {"zh": "在等你批准", "en": "Waiting for your approval"},
    "job.state.waiting_compute": {"zh": "模型暂时用不了，好了就接着做", "en": "The model isn't available right now. It will carry on when it is"},
    "job.state.paused.snoozed": {"zh": "提醒已暂停，打开后接着做", "en": "Nudges are paused. It will carry on when you turn them back on"},
    "job.state.paused.quota": {"zh": "额度用完了，有额度后接着做", "en": "Out of credits. It will carry on once there are more"},
    "job.state.expired.compute": {"zh": "等了太久模型都没好，已收起", "en": "Waited too long for the model, so it was put away"},
    "job.state.merged": {"zh": "和前面一条是同一件事，已并进去", "en": "Same as an earlier one, merged into it"},
    "job.state.awaiting_user": {"zh": "等你回复", "en": "Waiting for your reply"},
    # 运行中心每行的状态短词（jobs_ui 行的 state_label）：13 个状态词各一个，各端直接画，不再自己翻译
    "job.state_label.queued": {"zh": "排队中", "en": "Queued"},
    "job.state_label.starting": {"zh": "正在开始", "en": "Starting"},
    "job.state_label.running": {"zh": "进行中", "en": "Running"},
    "job.state_label.parked": {"zh": "等待中", "en": "Waiting"},
    "job.state_label.waiting_compute": {"zh": "等模型", "en": "Waiting for the model"},
    "job.state_label.paused": {"zh": "已暂停", "en": "Paused"},
    "job.state_label.awaiting_user": {"zh": "等你回复", "en": "Waiting for you"},
    "job.state_label.orphaned": {"zh": "已中断，没人接着做", "en": "Interrupted"},
    "job.state_label.succeeded": {"zh": "已完成", "en": "Done"},
    "job.state_label.failed": {"zh": "没做成", "en": "Failed"},
    "job.state_label.cancelled": {"zh": "已取消", "en": "Cancelled"},
    "job.state_label.expired": {"zh": "已收起", "en": "Put away"},
    "job.state_label.merged": {"zh": "已合并", "en": "Merged"},
    "rpc.bad_request": {"zh": "请求的内容不对，请检查后再试", "en": "That request wasn't valid. Please check it and try again"},
    "rpc.not_found": {"zh": "没有找到要找的内容", "en": "Couldn't find what you asked for"},
    "rpc.internal": {"zh": "出了点问题，请稍后再试", "en": "Something went wrong. Please try again later"},
    "gate.degraded": {"zh": "任务排队暂时失灵，新任务会直接开工，不再限流", "en": "Task queueing is having trouble. New tasks start right away without limits for now"},
    "job.expired.days": {"zh": "等了 {n} 天没有回音，已自动收起", "en": "No reply for {n} days, so it was closed automatically"},
    "job.expired.short": {"zh": "等了太久没有回音，已自动收起", "en": "No reply for too long, so it was closed automatically"},
    "job.kind.turn": {"zh": "对话", "en": "Chat"},
    "job.kind.option_completion": {"zh": "在补选项", "en": "Adding options"},
    "job.kind.loop_round": {"zh": "持续推进", "en": "Keeping a goal moving"},
    "job.kind.scheduled_run": {"zh": "定时任务", "en": "Scheduled task"},
    "job.kind.ingest_batch": {"zh": "读取整理", "en": "Reading and sorting"},
    "job.pipeline.ingest_summarize": {"zh": "读手机和电脑上的新内容", "en": "Reading new content from your phone and computer"},
    "job.pipeline.memory": {"zh": "记忆整理", "en": "Tidying memories"},
    "job.pipeline.memory_flush": {"zh": "记忆整理", "en": "Tidying memories"},
    "job.pipeline.memory_review": {"zh": "核对记下的事", "en": "Checking what was noted"},
    "job.pipeline.memory_portrait": {"zh": "「我了解的你」", "en": "What I know about you"},
    "job.pipeline.feed": {"zh": "动态更新", "en": "Updating your feed"},
    "job.pipeline.feed_signal": {"zh": "动态更新", "en": "Updating your feed"},
    "job.pipeline.feed_stream": {"zh": "动态更新", "en": "Updating your feed"},
    "job.pipeline.proactive": {"zh": "主动消息", "en": "Proactive messages"},
    "job.pipeline.heartbeat": {"zh": "主动消息", "en": "Proactive messages"},
    "job.pipeline.proactive_work": {"zh": "主动准备", "en": "Preparing things ahead"},
    "job.pipeline.ideas": {"zh": "点子", "en": "Ideas"},
    "job.pipeline.relationships": {"zh": "人物关系", "en": "People and relationships"},
    "job.pipeline.alignment": {"zh": "夜间复盘", "en": "Nightly review"},
    "job.pipeline.studying": {"zh": "夜间学习", "en": "Nightly study"},
    "job.pipeline.skill_audit": {"zh": "技能检查", "en": "Checking skills"},
    "job.pipeline.quiet_moment": {"zh": "空闲时整理", "en": "Tidying up while idle"},
    "job.pipeline.goals_bookkeeping": {"zh": "目标进展整理", "en": "Tidying goal progress"},
    "job.pipeline.coldstart": {"zh": "初次认识你", "en": "Getting to know you"},
    "job.kind.pipeline_step": {"zh": "后台整理", "en": "Background tidying"},
    "job.kind.subagent": {"zh": "子任务", "en": "Sub-task"},
    "job.kind.workflow_run": {"zh": "工作流", "en": "Workflow"},
    "job.kind.phone_task": {"zh": "手机任务", "en": "Phone task"},
    "job.kind.browser_task": {"zh": "浏览器任务", "en": "Browser task"},
    "job.kind.command": {"zh": "后台命令", "en": "Background command"},
    "job.state.running": {"zh": "正在做", "en": "Working on it"},
    "job.state.paused.total": {"zh": "后台已全部暂停，恢复后接着做", "en": "Background work is paused. It will carry on when you resume"},
    "job.action.cancel": {"zh": "取消", "en": "Cancel"},
    "job.action.reset": {"zh": "恢复默认顺序", "en": "Back to the usual order"},
    "job.card.summary": {"zh": "在做 {r} · 排队 {q} · 等模型 {w}", "en": "{r} working · {q} queued · {w} waiting for the model"},
    "job.reconcile.done": {"zh": "上次关闭时留下的 {n} 件没做完的事已接上", "en": "Picked up {n} unfinished items from the last shutdown"},
    "slash.stopped": {"zh": "已停止", "en": "Stopped"},
    "slash.nothing_running": {"zh": "现在没有在回复", "en": "Nothing is running"},
    "slash.bg_going": {"zh": "。后台还有 {n} 件在做，在输入框上方「交办的事」里可以单独停", "en": ". {n} delegated task(s) are still running; stop them one by one in “Delegated tasks” above the input"},
    "slash.compacted": {"zh": "已把 {n} 条较早的消息整理成摘要", "en": "Summarized {n} earlier messages"},
    "slash.nothing_to_compact": {"zh": "没有需要整理的", "en": "Nothing to compact"},
    "slash.compact_failed": {"zh": "这次没整理成，聊天记录原样留着，稍后会再试", "en": "Couldn't summarize this time. The chat history is untouched and I'll try again later"},
    "slash.cleared": {"zh": "从下一条消息开始用新的上下文。之前的记录还在，可以搜到。",
                      "en": "Starting fresh from your next message. Earlier messages are still saved and searchable."},
    "slash.clear_busy": {"zh": "正在回复的这一轮没停下来，稍后再清空", "en": "The current reply didn't stop. Try clearing again in a moment"},
    "slash.usage": {"zh": "这段对话：用了 {calls} 次，共 {total} 额度（输入 {p}、输出 {c}）{cut}。全部对话：{acalls} 次，共 {atotal} 额度（输入 {ap}、输出 {ac}）{acut}。",
                    "en": "This chat: {calls} calls, {total} credits ({p} input, {c} output){cut}. All chats: {acalls} calls, {atotal} credits ({ap} input, {ac} output){acut}."},
    "slash.usage.cut": {"zh": "，其中 {n} 次已中断（实际用掉的已计入）", "en": ", {n} interrupted (what was actually used is counted)"},
    "usage.status.ok": {"zh": "已完成", "en": "Completed"},
    "usage.status.cancelled": {"zh": "已中断（你停止了）", "en": "Interrupted (you stopped it)"},
    "usage.status.preempted": {"zh": "已中断（被你的新消息撤下，之后重做）", "en": "Interrupted (set aside for your new message, then redone)"},
    "usage.status.failed": {"zh": "已中断（中途出错）", "en": "Interrupted (failed midway)"},
    "slash.status": {"zh": "这段对话有 {n} 条消息在上下文里，整理过 {nc} 次。待你确认的事 {pend} 件。{state}。",
                     "en": "This chat has {n} messages in context and has been compacted {nc} times. {pend} items are waiting for you. {state}."},
    "slash.status.context": {"zh": "上下文约 {used} / {window}。", "en": "Context: about {used} / {window}."},
    "slash.replying": {"zh": "正在回复", "en": "Replying now"},
    "slash.idle": {"zh": "现在空闲", "en": "Idle"},
    "slash.sub.running": {"zh": "进行中", "en": "In progress"},
    "slash.sub.queued": {"zh": "排队中（第 {n} 个）", "en": "Queued (#{n})"},
    "slash.sub.succeeded": {"zh": "已完成", "en": "Done"},
    "slash.sub.failed": {"zh": "没做成", "en": "Didn't finish"},
    "slash.sub.cancelled": {"zh": "已停止", "en": "Stopped"},
    "tool.cancelled": {"zh": "已停止，没拿到结果", "en": "Stopped before it finished"},  # 工具没跑完就被停下（K9）：工具卡的摘要
    "turn.thinking": {"zh": "正在思考", "en": "Thinking"},  # turn.status：在等模型 / 模型在想（trace）
    "turn.writing": {"zh": "正在写回复", "en": "Writing the reply"},
    "turn.approval": {"zh": "等你确认", "en": "Waiting for you to confirm"},
    # 日历：循环日程的改 / 删会作用到整个系列，不替他动（这句交给模型转述给他）
    "calendar.recurring_update": {"zh": "这是个循环日程，改动会作用到整个系列，所以没有改。请他在日历 App 里直接改（那里可以选只改这一次还是整个系列），并把这句话告诉他。",
                                  "en": "This is a repeating event, and a change here would apply to the whole series, so nothing was changed. Ask him to edit it in his calendar app (there he can choose this occurrence only or the whole series), and tell him so."},
    "calendar.recurring_delete": {"zh": "这是个循环日程，删除会删掉整个系列，所以没有删。请他在日历 App 里直接删（那里可以选只删这一次还是整个系列），并把这句话告诉他。",
                                  "en": "This is a repeating event, and deleting it here would remove the whole series, so nothing was deleted. Ask him to delete it in his calendar app (there he can choose this occurrence only or the whole series), and tell him so."},
    # 回合里写库 / 写文件失败（G-C7-08）：delta.turn_done.error_message
    "turn.storage_full": {"zh": "服务器磁盘满了，这一轮没能存下来。清出空间后再说一次。",
                          "en": "The server's disk is full, so this reply couldn't be saved. Free up some space and try again."},
    "turn.storage_index_full": {"zh": "聊天记录的搜索索引满了（不是磁盘空间的问题），这一轮没能存下来。已经在自动整理，稍后再说一次就行。",
                                "en": "The chat search index filled up (this isn't a disk-space problem), so this reply couldn't be saved. It's being tidied up automatically; please try again shortly."},
    "turn.storage_readonly": {"zh": "Familiar 的数据现在写不进去（数据库是只读的），这一轮没能存下来。",
                              "en": "Familiar can't write its data right now (the database is read-only), so this reply couldn't be saved."},
    "turn.storage_failed": {"zh": "Familiar 的数据写不进去，这一轮没能存下来。",
                            "en": "Familiar couldn't save its data, so this reply wasn't saved."},
    "slash.sub.untitled": {"zh": "后台子任务", "en": "Background subtask"},
    "slash.no_subagents": {"zh": "现在没有后台子任务", "en": "No background subtasks right now"},
    "slash.none": {"zh": "还没有回复", "en": "No replies yet"},
    "slash.no_activity": {"zh": "最近没有后台活动", "en": "No recent background activity"},
    "slash.unknown": {"zh": "没有这个命令", "en": "No such command"},
    "act.delta.compaction_done": {"zh": "整理了较早的对话", "en": "Summarized earlier messages"},
    "act.tasks.updated": {"zh": "更新了定时任务", "en": "Updated scheduled tasks"},
    "act.goal.updated": {"zh": "更新了目标", "en": "Updated a goal"},
    "act.ideas.updated": {"zh": "更新了点子", "en": "Updated ideas"},
    "act.approval.requested": {"zh": "请你确认一件事", "en": "Asked you to approve something"},
    "act.approval.decided": {"zh": "确认结果已记下", "en": "Recorded your approval decision"},
    # 已决定的审批卡上那一句（sentinel.decided_where）：哪种客户端、卡上还是通知上、自动还是按「不再问」。中文的空格写在客户端名里（「在 Mac 上」「在手机上」）
    "approval.client.phone": {"zh": "手机", "en": "phone"},
    "approval.client.mac": {"zh": " Mac ", "en": "Mac"},
    "approval.notify.title": {"zh": "需要你批准：{action}", "en": "Needs your approval: {action}"},
    # 规则确认卡（sentinel.propose_rule 出的「以后……不用问 / 都不做」）：通知上就说这是要记下的规则，不按发送卡说
    "approval.notify.rule_allow": {"zh": "以后不用问：{what}", "en": "Stop asking: {what}"},
    "approval.notify.rule_deny": {"zh": "以后都不做：{what}", "en": "Never do this: {what}"},
    "approval.notify.rule_scope": {"zh": "范围：{scope}", "en": "Scope: {scope}"},
    "approval.notify.rule_review": {"zh": "记规则 · 点开确认范围后再点", "en": "Saves a rule · open to check the scope before tapping"},
    "approval.notify.rule.recipient": {"zh": "只对 {value}", "en": "Only to {value}"},
    "approval.notify.rule.channel_all": {"zh": "所有{value}", "en": "All {value}"},
    "approval.notify.rule.domain": {"zh": "只在 {value}", "en": "Only on {value}"},
    "approval.notify.rule.connector": {"zh": "「{value}」的所有操作", "en": "All actions on “{value}”"},
    "approval.notify.rule.danger_class": {"zh": "这一类的命令：{value}", "en": "Commands of this kind: {value}"},
    "approval.notify.rule.scope_all": {"zh": "所有范围", "en": "Everything"},
    "approval.notify.empty": {"zh": "点开查看详情", "en": "Click to see details"},
    "approval.notify.line": {"zh": "{label}：{value}", "en": "{label}: {value}"},
    "approval.notify.join": {"zh": "，", "en": ", "},
    "approval.notify.pay_review": {"zh": "付款 · 点开核对后再批", "en": "Payment · open to review before approving"},
    "approval.notify.danger_review": {"zh": "点开看完整命令后再批", "en": "Open it to read the full command before approving"},
    "approval.notify.action.payment": {"zh": "付款", "en": "Payment"},
    "approval.notify.action.module_on": {"zh": "打开「{name}」", "en": "Turn on “{name}”"},
    "approval.notify.action.module_off": {"zh": "关掉「{name}」", "en": "Turn off “{name}”"},
    "approval.notify.action.danger": {"zh": "运行危险命令", "en": "Run a risky command"},
    "approval.notify.action.send_email": {"zh": "发邮件", "en": "Email"},
    "approval.notify.action.send_sms": {"zh": "发短信", "en": "Text"},
    "approval.notify.action.send_call": {"zh": "打电话", "en": "Call"},
    "approval.notify.action.send_web": {"zh": "网页提交", "en": "Submit"},
    "approval.notify.action.send_app": {"zh": "在手机 App 里操作", "en": "Action in a phone app"},
    "approval.notify.action.send_local_net": {"zh": "访问内网", "en": "Local network access"},
    "approval.notify.action.send_message": {"zh": "发送消息", "en": "Send message"},
    "approval.notify.action.exec": {"zh": "执行命令", "en": "Run command"},
    "approval.notify.action.web_fetch": {"zh": "访问网页", "en": "Visit web page"},
    "approval.notify.action.browser_submit": {"zh": "在网页上提交", "en": "Submit on a website"},
    "approval.notify.action.browser_upload": {"zh": "在网页上传文件", "en": "Upload files on a website"},
    "approval.notify.action.phone_send": {"zh": "用手机发送", "en": "Send from your phone"},
    "approval.notify.action.checkout": {"zh": "结账", "en": "Checkout"},
    "approval.notify.action.other": {"zh": "操作", "en": "Action"},
    "approval.notify.field.module": {"zh": "模块", "en": "Module"},
    "approval.notify.field.device": {"zh": "设备", "en": "Device"},
    "approval.notify.field.command": {"zh": "命令", "en": "Command"},
    "approval.notify.field.app": {"zh": "App", "en": "App"},
    "approval.notify.field.intent": {"zh": "要做的事", "en": "Action"},
    "approval.notify.field.content": {"zh": "屏幕上写好的内容", "en": "Filled in on screen"},
    "approval.notify.field.address": {"zh": "地址", "en": "Address"},
    "approval.notify.field.site": {"zh": "网站", "en": "Site"},
    "approval.notify.field.recipient": {"zh": "收件人", "en": "To"},
    "approval.notify.field.subject": {"zh": "主题", "en": "Subject"},
    "approval.notify.field.body": {"zh": "正文", "en": "Body"},
    "approval.notify.field.attachments": {"zh": "附件", "en": "Attachments"},
    "approval.notify.field.merchant": {"zh": "商家", "en": "Merchant"},
    "approval.notify.field.amount": {"zh": "预计总价", "en": "Estimated total"},
    "approval.notify.field.summary": {"zh": "要提交的内容", "en": "Content to submit"},
    "approval.client.windows": {"zh": " Windows 电脑", "en": "Windows PC"},
    "approval.client.linux": {"zh": " Linux 电脑", "en": "Linux PC"},
    "approval.client.web": {"zh": "网页", "en": "the web"},
    "approval.client.core": {"zh": "另一台 Familiar ", "en": "another Familiar"},
    "approval.client.other": {"zh": "其他设备", "en": "another device"},
    "approval.by.card.allow": {"zh": "在{client}上批准", "en": "Approved on {client}"},
    "approval.by.card.deny": {"zh": "在{client}上拒绝", "en": "Declined on {client}"},
    "approval.by.notification.allow": {"zh": "在{client}通知上批准", "en": "Approved from a {client} notification"},
    "approval.by.notification.deny": {"zh": "在{client}通知上拒绝", "en": "Declined from a {client} notification"},
    "approval.by.auto.allow": {"zh": "自动批准，没有问你", "en": "Approved automatically"},
    "approval.by.auto.deny": {"zh": "自动拒绝", "en": "Declined automatically"},
    "approval.by.rule.allow": {"zh": "按你设的「不再问」批准", "en": "Approved by your \"don't ask again\" rule"},
    "approval.by.rule.deny": {"zh": "按你设的「以后都拒绝」拒绝", "en": "Declined by your \"always decline\" rule"},
    "approval.granted.app.allow.send": {"zh": "以后在 {v} 里发送都直接做", "en": "From now on, send in {v} without asking"},
    "approval.granted.app.allow.delete": {"zh": "以后在 {v} 里删除都直接做", "en": "From now on, delete in {v} without asking"},
    "approval.granted.app.deny.send": {"zh": "以后在 {v} 里不再发送", "en": "Never send in {v} again"},
    "approval.granted.app.deny.delete": {"zh": "以后在 {v} 里不再删除", "en": "Never delete in {v} again"},
    "approval.granted.kind.allow.send": {"zh": "以后手机上发送都直接做", "en": "From now on, send on the phone without asking"},
    "approval.granted.kind.allow.delete": {"zh": "以后手机上删除都直接做", "en": "From now on, delete on the phone without asking"},
    "approval.granted.kind.deny.send": {"zh": "以后手机上不再发送", "en": "Never send on the phone again"},
    "approval.granted.kind.deny.delete": {"zh": "以后手机上不再删除", "en": "Never delete on the phone again"},
    "approval.granted.recipient.allow": {"zh": "以后发给 {v} 都直接发", "en": "From now on, send to {v} without asking"},
    "approval.granted.recipient.deny": {"zh": "以后不再发给 {v}", "en": "Never send to {v} again"},
    "approval.granted.domain.allow.upload": {"zh": "以后在 {v} 都直接上传", "en": "From now on, upload to {v} without asking"},
    "approval.granted.domain.allow.submit": {"zh": "以后在 {v} 都直接提交", "en": "From now on, submit to {v} without asking"},
    "approval.granted.domain.deny": {"zh": "始终拒绝这个网站", "en": "Always decline this site"},
    "approval.granted.connector.allow": {"zh": "以后 {v} 的操作都直接做", "en": "From now on, run {v} actions without asking"},
    "approval.granted.connector.deny": {"zh": "以后 {v} 的操作都不做", "en": "Never run {v} actions"},
    "approval.granted.channel.allow": {"zh": "以后所有{v}都直接发", "en": "From now on, send all {v} without asking"},
    "approval.granted.channel.deny": {"zh": "以后这个渠道都不发", "en": "Never send on this channel again"},
    "approval.channel.email": {"zh": "邮件", "en": "emails"},
    "approval.channel.sms": {"zh": "短信", "en": "texts"},
    "approval.channel.call": {"zh": "电话", "en": "calls"},
    "approval.channel.web": {"zh": "网页提交", "en": "web submissions"},
    "approval.channel.notification": {"zh": "通知", "en": "notifications"},
    "approval.channel.message": {"zh": "消息", "en": "messages"},
    "act.artifacts.updated": {"zh": "更新了文件", "en": "Updated files"},
    "act.subagents.updated": {"zh": "后台子任务有进展", "en": "Background subtask progress"},
    "act.memory.updated": {"zh": "更新了记忆", "en": "Updated memory"},
    "act.workflow.updated": {"zh": "推进了后台流程", "en": "Moved a background workflow forward"},
    "act.bot_message": {"zh": "发来一条消息", "en": "Sent a message"},
    "act.people.updated": {"zh": "更新了人物记录", "en": "Updated people notes"},
    "act.identity.updated": {"zh": "更新了名字和形象", "en": "Updated name and look"},
    # 做好的结果同步到动态（pam.feed_output）：「为什么给我看这条」写来历
    "feed.why.chat": {"zh": "这是你在「{where}」里让我做的。", "en": "You asked me for this in “{where}”."},
    "feed.why.task": {"zh": "这是{what}跑出来的结果，发在「{where}」里。", "en": "This came from {what}, posted in “{where}”."},
    "feed.why.goal_loop": {"zh": "这是我持续推进{what}时做出来的，发在「{where}」里。", "en": "I made this while working on {what}, posted in “{where}”."},
    "feed.why.proactive": {"zh": "这是我主动替你做的，发在「{where}」里。", "en": "I made this for you on my own, posted in “{where}”."},
    "feed.what.task": {"zh": "一个定时任务", "en": "a scheduled task"},
    "feed.what.task_named": {"zh": "定时任务「{name}」", "en": "your scheduled task “{name}”"},
    "feed.what.goal_loop": {"zh": "一个目标", "en": "a goal"},
    "feed.what.goal_loop_named": {"zh": "目标「{name}」", "en": "the goal “{name}”"},
    "feed.where.main": {"zh": "主聊天", "en": "the main chat"},
    "feed.where.chat": {"zh": "一段对话", "en": "a chat"},
    "feed.rescue_hint": {"zh": "这条还没核实过，看之前先对一下来源。",
                         "en": "Not verified yet: check it against the source before relying on it."},
    "task.trigger.scheduled": {"zh": "按计划运行", "en": "a scheduled run"},
    "task.trigger.failed": {"zh": "上次失败后接着做", "en": "continuing after a failed run"},
    "task.trigger.interrupted": {"zh": "上次中断后接着做", "en": "continuing after an interrupted run"},
    "task.trigger.approved": {"zh": "用户批准后接着做", "en": "continuing after approval"},
    "task.trigger.retry": {"zh": "上次失败后的重试", "en": "a retry after the last run failed"},
    "task.trigger.manual": {"zh": "用户刚在界面上点了立即运行：不管有没有到点、跟上次一不一样，都把任务完整做一遍，把这次的结果写给用户",
                            "en": "a run the user just started by tapping Run now: whether or not it is due or anything changed since last time, do the whole task and write this run's result for the user"},
    "task.trigger.dependency_probe": {"zh": "前几次运行都没成功，这次照常把任务完整做一遍，该查的都查到、该写的写出来",
                                      "en": "a normal run after the last few runs failed; do the whole task as usual and check everything it needs"},
    "task.no_last_result": {"zh": "（这是第一次运行，还没发过结果）", "en": "(This is the first run; nothing has been sent yet)"},
    "task.watch_list": {"zh": "留意清单", "en": "Watch list"},  # heartbeat-check 的任务名（tasks-tracking A2），按实例语言，不用中英混写的内部名
    "goal.update_created": {"zh": "创建了目标", "en": "Created the goal"},
    # 目标的 loop（pam.loops）：loop.woke.* 是给 worker 看的「这次为什么醒」（worker 输入统一中文）；loop.msg.* 是系统替它说的那一次；loop.preset.* 是系统预设目标的标题
    # 每一圈输入里「怎么来的」那一项（loops._round_text；系统预设目标不往对话里发，不用）
    "loop.origin.user": {"zh": "他自己开的", "en": "he started it himself"},
    "loop.origin.handoff": {"zh": "你自己发现的，他没交代过（细的见最后「来路」）", "en": "you found it yourself in his other AI tools, he never asked for it (see the provenance at the end)"},
    "loop.woke.start": {"zh": "第一圈", "en": "the first round"},
    "loop.woke.schedule": {"zh": "到了约定的时间", "en": "the scheduled time came"},
    "loop.woke.wake": {"zh": "等的东西来了", "en": "what it was waiting for arrived"},
    "loop.woke.continue": {"zh": "接着上一圈做", "en": "continuing from the last round"},
    "loop.woke.retry": {"zh": "上一圈出错了，重来", "en": "a retry after the last round failed"},
    "loop.woke.resume": {"zh": "上一圈被重启打断了，从存下的状态接着做", "en": "the last round was interrupted by a restart; continue from the saved state"},
    "loop.woke.manual": {"zh": "用户在界面上点了立即跑一圈", "en": "the user tapped Run a round now"},
    "loop.woke.unpause": {"zh": "上一圈因为后台暂停停下了，从存下的状态接着做", "en": "the last round stopped because background work was paused; continue from the saved state"},
    "loop.msg.stalled": {"zh": "「{title}」我一直没推动，先停下了。现在的情况：{progress}。试过：{tried}。你看要不要换个方向，或者告诉我缺什么，我再接着做。",
                         "en": "I have not been able to move “{title}” forward, so I have stopped. Where it stands: {progress}. Tried: {tried}. Tell me if you want a different approach or what is missing, and I will pick it up again."},
    "loop.msg.failing": {"zh": "「{title}」卡住了：连着 {n} 次没跑成，我歇了一阵自动再试还是不行，先停下了。你可以在目标页点恢复，或者告诉我换个做法。",
                         "en": "“{title}” is stuck: it failed {n} times in a row, and an automatic retry after a break did not help, so I have stopped. You can resume it on the Goals page, or tell me to try another way."},
    "loop.msg.deadline": {"zh": "「{title}」到期了，我先停下。停下时的情况：{progress}。",
                          "en": "“{title}” has reached its end date, so I have stopped. Where it stood: {progress}."},
    "loop.preset.portrait.title": {"zh": "持续完善用户画像", "en": "Keep the user profile up to date"},
    "loop.preset.portrait.summary": {"zh": "把你留下的截图、照片和各个来源的新内容读完，持续更新对你的了解。", "en": "Read your screenshots, photos and new items from each source, and keep what I know about you current."},
    "loop.preset.projects.title": {"zh": "跟上你在做的事", "en": "Keep up with what you are working on"},
    "loop.preset.projects.summary": {"zh": "读你在别的 AI 工具里的会话，理出在做的项目和没做完的事；你还在乎的，我在自己的工作区里接着做。",
                                     "en": "Read your sessions in other AI tools to see which projects you are on and what was left unfinished; what you still care about, I continue in my own workspace."},
    "loop.projects.agent.progress": {"zh": "看过 {n} 段 AI 工具里的会话，最早读到 {day}", "en": "Looked at {n} AI tool sessions, back to {day}"},
    "loop.projects.agent.next_more": {"zh": "接着往前读更早的会话", "en": "Keep reading older sessions"},
    "loop.projects.agent.next_new": {"zh": "有新的会话结束就接着看", "en": "Look again when a new session ends"},
    "loop.projects.agent.note": {"zh": "这一圈看了 {n} 段会话（{projects} 个项目）：发现 {pulled} 件，并进已有目标 {merged} 件，只记下 {noted} 件，{done} 件后来已经做完",
                                 "en": "Looked at {n} sessions ({projects} projects): found {pulled}, merged {merged} into existing goals, noted {noted}, {done} already done later"},
    "loop.projects.agent.bad": {"zh": "；{bad} 个项目模型没按格式回，这一批没记", "en": "; {bad} projects got a malformed model reply and were skipped"},
    "loop.projects.agent.older": {"zh": "；读到 {day}", "en": "; reached {day}"},
    "loop.projects.belong.note": {"zh": "这一圈看了 {n} 件事各属于哪个项目：归了 {linked} 件，{left} 件拿不准先没归",
                                  "en": "Checked which project {n} things belong to: filed {linked}, left {left} unsorted for now"},
    "loop.projects.pulled": {"zh": "从 {tool} 的会话里发现", "en": "Found in a {tool} session"},
    "loop.projects.done_when": {"zh": "做到只差最后一步（对外或改不回来的动作、要不要采用）为止：{done_when}", "en": "Up to the last step (anything outside or irreversible, or whether to use it): {done_when}"},
    "loop.projects.merged": {"zh": "又在 {tool} 的会话里看到这件事", "en": "Seen again in a {tool} session"},
    "loop.projects.told.seen": {"zh": "你在 {tool} 里做到一半的「{title}」", "en": "“{title}”, left half done in {tool}"},
    "loop.projects.told.did": {"zh": "发现了，闲着时在我自己的工作区接着做，做到只差最后一步交给你", "en": "Found it; I'll continue in my own workspace when idle and stop one step short of done"},
    "loop.projects.told.last_step": {"zh": "做到只差最后一步了，等你定：{step}", "en": "Now one step from done, your call: {step}"},
    "loop.projects.cand_title": {"zh": "{name}：{first} 等 {n} 件", "en": "{name}: {first} and {more} more"},
    "loop.projects.name_fallback": {"zh": "{tool} 里的项目", "en": "A {tool} project"},
    "loop.projects.goal_desc": {"zh": "这件事是你在别的 AI 工具里做到一半的，我发现后在自己的工作区里接着做。\n\n要做什么：{what}\n做到哪了：{done}\n还差什么：{missing}\n相关文件：{files}\n项目路径：{project}（这是你那份，我只读不改；要改的先复制到这个目标的工作区里再改）\n出处：{source}\n\n我只在闲着的时候做，做到只差最后一步就停下交给你：提交、推送、发 PR、发消息、付款、改你原项目里的文件，以及要不要采用这份结果，都由你来定。",
                                "en": "You left this half done in another AI tool; I found it and am continuing in my own workspace.\n\nWhat to do: {what}\nWhere it stands: {done}\nWhat is missing: {missing}\nRelated files: {files}\nProject path: {project} (your copy: I only read it; anything I change gets copied into this goal's workspace first)\nFrom: {source}\n\nI only work on it when nothing else is running, and stop one step short of done: committing, pushing, opening a PR, sending, paying, changing your own project files, and whether to use the result at all are yours to decide."},
    "loop.portrait.images.line": {"zh": "{name}读了 {read} 张（{skipped} 张没读）", "en": "{name}: {read} read ({skipped} skipped)"},
    "loop.portrait.images.line_pending": {"zh": "{name}读了 {read} 张（{skipped} 张没读），还有 {pending} 张在排队", "en": "{name}: {read} read ({skipped} skipped), {pending} waiting"},
    "loop.portrait.images.sep": {"zh": "；", "en": "; "},
    "loop.portrait.images.next_more": {"zh": "接着读排队的图", "en": "Keep reading the queued images"},
    "loop.portrait.images.next_new": {"zh": "有新截图或照片传上来就接着读", "en": "Read new screenshots or photos as they arrive"},
    "loop.portrait.images.note": {"zh": "这一圈读了 {n} 张图，还有 {left} 张在排队", "en": "Read {n} images this round, {left} still waiting"},
    # 后台总暂停（pam.background，R3-15）：被停下的活卡上写的那句；面板上停什么 / 不停什么（| 分条）
    "background.paused_note": {"zh": "已暂停后台", "en": "Background paused"},
    "background.scope.stopped": {"zh": "整理和更新|主动消息的发现和判断|记忆整理|历史回读和图片上传|读图和画像更新|助理主动推进的目标和从其他 AI 工具发现的目标|助理创建的跟进任务|这些活派出去的子任务、后台命令、浏览器任务|后台来源的手机任务（排着不开）和 App 巡视",
                                 "en": "Tidying and updates|Spotting and judging proactive messages|Memory tidying|Reading older history and uploading images|Reading images and updating your profile|Goals your assistant started or found in other AI tools|Follow-ups your assistant scheduled|Sub-tasks, background commands and browser tasks these started|Phone tasks they started (held in the queue) and app checks"},
    "background.scope.kept": {"zh": "你建的定时任务和提醒|你自己开的目标推进|新消息和通知照常收|借给朋友的算力",
                              "en": "Scheduled tasks and reminders you set up|Ongoing work on goals you started|New messages and notifications still come in|Compute you share with friends"},
    "goal.update_progress": {"zh": "进展更新", "en": "Progress update"},
    "goal.ended_with_goal": {"zh": "目标结束了，一起停下", "en": "Stopped along with the goal"},
    "goal.update_deadline_confirm": {"zh": "到截止时间了，待确认", "en": "Reached its end date, to confirm"},
    "loop.msg.confirm_hint": {"zh": "\n做完了就在目标页点「已完成」，还没做完就点「重新开始持续推进」。",
                              "en": "\nIf it is done, mark it completed on the goal page. If not, restart the ongoing work there."},
    "goal.update_maybe_done": {"zh": "说已经做完了，待确认", "en": "Said it is done, to confirm"},
    "goal.update_idle_retired": {"zh": "停了很久没人碰，已自动收起", "en": "Idle for a long time, closed automatically"},
    "goal.update_told_full": {"zh": "发给你的那条消息的原文", "en": "Full text of the message I sent you"},
    "goal.update_accepted": {"zh": "接受了建议", "en": "Accepted a suggestion"},
    # 接过来的目标停在最后一步（last_step.py，T-079）：卡上和目标页的四行、按钮、时间线
    "goal.update_last_step": {"zh": "做到只差最后一步，等你定", "en": "One step from done, waiting for you"},
    "goal.update_last_step_do": {"zh": "你让我替你做最后一步", "en": "You asked me to take the last step"},
    "goal.update_last_step_no": {"zh": "你说不要", "en": "You said no"},
    "last_step.did": {"zh": "做了什么：{v}", "en": "What I did: {v}"},
    "last_step.where": {"zh": "产物在哪：{v}", "en": "Where it is: {v}"},
    "last_step.step": {"zh": "最后一步是什么：{v}", "en": "Last step: {v}"},
    "last_step.effect": {"zh": "点了会发生什么：{v}", "en": "What happens: {v}"},
    "last_step.seen": {"zh": "从 {tool} 里发现的「{title}」做到只差最后一步", "en": "“{title}” from {tool} is one step from done"},
    "last_step.do": {"zh": "{step}（从别的 AI 工具发现的目标「{title}」，产物在 {where}）", "en": "{step} (goal “{title}” found in another AI tool, output at {where})"},
    "last_step.text": {"zh": "「{title}」做到只差最后一步，等你定：\n{body}",
                       "en": "“{title}” is one step from done:\n{body}"},
    # 目标工作文件 goals/<slug>/GOAL.md 的模板（P2-2）：助理照这几节记，用户在记忆/文件里也能看到
    "goal.file_template": {"zh": "# {title}\n\n## 约束和偏好\n\n## 了解到的情况\n\n## 计划现状\n",
                           "en": "# {title}\n\n## Constraints and preferences\n\n## What I know\n\n## Where the plan stands\n"},
    "idea.anchor": {"zh": "帮我{title}。", "en": "Please {title}."},
    "idea.anchor_topic": {"zh": "{topic}：帮我{title}。", "en": "{topic}: please {title}."},  # 标题是“话题：提议”的写法（"京都旅行：要不要我排行程？"）
    "idea.anchor_plain": {"zh": "就这么办：{title}", "en": "Let's do it: {title}"},  # 标题是第一人称陈述（“我发现…”），改写不成请求时用
    "idea.retry_anchor": {"zh": "再试一次", "en": "Try again"},
    "feed.discuss_label": {"zh": "讨论这条", "en": "Discuss this"},  # 点动态卡「讨论」后聊天里出现的那一句（按钮上的字）
    "idea.card_label": {"zh": "点子卡片", "en": "Idea card"},  # 引用数据块的来源名
    "proactive.mute": {"zh": "不再提醒", "en": "Don't remind me again"},  # 主动卡上唯一固定的操作（结构字段 mute）：把这一类提醒关掉
    # 卡的「⋯」菜单（chat/card_menu.py，docs/design/unified-card-shell.md）：菜单项和确认框的文字只在这里出，端上不写
    "card.menu.delete": {"zh": "删除", "en": "Delete"},
    "card.menu.delete.card.title": {"zh": "删除这张卡片？", "en": "Delete this card?"},
    "card.menu.delete.card.body": {"zh": "只从聊天里删掉这张卡。做好的文件还在「产物」里，要删去那里删。", "en": "This only removes the card from the chat. Finished files stay in Files; delete them there."},
    "card.menu.delete.msg.title": {"zh": "删除这条消息？", "en": "Delete this message?"},
    "card.menu.delete.msg.body": {"zh": "删除后无法恢复，这条消息带的内容一起删掉。", "en": "This can't be undone. Everything attached to this message is deleted too."},
    "card.menu.discard.body": {"zh": "只是从这里去掉这一项，不会记成「不再提醒」。", "en": "This only removes the item from here; it won't count as \"don't remind me again\"."},
    "proactive.card_label": {"zh": "主动卡上要办的事", "en": "Task written on the proactive card"},
    "idea.unavailable": {"zh": "这个点子现在不能开始", "en": "This idea can't be started right now"},
    # 程序直接发、不经过模型的主动卡（proactive_exits.program_button）：没有模型写字，按钮字固定；模型出的卡仍只用模型写的字
    "card.button.undo": {"zh": "撤销", "en": "Undo"},
    "card.button.retry": {"zh": "重试", "en": "Retry"},
    "card.button.fix": {"zh": "去设置", "en": "Open settings"},
    # 语音回合出错时发给设备的说明（B:reply-style）：端上可能念出或显示，不带会话 id 和异常名
}


def t(key: str, lang: str, **kw: object) -> str:
    s = STRINGS[key].get(lang) or STRINGS[key]["zh"]
    return s.format(**kw) if kw else s
