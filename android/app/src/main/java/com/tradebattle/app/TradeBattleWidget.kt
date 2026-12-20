package com.tradebattle.app

import android.appwidget.AppWidgetManager
import android.content.Context
import android.os.Build
import android.os.SystemClock
import android.util.TypedValue
import android.widget.RemoteViews
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.glance.GlanceId
import androidx.glance.GlanceModifier
import androidx.glance.ImageProvider
import androidx.glance.LocalContext
import androidx.glance.LocalSize
import androidx.glance.action.Action
import androidx.glance.action.actionStartActivity
import androidx.glance.action.clickable
import androidx.glance.appwidget.AndroidRemoteViews
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.GlanceAppWidgetManager
import androidx.glance.appwidget.GlanceAppWidgetReceiver
import androidx.glance.appwidget.SizeMode
import androidx.glance.appwidget.action.actionRunCallback
import androidx.glance.appwidget.action.actionStartActivity
import androidx.glance.appwidget.appWidgetBackground
import androidx.glance.appwidget.cornerRadius
import androidx.glance.appwidget.provideContent
import androidx.glance.appwidget.state.updateAppWidgetState
import androidx.glance.background
import androidx.glance.currentState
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
import androidx.glance.layout.wrapContentSize
import androidx.glance.text.FontFamily
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextAlign
import androidx.glance.text.TextStyle
import java.text.DateFormat
import java.time.Duration
import java.time.Instant
import java.util.Date

private const val STALE_AFTER_MS = 75 * 60 * 1000L // more than two missed refreshes

/** Space at the widget's left and right edges. */
private val SIDE = 16.dp

/** Changed by every redraw. A running Glance session redraws only when its state changes, so this makes it read again. */
private val TICK = longPreferencesKey("tick")

/** What a widget draws from, read again at every redraw. */
internal class Look(context: Context) {
    val saved = WidgetStore.read(context)
    val board = saved.json?.let(::parseBoard)
    val options = WidgetStore.options(context)
    val palette = Palette(
        options,
        if (options.surface == Surface.GLASS) backdrop(context) else null,
    )
    val now: Instant = Instant.now()

    /** The phone's text size (often larger on Samsung): rows are measured with it, so nothing is cut off. */
    val fontScale: Float = context.resources.configuration.fontScale.coerceAtLeast(1f)
}

/** Every kind of TradeBattle widget, redrawn from what is saved; then the next countdown redraw is booked. */
suspend fun redrawAll(context: Context) {
    val manager = GlanceAppWidgetManager(context)
    val tick = System.currentTimeMillis()
    for (widget in listOf(TradeBattleWidget(), YouWidget(), RivalWidget())) {
        for (id in manager.getGlanceIds(widget.javaClass)) {
            updateAppWidgetState(context, id) { it[TICK] = tick }
            widget.update(context, id)
        }
    }
    Refresh.redrawAt(context, WidgetStore.read(context).json?.let(::parseBoard)?.closesAt)
}

/**
 * The three widgets share the frame, the states without scores (connect, loading, failed) and the
 * countdown; each draws its own scores.
 */
abstract class TradeBattleGlance : GlanceAppWidget() {
    override val sizeMode = SizeMode.Exact

    /** Space above and below the scores. */
    internal open val vertical: Dp = 14.dp

    override suspend fun provideGlance(context: Context, id: GlanceId) {
        Refresh.redrawAt(context, WidgetStore.read(context).json?.let(::parseBoard)?.closesAt)
        provideContent {
            currentState(TICK) // read, so that redrawAll's new tick redraws this with fresh data
            val look = Look(LocalContext.current)
            Face(look, vertical) { board -> Scores(look, board) }
        }
    }

    @Composable
    internal abstract fun ColumnScope.Scores(look: Look, board: Board)
}

abstract class TradeBattleReceiver : GlanceAppWidgetReceiver() {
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
        Refresh.cancelIfNoWidgets(context) // the last widget of every kind is gone: no more reads
    }
}

// ---------------------------------------------------------------------------
// The three widgets
// ---------------------------------------------------------------------------

/** This week (4 x 2): every player's return, who leads, the time left and the status line. */
class TradeBattleWidget : TradeBattleGlance() {
    @Composable
    override fun ColumnScope.Scores(look: Look, board: Board) {
        WeekBoard(look, board, vertical)
    }
}

