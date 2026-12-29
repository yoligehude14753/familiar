// 本机硬件真实采集（node.register 的可选 hardware）：内存 / 内部存储 / CPU 核心数 / 芯片型号。
// 在 IO 线程只读采集。旧系统还会尝试读取芯片属性和 /proc/cpuinfo，不申请新权限。
package dev.yoli.pam.node

import android.app.ActivityManager
import android.content.Context
import android.os.Build
import android.os.Environment
import android.os.StatFs
import android.util.Log
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import java.io.File
import java.io.IOException

private const val GIB = 1024.0 * 1024.0 * 1024.0
private const val CHIP_MAX = 160
private const val CORES_MAX = 4096

internal data class DeviceHardware(
    val ramTotalGb: Double? = null,
    val ramAvailGb: Double? = null,
    val diskTotalGb: Double? = null,
    val diskFreeGb: Double? = null,
    val chip: String? = null,
    val cpuCores: Int? = null,
) {
    /** 只写采到的字段；一个有效字段都没有时返回 null（调用方整个省略 hardware）。 */
    fun toJson(): JsonObject? = buildJsonObject {
        ramTotalGb?.let { put("ram_total_gb", JsonPrimitive(it)) }
        ramAvailGb?.let { put("ram_avail_gb", JsonPrimitive(it)) }
        diskTotalGb?.let { put("disk_total_gb", JsonPrimitive(it)) }
        diskFreeGb?.let { put("disk_free_gb", JsonPrimitive(it)) }
        chip?.let { put("chip", JsonPrimitive(it)) }
        cpuCores?.let { put("cpu_cores", JsonPrimitive(it)) }
    }.takeIf { it.isNotEmpty() }
}

/** 字节转 GB 并保留 1 位小数；非正数或非有限值返回 null。 */
internal fun roundGb(bytes: Long?): Double? {
    if (bytes == null || bytes <= 0L) return null
    val gb = bytes / GIB
    if (!gb.isFinite() || gb <= 0.0) return null
    return Math.round(gb * 10.0) / 10.0
}

/** 清理芯片字符串：去空白、过滤 "unknown"（不区分大小写），并按契约截到 160 字以内。 */
internal fun cleanChipPart(raw: String?): String? {
    val value = raw?.trim().orEmpty()
    if (value.isEmpty() || value.equals("unknown", ignoreCase = true)) return null
    return value.take(CHIP_MAX)
}

private fun joinChip(manufacturer: String?, name: String?): String? {
    val model = cleanChipPart(name) ?: return cleanChipPart(manufacturer)
    val maker = cleanChipPart(manufacturer)
    if (maker == null || model.contains(maker, ignoreCase = true)) return model
    return "$maker $model".take(CHIP_MAX)
}

private fun chipVendor(value: String?): String? = when (value?.lowercase()) {
    "qcom", "qualcomm", "qualcomm technologies, inc" -> "Qualcomm"
    "mtk", "mediatek" -> "MediaTek"
    "samsung" -> "Samsung"
    else -> null
}

// cpuinfo 的 Hardware 常带厂商前缀，只匹配完整代号，避免把新型号的前几位当成旧型号。
private val chipCode = Regex("[a-z0-9]+")
private val exynosCode = Regex("(?:exynos|universal)([0-9]{3,4})")

private fun chipName(value: String): String? {
    for (token in chipCode.findAll(value.lowercase())) {
        when (val code = token.value) {
            "snapdragon", "dimensity", "helio", "exynos", "tensor", "kirin" -> return value
            "msmnile", "sm8150", "msm8150" -> return "Snapdragon 855"
            "kona", "sm8250" -> return "Snapdragon 865"
            "lahaina", "sm8350" -> return "Snapdragon 888"
            "taro", "sm8450" -> return "Snapdragon 8 Gen 1"
            "sm8475" -> return "Snapdragon 8+ Gen 1"
            "kalama", "sm8550" -> return "Snapdragon 8 Gen 2"
            "pineapple", "sm8650" -> return "Snapdragon 8 Gen 3"
            "sun", "sm8750" -> return "Snapdragon 8 Elite"
            "garnet", "sm7435" -> return "Snapdragon 7s Gen 2"
            "mt6893" -> return "Dimensity 1200"
            "mt6983" -> return "Dimensity 9000"
            "mt6985" -> return "Dimensity 9200"
            "mt6989" -> return "Dimensity 9300"
            "s5e9840" -> return "Exynos 2100"
            "s5e9925" -> return "Exynos 2200"
            else -> exynosCode.matchEntire(code)?.let { return "Exynos ${it.groupValues[1]}" }
        }
    }
    return null
}

internal fun cpuInfoHardware(lines: Sequence<String>): String? = lines
    .filter { it.substringBefore(':').trim().equals("Hardware", ignoreCase = true) }
    .firstNotNullOfOrNull { cleanChipPart(it.substringAfter(':', "")) }

