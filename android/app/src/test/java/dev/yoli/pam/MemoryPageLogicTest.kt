// 记忆页「看得见、管得住」的纯逻辑（ui/MemoryScreen.kt MemLogic，docs/design/portrait.md §D.2 / §D.4）：memory.page 解析（推断、几份材料、来自哪张图、变化记录、画像按句）、
// 文案选择（几份材料、来自截图 / 照片、变化的动作）、原图地址、按句拼回一段。单测里读不到资源值，只比资源 id。
package dev.yoli.pam

import dev.yoli.pam.ui.MemChange
import dev.yoli.pam.ui.MemImage
import dev.yoli.pam.ui.MemLogic
import dev.yoli.pam.ui.MemRow
import dev.yoli.pam.ui.MemSentence
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MemoryPageLogicTest {
    private fun parse(s: String) = MemLogic.page(Json.parseToJsonElement(s).jsonObject)

    @Test fun themesFlattenForPickingAndGroupsCollapseSameSource() {
        val d = parse("""{"portrait":{"text":"最近在写记账小程序。\n你不吃香菜。","updated_at":1,
              "sentences":[{"text":"最近在写记账小程序。","claims":["s2"],"theme":"doing"},{"text":"你不吃香菜。","claims":["p1"],"theme":"likes"}],
              "themes":[{"key":"doing","label":"在做的事","sentences":[{"text":"最近在写记账小程序。","claims":["s2"]}]},
                        {"key":"likes","label":"偏好与习惯","sentences":[{"text":"你不吃香菜。","claims":["p1"]}]},{"key":"empty","label":"空","sentences":[]}]},
            "sections":[{"key":"recent","items":[{"claim_id":"a","text":"A"},{"claim_id":"s2","text":"S2","display":"最近在写记账小程序"},{"claim_id":"b","text":"B"},{"claim_id":"s1","text":"S1"}],
              "groups":[{"key":"screen:mac.screen","from":"屏幕上的应用","count":2,"latest":"最近在写记账小程序","at":5,"claims":["s2","s1"]}]},
              {"key":"preference","items":[{"claim_id":"p1","text":"不吃香菜"}]}]}""")
        assertEquals(listOf("doing", "likes"), d.themes.map { it.key })  // 没有句子的主题不要
        assertEquals(listOf("最近在写记账小程序。", "你不吃香菜。"), d.sentences.map { it.text })  // 点一句的编号跨主题连续
        val rows = MemLogic.sectionRows(d.sections[0].second, d.groups["recent"].orEmpty())
        assertEquals(listOf("a", "G:s2,s1", "b"), rows.map { when (it) { is MemRow.Item -> it.c.id; is MemRow.Group -> "G:" + it.items.joinToString(",") { c -> c.id } } })
        assertEquals("A；最近在写记账小程序", MemLogic.sectionPreview(rows, "；"))
        assertTrue(d.groups["preference"].orEmpty().isEmpty())
        // 组里只剩一条：照单条；旧 Core 没有 groups：全是单条
        assertTrue(MemLogic.sectionRows(d.sections[0].second.filter { it.id != "s1" }, d.groups["recent"].orEmpty()).all { it is MemRow.Item })
        assertTrue(MemLogic.sectionRows(d.sections[0].second, emptyList()).all { it is MemRow.Item })
    }

    @Test fun parsesHypothesisEvidenceImagesChangesSentences() {
        val d = parse("""{"portrait":{"text":"你在做 Familiar 发版。你喜欢简短的回答。","updated_at":1700000000000,
              "sentences":[{"text":"你在做 Familiar 发版。","claims":["c1","c9"]},{"text":"你喜欢简短的回答。","claims":[]},{"text":"  "}]},
            "sections":[{"key":"recent","items":[
              {"claim_id":"c1","kind":"fact","text":"他在做 Familiar 发版","display":"你在做 Familiar 发版","quote":"","at":1699000000000,"hypothesis":true,"confidence":0.6,"evidence":1,
               "source":{"kind":"external","from":"截图","at":1699100000000,"images":[
                 {"id":"obs_1","at":1699000000000,"type":"chat","shot":true,"available":false},{"id":42,"at":1699100000000,"type":"doc","shot":true,"available":true},{"at":1}]}},
              {"claim_id":"c2","text":"他不吃香菜","quote":"我不吃香菜","at":1,"source":{"kind":"user"}}]},
              {"key":"preference","items":[]}],
            "changes":[{"at":1699200000000,"action":"promoted","display":"你在做 Familiar 发版","reason":"另一张截图也这么说","claim_id":"c1"},
                       {"at":1,"action":"expired","display":"  ","reason":"x","claim_id":"c3"},{"action":"brand_new","display":"别的"}]}""")
        val c1 = d.sections[0].second[0]
        assertTrue(c1.hypothesis); assertEquals(1, c1.evidence); assertEquals("你在做 Familiar 发版", c1.display); assertEquals("截图", c1.from)
        assertEquals(listOf(MemImage("obs_1", 1699000000000, true, false), MemImage("42", 1699100000000, true, true)), c1.images)
        val c2 = d.sections[0].second[1]
        assertFalse(c2.hypothesis); assertNull(c2.evidence); assertTrue(c2.images.isEmpty())
        assertEquals(listOf(MemChange(1699200000000, "promoted", "你在做 Familiar 发版", "另一张截图也这么说", "c1"), MemChange(null, "brand_new", "别的", "", "")), d.changes)
        assertEquals(listOf(MemSentence("你在做 Familiar 发版。", listOf("c1", "c9")), MemSentence("你喜欢简短的回答。", emptyList())), d.sentences)
        assertEquals(1700000000000L, d.portraitAt)
    }

    @Test fun oldCoreWithoutNewFieldsShowsNothingExtra() {
        val d = parse("""{"portrait":{"text":"你喜欢简短的回答。","updated_at":null},"sections":[{"key":"fact","items":[{"claim_id":"c1","text":"他在北京","quote":"","at":5,"source":{"kind":"user"}}]}]}""")
        assertTrue(d.changes.isEmpty()); assertTrue(d.sentences.isEmpty()); assertEquals("你喜欢简短的回答。", d.portrait)
        val c = d.sections[0].second[0]
        assertFalse(c.hypothesis); assertNull(c.evidence); assertNull(MemLogic.imageLine(c.images)); assertEquals("他在北京", c.display)
        assertTrue(parse("{}").sections.isEmpty())
    }

    @Test fun boundaryShowsMaskUntilOpenedAndOldCoreHasNoDetail() {
        val d = parse("""{"sections":[{"key":"boundary","items":[{"claim_id":"b1","text":"别主动提：老东家","display":"猫的事","detail":"老东家","label":"猫的事"},{"claim_id":"b2","text":"别提体检","display":"别提体检"}]}]}""")
        val (b1, b2) = d.sections[0].second
        assertEquals("猫的事", b1.display); assertEquals("老东家", b1.detail); assertEquals("猫的事", b1.label)
        assertNull(b2.detail); assertEquals("", b2.label)
    }

    @Test fun evidenceWording() {
        assertNull(MemLogic.evidenceRes(null)); assertNull(MemLogic.evidenceRes(0))
        assertEquals(R.string.mp_evidence_one, MemLogic.evidenceRes(1))
        assertEquals(R.string.mp_evidence_n_fmt, MemLogic.evidenceRes(2)); assertEquals(R.string.mp_evidence_n_fmt, MemLogic.evidenceRes(7))
    }

    @Test fun imageLineSaysScreenshotOrPhotoAndWhichCanOpen() {
        val shot = MemLogic.imageLine(listOf(MemImage("a", 10, true, false), MemImage("b", 30, true, true), MemImage("c", 20, false, true)))!!
        assertEquals(R.string.mp_from_shot, shot.res); assertEquals(30L, shot.at); assertEquals(listOf("b", "c"), shot.open)
        val photo = MemLogic.imageLine(listOf(MemImage("p", null, false, false)))!!
        assertEquals(R.string.mp_from_photo, photo.res); assertNull(photo.at); assertTrue(photo.open.isEmpty()) // 原图都不在了：写「原图已不在」
        assertNull(MemLogic.imageLine(emptyList()))
        assertEquals("/v1/ingest/image/obs_1", MemLogic.imagePath("obs_1"))
        assertEquals("/v1/ingest/image/a%2Fb%20c", MemLogic.imagePath("a/b c"))
    }

    @Test fun changeActionWording() {
        val all = listOf("corroborated", "promoted", "demoted", "stale", "superseded", "expired", "extended", "merged").map { MemLogic.changeRes(it) }
        assertTrue(all.all { it != null }); assertEquals(8, all.toSet().size)
        assertEquals(R.string.mp_chg_promoted, MemLogic.changeRes("promoted")); assertEquals(R.string.mp_chg_demoted, MemLogic.changeRes("demoted"))
        assertNull(MemLogic.changeRes("brand_new"))
        assertEquals(3, MemLogic.CHANGES_SHOWN)
    }

    @Test fun changeSubLineIsActionDateReason() {
        assertEquals("升为确定 · 11月12日 · 另外三张照片也这么说", MemLogic.changeSub("升为确定", "11月12日", "另外三张照片也这么说"))
        assertEquals("11月12日 · 原因", MemLogic.changeSub(null, "11月12日", " 原因 "))  // 不认识的动作不写
        assertEquals("标为过期", MemLogic.changeSub("标为过期", "", ""))
        assertEquals("", MemLogic.changeSub(null, "", " "))
    }

    @Test fun portraitSplitsIntoOneCardPerTheme() {
        val d = parse("""{"portrait":{"text":"整段","themes":[
              {"key":"doing","label":"在做的事","sentences":[{"text":"你在做一个个人助理。","claims":["c1","gone"]},{"text":"同时在补跑步的进度。","claims":["c2","c1"]}]},
              {"key":"likes","label":"偏好","sentences":[{"text":"You like short answers."},{"text":"You run on weekends."}]},
              {"key":"empty","label":"空","sentences":[]}]},"sections":[]}""")
        val cards = MemLogic.portraitCards(d, setOf("c1", "c2", "c3"))
        assertEquals(listOf("doing", "likes"), cards.map { it.key })
        assertEquals("你在做一个个人助理。同时在补跑步的进度。", cards[0].text)
        assertEquals(listOf("c1", "c2"), cards[0].claims)  // 已经不在页面上的条目不算依据，同一条只算一次
        assertEquals("You like short answers. You run on weekends.", cards[1].text)  // 英文句子之间补空格
        assertEquals("偏好", cards[1].label); assertTrue(cards[1].claims.isEmpty())
    }

    @Test fun portraitWithoutThemesIsOneUntitledCard() {
        val bySentence = parse("""{"portrait":{"text":"整段","sentences":[{"text":"第一句。","claims":["c1"]},{"text":"第二句。","claims":["x"]}]},"sections":[]}""")
        val one = MemLogic.portraitCards(bySentence, setOf("c1")).single()
        assertEquals("", one.label); assertEquals("第一句。第二句。", one.text); assertEquals(listOf("c1"), one.claims)
        val plain = MemLogic.portraitCards(parse("""{"portrait":{"text":" 只有整段的旧画像 "},"sections":[]}"""), emptySet()).single()
        assertEquals("只有整段的旧画像", plain.text); assertTrue(plain.claims.isEmpty())
        assertTrue(MemLogic.portraitCards(parse("""{"portrait":{"text":""},"sections":[]}"""), emptySet()).isEmpty())  // 还没写过：没有卡
        assertTrue(MemLogic.portraitCards(parse("""{"sections":[]}"""), emptySet()).isEmpty())
    }

    @Test fun sentencesJoinBackIntoOneParagraph() {
        assertEquals("", MemLogic.sentenceSep("你在做 Familiar 发版。"))
        assertEquals(" ", MemLogic.sentenceSep("You are shipping Familiar."))
        assertEquals("", MemLogic.sentenceSep("Trailing space "))
        assertEquals("", MemLogic.sentenceSep(""))
    }
}
