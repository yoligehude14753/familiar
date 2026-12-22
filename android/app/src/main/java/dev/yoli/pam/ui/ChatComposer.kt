// 输入区（chat-composer）：上方文字按内容增高，底栏左侧是附件、执行权限，右侧是录音和发送操作。
// 引用条（可取消）、斜杠命令菜单（按前缀过滤，点选补全到输入框不发送）、已选附件条（选中即上传，进度 / 失败重传 / 移除）、
// 自动增高输入框（1–6 行）。文字草稿按会话存在 Drafts（内存，切会话保留，和 web 的 sessionStorage 一样 App 重启丢；
// 当前会话另经 rememberSaveable 扛过进程回收），附件草稿在 net/Uploads（同样按会话、内存）。麦克风：voice_input 模块开着、本机或服务器能识别时放（ui/Dictation.kt），否则不放麦克风。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.imeAnimationTarget
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.content.ReceiveContentListener
import androidx.compose.foundation.content.consume
import androidx.compose.foundation.content.contentReceiver
import androidx.compose.foundation.text.input.TextFieldLineLimits
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.foundation.text.input.setTextAndPlaceCursorAtEnd
import androidx.compose.runtime.rememberUpdatedState
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.compose.ui.focus.focusRequester
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.alpha
import androidx.compose.animation.core.animateFloat
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.foundation.Image
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.Uploads
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import dev.yoli.pam.voice.AsrModel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.unit.dp

/** 每个会话的文字草稿（进程内）。发送后清空；切会话不丢。 */
object Drafts {
    private val m = java.util.concurrent.ConcurrentHashMap<String, String>()
    fun get(k: String): String = m[k].orEmpty()
    fun put(k: String, t: String) { if (t.isEmpty()) m.remove(k) else m[k] = t }
}

