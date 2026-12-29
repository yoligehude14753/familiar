// 灵感库：主聊天右下悬浮「灵感」胶囊 + 底部弹层（照 Today：页头 × / 标题 / 搜索，分区标题 + 一行一张图标卡片；卡片和详情都有「直接用」「看演示」，详情另放 GIF、说明）。原型见 Figma Familiar 文件「10 一期灵感库 · 原型」页 A-chat-fab / A-sheet。
// MainScaffold 持有弹层开关并提供 InspirationViewModel；列表与详情数据只来自 Core inspiration.list / get。
// 图标与演示 GIF 用平台 ImageDecoder 解码（AnimatedImageDrawable 会动；减少动态效果时停在第一帧），无新增依赖。
package dev.yoli.pam.ui

import android.graphics.ImageDecoder
import android.graphics.drawable.AnimatedImageDrawable
import android.graphics.drawable.Drawable
import android.widget.ImageView
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.ModalBottomSheetProperties
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import dev.yoli.pam.R
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import java.nio.ByteBuffer

/** 打开灵感弹层（null = 列表，id = 直接进详情）；由 MainScaffold 提供 */
val LocalOpenInspiration = staticCompositionLocalOf<(String?) -> Unit> { {} }

/** market_category 原值（Core 目录里是中文）→ 显示文案；筛选按原值比 */
private val inspirationCategories = listOf(
    "生产力" to R.string.insp_cat_productivity, "知识工作" to R.string.insp_cat_knowledge,
    "生活健康" to R.string.insp_cat_life, "多模态" to R.string.insp_cat_multimodal, "娱乐" to R.string.insp_cat_fun,
)
private fun categoryLabel(raw: String) = inspirationCategories.firstOrNull { it.first == raw }?.let { tr(it.second) } ?: raw

/** 搜索 + 分类筛选（纯函数，单测覆盖）：category 空 = 全部；按名称、一句话、分类、标签匹配，不分大小写 */
internal fun filterInspirations(cards: List<InspirationCard>, query: String, category: String): List<InspirationCard> {
    val q = query.trim()
    return cards.filter { c ->
        (category.isEmpty() || c.category == category) &&
            (q.isEmpty() || (listOf(c.name, c.intro, c.category) + c.tags).any { it.contains(q, ignoreCase = true) })
    }
}

// ---------- 主聊天操作行 ----------

/** 主聊天「灵感」入口的唯一开关（同 web InspirationFab.tsx 的 INSPIRATION_FAB）：改成 false 就整个不渲染（灵感不占底栏，关掉后只剩深链、通知和点子详情能进） */
const val INSPIRATION_FAB = true