/**
 * The week as rows: a title line with the time left, a row per player, then the status line and the week's
 * progress when there is room. Rows come first: as many as fit (yours always among them), then the status
 * line, then the progress line, measured at the phone's text size.
 */
@Composable
private fun ColumnScope.WeekBoard(look: Look, board: Board, vertical: Dp) {
    val p = look.palette
    val scale = look.fontScale
    // measured on the test phone: a title line is 20dp, a row 28dp (6dp of it padding), the status line 20dp
    // at the normal text size; the text grows with the phone's text size, the padding does not
    val row = 6.dp + 22.dp * scale
    val footer = 20.dp * scale
    var spare = LocalSize.current.height - vertical * 2 - 20.dp * scale - 4.dp
    val shown = (spare / row).toInt().coerceIn(1, board.players.size)
    spare -= row * shown
    val withFooter = spare >= footer
    if (withFooter) spare -= footer
    val withBar = spare >= 13.dp && look.options.countdown && board.closesAt != null

    Row(modifier = GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text("Week ${board.weekNumber}", style = style(p.ink, 13.sp, FontWeight.Medium), maxLines = 1,
            modifier = GlanceModifier.defaultWeight())
        Countdown(look, board, 12f, p.dim)
    }
    if (withBar) {
        Spacer(GlanceModifier.height(6.dp))
        WeekBar(look, board)
        Spacer(GlanceModifier.height(4.dp))
    } else {
        Spacer(GlanceModifier.height(4.dp))
    }
    val rows = board.players.take(shown).toMutableList()
    val you = board.players.firstOrNull { it.you }
    if (you != null && you !in rows) rows[rows.lastIndex] = you
    val closed = closedOf(look, board)
    rows.forEach { PlayerRow(look, it, closed) }
    if (withFooter) {
        Spacer(GlanceModifier.defaultWeight())
        Footer(look, board)
    }
}

/** How much of the week has gone, Monday to Sunday's close: a hairline in the text colour, not a control. */
@Composable
private fun WeekBar(look: Look, board: Board) {
    val closesAt = board.closesAt ?: return
    val week = Duration.ofDays(7).toMillis().toFloat()
    val gone = if (closedOf(look, board)) 1f
    else ((week - Duration.between(look.now, closesAt).toMillis()) / week).coerceIn(0f, 1f)
    val p = look.palette
    Box(modifier = GlanceModifier.fillMaxWidth().height(3.dp).cornerRadius(1.5.dp).background(p.track.provider)) {
        if (gone > 0f) {
            val full = LocalSize.current.width - SIDE * 2
            Box(modifier = GlanceModifier.width(full * gone).height(3.dp).cornerRadius(1.5.dp).background(p.elapsed.provider)) {}
        }
    }
}

class TradeBattleWidgetReceiver : TradeBattleReceiver() {
    override val glanceAppWidget: GlanceAppWidget = TradeBattleWidget()
}

/**
 * Your week (2 x 2, down to 2 x 1): your return, where you stand, and the time left. Three layouts by height,
 * measured at the phone's text size: tall (five lines and the big figure), short (your name and the time
 * left over the figure; a 2 x 1 cell is about 100dp), and one line (dot, figure, and the time left if it fits).
 */
class YouWidget : TradeBattleGlance() {
    @Composable
    override fun ColumnScope.Scores(look: Look, board: Board) {
        val p = look.palette
        val (you, _) = youAndRival(board)
        val size = LocalSize.current
        val scale = look.fontScale
        if (size.height < vertical * 2 + 46.dp * scale) {
            val figure = (14f + you.text.length * 10.2f).dp * scale
            Row(modifier = GlanceModifier.fillMaxSize(), verticalAlignment = Alignment.CenterVertically) {
                Dot(p.player(you))
                Spacer(GlanceModifier.width(6.dp))
                Figure(look, you, 17.sp)
                Spacer(GlanceModifier.defaultWeight())
                if (size.width - SIDE * 2 - figure - 12.dp >= 92.dp * scale) Countdown(look, board, 12f, p.dim)
            }
            return
        }
        if (size.height < 135.dp * scale) {
            Column(modifier = GlanceModifier.fillMaxSize(), verticalAlignment = Alignment.CenterVertically) {
                Row(modifier = GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(you.name, style = style(p.player(you), 12.sp, FontWeight.Medium), maxLines = 1,
                        modifier = GlanceModifier.defaultWeight())
                    Countdown(look, board, 12f, p.dim)
                }
                Figure(look, you, 22.sp)
            }
            return
        }
        Text("Week ${board.weekNumber}", style = style(p.dim, 12.sp), maxLines = 1)
        Spacer(GlanceModifier.defaultWeight())
        Row(verticalAlignment = Alignment.CenterVertically) {
            Dot(p.player(you))
            Spacer(GlanceModifier.width(6.dp))
            Text(you.name, style = style(p.player(you), 14.sp, FontWeight.Medium), maxLines = 1)
        }
        Figure(look, you, 30.sp)
        val leader = board.players.firstOrNull { it.leading }
        val standing = when {
            you.leading -> if (closedOf(look, board)) "Won" else "Leading"
            leader != null -> "${leader.name} leads"
            else -> ""
        }
        if (standing.isNotEmpty()) Text(standing, style = style(p.dim, 12.sp), maxLines = 1)
        Spacer(GlanceModifier.defaultWeight())
        Countdown(look, board, 12f, p.dim)
    }
}