@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class, androidx.compose.foundation.layout.ExperimentalLayoutApi::class) // contentReceiver（粘贴图片）、imeAnimationTarget
@Composable
fun Composer(
    draftKey: String, turnActive: Boolean, isMain: Boolean, quote: Quote?,
    onClearQuote: () -> Unit, onSend: (String, List<Uploads.Attachment>) -> Unit, onStop: () -> Unit,
    onTyping: (String) -> Unit = {},
    onTypingStop: () -> Unit = {}, // 失焦：发 soul.typing:false（CONTRACT「soul 状态」）
    prefill: String? = null, onPrefillTaken: () -> Unit = {},
    showAttach: Boolean = true, placeholder: String? = null, autoFocus: Boolean = false,
    noSlash: Boolean = false, // 新旁聊草稿页：不弹斜杠菜单（sidechat S-02）
    showMic: Boolean = true, // 快速对话浮层：不放麦克风，空输入时是灰掉的发送钮（default-assistant §3.11）
    hiddenCmds: Set<String> = emptySet(), // 斜杠菜单里不列的命令（浮层不列 /side、/fork）
    mentions: List<GroupMember> = emptyList(), // 群聊：输入 @ 时弹成员菜单（collab §3.7）
    onCancelEdit: (() -> Unit)? = null, // 正在编辑排着的一条（T-019）：发送 = 保存，上方「取消编辑」
    onSaveEdit: ((String, List<Uploads.Attachment>) -> Unit)? = null,
    editSaving: Boolean = false, editUnavailable: Boolean = false,
    compact: Boolean = false, // 由聊天区扣掉键盘后的剩余高度决定
    inlineQuote: Boolean = false, // 横屏键盘占去大半高度时，引用缩入底栏
    showExecutionMode: Boolean = true, // 群聊不提供 Agent 执行权限
    queued: Boolean = false, // 有排着的消息：停止键读屏说下一条会接上
    onSendMode: ((String, List<Uploads.Attachment>, String) -> Unit)? = null, // 回复进行中长按发送键选「排队 / 插入」发这一条（mode）；不给就不出菜单
) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    // TextFieldState 版输入框：contentReceiver（粘贴图片 / 文件、输入法插图）只认这一版（CC-16）
    // 换会话时从 Drafts 取回那个会话的字，和附件草稿一样切回来还在
    val tfs = rememberSaveable(draftKey, saver = TextFieldState.Saver) { TextFieldState(Drafts.get(draftKey)) }
    val text = tfs.text.toString()
    // 程序改的字（预填、补全命令、发送后清空）记在这里，下面的观察者据此不把它当成用户输入
    val progText = remember(draftKey) { arrayOf<String?>(null) }
    fun setText(t: String) { progText[0] = t; tfs.setTextAndPlaceCursorAtEnd(t) }
    // 预填：光标放到末尾并聚焦，不发送；系统分享进来的字只填不聚焦，键盘不弹、发送键不挪位置（SharePrefill）。
    // 离开前输入框是聚焦的，回前台时键盘会被系统恢复弹起，所以分享进来要主动清焦点、收键盘
    val focus = remember { androidx.compose.ui.focus.FocusRequester() }
    val focusManager = androidx.compose.ui.platform.LocalFocusManager.current
    val kb = androidx.compose.ui.platform.LocalSoftwareKeyboardController.current
    LaunchedEffect(draftKey, prefill) {
        if (prefill != null) {
            val shared = SharePrefill.take(prefill)
            setText(prefill); onPrefillTaken()
            if (shared) { focusManager.clearFocus(); kb?.hide() } else runCatching { focus.requestFocus() }
        }
    }
    // 字变了（编辑已提交之后）：存草稿；只有用户输入才算「正在输入」，预填、补全、发送后清空、换会话取回的草稿不算
    val typingCb by rememberUpdatedState(onTyping)
    LaunchedEffect(draftKey) {
        var first = true
        androidx.compose.runtime.snapshotFlow { tfs.text.toString() }.collect { t ->
            Drafts.put(draftKey, t)
            val mine = progText[0] == t
            progText[0] = null
            if (first) { first = false; return@collect }
            if (!mine) typingCb(t)
        }
    }
    // 点输入框到键盘弹好的耗时记进落盘日志（ImeTimer）；只在协程里读键盘高度，不让输入框跟着键盘动画每帧重组
    val ime = WindowInsets.ime
    val imeTarget = WindowInsets.imeAnimationTarget
    val density = androidx.compose.ui.platform.LocalDensity.current
    val imeTimer = remember { ImeTimer { dev.yoli.pam.diag.AppLog.i("Ime", it) } }
    LaunchedEffect(ime, imeTarget, density) {
        androidx.compose.runtime.snapshotFlow { ime.getBottom(density) to imeTarget.getBottom(density) }
            .collect { (b, t) -> imeTimer.inset(android.os.SystemClock.uptimeMillis(), b, t) }
    }
    // 离开前台就放掉焦点：回前台（点通知、深链、从桌面回来）时系统不会把键盘恢复弹起；用户点输入框才弹
    val lifecycleOwner = androidx.compose.ui.platform.LocalLifecycleOwner.current
    androidx.compose.runtime.DisposableEffect(lifecycleOwner, autoFocus) {
        val obs = androidx.lifecycle.LifecycleEventObserver { _, e ->
            if (e == androidx.lifecycle.Lifecycle.Event.ON_STOP && ComposerFocus.releaseOnStop(autoFocus)) { focusManager.clearFocus(); kb?.hide() }
        }
        lifecycleOwner.lifecycle.addObserver(obs)
        onDispose { lifecycleOwner.lifecycle.removeObserver(obs) }
    }
    // 点「回复」/ 新旁聊草稿页：输入框获得焦点并弹键盘（RU-Q1、sidechat S-02）
    if (autoFocus) LaunchedEffect(draftKey) { runCatching { focus.requestFocus() }; kb?.show() }
    LaunchedEffect(quote?.messageId) { if (quote != null) { runCatching { focus.requestFocus() }; kb?.show() } }
    val conn by g.client.state.collectAsState()
    val online = conn is ConnState.Connected
    val drafts = Uploads.drafts.collectAsState().value[draftKey].orEmpty()
    val slash = if (noSlash) emptyList() else ChatLogic.slashMatches(text).filterNot { it.first in hiddenCmds }
    val cmd = ChatLogic.isCommand(text)
    val cursor = tfs.selection.end
    val mq = if (mentions.isEmpty()) null else BotsLogic.mentionQuery(text, cursor)
    val mentionHits = mq?.let { BotsLogic.mentionMatches(mentions, it.second) }.orEmpty()
    // 有没传上去的附件也不能发：先重试或移除（同 web），不静默丢掉
    val canSend = Uploads.canSend(online, text, drafts.map { it.status })
    // 语音输入：只有 Core 明确登记了 voice_input 且开着才接识别（不用 isOn 的「不认识当开着」，模块默认关）
    val voiceOn = showMic && LocalModules.current.isOn(dev.yoli.pam.voice.VoiceInput.MODULE)
    val dict = rememberDictation(draftKey, { tfs.text.toString() }, ::setText, active = voiceOn)
    // 显示规则（docs/design/voice-input.md）：模块开着，且这台设备有本机引擎（自带模型已下好 / 能下）或连着的 Core 能做服务器识别
    // （hello_ok.voice.server，按识别方式设置）才放麦克风；否则空输入是灰掉的发送键。
    val localMic = voiceOn && dict.available
    LaunchedEffect(dict.tip) { if (dict.tip != null) { delay(2500); dict.tip = null } }
    LaunchedEffect(localMic) { if (!localMic) dict.cancel() }
    // 点发送时一律读当下的值（输入框、连接、附件），不用上一次组合时记下的 text / canSend
    val turnNow by rememberUpdatedState(turnActive)
    val keyNow by rememberUpdatedState(draftKey)
    val sendScope = androidx.compose.runtime.rememberCoroutineScope()
    var waitingOnline by remember(draftKey) { mutableStateOf(false) }
    fun send(mode: String? = null) {
        if (onSaveEdit != null && (editSaving || editUnavailable)) return
        val now = tfs.text.toString()
        val statuses = Uploads.drafts.value[draftKey].orEmpty().map { it.status }
        when (SendGate.verdict(g.client.state.value is ConnState.Connected, turnNow, now, statuses)) {
            SendGate.Verdict.Empty -> return // 回复中照发：进排队列表（T-019）
            SendGate.Verdict.Uploading -> { snack.show(tr(R.string.cc_send_wait_upload)); return }
            SendGate.Verdict.UploadFailed -> { snack.show(tr(R.string.cc_send_upload_failed)); return }
            SendGate.Verdict.Offline -> {
                if (onSaveEdit != null) { snack.show(tr(R.string.cc_send_offline_kept)); return }
                // 分享把 App 拉回前台时多半正在重连：提示一句，连上就接着发；15 秒还没连上再说没发出去，字留在框里
                snack.show(tr(R.string.cc_send_when_online))
                if (waitingOnline) return
                waitingOnline = true
                val k = draftKey
                sendScope.launch {
                    val ok = withTimeoutOrNull(15_000) { g.client.state.first { it is ConnState.Connected } } != null
                    waitingOnline = false
                    if (!ok) { if (keyNow == k) snack.show(tr(R.string.cc_send_offline_kept)); return@launch }
                    if (SendGate.resumeAfterOnline(k, keyNow, tfs.text.toString(), Uploads.drafts.value[k].orEmpty().map { it.status })) send(mode)
                }
                return
            }
            SendGate.Verdict.Send -> Unit
        }
        dict.cancel()
        if (onSaveEdit != null) {
            // 保存只读取附件，成功回执由编辑页清草稿；失败不清空、不转普通发送。
            onSaveEdit(now.trim(), Uploads.drafts.value[draftKey].orEmpty().mapNotNull { it.att })
            return
        }
        val isCmd = ChatLogic.isCommand(now)
        if (noSlash && isCmd && ChatLogic.sideAsk(now) == null) { snack.show(tr(R.string.sc_draft_cmd)); return } // 草稿页硬打命令：不发，留着字
        // /side 带问题：附件跟着进新旁聊（同 web）；其他命令不带附件，附件留在草稿
        val sent = now.trim(); val sentAtts = if (ChatLogic.sendsAttachments(now)) Uploads.take(draftKey) else emptyList()
        if (mode != null && onSendMode != null) onSendMode(sent, sentAtts, mode) else onSend(sent, sentAtts)
        setText("")
    }
    val add = { uris: List<android.net.Uri> -> if (uris.isNotEmpty()) Uploads.add(g, draftKey, uris) { snack.show(it) } }
    // 粘贴 / 输入法插入：带 content:// 的项进附件条，纯文字照常进输入框；同一项里既有文件又有文字时两样都要
    // （文字插在光标处，和 web 一致）；附件关掉时（快速对话浮层）不收。复制、查名称都在后台，回调里不碰 provider
    val paste = remember(draftKey, showAttach) {
        ReceiveContentListener { tc ->
            if (!showAttach) return@ReceiveContentListener tc
            val uris = mutableListOf<android.net.Uri>()
            val texts = mutableListOf<String>()
            val long = mutableListOf<String>()
            val rest = tc.consume { item ->
                // 超长纯文字（> LongText.ATTACH_FROM 字）不进输入框，转成 txt 附件（ui/LongText.kt）
                val u = item.uri?.takeIf { it.scheme == "content" } ?: run {
                    val t = item.text?.toString()
                    if (!LongText.shouldAttach(t)) return@consume false
                    long += t!!
                    return@consume true
                }
                uris += u
                item.text?.toString()?.takeIf { it.isNotBlank() }?.let { texts += it }
                true
            }
            if (texts.isNotEmpty()) tfs.edit { replace(selection.min, selection.max, texts.joinToString("\n")) }
            if (uris.isNotEmpty()) Uploads.addPasted(g, draftKey, uris, keep = tc) { snack.show(it) }
            long.forEachIndexed { i, t -> Uploads.addText(g, draftKey, LongText.fileName("pasted", System.currentTimeMillis() + i), t) { snack.show(it) } }
            if (long.isNotEmpty()) snack.show(tr(R.string.cc_long_text_attached))
            rest
        }
    }

    var focused by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth().padding(start = ChatGutter, end = ChatGutter, top = if (compact) 4.dp else 8.dp, bottom = if (compact) 6.dp else 12.dp)) {
        // 键盘占位后优先保留编辑区，过长的命令列表、引用和提示可独立滚动。
        Column(Modifier.weight(1f, fill = false).heightIn(max = if (compact) 48.dp else 180.dp).verticalScroll(rememberScrollState())) {
        if (!inlineQuote && quote != null) QuotePreview(quote, onClearQuote, compact)
        if (slash.isNotEmpty()) {
            SlashMenu(slash) { c -> setText("$c "); runCatching { focus.requestFocus() } }
        }
        if (mentionHits.isNotEmpty()) {
            MentionMenu(mentionHits) { m ->
                mq?.let { (at, _) ->
                    val t = BotsLogic.applyMention(text, at, cursor, m.name)
                    progText[0] = t
                    tfs.edit { replace(0, length, t); selection = androidx.compose.ui.text.TextRange(BotsLogic.mentionCursor(at, m.name)) } // 光标停在插入的「@名字 」后面
                }
                runCatching { focus.requestFocus() }
            }
        }
        if (localMic && dict.viaServer && dict.phase != DictPhase.Idle) {
            Text(tr(R.string.cc_mic_server_tag), style = MuseType.caption, modifier = Modifier.padding(start = 12.dp, bottom = 4.dp)
                .semantics { contentDescription = tr(R.string.cc_mic_server_desc) })
        }
        val modelLine = localMic && dict.offer
        val micLine = if (voiceOn && !modelLine) dict.tip else null
        // Core 的识别模型还没下好、这一次点击在等它：启动中显示它的进度（样式同下面的模型下载行，没有按钮）
        val coreLine = voiceOn && dict.phase == DictPhase.Starting && dict.coreModel != null
        AnimatedVisibility(micLine != null) {
            Text(micLine ?: "", style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.fillMaxWidth().padding(start = 12.dp, bottom = 6.dp))
        }
        AnimatedVisibility(modelLine) { ModelLine(dict) }
        AnimatedVisibility(coreLine) {
            val cm = dict.coreModel
            Text(tr(R.string.cc_model_progress, AsrModel.mb(cm?.have ?: 0), AsrModel.mb(cm?.size ?: 0)), style = MuseType.caption.copy(color = Muse.textSecondary),
                modifier = Modifier.fillMaxWidth().padding(start = 12.dp, bottom = 6.dp))
        }
        // 像是密码 / 验证码：只提醒，不拦发送（ui/CredentialHint.kt，与 Core、web 同判法）
        val credTip = remember(text, cmd) { !cmd && CredentialHint.looksLike(text) }
        AnimatedVisibility(credTip) {
            Text(tr(if (g.client.credentialMasking == false) R.string.cc_credential_hint_off else R.string.cc_credential_hint), style = MuseType.caption.copy(color = Muse.textSecondary),
                modifier = Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, bottom = 6.dp).semantics { liveRegion = LiveRegionMode.Polite })
        }
        if (drafts.any { it.kind == "image" }) VisionTip()
        if (onCancelEdit != null) Row(Modifier.fillMaxWidth().padding(start = 12.dp, end = 4.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(tr(if (editUnavailable) R.string.q_edit_gone else R.string.q_edit_hint), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.weight(1f).semantics { liveRegion = LiveRegionMode.Polite })
            Text(tr(R.string.q_cancel_edit), style = MuseType.caption.copy(color = Muse.text),
                modifier = Modifier.clip(RoundedCornerShape(999.dp)).background(Muse.fill).clickable(enabled = !editSaving, onClick = onCancelEdit).padding(horizontal = 12.dp, vertical = 6.dp))
        }
        if (drafts.isNotEmpty()) AttachStrip(draftKey, drafts)
        }
        val shape = RoundedCornerShape(20.dp)
        val ring = Muse.brand.copy(alpha = .07f)
        // 先给底栏留足操作空间，单行输入不占满剩余高度。键盘进出时保持输入连接。
        Column(
            modifier = Modifier.fillMaxWidth()
                .drawBehind {
                    if (focused) {
                        val r = 3.dp.toPx()
                        drawRoundRect(ring, Offset(-r, -r), Size(size.width + 2 * r, size.height + 2 * r), CornerRadius(23.dp.toPx()))
                    }
                }
                .shadow(4.dp, shape, ambientColor = Muse.composerShadow, spotColor = Muse.composerShadow)
                .background(Muse.surface, shape).border(1.dp, if (focused) Muse.brand else Muse.divider, shape)
                .padding(horizontal = if (compact) 4.dp else 6.dp, vertical = 4.dp),
        ) {
            Box(Modifier.fillMaxWidth().weight(1f, fill = false).padding(horizontal = 8.dp, vertical = if (compact) 2.dp else 4.dp)) {
                val hint = if (localMic && dict.phase == DictPhase.Listening) tr(R.string.cc_mic_listening) else placeholder
                if (text.isEmpty() && hint != null) Text(hint, style = MuseType.body, color = Muse.textTertiary, maxLines = 1, overflow = TextOverflow.Ellipsis)
                BasicTextField(
                    tfs,
                    textStyle = MuseType.body.copy(color = Muse.text),
                    cursorBrush = SolidColor(Muse.accent),
                    lineLimits = TextFieldLineLimits.MultiLine(1, if (compact) 2 else 6),
                    modifier = Modifier.fillMaxWidth().contentReceiver(paste).focusRequester(focus).onFocusChanged {
                        focused = it.isFocused
                        if (it.isFocused) imeTimer.focused(android.os.SystemClock.uptimeMillis(), ime.getBottom(density))
                        else { imeTimer.unfocused(); onTypingStop() }
                    }.semantics { contentDescription = tr(R.string.msg_input) },
                )
            }
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                if (showAttach) AttachButton(add)
                Row(Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically) {
                    if (showExecutionMode) key(draftKey) { ExecutionModeButton(Modifier.weight(1f, fill = false)) }
                    if (inlineQuote && quote != null) Box(Modifier.width(112.dp)) {
                        QuotePreview(quote, onClearQuote, compact = true, inlinePreview = true)
                    }
                }
                // 麦克风、发送、停止各是一个键（T-390）：回复中也能说，说的字进框不自动发，按发送才进排队列表（T-019）
                ChatLogic.composerKeys(localMic, turnActive).forEachIndexed { i, k ->
                    Box(Modifier.padding(start = if (i == 0) 0.dp else 4.dp)) {
                        when (k) {
                            ChatLogic.ComposerKey.Mic -> MicKey(
                                phase = dict.phase, onMic = { dict.tap() },
                                micOff = when {
                                    dict.needsModel -> tr(R.string.cc_mic_need_model)
                                    dict.blocked -> tr(R.string.cc_mic_unavailable)
                                    !dict.permitted -> tr(R.string.cc_mic_need_perm)
                                    else -> null
                                },
                            )
                            ChatLogic.ComposerKey.Send -> {
                                val icon = if (onCancelEdit != null) FamiliarIcons.check else FamiliarIcons.send
                                val busySend by ReplyPrefs.busySend.collectAsStateWithLifecycle()
                                val modeMenu = onSendMode != null && onCancelEdit == null && turnActive && !cmd // 回复中长按发送键：选这一条怎么发
                                val desc = if (onCancelEdit != null) tr(R.string.q_save) else if (turnActive && !cmd) tr(R.string.q_send_mode_fmt, tr(SteerLogic.modeLabel(busySend))) else tr(R.string.send)
                                var modes by remember(draftKey, modeMenu) { mutableStateOf(false) }
                                // 灰着也能点：send() 说明为什么没发（没连上会等连上自动发、附件没传完），不静默吞掉（R-A17）
                                Box {
                                    if (onSaveEdit != null && (editSaving || editUnavailable)) RoundIcon(icon, desc, Muse.textTertiary.copy(alpha = 0.5f), false, {})
                                    else if (canSend) RoundIcon(icon, desc, Muse.primary, true, { send() }, onLongClick = if (modeMenu) ({ modes = true }) else null)
                                    else RoundIcon(icon, if (online) desc else tr(R.string.cc_offline), Muse.primary.copy(alpha = 0.45f), text.isNotBlank() || drafts.isNotEmpty(), { send() })
                                    DropdownMenu(modes, { modes = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
                                        listOf(SteerLogic.QUEUE, SteerLogic.STEER).forEach { m ->
                                            DropdownMenuItem(text = { Text(tr(SteerLogic.modeLabel(m)), style = MuseType.body) }, onClick = { modes = false; send(m) })
                                        }
                                    }
                                }
                            }
                            ChatLogic.ComposerKey.Stop ->
                                RoundIcon(FamiliarIcons.stopFilled, if (queued) tr(R.string.q_stop_next) else tr(R.string.stop_reply), Muse.text, true, onStop, tint = Muse.bg)
                        }
                    }
                }
            }
        }
    }
}

