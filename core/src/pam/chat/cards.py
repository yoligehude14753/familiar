# 卡片登记表（docs/design/cards.md）：聊天、动态、目标页、通知里出现的每一种卡都在这里登记一行——分类、谁触发、存在哪、数据字段、能出现在哪、
# 支持哪些操作、三端用哪个组件画。presentations.KINDS 由这里导出；端上按 kind 对组件。
# 加新卡种：先在这里登记，tests/test_cards_registry.py 会扫代码里建卡的地方和 web / Android 的组件分发，漏一处就失败。
# 动作类（action）只由程序在走到那一步时出：created_in 是允许建它的文件，模型的卡片工具不能建（测试守着）。
from __future__ import annotations

from dataclasses import dataclass, field

CATEGORIES = ("action", "result", "proactive", "navigation", "choice", "feed")
SURFACES = ("chat", "feed", "goal", "notify")
TRIGGERS = ("program", "route", "pipeline")  # program = 程序走到那一步出；route = 模型交结果、按路由出（policies/output.toml）；pipeline = 后台链路（主动、灵感、动态）出


@dataclass(frozen=True)
class Card:
    kind: str
    category: str
    trigger: str
    store: str  # presentations / approvals / phone_card / units
    fields: tuple[str, ...]
    surfaces: tuple[str, ...]
    actions: tuple[str, ...]
    created_in: tuple[str, ...]  # 建这种卡的源文件（相对 core/src/pam/）
    web: str  # 组件（web/src/components 或 pages 下，Mac / Windows / iPhone 共用）
    android: str  # 组件（android/app/src/main/java/dev/yoli/pam 下，按文件名找）
    owner: str = "output"  # 负责的包：字段改了由它改这一行
    notes: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)

    @property
    def click(self) -> str:
        """点卡上的按钮 / 选项等于什么（docs/design/options.md §3）：say = 他说了一句话（选项文字作为用户消息发进会话，dismiss 项只收起、不起回复）；
        act = 调这张卡自己的接口改状态（批准、付款、撤销、确认去办…）；open = 只是打开 / 跳转 / 查看。"""
        if "select" in self.actions:
            return "say"
        return "act" if self.category in ("action", "proactive") else "open"