/** 选用灵感后，先给取消按钮留出独立点击区，过长的名称只在文字槽内省略。 */
@Composable
fun InspirationFab(selected: String?, onOpen: () -> Unit, onClear: () -> Unit, modifier: Modifier = Modifier) {
    val shape = RoundedCornerShape(MuseRadius.pill)
    Row(
        modifier.padding(horizontal = 4.dp).clip(shape).background(Muse.surface).border(1.dp, Muse.divider, shape).height(48.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(
            Modifier.weight(1f, fill = false).fillMaxHeight().clickable(role = Role.Button, onClick = onOpen)
                .padding(start = 14.dp, end = if (selected != null) 0.dp else 16.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Icon(FamiliarIcons.inspiration, null, tint = Muse.textSecondary, modifier = Modifier.size(20.dp))
            Text(
                if (selected != null) tr(R.string.insp_fab_selected_fmt, selected) else tr(R.string.insp_fab),
                style = MuseType.list, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.widthIn(max = 200.dp),
            )
        }
        if (selected != null) Box(
            Modifier.size(48.dp).clickable(role = Role.Button, onClick = onClear), contentAlignment = Alignment.Center,
        ) { Icon(FamiliarIcons.close, tr(R.string.insp_fab_clear), tint = Muse.textSecondary, modifier = Modifier.size(20.dp)) }
    }
}

// ---------- 弹层 / 整页 ----------

private enum class InspPage { List, Detail, Show }

/** 灵感浏览的两种外壳：Sheet = 主聊天悬浮按钮打开的底部弹层；Page = 覆盖页 Overlay.Inspiration 整页 */
private enum class InspShell { Sheet, Page }

/**
 * 灵感弹层：拖动条、左上 ×、居中标题「灵感」、右上搜索；列表点卡片推入详情（左上返回）。
 * onUse(id, name)：「直接用」（列表卡片和详情同一个）已确保灵感已添加且启用，调用方关弹层、开一个旁聊并带着这条灵感发出第一条。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun InspirationSheet(
    vm: InspirationViewModel,
    initialId: String?,
    onDismiss: () -> Unit,
    onUse: (id: String, name: String) -> Unit,
    onOpenArtifact: (String) -> Unit,
    onOpenSession: (String) -> Unit,
) {
    var page by rememberSaveable { mutableStateOf(InspPage.List) }
    val state = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    val close = { vm.closeDetail(); onDismiss() }
    ModalBottomSheet(
        onDismissRequest = close, sheetState = state, containerColor = shellBg(InspShell.Sheet, page),
        dragHandle = { SheetHandle() },
        properties = ModalBottomSheetProperties(shouldDismissOnBackPress = page == InspPage.List),
    ) {
        InspirationBrowser(vm, InspShell.Sheet, initialId, Modifier.fillMaxWidth().fillMaxHeight(0.92f), onPage = { page = it },
            onClose = close, onUse = onUse, onOpenArtifact = { close(); onOpenArtifact(it) }, onOpenSession = { close(); onOpenSession(it) })
    }
}

/** 灵感库整页（覆盖页 Overlay.Inspiration）：列表标题居左，操作区放返回与搜索，详情左上返回 */
@Composable
fun InspirationScreen(
    vm: InspirationViewModel,
    openId: String?, onOpened: () -> Unit,
    onBack: () -> Unit,
    onUse: (id: String, name: String) -> Unit,
    onOpenArtifact: (String) -> Unit,
    onOpenSession: (String) -> Unit,
    /** 页头右上「显示哪些」：进 设置子页 inspiration-visibility（原在管理页） */
    onManage: (() -> Unit)? = null,
) {
    var page by rememberSaveable { mutableStateOf(InspPage.List) }
    Box(Modifier.fillMaxSize().background(shellBg(InspShell.Page, page)), contentAlignment = Alignment.TopCenter) {
        InspirationBrowser(vm, InspShell.Page, null, Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxSize(), onPage = { page = it },
            open = openId, onOpened = onOpened, onClose = onBack, onUse = onUse, onOpenArtifact = onOpenArtifact, onOpenSession = onOpenSession, onManage = onManage)
    }
}

/** 列表、详情、录屏三页切换；页面和打开的灵感 id 可保存（切 tab / 转屏回来还在原处） */
@Composable
private fun InspirationBrowser(
    vm: InspirationViewModel, shell: InspShell, initialId: String?, modifier: Modifier,
    onPage: (InspPage) -> Unit, onClose: () -> Unit, open: String? = null, onOpened: () -> Unit = {},
    onUse: (id: String, name: String) -> Unit, onOpenArtifact: (String) -> Unit, onOpenSession: (String) -> Unit,
    onManage: (() -> Unit)? = null,
) {
    var page by rememberSaveable { mutableStateOf(if (initialId != null) InspPage.Detail else InspPage.List) }
    var openId by rememberSaveable { mutableStateOf(initialId) }
    var search by rememberSaveable { mutableStateOf("") }
    var searching by rememberSaveable { mutableStateOf(false) }
    var showFromList by rememberSaveable { mutableStateOf(false) } // 录屏页是从列表卡片的「看演示」进的：返回回列表，不落到没看过的详情
    val listState = rememberLazyListState()
    LaunchedEffect(page) { onPage(page) }
    LaunchedEffect(Unit) { vm.reload(); openId?.takeIf { page != InspPage.List }?.let(vm::open) ?: run { page = InspPage.List; vm.closeDetail() } }
    fun toList() { page = InspPage.List; openId = null; vm.closeDetail() }
    // 深链要求直接进某个灵感的详情（整页 tab 已经在时也生效）
    LaunchedEffect(open) { open?.let { openId = it; vm.open(it); page = InspPage.Detail; onOpened() } }
    BackHandler(enabled = page != InspPage.List) { if (page == InspPage.Show && !showFromList) page = InspPage.Detail else toList() }
    val use = { id: String -> vm.useInChat(id) { name -> onUse(id, name) } }
    Column(modifier) {
        Box(Modifier.weight(1f)) {
            when (page) {
                InspPage.List -> Column(Modifier.fillMaxSize()) {
                    val toggleSearch = { searching = !searching; if (!searching) search = "" }
                    val searchIcon = if (searching) FamiliarIcons.close else FamiliarIcons.search
                    val searchLabel = tr(if (searching) R.string.close else R.string.insp_search)
                    if (shell == InspShell.Sheet) SheetHead(tr(R.string.insp_title), FamiliarIcons.close, tr(R.string.close), onClose,
                        trailing = searchIcon, trailingDesc = searchLabel, onTrailing = toggleSearch)
                    else PageHead(tr(R.string.insp_title), searchIcon, searchLabel, toggleSearch, onBack = onClose, onManage = onManage)
                    if (searching) FamiliarSearchField(search, { search = it }, tr(R.string.insp_search),
                        Modifier.padding(horizontal = MuseSpacing.xl, vertical = 8.dp), tr(R.string.insp_search_clear), autoFocus = true)
                    InspirationList(vm, search, { search = it }, listState, outlined = shell == InspShell.Page,
                        onDetail = { id -> openId = id; vm.open(id); page = InspPage.Detail }, onUse = use,
                        onShow = { id -> openId = id; vm.open(id); showFromList = true; page = InspPage.Show })
                }
                InspPage.Detail -> InspirationSheetDetail(vm,
                    onBack = ::toList, onShow = { showFromList = false; page = InspPage.Show }, onUse = use,
                    onOpenArtifact = onOpenArtifact, onOpenSession = onOpenSession)
                InspPage.Show -> {
                    val card = vm.detailCard
                    if (card == null) { page = InspPage.List } else {
                        val detail = vm.detail
                        val data = remember(card, detail) {
                            (detail?.toInspirationDetail(card.id) ?: InspirationDetailData(
                                card.id, card.name, card.intro, card.category, emptyList(), emptyList(), card.prerequisites,
                                emptyList(), emptyList(), card.added, card.enabled, null,
                            )).copy(mediaUrl = card.gifUrl, mediaIllustrative = card.illustrative)
                        }
                        InspirationShow(data, onBack = { if (showFromList) toList() else page = InspPage.Detail })
                    }
                }
            }
        }
        // 弹层盖住了主界面的 Snackbar（整页也照此就地显示，免得 tab 页和弹层两套反馈）：动作结果就地显示几秒
        vm.notice?.let { msg ->
            LaunchedEffect(msg) { delay(4000); vm.clearNotice() }
            Text(msg, style = MuseType.body, color = Muse.bg, modifier = Modifier.fillMaxWidth().then(if (shell == InspShell.Sheet) Modifier.navigationBarsPadding() else Modifier)
                .padding(horizontal = 16.dp, vertical = 8.dp).background(Muse.text, RoundedCornerShape(16.dp))
                .padding(horizontal = 16.dp, vertical = 12.dp).semantics { liveRegion = LiveRegionMode.Polite })
        }
    }
}

/** 与其他子页共用返回入口，搜索和可见性操作留在标题右侧。 */
@Composable
private fun PageHead(title: String, icon: androidx.compose.ui.graphics.vector.ImageVector, desc: String, onClick: () -> Unit, onBack: () -> Unit, onManage: (() -> Unit)? = null) {
    SubHead(title, onBack) {
        Row {
            if (onManage != null) HeadButton(FamiliarIcons.eye, tr(R.string.insp_vis_title), onManage, Modifier)
            HeadButton(icon, desc, onClick, Modifier)
        }
    }
}

/** 弹层列表用浅米色衬白卡片，详情页用页面底色，保留次按钮的区分度。 */
private fun shellBg(shell: InspShell, page: InspPage) = if (shell == InspShell.Sheet && page == InspPage.List) Muse.fill else Muse.bg

/** 拖动条：32×4，上 10 下 6 */
@Composable
private fun SheetHandle() {
    Box(Modifier.padding(top = 10.dp, bottom = 6.dp).size(32.dp, 4.dp).background(Muse.textTertiary.copy(alpha = 0.4f), RoundedCornerShape(2.dp)))
}

/** 弹层页头（照 Today）：左 44 圆形按钮（× 或返回）+ 居中标题 + 可选右侧 44 圆形按钮；按钮底是一层很淡的叠色 */
@Composable
private fun SheetHead(
    title: String, icon: androidx.compose.ui.graphics.vector.ImageVector, desc: String, onClick: () -> Unit,
    trailing: androidx.compose.ui.graphics.vector.ImageVector? = null, trailingDesc: String = "", onTrailing: () -> Unit = {},
) {
    Box(Modifier.fillMaxWidth().padding(horizontal = 12.dp).height(56.dp), contentAlignment = Alignment.Center) {
        HeadButton(icon, desc, onClick, Modifier.align(Alignment.CenterStart))
        Text(title, style = MuseType.groupTitle, maxLines = 1, overflow = TextOverflow.Ellipsis, textAlign = TextAlign.Center,
            modifier = Modifier.padding(horizontal = 60.dp).semantics { heading() })
        if (trailing != null) HeadButton(trailing, trailingDesc, onTrailing, Modifier.align(Alignment.CenterEnd))
    }
}

@Composable
private fun HeadButton(icon: androidx.compose.ui.graphics.vector.ImageVector, desc: String, onClick: () -> Unit, modifier: Modifier) {
    Box(
        modifier.size(48.dp).padding(2.dp).clip(CircleShape)
            .background(Muse.surface)
            .clickable(role = Role.Button, onClick = onClick).semantics { contentDescription = desc },
        contentAlignment = Alignment.Center,
    ) { Icon(icon, null, tint = Muse.text, modifier = Modifier.size(20.dp)) }
}

/** 按 market_category 分区（已知分类按固定顺序，其余按出现顺序排在后面），区内保持原顺序 */
internal fun groupInspirations(cards: List<InspirationCard>, order: List<String>): List<Pair<String, List<InspirationCard>>> {
    val groups = cards.groupBy { it.category }
    val known = order.filter { it in groups }
    return (known + groups.keys.filter { it !in order }).map { it to groups.getValue(it) }
}

/** 列表（照 Today）：可选搜索框 → 分区标题 + 一行一张卡片；卡片放图标、标题、一句话和「直接用」「看演示」，点其余区域进详情。搜索结果是同一批卡片 */
@Composable
private fun InspirationList(
    vm: InspirationViewModel,
    search: String, onSearch: (String) -> Unit,
    listState: LazyListState, outlined: Boolean,
    onDetail: (String) -> Unit, onUse: (String) -> Unit, onShow: (String) -> Unit,
) {
    val cards = vm.cards
    val visible = filterInspirations(cards, search, "")
    val groups = groupInspirations(visible, inspirationCategories.map { it.first })
    LazyColumn(
        Modifier.fillMaxSize(), state = listState,
        contentPadding = PaddingValues(start = MuseSpacing.xl, end = MuseSpacing.xl, top = 4.dp, bottom = 80.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        when {
            vm.loading && cards.isEmpty() -> item(key = "loading") {
                Row(Modifier.fillMaxWidth().padding(vertical = 24.dp).semantics { liveRegion = LiveRegionMode.Polite },
                    horizontalArrangement = Arrangement.Center, verticalAlignment = Alignment.CenterVertically) {
                    CircularProgressIndicator(Modifier.size(20.dp), color = Muse.accent, strokeWidth = 2.dp)
                    Text(tr(R.string.insp_loading), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(start = 12.dp))
                }
            }
            vm.error != null && cards.isEmpty() -> item(key = "error") {
                MuseCard {
                    Text(tr(R.string.insp_load_failed), style = MuseType.cardTitle)
                    Text(vm.error.orEmpty(), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(top = 4.dp, bottom = 12.dp))
                    Pill(tr(R.string.retry), vm::reload, compact = true)
                }
            }
            cards.isEmpty() -> item(key = "empty") {
                Text(tr(R.string.insp_empty), style = MuseType.body, color = Muse.textSecondary,
                    modifier = Modifier.fillMaxWidth().padding(vertical = 32.dp, horizontal = 4.dp))
            }
            visible.isEmpty() -> item(key = "no-match") {
                Column(Modifier.fillMaxWidth().padding(vertical = 24.dp, horizontal = 4.dp)) {
                    Text(tr(R.string.insp_no_match), style = MuseType.body, color = Muse.textSecondary)
                    Pill(tr(R.string.insp_clear_filters), { onSearch("") }, Modifier.padding(top = 12.dp), kind = PillKind.Ghost, compact = true)
                }
            }
        }
        groups.forEach { (raw, items) ->
            item(key = "sec-$raw") {
                Text(if (raw.isBlank()) tr(R.string.insp_title) else categoryLabel(raw), style = MuseType.groupTitle,
                    modifier = Modifier.padding(top = 12.dp).semantics { heading() })
            }
            items(items, key = { "card-${it.id}" }) { card ->
                InspirationRow(card, outlined, starting = vm.busy["adoption:${card.id}"] == true,
                    onOpen = { onDetail(card.id) }, onUse = { onUse(card.id) }, onShow = { onShow(card.id) })
            }
        }
    }
}

/** 照 Today 卡片：圆角 16、内边距 16；左 28 图标，间距 12；右标题（card-title）+ 一句话（body，次要色，最多两行），下面并排「直接用」（主操作）和「看演示」
 *  （有公开录屏才有）。想用不必先进详情：点「直接用」就开旁聊开始，缺的材料或授权由 Familiar 在旁聊里说；点卡片其余区域进详情。不放前置条件和「示意」。
 *  按钮视觉高 36，触控区由 Pill 补到 48；底边距收到 12，按钮下方的留白和上边距看起来一样。
 *  outlined：整页放在 bg 上，白卡加 1dp 分隔线描边才分得开；starting：这张卡的「直接用」正在准备（添加 / 启用），按钮换成「正在打开…」并禁用 */
@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
private fun InspirationRow(card: InspirationCard, outlined: Boolean, starting: Boolean, onOpen: () -> Unit, onUse: () -> Unit, onShow: () -> Unit) {
    val shape = RoundedCornerShape(MuseRadius.r16)
    Row(
        Modifier.fillMaxWidth().clip(shape).background(Muse.surface).then(if (outlined) Modifier.border(1.dp, Muse.divider, shape) else Modifier)
            .clickable(onClickLabel = tr(R.string.insp_open_detail), onClick = onOpen)
            .padding(start = MuseSpacing.lg, end = MuseSpacing.lg, top = MuseSpacing.lg, bottom = 12.dp),
        horizontalArrangement = Arrangement.spacedBy(MuseSpacing.md),
    ) {
        InspirationIcon(card, 28, plain = true)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(MuseSpacing.xs)) {
            Text(card.name, style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
            card.mark?.let { Text(it, style = MuseType.caption, color = Muse.textSecondary) }
            if (card.intro.isNotBlank() && card.intro != card.name) Text(card.intro, style = MuseType.section, color = Muse.textSecondary, maxLines = 2, overflow = TextOverflow.Ellipsis)
            androidx.compose.foundation.layout.FlowRow(horizontalArrangement = Arrangement.spacedBy(MuseSpacing.sm), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Pill(tr(if (starting) R.string.insp_starting else R.string.insp_use_now), onUse, kind = PillKind.Primary, enabled = !starting)
                if (card.canShow) Pill(tr(R.string.insp_show_demo), onShow, kind = PillKind.Ghost)
            }
        }
    }
}

/** 灵感图标：icon → poster → inspiration 线性图标。plain = 列表行里不垫底色（照 Today 的裸 emoji），详情页垫 fill 底 */
@Composable
private fun InspirationIcon(card: InspirationCard, size: Int, plain: Boolean = false) {
    val shape = RoundedCornerShape(if (plain) 6.dp else MuseRadius.r8)
    InspirationImage(
        urls = listOfNotNull(card.iconUrl, card.posterUrl), maxDim = size * 3, crop = true,
        modifier = Modifier.size(size.dp).clip(shape).then(if (plain) Modifier else Modifier.background(Muse.fill)),
    ) {
        Box(Modifier.size(size.dp).then(if (plain) Modifier else Modifier.background(Muse.fill, shape)), contentAlignment = Alignment.Center) {
            Icon(FamiliarIcons.inspiration, null, tint = Muse.textSecondary, modifier = Modifier.size((if (plain) size * 5 / 6 else size / 2).dp))
        }
    }
}

// ---------- 详情 ----------

@Composable
private fun InspirationSheetDetail(
    vm: InspirationViewModel,
    onBack: () -> Unit, onShow: () -> Unit, onUse: (String) -> Unit,
    onOpenArtifact: (String) -> Unit, onOpenSession: (String) -> Unit,
) {
    val card = vm.detailCard
    Column(Modifier.fillMaxSize()) {
        SheetHead(tr(R.string.insp_title), FamiliarIcons.back, tr(R.string.back), onBack) // 名称在正文头部，页头不重复
        if (card == null) {
            val id = vm.detailId
            if (id != null && vm.busy["get:$id"] != true) {
                ErrorState(tr(R.string.insp_load_failed)) { vm.open(id) }
                return
            }
            Row(Modifier.fillMaxWidth().padding(24.dp), horizontalArrangement = Arrangement.Center, verticalAlignment = Alignment.CenterVertically) {
                CircularProgressIndicator(Modifier.size(20.dp), color = Muse.accent, strokeWidth = 2.dp)
                Text(tr(R.string.insp_detail_loading), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(start = 12.dp))
            }
            return
        }
        val adoptionBusy = vm.busy["adoption:${card.id}"] == true
        Column(
            Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(MuseSpacing.lg),
        ) {
            // 头部：图标 + 名称 + 分类（文字居左）
            Row(horizontalArrangement = Arrangement.spacedBy(MuseSpacing.md), verticalAlignment = Alignment.CenterVertically) {
                InspirationIcon(card, 40)
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(card.name, style = MuseType.groupTitle)
                    val sub = listOfNotNull(card.category.takeIf { it.isNotBlank() }?.let { categoryLabel(it) }, card.mark).joinToString(" · ")
                    if (sub.isNotBlank()) Text(sub, style = MuseType.caption, color = Muse.textSecondary)
                }
            }
            // 演示 GIF：点开进录屏页；「示意」只是右下角一个小角标，不压主画面
            card.gifUrl?.let { gif ->
                Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(MuseRadius.r16)).background(Muse.surface)) {
                    InspirationImage(listOf(gif), maxDim = 1080, crop = false, contentDescription = card.name,
                        modifier = Modifier.fillMaxWidth().heightIn(min = 160.dp, max = 360.dp).clickable(onClick = onShow)) {
                        Box(Modifier.fillMaxWidth().height(200.dp), contentAlignment = Alignment.Center) {
                            CircularProgressIndicator(Modifier.size(20.dp), color = Muse.accent, strokeWidth = 2.dp)
                        }
                    }
                    if (card.illustrative) Text(tr(R.string.insp_illustrative), style = MuseType.caption, color = Color.White,
                        modifier = Modifier.align(Alignment.BottomEnd).padding(8.dp)
                            .background(Color(0x66000000), RoundedCornerShape(MuseRadius.pill)).padding(horizontal = 8.dp, vertical = 2.dp))
                }
            }
            if (card.description.isNotBlank()) Text(card.description, style = MuseType.body, color = Muse.textSecondary)
            if (card.delisted) Text(tr(R.string.insp_delisted_note), style = MuseType.caption, color = Muse.textSecondary)
            else if (card.modified) Text(tr(R.string.insp_modified_note), style = MuseType.caption, color = Muse.textSecondary)
            // 主操作：直接用 + 看演示（并排）
            Row(horizontalArrangement = Arrangement.spacedBy(MuseSpacing.sm)) {
                Pill(tr(if (adoptionBusy) R.string.insp_starting else R.string.insp_use_now), { onUse(card.id) }, Modifier.weight(1f), kind = PillKind.Primary, enabled = !adoptionBusy, large = true)
                if (card.canShow) Pill(tr(R.string.insp_show_demo), onShow, Modifier.weight(1f), large = true)
            }
            if (card.canRun) vm.run?.let { run -> InspirationRunCard(run, onRefresh = { vm.refreshRun() }, onCancel = vm::cancel, onRetry = { vm.newAttempt(card.id) },
                onOpenArtifact = onOpenArtifact, onOpenSession = onOpenSession) }
            if (card.prerequisites.isNotEmpty()) Column(verticalArrangement = Arrangement.spacedBy(MuseSpacing.xs)) {
                Text(tr(R.string.insp_needs), style = MuseType.section, modifier = Modifier.semantics { heading() })
                card.prerequisites.forEach { Text(it, style = MuseType.body, color = Muse.textSecondary) }
            }
            if (!card.added) Pill(tr(R.string.insp_add), { vm.add(card.id) }, Modifier.fillMaxWidth(), enabled = !adoptionBusy)
            else Row(
                Modifier.fillMaxWidth().clip(RoundedCornerShape(MuseRadius.pill)).background(Muse.fill).heightIn(min = 48.dp).padding(start = 20.dp, end = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(tr(R.string.insp_added), style = MuseType.body, modifier = Modifier.weight(1f))
                Switch(checked = card.enabled, onCheckedChange = { vm.enable(card.id, it) }, enabled = !adoptionBusy,
                    modifier = Modifier.semantics { contentDescription = tr(R.string.insp_enabled) })
            }
            if (card.added) Pill(tr(R.string.insp_remove), { vm.remove(card.id, card.delisted) }, Modifier.fillMaxWidth(), kind = PillKind.Ghost, enabled = !adoptionBusy)
            // 设置里的「运行演示」开关开着、包带示例材料（canRun），且就绪检查通过才给「运行演示」
            if (card.canRun && vm.demoReady == true) Pill(tr(R.string.insp_run_demo), { vm.prepare(card.id) }, Modifier.fillMaxWidth(), kind = PillKind.Ghost,
                enabled = vm.busy["prepare:${card.id}"] != true)
        }
    }
    if (card != null && card.canRun) vm.preparation?.let { InspirationRunBlocked(vm, it) }
}

/** 运行演示不先确认（点了就开始）；这个框只在前置条件没满足、跑不起来时出现，列出还缺什么（文字取 Core 给的 blockers[].message） */
@Composable
private fun InspirationRunBlocked(vm: InspirationViewModel, preparation: JsonObject) {
    val blockers = preparation.obj("readiness")?.objs("blockers").orEmpty().mapNotNull { it.str("message")?.takeIf(String::isNotBlank) }.distinct()
    AlertDialog(
        onDismissRequest = vm::clearPreparation, title = { Text(tr(R.string.insp_unmet)) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                blockers.ifEmpty { listOf(tr(R.string.insp_cannot_run)) }.forEach { Text(it) }
            }
        },
        confirmButton = { TextButton(onClick = vm::clearPreparation) { Text(tr(R.string.close)) } },
    )
}

