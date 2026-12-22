// 关于页更新说明分段与自动下载提示（ota/Updater.kt aboutNotes / announceOnce，bugs-0.3.9.2 A1、A2）；已装开发包比最新发布新时不升级、说清楚原因。
package dev.yoli.pam.ota

import android.content.pm.PackageInstaller
import dev.yoli.pam.ota.Updater.InstallError as E
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AboutNotesTest {
    private fun rel(v: String, notes: String) = Updater.Release(v, 1, "/apk", "", notes)

    @Test fun downloadingVersionNotesComeFirst() {
        val s = Updater.aboutNotes("0.3.9.1", "旧一；旧二", rel("0.3.9.2+451568", "新一；新二；update"))
        assertEquals(listOf("0.3.9.2" to true, "0.3.9.1" to false), s.map { it.version to it.incoming })
        assertEquals(listOf("新一", "新二"), s[0].items)
        assertEquals(listOf("旧一", "旧二"), s[1].items)
    }

    @Test fun noIncomingOrSameVersionShowsOnlyInstalled() {
        assertEquals(listOf("0.3.9.1"), Updater.aboutNotes("0.3.9.1", "旧一", null).map { it.version })
        assertEquals(listOf(false), Updater.aboutNotes("0.3.9.1", "旧一", rel("0.3.9.1+2", "别的")).map { it.incoming })
    }

    @Test fun emptySectionsAreDropped() {
        assertEquals(listOf("0.3.9.2"), Updater.aboutNotes("0.3.9.1", "", rel("0.3.9.2", "新一")).map { it.version })
        assertEquals(emptyList<Updater.NoteSection>(), Updater.aboutNotes("0.3.9.1", "update", rel("0.3.9.2", "")))
    }

    @Test fun announceOncePerVersion() {
        val seen = mutableSetOf<String>()
        assertEquals("0.3.9.3", Updater.announceOnce(Updater.Check.Downloading("0.3.9.3"), seen))
        assertNull(Updater.announceOnce(Updater.Check.Downloading("0.3.9.3", 40), seen)) // 进度更新不再提示
        assertNull(Updater.announceOnce(Updater.Check.Downloading("0.3.9.3", 40, resuming = true), seen))
        assertNull(Updater.announceOnce(Updater.Check.Checking, seen))
        assertNull(Updater.announceOnce(Updater.Check.Latest, seen))
        assertEquals("0.3.9.4", Updater.announceOnce(Updater.Check.Downloading("0.3.9.4"), seen))
    }

    @Test fun devBuildNewerThanReleaseIsNotAnUpgrade() {
        assertTrue(Updater.newerInstalled(manifestBuild = 451691, installedBuild = 451731)) // 分支包装在手机上
        assertFalse(Updater.newerInstalled(451691, 451691)) // 同一版：已是最新
        assertFalse(Updater.newerInstalled(451800, 451731)) // 真有新版：照常下载
        assertFalse(Updater.newerInstalled(0, 451731)) // manifest 没给 build
    }

    @Test fun devVersionNamesAreRecognised() {
        assertTrue(Updater.isDevName("0.3.9.3-dev+451731"))
        assertTrue(Updater.isDevName("dev+451731"))
        assertFalse(Updater.isDevName("0.3.9.3+451691"))
        assertFalse(Updater.isDevName("0.3.0+451731"))
        assertTrue(Updater.isDevName("0.3.9.85-dev-gov.1+451731"))
        assertFalse(Updater.isDevName("0.3.9.85-gov.1+462866"))
    }

    @Test fun variantSuffixDoesNotChangeBuildComparison() {
        assertTrue(Updater.newerInstalled(manifestBuild = 451691, installedBuild = 462866))
        assertFalse(Updater.newerInstalled(manifestBuild = 462900, installedBuild = 462866))
        assertEquals("0.3.9.85-gov.1", "0.3.9.85-gov.1+462866".substringBefore('+'))
    }

    @Test fun downgradeInstallFailureIsDetected() {
        assertTrue(Updater.isDowngradeFailure("INSTALL_FAILED_VERSION_DOWNGRADE: Downgrade detected: Update version code 451691 is older than current 451731"))
        assertFalse(Updater.isDowngradeFailure("INSTALL_FAILED_INSUFFICIENT_STORAGE"))
        assertFalse(Updater.isDowngradeFailure(null))
    }

    @Test fun installFailureSaysWhyAndClearsReady() {
        assertEquals(E.Downgrade, Updater.installError(PackageInstaller.STATUS_FAILURE_INCOMPATIBLE, "INSTALL_FAILED_VERSION_DOWNGRADE: Downgrade detected"))
        assertEquals(E.Conflict, Updater.installError(PackageInstaller.STATUS_FAILURE_CONFLICT, "INSTALL_FAILED_UPDATE_INCOMPATIBLE"))
        assertEquals(E.Conflict, Updater.installError(PackageInstaller.STATUS_FAILURE_INCOMPATIBLE, null))
        assertEquals(E.Storage, Updater.installError(PackageInstaller.STATUS_FAILURE_STORAGE, "INSTALL_FAILED_INSUFFICIENT_STORAGE"))
        assertEquals(E.Invalid, Updater.installError(PackageInstaller.STATUS_FAILURE_INVALID, null))
        assertEquals(E.Blocked, Updater.installError(PackageInstaller.STATUS_FAILURE_BLOCKED, null))
        assertEquals(E.Other, Updater.installError(PackageInstaller.STATUS_FAILURE, null))
        assertFalse(E.Downgrade.retryable)
        assertFalse(E.Conflict.retryable)
        assertTrue(E.Storage.retryable)
        Updater.installFailed(PackageInstaller.STATUS_FAILURE_STORAGE, null)
        assertEquals(Updater.State.None, Updater.state.value)
        assertEquals(Updater.Check.InstallFailed(E.Storage), Updater.checkState.value)
    }
}
