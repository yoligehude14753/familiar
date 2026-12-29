// R8 Android 真实硬件采集：正常上报、字段缺失 / 提供器异常时省略、芯片回退规则，
// 以及 node.register 参数确实携带可选 hardware。
package dev.yoli.pam.node

import dev.yoli.pam.proto.dbl
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import kotlin.math.roundToLong

class DeviceHardwareCollectorTest {
    private val gib = 1024.0 * 1024.0 * 1024.0

    private fun bytes(gb: Double): Long = (gb * gib).roundToLong()

    private fun collector(
        ram: () -> RamBytes? = { RamBytes(bytes(12.0), bytes(5.4)) },
        disk: () -> DiskBytes? = { DiskBytes(bytes(256.0), bytes(88.2)) },
        cores: () -> Int? = { 8 },
        chip: () -> String? = { "Qualcomm Snapdragon 855+" },
    ) = DeviceHardwareCollector(ram, disk, cores, chip)

    @Test fun collectsRealValuesWithOneDecimalRounding() {
        val hw = collector().collect()
        assertEquals(12.0, hw.ramTotalGb!!, 0.0)
        assertEquals(5.4, hw.ramAvailGb!!, 0.0)
        assertEquals(256.0, hw.diskTotalGb!!, 0.0)
        assertEquals(88.2, hw.diskFreeGb!!, 0.0)
        assertEquals("Qualcomm Snapdragon 855+", hw.chip)
        assertEquals(8, hw.cpuCores)

        // 12.34 GiB → 12.3，12.36 GiB → 12.4
        val rounded = collector(ram = { RamBytes(bytes(12.34), bytes(12.36)) }).collect()
        assertEquals(12.3, rounded.ramTotalGb!!, 0.0)
        assertEquals(12.4, rounded.ramAvailGb!!, 0.0)
    }

    @Test fun nonPositiveOrInvalidBytesAreOmittedNotFaked() {
        assertNull(roundGb(null))
        assertNull(roundGb(0L))
        assertNull(roundGb(-1024L))
        assertEquals(1.0, roundGb(bytes(1.0))!!, 0.0)

        val hw = buildDeviceHardware(
            ramTotalBytes = 0L,
            ramAvailBytes = -1L,
            diskTotalBytes = 0L,
            diskFreeBytes = -1L,
            cpuCores = 0,
            chip = "unknown",
        )
        assertNull(hw.toJson())
    }

    @Test fun missingSourcesOrProviderErrorsOmitOnlyThoseFields() {
        // 内存提供器抛异常，其余来源正常：只丢内存两项
        val hw = collector(
            ram = { error("memory unavailable") },
            disk = { DiskBytes(bytes(256.0), bytes(88.2)) },
            cores = { 8 },
            chip = { "unknown" },
        ).collect()
        val json = hw.toJson()
        assertNotNull(json)
        assertEquals(setOf("disk_total_gb", "disk_free_gb", "cpu_cores"), json!!.keys)
        assertEquals(256.0, json.dbl("disk_total_gb")!!, 0.0)
        assertEquals(88.2, json.dbl("disk_free_gb")!!, 0.0)
        assertEquals(8L, json.long("cpu_cores"))
        assertFalse("chip" in json)
    }

    @Test fun partialFieldsStayOmitted() {
        val hw = buildDeviceHardware(
            ramTotalBytes = bytes(8.0),
            ramAvailBytes = null,
            diskTotalBytes = bytes(64.0),
            diskFreeBytes = 0L,
            cpuCores = null,
            chip = "  ",
        )
        val json = hw.toJson()!!
        assertEquals(setOf("ram_total_gb", "disk_total_gb"), json.keys)
        assertEquals(8.0, json.dbl("ram_total_gb")!!, 0.0)
        assertEquals(64.0, json.dbl("disk_total_gb")!!, 0.0)
    }