/** 自带识别模型还没下好时，点了灰麦克风在输入栏上方那一行：大小 + 下载 / 暂停 / 重试；下好后说一句「已就绪」约 2.5 秒后收起。 */
@Composable
private fun ModelLine(d: Dictation) {
    val st = d.model
    if (st is AsrModel.State.Ready) LaunchedEffect(st) { delay(2500); d.offer = false }
    val (msg, act, onAct) = when (st) {
        is AsrModel.State.Available ->
            if (st.have > 0) Triple(tr(R.string.cc_model_resume, AsrModel.mb(st.manifest.size - st.have)), tr(R.string.cc_model_continue), d::download)
            else Triple(tr(R.string.cc_model_offer, AsrModel.mb(st.manifest.size)), tr(R.string.cc_model_download), d::download)
        is AsrModel.State.Downloading -> Triple(tr(R.string.cc_model_progress, AsrModel.mb(st.have), AsrModel.mb(st.manifest.size)), tr(R.string.cc_model_pause), d::pause)
        is AsrModel.State.Failed -> Triple(tr(when (st.why) {
            AsrModel.Outcome.Hash -> R.string.cc_model_fail_hash
            AsrModel.Outcome.Space -> R.string.cc_model_fail_space
            else -> R.string.cc_model_fail_net
        }), tr(R.string.cc_model_retry), d::download)
        is AsrModel.State.Ready -> Triple(tr(R.string.cc_model_ready), null, {})
        else -> return
    }
    Row(Modifier.fillMaxWidth().padding(start = 12.dp, end = 4.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(msg, style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.weight(1f))
        if (act != null) Text(act, style = MuseType.caption.copy(color = Muse.accent),
            modifier = Modifier.clip(RoundedCornerShape(8.dp)).clickable(onClick = onAct).padding(horizontal = 8.dp, vertical = 4.dp))
    }
}

/** 麦克风键：启动中（引擎还没起来，样式同识别中，再点 = 取消）、听着（再点停）、识别中（不可点）、空闲。
 *  [micOff] 有本机引擎但缺录音权限，或自带模型还没下：麦克风灰掉、读屏读这句，仍可点（申请权限、出原因或出下载行）。 */
@Composable
private fun MicKey(phase: DictPhase, onMic: () -> Unit, micOff: String?) {
    val inS = motion<Float>(140)
    val outS = motion<Float>(100)
    val mode = when (phase) { DictPhase.Listening -> 3; DictPhase.Finishing -> 4; DictPhase.Starting -> 5; else -> 0 }
    Box {
        AnimatedContent(mode, transitionSpec = { fadeIn(inS) togetherWith fadeOut(outS) }, label = "mic") { m ->
            when (m) {
                // 和 web .composer-mic.on 一致：浅 accent 圆底 + accent 麦克风，图标透明度 1 ↔ 0.45 来回（1.2 秒）；减少动态时不动
                3 -> {
                    val still = LocalReduceMotion.current
                    val a = if (still) 1f else androidx.compose.animation.core.rememberInfiniteTransition(label = "mic").animateFloat(1f, 0.45f,
                        androidx.compose.animation.core.infiniteRepeatable<Float>(androidx.compose.animation.core.tween<Float>(1200), androidx.compose.animation.core.RepeatMode.Reverse), label = "mic").value
                    RoundIcon(FamiliarIcons.mic, tr(R.string.cc_mic_stop), Muse.accentSoft, true, onMic, tint = Muse.accent.copy(alpha = a))
                }
                // 识别中：同一个底，图标半透明不闪，不可点
                4 -> RoundIcon(FamiliarIcons.mic, tr(R.string.cc_mic_finishing), Muse.accentSoft, false, {}, tint = Muse.accent.copy(alpha = 0.45f))
                // 启动中：和识别中同一个样子，但可点（再点取消）
                5 -> RoundIcon(FamiliarIcons.mic, tr(R.string.cc_mic_finishing), Muse.accentSoft, true, onMic, tint = Muse.accent.copy(alpha = 0.45f))
                // 缺录音权限：整键 0.45 透明（同 web .composer-mic.off），仍可点
                else -> if (micOff != null) Box(Modifier.alpha(0.45f)) { RoundIcon(FamiliarIcons.mic, micOff, Color.Transparent, true, onMic, tint = Muse.text) }
                    else RoundIcon(FamiliarIcons.mic, tr(R.string.cc_mic), Color.Transparent, true, onMic, tint = Muse.text)
            }
        }
    }
}

@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
private fun RoundIcon(icon: ImageVector, desc: String, bg: Color, enabled: Boolean, onClick: () -> Unit, tint: Color = Muse.onAccent, onLongClick: (() -> Unit)? = null) {
    Box(
        Modifier.size(44.dp).clip(CircleShape).background(bg)
            .let { if (onLongClick != null) it.combinedClickable(enabled, onClickLabel = desc, onLongClickLabel = tr(R.string.q_send_mode_menu), onLongClick = onLongClick, onClick = onClick) else it.clickable(enabled, onClickLabel = desc, onClick = onClick) }
            .semantics { contentDescription = desc },
        contentAlignment = Alignment.Center,
    ) { Icon(icon, null, tint = tint, modifier = Modifier.size(20.dp)) }
}

@Composable
private fun SlashMenu(items: List<Pair<String, String>>, onPick: (String) -> Unit) {
    Column(
        Modifier.fillMaxWidth().padding(bottom = 6.dp).clip(RoundedCornerShape(18.dp)).background(Muse.elevated)
            .semantics { contentDescription = tr(R.string.cmd_menu_fmt, items.size) }.padding(vertical = 4.dp),
    ) {
        items.forEach { (cmd, desc) ->
            Row(
                Modifier.fillMaxWidth().heightIn(min = 44.dp).clickable(onClickLabel = tr(R.string.run_cmd_fmt, cmd)) { onPick(cmd) }.padding(horizontal = 16.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(cmd, style = MuseType.body.copy(fontFamily = FontFamily.Monospace, color = Muse.accent), modifier = Modifier.width(110.dp))
                Text(desc, style = MuseType.caption.copy(color = Muse.textSecondary))
            }
        }
    }
}

/** 「+」：照片走相册入口（照片选择器 / 图库，不经 DocumentsUI），文件走文档选择器（任意类型）。
 *  两档都走 ui/PickResilience 的分级兜底：任一档没响应就自动换另一档，都不通弹「系统文件选择器没响应」（重试 / 换入口）；
 *  菜单底部一行小字写着上次走的路，不再出现「点了没反应」。 */
@Composable
private fun AttachButton(onPicked: (List<android.net.Uri>) -> Unit) {
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    var open by remember { mutableStateOf(false) }
    val notice: (PickNotice) -> Unit = { n -> n.show(snack) }
    val photos = rememberPicker(imageOnly = true, multiple = true, mime = arrayOf("image/*"), onPicked = onPicked, onNotice = notice)
    val files = rememberPicker(imageOnly = false, multiple = true, mime = arrayOf("*/*"), onPicked = onPicked, onNotice = notice)
    val desc = tr(R.string.cc_attach)
    Box {
        Box(
            Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = desc) { open = true }.semantics { contentDescription = desc },
            contentAlignment = Alignment.Center,
        ) { Icon(FamiliarIcons.plus, null, tint = Muse.text) }
        DropdownMenu(open, { open = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
            AttachItem(tr(R.string.cc_photos), FamiliarIcons.image) { open = false; photos.launch() }
            AttachItem(tr(R.string.cc_files), FamiliarIcons.file) { open = false; files.launch() }
            PickRoute.hint(ctx)?.let { Text(it, style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp)) }
        }
    }
}

@Composable
private fun AttachItem(text: String, icon: ImageVector, onClick: () -> Unit) {
    DropdownMenuItem(text = { Text(text, style = MuseType.body) }, onClick = onClick,
        leadingIcon = { Icon(icon, null, Modifier.size(18.dp), tint = Muse.textSecondary) })
}

/** models.vision：先用的模型看不了图（sees=false，null 是来源没说、照常送图），也没有别的来源能转述时，图不会送出去 */
internal fun visionBlocked(v: kotlinx.serialization.json.JsonObject?): Boolean =
    v != null && v.bool("sees") == false && v.str("describer").isNullOrEmpty()

/** 选了图、现在用的模型看不了图又没有别的来源能转述：发之前说一句只送文字（旧 Core 没有 models.vision 时不提示） */
@Composable
private fun VisionTip() {
    val g = LocalGraph.current
    val l = rememberLoader { g.client.request("models.vision") }
    ReloadOn(l, "models.updated")
    if (visionBlocked(l.data)) Text(tr(R.string.cc_vision_text_only), style = MuseType.caption.copy(color = Muse.textSecondary),
        modifier = Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, bottom = 6.dp).semantics { liveRegion = LiveRegionMode.Polite })
}

