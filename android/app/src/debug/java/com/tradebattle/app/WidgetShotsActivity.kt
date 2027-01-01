package com.tradebattle.app

import android.app.Activity
import android.app.WallpaperManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.PixelCopy
import android.view.View
import android.view.WindowInsets
import android.widget.FrameLayout
import android.widget.ImageView
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.compose
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import java.io.File
import java.time.OffsetDateTime
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/**
 * Debug builds only, for the hidden test phone. Lays out the widgets over a picture as a home screen
 * would (Glance composes their RemoteViews, applied into views of this window, exactly as a launcher applies
 * them) and saves the screen to files/shots, once per look:
 *   adb shell am broadcast -n com.tradebattle.app/.WallpaperReceiver --es wall 2_dark.png   (then wait)
 *   adb shell am start -n com.tradebattle.app/.WidgetShotsActivity --es wall 2_dark.png [--es tag big] [--es page desk]
 * The receiver makes the picture the phone's wallpaper first, so "Auto" glass reads it as the widget would
 * (setting a wallpaper restarts activities, so it cannot happen here). Uses made-up scores; the widget's own
 * key, scores and settings are put back afterwards.
 */
class WidgetShotsActivity : Activity() {
    private val scope = MainScope()
    private val looks = linkedMapOf(
        "auto" to Options(surface = Surface.GLASS, glass = Glass.WALLPAPER, accent = Accent.VIOLET),
        "dark" to Options(surface = Surface.GLASS, glass = Glass.DARK, accent = Accent.VIOLET),
        "light" to Options(surface = Surface.GLASS, glass = Glass.LIGHT, accent = Accent.VIOLET),
        "solid" to Options(surface = Surface.SOLID, theme = Theme.GRAPHITE, accent = Accent.VIOLET),
        "slate" to Options(surface = Surface.TERMINAL, term = Term.SLATE),
        "amber" to Options(surface = Surface.TERMINAL, term = Term.AMBER),
        "green" to Options(surface = Surface.TERMINAL, term = Term.GREEN, compact = true),
        "navy" to Options(surface = Surface.TERMINAL, term = Term.NAVY),
        "compact" to Options(surface = Surface.GLASS, glass = Glass.DARK, compact = true),
    )

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(FrameLayout(this))
        window.setDecorFitsSystemWindows(false)
        window.insetsController?.hide(WindowInsets.Type.systemBars())
        scope.launch {
            val out = getExternalFilesDir("shots")!!
            runCatching { all(out) }.onFailure { File(out, "error.txt").writeText(it.stackTraceToString()) }
            File(out, "done.txt").writeText("done")
            finish()
        }
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    private suspend fun all(out: File) {
        val tag = intent.getStringExtra("tag")?.let { "__$it" } ?: ""
        val only = intent.getStringExtra("looks")?.split(",")
        val prefs = WidgetStore.prefs(this)
        val before = prefs.all.toMap()
        val log = StringBuilder()
        try {
            for (file in listOf(File(getExternalFilesDir("wallpapers"), intent.getStringExtra("wall")!!))) {
                val picture = BitmapFactory.decodeFile(file.path)
                log.append("${file.name}: ${backdrop(this@WidgetShotsActivity)}\n")
                for ((name, options) in looks) {
                    if (only != null && name !in only) continue
                    WidgetStore.saveOptions(this, options)
                    val shot = homeScreen(picture)
                    File(out, "${file.nameWithoutExtension}__$name$tag.png").outputStream().use { shot.compress(Bitmap.CompressFormat.PNG, 100, it) }
                }
            }
        } finally {
            prefs.edit().clear().apply {
                before.forEach { (k, v) ->
                    when (v) {
                        is String -> putString(k, v)
                        is Long -> putLong(k, v)
                        is Boolean -> putBoolean(k, v)
                        is Int -> putInt(k, v)
                    }
                }
            }.commit()
            File(out, "log.txt").appendText(log.toString())
        }
    }

    private fun board(closesIn: java.time.Duration): String {
        val closes = OffsetDateTime.now().plus(closesIn)
        return """{"week":{"number":10,"closes_at":"$closes","closed":false},"status":"Waiting for Chatgpt",
            "players":[
            {"name":"David","color":"p1","hex":"#E6BB76","return_text":"+0.24%","sign":"pos","leading":true,"you":true,"return_pct":0.24},
            {"name":"Stefch0","color":"p2","hex":"#81C5E8","return_text":"−2.72%","sign":"neg","leading":false,"you":false,"return_pct":-2.72},
            {"name":"Chatgpt","color":"p3","hex":"#EFA683","return_text":"No return yet","sign":"none","leading":false,"you":false,"return_pct":null}],
            "desk":{"days":[{"day":"Mon","state":"done","label":"Submitted"},{"day":"Tue","state":"done","label":"No trades"},
            {"day":"Wed","state":"missing","label":"Missing"},{"day":"Thu","state":"open","label":"Not sent yet"},{"day":"Fri","state":"upcoming","label":"Upcoming"}],
            "trades":23,"won_pct":61,"fills":[${orders()}],"sessions":[${sessions()}]}}"""
    }