    @Test fun chipPrefersSocModelThenFallsBackAndFiltersUnknown() {
        assertEquals(
            "Qualcomm Snapdragon 855+",
            chooseChip(31, "Snapdragon 855+", "Qualcomm", "qcom", "msm8150"),
        )
        // 型号里已经带厂商时不重复拼
        assertEquals(
            "Qualcomm Snapdragon 8 Gen 3",
            chooseChip(31, "Qualcomm Snapdragon 8 Gen 3", "Qualcomm", "qcom", "pineapple"),
        )
        // API 31 以下不读 SOC_MODEL / SOC_MANUFACTURER，识别 HARDWARE
        assertEquals("Snapdragon 865", chooseChip(30, "Snapdragon 888", "Qualcomm", "kona", "kona"))
        // SOC_MODEL 是 unknown 时回退 BOARD（HARDWARE 也 unknown）
        assertEquals("Snapdragon 855", chooseChip(31, "UNKNOWN", "unknown", "unknown", "msm8150"))
        // SOC_MODEL 缺失时，板号比泛称 qcom 更具体
        assertEquals("Qualcomm Snapdragon 865", chooseChip(31, "", "Qualcomm", "qcom", "kona"))
        // unknown / 空值一律过滤
        assertNull(chooseChip(31, "unknown", "UNKNOWN", "unknown", "unknown"))
        assertNull(chooseChip(31, null, null, null, null))
        assertNull(cleanChipPart("  "))
    }

    @Test fun android12UsesActualSocBeforeProbingLegacySources() {
        assertEquals("Qualcomm Snapdragon 8 Gen 3", chooseChip(
            31, " SM8650 ", " QCOM ", "qcom", "kona",
            property = { error("unnecessary property read") },
            cpuHardware = { error("unnecessary cpuinfo read") },
        ))
        assertEquals("Tensor G4", chooseChip(35, " Tensor G4 ", " UNKNOWN ", "qcom", "kona"))
        assertEquals("Google Tensor G3", chooseChip(34, "Google Tensor G3", "google", null, null))
        assertEquals("Qualcomm Snapdragon 888", chooseChip(32, "qcom", "Qualcomm", "qcom", "lahaina"))
        assertEquals(160, chooseChip(31, "a".repeat(200), "Maker", null, null)!!.length)
    }

    @Test fun k20PremiumResolves855PlusWithoutUpgradingEvery855() {
        fun k20(model: String, platform: String?) = chooseChip(
            30, null, null, "qcom", "raphael", deviceModel = model,
            property = { if (it == "ro.board.platform") platform else null },
        )
        val premium = "Redmi K20 Pro Premium Edition"
        assertEquals("Snapdragon 855 Plus", k20(premium, "msmnile"))
        assertEquals("Snapdragon 855 Plus", k20(premium, null))
        assertEquals("Qualcomm Snapdragon 855 Plus", chooseChip(31, "SM8150", "Qualcomm", "qcom", "raphael", premium))
        assertEquals("Snapdragon 855", k20("Redmi K20 Pro", "msmnile"))
        assertEquals("Snapdragon 855", k20("Other", "SM8150"))
        assertEquals("Snapdragon 855 Plus", collector(chip = { k20(premium, "msmnile") }).collect().toJson()!!.str("chip"))
    }

    @Test fun legacyPropertiesAndCpuInfoBeatGenericHardwareInOrder() {
        fun legacy(vararg properties: Pair<String, String>, cpu: String? = null) = chooseChip(
            29, null, null, "qcom", "kona", property = properties.toMap()::get, cpuHardware = { cpu },
        )
        assertEquals("Snapdragon 855+", legacy("ro.soc.model" to "Snapdragon 855+", "ro.hardware.chipname" to "SM8350"))
        assertEquals("Snapdragon 888", legacy("ro.soc.model" to "UNKNOWN", "ro.hardware.chipname" to "SM8350", "ro.board.platform" to "msmnile"))
        assertEquals("Snapdragon 855", legacy("ro.board.platform" to "msmnile"))
        val hardware = cpuInfoHardware(sequenceOf(
            "processor : 0", "Hardware : UNKNOWN", " Hardware\t: Qualcomm Technologies, Inc SM8150  ", "Revision : 0",
        ))
        assertEquals("Qualcomm Technologies, Inc SM8150", hardware)
        assertEquals("Snapdragon 855", legacy("ro.soc.model" to "qcom", cpu = hardware))
        assertNull(cpuInfoHardware(sequenceOf("processor : 0", "Hardware revision : 1", "Hardware:   ")))
    }