class YouWidgetReceiver : TradeBattleReceiver() {
    override val glanceAppWidget: GlanceAppWidget = YouWidget()
}

/**
 * You and your rival (4 x 1): two returns side by side, and the time left when there is room.
 * With three or more players the strip shows everyone, each return short ("–" until there is one);
 * made taller than a strip, it draws the week as rows, every player in one, like the week widget.
 */
class RivalWidget : TradeBattleGlance() {
    override val vertical: Dp = 8.dp

    @Composable
    override fun ColumnScope.Scores(look: Look, board: Board) {
        val p = look.palette
        val size = LocalSize.current
        if (size.height >= 100.dp) {
            WeekBoard(look, board, vertical)
            return
        }
        val (you, rival) = youAndRival(board)
        val chips = strip(look, board, you, rival, size.width - SIDE * 2)
        Row(modifier = GlanceModifier.fillMaxSize(), verticalAlignment = Alignment.CenterVertically) {
            chips.players.forEachIndexed { i, player ->
                if (i > 0) Spacer(GlanceModifier.width(12.dp))
                Chip(look, player, short = board.players.size > 2, named = chips.named)
            }
            if (rival == null) Text("No rival yet", style = style(p.dim, 13.sp), maxLines = 1)
            Spacer(GlanceModifier.defaultWeight())
            if (chips.spare >= 92.dp * look.fontScale) Countdown(look, board, 12f, p.dim)
        }
    }
}

/** Who the strip shows, whether with names, and the width left over (for the time left). */
private class Strip(val players: List<PlayerLine>, val named: Boolean, val spare: Dp)

/**
 * The most the strip's width holds, in this order: everyone with names, everyone as coloured dots and
 * figures, you and your rival with names, the two as dots, then you alone. Widths are estimated from the
 * text at the phone's text size, a little generously, so nothing ends in "…".
 */
private fun strip(look: Look, board: Board, you: PlayerLine, rival: PlayerLine?, room: Dp): Strip {
    val scale = look.fontScale
    val short = board.players.size > 2
    fun figure(p: PlayerLine) = if (short && p.sign == "none") "–" else p.text
    fun width(players: List<PlayerLine>, named: Boolean): Dp = players.fold(0.dp) { sum, p ->
        val text = (if (named) p.name.length * 7.6f + 6f else 0f) + figure(p).length * 8.4f
        sum + (14f + text).dp * scale
    } + 12.dp * (players.size - 1)
    val pair = listOfNotNull(you, rival)
    for ((players, named) in listOf(board.players to true, board.players to false, pair to true, pair to false)) {
        if (players.size > 1 || players == pair) {
            val used = width(players, named)
            if (used <= room) return Strip(players, named, room - used)
        }
    }
    return Strip(listOf(you), false, 0.dp)
}

class RivalWidgetReceiver : TradeBattleReceiver() {
    override val glanceAppWidget: GlanceAppWidget = RivalWidget()
}

// ---------------------------------------------------------------------------
// Shared parts
// ---------------------------------------------------------------------------