/** 运行卡：状态词、缺项、成果和固定操作；验收（demo.verify）不在端上，只走制作灵感包的工具 */
@Composable
private fun InspirationRunCard(run: JsonObject, onRefresh: () -> Unit, onCancel: () -> Unit, onRetry: () -> Unit, onOpenArtifact: (String) -> Unit, onOpenSession: (String) -> Unit) {
    val status = run.str("status") ?: ""
    MuseCard {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(tr(R.string.insp_status_fmt, when (status) { "queued" -> tr(R.string.insp_st_queued); "running" -> tr(R.string.insp_st_running); "needs_user" -> tr(R.string.insp_st_needs_user); "succeeded" -> tr(R.string.insp_st_succeeded); "failed" -> tr(R.string.insp_st_failed); "cancelled" -> tr(R.string.insp_st_cancelled); else -> tr(R.string.insp_status_pending) }), style = MuseType.cardTitle)
            val reasons = run.objs("blockers").mapNotNull { it.str("message")?.takeIf(String::isNotBlank) }.distinct()
            if (status == "failed" && reasons.isEmpty()) Text(tr(R.string.insp_err_generic), style = MuseType.list, color = Muse.destructive)
            reasons.forEach { Text(it, style = MuseType.body) }
            run.objs("outputs").forEach { output ->
                val id = output.str("artifact_id")?.takeIf(String::isNotBlank)
                val label = listOfNotNull(output.str("name"), output.str("title")).firstOrNull { it.isNotBlank() && it != id }
                if (id != null) Pill(label ?: tr(R.string.tab_artifacts), { onOpenArtifact(id) })
                else if (label != null) Text(label, style = MuseType.list)
            }
            if (status in setOf("queued", "running", "needs_user")) {
                Pill(tr(R.string.insp_refresh), onRefresh)
                if (status != "needs_user" && run.str("session_id") != null) Pill(tr(R.string.insp_stop), onCancel)
            }
            if (status == "needs_user") run.str("session_id")?.let { Pill(tr(R.string.insp_view_session), { onOpenSession(it) }) }
            if (status in setOf("failed", "cancelled", "succeeded")) Pill(tr(R.string.insp_new_run), onRetry)
            if (status == "succeeded") run.str("session_id")?.let { Pill(tr(R.string.insp_continue_chat), { onOpenSession(it) }) }
        }
    }
}