_P = "presentations"
REGISTRY: tuple[Card, ...] = (
    # ---------- 结果：模型交结果，按路由出（第 2 步起统一走 result 路由） ----------
    Card("letter", "result", "route", _P, ("artifact_id", "title", "byline", "emoji", "body_preview", "points", "points_shown", "points_more",
                                           "table", "table_shown_rows", "table_more", "table_in_page", "sources", "page", "chars",
                                           "shape", "path", "goal_id"),
         ("chat", "feed", "goal"), ("open", "delete", "quote", "react"), ("tools/widget/__init__.py", "mem/studying.py"),
         "Cards.tsx:LetterCard", "ChatCards.kt:LetterCard",
         notes="简报：要点、对比表、长报告（全文网页 page=true）；points / table 都是全量，points_shown / table_shown_rows 是卡面画几条（容量只限展示，"
               "其余在全文页，端上按 *_shown 画、按 *_more 写「还有 n 条」）；chars 是正文字数；夜间学习的带 goal_id 进目标页。"
               "chars_page（全文页字节）只写不读，不进这份契约：三端没有一处读它，留着只会让「登记了就必须有人读」这条守卫变红"),
    Card("generic_list", "result", "route", _P, ("title", "items", "items_shown", "items_more"), ("chat",), ("select", "open", "delete", "quote"), ("tools/widget/__init__.py",),
         "Cards.tsx:ListCard", "ChatCards.kt:ListCard", notes="清单：每项 send_text（点一下代发）或 url；items 全量，items_shown 是卡面画几项"),
    Card("external_link", "result", "route", _P, ("url", "title", "description", "domain"), ("chat",), ("open", "delete", "quote"), ("tools/widget/__init__.py",),
         "Cards.tsx:LinkHead", "ChatCards.kt:\"external_link\""),
    Card("local_map", "result", "route", _P, ("title", "places"), ("chat",), ("open", "delete", "quote"), ("tools/widget/__init__.py",),
         "Cards.tsx:MapCard", "ChatCards.kt:MapCard"),
    Card("image", "result", "route", _P, ("images", "caption"), ("chat",), ("open", "delete"), ("tools/widget/__init__.py",),
         "Chat.tsx:images", "ChatMessage.kt:Piece.Images"),
    Card("file", "result", "route", _P, ("artifact_id", "title", "name", "kind", "ext", "size", "url", "viewer", "pages", "page_unit", "site_url"),
         ("chat", "feed", "goal"), ("open", "download", "versions", "share", "delete", "quote"),
         ("works/artifacts.py", "tools/artifact/__init__.py", "tasking/loops.py", "initiative/proactive_deliver.py"),
         "FileCard.tsx:FileCard", "FileCard.kt:FileCard",
         notes="文件卡：create_file / publish / 回合收尾自动挂 outputs/ / 定时任务 rehost / loop、主动产出代码挂 / 年度报告产物挂"),
    Card("html_widget", "result", "route", _P, ("artifact_id", "title", "html", "sandbox", "network", "url", "height"), ("chat",), ("open", "delete"),
         ("tools/widget/__init__.py",), "WidgetCards.tsx:HtmlWidgetCard", "WidgetCards.kt:HtmlWidgetCard",
         notes="内嵌网页：沙箱、不联网；年度报告收尾时也用它挂一张「第一屏」预览（内容和产物同一个 HTML，不带动作按钮）"),
    # ---------- 选择：要他挑一个才往下（模型可出，规则不变） ----------
    Card("option", "choice", "route", _P, ("prompt", "options", "free_input"), ("chat", "notify"), ("select",), ("tools/reply/__init__.py", "turn/turn_recovery.py", "phone/phone_use.py", "chat/presentations.py"),
         "Cards.tsx:OptionCard", "ChatCards.kt:OptionCard", notes="每条消息最多一组、放最后、只挂本轮；不能单删。agent / phone_use / presentations 里是程序兜底出的追问"),
    Card("image_picker", "choice", "route", _P, ("prompt", "images", "multiple", "max_select"), ("chat",), ("select",), ("tools/widget/__init__.py",),
         "WidgetCards.tsx:ImagePickerCard", "WidgetCards.kt:ImagePickerCard"),
    # ---------- 主动：Familiar 自己发现、自己做的（pro-card 负责） ----------
    Card("idea", "proactive", "pipeline", _P, ("idea_id", "icon", "title", "summary", "date_label", "source", "status", "build_status", "waiting_approval", "session_id",
                                               "show_do_it_button"),
         ("chat", "feed"), ("open", "do_it", "delete"), ("tools/idea/__init__.py",),
         "IdeaRow.tsx:IdeaRowBody", "ChatCards.kt:IdeaChatCard", owner="pro-card"),
    Card("proactive_card", "proactive", "pipeline", _P, ("day", "items"), ("chat", "notify"), ("act", "delete"), ("initiative/proactive_exits.py",),
         "ProactiveCard.tsx:ProactiveCard", "ProactiveDiscovery.kt:ProactiveExitCard", owner="pro-card", notes="主动出口卡：看到了 / 做了 / 一个按钮"),
    # ---------- 导航：带他去别处 ----------
    Card("navigation", "navigation", "pipeline", _P, ("target", "goal_id", "unit_id", "job_id", "run_id", "title", "summary"), ("chat",), ("open",),
         (), "Cards.tsx:NavCard", "ChatCards.kt:NavCard", owner="pro-card", notes="旧主动管线的导航卡：不再新建，只为老消息还能画、还能点开", tags=("legacy",)),
    # ---------- 动作：走到要他在场的那一步，只由程序出 ----------
    Card("browser_task", "action", "program", _P, ("browserTask",), ("chat",), ("take_over", "stop", "open"), ("browser/manager.py",),
         "Browser.tsx:BrowserTaskCard", "Browser.kt:BrowserTaskCard", owner="browser"),
    Card("workflow_run", "action", "program", _P, ("run_id", "name", "title", "status", "steps"), ("chat",), ("open", "stop"), ("workflows/__init__.py",),
         "WorkflowCards.tsx:WorkflowRunCard", "Workflows.kt:WorkflowRunCard", owner="workflows"),
    Card("module_switch", "action", "program", _P, ("id", "name", "on", "also", "requirements_enabled"), ("chat",), ("undo", "delete"), ("conf/module_switch.py",),
         "ModuleSwitchCards.tsx:ModuleSwitchCard", "ModuleSwitch.kt:ModuleSwitchCard", owner="ui-entry",
         notes="助理替他开关功能后的一行结果 +「撤销」（modules.undo）；要确认的先走审批卡（card.kind=module）"),
    Card("forget", "action", "program", _P, ("plan_id", "topic", "status", "categories", "followups", "expires_at"), ("chat",), ("forget", "cancel", "retry"),
         ("tasking/forget_card.py",), "ForgetCard.tsx:ForgetCard", "ForgetCard.kt:ForgetCardView", owner="ui-confirm",
         notes="聊天里说「忘掉 X」时 forget.plan 出的预览卡：按记忆 / 聊天 / 资料列会删的条数，点「忘掉」才删"),
    Card("approval", "action", "program", "approvals", ("approval_id", "tool", "card", "status", "scope", "expires_at"), ("chat", "notify"),
         ("approve", "deny", "grant", "delete"), ("tasking/sentinel.py",), "ApprovalCard.tsx:ApprovalCard", "ApprovalCards.kt:ApprovalCard", owner="approvals",
         notes="对外发送、付款、危险命令（DangerApprovalCard.tsx / DangerCard.kt 是它的一种画法）；工具 approval=ask/payment 时由 Familiar 出，模型不能建、不能绕过"),
    Card("pay", "action", "program", "phone_card", ("stage", "merchant", "amount", "items", "button"), ("chat", "notify"), ("pay", "decline"),
         ("phone/pay_card.py", "phone/pay_facts.py", "phone/phone_pay.py"), "ApprovalCard.tsx:payCard", "PayCardView.kt:PayCardView", owner="pay",
         notes="手机上花钱那一下；判定在 phone_pay，嵌在手机任务卡里"),
    Card("phone", "action", "program", "phone_card", ("run_id", "title", "status", "steps", "frame", "ask", "approval", "handoff", "queue"), ("chat", "notify"),
         ("choose", "approve", "take_over", "stop", "open"), ("phone/phone_card.py",), "PhoneCard.tsx:PhoneCard", "PhoneCard.kt:PhoneCard", owner="phone",
         notes="phone.use 的工具卡，随 delta.tool_progress.phone 推"),
    # ---------- 动态：动态页里的一条（第 3 步起带 card，和聊天用同一套） ----------
    Card("feed_unit", "feed", "pipeline", "units", ("unit_id", "title", "summary", "points", "kicker", "why_did_i_see_this", "body_md", "sources", "verify_hint", "beat",
                                                   "origin", "card"),
         ("feed",), ("open", "discuss", "react", "back_to_chat", "delete"), ("feeds/feed.py", "feeds/feed_stream.py"),
         "Feed.tsx:Unit", "FeedScreen.kt:UnitCard", owner="ui-look", notes="文字分两层（pam.feed_card，docs/design/feed.md）：title / summary / points / kicker（端上是 tags）/ why_did_i_see_this 给用户看，body_md / sources / verify_hint / beat 留给 Familiar 读，端上另有 layer = card | body；样子由 ui-look 的 FeedCard 定；做好的结果更新来的那条带 card {kind, artifact_id, session_id, message_id, main, source}（pam.feed_output.card_of）"),
)

BY_KIND = {c.kind: c for c in REGISTRY}
PRESENTATION_KINDS = tuple(c.kind for c in REGISTRY if c.store == _P)
ACTION_KINDS = tuple(c.kind for c in REGISTRY if c.category == "action")


def get(kind: str) -> Card | None:
    return BY_KIND.get(kind)