@Composable
private fun Face(look: Look, vertical: Dp, scores: @Composable ColumnScope.(Board) -> Unit) {
    val context = LocalContext.current
    val saved = look.saved
    val board = look.board
    val connect = actionStartActivity(ConnectActivity.startIntent(context))
    val refresh = actionRunCallback<RefreshAction>()
    val now = look.now.toEpochMilli()
    when {
        // No working key: a tap connects the widget in one step (ConnectActivity).
        saved.key == null -> Message(look, connect, "TradeBattle", null, "Tap to connect this widget", "Tap to connect")
        saved.problem == Problem.KEY -> Message(look, connect, "Widget key not accepted", null, "Tap to connect it again")
        // No scores yet: a tap tries again at once.
        board == null && saved.refreshing(now) -> Message(look, refresh, "TradeBattle", "Refreshing…", null)
        board == null && saved.problem == Problem.NETWORK ->
            Message(look, refresh, "Could not reach TradeBattle", failure(saved), "Tap to try again")
        board == null -> Message(look, refresh, "TradeBattle", "Loading this week…", null)
        // Scores: a tap opens the app.
        else -> Column(modifier = frame(look, actionStartActivity<SiteActivity>())
            .padding(horizontal = SIDE, vertical = vertical)) { scores(board) }
    }
}

/**
 * The widget's plate: glass (Palette.plate) or a solid card, with the launcher's own corner radius on
 * Android 12 and later (res/values-v31/dimens.xml). appWidgetBackground lets the launcher animate from it.
 */
private fun frame(look: Look, tap: Action): GlanceModifier {
    val base = GlanceModifier.fillMaxSize().appWidgetBackground()
    val plate = look.palette.plate
    val drawn = if (plate != null) base.background(ImageProvider(plate)) else base.background(look.palette.surface.provider)
    return drawn.cornerRadius(R.dimen.widget_radius).clickable(tap)
}

