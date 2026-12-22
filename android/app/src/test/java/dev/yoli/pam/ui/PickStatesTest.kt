// K20 P1（Android 11 / MIUI 12.5.6）：相册选图「点了确定 → 没反应」。
// 根因（2026-12-14 真机实测，真值表见 ui/PickStates.kt 文件头）：MIUI 图库确实 setResult(RESULT_OK, clipData=1 uri)，
// 但**经系统 chooser 转交时结果被吞成 RESULT_CANCELED + null**；直连（显式组件）就正常。
// 这里钉住：三态判据（含 chooserRisk / wentAway 两条过程证据）、降级链只降一次、读不开单独一句提示。
// 纯 JVM，不需要 Robolectric。
package dev.yoli.pam.ui

import android.app.Activity
import dev.yoli.pam.R
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotSame
import org.junit.Assert.assertTrue
import org.junit.Test

class PickStatesTest {

    /** 与平台常量对齐（数值相等才敢在纯逻辑里写 -1 / 0；这两个是编译期内联常量，不会被 stub 影响） */
    @Test fun platformResultCodesMatchTheOnesThePureLogicUses() {
        assertEquals(Activity.RESULT_OK, PICK_RESULT_OK)
        assertEquals(Activity.RESULT_CANCELED, PICK_RESULT_CANCELED)
    }

    // ---- ① 直连路径（不被系统插 chooser）：结果层怎么说就怎么算 ----

    @Test fun directLaunchWithUriIsPickedStraightThrough() {
        // 实测形态：rc=-1 + clipData 1 项 + data 为 null（MIUI 把 uri 放 clipData，不放 data）
        val outcome = classifyPick(PICK_RESULT_OK, hasData = true, uriCount = 1, hasClip = true, chooserRisk = false, wentAway = true)
        assertEquals(PickOutcome.PICKED, outcome)

        val turn = PickTurn(pickOrder(imageOnly = true))
        val step = turn.onOutcome(outcome)
        assertEquals(PickStep.Pass, step)
        assertEquals("直传不用说话", PickEffect.NONE, effectOf(step))
        assertEquals("没换档", PickTier.ALBUM, turn.current)
    }

    @Test fun directLaunchCancelIsSilentNoDegradeNoNotice() {
        // 直连时 rc=0 + 没有 intent 就只可能是用户按了返回：静默收工，不降级、不提示
        val outcome = classifyPick(PICK_RESULT_CANCELED, hasData = false, uriCount = 0, hasClip = false, chooserRisk = false, wentAway = true)
        assertEquals(PickOutcome.CANCELED, outcome)

        val turn = PickTurn(pickOrder(imageOnly = true))
        val step = turn.onOutcome(outcome)
        assertEquals(PickStep.Cancel, step)
        assertEquals("取消不能有任何提示", PickEffect.CANCEL, effectOf(step))
        assertEquals("没降级：还停在相册这档", 0, turn.index)
        assertEquals(PickTier.ALBUM, turn.current)
        assertTrue(turn.canDegrade)
    }

    // ---- ② chooser 路径：结果被吞（rc=0 + null），靠过程证据分开 ----

    @Test fun chooserSwallowedPickDegradesOnceInsteadOfSilence() {
        // 这块机器上的真实形态：图库 setResult(rc=-1, clip=1 uri) → 本 App 收到 rc=0 + null，
        // 而且这次拉起前就知道会被插 chooser、也确实离开过去选择器 → 不能当取消
        val outcome = classifyPick(PICK_RESULT_CANCELED, hasData = false, uriCount = 0, hasClip = false, chooserRisk = true, wentAway = true)
        assertEquals(PickOutcome.EMPTY, outcome)

        val turn = PickTurn(pickOrder(imageOnly = true))
        val step = turn.onOutcome(outcome)
        assertEquals(PickStep.Degrade(PickTier.ALBUM, PickTier.DOC, PickTrigger.EMPTY), step)
        assertEquals("降级当场要说一句", PickEffect.NOTICE, effectOf(step))
        assertEquals("换到文档选择器", PickTier.DOC, turn.current)
        assertFalse("只降一次（相册 → 文档），不做无限重试", turn.canDegrade)
        assertEquals("说的是「没把图片交回来」，不是「没响应」", R.string.pick_fallback_empty_fmt, degradeNoticeRes(PickTrigger.EMPTY))
    }

