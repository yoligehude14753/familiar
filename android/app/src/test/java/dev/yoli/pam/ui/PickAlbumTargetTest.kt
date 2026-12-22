// K20 P1-2（Android 11 / MIUI 12.5.6）：相册档没进 MIUI 图库，进了 fileexplorer 的「选择文件」。
// 根因见 ui/PickAlbumTarget.kt 文件头：`queryIntentActivities(ACTION_PICK, image/*)` 在这台机上的顺序就是
// fileexplorer 第一、gallery 第二（两者 priority=0），旧代码照顺序取第一个。
// 这里钉住偏好真值表：图库 > 其它应答者 > 文件管理器 > 没有（= 退回隐式 Intent + chooserRisk）。
// 纯 JVM，不需要 Robolectric（候选只由两个 String 组成）。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PickAlbumTargetTest {

    // 2026-12-14 K20 实测的原样顺序（`cmd package query-activities --brief -a android.intent.action.PICK -t image/*`）
    private val fileExplorer = PickResponder("com.android.fileexplorer", "com.android.fileexplorer.activity.FileActivity")
    private val miuiGallery = PickResponder("com.miui.gallery", "com.miui.gallery.picker.PickGalleryActivity")
    private val googlePhotos = PickResponder("com.google.android.apps.photos", "com.google.android.apps.photos.picker.PickerActivity")
    private val resolver = PickResponder("android", "com.android.internal.app.ResolverActivity")

    // ---- ① 候选含 MIUI 图库 + fileexplorer（真机同序）→ 选图库 ----

    @Test fun galleryWinsEvenWhenFileExplorerComesFirst() {
        // 真机顺序原样搬进来：fileexplorer 在前。选它 = 上一版的行为（进「选择文件」），这里必须选图库
        val chosen = chooseAlbumResponder(listOf(fileExplorer, miuiGallery))
        assertEquals(miuiGallery, chosen)
        assertEquals("图库类", PickResponderKind.GALLERY, pickResponderKind(miuiGallery))
        assertEquals("文件管理器不算相册", PickResponderKind.FILE_BROWSER, pickResponderKind(fileExplorer))

        // 顺序反过来结论不变：偏好只看类别，不看系统排第几
        assertEquals(miuiGallery, chooseAlbumResponder(listOf(miuiGallery, fileExplorer)))
        // 系统 chooser 自己在候选里（理论上不会出现）时既不是图库也不是文件管理器，但绝不会赢过图库
        assertEquals(miuiGallery, chooseAlbumResponder(listOf(resolver, fileExplorer, miuiGallery)))
    }

    // ---- ② 只有 fileexplorer → 选它，且不置 chooserRisk ----

    @Test fun fileExplorerIsTheLastResortButStillExplicit() {
        val chosen = chooseAlbumResponder(listOf(fileExplorer))
        // 非 null = AlbumImages 会写显式 component、走直连 → chooserRisk=false（只有 null 才退回隐式 + chooserRisk=true）
        assertEquals(fileExplorer, chosen)
        assertEquals(PickResponderKind.FILE_BROWSER, pickResponderKind(fileExplorer))
        // 这台机没有图库应答 PICK 时，fileexplorer 也比系统 chooser 强（chooser 那条路会吞结果）
        assertNull(chooseAlbumResponder(emptyList()))
    }

    // ---- ③ 候选含 Google Photos（非 MIUI）→ 选它 ----

    @Test fun googlePhotosCountsAsGallery() {
        assertEquals(PickResponderKind.GALLERY, pickResponderKind(googlePhotos))
        assertEquals(googlePhotos, chooseAlbumResponder(listOf(fileExplorer, googlePhotos)))
        // 不带图库字样的第三方「附图」入口（OTHER）也排在文件管理器前面
        val chatAttach = PickResponder("com.example.chat", "com.example.chat.AttachImageActivity")
        assertEquals(PickResponderKind.OTHER, pickResponderKind(chatAttach))
        assertEquals(chatAttach, chooseAlbumResponder(listOf(fileExplorer, chatAttach)))
        // 真机上的系统 chooser 不算应答者：包名 android
        assertEquals(PickResponderKind.SYSTEM, pickResponderKind(resolver))
    }

    // ---- ④ 空候选（以及只有系统自身）→ 退隐式 + chooserRisk=true ----

    @Test fun noCandidateMeansImplicitIntentWithChooserRisk() {
        assertNull("没有应答者就必须退回隐式 Intent（调用方据此置 chooserRisk=true）", chooseAlbumResponder(emptyList()))
        assertNull("只剩系统自己也不能点名", chooseAlbumResponder(listOf(resolver)))
    }
}
