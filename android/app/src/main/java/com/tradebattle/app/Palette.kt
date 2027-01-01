package com.tradebattle.app

import android.app.WallpaperColors
import android.app.WallpaperManager
import android.content.Context
import android.content.res.Configuration
import android.os.Build
import androidx.annotation.DrawableRes
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.glance.unit.ColorProvider
import androidx.glance.color.ColorProvider as DayNight

// The site's colours (static/app.css); tests/test_widget.py keeps each one equal to its token.
// Dark is Graphite (:root), Light is the light theme, Black is the Pure black theme.
private val DarkSurface = Color(0xFF1C1C1E) // --surface
private val DarkInk = Color(0xFFF5F5F7) // --text
private val DarkDim = Color(0xFF98989F) // --text-dim
private val DarkGain = Color(0xFF30D158) // --pos
private val DarkLoss = Color(0xFFFF6961) // --neg
private val LightSurface = Color(0xFFFFFFFF) // --surface
private val LightInk = Color(0xFF1C1C1E) // --text
private val LightDim = Color(0xFF5E5E63) // --text-dim
private val LightGain = Color(0xFF187232) // --pos
private val LightLoss = Color(0xFFC42B2B) // --neg
private val BlackSurface = Color(0xFF000000) // --bg
private val BlackInk = Color(0xFFFFFFFF) // --text

// Glass (res/drawable/glass_dark.xml, glass_light.xml): white text on smoked glass, near-black on frosted.
// Gains and players keep the site's dark and light colours, losses too except on smoked glass. res/values(-night)/glass.xml repeats these
// for the picker's previews; tests/test_widget.py checks both, and their contrast over the plates.
private val GlassDarkInk = Color(0xFFFFFFFF)
private val GlassDarkDim = Color(0xC7FFFFFF) // white at 78%
private val GlassLightInk = Color(0xFF111113)
private val GlassLightDim = Color(0xFF47474D)
private val GlassDarkLoss = Color(0xFFFF8A80) // a lighter rose: --neg is too dark over smoked glass on a white wallpaper

/** Each player's colour by token (the payload's "color"): darker on the light theme, so a name still reads on white. */
private val DarkPlayers = mapOf(
    "p1" to Color(0xFFE6BB76), "p2" to Color(0xFF81C5E8), "p3" to Color(0xFFEFA683), "p4" to Color(0xFFC4D68C),
)
private val LightPlayers = mapOf(
    "p1" to Color(0xFF8A5D14), "p2" to Color(0xFF1D6A93), "p3" to Color(0xFFA44D27), "p4" to Color(0xFF526C16),
)

/** What the widget is: frosted glass over the wallpaper (the default), a solid card, or LARP's terminal. */
enum class Surface { GLASS, SOLID, TERMINAL }

/** Dark or light glass: picked from the wallpaper (the default), or always one of them. */
enum class Glass { WALLPAPER, DARK, LIGHT }

/** The solid card: Graphite (the site's default), Pure black, or light and dark with the phone. */
enum class Theme { GRAPHITE, BLACK, PHONE }

/**
 * LARP's terminals (static/app.css, data-term): the page, words, quiet words, headings and warnings, and the
 * drawable with the page's colour and frame. Gains, losses and players keep their colours in all of them.
 */
enum class Term(bg: Long, text: Long, dim: Long, info: Long, warn: Long, @DrawableRes val plate: Int) {
    SLATE(0xFF06080B, 0xFFE6EDF3, 0xFF8E9BA9, 0xFF4FC8DD, 0xFFFFB547, R.drawable.term_slate),
    AMBER(0xFF0B0804, 0xFFFBE3BC, 0xFFB79B70, 0xFFFFB454, 0xFFFF9466, R.drawable.term_amber),
    GREEN(0xFF040A07, 0xFFD3F5DF, 0xFF7FAA90, 0xFF7FE3A8, 0xFFF0C55A, R.drawable.term_green),
    NAVY(0xFF050A18, 0xFFE6EDFB, 0xFF94A5C8, 0xFF83B6FF, 0xFFFFC061, R.drawable.term_navy);

