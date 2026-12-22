package dev.yoli.pam.hands.shell

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/** 配对码在 Familiar 页内输入的状态逻辑（界面只负责画）。 */
object PairInput {
    const val LENGTH = 6

    sealed interface State {
        data object Idle : State
        data object Working : State
        data class Failed(val message: String) : State
        data object Done : State
    }

    private val _state = MutableStateFlow<State>(State.Idle)
    val state: StateFlow<State> = _state

    fun set(s: State) { _state.value = s }

    /** 输入框里的内容：全角数字转半角，丢掉非数字，最多 6 位 */
    fun clean(raw: String): String =
        raw.mapNotNull { c -> when (c) { in '0'..'9' -> c; in '０'..'９' -> '0' + (c - '０'); else -> null } }
            .take(LENGTH).joinToString("")

    /** 填满 6 位、不在配对中、不是刚被拒的那个码时自动提交 */
    fun shouldSubmit(code: String, state: State, lastSubmitted: String?): Boolean =
        code.length == LENGTH && state !is State.Working && state !is State.Done && code != lastSubmitted

    /** 分屏（或小窗）里只给输入，不放整张清单 */
    fun compact(multiWindow: Boolean, paired: Boolean): Boolean = multiWindow && !paired
}
