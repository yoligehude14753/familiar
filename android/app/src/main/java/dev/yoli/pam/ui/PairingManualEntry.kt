// 出处：Mika app/src/main/java/com/wangzan101/mika/ui/PhoneSetupScreen.kt 的 ManualCode，
// 和 core/src/main/kotlin/com/wangzan101/mika/core/shell/BuiltinShell.kt 的 PairingCode（Apache-2.0，Copyright 2026 wangzan101，commit c8178d2；见 third_party/mika/）。
// 改动：包名；颜色、按钮换成 Familiar 的 Muse / Pill；文案从 PhoneSetupCopy 换成 Familiar 的 strings_perm_guide.xml（「Mika」改「Familiar」）；
// 去掉 Mika 自己的 keepsKeyboard 修饰（Familiar 没有点空白收键盘的机制）。
// 测试：android/app/src/test/java/dev/yoli/pam/ui/PairingManualEntryTest.kt（照 Mika PhoneSetupFlowTest.pairingCodeNormalization）
package dev.yoli.pam.ui

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.hands.shell.PairInput
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.tr

object PairingCode {
    const val LENGTH = 6

    /** 输入法可能打出的各种横线:半角、全角、连字号、短横、长横。 */
    private const val DASHES = "-－‐‑–—"

    fun normalize(input: String): String? {
        val digits = input.filterNot { it.isWhitespace() || it in DASHES }
            .map { c -> if (c in '０'..'９') '0' + (c - '０') else c }
            .joinToString("")
        return digits.takeIf { it.length == LENGTH && it.all { c -> c in '0'..'9' } }
    }
}

/** 配对码页内输入：填满 6 位自动配对，结果写在输入框下面；通知输入框是备用。端口不问用户，Familiar 自己找。 */
@Composable
fun ManualCode(onSubmit: (String) -> Unit) {
    var code by rememberSaveable { mutableStateOf("") }
    var last by remember { mutableStateOf<String?>(null) }
    val state by PairInput.state.collectAsStateWithLifecycle()
    val enabled = state != PairInput.State.Working && state != PairInput.State.Done
    fun submit(c: String) {
        if (PairInput.state.value == PairInput.State.Working || PairInput.state.value == PairInput.State.Done) return
        last = c
        onSubmit(c)
    }
    fun submitManually() {
        if (!enabled) return
        PairingCode.normalize(code)?.let(::submit) ?: PairInput.set(PairInput.State.Failed(tr(R.string.pair_code_invalid)))
    }
    Text(tr(R.string.pair_manual_hint), Modifier.padding(top = 8.dp), style = MuseType.caption, color = Muse.textTertiary)
    OutlinedTextField(
        code, {
            code = PairInput.clean(it)
            if (PairInput.state.value is PairInput.State.Failed) PairInput.set(PairInput.State.Idle)
            if (PairInput.shouldSubmit(code, state, last)) submit(code)
        },
        Modifier.fillMaxWidth().padding(top = 6.dp).testTag("setup-code"),
        label = { Text(tr(R.string.pair_code_label)) }, singleLine = true,
        enabled = enabled, isError = state is PairInput.State.Failed,
        shape = RoundedCornerShape(12.dp),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword, imeAction = ImeAction.Done),
        keyboardActions = KeyboardActions(onDone = { submitManually() }),
    )
    when (val s = state) {
        PairInput.State.Working -> Text(tr(R.string.pair_notify_working), Modifier.padding(top = 4.dp), style = MuseType.caption, color = Muse.textSecondary)
        is PairInput.State.Failed -> Text(s.message, Modifier.padding(top = 4.dp).testTag("setup-error").semantics { liveRegion = LiveRegionMode.Polite }, style = MuseType.caption, color = Muse.destructive)
        else -> Unit
    }
    Pill(tr(R.string.pair_submit), ::submitManually,
        Modifier.padding(top = 10.dp).testTag("setup-submit"), kind = PillKind.Primary, enabled = enabled)
}
