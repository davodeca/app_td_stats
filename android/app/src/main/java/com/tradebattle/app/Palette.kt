package com.tradebattle.app

import android.content.Context
import android.content.res.Configuration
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

/** Each player's colour by token (the payload's "color"): darker on the light theme, so a name still reads on white. */
private val DarkPlayers = mapOf(
    "p1" to Color(0xFFE6BB76), "p2" to Color(0xFF81C5E8), "p3" to Color(0xFFEFA683), "p4" to Color(0xFFC4D68C),
)
private val LightPlayers = mapOf(
    "p1" to Color(0xFF8A5D14), "p2" to Color(0xFF1D6A93), "p3" to Color(0xFFA44D27), "p4" to Color(0xFF526C16),
)

/** The widget's background: Graphite (the site's default), Pure black, or light and dark with the phone. */
enum class Theme { GRAPHITE, BLACK, PHONE }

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
    GRAPHITE(0xFF636366, 0xFFC7C7CC, 0xFF545458);

    val fill = Color(fill)
    val hi = Color(hi)
    val lo = Color(lo)
}

data class Options(val theme: Theme = Theme.GRAPHITE, val accent: Accent = Accent.BLUE, val countdown: Boolean = true)

/** One colour as the widget draws it: fixed, or one for a light phone and one for a dark phone. */
data class Tone(val day: Color, val night: Color) {
    val provider: ColorProvider get() = if (day == night) ColorProvider(day) else DayNight(day = day, night = night)

    /** For views Glance does not draw (the countdown): the colour for the phone's current mode. */
    fun now(context: Context): Int {
        val night = context.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK == Configuration.UI_MODE_NIGHT_YES
        return (if (night) this.night else day).toArgb()
    }
}

class Palette(options: Options) {
    private val theme = options.theme
    private fun tone(dark: Color, light: Color, black: Color = dark) = when (theme) {
        Theme.GRAPHITE -> Tone(dark, dark)
        Theme.BLACK -> Tone(black, black)
        Theme.PHONE -> Tone(day = light, night = dark)
    }

    val surface = tone(DarkSurface, LightSurface, BlackSurface)
    val ink = tone(DarkInk, LightInk, BlackInk)
    val dim = tone(DarkDim, LightDim)
    val gain = tone(DarkGain, LightGain)
    val loss = tone(DarkLoss, LightLoss)
    val accent = tone(options.accent.hi, options.accent.lo)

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
