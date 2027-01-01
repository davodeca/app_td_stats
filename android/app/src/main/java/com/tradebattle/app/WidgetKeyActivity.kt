package com.tradebattle.app

import android.annotation.SuppressLint
import android.app.Activity
import android.appwidget.AppWidgetManager
import android.content.ClipboardManager
import android.content.Intent
import android.content.SharedPreferences
import android.content.res.ColorStateList
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.Switch
import android.widget.TextView
import androidx.compose.ui.graphics.toArgb
import java.text.DateFormat
import java.util.Date

/**
 * The widgets' setup screen: when a widget is placed, and from a widget's own settings (long press).
 * Without a key it connects ("Connect with one tap", or paste a key made on the Widget page). With one it
 * says how the last refresh went and why it failed, refreshes on request, and sets how every widget looks.
 */
class WidgetKeyActivity : Activity() {
    private var widgetId = AppWidgetManager.INVALID_APPWIDGET_ID
    private val watcher = SharedPreferences.OnSharedPreferenceChangeListener { _, _ -> runOnUiThread { show() } }

    private lateinit var title: TextView
    private lateinit var intro: TextView
    private lateinit var status: TextView
    private lateinit var refresh: Button
    private lateinit var connect: Button
    private lateinit var done: Button
    private lateinit var countdown: Switch
    private lateinit var accents: LinearLayout
    private lateinit var battery: View
    private val surfaces = mutableMapOf<Surface, Button>()
    private val glasses = mutableMapOf<Glass, Button>()
    private val themes = mutableMapOf<Theme, Button>()
    private val terms = mutableMapOf<Term, Button>()
    private lateinit var scopeRow: View
    private lateinit var scopeAll: Button
    private lateinit var scopeOne: Button
    private lateinit var termRow: View
    private lateinit var rowsRoomy: Button
    private lateinit var rowsCompact: Button
    private lateinit var glassRow: View
    private lateinit var themeRow: View
    private lateinit var backgroundHint: TextView
    private val greyButtons = mutableListOf<Button>()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        widgetId = intent?.getIntExtra(AppWidgetManager.EXTRA_APPWIDGET_ID, AppWidgetManager.INVALID_APPWIDGET_ID)
            ?: AppWidgetManager.INVALID_APPWIDGET_ID
        // Backing out of placement removes the widget again, unless a key is already saved: then the
        // widget works as it is, and this screen only offers the look.
        val working = WidgetStore.key(this) != null && WidgetStore.read(this).problem != Problem.KEY
        setResult(if (working) RESULT_OK else RESULT_CANCELED, result())
        if (working) {
            Refresh.schedule(this)
            Refresh.now(this)
        }

        setContentView(R.layout.activity_widget_key)
        title = findViewById(R.id.title)
        intro = findViewById(R.id.intro)
        status = findViewById(R.id.status)
        refresh = findViewById(R.id.refresh)
        connect = findViewById(R.id.connect)
        done = findViewById(R.id.done)
        countdown = findViewById(R.id.countdown)
        accents = findViewById(R.id.accents)
        battery = findViewById(R.id.battery)
        glassRow = findViewById(R.id.glass_row)
        themeRow = findViewById(R.id.theme_row)
        termRow = findViewById(R.id.term_row)
        scopeRow = findViewById(R.id.scope_row)
        scopeAll = findViewById(R.id.scope_all)
        scopeOne = findViewById(R.id.scope_one)
        rowsRoomy = findViewById(R.id.rows_roomy)
        rowsCompact = findViewById(R.id.rows_compact)
        backgroundHint = findViewById(R.id.background_hint)
        val field = findViewById<EditText>(R.id.key)
        val problem = findViewById<TextView>(R.id.problem)
        greyButtons += listOf(R.id.refresh, R.id.paste, R.id.get, R.id.save, R.id.battery_allow).map { findViewById(it) }

        fun say(message: Int?) {
            problem.visibility = if (message == null) View.GONE else View.VISIBLE
            if (message != null) problem.setText(message)
        }

        connect.setOnClickListener {
            setResult(RESULT_OK, result()) // the widget is placed now; its key follows from the site
            ConnectActivity.start(this)
            finish()
        }

        refresh.setOnClickListener {
            WidgetStore.markRefreshing(this, System.currentTimeMillis())
            Refresh.schedule(this)
            Refresh.now(this)
            Refresh.redrawNow(this)
        }

