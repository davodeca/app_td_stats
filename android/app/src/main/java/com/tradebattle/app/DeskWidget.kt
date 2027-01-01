package com.tradebattle.app

import android.content.Context
import android.text.format.DateFormat
import androidx.compose.runtime.Composable
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.glance.GlanceId
import androidx.glance.GlanceModifier
import androidx.glance.LocalSize
import androidx.glance.action.ActionParameters
import androidx.glance.action.actionParametersOf
import androidx.glance.action.clickable
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.action.ActionCallback
import androidx.glance.appwidget.action.actionRunCallback
import androidx.glance.appwidget.cornerRadius
import androidx.glance.background
import androidx.glance.layout.Alignment
import androidx.glance.layout.Box
import androidx.glance.layout.Column
import androidx.glance.layout.ColumnScope
import androidx.glance.layout.Row
import androidx.glance.layout.Spacer
import androidx.glance.layout.fillMaxHeight
import androidx.glance.layout.fillMaxWidth
import androidx.glance.layout.height
import androidx.glance.layout.padding
import androidx.glance.layout.width
import androidx.glance.semantics.contentDescription
import androidx.glance.semantics.semantics
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextAlign
import java.time.Instant
import java.time.ZoneId
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

// The widgets that read the player's own desk (the "desk" part of /widget.json): the Desk, with a part picked
// on the widget itself, and two of those parts on their own.

/** A line of a list at the phone's text size, without its padding; the same in every list here. Measured, a little generously. */
private fun line(look: Look): Dp = (if (look.terminal) 16.dp else 17.5.dp) * look.fontScale

/**
 * The Desk (4 x 3): the week, your last orders, the exchanges' hours or your days, picked with the buttons
 * along the bottom. Each Desk on the home screen remembers its own. In a terminal the buttons are commands.
 */
class DeskWidget : TradeBattleGlance() {
    override val vertical: Dp = 12.dp

    override fun page(look: Look): String = when (WidgetStore.panel(look.context, look.widget)) {
        Panel.WEEK -> "/"
        Panel.DAYS -> "/submit"
        else -> "/desk"
    }

    @Composable
    override fun ColumnScope.Scores(look: Look, board: Board) {
        val p = look.palette
        val panel = WidgetStore.panel(look.context, look.widget)
        val buttons = 36.dp
        val room = LocalSize.current.height - vertical * 2 - 24.dp * look.fontScale - buttons - 8.dp
        Row(modifier = GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            when (panel) {
                Panel.WEEK -> WeekTitle(look, board, GlanceModifier.defaultWeight())
                Panel.ORDERS -> Title(look, "Last orders", "fills", GlanceModifier.defaultWeight())
                Panel.HOURS -> Title(look, "Market hours", "hours", GlanceModifier.defaultWeight())
                Panel.DAYS -> Title(look, "Your days", "days", GlanceModifier.defaultWeight())
            }
            if (panel != Panel.HOURS) Countdown(look, board, 12f, p.dim)
            else if (!narrow(look)) Text("Regular hours", style = look.style(p.dim, 12.sp), maxLines = 1)
        }
        Spacer(GlanceModifier.height(4.dp))
        // in a column of its own: Glance drops everything after a container's tenth child, and the buttons come last
        Column(modifier = GlanceModifier.fillMaxWidth().defaultWeight()) {
            when (panel) {
                Panel.WEEK -> {
                    val row = look.playerRow
                    val shown = (room / row).toInt().coerceIn(1, board.players.size)
                    var spare = room - row * shown
                    // then, as the height allows: the status line, your days, the week's progress
                    val withFooter = spare >= 20.dp * look.fontScale
                    if (withFooter) spare -= 20.dp * look.fontScale
                    val desk = board.desk
                    val withDays = desk != null && spare >= 62.dp * look.fontScale
                    if (withDays) spare -= 62.dp * look.fontScale
                    if (look.options.countdown && board.closesAt != null && spare >= 24.dp * look.fontScale) {
                        Spacer(GlanceModifier.height(4.dp))
                        WeekBar(look, board)
                        Spacer(GlanceModifier.height(4.dp))
                    }
                    PlayerRows(look, board, shown)
                    if (withFooter) Footer(look, board)
                    if (withDays) {
                        Spacer(GlanceModifier.height(10.dp))
                        DayMarks(look, desk!!.days)
                    }
                }
                Panel.ORDERS -> Orders(look, board, room)
                Panel.HOURS -> Hours(look, board, room)
                Panel.DAYS -> Days(look, board, room)
            }
        }
        Row(modifier = GlanceModifier.fillMaxWidth().height(buttons), verticalAlignment = Alignment.CenterVertically) {
            if (narrow(look)) NextButton(look, panel, GlanceModifier.defaultWeight())
            else Panel.entries.forEach { one -> PanelButton(look, one, one == panel, GlanceModifier.defaultWeight()) }
            RefreshButton(look, buttons)
        }
    }
}

