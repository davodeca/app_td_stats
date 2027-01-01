package com.tradebattle.app

import android.content.Context
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.security.MessageDigest
import java.security.SecureRandom
import java.time.Duration
import java.time.Instant
import java.time.OffsetDateTime

const val SITE = "https://tradebattle-4c7k.onrender.com"
const val KEY_PREFIX = "tbw_"

/** Why the last refresh did not bring new scores. */
enum class Problem { NONE, KEY, NETWORK }

/**
 * What the widgets draw from: the key, the last good answer from /widget.json, and how the last try went.
 * [reason] says why the last try failed ("HTTP 503", "timed out"), kept so a failure can be explained.
 */
data class Saved(
    val key: String?,
    val json: String?,
    val fetchedAt: Long,
    val problem: Problem,
    val reason: String? = null,
    val triedAt: Long = 0L,
    val refreshingSince: Long = 0L,
) {
    /** A tap asked for new scores a moment ago and no answer has come back yet. */
    fun refreshing(now: Long): Boolean = refreshingSince > 0 && now - refreshingSince in 0..REFRESHING_MS
}

private const val REFRESHING_MS = 90_000L

/** Android's own "no widget" number (AppWidgetManager.INVALID_APPWIDGET_ID): the look every widget shares. */
const val NO_WIDGET = 0

/** The parts of the Desk widget, picked with the buttons along its bottom. */
enum class Panel { WEEK, ORDERS, HOURS, DAYS }

/**
 * The widget's own small store, private to the app (no backup, see AndroidManifest.xml).
 * The key is kept here as it came (handed over by the app or pasted); the server keeps only its SHA-256.
 */
object WidgetStore {
    private const val FILE = "widget"

    fun prefs(context: Context): android.content.SharedPreferences = context.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    fun read(context: Context): Saved {
        val p = prefs(context)
        val problem = runCatching { Problem.valueOf(p.getString("problem", "NONE")!!) }.getOrDefault(Problem.NONE)
        return Saved(
            p.getString("key", null), p.getString("json", null), p.getLong("fetched_at", 0L), problem,
            p.getString("reason", null), p.getLong("tried_at", 0L), p.getLong("refreshing_since", 0L),
        )
    }

    fun key(context: Context): String? = prefs(context).getString("key", null)

    /** A new key: the old scores belonged to whoever the old key was. */
    fun saveKey(context: Context, key: String) {
        prefs(context).edit().putString("key", key).remove("json").putLong("fetched_at", 0L)
            .putString("problem", Problem.NONE.name).remove("reason").remove("refreshing_since").apply()
    }

    fun saveAnswer(context: Context, json: String, now: Long) {
        prefs(context).edit().putString("json", json).putLong("fetched_at", now).putLong("tried_at", now)
            .putString("problem", Problem.NONE.name).remove("reason").remove("refreshing_since").apply()
    }

    fun saveProblem(context: Context, problem: Problem, reason: String, now: Long) {
        prefs(context).edit().putString("problem", problem.name).putString("reason", reason).putLong("tried_at", now)
            .remove("refreshing_since").apply()
    }

    fun markRefreshing(context: Context, now: Long) {
        prefs(context).edit().putLong("refreshing_since", now).apply()
    }

    private val LOOK = listOf("surface", "glass", "theme", "term", "accent", "countdown", "compact")

    /** Whether this widget has a look of its own ([saveOptions] with its id), not the one every widget shares. */
    fun hasOwnLook(context: Context, widget: Int): Boolean = prefs(context).contains("surface@$widget")

    /** How a widget looks: its own look if it has one, else the shared one. */
    fun options(context: Context, widget: Int = NO_WIDGET): Options {
        val p = prefs(context)
        val at = if (hasOwnLook(context, widget)) "@$widget" else ""
        // "surface" is new in 1.7: every widget turns to glass with the update, whatever card it had;
        // the card's colour ("theme") is kept for whoever goes back to Solid.
        return Options(
            surface = runCatching { Surface.valueOf(p.getString("surface$at", null)!!) }.getOrDefault(Surface.GLASS),
            glass = runCatching { Glass.valueOf(p.getString("glass$at", null)!!) }.getOrDefault(Glass.WALLPAPER),
            theme = runCatching { Theme.valueOf(p.getString("theme$at", null)!!) }.getOrDefault(Theme.GRAPHITE),
            term = runCatching { Term.valueOf(p.getString("term$at", null)!!) }.getOrDefault(Term.SLATE),
            accent = runCatching { Accent.valueOf(p.getString("accent$at", null)!!) }.getOrDefault(Accent.BLUE),
            countdown = p.getBoolean("countdown$at", true),
            compact = p.getBoolean("compact$at", false),
        )
    }

