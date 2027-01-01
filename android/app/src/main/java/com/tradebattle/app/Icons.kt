package com.tradebattle.app

import android.content.ComponentName
import android.content.Context
import android.content.pm.PackageManager

/**
 * The launcher icon styles: the same eight as the site's Home Screen icon (app/main.py ICONS,
 * scripts/make_icons.py). Each is a launcher entry in AndroidManifest.xml pointing at
 * SiteActivity; exactly one is switched on.
 */
object Icons {
    val STYLES = listOf("graphite", "glass", "light", "mono", "midnight", "sand", "line", "terminal")

    private val ENTRIES = mapOf(
        "graphite" to "com.google.androidbrowserhelper.trusted.LauncherActivity", // the entry's name up to 1.4
        "glass" to "com.tradebattle.app.IconGlass",
        "light" to "com.tradebattle.app.IconLight",
        "mono" to "com.tradebattle.app.IconMono",
        "midnight" to "com.tradebattle.app.IconMidnight",
        "sand" to "com.tradebattle.app.IconSand",
        "line" to "com.tradebattle.app.IconLine",
        "terminal" to "com.tradebattle.app.IconTerminal",
    )

    fun current(context: Context): String = STYLES.firstOrNull { isOn(context, it) } ?: STYLES[0]

    /** Switches the chosen entry on before the others off, so the app always has one. */
    fun use(context: Context, style: String) {
        require(style in STYLES)
        val pm = context.packageManager
        pm.setComponentEnabledSetting(entry(context, style), PackageManager.COMPONENT_ENABLED_STATE_ENABLED,
            PackageManager.DONT_KILL_APP)
        for (other in STYLES) if (other != style) {
            pm.setComponentEnabledSetting(entry(context, other), PackageManager.COMPONENT_ENABLED_STATE_DISABLED,
                PackageManager.DONT_KILL_APP)
        }
    }

    /**
     * After an update: exactly one entry on. Android keeps each entry's switch across updates,
     * and an older or newer version may have put the first one back to its default, so the
     * style picked last (an entry switched on by hand) wins, else Graphite.
     */
    fun settle(context: Context) {
        val pm = context.packageManager
        val picked = STYLES.drop(1).firstOrNull {
            pm.getComponentEnabledSetting(entry(context, it)) == PackageManager.COMPONENT_ENABLED_STATE_ENABLED
        } ?: STYLES[0]
        use(context, picked)
    }

    fun mipmap(style: String): Int = when (style) {
        "glass" -> R.mipmap.ic_launcher_glass
        "light" -> R.mipmap.ic_launcher_light
        "mono" -> R.mipmap.ic_launcher_mono
        "midnight" -> R.mipmap.ic_launcher_midnight
        "sand" -> R.mipmap.ic_launcher_sand
        "line" -> R.mipmap.ic_launcher_line
        "terminal" -> R.mipmap.ic_launcher_terminal
        else -> R.mipmap.ic_launcher
    }

    fun label(style: String): Int = when (style) {
        "glass" -> R.string.icon_glass
        "light" -> R.string.icon_light
        "mono" -> R.string.icon_mono
        "midnight" -> R.string.icon_midnight
        "sand" -> R.string.icon_sand
        "line" -> R.string.icon_line
        "terminal" -> R.string.icon_terminal
        else -> R.string.icon_graphite
    }

    private fun isOn(context: Context, style: String): Boolean =
        when (context.packageManager.getComponentEnabledSetting(entry(context, style))) {
            PackageManager.COMPONENT_ENABLED_STATE_ENABLED -> true
            PackageManager.COMPONENT_ENABLED_STATE_DEFAULT -> style == STYLES[0] // as the manifest has it
            else -> false
        }

    private fun entry(context: Context, style: String) = ComponentName(context.packageName, ENTRIES.getValue(style))
}