class DeskWidgetReceiver : TradeBattleReceiver() {
    override val glanceAppWidget: GlanceAppWidget = DeskWidget()
}

/** Your last orders (4 x 2): as many as fit, the newest first. */
class OrdersWidget : TradeBattleGlance() {
    override val vertical: Dp = 12.dp

    override fun page(look: Look): String = "/desk"

    @Composable
    override fun ColumnScope.Scores(look: Look, board: Board) = Listed(look, vertical, "Last orders", "fills") { room -> Orders(look, board, room) }
}

class OrdersWidgetReceiver : TradeBattleReceiver() {
    override val glanceAppWidget: GlanceAppWidget = OrdersWidget()
}

/** Market hours (4 x 2, down to 2 x 2): which exchanges are open, and when each next opens or closes, on the phone's clock. */
class HoursWidget : TradeBattleGlance() {
    override val vertical: Dp = 12.dp

    override fun page(look: Look): String = "/desk"

    @Composable
    override fun ColumnScope.Scores(look: Look, board: Board) = Listed(look, vertical, "Market hours", "hours") { room -> Hours(look, board, room) }
}

class HoursWidgetReceiver : TradeBattleReceiver() {
    override val glanceAppWidget: GlanceAppWidget = HoursWidget()
}

/** A title line with the refresh button, then a list in the height that is left. */
@Composable
private fun ColumnScope.Listed(look: Look, vertical: Dp, words: String, command: String, list: @Composable ColumnScope.(Dp) -> Unit) {
    Row(modifier = GlanceModifier.fillMaxWidth().height(24.dp * look.fontScale), verticalAlignment = Alignment.CenterVertically) {
        Title(look, words, command, GlanceModifier.defaultWeight())
        RefreshButton(look, 24.dp * look.fontScale)
    }
    Spacer(GlanceModifier.height(2.dp))
    list(LocalSize.current.height - vertical * 2 - 24.dp * look.fontScale - 2.dp)
}

// ---------------------------------------------------------------------------
// The parts
// ---------------------------------------------------------------------------

private fun rowsIn(look: Look, room: Dp): Int = (room / (look.rowPad * 2 + line(look))).toInt().coerceAtLeast(1)

@Composable
private fun Cell(look: Look, text: String, tone: Tone, width: Dp, align: TextAlign = TextAlign.Start, weight: FontWeight = FontWeight.Normal) =
    Text(text, style = look.style(tone, size(look), weight, align), maxLines = 1, modifier = GlanceModifier.width(width * look.fontScale))

private fun size(look: Look): TextUnit = if (look.terminal) 12.sp else 13.sp

@Composable
private fun Note(look: Look, text: String) = Text(text, style = look.style(look.palette.dim, 13.sp), maxLines = 2)

/** Time, side, size, market and price, in columns. A narrow widget leaves out the time. */
@Composable
private fun Orders(look: Look, board: Board, room: Dp) {
    val p = look.palette
    val desk = board.desk ?: return Off(look)
    if (desk.orders.isEmpty()) return Note(look, "No orders saved yet. Submit a day and they appear here.")
    val wide = LocalSize.current.width >= 260.dp * look.fontScale
    Column {
        desk.orders.take(rowsIn(look, room)).forEach { order ->
            Row(modifier = GlanceModifier.fillMaxWidth().padding(vertical = look.rowPad), verticalAlignment = Alignment.CenterVertically) {
                if (wide) Cell(look, order.at, p.dim, if (look.terminal) 96.dp else 92.dp)
                Cell(look, order.side.replaceFirstChar(Char::uppercase), if (order.side == "buy") p.gain else p.loss, 34.dp, weight = FontWeight.Medium)
                Cell(look, order.qty, p.ink, 34.dp, TextAlign.End)
                Spacer(GlanceModifier.width(8.dp))
                Text(order.symbol, style = look.style(p.ink, size(look), FontWeight.Medium), maxLines = 1, modifier = GlanceModifier.defaultWeight())
                Text(order.price, style = look.style(p.ink, size(look)), maxLines = 1)
            }
        }
    }
}