/** A short message in the middle of the widget, in the same quiet greys as the scores; what a tap does in the accent. */
@Composable
private fun Message(look: Look, tap: Action, title: String, line: String?, action: String?, short: String? = action) {
    val p = look.palette
    val scale = look.fontScale
    val height = LocalSize.current.height
    val narrow = LocalSize.current.width < 240.dp * scale
    // At the phone's text size a 16sp title line is about 21dp and a 14sp line 19dp. Without room for the title,
    // one line and the action; without room for both, the action alone, since it says what to do.
    val text = 19.dp * scale
    val full = 28.dp + 21.dp * scale + 6.dp + (if (line != null) text else 0.dp) +
        (if (action != null) text + (if (line != null) 4.dp else 0.dp) else 0.dp)
    val low = height < full && (line != null || action != null)
    val lines = if (!low && height >= full + text) 2 else 1
    val withLine = line != null && (!low || action == null || height >= 8.dp + text * 2)
    Column(
        modifier = frame(look, tap).padding(horizontal = SIDE, vertical = if (low) 4.dp else 14.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        if (!low || (line == null && action == null)) {
            Text(title, style = style(p.ink, 16.sp, FontWeight.Medium, align = TextAlign.Center), maxLines = 1)
            Spacer(GlanceModifier.height(if (low) 2.dp else 6.dp))
        }
        if (withLine) Text(line!!, style = style(p.dim, 14.sp, align = TextAlign.Center), maxLines = lines)
        if (action != null) {
            if (withLine) Spacer(GlanceModifier.height(if (low) 0.dp else 4.dp))
            Text(if (narrow) short ?: action else action, style = style(p.accent, 14.sp, FontWeight.Medium, align = TextAlign.Center), maxLines = 1)
        }
    }
}

/** Why the last try failed and when: "HTTP 503 at 16:05". */
private fun failure(saved: Saved): String {
    val reason = saved.reason ?: "no answer"
    return if (saved.triedAt > 0) "$reason at ${clock(saved.triedAt)}" else reason
}

private fun clock(millis: Long): String = DateFormat.getTimeInstance(DateFormat.SHORT).format(Date(millis))

private fun closedOf(look: Look, board: Board): Boolean =
    board.closed || board.closesAt?.let { !it.isAfter(look.now) } ?: false

/**
 * The time left to Sunday's close. More than a day: the site's words ("2d 05h left"), redrawn on the hour
 * (Refresh.redrawAt). The last day: Android's own countdown clock ("5:33:12 left"), which ticks without
 * waking the app. Then "Closed", redrawn at the close.
 */
@Composable
private fun Countdown(look: Look, board: Board, size: Float, tone: Tone) {
    if (!look.options.countdown) return
    val closesAt = board.closesAt
    if (closesAt == null || closedOf(look, board)) {
        Text("Closed", style = style(tone, size.sp), maxLines = 1)
        return
    }
    if (Duration.between(look.now, closesAt) >= Duration.ofDays(1)) {
        Text("${timeLeft(closesAt, look.now)} left", style = style(tone, size.sp), maxLines = 1)
        return
    }
    // wrapContentSize: without it the clock's frame fills the row (pushing the week out) and the column
    AndroidRemoteViews(ticking(LocalContext.current, closesAt, size, tone), GlanceModifier.wrapContentSize())
}

private fun ticking(context: Context, closesAt: Instant, size: Float, tone: Tone): RemoteViews {
    val views = RemoteViews(context.packageName, R.layout.widget_countdown)
    val base = SystemClock.elapsedRealtime() + (closesAt.toEpochMilli() - System.currentTimeMillis())
    views.setChronometer(R.id.countdown, base, context.getString(R.string.countdown_format), true)
    views.setChronometerCountDown(R.id.countdown, true)
    views.setTextViewTextSize(R.id.countdown, TypedValue.COMPLEX_UNIT_SP, size)
    if (Build.VERSION.SDK_INT >= 31) {
        views.setColorInt(R.id.countdown, "setTextColor", tone.day.toArgb(), tone.night.toArgb())
    } else {
        views.setTextColor(R.id.countdown, tone.now(context))
    }
    return views
}

/** Not updated for a while: say since when and why, and let a tap on this line try again. */
@Composable
private fun Footer(look: Look, board: Board) {
    val p = look.palette
    val saved = look.saved
    val stale = saved.problem == Problem.NETWORK && System.currentTimeMillis() - saved.fetchedAt > STALE_AFTER_MS
    if (stale) {
        val why = saved.reason?.let { " ($it)" } ?: ""
        Text("Not updated since ${clock(saved.fetchedAt)}$why · tap to retry", style = style(p.accent, 12.sp), maxLines = 1,
            modifier = GlanceModifier.clickable(actionRunCallback<RefreshAction>()))
    } else {
        Text(board.status, style = style(p.dim, 12.sp), maxLines = 1)
    }
}

@Composable
private fun PlayerRow(look: Look, player: PlayerLine, closed: Boolean) {
    val p = look.palette
    val own = p.player(player)
    Row(modifier = GlanceModifier.fillMaxWidth().padding(vertical = 3.dp), verticalAlignment = Alignment.CenterVertically) {
        Dot(own)
        Spacer(GlanceModifier.width(8.dp))
        Text(player.name, style = style(own, 14.sp, FontWeight.Medium), maxLines = 1, modifier = GlanceModifier.defaultWeight())
        if (player.leading) {
            Text(if (closed) "Won" else "Leading", style = style(p.dim, 12.sp), maxLines = 1)
            Spacer(GlanceModifier.width(8.dp))
        }
        Figure(look, player, 17.sp)
    }
}

/** A player's dot, name and return, for the strip; short, a return not yet in is a dash; unnamed, the dot says who. */
@Composable
private fun Chip(look: Look, player: PlayerLine, short: Boolean = false, named: Boolean = true) {
    val p = look.palette
    Row(verticalAlignment = Alignment.CenterVertically) {
        Dot(p.player(player))
        Spacer(GlanceModifier.width(6.dp))
        if (named) {
            Text(player.name, style = style(p.player(player), 13.sp, FontWeight.Medium), maxLines = 1)
            Spacer(GlanceModifier.width(6.dp))
        }
        if (short && player.sign == "none") Text("–", style = style(p.dim, 13.sp), maxLines = 1)
        else Figure(look, player, 15.sp)
    }
}

/**
 * A return in figures, green or red, in the phone's own typeface (One UI's on a Samsung), so it reads like
 * the clock and weather beside it; "No return yet" and the like in grey.
 */
@Composable
private fun Figure(look: Look, player: PlayerLine, size: TextUnit) {
    val p = look.palette
    if (player.sign == "none") {
        Text(player.text, style = style(p.dim, 13.sp), maxLines = 1)
    } else {
        Text(player.text, style = style(p.figure(player), size, FontWeight.Medium), maxLines = 1)
    }
}

@Composable
private fun Dot(tone: Tone) {
    Box(modifier = GlanceModifier.size(8.dp).cornerRadius(4.dp).background(tone.provider)) {}
}

private fun style(
    tone: Tone, size: TextUnit, weight: FontWeight = FontWeight.Normal, family: FontFamily? = null, align: TextAlign? = null,
) = TextStyle(color = tone.provider, fontSize = size, fontWeight = weight, fontFamily = family, textAlign = align)
