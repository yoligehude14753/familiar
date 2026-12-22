package dev.yoli.pam.adb

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AdbIdentityStoredTest {
    private class Mem(var bytes: ByteArray? = null, val broken: Boolean = false) : AdbKeyStore {
        override fun read(): ByteArray? = if (broken) throw AdbKeyUnreadableException("broken") else bytes
        override fun write(pkcs8: ByteArray) { bytes = pkcs8 }
        override fun clear() { bytes = null }
    }

    @Test fun hasStoredDoesNotCreateAKey() {
        val mem = Mem()
        val src = AdbIdentitySource(mem, { "familiar@test" })
        assertFalse(src.hasStored())
        assertFalse(mem.bytes != null) // 只看一眼，不新建
    }

    @Test fun hasStoredSeesTheKeyAfterConnectOrPairingCreatedIt() {
        val mem = Mem()
        AdbIdentitySource(mem, { "familiar@test" }).forPairing()
        assertTrue(AdbIdentitySource(mem, { "familiar@test" }).hasStored())
    }

    @Test fun unreadableKeyCountsAsNoKey() {
        assertFalse(AdbIdentitySource(Mem(bytes = byteArrayOf(1), broken = true), { "familiar@test" }).hasStored())
    }
}