    /** Saves the shared look, or with a widget's id that widget's own. */
    fun saveOptions(context: Context, options: Options, widget: Int = NO_WIDGET) {
        val at = if (widget == NO_WIDGET) "" else "@$widget"
        prefs(context).edit().putString("surface$at", options.surface.name).putString("glass$at", options.glass.name)
            .putString("theme$at", options.theme.name).putString("term$at", options.term.name)
            .putString("accent$at", options.accent.name).putBoolean("countdown$at", options.countdown)
            .putBoolean("compact$at", options.compact).apply()
    }

    /** Back to the look every widget shares. */
    fun dropOwnLook(context: Context, widget: Int) {
        prefs(context).edit().apply { LOOK.forEach { remove("$it@$widget") } }.apply()
    }

    /** What the Desk widget shows: the part picked on it last, kept for each Desk on the home screen. */
    fun panel(context: Context, widget: Int): Panel =
        runCatching { Panel.valueOf(prefs(context).getString("panel@$widget", null)!!) }.getOrDefault(Panel.WEEK)

    fun savePanel(context: Context, widget: Int, panel: Panel) {
        prefs(context).edit().putString("panel@$widget", panel.name).apply()
    }

    /** A widget was taken off the home screen: nothing of its own stays behind. */
    fun forget(context: Context, widget: Int) {
        dropOwnLook(context, widget)
        prefs(context).edit().remove("panel@$widget").apply()
    }

    private const val PAIRING_LIFETIME_MS = 24 * 60 * 60 * 1000L

    /** A random word for one hand-off (ConnectActivity): the site sends it back with the new key. */
    fun newPairingWord(context: Context): String {
        val bytes = ByteArray(24).also { SecureRandom().nextBytes(it) }
        val word = Base64.encodeToString(bytes, Base64.URL_SAFE or Base64.NO_PADDING or Base64.NO_WRAP)
        prefs(context).edit().putString("pairing", word).putLong("pairing_at", System.currentTimeMillis()).apply()
        return word
    }

    /**
     * True for the word this app is waiting for, once and within a day. A wrong word leaves the
     * waiting one alone, so another app cannot cancel a hand-off by sending nonsense.
     */
    fun takePairingWord(context: Context, word: String): Boolean {
        val p = prefs(context)
        val waiting = p.getString("pairing", null) ?: return false
        if (!MessageDigest.isEqual(waiting.toByteArray(), word.toByteArray())) return false
        val age = System.currentTimeMillis() - p.getLong("pairing_at", 0L)
        p.edit().remove("pairing").remove("pairing_at").apply()
        return age in 0..PAIRING_LIFETIME_MS
    }
}

fun looksLikeKey(text: String): Boolean =
    text.startsWith(KEY_PREFIX) && text.length in 20..100 && text.all { it.isLetterOrDigit() || it == '_' || it == '-' }

// ---------------------------------------------------------------------------
// /widget.json, read
// ---------------------------------------------------------------------------

data class PlayerLine(
    val name: String,
    val color: Int,
    val text: String,
    val sign: String, // pos | neg | zero | none
    val leading: Boolean,
    val token: String = "", // p1 to p4: the player's colour on every theme
    val you: Boolean = false, // the player whose widget key this is
    val pct: Double? = null, // the return, for picking a rival; null with no confirmed week
)

/** One day of the week: "Mon", its state (done, busy, open, missing, missed, upcoming, rest) and that in words. */
data class DayMark(val day: String, val state: String, val label: String)

/** One of the player's last orders. */
data class OrderLine(val at: String, val side: String, val qty: String, val symbol: String, val price: String)

/** An exchange's regular hours: whether it was open when read, and its next openings and closings in turn. */
data class Session(val key: String, val name: String, val open: Boolean, val changes: List<Instant>) {
    /** Open at [now]? Each change passed since the reading flips it, so the answer stays right between readings. */
    fun openAt(now: Instant): Boolean = open != (changes.count { !it.isAfter(now) } % 2 == 1)

    fun nextAfter(now: Instant): Instant? = changes.firstOrNull { it.isAfter(now) }
}

/** The player's own desk, for the Desk, Last orders and Market hours widgets. */
data class DeskPart(
    val days: List<DayMark>,
    val trades: Int,
    val wonPct: Int?,
    val orders: List<OrderLine>,
    val sessions: List<Session>,
)