    @Test fun chooserPathWithoutLeavingTheAppStaysCancel() {
        // 会被插 chooser，但这一轮根本没离开过前台（选择器没起来 / 结果是伪造的迟到包）：还是取消，别降级
        assertEquals(
            PickOutcome.CANCELED,
            classifyPick(PICK_RESULT_CANCELED, hasData = false, uriCount = 0, chooserRisk = true, wentAway = false),
        )
    }

    @Test fun resultThatWasNotOursIsIgnored() {
        // 不是这次拉起的（对不上档位）：当取消，别把用户没选的东西挂上去
        assertEquals(PickOutcome.CANCELED, classifyPick(PICK_RESULT_OK, hasData = true, uriCount = 0, launchedByApp = false))
    }

    @Test fun okWithoutAnyAddressIsEmptyNotCancel() {
        // 交回了结果但没有地址：RESULT_OK 却没 data / 带了个空 intent / clipData 非空但 0 项 —— 都不是取消
        assertEquals(PickOutcome.EMPTY, classifyPick(PICK_RESULT_OK, hasData = false, uriCount = 0))
        assertEquals(PickOutcome.EMPTY, classifyPick(PICK_RESULT_OK, hasData = true, uriCount = 0))
        assertEquals(PickOutcome.EMPTY, classifyPick(PICK_RESULT_CANCELED, hasData = true, uriCount = 0))
        assertEquals(PickOutcome.EMPTY, classifyPick(PICK_RESULT_CANCELED, hasData = false, uriCount = 0, hasClip = true))
    }

    // ---- ③ 读不开：单独一句话，不进降级链 ----

    @Test fun unreadableHasItsOwnNoticeAndDoesNotDegrade() {
        // 「这张图读不出来，换一张」和「选择器没把图交回来」是两件事：前者不换入口、不降级
        assertEquals(R.string.pick_read_failed, readFailedNoticeRes())
        assertNotEquals("不能复用「空结果」那句", R.string.pick_empty_fmt, readFailedNoticeRes())
        assertNotEquals("也不能复用降级那句", R.string.pick_fallback_empty_fmt, readFailedNoticeRes())
    }

    // ---- ④ 降级链：走到底给可读提示，再回来也不重复降级 ----

    @Test fun emptyAgainAfterDegradePromptsInsteadOfSilence() {
        val turn = PickTurn(pickOrder(imageOnly = true))
        assertEquals(PickStep.Degrade(PickTier.ALBUM, PickTier.DOC, PickTrigger.EMPTY), turn.onOutcome(PickOutcome.EMPTY))

        // 文档选择器也交回空结果（K20 上这条没坏，但坏的机器可能是另一条）
        val step = turn.onOutcome(classifyPick(PICK_RESULT_OK, hasData = false, uriCount = 0))
        assertEquals(PickStep.Exhausted(PickTier.DOC, PickTrigger.EMPTY), step)
        assertEquals("空结果走到底必须说出来", PickEffect.NOTICE, effectOf(step))

        // 再回来一次也不会又降一级
        assertEquals(PickStep.Exhausted(PickTier.DOC, PickTrigger.EMPTY), turn.onOutcome(PickOutcome.EMPTY))
    }

    @Test fun pickerThatNeverCameUpStillGetsTheDialog() {
        // 和「空结果」区分开：拉不起来 → 三档对话框，而不是「没把图片交回来」那句
        assertEquals(PickEffect.DIALOG, effectOf(PickTurn(pickOrder(imageOnly = false)).fail(PickTrigger.LAUNCH_FAIL)))
        assertEquals(PickEffect.NOTICE, effectOf(PickTurn(pickOrder(imageOnly = false)).fail(PickTrigger.EMPTY)))
        assertEquals(R.string.pick_fallback_fmt, degradeNoticeRes(PickTrigger.LAUNCH_FAIL))
    }

    // ---- 降级顺序（上次坏掉的那档排最后；换入口 / 调试开关排最前） ----

    @Test fun orderKeepsThePicturePathAlbumFirstAndRememberedFailLast() {
        assertEquals(listOf(PickTier.ALBUM, PickTier.DOC), pickOrder(imageOnly = true))
        assertEquals(listOf(PickTier.DOC, PickTier.ALBUM), pickOrder(imageOnly = true, lastFail = PickTier.ALBUM))
        assertEquals(listOf(PickTier.DOC, PickTier.ALBUM), pickOrder(imageOnly = true, force = PickTier.DOC))
        assertEquals(listOf(PickTier.DOC), pickOrder(imageOnly = false))
        assertEquals(listOf(PickTier.ALBUM, PickTier.DOC), pickOrder(imageOnly = false, force = PickTier.ALBUM))
    }