// ---------- 图片 ----------

/** 灵感资产字节缓存（图标约 5–95 KB × 33；演示 GIF 最大约 1.8 MB）：同一 URL 弹层重开不再下载；解码各视图各自做（动画状态不共享） */
private val inspirationBytes = object : android.util.LruCache<String, ByteArray>(12 * 1024 * 1024) {
    override fun sizeOf(key: String, value: ByteArray) = value.size
}

private const val ASSET_LIMIT = 4L * 1024 * 1024

/** 下载一个灵感资产：只走 Core 资产 URL，不跟重定向，限 4 MB，只收图片 */
private fun fetchAsset(client: OkHttpClient, url: String): ByteArray? {
    inspirationBytes.get(url)?.let { return it }
    val http = url.toHttpUrlOrNull() ?: return null
    return client.newCall(Request.Builder().url(http).build()).execute().use { r ->
        if (!r.isSuccessful) return null
        val body = r.body ?: return null
        val type = body.contentType()?.type
        if (type != null && type != "image") return null
        if (body.contentLength() > ASSET_LIMIT) return null
        val source = body.source()
        source.request(ASSET_LIMIT + 1)
        if (source.buffer.size > ASSET_LIMIT) return null
        source.readByteArray().also { inspirationBytes.put(url, it) }
    }
}