data class Board(
    val weekNumber: Int,
    val closesAt: Instant?,
    val closed: Boolean,
    val players: List<PlayerLine>,
    val status: String,
    val desk: DeskPart? = null, // null while the admin has the Desk switched off
)

fun parseBoard(json: String): Board? = runCatching {
    val root = JSONObject(json)
    val week = root.getJSONObject("week")
    val players = root.getJSONArray("players")
    Board(
        weekNumber = week.getInt("number"),
        closesAt = runCatching { OffsetDateTime.parse(week.getString("closes_at")).toInstant() }.getOrNull(),
        closed = week.optBoolean("closed", false),
        players = (0 until players.length()).map { i ->
            val p = players.getJSONObject(i)
            PlayerLine(
                name = p.getString("name"),
                color = runCatching { android.graphics.Color.parseColor(p.getString("hex")) }
                    .getOrDefault(android.graphics.Color.parseColor("#A1A1AA")),
                text = p.getString("return_text"),
                sign = p.optString("sign", "none"),
                leading = p.optBoolean("leading", false),
                token = p.optString("color", ""),
                you = p.optBoolean("you", false),
                pct = if (p.isNull("return_pct")) null else p.optDouble("return_pct").takeIf { !it.isNaN() },
            )
        },
        status = root.optString("status", ""),
        desk = root.optJSONObject("desk")?.let(::parseDesk),
    )
}.getOrNull()

private fun <T> JSONArray.each(read: (JSONObject) -> T): List<T> = (0 until length()).map { read(getJSONObject(it)) }

fun parseDesk(part: JSONObject): DeskPart = DeskPart(
    days = part.getJSONArray("days").each { DayMark(it.getString("day"), it.getString("state"), it.getString("label")) },
    trades = part.getInt("trades"),
    wonPct = if (part.isNull("won_pct")) null else part.getInt("won_pct"),
    orders = part.getJSONArray("fills").each {
        OrderLine(it.getString("at"), it.getString("side"), it.getString("qty"), it.getString("symbol"), it.getString("price"))
    },
    sessions = part.getJSONArray("sessions").each {
        val changes = it.getJSONArray("changes")
        Session(it.getString("key"), it.getString("name"), it.getBoolean("open"),
            (0 until changes.length()).map { n -> Instant.parse(changes.getString(n)) })
    },
)

/** Time left, in the site's top-bar format ("2d 14h", "14h 03m", "03m"), or null once closed. */
fun timeLeft(closesAt: Instant?, now: Instant): String? {
    if (closesAt == null) return null
    val left = Duration.between(now, closesAt)
    if (left.isNegative || left.isZero) return null
    val minutes = left.toMinutes()
    val days = minutes / 1440
    val hours = (minutes % 1440) / 60
    val mins = minutes % 60
    return when {
        days > 0 -> "%dd %02dh".format(days, hours)
        hours > 0 -> "%dh %02dm".format(hours, mins)
        else -> "%02dm".format(mins)
    }
}

/** The player whose key this is, and the one to beat: whoever is ahead of them, or right behind when they lead. */
fun youAndRival(board: Board): Pair<PlayerLine, PlayerLine?> {
    val you = board.players.firstOrNull { it.you } ?: board.players.first()
    val others = board.players.filter { it !== you }
    val rival = others.maxByOrNull { it.pct ?: Double.NEGATIVE_INFINITY }
    return you to rival
}

/** When any widget next has something new to draw by itself: the countdown's words, or an exchange opening or closing. */
fun nextRedrawMs(board: Board?, now: Instant): Long? = listOfNotNull(
    nextRedrawMs(board?.closesAt, now),
    board?.desk?.sessions?.mapNotNull { it.nextAfter(now) }?.minOrNull()?.let { Duration.between(now, it).toMillis() + 1_000 },
).minOrNull()

/**
 * When the countdown's words next change, in milliseconds from now: at each hour while more than a
 * day is left ("2d 05h"), and at the close (the last day ticks on its own, see Countdown). Null once closed.
 */
fun nextRedrawMs(closesAt: Instant?, now: Instant): Long? {
    if (closesAt == null) return null
    val left = Duration.between(now, closesAt).toMillis()
    if (left <= 0) return null
    val hour = 3_600_000L
    if (left < 24 * hour) return left + 2_000
    val toBoundary = left % hour
    return (if (toBoundary == 0L) hour else toBoundary) + 1_000
}