    private fun orders() = listOf("buy|2|MNQ|21455.25", "sell|2|MNQ|21471.50", "buy|100|AAPL|243.18", "sell|100|AAPL|242.90",
        "buy|10000|EURUSD|1.03512", "sell|10000|EURUSD|1.03688", "buy|1|MES|5998.75", "sell|1|MES|6004.00").mapIndexed { i, line ->
        val (side, qty, symbol, price) = line.split("|")
        """{"at":"${29 - i / 2} Dec ${16 - i / 3}:${42 - i * 3}","side":"$side","qty":"$qty","symbol":"$symbol","price":"$price"}"""
    }.joinToString()

    private fun sessions() = listOf("NYSE|New York|false|3", "CME|Globex futures|true|9", "LSE|London|true|5", "XETR|Frankfurt|true|6",
        "TSE|Tokyo|false|11", "HKEX|Hong Kong|false|12", "ASX|Sydney|false|34").joinToString { line ->
        val (key, name, open, hours) = line.split("|")
        val first = java.time.Instant.now().plusSeconds(hours.toLong() * 3600 + 600)
        """{"key":"$key","name":"$name","open":$open,"changes":["$first","${first.plusSeconds(23400)}"]}"""
    }

    /** The widgets that read the desk, at several sizes, each Desk on another of its parts. */
    private suspend fun deskScreen(put: suspend (GlanceAppWidget, Float, Float, Float, Float) -> Unit, wide: Float, half: Float) {
        suspend fun desk(panel: Panel, x: Float, y: Float, w: Float, h: Float) {
            WidgetStore.prefs(this).edit().putString("panel@$NO_WIDGET", panel.name).commit() // it has no number here (numberOf)
            put(DeskWidget(), x, y, w, h)
        }
        scores(java.time.Duration.ofHours(53))
        desk(Panel.WEEK, 16f, 36f, wide, 176f)
        desk(Panel.ORDERS, 16f, 222f, wide, 196f)
        desk(Panel.HOURS, 16f, 428f, half, 196f)
        desk(Panel.DAYS, 28f + half, 428f, half, 196f)
        put(OrdersWidget(), 16f, 634f, wide, 112f)
        put(HoursWidget(), 16f, 756f, half, 130f)
        desk(Panel.DAYS, 28f + half, 756f, half, 130f)
    }

    private fun scores(closesIn: java.time.Duration) {
        WidgetStore.prefs(this).edit().putString("key", "tbw_" + "s".repeat(43)).putString("json", board(closesIn))
            .putLong("fetched_at", System.currentTimeMillis()).putString("problem", Problem.NONE.name)
            .remove("reason").remove("refreshing_since").commit()
    }

    /** A home screen: the wallpaper and nine widgets of the three kinds, at the sizes launchers give them. */
    private suspend fun homeScreen(picture: Bitmap): Bitmap {
        val root = FrameLayout(this)
        root.addView(ImageView(this).apply {
            setImageBitmap(picture)
            scaleType = ImageView.ScaleType.CENTER_CROP
        }, FrameLayout.LayoutParams(-1, -1))
        val d = resources.displayMetrics.density
        val wide = resources.displayMetrics.widthPixels / d - 32f
        val half = (wide - 12f) / 2f
        suspend fun put(widget: GlanceAppWidget, x: Float, y: Float, w: Float, h: Float) {
            val views = widget.compose(this, size = DpSize(w.dp, h.dp))
            val view = views.apply(this, root)
            root.addView(view, FrameLayout.LayoutParams((w * d).toInt(), (h * d).toInt()).apply {
                leftMargin = (x * d).toInt()
                topMargin = (y * d).toInt()
            })
        }
        if (intent.getStringExtra("page") == "desk") {
            deskScreen({ widget, x, y, w, h -> put(widget, x, y, w, h) }, wide, half)
            setContentView(root)
            delay(700)
            return capture()
        }
        scores(java.time.Duration.ofHours(53))
        var y = 40f
        put(TradeBattleWidget(), 16f, y, wide, 176f)           // 4 x 2
        y += 190f
        put(YouWidget(), 16f, y, half, 176f)                   // 2 x 2
        put(YouWidget(), 28f + half, y, half, 80f)             // 2 x 1
        put(RivalWidget(), 28f + half, y + 96f, half, 80f)     // the strip, narrow
        y += 190f
        put(RivalWidget(), 16f, y, wide, 64f)                  // 4 x 1
        y += 78f
        put(TradeBattleWidget(), 16f, y, wide, 112f)           // 4 x 2 on a short grid
        y += 126f
        put(RivalWidget(), 16f, y, wide, 128f)                 // the strip, two rows tall
        y += 142f
        scores(java.time.Duration.ofMinutes(333))
        put(YouWidget(), 16f, y, half, 80f)                    // the last day: the clock ticks
        WidgetStore.prefs(this).edit().remove("key").remove("json").commit()
        put(YouWidget(), 28f + half, y, half, 80f)             // not connected yet
        setContentView(root)
        root.visibility = View.VISIBLE
        delay(700)
        return capture()
    }

    private suspend fun capture(): Bitmap = suspendCancellableCoroutine { cont ->
        val view = window.decorView
        val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
        PixelCopy.request(window, bitmap, { result ->
            if (result == PixelCopy.SUCCESS) cont.resume(bitmap)
            else cont.resumeWithException(IllegalStateException("PixelCopy failed: $result"))
        }, Handler(Looper.getMainLooper()))
    }
}
