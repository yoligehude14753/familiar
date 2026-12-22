package dev.yoli.pam

import dev.yoli.pam.ui.Approval
import dev.yoli.pam.ui.ApprovalOpt
import dev.yoli.pam.ui.Granted
import dev.yoli.pam.ui.RuleAsk
import dev.yoli.pam.ui.RuleCard
import dev.yoli.pam.ui.Txt
import dev.yoli.pam.ui.approvalCardOf
import dev.yoli.pam.ui.batchableSends
import dev.yoli.pam.ui.optionIdOf
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.Locale
import javax.xml.parsers.DocumentBuilderFactory

/** 规则确认卡（approval card.rule，Core sentinel.propose_rule）：认出 card.rule 就按规则口径画（「以后不用问」/「以后都不做」，
 *  「以后「what」不用再问你」），不套「发送给…」；按钮只用卡上下发的 options、点了回传 option_id；状态行只说这条规则记没记下。
 *  文案与 web lib/ruleCard.ts 逐句一致（单测同时断言中文原文）。单测里读不到资源值：按 R.string 的名字去 res/values 取中文。 */
class RuleCardTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }.first { File(it, "android/app/src/main/res/values").exists() }
    private val strings: Map<String, String> by lazy {
        val out = mutableMapOf<String, String>()
        File(root, "android/app/src/main/res/values").listFiles { f -> f.name.endsWith(".xml") }!!.forEach { f ->
            val nodes = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(f).getElementsByTagName("string")
            for (i in 0 until nodes.length) nodes.item(i).let { out[it.attributes.getNamedItem("name").nodeValue] = it.textContent.replace("\\'", "'").replace("\\\"", "\"") }
        }
        out
    }
    private val names: Map<Int, String> by lazy { R.string::class.java.fields.associate { it.getInt(null) to it.name } }
    private fun text(t: Txt?): String? = t?.let { it.raw ?: String.format(Locale.ROOT, strings.getValue(names.getValue(it.res!!)), *it.args.toTypedArray()) }
    /** 渠道名按 res/values 里的那几句取（单测没有 Context，tr() 取不到字） */
    private val channel: (String) -> String = { v -> strings.getValue("apr_ch_" + v) }

    private fun cardObj(json: String) = Json.parseToJsonElement(json).jsonObject
    private fun card(json: String) = approvalCardOf(cardObj(json))

    private fun rule(json: String) = RuleCard.of(cardObj(json))

    private val allowJson = """{"kind":"send","channel":"email","recipient":"bob@example.com","recipient_display":"bob@example.com",
        "subject":"给 bob@example.com 发邮件","body":"","editable":false,"rule_effect":"allow",
        "rule":{"effect":"allow","scope_kind":"recipient","scope_value":"bob@example.com","what":"给 bob@example.com 发邮件"}}"""

    private val dangerJson = """{"kind":"danger","command":"rm -rf ~/Downloads/old","device_display":"书房的电脑",
        "classes":[{"key":"rm_rf","label":"递归强制删除","reason":"删了找不回来"},{"key":"sudo","label":"提权","reason":"能改整台电脑"}],
        "rule_effect":"allow","rule":{"effect":"allow","scope_kind":"danger_class","scope_value":"rm_rf","what":"rm -rf ~/Downloads/old"}}"""

    private fun opts(vararg s: String): List<ApprovalOpt> = Json.parseToJsonElement("[${s.joinToString(",")}]").let { a ->
        (a as JsonArray).map { e ->
            val o = e.jsonObject
            ApprovalOpt(o["id"]!!.jsonPrimitive.content, o["decision"]!!.jsonPrimitive.content, o["label"]!!.jsonPrimitive.content,
                o["scope"]?.jsonPrimitive?.content, o["value"]?.jsonPrimitive?.content)
        }
    }

    private fun approval(cardJson: String, opts: List<ApprovalOpt> = emptyList(), status: String = "pending", decision: String? = null,
                         granted: Granted? = null, stopReason: String? = null) =
        Approval("apr_1", card(cardJson), status, decision, false, "chat", "", null, null, 0L,
            options = opts, granted = granted, stopReason = stopReason)

    private val allowOpts = opts(
        """{"id":"allow_once","decision":"allow_once","label":"这次允许"}""",
        """{"id":"deny","decision":"deny","label":"不用了"}""",
        """{"id":"allow_always:recipient","decision":"allow_always","label":"以后发给 bob@example.com 都直接发","scope":"recipient","value":"bob@example.com"}""",
        """{"id":"deny_always:recipient","decision":"deny_always","label":"以后都拒发给 bob@example.com","scope":"recipient","value":"bob@example.com"}""",
    )

    @Test fun parsesTheRuleOffTheCard() {
        val r = rule(allowJson)!!
        assertEquals("allow", r.effect)
        assertEquals("recipient", r.scopeKind)
        assertEquals("bob@example.com", r.scopeValue)
        assertEquals("给 bob@example.com 发邮件", r.what)
        // 没有 card.rule（老 Core 的普通发送卡）→ 不是规则卡
        assertNull(rule("""{"kind":"send","channel":"email","recipient":"bob@example.com","subject":"hi"}"""))
        // 有 rule 但方向认不出：按普通卡画（同 web ruleOf）
        assertNull(rule("""{"kind":"send","channel":"email","rule":{"scope_kind":"recipient","scope_value":"x@y.z"}}"""))
    }

    @Test fun effectAndWhatFallBackToSubjectForOlderCards() {
        val r = rule("""{"kind":"send","channel":"email","subject":"以后别给他发邮件","rule_effect":"deny",
            "rule":{"effect":"deny","scope_kind":"recipient","scope_value":"bob@example.com"}}""")!!
        assertEquals("deny", r.effect)
        assertEquals("以后别给他发邮件", r.what)
    }

    @Test fun titleSaysWhatTheRuleDoesNotWhoToSendTo() {
        val allow = rule(allowJson)!!
        assertEquals(R.string.rc_cat_allow, RuleCard.title(allow).first.res)
        assertEquals("以后不用问", text(RuleCard.title(allow).first))
        assertEquals("以后「给 bob@example.com 发邮件」不用再问你", text(RuleCard.title(allow).second))

        val deny = rule("""{"kind":"send","channel":"email","rule_effect":"deny",
            "rule":{"effect":"deny","scope_kind":"channel","scope_value":"email","what":"发邮件"}}""")!!
        assertEquals(R.string.rc_cat_deny, RuleCard.title(deny).first.res)
        assertEquals("以后都不做", text(RuleCard.title(deny).first))
        assertEquals("以后都不做「发邮件」", text(RuleCard.title(deny).second))

        // 没有 what：换成不带对象的一句，不出现残缺的「以后「」」
        val bare = RuleAsk("allow", "channel", "email", "")
        assertEquals("以后不用问", text(RuleCard.title(bare).first))
        assertEquals("以后这类事不用再问你", text(RuleCard.title(bare).second))
        assertEquals("以后都不做这类事", text(RuleCard.title(RuleAsk("deny", "channel", "email", "")).second))
    }

    @Test fun scopeSaysWhoOrWhichChannelOrWhichKindOfCommand() {
        assertEquals("只对 bob@example.com", text(RuleCard.scope(rule(allowJson)!!)))
        assertEquals("所有邮件", text(RuleCard.scope(RuleAsk("allow", "channel", "email", "发邮件"), channel)))
        assertEquals("所有短信", text(RuleCard.scope(RuleAsk("deny", "channel", "sms", "发短信"), channel)))
        assertEquals("只在 example.com", text(RuleCard.scope(RuleAsk("allow", "domain", "example.com", "在 example.com 提交"))))
        assertEquals("「GitHub」的所有操作", text(RuleCard.scope(RuleAsk("allow", "connector_all_actions", "GitHub", "在 GitHub 上建 issue"))))
        assertEquals("这一类的命令", text(RuleCard.scope(RuleAsk("allow", "danger_class", "rm_rf", "rm -rf x"))))
        // 范围取不到就不写这一行
        assertNull(RuleCard.scope(RuleAsk("allow", "recipient", "", "")))
        // 认不出的渠道原样写（不退成「消息」）
        assertEquals("所有carrier-pigeon", text(RuleCard.scope(RuleAsk("allow", "channel", "carrier-pigeon", "x"), channel)))
    }

    @Test fun dangerRuleShowsTheCommandAndTheClasses() {
        val c = card(dangerJson)
        val r = RuleCard.of(cardObj(dangerJson))!!
        assertEquals("allow", r.effect)
        // 记的是「这一类的命令」，不是执行这一次：类名跟在范围后面（这一句在卡上拼，这里断言这两段）
        assertEquals("递归强制删除、提权", RuleCard.dangerClasses(c, "、"))
        assertEquals("这一类的命令", text(RuleCard.scope(r)))
        assertEquals("这一类的命令：递归强制删除、提权",
            String.format(Locale.ROOT, strings.getValue("rc_danger_classes_fmt"), text(RuleCard.scope(r)), RuleCard.dangerClasses(c, "、")))
    }

    @Test fun noteAndButtonsFollowTheCard() {
        val a = approval(allowJson, allowOpts)
        assertTrue(text(RuleCard.note(rule(allowJson)!!))!!.startsWith("点了才记下这条规则：以后同类的事直接做"))
        assertTrue(text(RuleCard.note(RuleAsk("deny", "channel", "email", "发邮件")))!!.startsWith("点了才记下这条规则：以后同类的事都不做"))

        val b = RuleCard.buttons(a, rule(allowJson)!!)
        // 建立规则的两档（和 rule.effect 同向的排最前当主按钮）；「这一次」那类进下面一行
        assertEquals(listOf("allow_always:recipient", "deny_always:recipient"), b.main.map { it.id })
        assertEquals(listOf("allow_once", "deny"), b.more.map { it.id })
        // 拒绝规则：deny_always 是主按钮
        val denyRule = RuleAsk("deny", "channel", "email", "发邮件")
        val denyCard = approval("""{"kind":"send","channel":"email","rule_effect":"deny","rule":{"effect":"deny","scope_kind":"channel","scope_value":"email","what":"发邮件"}}""",
            opts("""{"id":"deny","decision":"deny","label":"不用了"}""",
                """{"id":"deny_always:channel","decision":"deny_always","label":"以后都不做","scope":"channel","value":"email"}"""))
        assertEquals(listOf("deny_always:channel"), RuleCard.buttons(denyCard, denyRule).main.map { it.id })
        // 一个规则选项都没有（Core 没下发文字）：退回显示全部，卡不至于点不了
        val onlyOnce = approval(allowJson, opts("""{"id":"allow_once","decision":"allow_once","label":"这次允许"}"""))
        assertEquals(listOf("allow_once"), RuleCard.buttons(onlyOnce, rule(allowJson)!!).main.map { it.id })
    }

    @Test fun decidedLineOnlySaysWhatHappenedToTheRule() {
        val r = rule(allowJson)!!
        val granted = Granted("allow", "recipient", "bob@example.com", text = "以后发给 bob@example.com 都直接发")
        assertEquals("已记下 · 以后发给 bob@example.com 都直接发",
            text(RuleCard.decided(approval(allowJson, allowOpts, "approved", "allow_always", granted), r)!!.second))
        // Core 没给 granted.text（危险命令那类只记类）：用 what 拼一句，不写「没有记下」
        assertEquals("已记下 · 以后「给 bob@example.com 发邮件」不用再问",
            text(RuleCard.decided(approval(allowJson, allowOpts, "approved", "allow_always"), r)!!.second))
        // 点了 deny（不记这条规则）：说清以后照常问，不说「没有发送」
        assertEquals("没有记下这条规则，以后照常问你。", text(RuleCard.decided(approval(allowJson, allowOpts, "denied", "deny"), r)!!.second))
        assertEquals("已过期，这条规则没有记下。", text(RuleCard.decided(approval(allowJson, allowOpts, "timed_out"), r)!!.second))
        // 关掉功能时作废的卡：Core 写好的原因
        assertEquals("因功能关闭停止", text(RuleCard.decided(approval(allowJson, allowOpts, "timed_out", stopReason = "因功能关闭停止"), r)!!.second))
        // 批准了却没写进规则（Core 取不到范围时把决定退成 allow_once）
        assertEquals("这次没有记下规则，以后还会问你。", text(RuleCard.decided(approval(allowJson, allowOpts, "approved", "allow_once"), r)!!.second))
        assertNull(RuleCard.decided(approval(allowJson, allowOpts), r))
    }

    @Test fun decisionCarriesTheOptionIdFromTheCard() {
        val a = approval(allowJson, allowOpts)
        assertEquals("allow_always:recipient", optionIdOf(a, "allow_always", "recipient"))
        assertEquals("allow_always:recipient", optionIdOf(a, "allow_always", null))
        assertEquals("deny", optionIdOf(a, "deny", null))
        // 卡上没有这一项（换了范围）：不带 option_id，Core 按卡上的那一项判
        assertNull(optionIdOf(a, "allow_always", "channel"))
    }

    @Test fun ruleCardsStayOutOfBatchAllow() {
        val plain = approval("""{"kind":"send","channel":"email","recipient":"a@example.com","recipient_display":"a@example.com"}""",
            opts("""{"id":"allow_once","decision":"allow_once","label":"这次允许"}"""))
        val payment = approval("""{"kind":"payment","merchant":"店"}""", opts("""{"id":"allow_once","decision":"allow_once","label":"批准"}"""))
        val rule = approval(allowJson, allowOpts)
        assertEquals(listOf(plain), batchableSends(listOf(plain, payment, rule)))
    }
}