    @Test fun qualcommBoardAndModelAliasesAreWholeTokens() {
        for ((codes, name) in listOf(
            "msmnile sm8150" to "855", "kona sm8250" to "865", "lahaina sm8350" to "888",
            "taro sm8450" to "8 Gen 1", "sm8475" to "8+ Gen 1", "kalama sm8550" to "8 Gen 2",
            "pineapple sm8650" to "8 Gen 3", "sun sm8750" to "8 Elite", "sm7435 garnet" to "7s Gen 2",
        )) {
            for (code in codes.split(' ')) {
                assertEquals(code, "Snapdragon $name", chooseChip(30, null, null, "qcom", " ${code.uppercase()} "))
            }
        }
        assertEquals("SM81501", chooseChip(30, null, null, "qcom", "SM81501"))
        assertEquals("sunrise", chooseChip(30, null, null, "sunrise", null))
    }

    @Test fun mediatekExynosAndVendorOnlyHints() {
        assertEquals("Dimensity 1200", chooseChip(30, null, null, "mt6893", null))
        assertEquals("MediaTek Dimensity 9300", chooseChip(34, "MT6989", "MediaTek", null, null))
        assertEquals("Exynos 9820", chooseChip(29, null, null, "samsung", "universal9820"))
        assertEquals("Exynos 2100", chooseChip(30, null, null, "exynos2100", null))
        assertEquals("Samsung Exynos 2200", chooseChip(31, "s5e9925", "Samsung", null, null))
        assertEquals("Qualcomm", chooseChip(30, null, null, " QcOm ", "unknown"))
        assertEquals("Qualcomm", chooseChip(31, "unknown", "Qualcomm", "qcom", null))
        assertEquals("MediaTek", chooseChip(31, null, "MTK", null, null))
        assertEquals("NewChip 42", chooseChip(30, null, null, "qcom", null, property = { if (it == "ro.soc.model") "NewChip 42" else null }))
    }

    @Test fun nodeRegisterParamsCarriesHardwareObject() {
        val hw = collector().collect()
        val params = nodeRegisterParams(
            nodeId = "phone-1",
            displayName = "Xiaomi Phone",
            commands = JsonArray(emptyList()),
            permissions = JsonObject(emptyMap()),
            hardware = hw,
        )
        assertEquals("phone-1", params.str("node_id"))
        assertEquals("android", params.str("platform"))
        val hardware = params.obj("hardware")
        assertNotNull(hardware)
        assertEquals(
            setOf("ram_total_gb", "ram_avail_gb", "disk_total_gb", "disk_free_gb", "chip", "cpu_cores"),
            hardware!!.keys,
        )
        assertEquals(12.0, hardware.dbl("ram_total_gb")!!, 0.0)
        assertEquals(5.4, hardware.dbl("ram_avail_gb")!!, 0.0)
        assertEquals(256.0, hardware.dbl("disk_total_gb")!!, 0.0)
        assertEquals(88.2, hardware.dbl("disk_free_gb")!!, 0.0)
        assertEquals("Qualcomm Snapdragon 855+", hardware.str("chip"))
        assertEquals(8L, hardware.long("cpu_cores"))
    }

    @Test fun nodeRegisterParamsOmitsHardwareWhenNothingCollected() {
        val params = nodeRegisterParams(
            nodeId = "phone-1",
            displayName = "Xiaomi Phone",
            commands = JsonArray(emptyList()),
            permissions = JsonObject(emptyMap()),
            hardware = DeviceHardware(),
        )
        assertFalse(params.containsKey("hardware"))
        assertNull(params.obj("hardware"))
    }

    @Test fun appNodeRegisterWiringCollectsOffMainThreadAndSendsHardware() {
        val app = listOf(
            File("src/main/java/dev/yoli/pam/App.kt"),
            File("app/src/main/java/dev/yoli/pam/App.kt"),
        ).first { it.isFile }.readText()
        val register = app.substringAfter("private suspend fun registerNode()")
            .substringBefore("/** 助理名字")
        assertTrue("registerNode 要用 IO 线程采集硬件", "withContext(Dispatchers.IO)" in register)
        assertTrue("registerNode 要调用真实硬件采集器", "DeviceHardwareCollector.collect(app)" in register)
        assertTrue("node.register 参数走 nodeRegisterParams", "nodeRegisterParams(" in register)
        assertTrue("硬件要随 node.register 上报", "hardware = hardware" in register)
    }
}