        findViewById<Button>(R.id.paste).setOnClickListener {
            val clip = getSystemService(ClipboardManager::class.java)?.primaryClip
            val text = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this)?.toString()?.trim().orEmpty()
            if (looksLikeKey(text)) {
                field.setText(text)
                say(null)
            } else {
                say(R.string.key_clipboard_empty)
            }
        }

        findViewById<Button>(R.id.get).setOnClickListener {
            openSite(this, "/widget") // the Widget page, in the app (signed in if this phone uses TradeBattle)
        }

        findViewById<Button>(R.id.save).setOnClickListener {
            val key = field.text.toString().trim()
            if (!looksLikeKey(key)) {
                say(R.string.key_wrong)
                return@setOnClickListener
            }
            WidgetStore.saveKey(this, key)
            field.text.clear()
            say(null)
            Refresh.schedule(this)
            Refresh.now(this)
            Refresh.redrawNow(this)
            setResult(RESULT_OK, result())
        }

        scopeAll.setOnClickListener {
            WidgetStore.dropOwnLook(this, widgetId)
            redraw()
        }
        scopeOne.setOnClickListener {
            WidgetStore.saveOptions(this, WidgetStore.options(this, widgetId), widgetId)
            redraw()
        }
        mapOf(Surface.GLASS to R.id.surface_glass, Surface.SOLID to R.id.surface_solid, Surface.TERMINAL to R.id.surface_terminal).forEach { (surface, id) ->
            val button = findViewById<Button>(id)
            surfaces[surface] = button
            button.setOnClickListener { change { it.copy(surface = surface) } }
        }
        mapOf(Glass.WALLPAPER to R.id.glass_auto, Glass.DARK to R.id.glass_dark, Glass.LIGHT to R.id.glass_light)
            .forEach { (glass, id) ->
                val button = findViewById<Button>(id)
                glasses[glass] = button
                button.setOnClickListener { change { it.copy(glass = glass) } }
            }
        mapOf(Theme.GRAPHITE to R.id.theme_graphite, Theme.BLACK to R.id.theme_black, Theme.PHONE to R.id.theme_phone)
            .forEach { (theme, id) ->
                val button = findViewById<Button>(id)
                themes[theme] = button
                button.setOnClickListener { change { it.copy(theme = theme) } }
            }

        mapOf(Term.SLATE to R.id.term_slate, Term.AMBER to R.id.term_amber, Term.GREEN to R.id.term_green, Term.NAVY to R.id.term_navy)
            .forEach { (term, id) ->
                val button = findViewById<Button>(id)
                terms[term] = button
                button.setOnClickListener { change { it.copy(term = term) } }
            }
        rowsRoomy.setOnClickListener { change { it.copy(compact = false) } }
        rowsCompact.setOnClickListener { change { it.copy(compact = true) } }

        // two rows of six, so each has a full target on a narrow phone
        Accent.entries.chunked(6).forEach { half ->
            accents.addView(LinearLayout(this).apply { half.forEach { accent -> addView(swatch(accent)) } })
        }

        countdown.setOnCheckedChangeListener { _, on -> if (on != look().countdown) change { it.copy(countdown = on) } }

        findViewById<Button>(R.id.battery_allow).setOnClickListener { askToRunInBackground() }

        done.setOnClickListener {
            setResult(RESULT_OK, result())
            finish()
        }
    }

    override fun onResume() {
        super.onResume()
        WidgetStore.prefs(this).registerOnSharedPreferenceChangeListener(watcher)
        show()
    }

    override fun onPause() {
        WidgetStore.prefs(this).unregisterOnSharedPreferenceChangeListener(watcher)
        super.onPause()
    }

    /** Draws the screen from what is saved; runs again whenever a refresh writes its answer. */
    private fun show() {
        val saved = WidgetStore.read(this)
        val options = look()
        val connected = saved.key != null

        title.setText(if (connected) R.string.key_title_connected else R.string.key_title)
        intro.visibility = if (connected) View.GONE else View.VISIBLE
        status.visibility = if (connected) View.VISIBLE else View.GONE
        refresh.visibility = if (connected && saved.problem != Problem.KEY) View.VISIBLE else View.GONE
        status.text = when {
            !connected -> ""
            saved.problem == Problem.KEY -> getString(R.string.status_refused)
            saved.refreshing(System.currentTimeMillis()) -> getString(R.string.status_refreshing)
            saved.problem == Problem.NETWORK ->
                getString(R.string.status_failed, clock(saved.triedAt), saved.reason ?: "no answer")
            saved.json != null -> getString(R.string.status_fresh, clock(saved.fetchedAt))
            else -> getString(R.string.status_waiting)
        }

        // One filled button: Connect while there is nothing to show, Done once the widgets work.
        val accent = options.accent
        val needsKey = !connected || saved.problem == Problem.KEY
        connect.setText(if (connected) R.string.key_connect_again else R.string.key_connect)
        filled(connect, needsKey, accent)
        filled(done, !needsKey, accent)
        done.visibility = View.VISIBLE
        greyButtons.forEach { it.setTextColor(accent.hi.toArgb()) }

        val own = WidgetStore.hasOwnLook(this, widgetId)
        scopeRow.visibility = if (widgetId == NO_WIDGET) View.GONE else View.VISIBLE
        segment(scopeAll, !own)
        segment(scopeOne, own)
        surfaces.forEach { (surface, button) -> segment(button, surface == options.surface) }
        glasses.forEach { (glass, button) -> segment(button, glass == options.glass) }
        themes.forEach { (theme, button) -> segment(button, theme == options.theme) }
        terms.forEach { (term, button) -> segment(button, term == options.term) }
        segment(rowsRoomy, !options.compact)
        segment(rowsCompact, options.compact)
        glassRow.visibility = if (options.surface == Surface.GLASS) View.VISIBLE else View.GONE
        themeRow.visibility = if (options.surface == Surface.SOLID) View.VISIBLE else View.GONE
        termRow.visibility = if (options.surface == Surface.TERMINAL) View.VISIBLE else View.GONE
        // a terminal marks what a tap does in its own colour
        listOf<View>(accents, findViewById(R.id.accent_label)).forEach {
            it.visibility = if (options.surface == Surface.TERMINAL) View.GONE else View.VISIBLE
        }
        backgroundHint.setText(when {
            options.surface == Surface.TERMINAL -> R.string.hint_terminal
            options.surface == Surface.SOLID -> R.string.hint_solid
            options.glass == Glass.DARK -> R.string.hint_glass_dark
            options.glass == Glass.LIGHT -> R.string.hint_glass_light
            else -> R.string.hint_glass_auto
        })
        val swatches = (0 until accents.childCount).map { accents.getChildAt(it) as LinearLayout }
            .flatMap { row -> (0 until row.childCount).map { row.getChildAt(it) } }
        for (holder in swatches) {
            val chosen = holder.tag == accent
            holder.isSelected = chosen
            ((holder as FrameLayout).getChildAt(0).background as GradientDrawable)
                .setStroke(if (chosen) dp(2) else 0, getColor(R.color.tb_text))
        }
        countdown.isChecked = options.countdown
        countdown.thumbTintList = ColorStateList(
            arrayOf(intArrayOf(android.R.attr.state_checked), intArrayOf()),
            intArrayOf(accent.hi.toArgb(), getColor(R.color.tb_text_dim)),
        )

        val power = getSystemService(PowerManager::class.java)
        battery.visibility = if (connected && power?.isIgnoringBatteryOptimizations(packageName) == false) View.VISIBLE else View.GONE
    }

    /** One part of a segmented control: the chosen one on grey in white, the rest in grey. */
    private fun segment(button: Button, chosen: Boolean) {
        button.isSelected = chosen
        button.setTextColor(getColor(if (chosen) R.color.tb_text else R.color.tb_text_dim))
    }

    private fun filled(button: Button, primary: Boolean, accent: Accent) {
        if (primary) {
            button.setBackgroundResource(R.drawable.button_accent)
            button.backgroundTintList = ColorStateList.valueOf(accent.fill.toArgb())
            button.setTextColor(getColor(R.color.tb_on_accent))
        } else {
            button.setBackgroundResource(R.drawable.button_grey)
            button.backgroundTintList = null
            button.setTextColor(accent.hi.toArgb())
        }
    }

    /** The look on this screen: this widget's own if it has one, else the one every widget shares. */
    private fun look(): Options = WidgetStore.options(this, widgetId)

    private fun change(edit: (Options) -> Options) {
        WidgetStore.saveOptions(this, edit(look()), if (WidgetStore.hasOwnLook(this, widgetId)) widgetId else NO_WIDGET)
        redraw()
    }

    private fun redraw() {
        Refresh.redrawNow(this)
        show()
    }

    /** A round swatch in the accent's fill, in a 48dp target; the chosen one gets a ring. */
    private fun swatch(accent: Accent): View {
        val dot = View(this).apply {
            background = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setColor(accent.fill.toArgb())
            }
        }
        return FrameLayout(this).apply {
            tag = accent
            contentDescription = getString(accentName(accent))
            isClickable = true
            isFocusable = true
            setOnClickListener { change { it.copy(accent = accent) } }
            addView(dot, FrameLayout.LayoutParams(dp(28), dp(28)).apply { gravity = android.view.Gravity.CENTER })
            layoutParams = LinearLayout.LayoutParams(0, dp(48), 1f)
        }
    }

    private fun accentName(accent: Accent) = when (accent) {
        Accent.BLUE -> R.string.accent_blue
        Accent.VIOLET -> R.string.accent_violet
        Accent.GREEN -> R.string.accent_green
        Accent.TEAL -> R.string.accent_teal
        Accent.SKY -> R.string.accent_sky
        Accent.AMBER -> R.string.accent_amber
        Accent.ORANGE -> R.string.accent_orange
        Accent.PINK -> R.string.accent_pink
        Accent.INDIGO -> R.string.accent_indigo
        Accent.CRIMSON -> R.string.accent_crimson
        Accent.OLIVE -> R.string.accent_olive
        Accent.GRAPHITE -> R.string.accent_graphite
    }

    /**
     * Asks Android to let the refresh run in the background (battery optimisation off). On Samsung this
     * also keeps the app out of "sleeping apps". Android shows its own question; the person decides.
     */
    @SuppressLint("BatteryLife")
    private fun askToRunInBackground() {
        val ask = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName"))
        val list = Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
        runCatching { startActivity(ask) }.recoverCatching { startActivity(list) }
    }

    private fun clock(millis: Long): String =
        if (millis <= 0) "?" else DateFormat.getTimeInstance(DateFormat.SHORT).format(Date(millis))

    private fun dp(value: Int) = (value * resources.displayMetrics.density).toInt()

    private fun result() = Intent().putExtra(AppWidgetManager.EXTRA_APPWIDGET_ID, widgetId)
}