/** 已选附件条（§2.3）：图片 56dp 缩略图 / 文件色块 + 名称 + 大小；上传中进度环，失败红边点一下重传，× 移除 */
@Composable
private fun AttachStrip(k: String, drafts: List<Uploads.Draft>) {
    val g = LocalGraph.current
    Row(
        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(start = 4.dp, end = 4.dp, top = 8.dp, bottom = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        drafts.forEach { d ->
            val err = d.status == Uploads.Status.Error
            val label = when (d.status) {
                Uploads.Status.Error -> d.err ?: tr(R.string.cc_upload_failed)
                Uploads.Status.Waiting -> tr(R.string.cc_waiting)
                Uploads.Status.Uploading -> tr(R.string.cc_uploading)
                Uploads.Status.Preparing -> tr(R.string.cc_preparing)
                else -> null
            }
            Box(Modifier.padding(top = 6.dp, end = 6.dp)) {
                val shape = RoundedCornerShape(12.dp)
                Box(
                    Modifier.height(56.dp).let { if (d.kind == "image") it.width(56.dp) else it.widthIn(max = 220.dp) }.clip(shape).background(Muse.fill)
                        .let { if (err) it.border(1.5.dp, Muse.destructive, shape) else it }
                        .clickable(enabled = err, onClickLabel = tr(R.string.cc_retry_upload, d.name)) { Uploads.retry(g, k, d.id) }
                        .semantics { contentDescription = if (label != null) tr(R.string.cc_item_status, d.name, label) else d.name },
                    contentAlignment = Alignment.Center,
                ) {
                    if (d.status == Uploads.Status.Preparing) CircularProgressIndicator(modifier = Modifier.size(20.dp), strokeWidth = 2.dp, color = Muse.textTertiary)
                    else if (d.kind == "image") Thumb(d.uri)
                    else Row(Modifier.padding(horizontal = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                        FileBadge(d.name.substringAfterLast('.', "").lowercase())
                        Column(Modifier.padding(start = 8.dp)) {
                            Text(d.name, style = MuseType.caption.copy(color = Muse.text), maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(label ?: if (d.size > 0) fmtSize(d.size) else "", style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                    }
                    // 上传中（§9.3）：图片加 32% 黑遮罩 + 白色进度环；文件第二行已写「正在上传」，环用 accent
                    if (d.status == Uploads.Status.Uploading) {
                        if (d.kind == "image") Box(Modifier.matchParentSize().background(Color.Black.copy(alpha = 0.32f)))
                        CircularProgressIndicator(progress = { d.progress }, modifier = Modifier.size(24.dp), strokeWidth = 2.5.dp,
                            color = if (d.kind == "image") Color.White else Muse.accent, trackColor = Color.Transparent)
                    }
                }
                val rm = tr(R.string.cc_remove, d.name)
                Box(
                    Modifier.align(Alignment.TopEnd).offset(6.dp, (-6).dp).size(20.dp).clip(CircleShape).background(Muse.text)
                        .clickable(onClickLabel = rm) { Uploads.remove(k, d.id) }.semantics { contentDescription = rm },
                    contentAlignment = Alignment.Center,
                ) { Icon(FamiliarIcons.close, null, Modifier.size(12.dp), tint = Muse.bg) }
            }
        }
    }
}

@Composable
private fun Thumb(uri: android.net.Uri) {
    val ctx = LocalContext.current
    var img by remember(uri) { mutableStateOf<ImageBitmap?>(null) }
    LaunchedEffect(uri) {
        img = withContext(Dispatchers.IO) {
            runCatching {
                android.graphics.ImageDecoder.decodeBitmap(android.graphics.ImageDecoder.createSource(ctx.contentResolver, uri)) { dec, info, _ ->
                    val k = 168f / maxOf(info.size.width, info.size.height)
                    if (k < 1f) dec.setTargetSize((info.size.width * k).toInt().coerceAtLeast(1), (info.size.height * k).toInt().coerceAtLeast(1))
                }.asImageBitmap()
            }.getOrNull()
        }
    }
    img?.let { Image(it, null, Modifier.size(56.dp), contentScale = ContentScale.Crop) }
}

/** 用户气泡里的附件（§2.19）：靠右，在文字气泡上方。图片与助手的图同一套（chat-messages E21，ImageGrid：单张按比例、高不超过 320，
 *  2–4 张两列 +N，骨架、失败重试，全屏看图有关闭 / 保存）；文件同文件卡样式，点了下载并打开。
 *  joinTop / joinBottom：聊天里按组收角（E06），图片块和文件卡各自整块裁成组形状，贴邻文字或上一条的右侧角收小 */
@Composable
fun UserAttachments(list: List<Uploads.Attachment>, joinTop: Boolean = false, joinBottom: Boolean = false, modifier: Modifier = Modifier) { // modifier：挂在附件块本身（长按区域，react-ui）
    val imgs = list.filter { it.kind == "image" }
    val files = list.filter { it.kind != "image" }
    val blocks = (if (imgs.isNotEmpty()) 1 else 0) + files.size
    androidx.compose.foundation.layout.BoxWithConstraints(Modifier.fillMaxWidth().padding(bottom = 4.dp), contentAlignment = Alignment.CenterEnd) {
        val w = maxWidth * BUBBLE_MAX
        Column(Modifier.widthIn(max = w).then(modifier), horizontalAlignment = Alignment.End, verticalArrangement = Arrangement.spacedBy(4.dp)) {
            var i = 0
            fun shape(big: androidx.compose.ui.unit.Dp, round: Boolean = false): androidx.compose.ui.graphics.Shape { val k = i++; return groupShape(true, joinTop && k == 0, joinBottom && k == blocks - 1, big, round) }
            if (imgs.isNotEmpty()) {
                val list2 = remember(imgs) { imgs.map { ChatImage("file:${it.fileId}", withInline(it.url), it.name, it.name, it.width, it.height) } }
                ImageGrid(list2, shape = shape(16.dp, round = true))  // 图片块圆弧，同 web .img-grid；文件卡超椭圆，同 web .pcard.sq
            }
            files.forEach { UserFile(it, shape(16.dp)) }
        }
    }
}

/** 在 url 原有查询串上加 inline=1（url 可能是相对路径，也可能自带 ?access_token= 等参数），不丢原参数 */
internal fun withInline(url: String): String {
    val q = url.substringAfter('?', "")
    if (q.split('&').any { it == "inline=1" || it.startsWith("inline=") }) return url
    return url + (if ('?' in url) "&" else "?") + "inline=1"
}

/** 用户气泡里的文件附件（media-file-packages MF-10，FilePackages.kt AttachmentFile）：同产物的点按规则与预览页、⋯ 保存 / 分享 / 用其他应用打开、卡上进度与失败原因 */
@Composable
private fun UserFile(a: Uploads.Attachment, shape: androidx.compose.ui.graphics.Shape = RoundedCornerShape(16.dp)) = AttachmentFile(a, shape)