    // ---- ⑤ P1-2：过程证据在 remember 住的 PickFlowState 里，不在 contract 实例上 ----

    /**
     * formal/android FINDINGS P1-2 的反例轨迹：`rememberLauncherForActivityResult(contract)` 以 contract 实例参与组合，
     * 每次重组都新建实例 → `ActivityResultRegistry` 里登记的换成新实例 → 结果回来时由**登记时那个** contract
     * 调 `parseResult`。证据若挂在实例字段上，`parseResult` 读到的就是新实例的构造默认值 false
     * → 被 chooser 吞掉的「确定」（rc=0 + null）被判成 CANCELED（静默、不降级、不提示，0 次 /v1/uploads）。
     * 修法：证据挪到 `PickFlowState.launch`（remember 住的那一份），换多少个 contract 实例都读同一份。
     */
    @Test fun chooserRiskSurvivesRecompositionWithAFreshContractInstance() {
        val st = PickFlowState()
        // 第一次拉起：createIntent 里定下「这次会弹 chooser」（K20 上应答者不唯一的那台）
        val first = AlbumImages(multiple = true, launch = st.launch)
        assertEquals("构造默认：还没拉起过，不该说会弹 chooser", false, first.parseResult(PICK_RESULT_CANCELED, null).chooserRisk)
        st.launch.chooserRisk = true

        // 重组：contract 是一个**新实例**（同一个 remember 住的 st）
        val afterRecomposition = AlbumImages(multiple = true, launch = st.launch)
        val ret = afterRecomposition.parseResult(PICK_RESULT_CANCELED, null)

        assertTrue("新实例必须读到同一次拉起的过程证据", ret.chooserRisk)
        assertEquals("被 chooser 吞掉的确定：rc=0 + null 仍然是 EMPTY（不判 CANCELED）", PickOutcome.EMPTY,
            classifyPick(
                resultCode = ret.resultCode, hasData = ret.hasIntent, uriCount = ret.uris.size,
                hasClip = ret.hasClip, chooserRisk = ret.chooserRisk, wentAway = true,
            ))

        // 走完一步状态机：降级一次到文档选择器，并且说一句（K20 上就是这一步没发生）
        val turn = PickTurn(pickOrder(imageOnly = true))
        assertEquals(
            PickStep.Degrade(PickTier.ALBUM, PickTier.DOC, PickTrigger.EMPTY),
            turn.onOutcome(classifyPick(ret.resultCode, ret.hasIntent, ret.uris.size, ret.hasClip, chooserRisk = ret.chooserRisk, wentAway = true)),
        )
        assertTrue("降级当场要有提示", effectOf(PickStep.Degrade(PickTier.ALBUM, PickTier.DOC, PickTrigger.EMPTY)) == PickEffect.NOTICE)
    }

    /** 同一个界面里两个 picker（ChatComposer 的「照片」和「文件」）各自一份证据，不能串。 */
    @Test fun twoPickersGetTheirOwnProcessEvidence() {
        val photos = PickFlowState()
        val files = PickFlowState()
        assertNotSame("每个 picker 一份 state", photos.launch, files.launch)
        photos.launch.chooserRisk = true
        assertFalse("照片档弹过 chooser，文件档不能被带着走", files.launch.chooserRisk)
        assertFalse(
            "文件档的 rc=0 + null 仍是真取消",
            AlbumImages(multiple = false, launch = files.launch).parseResult(PICK_RESULT_CANCELED, null).chooserRisk,
        )
    }

    /** 直连（应答者定得出来）时不清成「永远 false」：下一次拉起真的会弹 chooser 也要能写回来。 */
    @Test fun factsFollowTheLatestLaunchNotTheFirstOne() {
        val st = PickFlowState()
        st.launch.chooserRisk = true
        // 下一次拉起：应答者定出来了 → 写回 false（长列表里换了个应答者也得跟上）
        st.launch.chooserRisk = false
        assertFalse(AlbumImages(true, st.launch).parseResult(PICK_RESULT_CANCELED, null).chooserRisk)
        assertEquals(
            "直连时 rc=0 + null 就是真取消：静默、不降级",
            PickOutcome.CANCELED,
            classifyPick(PICK_RESULT_CANCELED, hasData = false, uriCount = 0, chooserRisk = false, wentAway = true),
        )
    }
}