/** 优先用系统给的型号。旧系统的 HARDWARE 常只有厂商名，先找具体芯片再退到厂商。 */
internal fun chooseChip(
    sdkInt: Int,
    socModel: String?,
    socManufacturer: String?,
    hardware: String?,
    board: String?,
    deviceModel: String? = null,
    property: (String) -> String? = { null },
    cpuHardware: () -> String? = { null },
): String? {
    val model = if (sdkInt >= Build.VERSION_CODES.S) cleanChipPart(socModel) else null
    val maker = if (sdkInt >= Build.VERSION_CODES.S) cleanChipPart(socManufacturer) else null
    val manufacturer = chipVendor(maker) ?: maker
    val hints = if (model != null && chipVendor(model) == null) listOf(model) else listOfNotNull(
        property("ro.soc.model"), property("ro.hardware.chipname"), property("ro.board.platform"),
        cpuHardware(), hardware, board, model,
    ).mapNotNull(::cleanChipPart)
    val name = hints.firstNotNullOfOrNull(::chipName)
    // 855 与 855 Plus 共用平台，普通 K20 Pro 不能仅凭 msmnile 推断为 Plus。
    if (deviceModel?.trim().equals("Redmi K20 Pro Premium Edition", ignoreCase = true) &&
        (name == "Snapdragon 855" || name == null && hints.any { chipVendor(it) == "Qualcomm" })
    ) return joinChip(manufacturer, "Snapdragon 855 Plus")
    val fallback = hints.firstOrNull { chipVendor(it) == null } ?: hints.firstNotNullOfOrNull(::chipVendor)
    return joinChip(manufacturer, name ?: fallback)
}

/** 把原始字节与核心数归一成要上报的 hardware（纯函数，缺失项保持 null）。 */
internal fun buildDeviceHardware(
    ramTotalBytes: Long? = null,
    ramAvailBytes: Long? = null,
    diskTotalBytes: Long? = null,
    diskFreeBytes: Long? = null,
    cpuCores: Int? = null,
    chip: String? = null,
): DeviceHardware = DeviceHardware(
    ramTotalGb = roundGb(ramTotalBytes),
    ramAvailGb = roundGb(ramAvailBytes),
    diskTotalGb = roundGb(diskTotalBytes),
    diskFreeGb = roundGb(diskFreeBytes),
    chip = cleanChipPart(chip),
    cpuCores = cpuCores?.takeIf { it in 1..CORES_MAX },
)

internal data class RamBytes(val totalBytes: Long, val availBytes: Long)
internal data class DiskBytes(val totalBytes: Long, val availableBytes: Long)

/** 依赖注入采集器：单测可注入内存 / 磁盘 / 核心数 / 芯片提供器；任一提供器抛异常只丢该项。 */
internal class DeviceHardwareCollector(
    private val ram: () -> RamBytes?,
    private val disk: () -> DiskBytes?,
    private val cpuCores: () -> Int?,
    private val chip: () -> String?,
) {
    fun collect(): DeviceHardware {
        val ramBytes = runCatching(ram).getOrNull()
        val diskBytes = runCatching(disk).getOrNull()
        val cores = runCatching(cpuCores).getOrNull()
        val chipName = runCatching(chip).getOrNull()
        return buildDeviceHardware(
            ramTotalBytes = ramBytes?.totalBytes,
            ramAvailBytes = ramBytes?.availBytes,
            diskTotalBytes = diskBytes?.totalBytes,
            diskFreeBytes = diskBytes?.availableBytes,
            cpuCores = cores,
            chip = chipName,
        )
    }

    companion object {
        fun collect(context: Context): DeviceHardware = system(context).collect()

        fun system(context: Context): DeviceHardwareCollector {
            val appContext = context.applicationContext ?: context
            return DeviceHardwareCollector(
                ram = { readRam(appContext) },
                disk = ::readDisk,
                cpuCores = ::readCpuCores,
                chip = ::readChip,
            )
        }
    }
}

private fun readRam(context: Context): RamBytes? {
    val am = context.getSystemService(Context.ACTIVITY_SERVICE) as? ActivityManager ?: return null
    val info = ActivityManager.MemoryInfo()
    am.getMemoryInfo(info)
    return RamBytes(info.totalMem, info.availMem)
}

private fun readDisk(): DiskBytes? {
    val stat = StatFs(Environment.getDataDirectory().path)
    return DiskBytes(stat.totalBytes, stat.availableBytes)
}

private fun readCpuCores(): Int? = Runtime.getRuntime().availableProcessors()

private fun readChipProperty(key: String): String? = try {
    Class.forName("android.os.SystemProperties").getMethod("get", String::class.java).invoke(null, key) as? String
} catch (e: ReflectiveOperationException) {
    Log.d("DeviceHardware", "System property unavailable: $key", e)
    null
} catch (e: SecurityException) {
    Log.d("DeviceHardware", "System property restricted: $key", e)
    null
}

private fun readCpuHardware(): String? = try {
    File("/proc/cpuinfo").useLines { cpuInfoHardware(it) }
} catch (e: IOException) {
    Log.d("DeviceHardware", "cpuinfo unavailable", e)
    null
} catch (e: SecurityException) {
    Log.d("DeviceHardware", "cpuinfo restricted", e)
    null
}

private fun readChip(): String? = chooseChip(
    sdkInt = Build.VERSION.SDK_INT,
    socModel = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) Build.SOC_MODEL else null,
    socManufacturer = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) Build.SOC_MANUFACTURER else null,
    hardware = Build.HARDWARE,
    board = Build.BOARD,
    deviceModel = Build.MODEL,
    property = ::readChipProperty,
    cpuHardware = ::readCpuHardware,
)