/**
 * 依次尝试 urls，显示第一张能解码的；GIF / 动画 WebP 自动播放（减少动态效果或页面暂停时停在当前帧），PNG 等静态图照常显示。
 * 都失败或列表为空时显示 fallback。
 */
@Composable
private fun InspirationImage(
    urls: List<String>, maxDim: Int, crop: Boolean, modifier: Modifier,
    contentDescription: String? = null, fallback: @Composable () -> Unit,
) {
    val client = LocalGraph.current.http
    val assetClient = remember(client) { client.newBuilder().followRedirects(false).followSslRedirects(false).build() }
    val drawable by produceState<Drawable?>(null, urls) {
        value = withContext(Dispatchers.IO) {
            for (url in urls) {
                try {
                    val bytes = fetchAsset(assetClient, url) ?: continue
                    return@withContext ImageDecoder.decodeDrawable(ImageDecoder.createSource(ByteBuffer.wrap(bytes))) { decoder, info, _ ->
                        val largest = maxOf(info.size.width, info.size.height)
                        if (largest > maxDim) decoder.setTargetSize(
                            (info.size.width.toLong() * maxDim / largest).toInt().coerceAtLeast(1),
                            (info.size.height.toLong() * maxDim / largest).toInt().coerceAtLeast(1),
                        )
                    }
                } catch (e: CancellationException) { throw e } catch (_: Exception) { continue }
            }
            null
        }
    }
    val image = drawable
    if (image == null) { fallback(); return }
    val reduce = LocalReduceMotion.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    DisposableEffect(image, reduce, lifecycle) {
        val anim = image as? AnimatedImageDrawable
        fun sync() { if (anim == null) return; if (!reduce && lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) anim.start() else anim.stop() }
        val observer = LifecycleEventObserver { _, _ -> sync() }
        lifecycle.addObserver(observer)
        sync()
        onDispose { lifecycle.removeObserver(observer); anim?.stop() }
    }
    AndroidView(
        factory = { ctx -> ImageView(ctx).apply { scaleType = if (crop) ImageView.ScaleType.CENTER_CROP else ImageView.ScaleType.FIT_CENTER; adjustViewBounds = !crop } },
        modifier = modifier,
        onRelease = { it.setImageDrawable(null) },
        update = { it.setImageDrawable(image); it.contentDescription = contentDescription; it.importantForAccessibility = if (contentDescription == null) ImageView.IMPORTANT_FOR_ACCESSIBILITY_NO else ImageView.IMPORTANT_FOR_ACCESSIBILITY_YES },
    )
}