/**
 * Each exchange: open or shut, its name, and when that next changes on the phone's clock ("closes 23:00",
 * "opens Mon 16:30"). When not all fit, the open ones come first, then those that open soonest.
 */
@Composable
private fun Hours(look: Look, board: Board, room: Dp) {
    val p = look.palette
    val desk = board.desk ?: return Off(look)
    val shown = rowsIn(look, room)
    val sessions = if (shown >= desk.sessions.size) desk.sessions
    else desk.sessions.sortedWith(compareBy({ !it.openAt(look.now) }, { it.nextAfter(look.now) ?: Instant.MAX })).take(shown)
    val wide = LocalSize.current.width >= 250.dp * look.fontScale
    Column {
        sessions.forEach { session ->
            val open = session.openAt(look.now)
            val change = session.nextAfter(look.now)?.let { moment(look, it) }.orEmpty()
            // a narrow terminal has no room for "opens": its grey dot already says the exchange is shut
            val next = if (open) "closes $change" else if (wide || !look.terminal) "opens $change" else change
            Row(modifier = GlanceModifier.fillMaxWidth().padding(vertical = look.rowPad), verticalAlignment = Alignment.CenterVertically) {
                if (look.terminal && wide) Cell(look, if (open) "OPEN" else "SHUT", if (open) p.gain else p.dim, 36.dp, weight = FontWeight.Medium)
                else {
                    Dot(if (open) p.gain else p.track)
                    Spacer(GlanceModifier.width(8.dp))
                }
                Text(if (wide && !look.terminal) session.name else session.key, style = look.style(if (open) p.ink else p.dim, size(look), FontWeight.Medium),
                    maxLines = 1, modifier = GlanceModifier.defaultWeight())
                Text(next, style = look.style(p.dim, if (look.terminal && !wide) 11.sp else 12.sp), maxLines = 1)
            }
        }
    }
}

/** "23:00" today, "Mon 16:30" on another day, in the phone's own 12 or 24 hour clock. */
private fun moment(look: Look, at: Instant): String {
    val zone = ZoneId.systemDefault()
    val then: ZonedDateTime = at.atZone(zone)
    val hours = if (DateFormat.is24HourFormat(look.context)) "HH:mm" else "h:mm a"
    val day = if (then.toLocalDate() == look.now.atZone(zone).toLocalDate()) "" else "EEE "
    return then.format(DateTimeFormatter.ofPattern(day + hours, Locale.ENGLISH))
}

/** Your week's days with their states, then the figures of every saved trade, without money. */
@Composable
private fun Days(look: Look, board: Board, room: Dp) {
    val p = look.palette
    val desk = board.desk ?: return Off(look)
    val scale = look.fontScale
    val figures = desk.trades.let { n ->
        if (n == 0) "No closed trades yet" else if (narrow(look)) "${desk.wonPct}% of $n won" else "$n closed ${if (n == 1) "trade" else "trades"}, ${desk.wonPct}% won"
    }
    Column {
        if (look.terminal && room >= (line(look) + look.rowPad * 2) * (desk.days.size + 1)) {
            desk.days.forEach { day ->
                Row(modifier = GlanceModifier.fillMaxWidth().padding(vertical = look.rowPad)) {
                    Cell(look, day.day.uppercase(), p.dim, 36.dp)
                    Text(day.label, style = look.style(tone(p, day), 12.sp), maxLines = 1)
                }
            }
        } else {
            DayMarks(look, desk.days)
            val waiting = desk.days.firstOrNull { it.state == "missing" || it.state == "open" || it.state == "busy" }
            if (waiting != null && room >= 46.dp * scale + 8.dp + line(look) * 2) {
                Text("${waiting.day}: ${waiting.label}", style = look.style(p.ink, size(look)), maxLines = 1)
            }
        }
        if (room >= 46.dp * scale + 8.dp + line(look)) Text(figures, style = look.style(p.dim, size(look)), maxLines = 1)
    }
}

/** The week's days side by side, each with a mark for its state; said in words to a screen reader. */
@Composable
private fun DayMarks(look: Look, days: List<DayMark>) {
    val p = look.palette
    Row(modifier = GlanceModifier.fillMaxWidth().padding(vertical = 4.dp)) {
        days.forEach { day ->
            Column(
                modifier = GlanceModifier.defaultWeight().semantics { contentDescription = "${day.day}: ${day.label}" },
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(day.day, style = look.style(p.dim, 12.sp, align = TextAlign.Center), maxLines = 1)
                Text(mark(day), style = look.style(tone(p, day), 16.sp, FontWeight.Medium, TextAlign.Center), maxLines = 1)
            }
        }
    }
}

