// 助手面板里的衣橱。所有头像与这里共用同一份当日穿搭。
// 色样由 Gradle 从 web/public/mili/swatch 打包，点击即预览。
// 小窝关闭时也可换装，旧 Core 和断线时显示当前的保存状态。
package dev.yoli.pam.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.stringArrayResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.ui.soul.MILI_OUTFITS
import dev.yoli.pam.ui.soul.MOODS
import dev.yoli.pam.ui.soul.WardrobeState
import dev.yoli.pam.ui.soul.miliImage
import dev.yoli.pam.ui.soul.rememberWardrobe

@Composable
internal fun MiliWardrobe() {
    val wardrobe = rememberWardrobe()
    var open by rememberSaveable { mutableStateOf(false) }
    val outfits = stringArrayResource(R.array.mili_outfits)
    val moods = stringArrayResource(R.array.mili_moods)
    fun label(id: String) = outfits[MILI_OUTFITS.indexOf(id)]
    val summary = when {
        wardrobe.outfit == "01-bare" -> tr(R.string.mili_bare)
        wardrobe.manual -> tr(R.string.mili_wearing_fmt, label(wardrobe.outfit))
        else -> "${moods[MOODS.indexOf(wardrobe.mood)]} · ${label(wardrobe.outfit)}"
    }
    MuseCard(Modifier.padding(top = 16.dp), padding = PaddingValues(0.dp)) {
        BoxWithConstraints(Modifier.fillMaxWidth().clickable(role = Role.Button) { open = !open }) {
            val narrow = maxWidth < 270.dp
            Row(Modifier.fillMaxWidth().padding(12.dp),
                horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
                Swatch(wardrobe.outfit, Modifier.size(44.dp).clip(RoundedCornerShape(13.dp)))
                Column(Modifier.weight(1f)) {
                    Text(tr(R.string.mili_wardrobe), style = MuseType.cardTitle)
                    Text(summary, style = MuseType.caption, color = Muse.textSecondary,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                }
                Row(Modifier.background(Muse.accentSoft, CircleShape).padding(horizontal = 10.dp, vertical = 7.dp),
                    horizontalArrangement = Arrangement.spacedBy(4.dp), verticalAlignment = Alignment.CenterVertically) {
                    val title = tr(if (open) R.string.mili_collapse else R.string.mili_change)
                    if (!narrow) Text(title, style = MuseType.section, color = Muse.accentHover)
                    Icon(FamiliarIcons.expand, if (narrow) title else null, Modifier.size(15.dp).rotate(if (open) 180f else 0f), tint = Muse.accentHover)
                }
            }
        }
        if (open) {
            HorizontalDivider(Modifier.padding(horizontal = 10.dp), color = Muse.divider)
            BoxWithConstraints(Modifier.fillMaxWidth().padding(8.dp)) {
                val columns = when { maxWidth >= 288.dp -> 4; maxWidth >= 216.dp -> 3; else -> 2 }
                Column(Modifier.selectableGroup(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    for (row in MILI_OUTFITS.filterNot { it == "01-bare" }.chunked(columns)) {
                        Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                            for (id in row) Choice(id, label(id), wardrobe, Modifier.weight(1f))
                        }
                    }
                    Choice("01-bare", label("01-bare"), wardrobe, Modifier.fillMaxWidth())
                }
            }
            Note(tr(if (wardrobe.online) R.string.mili_hint_wardrobe else R.string.mili_offline))
        }
        if (wardrobe.localOnly) Note(tr(R.string.mili_local_only))
        if (wardrobe.failed) Note(tr(R.string.mili_failed), error = true)
    }
}

@Composable
private fun Note(text: String, error: Boolean = false) {
    Text(text, style = MuseType.caption, color = if (error) Muse.destructive else Muse.textSecondary,
        textAlign = TextAlign.Center, modifier = Modifier.fillMaxWidth().padding(start = 14.dp, end = 14.dp, bottom = 12.dp)
            .semantics { liveRegion = LiveRegionMode.Polite })
}

@Composable
private fun Swatch(id: String, modifier: Modifier) {
    val image = miliImage("mili/swatch/$id.webp")
    if (image != null) Image(image, null, modifier, contentScale = ContentScale.Crop)
    else Box(modifier.background(Muse.fill))
}

@Composable
private fun Choice(id: String, label: String, wardrobe: WardrobeState, modifier: Modifier) {
    val selected = wardrobe.outfit == id
    val shape = RoundedCornerShape(12.dp)
    val color = if (selected) Muse.text else Muse.textSecondary
    Box(modifier.clip(shape)
        .border(1.5.dp, if (selected) Muse.brand else Color.Transparent, shape)
        .background(if (selected) Muse.accentSoft else Color.Transparent)
        .selectable(selected, enabled = wardrobe.online, role = Role.RadioButton) { wardrobe.wear(id) }
        .heightIn(min = 48.dp).padding(5.dp), contentAlignment = Alignment.Center) {
        if (id == "01-bare") {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                Swatch(id, Modifier.size(26.dp).clip(CircleShape))
                Text(label, style = MuseType.section, color = color)
            }
        } else {
            Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Swatch(id, Modifier.fillMaxWidth().height(38.dp).clip(RoundedCornerShape(8.dp)))
                Text(label, style = MuseType.caption, color = color, textAlign = TextAlign.Center)
            }
        }
        if (selected) {
            Icon(FamiliarIcons.check, null, Modifier.align(Alignment.TopEnd).size(19.dp).background(Muse.primary, CircleShape)
                .border(1.dp, Muse.surface, CircleShape).padding(3.dp), tint = Muse.onAccent)
        }
    }
}