    val bg = Color(bg)
    val text = Color(text)
    val dim = Color(dim)
    val info = Color(info)
    val warn = Color(warn)
}
private val TermGain = Color(0xFF2EE6A0) // LARP's --pos
private val TermLoss = Color(0xFFFF6B80) // LARP's --neg

/** The site's accents (fill, text on dark, text on light). Only things that can be pressed use one. */
enum class Accent(fill: Long, hi: Long, lo: Long) {
    BLUE(0xFF0066CC, 0xFF409CFF, 0xFF0058B0),
    VIOLET(0xFF7559D1, 0xFFC1B5F7, 0xFF5A3EBF),
    GREEN(0xFF1E7B3C, 0xFF63D483, 0xFF196832),
    TEAL(0xFF0F766E, 0xFF5EE0CB, 0xFF0B635C),
    SKY(0xFF0369A1, 0xFF7CCBF5, 0xFF03598A),
    AMBER(0xFF9A5A00, 0xFFF7C25E, 0xFF7E4A00),
    ORANGE(0xFFC0392B, 0xFFFF9E8A, 0xFFA83224),  // shown as Coral; the stored name stays ORANGE
    PINK(0xFFC8255E, 0xFFFF8DB3, 0xFFAE1F51),
    INDIGO(0xFF4B4FC4, 0xFFB3B8FF, 0xFF3E41AC),
    CRIMSON(0xFFBE2945, 0xFFFF96A6, 0xFFA21E38),
    OLIVE(0xFF5C6B0E, 0xFFCFDD6E, 0xFF4D5A0A),
    GRAPHITE(0xFF636366, 0xFFC7C7CC, 0xFF545458);

    val fill = Color(fill)
    val hi = Color(hi)
    val lo = Color(lo)
}

data class Options(
    val surface: Surface = Surface.GLASS,
    val glass: Glass = Glass.WALLPAPER,
    val theme: Theme = Theme.GRAPHITE,
    val term: Term = Term.SLATE,
    val accent: Accent = Accent.BLUE,
    val countdown: Boolean = true,
    val compact: Boolean = false, // rows closer together, so more of them fit
)

/**
 * The wallpaper behind the widget, as Android describes it: [dark] or light, and [evenLight], light nearly
 * everywhere (Android's own check: at most 5% of it too dark for black text), which gets the clearer glass.
 */
data class Backdrop(val dark: Boolean, val evenLight: Boolean)

/**
 * Reads [Backdrop] from WallpaperColors (no permission needed). Android 12 and later mark a light wallpaper
 * (the hint launchers use to turn the labels under the icons dark) and a dark one; anything between, and
 * Android 8.1 to 11, goes by the brightness of the wallpaper's main colour. Null when the phone cannot say
 * (Android 8.0, a live wallpaper without colours). Android gives no such check for a dark wallpaper, and its
 * three main colours can miss a bright corner, so dark glass is always the dense one.
 */
fun backdrop(context: Context): Backdrop? {
    if (Build.VERSION.SDK_INT < 27) return null
    val colors = runCatching { WallpaperManager.getInstance(context).getWallpaperColors(WallpaperManager.FLAG_SYSTEM) }
        .getOrNull() ?: return null
    val hints = if (Build.VERSION.SDK_INT >= 31) colors.colorHints else 0
    val evenLight = hints and WallpaperColors.HINT_SUPPORTS_DARK_TEXT != 0
    val dark = when {
        evenLight -> false
        hints and WallpaperColors.HINT_SUPPORTS_DARK_THEME != 0 -> true
        else -> colors.primaryColor.luminance() < LIGHT_WALLPAPER
    }
    return Backdrop(dark, evenLight)
}

/** A main colour at least this bright (relative luminance; #B4B4B4 grey) gets light glass. */
const val LIGHT_WALLPAPER = 0.45f