private fun mark(day: DayMark) = when (day.state) {
    "done" -> "✓"
    "busy" -> "…"
    "missing" -> "!"
    "missed" -> "×"
    "open" -> "○"
    else -> "·"
}

private fun tone(p: Palette, day: DayMark): Tone = when (day.state) {
    "done" -> p.gain
    "missing", "busy" -> if (p.term != null) p.accent else p.loss // as on the site: amber only in a terminal
    "missed" -> p.loss
    else -> p.dim
}

@Composable
private fun Off(look: Look) = Note(look, "The Desk is switched off in TradeBattle.")

// ---------------------------------------------------------------------------
// The buttons
// ---------------------------------------------------------------------------

private val PANEL = ActionParameters.Key<String>("panel")

/** A part's name on a card, and its command in a terminal. */
private fun wordsOf(panel: Panel) = when (panel) {
    Panel.WEEK -> "Week" to "week"
    Panel.ORDERS -> "Orders" to "fills"
    Panel.HOURS -> "Hours" to "hours"
    Panel.DAYS -> "Days" to "days"
}

/** A Desk too narrow for four buttons has one that goes on to the next part, and says which. */
@Composable
private fun NextButton(look: Look, panel: Panel, modifier: GlanceModifier) {
    val next = Panel.entries[(panel.ordinal + 1) % Panel.entries.size]
    val words = wordsOf(next)
    Box(
        modifier = modifier.fillMaxHeight().clickable(actionRunCallback<PanelAction>(actionParametersOf(PANEL to next.name)))
            .semantics { contentDescription = "Show ${words.first}" },
        contentAlignment = Alignment.CenterStart,
    ) {
        Text(if (look.terminal) "> ${words.second}" else "${words.first} ›", style = look.style(look.palette.accent, 13.sp, FontWeight.Medium), maxLines = 1)
    }
}

/** One part of the Desk's segmented control; in a terminal a command, the chosen one in reverse video. */
@Composable
private fun PanelButton(look: Look, panel: Panel, chosen: Boolean, modifier: GlanceModifier) {
    val p = look.palette
    val words = wordsOf(panel)
    val term = p.term
    val text = when {
        term != null && chosen -> Tone(term.bg, term.bg)
        term != null -> p.head
        chosen -> p.ink
        else -> p.dim
    }
    val button = modifier.fillMaxHeight().clickable(actionRunCallback<PanelAction>(actionParametersOf(PANEL to panel.name)))
        .semantics { contentDescription = words.first + if (chosen) ", shown" else "" }
    val ground = if (term != null) p.head else p.track
    Box(
        modifier = if (chosen) button.background(ground.provider).cornerRadius(if (term != null) 2.dp else 9.dp) else button,
        contentAlignment = Alignment.Center,
    ) {
        Text(if (term != null) words.second else words.first,
            style = look.style(text, if (term != null) 12.sp else 13.sp, FontWeight.Medium, TextAlign.Center), maxLines = 1)
    }
}

/** "↻": reads the scores again at once. Dots while it runs. */
@Composable
private fun RefreshButton(look: Look, height: Dp) {
    val running = look.saved.refreshing(look.now.toEpochMilli())
    Box(
        modifier = GlanceModifier.width(36.dp).height(height).clickable(actionRunCallback<RefreshAction>())
            .semantics { contentDescription = if (running) "Refreshing" else "Refresh" },
        contentAlignment = Alignment.CenterEnd,
    ) {
        Text(if (running) "…" else "↻", style = look.style(if (running) look.palette.dim else look.palette.accent, 18.sp, FontWeight.Medium), maxLines = 1)
    }
}

/** A tap on one of the Desk's buttons: that part, on this widget, at once and from what is saved. */
class PanelAction : ActionCallback {
    override suspend fun onAction(context: Context, glanceId: GlanceId, parameters: ActionParameters) {
        val panel = runCatching { Panel.valueOf(parameters[PANEL]!!) }.getOrDefault(Panel.WEEK)
        WidgetStore.savePanel(context, numberOf(context, glanceId), panel)
        redraw(context, DeskWidget(), glanceId)
    }
}
