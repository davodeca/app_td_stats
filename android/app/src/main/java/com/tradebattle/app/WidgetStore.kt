package com.tradebattle.app

import android.content.Context
import org.json.JSONObject
import java.time.Duration
import java.time.Instant
import java.time.OffsetDateTime

const val SITE = "https://tradebattle-4c7k.onrender.com"
const val KEY_PREFIX = "tbw_"

/** Why the last refresh did not bring new scores. */
enum class Problem { NONE, KEY, NETWORK }

/** What the widget draws from: the key, the last good answer from /widget.json, and how the last try went. */
data class Saved(val key: String?, val json: String?, val fetchedAt: Long, val problem: Problem)

/**
 * The widget's own small store, private to the app (no backup, see AndroidManifest.xml).
 * The key is kept here as it was pasted; the server keeps only its SHA-256.
 */
object WidgetStore {
    private const val FILE = "widget"

    private fun prefs(context: Context) = context.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    fun read(context: Context): Saved {
        val p = prefs(context)
        val problem = runCatching { Problem.valueOf(p.getString("problem", "NONE")!!) }.getOrDefault(Problem.NONE)
        return Saved(p.getString("key", null), p.getString("json", null), p.getLong("fetched_at", 0L), problem)
    }

    fun key(context: Context): String? = prefs(context).getString("key", null)

    /** A new key: the old scores belonged to whoever the old key was. */
    fun saveKey(context: Context, key: String) {
        prefs(context).edit().putString("key", key).remove("json").putLong("fetched_at", 0L)
            .putString("problem", Problem.NONE.name).apply()
    }

    fun saveAnswer(context: Context, json: String, now: Long) {
        prefs(context).edit().putString("json", json).putLong("fetched_at", now)
            .putString("problem", Problem.NONE.name).apply()
    }

    fun saveProblem(context: Context, problem: Problem) {
        prefs(context).edit().putString("problem", problem.name).apply()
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
)

data class Board(
    val weekNumber: Int,
    val closesAt: Instant?,
    val closed: Boolean,
    val players: List<PlayerLine>,
    val status: String,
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
            )
        },
        status = root.optString("status", ""),
    )
}.getOrNull()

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