/** One colour as the widget draws it: fixed, or one for a light phone and one for a dark phone. */
data class Tone(val day: Color, val night: Color) {
    val provider: ColorProvider get() = if (day == night) ColorProvider(day) else DayNight(day = day, night = night)

    fun faded(alpha: Float) = Tone(day.copy(alpha = alpha), night.copy(alpha = alpha))

    /** For views Glance does not draw (the countdown): the colour for the phone's current mode. */
    fun now(context: Context): Int {
        val night = context.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK == Configuration.UI_MODE_NIGHT_YES
        return (if (night) this.night else day).toArgb()
    }
}

/**
 * The colours one widget draws with. [behind] is [backdrop] for the home screen it sits on; glass picked from
 * the wallpaper follows the phone's dark mode when that is null. Glass is dense enough to read over any
 * wallpaper; light glass is clearer over a wallpaper Android finds light nearly everywhere ([Backdrop.evenLight]),
 * where text stays as easy to read with more of the wallpaper showing.
 */
class Palette(options: Options, behind: Backdrop? = null) {
    private val theme = options.theme
    private val glassy = options.surface == Surface.GLASS

    /** The terminal this widget is drawn as, or null for a card. */
    val term: Term? = options.term.takeIf { options.surface == Surface.TERMINAL }
    private val darkGlass: Boolean? = when (options.glass) {
        Glass.DARK -> true
        Glass.LIGHT -> false
        Glass.WALLPAPER -> behind?.dark
    }
    private val clear = darkGlass == false && behind?.evenLight == true

    private fun tone(dark: Color, light: Color, black: Color = dark) = when {
        term != null -> Tone(dark, dark)
        glassy -> when (darkGlass) {
            true -> Tone(dark, dark)
            false -> Tone(light, light)
            null -> Tone(day = light, night = dark)
        }
        theme == Theme.GRAPHITE -> Tone(dark, dark)
        theme == Theme.BLACK -> Tone(black, black)
        else -> Tone(day = light, night = dark)
    }

    /** The glass plate or the terminal's frame under the widget, or null for a solid card in [surface]. */
    @DrawableRes
    val plate: Int? = if (term != null) term.plate else if (!glassy) null else when (darkGlass) {
        true -> R.drawable.glass_dark
        false -> if (clear) R.drawable.glass_light_clear else R.drawable.glass_light
        null -> R.drawable.glass_phone
    }

    val surface = tone(DarkSurface, LightSurface, BlackSurface)
    val ink = term?.let { Tone(it.text, it.text) }
        ?: if (glassy) tone(GlassDarkInk, GlassLightInk) else tone(DarkInk, LightInk, BlackInk)
    val dim = term?.let { Tone(it.dim, it.dim) }
        ?: if (glassy) tone(GlassDarkDim, GlassLightDim) else tone(DarkDim, LightDim)

    /** A widget's title: the prompt's colour in a terminal, else the text's. */
    val head = term?.let { Tone(it.info, it.info) } ?: ink

    /** The week's progress line: its track and the part gone, in the text colour at low strength. */
    val track = ink.faded(0.16f)
    val elapsed = ink.faded(0.62f)
    val gain = if (term != null) Tone(TermGain, TermGain) else tone(DarkGain, LightGain)
    val loss = if (term != null) Tone(TermLoss, TermLoss)
    else if (glassy) tone(GlassDarkLoss, LightLoss) else tone(DarkLoss, LightLoss)

    /** What a tap does, and what needs you: the picked accent, or the terminal's own warning colour. */
    val accent = term?.let { Tone(it.warn, it.warn) } ?: tone(options.accent.hi, options.accent.lo)

    fun player(line: PlayerLine): Tone {
        val dark = DarkPlayers[line.token] ?: Color(line.color)
        return tone(dark, LightPlayers[line.token] ?: dark)
    }

    fun figure(line: PlayerLine): Tone = when (line.sign) {
        "pos" -> gain
        "neg" -> loss
        else -> dim
    }
}
