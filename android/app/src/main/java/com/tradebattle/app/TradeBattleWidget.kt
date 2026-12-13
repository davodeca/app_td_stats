package com.tradebattle.app

import android.appwidget.AppWidgetManager
import android.content.Context
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.glance.GlanceId
import androidx.glance.GlanceModifier
import androidx.glance.LocalSize
import androidx.glance.action.Action
import androidx.glance.action.actionStartActivity
import androidx.glance.action.clickable
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.GlanceAppWidgetReceiver
import androidx.glance.appwidget.SizeMode
import androidx.glance.appwidget.appWidgetBackground
import androidx.glance.appwidget.cornerRadius
import androidx.glance.appwidget.provideContent
import androidx.glance.background
import androidx.glance.layout.Alignment
import androidx.glance.layout.Box
import androidx.glance.layout.Column
import androidx.glance.layout.ColumnScope
import androidx.glance.layout.Row
import androidx.glance.layout.Spacer
import androidx.glance.layout.fillMaxSize
import androidx.glance.layout.fillMaxWidth
import androidx.glance.layout.height
import androidx.glance.layout.padding
import androidx.glance.layout.size
import androidx.glance.layout.width
import androidx.glance.text.FontFamily
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextStyle
import androidx.glance.unit.ColorProvider
import com.google.androidbrowserhelper.trusted.LauncherActivity
import java.text.DateFormat
import java.time.Instant
import java.util.Date

// The site's dark palette (static/app.css): zinc neutrals, emerald gains, muted rose losses.
private val Surface = Color(0xFF131316)
private val Ink = Color(0xFFF4F4F5)
private val Dim = Color(0xFFA1A1AA)
private val Gain = Color(0xFF34D399)
private val Loss = Color(0xFFF47A8E)

private const val STALE_AFTER_MS = 75 * 60 * 1000L // more than two missed refreshes

/** The home-screen widget: this week's returns, who leads, and the time left to Sunday's close. */
class TradeBattleWidget : GlanceAppWidget() {
    override val sizeMode = SizeMode.Exact

    override suspend fun provideGlance(context: Context, id: GlanceId) {
        val saved = WidgetStore.read(context)
        provideContent { Widget(saved) }
    }
}

class TradeBattleWidgetReceiver : GlanceAppWidgetReceiver() {
    override val glanceAppWidget = TradeBattleWidget()

    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        super.onUpdate(context, appWidgetManager, appWidgetIds)
        Refresh.schedule(context)
    }

    override fun onEnabled(context: Context) {
        super.onEnabled(context)
        Refresh.schedule(context)
        Refresh.now(context)
    }

    override fun onDisabled(context: Context) {
        super.onDisabled(context)
        Refresh.cancel(context) // the last widget is gone: no more reads
    }
}

@Composable
private fun Widget(saved: Saved) {
    val board = saved.json?.let(::parseBoard)
    val askForKey = saved.key == null || saved.problem == Problem.KEY
    val tap: Action = if (askForKey) actionStartActivity<WidgetKeyActivity>() else actionStartActivity<LauncherActivity>()
    Column(
        modifier = GlanceModifier.fillMaxSize().appWidgetBackground().background(Surface).cornerRadius(20.dp)
            .padding(horizontal = 16.dp, vertical = 14.dp).clickable(tap),
    ) {
        when {
            saved.key == null -> Message("TradeBattle", "Tap to add your widget key")
            saved.problem == Problem.KEY -> Message("Widget key not accepted", "Tap to paste a new one")
            board == null && saved.problem == Problem.NETWORK -> Message("TradeBattle", "Could not reach the server. Trying again soon.")
            board == null -> Message("TradeBattle", "Loading this week…")
            else -> Scores(board, saved)
        }
    }
}

@Composable
private fun Message(title: String, line: String) {
    Text(title, style = style(Ink, 14.sp, FontWeight.Medium), maxLines = 1)
    Spacer(GlanceModifier.height(6.dp))
    Text(line, style = style(Dim, 13.sp), maxLines = 2)
}

@Composable
private fun ColumnScope.Scores(board: Board, saved: Saved) {
    val left = timeLeft(board.closesAt, Instant.now())
    Row(modifier = GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text("Week ${board.weekNumber}", style = style(Ink, 13.sp, FontWeight.Medium), maxLines = 1)
        Spacer(GlanceModifier.defaultWeight())
        Text(if (left == null) "Closed" else "$left left", style = style(Dim, 12.sp), maxLines = 1)
    }
    Spacer(GlanceModifier.height(8.dp))
    val room = LocalSize.current.height
    val rows = if (room < 100.dp) board.players.take(2) else board.players
    rows.forEach { PlayerRow(it, closed = left == null) }
    if (room >= 110.dp) {
        Spacer(GlanceModifier.defaultWeight())
        val stale = saved.problem == Problem.NETWORK && System.currentTimeMillis() - saved.fetchedAt > STALE_AFTER_MS
        val footer = if (stale) {
            "Not updated since " + DateFormat.getTimeInstance(DateFormat.SHORT).format(Date(saved.fetchedAt))
        } else {
            board.status
        }
        Text(footer, style = style(Dim, 12.sp), maxLines = 1)
    }
}

@Composable
private fun PlayerRow(player: PlayerLine, closed: Boolean) {
    val own = Color(player.color)
    Row(modifier = GlanceModifier.fillMaxWidth().padding(vertical = 3.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(modifier = GlanceModifier.size(8.dp).cornerRadius(4.dp).background(own)) {}
        Spacer(GlanceModifier.width(8.dp))
        Text(player.name, style = style(own, 14.sp, FontWeight.Medium), maxLines = 1,
            modifier = GlanceModifier.defaultWeight())
        if (player.leading) {
            Text(if (closed) "Won" else "Leading", style = style(Dim, 12.sp), maxLines = 1)
            Spacer(GlanceModifier.width(8.dp))
        }
        if (player.sign == "none") {
            Text(player.text, style = style(Dim, 13.sp), maxLines = 1)
        } else {
            val tone = when (player.sign) { "pos" -> Gain; "neg" -> Loss; else -> Dim }
            Text(player.text, style = style(tone, 16.sp, FontWeight.Medium, FontFamily.Monospace), maxLines = 1)
        }
    }
}

private fun style(color: Color, size: TextUnit, weight: FontWeight = FontWeight.Normal, family: FontFamily? = null) =
    TextStyle(color = ColorProvider(color), fontSize = size, fontWeight = weight, fontFamily = family)
